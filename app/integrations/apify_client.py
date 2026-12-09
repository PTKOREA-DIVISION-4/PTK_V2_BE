from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.core.exceptions import ExternalApiError
from app.integrations.base_client import BaseApiClient

APIFY_POLL_TIMEOUT_SECONDS = 240.0
APIFY_POLL_INTERVAL_SECONDS = 3.0


COMMUNITY_DOMAIN_MAP: dict[str, str] = {
    "dcinside": "site:gall.dcinside.com",
    "fmkorea": "site:fmkorea.com",
    "theqoo": "site:theqoo.net",
    "clien": "site:clien.net",
    "naver_blog": "site:blog.naver.com",
    "naver_cafe": "site:cafe.naver.com",
}



# 기본 수집량. Google 검색은 한 쪽에 10건 안팎이라 쪽 수로 양을 늘린다.
VOC_PAGES_PER_QUERY = 2
VOC_MAX_QUERIES = 10
VOC_MAX_EXTRA_QUERIES = 8
NEWS_PAGES_PER_QUERY = 2
NEWS_MAX_BRANDS = 5


def _match_brand(brands: list[str], text: str, search_query: str) -> str:
    """결과 본문에 나온 브랜드를 우선, 없으면 검색어의 브랜드, 그래도 없으면 첫 브랜드."""
    for b in brands:
        if b in text:
            return b
    for b in brands:
        if b in search_query:
            return b
    return brands[0]

