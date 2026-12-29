"""SNS 급성장 콘텐츠 지표·장표 (#140).

브랜드·계정·수치는 모두 가상 값이다.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.models.collection import SnsTopPost
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_sections import build_breakout_slide, build_own_section_slides
from app.services.sns_ranking_service import SnsRankingService

BRAND = "Samplecos"
COMP = "Comparecos"
PID = "proj-breakout-01"
NOW = datetime(2026, 12, 1)
PERIOD = (date(2026, 9, 1), date(2026, 11, 30))


def _project() -> Project:
    proj = Project(
        id=PID,
        name="샘플 급성장 팩트북",
        brand_name=BRAND,
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=PERIOD[0],
        period_end=PERIOD[1],
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [CompetitorTarget(project_id=PID, brand_name=COMP, product_name="Compare Serum", display_order=0)]
    return proj


def _raw(idx: int, views: int, *, day: int = 1, month: int = 10, likes: int = 0, shares: int = 0) -> dict:
    return {
        "platform": "TIKTOK",
        "post_url": f"https://example.com/tiktok/{idx}",
        "caption": f"sample clip {idx}",
        "published_at": datetime(2026, month, day),
        "views": views,
        "likes": likes,
        "comments": 0,
        "shares": shares,
    }


# ── 수집: 공유 수 ──────────────────────────────────────────────────────────


def test_share_counts_are_normalized_per_platform() -> None:
    tiktok = ScrapeCreatorsClient._normalize_post(
        "TIKTOK",
        {"desc": "clip", "create_time": 1760000000, "statistics": {"play_count": 900, "digg_count": 50, "comment_count": 4, "share_count": 12}},
    )
    assert tiktok["shares"] == 12

    x = ScrapeCreatorsClient._normalize_x_payload(
        "samplecos",
        {"legacy": {"followers_count": 10}},
        {"tweets": [{"rest_id": "1", "legacy": {"full_text": "launch", "created_at": "Wed Oct 01 10:00:00 +0000 2026", "favorite_count": 9, "reply_count": 2, "retweet_count": 5, "quote_count": 3}}]},
    )
    assert x["posts"][0]["shares"] == 8  # 리트윗 5 + 인용 3

    fb = ScrapeCreatorsClient._normalize_facebook_payload(
        {"followerCount": 10},
        [{"text": "post", "url": "https://example.com/fb/1", "publishTime": 1760000000, "reactionCount": 40, "commentCount": 3, "share_count": 7}],
    )
    assert fb["posts"][0]["shares"] == 7

    ig = ScrapeCreatorsClient._normalize_post("INSTAGRAM", {"caption": "photo", "like_count": 3})
    assert ig["shares"] == 0  # 인스타그램은 공유 수를 주지 않는다


# ── 지표 계산 ──────────────────────────────────────────────────────────────


def test_growth_metrics_use_account_median_and_age() -> None:
    posts = [_raw(i, v, day=i) for i, v in enumerate([1000, 1200, 1500, 2000, 9000], start=1)]
    out = SnsRankingService.annotate_growth_metrics(posts, now=NOW)
    by_url = {p["post_url"]: p for p in out}
    top = by_url["https://example.com/tiktok/5"]
    assert top["growth_basis"] == "views"
    assert top["breakout_ratio"] == 6.0  # 9000 ÷ 중앙값 1500
    assert top["views_per_day"] == round(9000 / 57, 1)  # 10/5 → 12/1 = 57일


def test_growth_metrics_need_minimum_sample() -> None:
    out = SnsRankingService.annotate_growth_metrics([_raw(i, 1000 * i) for i in range(1, 5)], now=NOW)
    assert all(p["breakout_ratio"] is None for p in out)  # 4건은 '평소' 를 말하기에 적다


def test_growth_metrics_fall_back_to_reactions_without_views() -> None:
    posts = [_raw(i, 0, likes=l, shares=1) for i, l in enumerate([10, 10, 10, 10, 50], start=1)]
    out = SnsRankingService.annotate_growth_metrics(posts, now=NOW)
    assert out[0]["growth_basis"] == "reactions"
    assert out[-1]["breakout_ratio"] == round(51 / 11, 2)
    assert out[-1]["engagement_rate_pct"] is None


def test_rank_breakout_posts_filters_period_ratio_and_limit() -> None:
    posts = [_raw(i, 1000) for i in range(1, 6)]
    posts += [_raw(10, 5000), _raw(11, 3000), _raw(12, 2500), _raw(13, 2100)]
    posts.append(_raw(99, 900000, month=6))  # 기간 밖 게시물은 아무리 커도 제외
    picked = SnsRankingService.rank_breakout_posts(
        posts=posts, period_start=PERIOD[0], period_end=PERIOD[1], limit=3, now=NOW
    )
    assert [p["post_url"].rsplit("/", 1)[1] for p in picked] == ["10", "11", "12"]
    assert [p["rank_order"] for p in picked] == [1, 2, 3]
    assert all(p["breakout_ratio"] >= 2.0 for p in picked)


def test_top_ranking_order_is_unchanged_but_metrics_attached() -> None:
    posts = [_raw(i, v) for i, v in enumerate([100, 5000, 300, 200, 400], start=1)]
    top = SnsRankingService.rank_top_posts(posts=posts, period_start=PERIOD[0], period_end=PERIOD[1])
    assert [p["views"] for p in top] == [5000, 400, 300, 200, 100]
    assert top[0]["breakout_ratio"] == round(5000 / 300, 2)


# ── 장표 ──────────────────────────────────────────────────────────────────


def _post(
    idx: int,
    *,
    kind: str,
    ratio: float | None,
    views: int = 1000,
    owner: str = "OWN",
    brand: str = BRAND,
    basis: str | None = "views",
) -> SnsTopPost:
    return SnsTopPost(
        id=f"{kind}-{idx}",
        project_id=PID,
        owner_type=owner,
        brand_label=brand,
        platform="TIKTOK",
        post_url=f"https://example.com/tiktok/{idx}",
        caption=f"sample clip {idx}",
        published_at=datetime(2026, 10, 1),
        views=views,
        likes=10,
        comments=1,
        shares=4,
        engagement_score=float(views),
        rank_order=idx,
        views_per_day=1234.0,
        breakout_ratio=ratio,
        growth_basis=basis,
        rank_kind=kind,
        is_creator_collab=False,
        key_takeaway="샘플 요약",
    )


def test_breakout_slide_marks_posts_outside_cumulative_top() -> None:
    top = [_post(1, kind="TOP", ratio=3.0)]
    breakout = [_post(1, kind="BREAKOUT", ratio=3.0), _post(7, kind="BREAKOUT", ratio=8.5)]
    slide = build_breakout_slide(
        project=_project(),
        section_code=SectionCode.OWN.value,
        order=1,
        slide_type="OWN_SNS_BREAKOUT",
        title="급성장",
        scope_label="자사",
        breakout_posts=breakout,
        top_posts=top,
        asset_by_id={},
    )
    assert slide is not None
    cards = [a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD"]
    assert [c["title"] for c in cards] == [f"급성장 1 | {BRAND}", f"급성장 2 | {BRAND}"]
    assert cards[0]["metadata"]["outside_cumulative_top"] is True  # 배수 높은 7번이 먼저, TOP 5 밖
    assert cards[1]["metadata"]["outside_cumulative_top"] is False
    assert cards[0]["caption"].startswith("평소 대비 8.5배")
    assert "틱톡" in slide.headcopy and "누적 TOP 5 밖 급성장 1건" in slide.headcopy
    assert "누적 TOP 5 밖" in slide.bullets_json[0]["claim"]
    assert slide.bullets_json[0]["source_url"] == "https://example.com/tiktok/7"


def test_breakout_caption_follows_account_basis() -> None:
    from app.services.deck_sections import format_breakout_caption

    # 사진·영상이 섞인 계정은 반응 기준 — 조회수가 있는 게시물도 '일평균 반응' 으로 적는다
    assert "일평균 반응" in format_breakout_caption(_post(1, kind="BREAKOUT", ratio=3.0, basis="reactions"))
    assert "일평균 조회" in format_breakout_caption(_post(1, kind="BREAKOUT", ratio=3.0, basis="views"))


def test_breakout_slide_skipped_without_posts() -> None:
    slide = build_breakout_slide(
        project=_project(),
        section_code=SectionCode.OWN.value,
        order=1,
        slide_type="OWN_SNS_BREAKOUT",
        title="급성장",
        scope_label="자사",
        breakout_posts=[_post(1, kind="BREAKOUT", ratio=None)],
        top_posts=[],
        asset_by_id={},
    )
    assert slide is None


def test_own_section_places_breakout_after_sns_top5() -> None:
    slides, _ = build_own_section_slides(
        project=_project(),
        sources=[],
        facts_by_sec={},
        own_dl=[],
        own_sns=[_post(1, kind="TOP", ratio=1.0)],
        collab_sns=[],
        profile_sources=[],
        asset_by_id={},
        start_order=1,
        own_breakout=[_post(9, kind="BREAKOUT", ratio=4.0)],
    )
    types = [s.slide_type for s in slides]
    assert types.index("OWN_SNS_BREAKOUT") == types.index("OWN_CREATOR_COLLABS") - 1
    assert types.index("OWN_SNS_BREAKOUT") > types.index("OWN_SNS_TOP5")


# ── API ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sns_top5_api_separates_breakout_posts(async_client, test_session_factory) -> None:
    async with test_session_factory() as session:
        proj = _project()
        proj.competitors = []
        session.add(proj)
        session.add_all([_post(1, kind="TOP", ratio=1.2), _post(8, kind="BREAKOUT", ratio=5.0)])
        await session.commit()

    res = await async_client.get(f"/api/v1/projects/{PID}/sns-top5")
    assert res.status_code == 200
    body = res.json()
    assert [p["rank_kind"] for p in body["own_top_posts"]] == ["TOP"]
    assert body["own_top_posts"][0]["shares"] == 4
    assert len(body["breakout_posts"]) == 1
    bo = body["breakout_posts"][0]
    assert bo["breakout_ratio"] == 5.0 and bo["views_per_day"] == 1234.0
    assert bo["growth_basis"] == "views"


def test_breakout_records_add_raw_source_only_outside_top5() -> None:
    from app.services.collection_orchestrator import _breakout_records

    posts = [_raw(i, 1000) for i in range(1, 6)] + [_raw(10, 5000), _raw(11, 3000)]
    breakout = SnsRankingService.rank_breakout_posts(
        posts=posts, period_start=PERIOD[0], period_end=PERIOD[1], now=NOW
    )
    top5 = [{"post_url": "https://example.com/tiktok/10"}]
    raw_items, entities = _breakout_records(
        project=_project(),
        section_code=SectionCode.OWN.value,
        owner_type="OWN",
        brand_label=BRAND,
        platform="TIKTOK",
        handle="samplecos",
        account_url="https://example.com/tiktok",
        followers=100,
        breakout=breakout,
        top5=top5,
    )
    assert [e.rank_kind for e in entities] == ["BREAKOUT", "BREAKOUT"]
    assert [e.breakout_ratio for e in entities] == [5.0, 3.0]
    assert {e.growth_basis for e in entities} == {"views"}
    # TOP 5 에 이미 있는 10번은 원문을 다시 만들지 않는다
    assert [r.source_url for r in raw_items] == ["https://example.com/tiktok/11"]
    assert raw_items[0].metadata_json["is_breakout"] is True
