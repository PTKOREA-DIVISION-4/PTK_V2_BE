"""ScrapeCreators 인스타그램·틱톡 게시물 엔드포인트 v2/v3 전환 및 응답 정규화 (#134).

응답 구조는 ScrapeCreators 공식 스펙 예시를 따르고, 계정·수치는 모두 가상 값이다.
"""

from __future__ import annotations

import pytest

from app.integrations.scrapecreators_client import ScrapeCreatorsClient

IG_PROFILE = {"data": {"user": {"username": "sample_brand", "edge_followed_by": {"count": 1200}}}}
IG_POSTS_V2 = {
    "items": [
        {
            "code": "AbC123xyz",
            "url": "https://www.instagram.com/p/AbC123xyz/",
            "taken_at": 1767225600,  # 2026-01-01 00:00 UTC
            "caption": {"text": "샘플 신제품 출시 #샘플태그"},
            "play_count": 3000,
            "like_count": 150,
            "comment_count": 12,
            "display_uri": "https://cdn.example.com/ig-thumb.jpg",
            "is_paid_partnership": True,
        }
    ],
    "next_max_id": None,
}

TK_PROFILE = {"user": {"uniqueId": "sample_brand"}, "stats": {"followerCount": 5400}}
TK_VIDEOS_V3 = {
    "aweme_list": [
        {
            "aweme_id": "111",
            "desc": "샘플 챌린지 #샘플챌린지",
            "create_time": 1767225600,
            "url": "https://www.tiktok.com/@sample_brand/video/111",
            "statistics": {
                "play_count": 90000,
                "digg_count": 4000,
                "comment_count": 210,
                "share_count": 80,
                "collect_count": 55,
            },
            "video": {"cover": {"url_list": ["https://cdn.example.com/tk-cover.jpg"]}},
        }
    ],
    "max_cursor": "0",
}


def _client(monkeypatch: pytest.MonkeyPatch, responses: dict[str, dict]) -> tuple[ScrapeCreatorsClient, list]:
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "dummy-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    client = ScrapeCreatorsClient()
    calls: list[tuple[str, dict]] = []

    async def fake_request_json(method, path, **kwargs):
        calls.append((path, kwargs.get("params") or {}))
        return responses[path]

    monkeypatch.setattr(client, "request_json", fake_request_json)
    return client, calls


@pytest.mark.asyncio
async def test_instagram_uses_v2_posts_and_reads_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    client, calls = _client(
        monkeypatch,
        {"/v1/instagram/profile": IG_PROFILE, "/v2/instagram/user/posts": IG_POSTS_V2},
    )
    res = await client.fetch_profile_and_posts(
        platform="INSTAGRAM", handle="sample_brand", account_url="https://www.instagram.com/sample_brand/"
    )
    assert [c[0] for c in calls] == ["/v1/instagram/profile", "/v2/instagram/user/posts"]
    assert res["followers"] == 1200
    post = res["posts"][0]
    assert post["post_url"] == "https://www.instagram.com/p/AbC123xyz/"
    assert post["published_at"] is not None and post["published_at"].year == 2026
    assert (post["views"], post["likes"], post["comments"]) == (3000, 150, 12)
    assert post["thumbnail_url"] == "https://cdn.example.com/ig-thumb.jpg"
    assert post["caption"].startswith("샘플 신제품")
    assert post["is_creator_collab"] is True


@pytest.mark.asyncio
async def test_tiktok_uses_v3_videos_and_reads_nested_statistics(monkeypatch: pytest.MonkeyPatch) -> None:
    client, calls = _client(
        monkeypatch,
        {"/v1/tiktok/profile": TK_PROFILE, "/v3/tiktok/profile/videos": TK_VIDEOS_V3},
    )
    res = await client.fetch_profile_and_posts(
        platform="TIKTOK", handle="sample_brand", account_url="https://www.tiktok.com/@sample_brand"
    )
    assert calls[1] == ("/v3/tiktok/profile/videos", {"handle": "sample_brand", "sort_by": "latest"})
    assert res["followers"] == 5400
    assert len(res["posts"]) == 1
    post = res["posts"][0]
    assert (post["views"], post["likes"], post["comments"]) == (90000, 4000, 210)
    assert post["published_at"] is not None and post["published_at"].year == 2026
    assert post["post_url"] == "https://www.tiktok.com/@sample_brand/video/111"
    assert post["thumbnail_url"] == "https://cdn.example.com/tk-cover.jpg"
    assert post["hashtags"] == ["샘플챌린지"]


@pytest.mark.asyncio
async def test_tiktok_keyword_search_reads_search_item_list(monkeypatch: pytest.MonkeyPatch) -> None:
    item = TK_VIDEOS_V3["aweme_list"][0]
    client, _ = _client(
        monkeypatch,
        {
            "/v1/tiktok/search/keyword": {
                "search_item_list": [item, {"aweme_info": {**item, "aweme_id": "222"}}],
                "cursor": 0,
            }
        },
    )
    posts = await client.search_creator_collabs(platform="TIKTOK", keyword="샘플 리뷰")
    assert len(posts) == 2
    assert all(p["views"] == 90000 for p in posts)
