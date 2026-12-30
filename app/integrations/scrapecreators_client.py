from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.core.config import get_settings
from app.core.exceptions import ExternalApiError
from app.integrations.base_client import BaseApiClient


def _parse_relative_time_text(text: str) -> datetime | None:
    lower = text.lower().strip()
    m = re.search(r"(\d+)\s*(second|minute|hour|day|week|month|year)", lower)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2)
    days = {
        "second": 0,
        "minute": 0,
        "hour": 0,
        "day": val,
        "week": val * 7,
        "month": val * 30,
        "year": val * 365,
    }.get(unit, 0)
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None)


# Facebook 게시물 목록은 한 번에 3개씩만 와서 몇 쪽 넘겨 본다 (쪽당 1크레딧)
FACEBOOK_POST_PAGES = 4
# 인스타그램(쪽당 12)·틱톡(쪽당 10)·유튜브(쪽당 30) — 계정당 약 50건까지 (쪽당 1크레딧).
# 조사 기간 시작일보다 오래된 쪽에 닿으면 그 전에 멈춘다.
INSTAGRAM_POST_PAGES = 4
TIKTOK_POST_PAGES = 5
YOUTUBE_VIDEO_PAGES = 2

_HASHTAG_RE = re.compile(r"#([0-9A-Za-z가-힣_]{2,24})")


def _to_int(value: Any) -> int:
    """'4710824' 같은 문자열 수치도 정수로. 못 읽으면 0."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        digits = value.replace(",", "").strip()
        return int(digits) if digits.isdigit() else 0
    return 0


def _from_unix(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)
    return None


def _parse_x_time(value: Any) -> datetime | None:
    """X created_at: 'Thu Sep 12 00:08:39 +0000 2024'."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def _first_image(post: dict[str, Any]) -> str:
    """Facebook 사진 게시물: image (문자열) 또는 images[0]."""
    image = post.get("image")
    if isinstance(image, str) and image:
        return image
    images = post.get("images")
    if isinstance(images, list) and images and isinstance(images[0], str):
        return images[0]
    return ""


def _first_candidate_url(value: Any) -> str:
    """image_versions2 {"candidates": [{"url"}]} · TikTok cover {"url_list": [...]} 에서 첫 이미지 URL."""
    if not isinstance(value, dict):
        return ""
    candidates = value.get("candidates")
    if isinstance(candidates, list):
        for c in candidates:
            if isinstance(c, dict) and c.get("url"):
                return str(c["url"])
    url_list = value.get("url_list")
    if isinstance(url_list, list) and url_list:
        return str(url_list[0])
    return ""