class ApifyClient(BaseApiClient):
    """Apify Actor client for Korean communities, blogs/cafes, reviews, and video/web screenshots."""

    provider_name = "apify"

    def __init__(self) -> None:
        settings = get_settings()
        super().__init__(
            base_url=settings.APIFY_BASE_URL,
            max_concurrency=settings.MAX_CONCURRENT_APIFY,
            timeout_seconds=max(settings.HTTP_TIMEOUT_SECONDS, 120.0),
        )
        self.token = settings.APIFY_API_TOKEN.strip()

    def _ensure_token(self) -> None:
        if not self.token:
            raise ExternalApiError(
                provider=self.provider_name,
                code="API_KEY_NOT_CONFIGURED",
                message="APIFY_API_TOKEN 환경변수가 설정되어 있지 않습니다.",
                user_action_hint="backend/.env에 APIFY_API_TOKEN을 설정해 주세요.",
                retryable=False,
            )

    async def run_actor_sync_items(
        self,
        *,
        actor_id: str,
        run_input: dict[str, Any],
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Starts an Apify Actor run, polls run status until SUCCEEDED, and fetches dataset items without HTTP timeout drops."""
        self._ensure_token()
        import asyncio
        import time

        cache_params = {"actor": actor_id, "input": run_input}
        if not force_refresh:
            cached = self.cache.get(
                self.provider_name, f"actor/{actor_id}", cache_params, force_refresh=False
            )
            if isinstance(cached, dict) and isinstance(cached.get("items"), list):
                return [i for i in cached["items"] if isinstance(i, dict)]

        encoded_actor = actor_id.replace("/", "~")
        start_res = await self.request_json(
            "POST",
            f"/acts/{encoded_actor}/runs",
            params={"token": self.token},
            json_body=run_input,
            force_refresh=True,
        )
        run_data = start_res.get("data") if isinstance(start_res.get("data"), dict) else start_res
        run_id = str(run_data.get("id") or "")
        dataset_id = str(run_data.get("defaultDatasetId") or "")
        if not run_id:
            return []

        deadline = time.monotonic() + APIFY_POLL_TIMEOUT_SECONDS
        status = str(run_data.get("status") or "RUNNING")
        while status in {"READY", "RUNNING"} and time.monotonic() < deadline:
            await asyncio.sleep(APIFY_POLL_INTERVAL_SECONDS)
            poll = await self.request_json(
                "GET",
                f"/actor-runs/{run_id}",
                params={"token": self.token},
                force_refresh=True,
            )
            pdata = poll.get("data") if isinstance(poll.get("data"), dict) else poll
            status = str(pdata.get("status") or "")
            dataset_id = str(pdata.get("defaultDatasetId") or dataset_id)

        if not dataset_id or status not in {"SUCCEEDED", "READY", "RUNNING"}:
            raise ExternalApiError(
                provider=self.provider_name,
                code="APIFY_RUN_FAILED",
                message=f"Apify 액터({actor_id}) 실행이 완료되지 않았습니다 (status={status}).",
                retryable=True,
            )

        ds_res = await self.request_json(
            "GET",
            f"/datasets/{dataset_id}/items",
            params={"token": self.token, "format": "json"},
            force_refresh=True,
        )
        items = [i for i in (ds_res.get("items") or []) if isinstance(i, dict)]

        if status != "SUCCEEDED":
            # 타임아웃 시 부분 수집된 데이터셋이 있으면 캐시는 생략하고 결과만 복구 반환
            if items:
                return items
            raise ExternalApiError(
                provider=self.provider_name,
                code="APIFY_RUN_FAILED",
                message=f"Apify 액터({actor_id}) 실행이 완료되지 않았습니다 (status={status}).",
                retryable=True,
            )

        self.cache.set(self.provider_name, f"actor/{actor_id}", cache_params, {"items": items})
        return items

    async def collect_korean_community_voc(
        self,
        *,
        keywords: list[str],
        communities: list[str],
        max_results_per_query: int = 10,
        extra_queries: list[str] | None = None,
        max_pages_per_query: int = VOC_PAGES_PER_QUERY,
        brand_names: list[str] | None = None,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Collects discussions from dcinside, fmkorea, theqoo, clien, naver blog/cafe via consolidated Apify Google Search queries.

        brand_names 를 주면 검색어·제목·본문에서 브랜드를 찾아 결과마다 brand_name 을 붙인다(브랜드별 반응 비교용)."""
        self._ensure_token()
        queries: list[str] = []
        primary_kw = " ".join(keywords[:2]).strip()
        if primary_kw:
            # Keep Naver Blog and Cafe separate, consolidate forum communities with OR for fast reliable runs
            forum_sites: list[str] = []
            for comm in communities:
                site_filter = COMMUNITY_DOMAIN_MAP.get(comm)
                if not site_filter:
                    continue
                if comm in {"naver_blog", "naver_cafe"}:
                    queries.append(f"{site_filter} {primary_kw}")
                else:
                    forum_sites.append(site_filter)
            if forum_sites:
                queries.append(f"({' OR '.join(forum_sites)}) {primary_kw}")

        for q in (extra_queries or [])[:VOC_MAX_EXTRA_QUERIES]:
            if q.strip() and q.strip() not in queries:
                queries.append(q.strip())

        if not queries:
            return []

        clean_brands = [b.strip() for b in (brand_names or []) if b and b.strip()]
        items = await self.run_actor_sync_items(
            actor_id="apify/google-search-scraper",
            run_input={
                "queries": "\n".join(queries[:VOC_MAX_QUERIES]),
                "maxPagesPerQuery": max_pages_per_query,
                "resultsPerPage": max_results_per_query,
                "countryCode": "kr",
                "languageCode": "ko",
            },
            force_refresh=force_refresh,
        )
        normalized: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for page in items:
            search_q = str((page.get("searchQuery") or {}).get("term") or "")
            organic = page.get("organicResults") or []
            for res in organic:
                if not isinstance(res, dict):
                    continue
                url = str(res.get("url") or "").strip()
                if url and url in seen_urls:
                    continue
                if url:
                    seen_urls.add(url)
                channel = self._detect_channel_from_url(url)
                title = str(res.get("title") or "커뮤니티 게시글")
                content = str(res.get("description") or res.get("snippet") or "")
                row: dict[str, Any] = {
                    "channel": channel,
                    "title": title,
                    "content": content,
                    "source_url": url,
                    "published_at": res.get("date"),
                }
                if clean_brands:
                    row["brand_name"] = _match_brand(clean_brands, f"{title} {content}", search_q)
                normalized.append(row)
        return normalized

    async def capture_reference_screenshots(
        self,
        *,
        urls: list[str],
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Captures webpage / video scene screenshots via Apify screenshot actor."""
        if not urls:
            return []
        self._ensure_token()
        items = await self.run_actor_sync_items(
            actor_id="apify/screenshot-url",
            run_input={
                "urls": [{"url": u} for u in urls[:5]],
                "viewportWidth": 1280,
                "viewportHeight": 720,
                "waitUntil": "networkidle2",
            },
            force_refresh=force_refresh,
        )
        return items

    async def collect_korean_news_press(
        self,
        *,
        brand_names: list[str],
        product_name: str,
        max_results_per_query: int = 10,
        max_pages_per_query: int = NEWS_PAGES_PER_QUERY,
        broad: bool = False,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Collects recent Korean news/PR articles per brand via Apify Google Search scraper.

        broad=True 는 주요 언론사 제한 없이 '브랜드 제품 뉴스'로 넓혀 찾는 보강 검색이다."""
        self._ensure_token()
        clean_brands = [b.strip() for b in brand_names if b and b.strip()][:NEWS_MAX_BRANDS]
        if not clean_brands:
            return []

        news_sites = (
            "(site:n.news.naver.com OR site:news.naver.com OR site:mk.co.kr OR site:hankyung.com "
            "OR site:edaily.co.kr OR site:yna.co.kr OR site:chosun.com OR site:joongang.co.kr)"
        )
        if broad:
            queries = [f"{b} {product_name} 뉴스 기사".strip() for b in clean_brands]
        else:
            queries = [f"{news_sites} {b} {product_name}".strip() for b in clean_brands]
        items = await self.run_actor_sync_items(
            actor_id="apify/google-search-scraper",
            run_input={
                "queries": "\n".join(queries),
                "maxPagesPerQuery": max_pages_per_query,
                "resultsPerPage": max_results_per_query,
                "countryCode": "kr",
                "languageCode": "ko",
            },
            force_refresh=force_refresh,
        )
        normalized: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for page in items:
            search_q = str((page.get("searchQuery") or {}).get("term") or "")
            matched_brand = next((b for b in clean_brands if b in search_q), clean_brands[0])
            organic = page.get("organicResults") or []
            for res in organic:
                if not isinstance(res, dict):
                    continue
                url = str(res.get("url") or "").strip()
                if url and url in seen_urls:
                    continue
                if url:
                    seen_urls.add(url)
                title = str(res.get("title") or "언론 보도 기사").strip()
                desc = str(res.get("description") or res.get("snippet") or "").strip()
                # Re-match brand from title/desc if multi-brand overlap
                for b in clean_brands:
                    if b in title or b in desc:
                        matched_brand = b
                        break
                normalized.append(
                    {
                        "channel": "news_press",
                        "brand_name": matched_brand,
                        "topic_tag": self._classify_press_topic(f"{title} {desc}"),
                        "title": title,
                        "content": desc or title,
                        "source_url": url,
                        "published_at": res.get("date"),
                    }
                )
        return normalized

    @staticmethod
    def _classify_press_topic(text: str) -> str:
        t = text.lower()
        if any(k in t for k in ("출시", "신제품", "컬렉션", "에디션", "런칭", "론칭")):
            return "신제품 출시"
        if any(k in t for k in ("협업", "콜라보", "엠버서더", "모델", "앰배서더")):
            return "협업·콜라보"
        if any(k in t for k in ("팝업", "체험", "전시", "플래그십", "스토어", "오픈")):
            return "팝업·체험"
        if any(k in t for k in ("매출", "영업이익", "실적", "성장", "목표", "공시")):
            return "실적·경영"
        if any(k in t for k in ("할인", "프로모션", "라이브", "홈쇼핑", "세트", "기획전")):
            return "프로모션·유통"
        return "일반 보도"

    @staticmethod
    def _detect_channel_from_url(url: str) -> str:
        from app.services.localization import classify_web_url

        lower = url.lower()
        if "dcinside" in lower:
            return "dcinside"
        if "fmkorea" in lower:
            return "fmkorea"
        if "theqoo" in lower:
            return "theqoo"
        if "clien" in lower:
            return "clien"
        if "blog.naver" in lower:
            return "naver_blog"
        if "cafe.naver" in lower:
            return "naver_cafe"
        return classify_web_url(url)
