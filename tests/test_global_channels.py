"""글로벌 채널 수집 1단계: X·Facebook 공식 계정, Reddit 소비자 반응 (#136).

응답 구조는 ScrapeCreators 공식 스펙 예시를 따르고, 브랜드·계정·수치는 모두 가상 값이다.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.models.collection import RawSourceItem, SnsTopPost
from app.models.project import CompetitorTarget, Project, SnsAccount
from app.schemas.common import SnsPlatform, SummarySplitMode
from app.schemas.project import SnsAccountInput, detect_sns_platform
from app.services.collection_orchestrator import (
    CollectionOrchestrator,
    REDDIT_CHANNEL,
    reddit_rows_to_sources,
)
from app.services.localization import channel_label, localize_system_tokens

BRAND = "Samplecos"
COMP = "Comparecos"

X_PROFILE = {"legacy": {"screen_name": "samplecos", "followers_count": 52000}}
X_TWEETS = {
    "tweets": [
        {
            "rest_id": "1001",
            "views": {"count": "480000", "state": "EnabledWithCount"},
            "legacy": {
                "full_text": "New serum drop #SampleGlow",
                "created_at": "Tue Oct 06 09:30:00 +0000 2026",
                "favorite_count": 3200,
                "reply_count": 140,
                "retweet_count": 410,
                "extended_entities": {"media": [{"media_url_https": "https://cdn.example.com/x-media.jpg"}]},
            },
        },
        {
            "rest_id": "1002",
            "views": {"count": "1500", "state": "EnabledWithCount"},
            "legacy": {
                "full_text": "Old teaser",
                "created_at": "Mon Jan 05 09:30:00 +0000 2026",
                "favorite_count": 10,
                "reply_count": 1,
            },
            "url": "https://x.com/samplecos/status/1002",
        },
        # 실제 응답에서 확인한 형태: 삭제된 트윗(id 만), 리트윗(좋아요 0)
        {"rest_id": "1003", "views": {"state": "Enabled"}, "url": "https://x.com/samplecos/status/1003"},
        {
            "rest_id": "1004",
            "views": {"count": "900", "state": "EnabledWithCount"},
            "legacy": {
                "full_text": "RT @partner_brand: Collab teaser",
                "created_at": "Tue Oct 06 10:00:00 +0000 2026",
                "favorite_count": 0,
                "retweeted_status_result": {"result": {}},
            },
        },
    ]
}

FB_PROFILE = {"name": "Samplecos", "followerCount": 81000, "likeCount": 79000, "isPrivate": False}
FB_PAGE_1 = {
    "posts": [
        {
            "id": "p1",
            "text": "Holiday set is here #SampleHoliday",
            "permalink": "https://www.facebook.com/reel/111/",
            "reactionCount": 900,
            "commentCount": 45,
            "videoViewCount": 33000,
            "publishTime": 1791278400,  # 2026-10-06 UTC
            "videoDetails": {"thumbnailUrl": "https://cdn.example.com/fb-thumb.jpg"},
        }
    ],
    "cursor": "next-1",
}
FB_PAGE_2 = {
    "posts": [
        {
            "id": "p2",
            "text": "Store event photos",
            "url": "https://www.facebook.com/samplecos/posts/222",
            "reactionCount": 120,
            "commentCount": 8,
            "videoViewCount": None,
            "publishTime": 1791364800,
            "image": "https://cdn.example.com/fb-photo.jpg",
        }
    ],
    "cursor": None,
}


def _client(monkeypatch: pytest.MonkeyPatch, handler) -> tuple[ScrapeCreatorsClient, list]:
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    client = ScrapeCreatorsClient()
    calls: list[tuple[str, dict]] = []

    async def fake_request_json(method, path, **kwargs):
        params = dict(kwargs.get("params") or {})
        calls.append((path, params))
        return handler(path, params)

    monkeypatch.setattr(client, "request_json", fake_request_json)
    return client, calls


def test_detect_platform_for_global_urls() -> None:
    assert detect_sns_platform("https://x.com/samplecos") == SnsPlatform.X
    assert detect_sns_platform("https://twitter.com/samplecos") == SnsPlatform.X
    assert detect_sns_platform("https://mobile.twitter.com/samplecos") == SnsPlatform.X
    assert detect_sns_platform("https://www.facebook.com/samplecos") == SnsPlatform.FACEBOOK
    assert detect_sns_platform("https://m.facebook.com/samplecos") == SnsPlatform.FACEBOOK
    assert detect_sns_platform("https://fb.com/samplecos") == SnsPlatform.FACEBOOK
    # 비슷한 도메인은 잡지 않는다
    assert detect_sns_platform("https://notx.com/samplecos") == SnsPlatform.OTHER
    # 입력 단계에서도 URL 로 자동 감지되고 handle 이 채워진다
    acc = SnsAccountInput(owner_type="OWN", brand_label=BRAND, account_url="https://x.com/samplecos")
    assert (acc.platform, acc.handle) == (SnsPlatform.X, "samplecos")


@pytest.mark.asyncio
async def test_x_profile_and_tweets_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    client, calls = _client(
        monkeypatch, lambda path, _p: X_PROFILE if path == "/v1/twitter/profile" else X_TWEETS
    )
    res = await client.fetch_profile_and_posts(
        platform="X", handle="samplecos", account_url="https://x.com/samplecos"
    )
    assert [c[0] for c in calls] == ["/v1/twitter/profile", "/v1/twitter/user-tweets"]
    assert res["followers"] == 52000
    first, second = res["posts"]  # 삭제된 트윗·리트윗은 빠진다
    assert first["post_url"] == "https://x.com/samplecos/status/1001"  # url 이 없으면 id 로 만든다
    assert first["published_at"] == datetime(2026, 10, 6, 9, 30)
    assert (first["views"], first["likes"], first["comments"]) == (480000, 3200, 140)
    assert first["thumbnail_url"] == "https://cdn.example.com/x-media.jpg"
    assert first["hashtags"] == ["SampleGlow"]
    assert second["post_url"] == "https://x.com/samplecos/status/1002"
    assert second["thumbnail_url"] == ""


@pytest.mark.asyncio
async def test_facebook_pages_through_cursor_and_normalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(path, params):
        if path == "/v1/facebook/profile":
            return FB_PROFILE
        return FB_PAGE_2 if params.get("cursor") == "next-1" else FB_PAGE_1

    client, calls = _client(monkeypatch, handler)
    url = "https://www.facebook.com/samplecos"
    res = await client.fetch_profile_and_posts(platform="FACEBOOK", handle="samplecos", account_url=url)
    assert calls == [
        ("/v1/facebook/profile", {"url": url}),
        ("/v1/facebook/profile/posts", {"url": url}),
        ("/v1/facebook/profile/posts", {"url": url, "cursor": "next-1"}),
    ]
    assert res["followers"] == 81000
    assert len(res["posts"]) == 2
    reel, photo = res["posts"]
    assert reel["post_url"] == "https://www.facebook.com/reel/111/"
    assert (reel["views"], reel["likes"], reel["comments"]) == (33000, 900, 45)
    assert reel["published_at"] is not None and reel["published_at"].date() == date(2026, 10, 6)
    assert reel["thumbnail_url"] == "https://cdn.example.com/fb-thumb.jpg"
    assert photo["views"] == 0 and photo["post_url"].endswith("/posts/222")
    assert photo["thumbnail_url"] == "https://cdn.example.com/fb-photo.jpg"


@pytest.mark.asyncio
async def test_reddit_search_keeps_only_brand_mentions(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = {
        "posts": [
            {
                "title": "Samplecos serum broke me out",
                "selftext": "Used it for two weeks, too sticky.",
                "permalink": "/r/SkincareAddiction/comments/abc/samplecos_serum/",
                "subreddit": "SkincareAddiction",
                "author": "user_a",
                "score": 152,
                "num_comments": 37,
                "created_utc": 1791278400,
            },
            {
                "title": "Best sunscreen for oily skin?",
                "selftext": "No brand mentioned here.",
                "permalink": "/r/AsianBeauty/comments/def/sunscreen/",
                "score": 20,
                "created_utc": 1791278400,
            },
            {
                "title": "Comparecos vs others",
                "permalink": "/r/AsianBeauty/comments/ghi/comparecos/",
                "score": 9,
                "created_utc": 1791278400,
            },
        ]
    }
    client, calls = _client(monkeypatch, lambda _path, _p: raw)
    rows = await client.search_reddit_posts(query=f"{BRAND} serum")
    assert calls[0] == ("/v1/reddit/search", {"query": f"{BRAND} serum", "sort": "relevance", "timeframe": "year"})
    assert rows[0]["source_url"] == "https://www.reddit.com/r/SkincareAddiction/comments/abc/samplecos_serum/"
    assert rows[0]["content"] == "Samplecos serum broke me out\nUsed it for two weeks, too sticky."
    assert rows[0]["published_at"].date() == date(2026, 10, 6)

    # 같은 글이 두 검색어에 걸려도 한 번만, 브랜드 이름이 없는 글은 버린다
    items = reddit_rows_to_sources("proj-1", [("q1", rows), ("q2", rows)], [BRAND, COMP])
    assert [i.metadata_json["brand_name"] for i in items] == [BRAND, COMP]
    first = items[0]
    assert (first.provider, first.channel, first.section_code) == ("SCRAPECREATORS", REDDIT_CHANNEL, "4_CONSUMER")
    assert first.metadata_json["subreddit"] == "SkincareAddiction"
    assert first.metadata_json["score"] == 152


def test_channel_labels_and_single_letter_key_not_replaced_in_text() -> None:
    assert channel_label("x") == "X"
    assert channel_label("x_profile") == "X 공식"
    assert channel_label("facebook") == "페이스북"
    assert channel_label("reddit") == "레딧"
    assert localize_system_tokens("가로 3 x 5 배치") == "가로 3 x 5 배치"


class _FakeCtx:
    def __init__(self) -> None:
        self.logs: list[str] = []

    async def update_subtask(self, key: str, **kw) -> None:
        if kw.get("log_message"):
            self.logs.append(kw["log_message"])


def _project() -> Project:
    proj = Project(
        id="proj-global-01",
        name="샘플 글로벌 팩트북",
        brand_name=BRAND,
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 30),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [CompetitorTarget(project_id=proj.id, brand_name=COMP, product_name="Compare Serum", display_order=0)]
    proj.sns_accounts = [
        SnsAccount(
            project_id=proj.id,
            owner_type="OWN",
            brand_label=BRAND,
            platform="X",
            account_url="https://x.com/samplecos",
            handle="samplecos",
        )
    ]
    return proj


def _reddit_item(project_id: str, url: str) -> RawSourceItem:
    return RawSourceItem(
        project_id=project_id,
        section_code="4_CONSUMER",
        provider="SCRAPECREATORS",
        channel=REDDIT_CHANNEL,
        title="Samplecos thread",
        content="Samplecos thread",
        source_url=url,
        published_at=datetime(2026, 10, 1),
        sentiment="NEUTRAL",
        review_status="PENDING",
        highlight_spans=[],
        metadata_json={"brand_name": BRAND},
    )


@pytest.mark.asyncio
async def test_sns_collection_keeps_reddit_rows_and_ranks_x_posts(
    test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project()
    async with test_session_factory() as session:
        session.add(proj)
        session.add(_reddit_item(proj.id, "https://www.reddit.com/r/a/comments/1/"))
        await session.commit()

    async def fake_fetch(self, *, platform, handle, account_url, force_refresh=False, since=None):
        assert platform == "X"
        return ScrapeCreatorsClient._normalize_x_payload(handle, X_PROFILE, X_TWEETS)

    monkeypatch.setattr(ScrapeCreatorsClient, "fetch_profile_and_posts", fake_fetch)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    await orch._run_sns_official_top5(_FakeCtx(), proj, force_refresh=False)

    async with test_session_factory() as session:
        rows = (await session.execute(select(RawSourceItem))).scalars().all()
        posts = (await session.execute(select(SnsTopPost))).scalars().all()
    channels = sorted(r.channel for r in rows)
    assert REDDIT_CHANNEL in channels  # 공식 SNS 재수집이 Reddit 반응을 지우지 않는다
    assert "x_profile" in channels and "x" in channels
    # 기간(9~11월) 안의 트윗만 TOP 에 든다
    assert [p.post_url for p in posts] == ["https://x.com/samplecos/status/1001"]
    assert posts[0].platform == "X" and posts[0].views == 480000


@pytest.mark.asyncio
async def test_reddit_collection_replaces_only_reddit_and_survives_failures(
    test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project()
    async with test_session_factory() as session:
        session.add(proj)
        session.add(_reddit_item(proj.id, "https://www.reddit.com/r/old/comments/9/"))
        await session.commit()

    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]

    # 1) 검색이 모두 실패하면 지난 자료를 남긴다
    async def failing(self, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(ScrapeCreatorsClient, "search_reddit_posts", failing)
    assert await orch._collect_reddit_voc(_FakeCtx(), proj, [BRAND, COMP], False) == []
    async with test_session_factory() as session:
        urls = [r.source_url for r in (await session.execute(select(RawSourceItem))).scalars().all()]
    assert urls == ["https://www.reddit.com/r/old/comments/9/"]

    # 2) 성공하면 Reddit 자료만 새것으로 바꾼다. 검색어는 자사 제품, 자사, 경쟁사 순
    queries: list[str] = []

    async def ok(self, *, query, timeframe="year", force_refresh=False):
        queries.append(query)
        return [
            {
                "title": f"{COMP} review",
                "content": f"{COMP} review",
                "source_url": "https://www.reddit.com/r/new/comments/2/",
                "published_at": datetime(2026, 10, 2),
            }
        ]

    monkeypatch.setattr(ScrapeCreatorsClient, "search_reddit_posts", ok)
    items = await orch._collect_reddit_voc(_FakeCtx(), proj, [BRAND, COMP], False)
    assert queries == [f"{BRAND} Sample Serum", BRAND, COMP]
    assert len(items) == 1
    async with test_session_factory() as session:
        urls = [r.source_url for r in (await session.execute(select(RawSourceItem))).scalars().all()]
    assert urls == ["https://www.reddit.com/r/new/comments/2/"]


@pytest.mark.asyncio
async def test_reddit_collection_saves_korean_translation(
    test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.integrations.anthropic_client import AnthropicClient
    from app.services.translation_service import KO_QUOTE_KEY

    proj = _project()
    async with test_session_factory() as session:
        session.add(proj)
        await session.commit()
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()

    async def ok(self, *, query, timeframe="year", force_refresh=False):
        text = f"{BRAND} serum is way too sticky for oily skin"
        return [{"title": text, "content": text, "source_url": "https://www.reddit.com/r/s/comments/7/"}]

    async def fake_complete_json(self, **kw):
        return {"translations": [{"i": 0, "ko": "지성 피부엔 너무 끈적여요"}]}

    monkeypatch.setattr(ScrapeCreatorsClient, "search_reddit_posts", ok)
    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: True)
    monkeypatch.setattr(AnthropicClient, "complete_json", fake_complete_json)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    ctx = _FakeCtx()
    await orch._collect_reddit_voc(ctx, proj, [BRAND, COMP], False)

    async with test_session_factory() as session:
        row = (await session.execute(select(RawSourceItem))).scalars().one()
    assert row.metadata_json[KO_QUOTE_KEY] == "지성 피부엔 너무 끈적여요"
    assert row.evidence_quote and "sticky" in row.evidence_quote
    assert any("한국어 번역" in log for log in ctx.logs)