class ScrapeCreatorsClient(BaseApiClient):
    """ScrapeCreators API client for official SNS metrics, period TOP 5 posts, and creator collabs."""

    provider_name = "scrapecreators"

    def __init__(self) -> None:
        settings = get_settings()
        super().__init__(
            base_url=settings.SCRAPECREATORS_BASE_URL,
            max_concurrency=settings.MAX_CONCURRENT_SCRAPECREATORS,
        )
        self.api_key = settings.SCRAPECREATORS_API_KEY.strip()

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ExternalApiError(
                provider=self.provider_name,
                code="API_KEY_NOT_CONFIGURED",
                message="SCRAPECREATORS_API_KEY 환경변수가 설정되어 있지 않습니다.",
                user_action_hint="backend/.env에 SCRAPECREATORS_API_KEY를 설정해 주세요.",
                retryable=False,
            )
        return {"x-api-key": self.api_key}

    def _data_time(self, path: str, params: dict[str, Any]) -> datetime:
        """응답 수치의 시각 — 캐시를 재사용했으면 캐시 저장 시각, 아니면 지금 (UTC, tz 없음)."""
        stored = self.cache.stored_at(
            self.provider_name, path, {"method": "GET", "params": params, "json": {}}
        )
        if stored:
            return datetime.fromtimestamp(stored, tz=timezone.utc).replace(tzinfo=None)
        return datetime.now(timezone.utc).replace(tzinfo=None)

    async def _fetch_post_pages(
        self,
        *,
        platform: str,
        path: str,
        base_params: dict[str, Any],
        list_key: str,
        cursor_param: str,
        next_cursor: Any,
        max_pages: int,
        since: date | None,
        headers: dict[str, str],
        force_refresh: bool,
    ) -> tuple[dict[str, Any], datetime]:
        """게시물 목록을 여러 쪽 받아 한 응답처럼 합친다. 쪽 대부분이 since 이전이면 멈춘다."""
        merged: dict[str, Any] = {}
        items: list[dict[str, Any]] = []
        times: list[datetime] = []
        params = dict(base_params)
        for _ in range(max(1, max_pages)):
            page = await self.request_json(
                "GET", path, headers=headers, params=params, force_refresh=force_refresh
            )
            times.append(self._data_time(path, params))
            if not merged:
                merged = dict(page)
            page_items = [i for i in (page.get(list_key) or []) if isinstance(i, dict)]
            items.extend(page_items)
            cursor = next_cursor(page)
            if not cursor or not page_items:
                break
            if since is not None:
                dates = [self._normalize_post(platform, i).get("published_at") for i in page_items]
                older = sum(1 for d in dates if d is not None and d.date() < since)
                # 고정 게시물처럼 오래된 글이 한두 개 섞여도 멈추지 않도록 '대부분'일 때만 멈춘다
                if older * 2 > len(page_items):
                    break
            params = {**base_params, cursor_param: cursor}
        merged[list_key] = items
        return merged, min(times)

    async def fetch_profile_and_posts(
        self,
        *,
        platform: str,
        handle: str,
        account_url: str,
        force_refresh: bool = False,
        since: date | None = None,
    ) -> dict[str, Any]:
        """공식 계정 규모 + 최근 게시물. 결과의 fetched_at 은 게시물 수치의 시각이다."""
        headers = self._headers()
        plat = platform.upper()
        if plat == "INSTAGRAM":
            profile = await self.request_json(
                "GET",
                "/v1/instagram/profile",
                headers=headers,
                params={"handle": handle},
                force_refresh=force_refresh,
            )
            posts, fetched_at = await self._fetch_post_pages(
                platform="INSTAGRAM",
                path="/v2/instagram/user/posts",
                base_params={"handle": handle},
                list_key="items",
                cursor_param="next_max_id",
                next_cursor=lambda pg: pg.get("next_max_id") if pg.get("more_available") else None,
                max_pages=INSTAGRAM_POST_PAGES,
                since=since,
                headers=headers,
                force_refresh=force_refresh,
            )
            return {**self._normalize_payload("INSTAGRAM", profile, posts), "fetched_at": fetched_at}
        if plat == "YOUTUBE":
            channel = await self.request_json(
                "GET",
                "/v1/youtube/channel",
                headers=headers,
                params={"handle": handle, "url": account_url},
                force_refresh=force_refresh,
            )
            videos, fetched_at = await self._fetch_post_pages(
                platform="YOUTUBE",
                path="/v1/youtube/channel-videos",
                base_params={"handle": handle, "url": account_url},
                list_key="videos",
                cursor_param="continuationToken",
                next_cursor=lambda pg: pg.get("continuationToken") or None,
                max_pages=YOUTUBE_VIDEO_PAGES,
                since=since,
                headers=headers,
                force_refresh=force_refresh,
            )
            return {**self._normalize_payload("YOUTUBE", channel, videos), "fetched_at": fetched_at}
        if plat == "TIKTOK":
            profile = await self.request_json(
                "GET",
                "/v1/tiktok/profile",
                headers=headers,
                params={"handle": handle},
                force_refresh=force_refresh,
            )
            videos, fetched_at = await self._fetch_post_pages(
                platform="TIKTOK",
                path="/v3/tiktok/profile/videos",
                base_params={"handle": handle, "sort_by": "latest"},
                list_key="aweme_list",
                cursor_param="max_cursor",
                next_cursor=lambda pg: pg.get("max_cursor") if pg.get("has_more") else None,
                max_pages=TIKTOK_POST_PAGES,
                since=since,
                headers=headers,
                force_refresh=force_refresh,
            )
            return {**self._normalize_payload("TIKTOK", profile, videos), "fetched_at": fetched_at}
        if plat == "X":
            profile = await self.request_json(
                "GET",
                "/v1/twitter/profile",
                headers=headers,
                params={"handle": handle},
                force_refresh=force_refresh,
            )
            tweets = await self.request_json(
                "GET",
                "/v1/twitter/user-tweets",
                headers=headers,
                params={"handle": handle},
                force_refresh=force_refresh,
            )
            return {
                **self._normalize_x_payload(handle, profile, tweets),
                "fetched_at": self._data_time("/v1/twitter/user-tweets", {"handle": handle}),
            }
        if plat == "FACEBOOK":
            profile = await self.request_json(
                "GET",
                "/v1/facebook/profile",
                headers=headers,
                params={"url": account_url},
                force_refresh=force_refresh,
            )
            fb_posts: list[dict[str, Any]] = []
            fb_times: list[datetime] = []
            cursor: str | None = None
            for _ in range(FACEBOOK_POST_PAGES):
                params: dict[str, Any] = {"url": account_url}
                if cursor:
                    params["cursor"] = cursor
                page = await self.request_json(
                    "GET",
                    "/v1/facebook/profile/posts",
                    headers=headers,
                    params=params,
                    force_refresh=force_refresh,
                )
                fb_times.append(self._data_time("/v1/facebook/profile/posts", params))
                fb_posts.extend(p for p in (page.get("posts") or []) if isinstance(p, dict))
                cursor = page.get("cursor") or None
                if not cursor:
                    break
            return {
                **self._normalize_facebook_payload(profile, fb_posts),
                "fetched_at": min(fb_times) if fb_times else datetime.now(timezone.utc).replace(tzinfo=None),
            }

        raise ExternalApiError(
            provider=self.provider_name,
            code="UNSUPPORTED_PLATFORM",
            message=f"ScrapeCreators 미지원 플랫폼입니다: {platform}",
            retryable=False,
        )

    async def search_creator_collabs(
        self,
        *,
        platform: str,
        keyword: str,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        headers = self._headers()
        plat = platform.upper()
        if plat == "TIKTOK":
            raw = await self.request_json(
                "GET",
                "/v1/tiktok/search/keyword",
                headers=headers,
                params={"query": keyword, "keyword": keyword},
                force_refresh=force_refresh,
            )
            items = (
                raw.get("search_item_list")
                or raw.get("items")
                or raw.get("data")
                or raw.get("videos")
                or []
            )
            # 예전 응답은 검색 결과를 aweme_info 로 한 번 더 감싸기도 한다
            items = [
                (item.get("aweme_info") if isinstance(item.get("aweme_info"), dict) else item)
                for item in items
                if isinstance(item, dict)
            ]
            return [
                self._normalize_post("TIKTOK", item)
                for item in items
                if isinstance(item, dict)
            ]

        # Default & YOUTUBE: /v1/youtube/search returns videos + shorts with query=
        raw = await self.request_json(
            "GET",
            "/v1/youtube/search",
            headers=headers,
            params={"query": keyword},
            force_refresh=force_refresh,
        )
        items = list(raw.get("videos") or []) + list(raw.get("shorts") or []) + list(raw.get("items") or [])
        return [
            self._normalize_post("YOUTUBE", item)
            for item in items
            if isinstance(item, dict)
        ]

    async def search_tiktok_keyword(
        self,
        *,
        query: str,
        date_posted: str | None = None,
        sort_by: str = "most-liked",
        pages: int = 2,
        force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], datetime]:
        """틱톡 키워드 검색 (쪽당 약 30건, 1크레딧). date_posted: yesterday|this-week|this-month|last-3-months|last-6-months."""
        base: dict[str, Any] = {"query": query, "sort_by": sort_by}
        if date_posted:
            base["date_posted"] = date_posted
        raw, fetched_at = await self._fetch_post_pages(
            platform="TIKTOK",
            path="/v1/tiktok/search/keyword",
            base_params=base,
            list_key="search_item_list",
            cursor_param="cursor",
            next_cursor=lambda pg: pg.get("cursor") if str(pg.get("has_more") or "0") not in {"0", "False", "false"} else None,
            max_pages=pages,
            since=None,
            headers=self._headers(),
            force_refresh=force_refresh,
        )
        items = [
            (i.get("aweme_info") if isinstance(i.get("aweme_info"), dict) else i)
            for i in raw.get("search_item_list") or []
            if isinstance(i, dict)
        ]
        return [self._normalize_post("TIKTOK", i) for i in items], fetched_at

    async def search_tiktok_hashtag(
        self,
        *,
        hashtag: str,
        pages: int = 2,
        force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], datetime]:
        """틱톡 해시태그 검색 (쪽당 약 20건, 1크레딧). 날짜 필터가 없어 기간은 받은 뒤 거른다."""
        raw, fetched_at = await self._fetch_post_pages(
            platform="TIKTOK",
            path="/v1/tiktok/search/hashtag",
            base_params={"hashtag": hashtag.lstrip("#")},
            list_key="aweme_list",
            cursor_param="cursor",
            next_cursor=lambda pg: pg.get("cursor") if str(pg.get("has_more") or "0") not in {"0", "False", "false"} else None,
            max_pages=pages,
            since=None,
            headers=self._headers(),
            force_refresh=force_refresh,
        )
        return [self._normalize_post("TIKTOK", i) for i in raw.get("aweme_list") or [] if isinstance(i, dict)], fetched_at

    async def search_youtube_videos(
        self,
        *,
        query: str,
        upload_date: str | None = None,
        sort_by: str = "popular",
        force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], datetime]:
        """유튜브 검색 1쪽 (영상 약 16건, 1크레딧). upload_date: today|this_week|this_month|this_year.

        쇼츠 결과는 게시 시각이 없어 조사 기간을 확인할 수 없으므로 영상만 쓴다.
        """
        params: dict[str, Any] = {"query": query, "sortBy": sort_by}
        if upload_date:
            params["uploadDate"] = upload_date
        raw = await self.request_json(
            "GET", "/v1/youtube/search", headers=self._headers(), params=params, force_refresh=force_refresh
        )
        posts = [self._normalize_post("YOUTUBE", v) for v in raw.get("videos") or [] if isinstance(v, dict)]
        return posts, self._data_time("/v1/youtube/search", params)

    async def search_reddit_posts(
        self,
        *,
        query: str,
        timeframe: str = "year",
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Reddit 전체 검색 (게시글). 해외 커뮤니티 소비자 반응용."""
        raw = await self.request_json(
            "GET",
            "/v1/reddit/search",
            headers=self._headers(),
            params={"query": query, "sort": "relevance", "timeframe": timeframe},
            force_refresh=force_refresh,
        )
        out: list[dict[str, Any]] = []
        for post in raw.get("posts") or []:
            if not isinstance(post, dict):
                continue
            title = str(post.get("title") or "").strip()
            body = str(post.get("selftext") or "").strip()
            permalink = str(post.get("permalink") or "").strip()
            url = (
                f"https://www.reddit.com{permalink}"
                if permalink.startswith("/")
                else str(post.get("url") or "").strip()
            )
            if not title or not url:
                continue
            out.append(
                {
                    "title": title,
                    "content": f"{title}\n{body}".strip() if body else title,
                    "source_url": url,
                    "author": str(post.get("author") or "")[:160],
                    "subreddit": str(post.get("subreddit") or ""),
                    "score": _to_int(post.get("score") or post.get("ups")),
                    "num_comments": _to_int(post.get("num_comments")),
                    "published_at": _from_unix(post.get("created_utc") or post.get("created")),
                }
            )
        return out

    async def fetch_youtube_transcript(
        self,
        *,
        video_url: str,
        force_refresh: bool = False,
        max_chars: int = 800,
    ) -> str:
        """Best-effort YouTube transcript fetch so video summaries reflect spoken content, not just title/thumbnail."""
        if not video_url or "youtu" not in video_url.lower():
            return ""
        try:
            raw = await self.request_json(
                "GET",
                "/v1/youtube/video/transcript",
                headers=self._headers(),
                params={"url": video_url},
                force_refresh=force_refresh,
            )
        except Exception:
            return ""
        if not isinstance(raw, dict):
            return ""
        text = raw.get("transcript_only_text") or raw.get("text") or ""
        if not text and isinstance(raw.get("transcript"), list):
            parts = [str(seg.get("text") or "").strip() for seg in raw["transcript"] if isinstance(seg, dict)]
            text = " ".join(p for p in parts if p)
        return re.sub(r"\s+", " ", str(text or "")).strip()[:max_chars]

    def _normalize_payload(
        self, platform: str, profile: dict[str, Any], posts_raw: dict[str, Any]
    ) -> dict[str, Any]:
        profile_data = (
            profile.get("data", {}).get("user", profile.get("data", profile))
            if isinstance(profile.get("data"), dict)
            else profile
        )
        followers = (
            profile_data.get("follower_count")
            or profile_data.get("followers")
            or profile_data.get("subscriberCount")
            or (profile_data.get("edge_followed_by") or {}).get("count")
            # TikTok /v1/tiktok/profile: {"user": {...}, "stats": {"followerCount": ...}}
            or (profile.get("stats") or {}).get("followerCount")
            or 0
        )
        raw_items = (
            list(posts_raw.get("items") or [])
            + list(posts_raw.get("posts") or [])
            + list(posts_raw.get("videos") or [])
            + list(posts_raw.get("shorts") or [])
            # TikTok /v3/tiktok/profile/videos
            + list(posts_raw.get("aweme_list") or [])
            + (
                list(posts_raw.get("data") or [])
                if isinstance(posts_raw.get("data"), list)
                else []
            )
        )
        normalized_posts = [
            self._normalize_post(platform, item)
            for item in raw_items
            if isinstance(item, dict)
        ]
        return {
            "platform": platform,
            "followers": int(followers or 0),
            "posts": normalized_posts,
        }

    @staticmethod
    def _normalize_x_payload(
        handle: str, profile: dict[str, Any], tweets_raw: dict[str, Any]
    ) -> dict[str, Any]:
        legacy_profile = profile.get("legacy") if isinstance(profile.get("legacy"), dict) else {}
        followers = _to_int(legacy_profile.get("followers_count") or profile.get("followers_count"))
        posts: list[dict[str, Any]] = []
        for tw in tweets_raw.get("tweets") or []:
            if not isinstance(tw, dict):
                continue
            legacy = tw.get("legacy") if isinstance(tw.get("legacy"), dict) else tw
            text = str(legacy.get("full_text") or legacy.get("text") or "")
            if not text and not legacy.get("created_at"):
                continue  # 삭제·비공개 트윗은 id 만 온다
            if legacy.get("retweeted_status_result") or text.startswith("RT @"):
                continue  # 리트윗은 다른 계정 콘텐츠라 공식 계정 TOP 에서 뺀다 (좋아요도 0 으로 온다)
            tweet_id = str(tw.get("rest_id") or legacy.get("id_str") or "")
            post_url = str(tw.get("url") or "") or (
                f"https://x.com/{handle}/status/{tweet_id}" if tweet_id else ""
            )
            views_raw = tw.get("views")
            views = _to_int(views_raw.get("count") if isinstance(views_raw, dict) else views_raw)
            media = (
                (legacy.get("extended_entities") or {}).get("media")
                or (legacy.get("entities") or {}).get("media")
                or []
            )
            thumb = ""
            if isinstance(media, list) and media and isinstance(media[0], dict):
                thumb = str(media[0].get("media_url_https") or "")
            posts.append(
                {
                    "platform": "X",
                    "post_url": post_url,
                    "caption": text,
                    "published_at": _parse_x_time(legacy.get("created_at")),
                    "views": views,
                    "likes": _to_int(legacy.get("favorite_count")),
                    "comments": _to_int(legacy.get("reply_count")),
                    # X 의 공유 = 리트윗 + 인용
                    "shares": _to_int(legacy.get("retweet_count")) + _to_int(legacy.get("quote_count")),
                    "thumbnail_url": thumb,
                    "is_creator_collab": False,
                    "hashtags": _HASHTAG_RE.findall(text)[:8],
                }
            )
        return {"platform": "X", "followers": followers, "posts": posts}

    @staticmethod
    def _normalize_facebook_payload(
        profile: dict[str, Any], posts_raw: list[dict[str, Any]]
    ) -> dict[str, Any]:
        followers = _to_int(profile.get("followerCount") or profile.get("likeCount"))
        posts: list[dict[str, Any]] = []
        for post in posts_raw:
            text = str(post.get("text") or "")
            video = post.get("videoDetails") if isinstance(post.get("videoDetails"), dict) else {}
            posts.append(
                {
                    "platform": "FACEBOOK",
                    "post_url": str(post.get("permalink") or post.get("url") or ""),
                    "caption": text,
                    "published_at": _from_unix(post.get("publishTime")),
                    "views": _to_int(post.get("videoViewCount")),
                    # 공개 목록은 반응 합계만 준다 (좋아요·하트 등 전체)
                    "likes": _to_int(post.get("reactionCount")),
                    "comments": _to_int(post.get("commentCount")),
                    "shares": _to_int(post.get("share_count") or post.get("shareCount")),
                    "thumbnail_url": str(video.get("thumbnailUrl") or _first_image(post)),
                    "is_creator_collab": bool(post.get("is_paid_partnership")),
                    "hashtags": _HASHTAG_RE.findall(text)[:8],
                }
            )
        return {"platform": "FACEBOOK", "followers": followers, "posts": posts}

    @staticmethod
    def _normalize_post(platform: str, item: dict[str, Any]) -> dict[str, Any]:
        node = item.get("node") if isinstance(item.get("node"), dict) else item
        # TikTok v3 · 검색 결과는 수치를 statistics 안에 중첩해서 준다
        stats = node.get("statistics") if isinstance(node.get("statistics"), dict) else {}

        ts_raw = (
            node.get("published_at")
            or node.get("taken_at")
            or node.get("taken_at_timestamp")
            or node.get("publishedTime")
            or node.get("createTime")
            or node.get("create_time")
            or node.get("created_at")
        )
        published_at: datetime | None = None
        if isinstance(ts_raw, (int, float)):
            published_at = datetime.fromtimestamp(ts_raw, tz=timezone.utc).replace(tzinfo=None)
        elif isinstance(ts_raw, str):
            try:
                published_at = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                published_at = _parse_relative_time_text(ts_raw)

        if published_at is None and isinstance(node.get("publishedTimeText"), str):
            published_at = _parse_relative_time_text(node["publishedTimeText"])

        # Extract Instagram GraphQL caption if nested, or enrich YouTube title + description
        caption = node.get("caption") or node.get("title") or node.get("desc") or ""
        if isinstance(caption, dict):
            caption = caption.get("text") or ""
        if not caption and isinstance(node.get("edge_media_to_caption"), dict):
            edges = node["edge_media_to_caption"].get("edges") or []
            if edges and isinstance(edges[0], dict):
                caption = ((edges[0].get("node") or {}).get("text")) or ""

        if platform.upper() == "YOUTUBE":
            yt_desc = node.get("description") or node.get("descriptionSnippet") or ""
            if isinstance(yt_desc, dict):
                yt_desc = yt_desc.get("simpleText") or ""
            if isinstance(yt_desc, list):
                yt_desc = " ".join(str(x.get("text") or "") for x in yt_desc if isinstance(x, dict))
            yt_desc_str = str(yt_desc).strip()
            if yt_desc_str and yt_desc_str not in str(caption):
                caption = f"{caption} — {yt_desc_str}" if caption else yt_desc_str

        shortcode = node.get("shortcode")
        post_url = node.get("url") or node.get("permalink") or node.get("link") or ""
        if not post_url and shortcode and platform.upper() == "INSTAGRAM":
            post_url = f"https://www.instagram.com/p/{shortcode}/"
        if not post_url and platform.upper() == "YOUTUBE":
            raw_vid = str(node.get("videoId") or node.get("id") or "").strip()
            if raw_vid and len(raw_vid) >= 6:
                post_url = f"https://www.youtube.com/watch?v={raw_vid}"

        views = (
            node.get("video_play_count")
            or node.get("play_count")
            or node.get("view_count")
            or node.get("video_view_count")
            or node.get("views")
            or node.get("viewCountInt")
            or node.get("playCount")
            or stats.get("play_count")
            or 0
        )
        likes = (
            node.get("like_count")
            or node.get("likeCountInt")
            or node.get("likes")
            or node.get("diggCount")
            or (node.get("edge_media_preview_like") or {}).get("count")
            or stats.get("digg_count")
            or 0
        )
        comments = (
            node.get("comment_count")
            or node.get("commentCountInt")
            or node.get("comments")
            or (node.get("edge_media_to_parent_comment") or {}).get("count")
            or (node.get("edge_media_preview_comment") or {}).get("count")
            or stats.get("comment_count")
            or 0
        )
        shares = (
            node.get("share_count")
            or node.get("shareCount")
            or stats.get("share_count")
            or 0
        )
        raw_thumb = (
            node.get("thumbnail_url")
            or node.get("display_url")
            or node.get("thumbnail_src")
            or node.get("thumbnail")
            or node.get("thumbnails")
            or node.get("cover")
            or node.get("display_uri")
            or _first_candidate_url(node.get("image_versions2"))
            or _first_candidate_url((node.get("video") or {}).get("cover") if isinstance(node.get("video"), dict) else None)
            or ""
        )
        if isinstance(raw_thumb, dict):
            thumb = raw_thumb.get("url") or _first_candidate_url(raw_thumb) or ""
        elif isinstance(raw_thumb, list) and raw_thumb:
            first_t = raw_thumb[-1]
            thumb = first_t.get("url", "") if isinstance(first_t, dict) else str(first_t)
        else:
            thumb = str(raw_thumb or "")

        if not thumb and platform.upper() == "YOUTUBE":
            vid = str(node.get("videoId") or node.get("id") or "").strip()
            if not vid and post_url:
                m = re.search(r"(?:v=|/shorts/|youtu\.be/)([A-Za-z0-9_-]{6,})", str(post_url))
                if m:
                    vid = m.group(1)
            if vid:
                thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

        coauthors = node.get("coauthor_producers") or []
        is_collab = bool(
            node.get("is_paid_partnership")
            or node.get("is_ad")
            or (isinstance(coauthors, list) and len(coauthors) > 0)
        )
        hashtags = re.findall(r"#([0-9A-Za-z가-힣_]{2,24})", str(caption))
        # 게시자 — 키워드 검색 결과처럼 공식 계정이 아닌 게시물에서 누가 올렸는지 보여 준다
        author_node = node.get("author") if isinstance(node.get("author"), dict) else {}
        channel_node = node.get("channel") if isinstance(node.get("channel"), dict) else {}
        owner_node = node.get("owner") if isinstance(node.get("owner"), dict) else {}
        author = str(
            author_node.get("unique_id")
            or channel_node.get("handle")
            or channel_node.get("title")
            or owner_node.get("username")
            or ""
        )
        author_followers = _to_int(author_node.get("follower_count"))

        return {
            "platform": platform,
            "post_url": post_url,
            "caption": str(caption),
            "published_at": published_at,
            "views": int(views or 0),
            "likes": int(likes or 0),
            "comments": int(comments or 0),
            "shares": _to_int(shares),
            "thumbnail_url": str(thumb),
            "is_creator_collab": is_collab,
            "hashtags": hashtags[:8],
            "author": author,
            "author_followers": author_followers,
        }
