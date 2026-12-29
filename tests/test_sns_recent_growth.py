"""SNS 게시물 스냅샷 기반 최근 증가율·수집 깊이 확장 (#142).

브랜드·계정·수치는 모두 가상 값이다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.models.collection import SnsPostSnapshot, SnsTopPost
from app.models.project import Project, SnsAccount
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.collection_orchestrator import (
    CollectionOrchestrator,
    _previous_snapshots,
    _snapshot_rows,
)
from app.services.deck_sections import build_breakout_slide, format_breakout_caption
from app.services.sns_ranking_service import SnsRankingService

BRAND = "Samplecos"
PID = "proj-recent-01"
PERIOD = (date(2026, 9, 1), date(2026, 12, 31))
T0 = datetime(2026, 12, 1, 9, 0)
T1 = T0 + timedelta(days=2)


def _project() -> Project:
    return Project(
        id=PID,
        name="샘플 최근 증가 팩트북",
        brand_name=BRAND,
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=PERIOD[0],
        period_end=PERIOD[1],
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )


def _raw(idx: int, views: int, *, day: int = 10) -> dict:
    return {
        "platform": "TIKTOK",
        "post_url": f"https://example.com/tiktok/{idx}",
        "caption": f"sample clip {idx}",
        "published_at": datetime(2026, 11, day),
        "views": views,
        "likes": 0,
        "comments": 0,
        "shares": 0,
    }


def _snap(idx: int, views: int, at: datetime) -> SnsPostSnapshot:
    return SnsPostSnapshot(
        project_id=PID,
        platform="TIKTOK",
        owner_type="OWN",
        brand_label=BRAND,
        post_url=f"https://example.com/tiktok/{idx}",
        views=views,
        likes=0,
        comments=0,
        shares=0,
        captured_at=at,
    )


# ── 수집 깊이: 여러 쪽 받기 ────────────────────────────────────────────────


def _page(ids: list[int], ts: int, *, more: bool) -> dict:
    return {
        "aweme_list": [
            {"aweme_id": str(i), "desc": f"clip {i}", "create_time": ts, "statistics": {"play_count": 10}}
            for i in ids
        ],
        "has_more": 1 if more else 0,
        "max_cursor": 1000 + ids[-1],
    }


def _paging_client(monkeypatch: pytest.MonkeyPatch, pages: list[dict]):
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "test-key")
    get_settings.cache_clear()
    client = ScrapeCreatorsClient()
    calls: list[dict] = []

    async def fake_request_json(method, path, **kwargs):
        params = kwargs.get("params") or {}
        if path == "/v1/tiktok/profile":
            return {"stats": {"followerCount": 10}}
        calls.append(params)
        return pages[len(calls) - 1]

    monkeypatch.setattr(client, "request_json", fake_request_json)
    return client, calls


@pytest.mark.asyncio
async def test_tiktok_follows_cursor_until_no_more(monkeypatch: pytest.MonkeyPatch) -> None:
    recent = int(datetime(2026, 12, 1).timestamp())
    client, calls = _paging_client(
        monkeypatch, [_page([1, 2], recent, more=True), _page([3, 4], recent, more=False)]
    )
    res = await client.fetch_profile_and_posts(platform="TIKTOK", handle="samplecos", account_url="")
    assert len(res["posts"]) == 4
    assert calls[0] == {"handle": "samplecos", "sort_by": "latest"}
    assert calls[1] == {"handle": "samplecos", "sort_by": "latest", "max_cursor": 1002}
    assert isinstance(res["fetched_at"], datetime)


@pytest.mark.asyncio
async def test_paging_stops_once_page_is_older_than_period(monkeypatch: pytest.MonkeyPatch) -> None:
    old = int(datetime(2026, 5, 1).timestamp())
    client, calls = _paging_client(
        monkeypatch,
        [_page([1, 2], old, more=True), _page([3, 4], old, more=True), _page([5, 6], old, more=True)],
    )
    await client.fetch_profile_and_posts(
        platform="TIKTOK", handle="samplecos", account_url="", since=date(2026, 9, 1)
    )
    assert len(calls) == 1  # 첫 쪽이 이미 조사 기간 전이면 더 넘기지 않는다


def test_data_time_uses_cache_stored_time() -> None:
    client = ScrapeCreatorsClient()
    params = {"handle": "samplecos"}
    client.cache.set(client.provider_name, "/v1/twitter/user-tweets", {"method": "GET", "params": params, "json": {}}, {})
    stored = client._data_time("/v1/twitter/user-tweets", params)
    assert abs((datetime.now(timezone.utc).replace(tzinfo=None) - stored).total_seconds()) < 60


# ── 최근 증가 지표 ─────────────────────────────────────────────────────────


def test_recent_metrics_compare_with_previous_snapshot() -> None:
    posts = [_raw(i, v) for i, v in enumerate([1100, 1200, 1300, 1400, 1500, 9000], start=1)]
    previous = {
        p["post_url"]: {"views": 1000, "likes": 0, "comments": 0, "shares": 0, "captured_at": T0} for p in posts
    }
    out = SnsRankingService.annotate_growth_metrics(posts, now=T1, previous=previous)
    hot = out[-1]
    assert hot["recent_delta"] == 8000
    assert hot["recent_growth_pct"] == 800.0
    assert hot["recent_interval_hours"] == 48.0
    # 하루 평균 증가량 [50, 100, 150, 200, 250, 4000] 의 중앙값 175 대비
    assert hot["recent_growth_ratio"] == round(4000 / 175, 2)


def test_recent_ratio_needs_meaningful_growth() -> None:
    # 대부분 거의 안 늘고 한 게시물만 +1% — 절대량 차이로 '수백 배' 가 나오지 않아야 한다
    posts = [_raw(i, 100000) for i in range(1, 6)] + [_raw(6, 101000)]
    previous = {p["post_url"]: {"views": 99998, "likes": 0, "comments": 0, "shares": 0, "captured_at": T0} for p in posts}
    previous["https://example.com/tiktok/6"]["views"] = 100000
    out = SnsRankingService.annotate_growth_metrics(posts, now=T1, previous=previous)
    assert out[-1]["recent_delta"] == 1000 and out[-1]["recent_growth_pct"] == 1.0
    assert out[-1]["recent_growth_ratio"] is None


def test_recent_metrics_skip_short_interval() -> None:
    posts = [_raw(i, 2000) for i in range(1, 6)]
    previous = {
        p["post_url"]: {"views": 1000, "likes": 0, "comments": 0, "shares": 0, "captured_at": T1 - timedelta(hours=2)}
        for p in posts
    }
    out = SnsRankingService.annotate_growth_metrics(posts, now=T1, previous=previous)
    assert all(p["recent_delta"] is None for p in out)  # 6시간 미만은 최근 증가로 보지 않는다


def test_breakout_picks_recent_riser_even_if_cumulative_is_average() -> None:
    # 누적 조회는 비슷하지만 3번만 직전 수집 이후 크게 늘었다
    posts = [_raw(i, 5000) for i in range(1, 7)]
    previous = {p["post_url"]: {"views": 4800, "likes": 0, "comments": 0, "shares": 0, "captured_at": T0} for p in posts}
    previous["https://example.com/tiktok/3"]["views"] = 1000
    picked = SnsRankingService.rank_breakout_posts(
        posts=posts, period_start=PERIOD[0], period_end=PERIOD[1], now=T1, previous=previous
    )
    assert [p["post_url"] for p in picked] == ["https://example.com/tiktok/3"]
    assert picked[0]["breakout_ratio"] == 1.0 and picked[0]["recent_growth_ratio"] == 20.0


# ── 스냅샷 저장 ───────────────────────────────────────────────────────────


def test_previous_snapshot_is_latest_one_old_enough() -> None:
    history = {
        "https://example.com/tiktok/1": [
            _snap(1, 900, T1 - timedelta(hours=1)),  # 너무 최근
            _snap(1, 800, T0),
            _snap(1, 500, T0 - timedelta(days=3)),
        ]
    }
    prev = _previous_snapshots(history, T1)
    assert prev["https://example.com/tiktok/1"]["views"] == 800


def test_snapshot_rows_keep_period_posts_and_skip_same_time() -> None:
    posts = [_raw(1, 100), _raw(2, 200), {**_raw(3, 300), "published_at": datetime(2026, 5, 1)}]
    history = {"https://example.com/tiktok/2": [_snap(2, 200, T1)]}
    rows = _snapshot_rows(
        project=_project(),
        owner_type="OWN",
        brand_label=BRAND,
        platform="TIKTOK",
        posts=posts,
        fetched_at=T1,
        history=history,
    )
    # 3번은 기간 밖, 2번은 같은 시각 기록이 이미 있음(캐시 재사용)
    assert [r.post_url for r in rows] == ["https://example.com/tiktok/1"]
    assert rows[0].captured_at == T1


@pytest.mark.asyncio
async def test_second_collection_fills_recent_growth(test_session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _project()
    proj.competitors = []
    acc = SnsAccount(
        project_id=PID,
        owner_type="OWN",
        brand_label=BRAND,
        platform="TIKTOK",
        handle="samplecos",
        account_url="https://www.tiktok.com/@samplecos",
    )
    proj.sns_accounts = [acc]
    async with test_session_factory() as session:
        session.add(proj)
        await session.commit()

    state = {"at": T0, "views": [1000, 1000, 1000, 1000, 1000, 1000]}

    async def fake_fetch(self, *, platform, handle, account_url, force_refresh=False, since=None):
        return {
            "platform": "TIKTOK",
            "followers": 10,
            "posts": [_raw(i, v) for i, v in enumerate(state["views"], start=1)],
            "fetched_at": state["at"],
        }

    class _Ctx:
        async def update_subtask(self, *a, **k):
            return None

    monkeypatch.setattr(ScrapeCreatorsClient, "fetch_profile_and_posts", fake_fetch)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    await orch._run_sns_official_top5(_Ctx(), proj, force_refresh=False)

    state.update(at=T1, views=[1100, 1200, 1300, 1400, 1500, 9000])
    await orch._run_sns_official_top5(_Ctx(), proj, force_refresh=False)

    async with test_session_factory() as session:
        snaps = (await session.execute(select(SnsPostSnapshot))).scalars().all()
        posts = (await session.execute(select(SnsTopPost))).scalars().all()
    assert len(snaps) == 12  # 두 번 수집한 기록이 모두 남는다
    hot = next(p for p in posts if p.rank_kind == "BREAKOUT")
    assert hot.post_url == "https://example.com/tiktok/6"
    assert hot.recent_delta == 8000 and hot.recent_interval_hours == 48.0
    assert hot.recent_growth_ratio and hot.recent_growth_ratio > 2


# ── 장표 ──────────────────────────────────────────────────────────────────


def _post(idx: int, *, ratio: float, recent_ratio: float | None, delta: int | None) -> SnsTopPost:
    return SnsTopPost(
        id=f"bo-{idx}",
        project_id=PID,
        owner_type="OWN",
        brand_label=BRAND,
        platform="TIKTOK",
        post_url=f"https://example.com/tiktok/{idx}",
        caption=f"sample clip {idx}",
        published_at=datetime(2026, 11, 10),
        views=5000,
        likes=10,
        comments=1,
        shares=0,
        engagement_score=5000.0,
        rank_order=idx,
        views_per_day=250.0,
        breakout_ratio=ratio,
        growth_basis="views",
        recent_delta=delta,
        recent_growth_pct=400.0 if delta else None,
        recent_interval_hours=48.0 if delta else None,
        recent_growth_ratio=recent_ratio,
        rank_kind="BREAKOUT",
        is_creator_collab=False,
        key_takeaway="샘플 요약",
    )


def test_breakout_card_shows_recent_growth_when_it_leads() -> None:
    caption = format_breakout_caption(_post(1, ratio=1.0, recent_ratio=20.0, delta=4000))
    assert caption.startswith("최근 증가 20.0배")
    assert "직전 수집 대비 +4,000 (+400%)" in caption


def test_breakout_card_hides_trivial_recent_change() -> None:
    caption = format_breakout_caption(_post(1, ratio=3.0, recent_ratio=None, delta=12))
    assert "직전 수집" not in caption and "일평균 조회 250" in caption


def test_breakout_slide_orders_by_larger_ratio_and_explains_recent() -> None:
    slide = build_breakout_slide(
        project=_project(),
        section_code=SectionCode.OWN.value,
        order=1,
        slide_type="OWN_SNS_BREAKOUT",
        title="급성장",
        scope_label="자사",
        breakout_posts=[_post(1, ratio=3.0, recent_ratio=None, delta=None), _post(2, ratio=1.0, recent_ratio=9.0, delta=4000)],
        top_posts=[],
        asset_by_id={},
    )
    assert slide is not None
    cards = [a for a in slide.visual_assets_json if a["asset_type"] == "SNS_TOP5_CARD"]
    assert cards[0]["metadata"]["post_url"] == "https://example.com/tiktok/2"
    assert cards[0]["metadata"]["breakout_reason"] == "RECENT"
    assert cards[1]["metadata"]["breakout_reason"] == "CUMULATIVE"
    assert "최근 증가 9.0배" in slide.headcopy
    assert "직전 수집 대비" in slide.footnote
