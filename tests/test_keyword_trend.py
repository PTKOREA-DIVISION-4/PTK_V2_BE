"""키워드·해시태그 기반 일반 SNS 인기·급성장 콘텐츠 발굴 (#144).

브랜드·계정·키워드·수치는 모두 가상 값이다.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.models.collection import RawSourceItem, SnsPostSnapshot, SnsTopPost
from app.models.project import KeywordGroup, Project
from app.schemas.common import SummarySplitMode
from app.services.collection_orchestrator import CollectionOrchestrator
from app.services.deck_sections import build_keyword_trend_slide
from app.services.keyword_trend_service import (
    build_keyword_targets,
    is_relevant,
    is_spam_or_boosted,
    rank_keyword_posts,
    search_windows,
)

PID = "proj-keyword-01"
PERIOD = (date(2026, 10, 1), date(2026, 12, 31))
NOW = datetime(2026, 12, 11)


def _project(groups: list[KeywordGroup] | None = None) -> Project:
    proj = Project(
        id=PID,
        name="샘플 키워드 팩트북",
        brand_name="Samplecos",
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=PERIOD[0],
        period_end=PERIOD[1],
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.keyword_groups = groups or []
    proj.competitors = []
    proj.sns_accounts = []
    return proj


def _group(kind: str, keywords: list[str], hashtags: list[str] | None = None) -> KeywordGroup:
    return KeywordGroup(project_id=PID, group_type=kind, label=kind, keywords=keywords, hashtags=hashtags or [])


def _post(idx: int, caption: str, views: int, *, day: int = 1, month: int = 12, platform: str = "TIKTOK") -> dict:
    return {
        "platform": platform,
        "post_url": f"https://example.com/{platform.lower()}/{idx}",
        "caption": caption,
        "published_at": datetime(2026, month, day),
        "views": views,
        "likes": views // 50,
        "comments": 1,
        "shares": 0,
        "hashtags": [],
        "author": f"creator{idx}",
    }


# ── 검색어 고르기 ─────────────────────────────────────────────────────────


def test_keyword_targets_prefer_industry_then_own_and_derive_hashtags() -> None:
    proj = _project(
        [
            _group("COMPETITOR", ["경쟁 세럼"]),
            _group("OWN", ["샘플 세럼", "Sample Serum"]),
            _group("INDUSTRY", ["수분 세럼", "세럼 추천"]),
        ]
    )
    keywords, hashtags = build_keyword_targets(proj)
    assert keywords == ["수분 세럼", "세럼 추천", "샘플 세럼", "Sample Serum", "경쟁 세럼"]
    assert hashtags == ["수분세럼", "세럼추천", "샘플세럼"]  # 입력 해시태그가 없으면 키워드에서 공백 제거


def test_keyword_targets_use_given_hashtags_and_fallback_keywords() -> None:
    keywords, hashtags = build_keyword_targets(_project([_group("OWN", [], ["#글로우루틴"])]))
    assert hashtags == ["글로우루틴"]
    assert keywords[0] == "세럼"  # 키워드가 없으면 제품 카테고리부터


def test_search_windows_cover_period_start() -> None:
    assert search_windows(date(2026, 12, 1), date(2026, 12, 20)) == ("this-month", "this_month")
    assert search_windows(date(2026, 10, 1), date(2026, 12, 20)) == ("last-3-months", "this_year")
    assert search_windows(date(2025, 1, 1), date(2026, 12, 20)) == (None, None)


def test_relevance_requires_term_in_caption_or_hashtags() -> None:
    assert is_relevant({"caption": "오늘의 수분세럼 루틴"}, "수분 세럼")  # 공백 무시
    assert is_relevant({"caption": "routine", "hashtags": ["세럼추천"]}, "#세럼추천")
    assert not is_relevant({"caption": "another language clip"}, "수분 세럼")


# ── 정렬 ──────────────────────────────────────────────────────────────────


def test_rank_keyword_posts_filters_dedupes_and_sorts_by_daily_views() -> None:
    results = [
        (
            "수분 세럼",
            [
                _post(1, "수분 세럼 리뷰", 100000, day=1),  # 10일 → 하루 1만
                _post(2, "수분세럼 추천", 30000, day=10),  # 1일 → 하루 3만
                _post(3, "unrelated clip", 900000, day=5),  # 검색어 없음
                _post(4, "수분 세럼 예전 영상", 900000, month=6),  # 기간 밖
            ],
        ),
        ("#세럼추천", [_post(2, "수분세럼 추천 #세럼추천", 30000, day=10)]),  # 중복
    ]
    ranked = rank_keyword_posts(results, period_start=PERIOD[0], period_end=PERIOD[1], now=NOW)
    assert [p["post_url"].rsplit("/", 1)[1] for p in ranked] == ["2", "1"]
    assert ranked[0]["matched_term"] == "수분 세럼"
    assert ranked[0]["views_per_day"] == 30000.0
    assert [p["rank_order"] for p in ranked] == [1, 2]


def test_rank_keyword_posts_puts_recent_risers_first() -> None:
    posts = [_post(i, "수분 세럼", 50000, day=1) for i in range(1, 7)]
    posts.append(_post(9, "수분 세럼", 20000, day=1))
    previous = {p["post_url"]: {"views": 49000, "likes": 0, "comments": 0, "shares": 0, "captured_at": datetime(2026, 12, 9)} for p in posts}
    previous["https://example.com/tiktok/9"]["views"] = 2000  # 이틀 새 10배
    ranked = rank_keyword_posts(
        [("수분 세럼", posts)], period_start=PERIOD[0], period_end=PERIOD[1], now=NOW, previous=previous
    )
    assert ranked[0]["post_url"].endswith("/9")
    assert ranked[0]["recent_growth_ratio"] >= 2


# ── 수집 클라이언트 ───────────────────────────────────────────────────────


def _client(monkeypatch: pytest.MonkeyPatch, pages: dict[str, list[dict]]):
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "test-key")
    get_settings.cache_clear()
    client = ScrapeCreatorsClient()
    calls: list[tuple[str, dict]] = []

    async def fake_request_json(method, path, **kwargs):
        params = kwargs.get("params") or {}
        calls.append((path, params))
        n = sum(1 for c in calls if c[0] == path)
        return pages[path][n - 1]

    monkeypatch.setattr(client, "request_json", fake_request_json)
    return client, calls


def _aweme(i: int) -> dict:
    return {
        "aweme_id": str(i),
        "desc": f"수분 세럼 {i}",
        "create_time": int(datetime(2026, 12, 1).timestamp()),
        "statistics": {"play_count": 100 * i, "digg_count": i, "comment_count": 0, "share_count": 2},
        "author": {"unique_id": f"creator{i}", "follower_count": 500},
    }


@pytest.mark.asyncio
async def test_tiktok_keyword_search_pages_and_unwraps(monkeypatch: pytest.MonkeyPatch) -> None:
    client, calls = _client(
        monkeypatch,
        {
            "/v1/tiktok/search/keyword": [
                {"search_item_list": [{"aweme_info": _aweme(1)}], "cursor": 30, "has_more": 1},
                {"search_item_list": [{"aweme_info": _aweme(2)}], "cursor": 60, "has_more": 0},
            ]
        },
    )
    posts, _ = await client.search_tiktok_keyword(query="수분 세럼", date_posted="this-month")
    assert [p["views"] for p in posts] == [100, 200]
    assert posts[0]["author"] == "creator1" and posts[0]["author_followers"] == 500 and posts[0]["shares"] == 2
    assert calls[0][1] == {"query": "수분 세럼", "sort_by": "most-liked", "date_posted": "this-month"}
    assert calls[1][1]["cursor"] == 30


@pytest.mark.asyncio
async def test_youtube_search_uses_videos_only(monkeypatch: pytest.MonkeyPatch) -> None:
    client, calls = _client(
        monkeypatch,
        {
            "/v1/youtube/search": [
                {
                    "videos": [
                        {
                            "id": "abcdef123",
                            "url": "https://www.youtube.com/watch?v=abcdef123",
                            "title": "수분 세럼 비교",
                            "viewCountInt": 5000,
                            "publishedTime": "2026-12-01T00:00:00Z",
                            "channel": {"handle": "samplecreator"},
                        }
                    ],
                    "shorts": [{"id": "short1", "title": "수분 세럼", "viewCountInt": 9000}],
                }
            ]
        },
    )
    posts, _ = await client.search_youtube_videos(query="수분 세럼", upload_date="this_month")
    assert len(posts) == 1 and posts[0]["author"] == "samplecreator"
    assert calls[0][1] == {"query": "수분 세럼", "sortBy": "popular", "uploadDate": "this_month"}


# ── 수집 단계 ─────────────────────────────────────────────────────────────


class _Ctx:
    def __init__(self) -> None:
        self.logs: list[str] = []
        self.status: dict[str, str] = {}

    async def update_subtask(self, key: str, **kw) -> None:
        if kw.get("status"):
            self.status[key] = kw["status"]
        if kw.get("log_message"):
            self.logs.append(kw["log_message"])


@pytest.mark.asyncio
async def test_keyword_trend_step_saves_posts_and_survives_sns_recollect(
    test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project([_group("INDUSTRY", ["수분 세럼"])])
    async with test_session_factory() as session:
        session.add(proj)
        await session.commit()

    async def fake_tt(self, *, query, date_posted=None, sort_by="most-liked", pages=2, force_refresh=False):
        return [_post(1, "수분 세럼 루틴", 80000, day=5), _post(2, "other", 1000)], NOW

    async def fake_yt(self, *, query, upload_date=None, sort_by="popular", force_refresh=False):
        return [_post(3, "수분 세럼 비교 리뷰", 45000, day=8, platform="YOUTUBE")], NOW

    async def fake_tag(self, *, hashtag, pages=2, force_refresh=False):
        return [_post(4, "#수분세럼 데일리", 20000, day=9)], NOW

    monkeypatch.setattr(ScrapeCreatorsClient, "search_tiktok_keyword", fake_tt)
    monkeypatch.setattr(ScrapeCreatorsClient, "search_youtube_videos", fake_yt)
    monkeypatch.setattr(ScrapeCreatorsClient, "search_tiktok_hashtag", fake_tag)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    ctx = _Ctx()
    await orch._run_keyword_trend(ctx, proj, force_refresh=False)
    assert ctx.status["keyword_trend"] == "COMPLETED"

    async with test_session_factory() as session:
        posts = (await session.execute(select(SnsTopPost))).scalars().all()
        raws = (await session.execute(select(RawSourceItem))).scalars().all()
        snaps = (await session.execute(select(SnsPostSnapshot))).scalars().all()
    assert {p.rank_kind for p in posts} == {"KEYWORD"}
    assert {p.owner_type for p in posts} == {"INDUSTRY"}
    # 하루 평균 조회: 3번 1.5만(3일) > 1번 약 1.3만(6일) > 4번 1만(2일)
    assert [p.post_url.rsplit("/", 1)[1] for p in sorted(posts, key=lambda p: p.rank_order)] == ["3", "1", "4"]
    assert {r.channel for r in raws} == {"tiktok_keyword", "youtube_keyword"}
    assert all(r.section_code == "5_TREND_BENCHMARK" for r in raws)
    assert len(snaps) == 3  # 관련 게시물만 (2번 'other' 제외)
    assert "인기·급성장 3건" in ctx.logs[-1]


@pytest.mark.asyncio
async def test_sns_official_recollect_keeps_keyword_rows(test_session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.project import SnsAccount

    proj = _project()
    proj.sns_accounts = [
        SnsAccount(project_id=PID, owner_type="OWN", brand_label="Samplecos", platform="TIKTOK", handle="samplecos", account_url="https://www.tiktok.com/@samplecos")
    ]
    async with test_session_factory() as session:
        session.add(proj)
        session.add(
            SnsTopPost(project_id=PID, owner_type="INDUSTRY", brand_label="수분 세럼", platform="TIKTOK", post_url="https://example.com/k/1", caption="c", published_at=NOW, rank_kind="KEYWORD")
        )
        session.add(
            RawSourceItem(project_id=PID, section_code="5_TREND_BENCHMARK", provider="SCRAPECREATORS", channel="tiktok_keyword", title="t", content="c", source_url="https://example.com/k/1", sentiment="NEUTRAL")
        )
        await session.commit()

    async def fake_fetch(self, *, platform, handle, account_url, force_refresh=False, since=None):
        return {"platform": "TIKTOK", "followers": 1, "posts": [_post(7, "own clip", 100)], "fetched_at": NOW}

    monkeypatch.setattr(ScrapeCreatorsClient, "fetch_profile_and_posts", fake_fetch)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    await orch._run_sns_official_top5(_Ctx(), proj, force_refresh=False)

    async with test_session_factory() as session:
        kinds = [p.rank_kind for p in (await session.execute(select(SnsTopPost))).scalars().all()]
        channels = [r.channel for r in (await session.execute(select(RawSourceItem))).scalars().all()]
    assert "KEYWORD" in kinds and "TOP" in kinds
    assert "tiktok_keyword" in channels


# ── 장표 · API ────────────────────────────────────────────────────────────


def _row(idx: int, term: str, platform: str, vpd: float) -> SnsTopPost:
    return SnsTopPost(
        id=f"kw-{idx}",
        project_id=PID,
        owner_type="INDUSTRY",
        brand_label=term,
        platform=platform,
        post_url=f"https://example.com/{platform.lower()}/{idx}",
        caption=f"{term} 콘텐츠 {idx}",
        published_at=datetime(2026, 12, 1),
        views=int(vpd * 10),
        likes=10,
        comments=1,
        shares=0,
        engagement_score=0.0,
        rank_order=idx,
        views_per_day=vpd,
        growth_basis="views",
        rank_kind="KEYWORD",
        is_creator_collab=False,
        key_takeaway=f"@creator{idx} | '{term}' 검색",
    )


def test_keyword_trend_slide_cards_and_headcopy() -> None:
    slide = build_keyword_trend_slide(
        project=_project(),
        order=1,
        posts=[_row(2, "#세럼추천", "TIKTOK", 3000.0), _row(1, "수분 세럼", "YOUTUBE", 12000.0)],
        asset_by_id={},
    )
    assert slide is not None and slide.slide_type == "KEYWORD_SNS_TRENDS"
    cards = [a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD"]
    assert cards[0]["title"] == "1 | 수분 세럼 · @creator1"
    assert cards[0]["metadata"]["author"] == "creator1"
    assert cards[0]["caption"].startswith("일평균 조회 1.2만")
    assert "'수분 세럼' 유튜브" in slide.headcopy
    assert "검색어: 수분 세럼, #세럼추천" in slide.footnote


def test_spam_and_boosted_posts_are_excluded() -> None:
    contact = _post(1, "수분 세럼 🔥 01012345678 문의", 1000)
    boosted = {**_post(2, "수분 세럼 경품 추첨", 900_000), "likes": 10, "comments": 0}
    normal = _post(3, "수분 세럼 후기", 900_000)
    assert is_spam_or_boosted(contact) and is_spam_or_boosted(boosted)
    assert not is_spam_or_boosted(normal)
    no_reaction_data = {**_post(4, "수분 세럼 리뷰", 900_000, platform="YOUTUBE"), "likes": 0, "comments": 0}
    assert not is_spam_or_boosted(no_reaction_data)
    ranked = rank_keyword_posts([("수분 세럼", [contact, boosted, normal])], period_start=PERIOD[0], period_end=PERIOD[1], now=NOW)
    assert [p["post_url"].rsplit("/", 1)[1] for p in ranked] == ["3"]


def test_keyword_card_heading_has_author_and_no_official_wording() -> None:
    row = _row(1, "수분 세럼", "TIKTOK", 500.0)
    row.caption = ""
    slide = build_keyword_trend_slide(project=_project(), order=1, posts=[row], asset_by_id={})
    card = next(a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD")
    assert card["metadata"]["brand_label"] == "수분 세럼 · @creator1"
    assert card["metadata"]["matched_term"] == "수분 세럼"
    assert "공식" not in card["annotation_text"]
    assert card["annotation_text"] == "@creator1 틱톡 게시물 (본문 미기재)"


def test_keyword_card_with_hashtag_only_caption_has_no_official_wording() -> None:
    row = _row(1, "수분 세럼", "TIKTOK", 500.0)
    row.caption = "#수분세럼 #skincare"
    slide = build_keyword_trend_slide(project=_project(), order=1, posts=[row], asset_by_id={})
    card = next(a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD")
    assert card["annotation_text"] == "@creator1 틱톡 게시물 (본문 미기재)"


def test_keyword_card_without_reaction_data_does_not_claim_low_engagement() -> None:
    row = _row(1, "수분 세럼", "YOUTUBE", 98000.0)
    row.views, row.likes, row.comments = 1_300_000, 0, 0
    slide = build_keyword_trend_slide(project=_project(), order=1, posts=[row], asset_by_id={})
    card = next(a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD")
    assert "반응률" not in card["metadata"]["why_trending"]
    assert card["metadata"]["why_trending"].startswith("반응 수 미제공")


def test_keyword_trend_slide_skipped_without_posts() -> None:
    assert build_keyword_trend_slide(project=_project(), order=1, posts=[], asset_by_id={}) is None


@pytest.mark.asyncio
async def test_sns_api_lists_keyword_posts_separately(async_client, test_session_factory) -> None:
    async with test_session_factory() as session:
        session.add(_project())
        session.add(_row(1, "수분 세럼", "TIKTOK", 100.0))
        await session.commit()
    res = await async_client.get(f"/api/v1/projects/{PID}/sns-top5")
    body = res.json()
    assert res.status_code == 200
    assert body["competitor_top_posts"] == [] and body["own_top_posts"] == []
    assert [p["owner_type"] for p in body["keyword_posts"]] == ["INDUSTRY"]
    assert body["keyword_posts"][0]["brand_label"] == "수분 세럼"
