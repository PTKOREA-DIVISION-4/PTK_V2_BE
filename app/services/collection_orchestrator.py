from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.services.brand_exclusion import exclusion_prompt_note
from app.services.text_cleanup import clean_evidence_quote, clean_sns_text, sanitize_source_url
from app.services.translation_service import translate_quotes_to_korean
from app.core.exceptions import NotFoundError
from app.core.job_manager import KST, JobContext, JobManager
from app.integrations.anthropic_client import AnthropicClient
from app.integrations.apify_client import ApifyClient
from app.integrations.kosis_client import KosisClient
from app.integrations.media_downloader import MediaDownloader
from app.integrations.naver_datalab_client import NaverDataLabClient
from app.integrations.perplexity_client import PerplexityClient
from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.integrations.web_image_extractor import WebDocumentImageExtractor
from app.models.base import utcnow_naive
from app.models.collection import (
    AwardCaseStudy,
    CreativeInsight,
    DataLabSeries,
    MediaAsset,
    RawSourceItem,
    SnsCreativeAnalysis,
    SnsPostSnapshot,
    SnsTopPost,
)
from app.models.project import Project
from app.models.research_plan import ResearchPlan
from app.schemas.collection import CollectionRetryRequest, CollectionRunRequest
from app.schemas.common import ProjectStage, SectionCode
from app.services.datalab_metrics_service import DataLabMetricsService
from app.services.kosis_stats_service import KOSIS_PROVIDER, collect_kosis_items
from app.services.localization import refine_channel, site_name
from app.services.press_relevance_service import extract_url_date, normalize_press_date, split_snippet_date
from app.services.project_labels import market_label
from app.services.research_query_planner import build_perplexity_queries
from app.services.award_case_service import (
    AWARD_CASE_CHANNEL,
    AWARD_CITATION_LIMIT,
    AWARD_TRANSCRIPT_MAX,
    SELECTION_SYSTEM_PROMPT,
    STRUCTURE_SYSTEM_PROMPT,
    build_deep_dive_query,
    build_discovery_queries,
    build_selection_prompt,
    build_structure_prompt,
    find_case_film_url,
    sanitize_case,
    sanitize_selection,
    youtube_thumbnail_url,
)
from app.services.creative_analysis_service import (
    CREATIVE_BATCH_SIZE,
    CREATIVE_SYSTEM_PROMPT,
    SEASON_MEME_CHANNEL,
    SEASON_MEME_CITATION_LIMIT,
    SYNTHESIS_SYSTEM_PROMPT,
    aggregate_scores,
    build_batch_content,
    build_season_meme_queries,
    build_synthesis_prompt,
    encode_thumbnail,
    group_label,
    parse_batch_result,
    sanitize_insight,
    select_posts_for_analysis,
)
from app.services.keyword_trend_service import (
    KEYWORD_CHANNEL_SUFFIX,
    KEYWORD_OWNER_TYPE,
    KEYWORD_RANK_KIND,
    build_keyword_targets,
    is_relevant,
    rank_keyword_posts,
    search_windows,
)
from app.services.sns_ranking_service import RECENT_MIN_INTERVAL_HOURS, SnsRankingService

logger = logging.getLogger(__name__)

# 외부 API 한 번 호출이 1~2분 걸리는 단계가 있어, 그동안 로그가 멈춰 보이지 않도록 경과 시간을 주기적으로 남긴다
HEARTBEAT_SECONDS = 15.0


@contextlib.asynccontextmanager
async def heartbeat(ctx: JobContext, key: str, label: str, interval: float = HEARTBEAT_SECONDS):
    started = time.monotonic()

    async def _beat() -> None:
        while True:
            await asyncio.sleep(interval)
            await ctx.update_subtask(key, log_message=f"{label} · {int(time.monotonic() - started)}초 경과")

    task = asyncio.create_task(_beat())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


ALL_COLLECTION_SUBTASKS: list[tuple[str, str]] = [
    ("perplexity_research", "거시 시장·규제·자사/경쟁 1:1·벤치마크 리서치 (Perplexity)"),
    ("naver_datalab", "네이버 데이터랩 검색어 트렌드·쇼핑 인사이트 정량 수집"),
    ("sns_official_top5", "자사·경쟁사 공식 SNS 채널 지표 및 기간 내 TOP 5 추출"),
    ("creator_collab", "크리에이터 협업 콘텐츠 및 시딩 레퍼런스 수집"),
    ("keyword_trend", "키워드·해시태그 기반 틱톡·유튜브 인기·급성장 콘텐츠 발굴"),
    ("community_voc", "국내 커뮤니티·블로그·카페·리뷰 및 해외 커뮤니티(Reddit) 실소비자 VOC 수집"),
    ("news_press", "자사·경쟁사 언론 보도 기사 및 월별·주제별 PR 동향 수집"),
    ("kosis_stats", "통계청 KOSIS 산업 통계 수집"),
    ("media_archiving", "참조 이미지·영상 주요 장면 스크린샷 로컬 아카이빙"),
    ("creative_analysis", "SNS 콘텐츠 크리에이티브 5기준 분석 및 시즌·밈 우수 사례 리서치 (Claude·Perplexity)"),
    ("award_case_study", "광고제 수상작·우수 캠페인 Case Study 11개 항목 분석 (Perplexity·Claude)"),
]


def compute_highlight_spans(content: str, quote: str | None) -> tuple[list[dict[str, Any]], bool]:
    """Locates evidence_quote inside raw content so frontend can highlight verbatim spans."""
    if not content or not quote or not quote.strip():
        return [], False
    q = quote.strip()
    idx = content.find(q)
    if idx != -1:
        return [{"start": idx, "end": idx + len(q), "quote": q}], True

    compact_q = re.sub(r"\s+", " ", q).strip()
    if len(compact_q) >= 12:
        snippet = compact_q[:28]
        idx2 = content.find(snippet)
        if idx2 != -1:
            return [
                {
                    "start": idx2,
                    "end": idx2 + len(snippet),
                    "quote": content[idx2 : idx2 + len(snippet)],
                }
            ], True
    return [], False


def extract_best_evidence_quote(content: str, keywords: list[str] | None = None) -> str | None:
    if not content:
        return None
    sentences = [
        cleaned
        for s in re.split(r"(?<=[.!?다요])\s+|\n+", content)
        if (cleaned := clean_evidence_quote(s.strip())) and len(cleaned) >= 15
    ]
    if not sentences:
        return clean_evidence_quote(content[:160].strip())
    if keywords:
        for sent in sentences:
            if any(kw.lower() in sent.lower() for kw in keywords if kw):
                return sent[:280]
    return sentences[0][:280]



MAX_COMPETITORS = 4  # 경쟁사 수집 대상 (이전 3)
NEWS_MIN_PER_BRAND = 3  # 이보다 적으면 언론사 제한을 풀고 보강 검색
VOC_MIN_PER_BRAND = 3  # 이보다 적으면 검색어를 바꿔 보강 검색
REDDIT_CHANNEL = "reddit"
REDDIT_MAX_ITEMS = 40  # 해외 커뮤니티(Reddit) 소비자 반응 최대 저장 건수
DOC_IMAGE_ARCHIVE_LIMIT = 24  # 근거 문서 대표 이미지 아카이빙 최대 건수

_IG_PROFILE_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{2,40})(?:/|\b)", re.IGNORECASE
)
_YT_PROFILE_RE = re.compile(
    r"https?://(?:www\.)?youtube\.com/(@[A-Za-z0-9._-]{2,50})(?:/|\b)", re.IGNORECASE
)
_IG_RESERVED_PATHS = {
    "p", "reel", "reels", "tv", "stories", "explore", "accounts", "about", "developer", "legal",
}


def discover_competitor_sns_targets(
    project: Project,
    raw_sources: list[RawSourceItem],
    existing_brands: set[str],
) -> list[dict[str, str]]:
    """Discover official Instagram/YouTube handles for competitors missing from project.sns_accounts."""
    discovered: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for comp in project.competitors[:MAX_COMPETITORS]:
        b_name = comp.brand_name.strip()
        if not b_name or b_name in existing_brands:
            continue
        b_lower = b_name.lower()
        found_ig: str | None = None
        found_yt: str | None = None
        for src in raw_sources:
            haystack = f"{src.title or ''} {src.content or ''}".lower()
            if b_lower not in haystack:
                continue
            urls_to_scan = [src.source_url or "", src.content or ""]
            cits = (src.metadata_json or {}).get("citations") or []
            urls_to_scan.extend(str(c) for c in cits if c)
            joined = " ".join(urls_to_scan)
            if not found_ig:
                for m in _IG_PROFILE_RE.finditer(joined):
                    handle = m.group(1).strip(".")
                    if handle.lower() not in _IG_RESERVED_PATHS:
                        found_ig = handle
                        break
            if not found_yt:
                for m in _YT_PROFILE_RE.finditer(joined):
                    found_yt = m.group(1).lstrip("@")
                    break
            if found_ig and found_yt:
                break
        if found_ig and (b_name, "INSTAGRAM") not in seen_pairs:
            seen_pairs.add((b_name, "INSTAGRAM"))
            discovered.append(
                {
                    "owner_type": "COMPETITOR",
                    "brand_label": b_name,
                    "platform": "INSTAGRAM",
                    "account_url": f"https://www.instagram.com/{found_ig}/",
                    "handle": found_ig,
                }
            )
        if found_yt and (b_name, "YOUTUBE") not in seen_pairs:
            seen_pairs.add((b_name, "YOUTUBE"))
            discovered.append(
                {
                    "owner_type": "COMPETITOR",
                    "brand_label": b_name,
                    "platform": "YOUTUBE",
                    "account_url": f"https://www.youtube.com/@{found_yt}",
                    "handle": found_yt,
                }
            )
    return discovered


def thin_brands(rows: list[dict[str, Any]], brands: list[str], *, minimum: int) -> list[str]:
    """결과 행의 brand_name 기준으로 수가 minimum 보다 적은 브랜드 목록."""
    counts = {b: 0 for b in brands}
    for r in rows:
        b = r.get("brand_name")
        if b in counts:
            counts[b] += 1
    return [b for b in brands if counts[b] < minimum]


def reddit_rows_to_sources(
    project_id: str,
    rows_by_query: list[tuple[str, list[dict[str, Any]]]],
    brand_names: list[str],
    *,
    limit: int = REDDIT_MAX_ITEMS,
) -> list[RawSourceItem]:
    """Reddit 검색 결과 → 소비자 반응 원문. 브랜드 이름이 실제로 나오는 글만 남긴다.

    해외 검색은 브랜드와 무관한 글이 많이 섞여서, 제목·본문에 자사·경쟁사 이름이 없는 글은 버린다.
    """
    brands = [b.strip() for b in brand_names if b and b.strip()]
    seen: set[str] = set()
    items: list[RawSourceItem] = []
    for _query, rows in rows_by_query:
        for r in rows:
            url = sanitize_source_url(r.get("source_url"))
            if not url or url in seen:
                continue
            content = str(r.get("content") or r.get("title") or "")
            hay = content.lower()
            brand = next((b for b in brands if b.lower() in hay), None)
            if not brand:
                continue
            seen.add(url)
            quote = extract_best_evidence_quote(content, [brand])
            spans, verified = compute_highlight_spans(content, quote)
            subreddit = str(r.get("subreddit") or "")
            items.append(
                RawSourceItem(
                    project_id=project_id,
                    section_code=SectionCode.CONSUMER.value,
                    provider="SCRAPECREATORS",
                    channel=REDDIT_CHANNEL,
                    title=str(r.get("title") or "Reddit 게시글")[:480],
                    content=content,
                    source_url=url,
                    author=str(r.get("author") or "")[:160] or None,
                    published_at=r.get("published_at") or utcnow_naive(),
                    evidence_quote=quote,
                    highlight_spans=spans,
                    sentiment="NEUTRAL",
                    review_status="PENDING",
                    metadata_json={
                        "is_quote_verified": verified,
                        "brand_name": brand,
                        "subreddit": subreddit,
                        "score": int(r.get("score") or 0),
                        "num_comments": int(r.get("num_comments") or 0),
                        "is_global_community": True,
                    },
                )
            )
            if len(items) >= limit:
                return items
    return items


def merge_unique_rows(
    base: list[dict[str, Any]], extra: list[dict[str, Any]], *, url_key: str = "source_url"
) -> list[dict[str, Any]]:
    """URL 이 겹치지 않는 행만 뒤에 붙인다."""
    seen = {str(r.get(url_key) or "") for r in base}
    merged = list(base)
    for r in extra:
        u = str(r.get(url_key) or "")
        if u and u in seen:
            continue
        seen.add(u)
        merged.append(r)
    return merged

async def replace_source_items(session: AsyncSession, *conditions: Any, new_items: list[RawSourceItem]) -> None:
    """조건에 맞는 기존 자료를 지우고 새로 넣되, 같은 URL 자료에 기획자가 해 둔 채택/제외 표시는 이어 붙인다.

    재수집은 지우고 다시 넣는 방식이라 예전에는 채택·제외가 모두 PENDING 으로 돌아갔다.
    """
    decided = {
        url: status
        for url, status in (
            await session.execute(
                select(RawSourceItem.source_url, RawSourceItem.review_status).where(
                    *conditions,
                    RawSourceItem.source_url.is_not(None),
                    RawSourceItem.review_status != "PENDING",
                )
            )
        ).all()
    }
    await session.execute(delete(RawSourceItem).where(*conditions))
    for item in new_items:
        if item.source_url and item.source_url in decided:
            item.review_status = decided[item.source_url]
    session.add_all(new_items)


def _recent_fields(post: dict[str, Any]) -> dict[str, Any]:
    """SnsTopPost 에 넣는 직전 수집 대비 최근 증가 지표."""
    return {
        "recent_delta": post.get("recent_delta"),
        "recent_growth_pct": post.get("recent_growth_pct"),
        "recent_interval_hours": post.get("recent_interval_hours"),
        "recent_growth_ratio": post.get("recent_growth_ratio"),
    }


def _growth_meta(post: dict[str, Any]) -> dict[str, Any]:
    """게시물 원문 메타에 남기는 공유 수·급성장 지표 (근거 검토 화면에서 그대로 보인다)."""
    return {
        "shares": int(post.get("shares") or 0),
        "views_per_day": post.get("views_per_day"),
        "breakout_ratio": post.get("breakout_ratio"),
        "engagement_rate_pct": post.get("engagement_rate_pct"),
        "growth_basis": post.get("growth_basis"),
        **_recent_fields(post),
    }


def _previous_snapshots(
    history: dict[str, list[SnsPostSnapshot]], fetched_at: datetime
) -> dict[str, dict[str, Any]]:
    """게시물 주소 → 이번 수치보다 RECENT_MIN_INTERVAL_HOURS 이상 앞선 가장 최근 스냅샷."""
    cutoff = fetched_at - timedelta(hours=RECENT_MIN_INTERVAL_HOURS)
    out: dict[str, dict[str, Any]] = {}
    for url, snaps in history.items():
        prev = next((sn for sn in snaps if sn.captured_at <= cutoff), None)  # snaps 는 최신순
        if prev is not None:
            out[url] = {
                "views": prev.views,
                "likes": prev.likes,
                "comments": prev.comments,
                "shares": prev.shares,
                "captured_at": prev.captured_at,
            }
    return out


def _snapshot_rows(
    *,
    project: Project,
    owner_type: str,
    brand_label: str,
    platform: str,
    posts: list[dict[str, Any]],
    fetched_at: datetime,
    history: dict[str, list[SnsPostSnapshot]],
) -> list[SnsPostSnapshot]:
    """기간 내 게시물 수치를 스냅샷으로 남긴다. 같은 시각 기록(캐시 재사용)이 이미 있으면 건너뛴다."""
    rows: list[SnsPostSnapshot] = []
    seen: set[str] = set()
    for post in posts:
        url = sanitize_source_url(post.get("post_url"))
        if not url or url in seen:
            continue
        pub = SnsRankingService._parse_published(post.get("published_at"))
        if not SnsRankingService.is_within_period(pub, project.period_start, project.period_end):
            continue
        seen.add(url)
        if any(abs((sn.captured_at - fetched_at).total_seconds()) < 1 for sn in history.get(url, [])):
            continue
        rows.append(
            SnsPostSnapshot(
                project_id=project.id,
                platform=platform,
                owner_type=owner_type,
                brand_label=brand_label,
                post_url=url,
                views=int(post.get("views") or 0),
                likes=int(post.get("likes") or 0),
                comments=int(post.get("comments") or 0),
                shares=int(post.get("shares") or 0),
                captured_at=fetched_at,
            )
        )
    return rows


def _breakout_records(
    *,
    project: Project,
    section_code: str,
    owner_type: str,
    brand_label: str,
    platform: str,
    handle: str,
    account_url: str,
    followers: int,
    breakout: list[dict[str, Any]],
    top5: list[dict[str, Any]],
    extra_meta: dict[str, Any] | None = None,
) -> tuple[list[RawSourceItem], list[SnsTopPost]]:
    """급성장 게시물을 BREAKOUT 행으로 만든다. TOP 5 에 없는 게시물은 근거 원문(썸네일 주소 포함)도 함께 남긴다."""
    raw_items: list[RawSourceItem] = []
    entities: list[SnsTopPost] = []
    top_urls = {p.get("post_url") for p in top5}
    for post in breakout:
        caption = clean_sns_text(post.get("caption"))
        pub_at = post.get("published_at") or utcnow_naive()
        summary_info = SnsRankingService.summarize_post_fallback(post, followers=followers)
        if post.get("post_url") not in top_urls:
            content_body = caption or "(본문 없음)"
            quote = extract_best_evidence_quote(content_body) or content_body[:180]
            spans, _ = compute_highlight_spans(content_body, quote)
            raw_items.append(
                RawSourceItem(
                    project_id=project.id,
                    section_code=section_code,
                    provider="SCRAPECREATORS",
                    channel=platform.lower(),
                    title=f"[{brand_label} 급성장 {post['rank_order']}] {caption[:60]}",
                    content=content_body,
                    source_url=sanitize_source_url(post.get("post_url")),
                    author=handle[:160],
                    published_at=pub_at,
                    evidence_quote=quote,
                    highlight_spans=spans,
                    sentiment="POSITIVE",
                    review_status="PENDING",
                    metadata_json={
                        "views": post["views"],
                        "likes": post["likes"],
                        "comments": post["comments"],
                        **_growth_meta(post),
                        "thumbnail_url": post.get("thumbnail_url"),
                        "followers": followers,
                        "is_creator_collab": post["is_creator_collab"],
                        "is_breakout": True,
                        **(extra_meta or {}),
                    },
                )
            )
        entities.append(
            SnsTopPost(
                project_id=project.id,
                owner_type=owner_type,
                brand_label=brand_label,
                platform=platform,
                post_url=sanitize_source_url(post.get("post_url") or account_url) or account_url,
                caption=caption,
                published_at=pub_at,
                views=post["views"],
                likes=post["likes"],
                comments=post["comments"],
                engagement_score=post["engagement_score"],
                rank_order=post["rank_order"],
                shares=int(post.get("shares") or 0),
                views_per_day=post.get("views_per_day"),
                breakout_ratio=post.get("breakout_ratio"),
                growth_basis=post.get("growth_basis"),
                **_recent_fields(post),
                rank_kind="BREAKOUT",
                is_creator_collab=post["is_creator_collab"],
                key_takeaway=f"{summary_info['content_summary']} | {summary_info['why_trending']}"[:480],
            )
        )
    return raw_items, entities


class CollectionOrchestrator:
    """Runs multi-source async collection jobs with fault isolation, media archiving, and selective retry."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_manager: JobManager,
    ) -> None:
        self.session_factory = session_factory
        self.job_manager = job_manager
        # Serialize DB write commits across concurrent subtasks to prevent MySQL InnoDB gap-lock deadlocks
        self._db_write_lock = asyncio.Lock()

    async def start_collection(
        self,
        session: AsyncSession,
        *,
        project_id: str,
        payload: CollectionRunRequest,
        idempotency_key: str | None = None,
    ) -> Any:
        project = await session.get(Project, project_id)
        if not project:
            raise NotFoundError(f"프로젝트({project_id})를 찾을 수 없습니다.")

        selected = set(payload.selected_sources) if payload.selected_sources else None
        subtasks = [
            (key, label)
            for key, label in ALL_COLLECTION_SUBTASKS
            if selected is None or key in selected
        ]
        if not subtasks:
            subtasks = list(ALL_COLLECTION_SUBTASKS)

        subtask_keys = [s[0] for s in subtasks]
        job = await self.job_manager.start_job(
            session,
            project_id=project_id,
            job_type="COLLECTION",
            subtasks=subtasks,
            coro_factory=lambda ctx: self._execute_pipeline(
                ctx,
                project_id=project_id,
                subtask_keys=subtask_keys,
                force_refresh=payload.force_refresh,
            ),
            idempotency_key=idempotency_key,
        )
        # 작업이 받아들여진 뒤에만, 그리고 앞 단계(설정·계획)에서만 수집 단계로 올린다.
        # 검토·출력 단계에서 일부 출처를 다시 수집해도 단계를 되돌리지 않는다.
        if project.current_stage in (ProjectStage.SETUP.value, ProjectStage.PLAN.value):
            project.current_stage = ProjectStage.COLLECT.value
            await session.commit()
        return job

    async def retry_subtasks(
        self,
        session: AsyncSession,
        *,
        project_id: str,
        payload: CollectionRetryRequest,
        idempotency_key: str | None = None,
    ) -> Any:
        run_req = CollectionRunRequest(
            force_refresh=payload.force_refresh,
            selected_sources=payload.subtask_keys,
        )
        return await self.start_collection(
            session,
            project_id=project_id,
            payload=run_req,
            idempotency_key=idempotency_key,
        )

    async def _execute_pipeline(
        self,
        ctx: JobContext,
        *,
        project_id: str,
        subtask_keys: list[str],
        force_refresh: bool,
    ) -> None:
        async with self.session_factory() as session:
            stmt = (
                select(Project)
                .options(
                    selectinload(Project.competitors),
                    selectinload(Project.sns_accounts),
                    selectinload(Project.keyword_groups),
                    selectinload(Project.research_plan).selectinload(ResearchPlan.items),
                )
                .where(Project.id == project_id)
            )
            project = (await session.execute(stmt)).scalar_one()

        tasks = []
        key_set = set(subtask_keys)
        if "perplexity_research" in key_set:
            tasks.append(self._run_perplexity(ctx, project, force_refresh))
        if "naver_datalab" in key_set:
            tasks.append(self._run_naver_datalab(ctx, project, force_refresh))
        if "sns_official_top5" in key_set:
            tasks.append(self._run_sns_official_top5(ctx, project, force_refresh))
        if "creator_collab" in key_set:
            tasks.append(self._run_creator_collab(ctx, project, force_refresh))
        if "keyword_trend" in key_set:
            tasks.append(self._run_keyword_trend(ctx, project, force_refresh))
        if "community_voc" in key_set:
            tasks.append(self._run_community_voc(ctx, project, force_refresh))
        if "news_press" in key_set:
            tasks.append(self._run_news_press(ctx, project, force_refresh))
        if "kosis_stats" in key_set:
            tasks.append(self._run_kosis_stats(ctx, project, force_refresh))
        if "award_case_study" in key_set:
            tasks.append(self._run_award_case_study(ctx, project, force_refresh))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if "sns_official_top5" in key_set:
            await self._supplement_missing_competitor_sns(ctx, project, force_refresh)

        if "media_archiving" in key_set:
            await self._run_media_archiving(ctx, project_id)

        # 썸네일 아카이빙이 끝난 뒤에 돌아야 썸네일을 함께 보고 평가할 수 있다
        if "creative_analysis" in key_set:
            await self._run_creative_analysis(ctx, project, force_refresh)

    async def _run_perplexity(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "perplexity_research"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=15, log_message="Perplexity 6대 영역 심층 리서치 시작")
        client = PerplexityClient()
        try:
            queries = build_perplexity_queries(project)

            done = 0
            await ctx.update_subtask(key, log_message=f"리서치 질의 {len(queries)}건 동시 요청")

            async def _fetch_one(spec):
                nonlocal done
                try:
                    res = await client.research_topic(
                        topic_title=spec.title,
                        query_prompt=spec.prompt + exclusion_prompt_note(project),
                        force_refresh=force_refresh,
                    )
                    status = "수신"
                except Exception:
                    status = "실패"
                    raise
                finally:
                    done += 1
                    await ctx.update_subtask(
                        key,
                        progress_pct=20 + int((done / max(1, len(queries))) * 75),
                        log_message=f"'{spec.title[:40]}' {status} ({done}/{len(queries)})",
                    )
                return spec, res

            async with heartbeat(ctx, key, "Perplexity 응답 대기 중"):
                results = await asyncio.gather(
                    *(_fetch_one(spec) for spec in queries),
                    return_exceptions=True,
                )
            items: list[RawSourceItem] = []
            errors: list[str] = []
            for idx, outcome in enumerate(results, start=1):
                if isinstance(outcome, Exception):
                    logger.warning("Perplexity query %d failed: %s", idx, outcome)
                    errors.append(str(outcome))
                    continue
                spec, res = outcome
                content = str(res.get("content") or "")
                citations = res.get("citations") or []
                primary_url = str(citations[0]) if citations else None
                quote = extract_best_evidence_quote(
                    content, [project.brand_name, project.product_name]
                )
                spans, verified = compute_highlight_spans(content, quote)
                items.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=spec.section_code,
                        provider="PERPLEXITY",
                        channel="perplexity_research",
                        title=spec.title[:480],
                        content=content,
                        source_url=sanitize_source_url(primary_url),
                        published_at=utcnow_naive(),
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="NEUTRAL",
                        review_status="PENDING",
                        metadata_json={
                            "citations": citations,
                            # 부록 출처 표에서 인용 URL 마다 페이지 제목을 보여 주기 위해 보관
                            "citation_titles": {
                                str(sr.get("url")): str(sr.get("title"))[:120]
                                for sr in (res.get("search_results") or [])
                                if isinstance(sr, dict) and sr.get("url") and sr.get("title")
                            },
                            "is_quote_verified": verified,
                        },
                    )
                )

            if not items and errors:
                raise RuntimeError(errors[0])

            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == "PERPLEXITY",
                        RawSourceItem.channel != "gap_fill",  # 장표 빈칸 보강 근거는 장표 생성 때 관리
                        RawSourceItem.channel != SEASON_MEME_CHANNEL,  # 시즌·밈 리서치는 creative_analysis 단계가 관리
                        RawSourceItem.channel != AWARD_CASE_CHANNEL,  # 수상작 리서치는 award_case_study 단계가 관리
                        new_items=items,
                    )
                    await session.commit()

            msg = f"Perplexity 심층 리서치 {len(items)}/{len(queries)}건 저장 완료"
            if errors:
                msg += f" (일부 {len(errors)}건 오류)"
            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(items),
                log_message=msg,
            )
        except Exception as exc:
            logger.exception("Perplexity collection failed for %s", project.id)
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _run_kosis_stats(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        """시장 환경 보조 근거: 통계청 KOSIS 공식 통계. 키가 없거나 맞는 통계가 없으면 '없음'으로 끝낸다."""
        key = "kosis_stats"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=10, log_message="통계청 KOSIS 통계표 검색 시작")
        kosis = KosisClient()
        if not kosis.is_configured():
            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=0,
                log_message="KOSIS 인증키가 없어 건너뜀 (관련 통계 없음)",
            )
            return
        try:
            steps = 0

            async def _log(message: str) -> None:
                nonlocal steps
                steps += 1
                await ctx.update_subtask(key, progress_pct=min(95, 10 + steps * 6), log_message=message)

            async with heartbeat(ctx, key, "KOSIS 응답 대기 중"):
                items = await collect_kosis_items(
                    project,
                    kosis=kosis,
                    claude=AnthropicClient(),
                    log=_log,
                    current_year=datetime.now(KST).year,
                    force_refresh=force_refresh,
                )

            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == KOSIS_PROVIDER,
                        new_items=items,
                    )
                    await session.commit()

            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(items),
                log_message=(
                    f"KOSIS 통계 {len(items)}건 저장 완료" if items else "관련 통계 없음 (KOSIS)"
                ),
            )
        except Exception as exc:
            logger.exception("KOSIS collection failed for %s", project.id)
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _run_naver_datalab(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "naver_datalab"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=20, log_message="네이버 데이터랩 호출 중")
        client = NaverDataLabClient()
        try:
            plan_groups = (
                list(project.research_plan.datalab_groups_config)
                if project.research_plan and project.research_plan.datalab_groups_config
                else []
            )
            if not plan_groups:
                plan_groups = [
                    {
                        "groupName": f"{project.brand_name} {project.product_name}",
                        "ownerType": "OWN",
                        "keywords": [project.brand_name, f"{project.brand_name} {project.product_name}"],
                    }
                ]
                for comp in project.competitors[:4]:
                    plan_groups.append(
                        {
                            "groupName": f"{comp.brand_name} {comp.product_name}",
                            "ownerType": "COMPETITOR",
                            "keywords": [
                                comp.brand_name,
                                f"{comp.brand_name} {market_label(project)}",
                                f"{comp.brand_name} {comp.product_name}",
                            ],
                        }
                    )

            owner_map = {g["groupName"]: g.get("ownerType", "COMPETITOR") for g in plan_groups}
            api_groups = [{"groupName": g["groupName"], "keywords": g["keywords"]} for g in plan_groups]

            search_raw = await client.fetch_search_trend(
                start_date=project.period_start,
                end_date=project.period_end,
                keyword_groups=api_groups,
                time_unit="week",
                force_refresh=force_refresh,
            )
            search_entities = DataLabMetricsService.compute_series_metrics(
                project_id=project.id,
                metric_type="SEARCH_TREND",
                raw_results=list(search_raw.get("results") or []),
                owner_type_by_label=owner_map,
                period_start=project.period_start,
                period_end=project.period_end,
                is_anchor_normalized=bool(search_raw.get("is_anchor_normalized")),
            )

            shopping_entities: list[DataLabSeries] = []
            if project.naver_shopping_category_id:
                try:
                    shop_raw = await client.fetch_shopping_insight(
                        start_date=project.period_start,
                        end_date=project.period_end,
                        category_id=project.naver_shopping_category_id,
                        keyword_groups=api_groups,
                        time_unit="week",
                        force_refresh=force_refresh,
                    )
                    shopping_entities = DataLabMetricsService.compute_series_metrics(
                        project_id=project.id,
                        metric_type="SHOPPING_INSIGHT",
                        raw_results=list(shop_raw.get("results") or []),
                        owner_type_by_label=owner_map,
                        period_start=project.period_start,
                        period_end=project.period_end,
                    )
                except Exception:
                    shopping_entities = []

            all_series = search_entities + shopping_entities
            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await session.execute(
                        delete(DataLabSeries).where(DataLabSeries.project_id == project.id)
                    )
                    session.add_all(all_series)
                    await session.commit()

            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(all_series),
                log_message=f"데이터랩 시계열 {len(all_series)}건 산출 완료",
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _run_news_press(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "news_press"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=20, log_message="자사·경쟁사 언론 보도 수집 중")
        client = ApifyClient()
        try:
            brand_names = [project.brand_name] + [c.brand_name for c in project.competitors[:MAX_COMPETITORS]]
            await ctx.update_subtask(
                key, progress_pct=30, log_message=f"주요 언론사 검색 실행: {', '.join(brand_names)} × {project.product_name}"
            )
            async with heartbeat(ctx, key, "언론 보도 검색 결과 대기 중"):
                rows = await client.collect_korean_news_press(
                    brand_names=brand_names,
                    product_name=project.product_name,
                    force_refresh=force_refresh,
                )
            thin = thin_brands(rows, brand_names, minimum=NEWS_MIN_PER_BRAND)
            if thin:
                # 기사가 적은 브랜드만 언론사 제한을 풀고 한 번 더 찾는다
                await ctx.update_subtask(
                    key, progress_pct=60, log_message=f"기사가 적은 브랜드 보강 검색: {', '.join(thin)}"
                )
                async with heartbeat(ctx, key, "보강 검색 결과 대기 중"):
                    extra = await client.collect_korean_news_press(
                        brand_names=thin,
                        product_name=project.product_name,
                        broad=True,
                        force_refresh=force_refresh,
                    )
                rows = merge_unique_rows(rows, extra)
                await ctx.update_subtask(key, log_message=f"보강 검색으로 {len(extra)}건 추가 확인")
            await ctx.update_subtask(key, progress_pct=80, log_message=f"검색 결과 {len(rows)}건 수신, 근거 문장 추출 중")
            entities: list[RawSourceItem] = []
            for r in rows:
                b_name = str(r.get("brand_name") or project.brand_name)
                sec = SectionCode.OWN.value if b_name == project.brand_name else SectionCode.COMPETITOR.value
                # 검색 요약문 앞의 '2025. 5. 19. —' 같은 날짜를 보도일로 읽고 본문에서는 뗀다
                snippet_date, snippet_body = split_snippet_date(
                    str(r.get("content") or ""), reference=datetime.now(KST)
                )
                content = snippet_body or str(r.get("title") or "")
                published_date = (
                    normalize_press_date(r.get("published_at"))
                    or snippet_date
                    or extract_url_date(r.get("source_url"))
                )
                quote = extract_best_evidence_quote(content, [b_name, project.product_name])
                spans, verified = compute_highlight_spans(content, quote)
                entities.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=sec,
                        provider="APIFY",
                        channel="news_press",
                        title=str(r.get("title") or "언론 보도 기사")[:480],
                        content=content,
                        source_url=sanitize_source_url(r.get("source_url")),
                        published_at=utcnow_naive(),
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="NEUTRAL",
                        review_status="PENDING",
                        metadata_json={
                            "brand_name": b_name,
                            "topic_tag": r.get("topic_tag") or "일반 보도",
                            "published_date_raw": published_date,
                            "is_quote_verified": verified,
                        },
                    )
                )

            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.channel == "news_press",
                        new_items=entities,
                    )
                    await session.commit()

            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(entities),
                log_message=f"언론 보도 기사 {len(entities)}건 저장 완료",
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _load_snapshot_history(self, project_id: str) -> dict[str, list[SnsPostSnapshot]]:
        """프로젝트의 게시물 스냅샷을 주소별 최신순으로."""
        async with self.session_factory() as session:
            snaps = (
                await session.execute(
                    select(SnsPostSnapshot)
                    .where(SnsPostSnapshot.project_id == project_id)
                    .order_by(SnsPostSnapshot.captured_at.desc())
                )
            ).scalars().all()
        history: dict[str, list[SnsPostSnapshot]] = {}
        for sn in snaps:
            history.setdefault(sn.post_url, []).append(sn)
        return history

    async def _run_sns_official_top5(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "sns_official_top5"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=15, log_message="공식 SNS TOP 5 수집 시작")
        client = ScrapeCreatorsClient()
        try:
            if not project.sns_accounts:
                await ctx.update_subtask(
                    key,
                    status="COMPLETED",
                    progress_pct=100,
                    collected_count=0,
                    log_message="등록된 공식 SNS 계정 URL이 없어 건너뛰었습니다.",
                )
                return

            top_entities: list[SnsTopPost] = []
            raw_sources: list[RawSourceItem] = []
            snapshot_rows: list[SnsPostSnapshot] = []
            account_errors: list[str] = []
            snapshot_history = await self._load_snapshot_history(project.id)

            total_accounts = len(project.sns_accounts)
            for acc_idx, acc in enumerate(project.sns_accounts, start=1):
                acc_label = f"{acc.brand_label} {acc.platform} @{acc.handle}"
                try:
                    async with heartbeat(ctx, key, f"{acc_label} 게시물 조회 중"):
                        res = await client.fetch_profile_and_posts(
                            platform=acc.platform,
                            handle=acc.handle,
                            account_url=acc.account_url,
                            force_refresh=force_refresh,
                            since=project.period_start,
                        )
                except Exception as acc_exc:
                    logger.warning("SNS account fetch failed (%s/%s): %s", acc.platform, acc.handle, acc_exc)
                    account_errors.append(f"{acc.brand_label}({acc.handle}): {acc_exc}")
                    await ctx.update_subtask(
                        key,
                        progress_pct=15 + int(acc_idx / total_accounts * 80),
                        log_message=f"{acc_label} 조회 실패 ({acc_idx}/{total_accounts})",
                    )
                    continue

                sec = (
                    SectionCode.OWN.value
                    if acc.owner_type == "OWN"
                    else SectionCode.COMPETITOR.value
                )
                all_posts = res.get("posts") or []
                fetched_at = res.get("fetched_at") or utcnow_naive()
                previous = _previous_snapshots(snapshot_history, fetched_at)
                top5 = SnsRankingService.rank_top_posts(
                    posts=all_posts,
                    period_start=project.period_start,
                    period_end=project.period_end,
                    limit=5,
                    brand_keywords=[acc.brand_label, project.product_name],
                    now=fetched_at,
                    previous=previous,
                )
                # 누적 TOP 5 와 별개로, 계정 평소 대비 반응이 급증한 게시물 (누적 배수 또는 직전 수집 대비 최근 증가 배수)
                breakout = SnsRankingService.rank_breakout_posts(
                    posts=all_posts,
                    period_start=project.period_start,
                    period_end=project.period_end,
                    limit=3,
                    now=fetched_at,
                    previous=previous,
                )
                snapshot_rows.extend(
                    _snapshot_rows(
                        project=project,
                        owner_type=acc.owner_type,
                        brand_label=acc.brand_label,
                        platform=acc.platform,
                        posts=all_posts,
                        fetched_at=fetched_at,
                        history=snapshot_history,
                    )
                )
                collab_cnt = sum(1 for p in top5 if p.get("is_creator_collab"))
                await ctx.update_subtask(
                    key,
                    progress_pct=15 + int(acc_idx / total_accounts * 80),
                    log_message=(
                        f"{acc_label} 게시물 {len(all_posts)}건 중 기간 내 TOP {len(top5)}건"
                        f"·급성장 {len(breakout)}건 ({acc_idx}/{total_accounts})"
                    ),
                )
                summary_text = (
                    f"[{acc.brand_label} 공식 {acc.platform}] 계정 @{acc.handle} | "
                    f"팔로워/구독자 {int(res.get('followers', 0)):,}명 | "
                    f"수집 게시물 {len(all_posts)}건 중 기간 내 TOP {len(top5)}건(크리에이터 협업 {collab_cnt}건)"
                )
                raw_sources.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=sec,
                        provider="SCRAPECREATORS",
                        channel=f"{acc.platform.lower()}_profile",
                        title=f"[{acc.brand_label}] 공식 {acc.platform} 계정 규모 ({int(res.get('followers', 0)):,}명)",
                        content=summary_text,
                        source_url=acc.account_url,
                        author=str(acc.handle or "")[:160],
                        published_at=utcnow_naive(),
                        evidence_quote=summary_text,
                        highlight_spans=[{"start": 0, "end": len(summary_text), "quote": summary_text}],
                        sentiment="NEUTRAL",
                        review_status="APPROVED",
                        metadata_json={
                            "followers": int(res.get("followers", 0)),
                            "total_fetched_posts": len(all_posts),
                            "top_period_posts": len(top5),
                            "collab_count": collab_cnt,
                            "platform": acc.platform,
                            "owner_type": acc.owner_type,
                            "brand_label": acc.brand_label,
                            "is_account_profile": True,
                        },
                    )
                )

                for post in top5:
                    caption = clean_sns_text(post.get("caption"))
                    transcript_excerpt = ""
                    if acc.platform.upper() == "YOUTUBE" and post.get("post_url") and len(caption) < 180:
                        transcript_excerpt = await client.fetch_youtube_transcript(
                            video_url=str(post["post_url"]),
                            force_refresh=force_refresh,
                        )
                    summary_info = SnsRankingService.summarize_post_fallback(
                        post,
                        followers=int(res.get("followers", 0) or 0),
                        transcript=transcript_excerpt,
                    )
                    pub_at = post.get("published_at") or utcnow_naive()
                    content_body = caption or "(본문 없음)"
                    if transcript_excerpt:
                        content_body = f"{content_body}\n[영상 자막 발췌] {transcript_excerpt[:450]}"
                    quote = extract_best_evidence_quote(content_body) or content_body[:180]
                    spans, _ = compute_highlight_spans(content_body, quote)
                    raw_item = RawSourceItem(
                        project_id=project.id,
                        section_code=sec,
                        provider="SCRAPECREATORS",
                        channel=acc.platform.lower(),
                        title=f"[{acc.brand_label} TOP {post['rank_order']}] {caption[:60]}",
                        content=content_body,
                        source_url=sanitize_source_url(post.get("post_url")),
                        author=str(acc.handle or "")[:160],
                        published_at=pub_at,
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="POSITIVE",
                        review_status="PENDING",
                        metadata_json={
                            "views": post["views"],
                            "likes": post["likes"],
                            "comments": post["comments"],
                            **_growth_meta(post),
                            "thumbnail_url": post.get("thumbnail_url"),
                            "followers": res.get("followers", 0),
                            "is_creator_collab": post["is_creator_collab"],
                            **({"transcript_excerpt": transcript_excerpt} if transcript_excerpt else {}),
                            "why_trending": summary_info["why_trending"],
                        },
                    )
                    raw_sources.append(raw_item)
                    top_entities.append(
                        SnsTopPost(
                            project_id=project.id,
                            owner_type=acc.owner_type,
                            brand_label=acc.brand_label,
                            platform=acc.platform,
                            post_url=sanitize_source_url(post.get("post_url") or acc.account_url) or acc.account_url,
                            caption=caption,
                            published_at=pub_at,
                            views=post["views"],
                            likes=post["likes"],
                            comments=post["comments"],
                            engagement_score=post["engagement_score"],
                            rank_order=post["rank_order"],
                            shares=int(post.get("shares") or 0),
                            views_per_day=post.get("views_per_day"),
                            breakout_ratio=post.get("breakout_ratio"),
                            growth_basis=post.get("growth_basis"),
                            **_recent_fields(post),
                            is_creator_collab=post["is_creator_collab"],
                            key_takeaway=f"{summary_info['content_summary']} | {summary_info['why_trending']}"[:480],
                        )
                    )

                breakout_raw, breakout_entities = _breakout_records(
                    project=project,
                    section_code=sec,
                    owner_type=acc.owner_type,
                    brand_label=acc.brand_label,
                    platform=acc.platform,
                    handle=str(acc.handle or ""),
                    account_url=acc.account_url,
                    followers=int(res.get("followers", 0) or 0),
                    breakout=breakout,
                    top5=top5,
                )
                raw_sources.extend(breakout_raw)
                top_entities.extend(breakout_entities)

            collab_label = f"{project.brand_name} 협업"
            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == "SCRAPECREATORS",
                        RawSourceItem.channel != REDDIT_CHANNEL,  # Reddit 반응은 소비자 반응 단계가 관리
                        # 키워드 발굴 자료는 keyword_trend 단계가 관리
                        RawSourceItem.channel.notlike(f"%{KEYWORD_CHANNEL_SUFFIX}"),
                        new_items=raw_sources,
                    )
                    await session.execute(
                        delete(SnsTopPost).where(
                            SnsTopPost.project_id == project.id,
                            SnsTopPost.brand_label != collab_label,
                            SnsTopPost.rank_kind != KEYWORD_RANK_KIND,
                        )
                    )
                    session.add_all(top_entities)
                    session.add_all(snapshot_rows)  # 스냅샷은 지우지 않고 쌓는다
                    await session.commit()

            msg = f"SNS 기간 내 인기 게시물 {len(top_entities)}건 추출 완료"
            if account_errors:
                msg += f" (일부 계정 조회 실패: {len(account_errors)}건)"
            await ctx.update_subtask(
                key,
                status="COMPLETED" if top_entities or not account_errors else "PARTIAL_SUCCESS",
                progress_pct=100,
                collected_count=len(top_entities),
                error_message="; ".join(account_errors) if account_errors else None,
                log_message=msg,
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _supplement_missing_competitor_sns(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        """Auto-discover and fetch official SNS for competitors that were not manually registered."""
        key = "sns_official_top5"
        registered_comp_brands = {
            a.brand_label.strip()
            for a in project.sns_accounts
            if a.owner_type == "COMPETITOR" and (a.brand_label or "").strip()
        }
        missing_comps = [
            c for c in project.competitors[:MAX_COMPETITORS]
            if c.brand_name.strip() not in registered_comp_brands
        ]
        if not missing_comps:
            return

        try:
            async with self.session_factory() as session:
                all_raw = list(
                    (
                        await session.execute(
                            select(RawSourceItem).where(RawSourceItem.project_id == project.id)
                        )
                    )
                    .scalars()
                    .all()
                )
            discovered = discover_competitor_sns_targets(project, all_raw, registered_comp_brands)
            if not discovered:
                return

            client = ScrapeCreatorsClient()
            extra_posts: list[SnsTopPost] = []
            extra_raw: list[RawSourceItem] = []
            extra_snapshots: list[SnsPostSnapshot] = []
            snapshot_history = await self._load_snapshot_history(project.id)
            for acc in discovered:
                try:
                    res = await client.fetch_profile_and_posts(
                        platform=acc["platform"],
                        handle=acc["handle"],
                        account_url=acc["account_url"],
                        force_refresh=force_refresh,
                        since=project.period_start,
                    )
                except Exception as exc:
                    logger.debug("Auto-discovered competitor SNS fetch failed (%s): %s", acc["handle"], exc)
                    continue
                all_posts = res.get("posts") or []
                fetched_at = res.get("fetched_at") or utcnow_naive()
                previous = _previous_snapshots(snapshot_history, fetched_at)
                top5 = SnsRankingService.rank_top_posts(
                    posts=all_posts,
                    period_start=project.period_start,
                    period_end=project.period_end,
                    limit=5,
                    brand_keywords=[acc["brand_label"], project.product_name],
                    now=fetched_at,
                    previous=previous,
                )
                if not top5:
                    continue
                breakout = SnsRankingService.rank_breakout_posts(
                    posts=all_posts,
                    period_start=project.period_start,
                    period_end=project.period_end,
                    limit=3,
                    now=fetched_at,
                    previous=previous,
                )
                extra_snapshots.extend(
                    _snapshot_rows(
                        project=project,
                        owner_type="COMPETITOR",
                        brand_label=acc["brand_label"],
                        platform=acc["platform"],
                        posts=all_posts,
                        fetched_at=fetched_at,
                        history=snapshot_history,
                    )
                )
                collab_cnt = sum(1 for p in top5 if p.get("is_creator_collab"))
                summary_text = (
                    f"[{acc['brand_label']} 공식 {acc['platform']}] 계정 @{acc['handle']} | "
                    f"팔로워/구독자 {int(res.get('followers', 0)):,}명 | "
                    f"수집 게시물 {len(all_posts)}건 중 기간 내 TOP {len(top5)}건(크리에이터 협업 {collab_cnt}건)"
                )
                extra_raw.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=SectionCode.COMPETITOR.value,
                        provider="SCRAPECREATORS",
                        channel=f"{acc['platform'].lower()}_profile",
                        title=f"[{acc['brand_label']}] 공식 {acc['platform']} 계정 규모 ({int(res.get('followers', 0)):,}명)",
                        content=summary_text,
                        source_url=acc["account_url"],
                        author=str(acc["handle"] or "")[:160],
                        published_at=utcnow_naive(),
                        evidence_quote=summary_text,
                        highlight_spans=[{"start": 0, "end": len(summary_text), "quote": summary_text}],
                        sentiment="NEUTRAL",
                        review_status="APPROVED",
                        metadata_json={
                            "followers": int(res.get("followers", 0)),
                            "total_fetched_posts": len(all_posts),
                            "top_period_posts": len(top5),
                            "collab_count": collab_cnt,
                            "platform": acc["platform"],
                            "owner_type": "COMPETITOR",
                            "brand_label": acc["brand_label"],
                            "is_account_profile": True,
                            "auto_discovered": True,
                        },
                    )
                )
                for post in top5:
                    caption = clean_sns_text(post.get("caption"))
                    transcript_excerpt = ""
                    if acc["platform"].upper() == "YOUTUBE" and post.get("post_url") and len(caption) < 180:
                        transcript_excerpt = await client.fetch_youtube_transcript(
                            video_url=str(post["post_url"]),
                            force_refresh=force_refresh,
                        )
                    summary_info = SnsRankingService.summarize_post_fallback(
                        post,
                        followers=int(res.get("followers", 0) or 0),
                        transcript=transcript_excerpt,
                    )
                    pub_at = post.get("published_at") or utcnow_naive()
                    content_body = caption or "(본문 없음)"
                    if transcript_excerpt:
                        content_body = f"{content_body}\n[영상 자막 발췌] {transcript_excerpt[:450]}"
                    quote = extract_best_evidence_quote(content_body) or content_body[:180]
                    spans, _ = compute_highlight_spans(content_body, quote)
                    extra_raw.append(
                        RawSourceItem(
                            project_id=project.id,
                            section_code=SectionCode.COMPETITOR.value,
                            provider="SCRAPECREATORS",
                            channel=acc["platform"].lower(),
                            title=f"[{acc['brand_label']} TOP {post['rank_order']}] {caption[:60]}",
                            content=content_body,
                            source_url=sanitize_source_url(post.get("post_url")),
                            author=str(acc["handle"] or "")[:160],
                            published_at=pub_at,
                            evidence_quote=quote,
                            highlight_spans=spans,
                            sentiment="POSITIVE",
                            review_status="PENDING",
                            metadata_json={
                                "views": post["views"],
                                "likes": post["likes"],
                                "comments": post["comments"],
                                **_growth_meta(post),
                                "thumbnail_url": post.get("thumbnail_url"),
                                "followers": res.get("followers", 0),
                                "is_creator_collab": post["is_creator_collab"],
                                "auto_discovered": True,
                                **({"transcript_excerpt": transcript_excerpt} if transcript_excerpt else {}),
                                "why_trending": summary_info["why_trending"],
                            },
                        )
                    )
                    extra_posts.append(
                        SnsTopPost(
                            project_id=project.id,
                            owner_type="COMPETITOR",
                            brand_label=acc["brand_label"],
                            platform=acc["platform"],
                            post_url=sanitize_source_url(post.get("post_url") or acc["account_url"]) or acc["account_url"],
                            caption=caption,
                            published_at=pub_at,
                            views=post["views"],
                            likes=post["likes"],
                            comments=post["comments"],
                            engagement_score=post["engagement_score"],
                            rank_order=post["rank_order"],
                            shares=int(post.get("shares") or 0),
                            views_per_day=post.get("views_per_day"),
                            breakout_ratio=post.get("breakout_ratio"),
                            growth_basis=post.get("growth_basis"),
                            **_recent_fields(post),
                            is_creator_collab=post["is_creator_collab"],
                            key_takeaway=f"{summary_info['content_summary']} | {summary_info['why_trending']}"[:480],
                        )
                    )
                breakout_raw, breakout_entities = _breakout_records(
                    project=project,
                    section_code=SectionCode.COMPETITOR.value,
                    owner_type="COMPETITOR",
                    brand_label=acc["brand_label"],
                    platform=acc["platform"],
                    handle=str(acc["handle"] or ""),
                    account_url=acc["account_url"],
                    followers=int(res.get("followers", 0) or 0),
                    breakout=breakout,
                    top5=top5,
                    extra_meta={"auto_discovered": True},
                )
                extra_raw.extend(breakout_raw)
                extra_posts.extend(breakout_entities)
            if extra_posts:
                async with self._db_write_lock:
                    async with self.session_factory() as session:
                        session.add_all(extra_raw)
                        session.add_all(extra_posts)
                        session.add_all(extra_snapshots)
                        await session.commit()
                await ctx.update_subtask(
                    key,
                    log_message=f"미등록 경쟁사 SNS 자동 탐색으로 {len(extra_posts)}건 추가 수집",
                )
        except Exception as exc:
            logger.debug("Competitor SNS auto-discovery skipped for %s: %s", project.id, exc)

    async def _run_keyword_trend(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        """키워드·해시태그로 공식 계정 밖 틱톡·유튜브 게시물을 모아 인기·급성장 순 상위를 저장한다."""
        key = "keyword_trend"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=10, log_message="키워드·해시태그 콘텐츠 검색 시작")
        client = ScrapeCreatorsClient()
        try:
            keywords, hashtags = build_keyword_targets(project)
            if not keywords and not hashtags:
                await ctx.update_subtask(
                    key, status="COMPLETED", progress_pct=100, collected_count=0,
                    log_message="검색할 키워드가 없어 건너뛰었습니다.",
                )
                return
            tt_window, yt_window = search_windows(project.period_start, utcnow_naive().date())
            calls: list[tuple[str, str, Any]] = []
            for kw in keywords:
                calls.append((kw, "틱톡 키워드", client.search_tiktok_keyword(query=kw, date_posted=tt_window, force_refresh=force_refresh)))
                calls.append((kw, "유튜브", client.search_youtube_videos(query=kw, upload_date=yt_window, force_refresh=force_refresh)))
            for tag in hashtags:
                calls.append((f"#{tag}", "틱톡 해시태그", client.search_tiktok_hashtag(hashtag=tag, force_refresh=force_refresh)))

            results: list[tuple[str, list[dict[str, Any]]]] = []
            fetched_times: list[datetime] = []
            failures = 0
            for idx, (term, label, coro) in enumerate(calls, start=1):
                try:
                    posts, fetched_at = await coro
                    results.append((term, posts))
                    fetched_times.append(fetched_at)
                    msg = f"{label} '{term}' {len(posts)}건 ({idx}/{len(calls)})"
                except Exception as exc:
                    failures += 1
                    logger.warning("Keyword trend search failed (%s %s): %s", label, term, exc)
                    msg = f"{label} '{term}' 실패 ({idx}/{len(calls)})"
                await ctx.update_subtask(key, progress_pct=10 + int(idx / len(calls) * 70), log_message=msg)

            if not results:
                raise RuntimeError("키워드·해시태그 검색이 모두 실패했습니다.")

            fetched_at = min(fetched_times) if fetched_times else utcnow_naive()
            history = await self._load_snapshot_history(project.id)
            previous = _previous_snapshots(history, fetched_at)
            ranked = rank_keyword_posts(
                results,
                period_start=project.period_start,
                period_end=project.period_end,
                now=fetched_at,
                previous=previous,
            )
            sec = SectionCode.TREND_BENCHMARK.value
            raw_items: list[RawSourceItem] = []
            entities: list[SnsTopPost] = []
            for post in ranked:
                caption = clean_sns_text(post.get("caption"))
                url = sanitize_source_url(post.get("post_url"))
                if not url:
                    continue
                term = str(post.get("matched_term") or "")[:120]
                author = str(post.get("author") or "")[:160]
                content_body = caption or "(본문 없음)"
                quote = extract_best_evidence_quote(content_body) or content_body[:180]
                spans, _ = compute_highlight_spans(content_body, quote)
                raw_items.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=sec,
                        provider="SCRAPECREATORS",
                        channel=f"{post['platform'].lower()}{KEYWORD_CHANNEL_SUFFIX}",
                        title=f"[{term} 인기·급성장 {post['rank_order']}] {caption[:60]}",
                        content=content_body,
                        source_url=url,
                        author=author or None,
                        published_at=post.get("published_at"),
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="NEUTRAL",
                        review_status="PENDING",
                        metadata_json={
                            "views": post["views"],
                            "likes": post["likes"],
                            "comments": post["comments"],
                            **_growth_meta(post),
                            "thumbnail_url": post.get("thumbnail_url"),
                            "matched_term": term,
                            "author": author,
                            "author_followers": int(post.get("author_followers") or 0),
                            "hashtags": (post.get("hashtags") or [])[:8],
                            "is_keyword_trend": True,
                        },
                    )
                )
                entities.append(
                    SnsTopPost(
                        project_id=project.id,
                        owner_type=KEYWORD_OWNER_TYPE,
                        brand_label=term or "키워드",
                        platform=post["platform"],
                        post_url=url,
                        caption=caption,
                        published_at=post.get("published_at") or utcnow_naive(),
                        views=post["views"],
                        likes=post["likes"],
                        comments=post["comments"],
                        engagement_score=post["engagement_score"],
                        rank_order=post["rank_order"],
                        shares=int(post.get("shares") or 0),
                        views_per_day=post.get("views_per_day"),
                        breakout_ratio=post.get("breakout_ratio"),
                        growth_basis=post.get("growth_basis"),
                        **_recent_fields(post),
                        rank_kind=KEYWORD_RANK_KIND,
                        is_creator_collab=post["is_creator_collab"],
                        key_takeaway=(f"@{author} | " if author else "") + f"'{term}' 검색"[:480],
                    )
                )
            # 다음 수집의 최근 증가 계산을 위해 관련 검색 결과 전체(기간 내)를 스냅샷으로 남긴다
            relevant_by_url: dict[str, dict[str, Any]] = {}
            for term, posts in results:
                for p in posts:
                    url = str(p.get("post_url") or "")
                    if url and url not in relevant_by_url and is_relevant(p, term):
                        relevant_by_url[url] = p
            relevant_pool = list(relevant_by_url.values())
            snapshots: list[SnsPostSnapshot] = []
            for plat in sorted({str(p.get("platform") or "TIKTOK").upper() for p in relevant_pool}):
                snapshots.extend(
                    _snapshot_rows(
                        project=project,
                        owner_type=KEYWORD_OWNER_TYPE,
                        brand_label="키워드",
                        platform=plat,
                        posts=[p for p in relevant_pool if str(p.get("platform") or "TIKTOK").upper() == plat],
                        fetched_at=fetched_at,
                        history=history,
                    )
                )

            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == "SCRAPECREATORS",
                        RawSourceItem.channel.like(f"%{KEYWORD_CHANNEL_SUFFIX}"),
                        new_items=raw_items,
                    )
                    await session.execute(
                        delete(SnsTopPost).where(
                            SnsTopPost.project_id == project.id,
                            SnsTopPost.rank_kind == KEYWORD_RANK_KIND,
                        )
                    )
                    session.add_all(entities)
                    session.add_all(snapshots)
                    await session.commit()

            msg = (
                f"키워드 {len(keywords)}개·해시태그 {len(hashtags)}개 검색 → 관련 게시물 {len(relevant_pool)}건 중 기간 내 "
                f"인기·급성장 {len(entities)}건 저장"
            )
            if failures:
                msg += f" (검색 {failures}건 실패)"
            await ctx.update_subtask(
                key, status="COMPLETED", progress_pct=100, collected_count=len(entities), log_message=msg
            )
        except Exception as exc:
            await ctx.update_subtask(
                key, status="FAILED", progress_pct=100, error_message=str(exc), log_message=f"실패: {exc}"
            )

    async def _run_creator_collab(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "creator_collab"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=20, log_message="크리에이터 협업 콘텐츠 탐색 중")
        client = ScrapeCreatorsClient()
        try:
            keywords = [
                f"{project.brand_name} {project.product_name}",
                f"{project.brand_name} {project.product_name} 리뷰",
            ]
            posts: list[dict[str, Any]] = []
            async with heartbeat(ctx, key, "유튜브 협업 영상 검색 중"):
                for kw in keywords:
                    try:
                        found = await client.search_creator_collabs(
                            platform="YOUTUBE", keyword=kw, force_refresh=force_refresh
                        )
                    except Exception as kw_exc:
                        if not posts and kw == keywords[-1]:
                            raise
                        logger.warning("creator search failed for %s: %s", kw, kw_exc)
                        continue
                    posts = merge_unique_rows(posts, found, url_key="post_url")
                    await ctx.update_subtask(key, log_message=f"'{kw}' 검색 {len(found)}건")
            ranked = SnsRankingService.rank_top_posts(
                posts=posts,
                period_start=project.period_start,
                period_end=project.period_end,
                limit=5,
                brand_keywords=[project.brand_name, project.product_name],
            )
            collab_entities = [
                SnsTopPost(
                    project_id=project.id,
                    owner_type="OWN",
                    brand_label=f"{project.brand_name} 협업",
                    platform=p["platform"],
                    post_url=sanitize_source_url(p.get("post_url")) or "https://instagram.com",
                    caption=clean_sns_text(p.get("caption")),
                    published_at=p.get("published_at") or utcnow_naive(),
                    views=p["views"],
                    likes=p["likes"],
                    comments=p["comments"],
                    engagement_score=p["engagement_score"],
                    rank_order=p["rank_order"],
                    is_creator_collab=True,
                    key_takeaway=f"크리에이터 협업 | 좋아요 {p['likes']:,} / 댓글 {p['comments']:,}",
                )
                for p in ranked
            ]
            collab_label = f"{project.brand_name} 협업"
            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await session.execute(
                        delete(SnsTopPost).where(
                            SnsTopPost.project_id == project.id,
                            SnsTopPost.brand_label == collab_label,
                        )
                    )
                    session.add_all(collab_entities)
                    await session.commit()

            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(collab_entities),
                log_message=f"크리에이터 협업 {len(collab_entities)}건 수집 완료",
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _run_community_voc(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        key = "community_voc"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=20, log_message="국내 커뮤니티·블로그·카페 VOC 수집 중")
        client = ApifyClient()
        try:
            communities = (
                list(project.research_plan.target_communities)
                if project.research_plan and project.research_plan.target_communities
                else ["dcinside", "fmkorea", "theqoo", "clien", "naver_blog", "naver_cafe"]
            )
            keywords = [project.brand_name, project.product_name]
            competitors = list(project.competitors[:MAX_COMPETITORS])
            brand_names = [project.brand_name, *[c.brand_name for c in competitors]]
            extra_queries = [
                f"site:blog.naver.com {project.brand_name} {project.product_name} 후기",
                f"site:cafe.naver.com {project.brand_name} {project.product_name} 추천 단점",
            ]
            # 경쟁사도 브랜드마다 후기·단점 검색 — 브랜드별 소비자 반응 비교 장표가 비지 않게
            for comp in competitors:
                c_product = comp.product_name or project.product_name
                extra_queries.append(f"{comp.brand_name} {c_product} 후기 단점")
            if competitors:
                extra_queries.append(
                    f"{project.brand_name} vs {competitors[0].brand_name} {project.product_name} 비교 후기"
                )
            await ctx.update_subtask(
                key, progress_pct=30, log_message=f"커뮤니티 {len(communities)}곳·블로그·카페 검색 실행 ({', '.join(communities[:6])})"
            )
            async with heartbeat(ctx, key, "커뮤니티·블로그 검색 결과 대기 중"):
                rows = await client.collect_korean_community_voc(
                    keywords=keywords,
                    communities=communities,
                    extra_queries=extra_queries,
                    brand_names=brand_names,
                    force_refresh=force_refresh,
                )
            thin = thin_brands(rows, brand_names, minimum=VOC_MIN_PER_BRAND)
            if thin:
                # 반응이 적은 브랜드만 검색어를 바꿔 한 번 더 찾는다
                await ctx.update_subtask(
                    key, progress_pct=60, log_message=f"반응이 적은 브랜드 보강 검색: {', '.join(thin)}"
                )
                retry_queries: list[str] = []
                for b in thin:
                    retry_queries += [
                        f"site:blog.naver.com {b} {project.product_name} 사용기",
                        f"{b} {project.product_name} 내돈내산 장단점",
                    ]
                async with heartbeat(ctx, key, "보강 검색 결과 대기 중"):
                    extra = await client.collect_korean_community_voc(
                        keywords=[],
                        communities=[],
                        extra_queries=retry_queries,
                        brand_names=brand_names,
                        force_refresh=force_refresh,
                    )
                rows = merge_unique_rows(rows, extra)
                await ctx.update_subtask(key, log_message=f"보강 검색으로 {len(extra)}건 추가 확인")
            await ctx.update_subtask(key, progress_pct=80, log_message=f"검색 결과 {len(rows)}건 수신, 근거 문장 추출 중")
            entities: list[RawSourceItem] = []
            for r in rows:
                content = str(r.get("content") or r.get("title") or "")
                quote = extract_best_evidence_quote(content, keywords)
                spans, verified = compute_highlight_spans(content, quote)
                entities.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=SectionCode.CONSUMER.value,
                        provider="APIFY",
                        # 일반 웹 결과는 주소로 나눈다 (블로그·유튜브·언론·지식iN·커뮤니티·웹 문서)
                        channel=refine_channel(r.get("channel"), r.get("source_url")),
                        title=str(r.get("title") or "커뮤니티 게시글")[:480],
                        content=content,
                        source_url=sanitize_source_url(r.get("source_url")),
                        published_at=utcnow_naive(),
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="NEUTRAL",
                        review_status="PENDING",
                        metadata_json={
                            "is_quote_verified": verified,
                            **({"brand_name": r["brand_name"]} if r.get("brand_name") else {}),
                        },
                    )
                )

            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == "APIFY",
                        RawSourceItem.channel != "news_press",
                        new_items=entities,
                    )
                    await session.commit()

            reddit_items = await self._collect_reddit_voc(ctx, project, brand_names, force_refresh)
            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=len(entities) + len(reddit_items),
                log_message=(
                    f"커뮤니티·블로그·카페 VOC {len(entities)}건, 해외 커뮤니티(Reddit) {len(reddit_items)}건 저장 완료"
                ),
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"실패: {exc}",
            )

    async def _collect_reddit_voc(
        self,
        ctx: JobContext,
        project: Project,
        brand_names: list[str],
        force_refresh: bool,
    ) -> list[RawSourceItem]:
        """해외 커뮤니티(Reddit) 소비자 반응. 실패해도 국내 VOC 수집 결과는 그대로 둔다."""
        key = "community_voc"
        queries = [f"{project.brand_name} {project.product_name}", project.brand_name]
        queries += [b for b in brand_names[1:] if b]
        queries = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))
        client = ScrapeCreatorsClient()
        rows_by_query: list[tuple[str, list[dict[str, Any]]]] = []
        try:
            await ctx.update_subtask(key, progress_pct=90, log_message=f"해외 커뮤니티(Reddit) 검색 {len(queries)}건 실행")
            for q in queries:
                try:
                    rows_by_query.append(
                        (q, await client.search_reddit_posts(query=q, force_refresh=force_refresh))
                    )
                except Exception as exc:  # 검색어 하나 실패는 건너뛴다
                    logger.warning("Reddit search failed (%s): %s", q, exc)
            if not rows_by_query:
                # 검색이 모두 실패하면 지난번에 모은 Reddit 반응을 지우지 않는다
                await ctx.update_subtask(key, log_message="해외 커뮤니티(Reddit) 검색 실패로 건너뜀")
                return []
            items = reddit_rows_to_sources(project.id, rows_by_query, brand_names)
            claude = AnthropicClient()
            if items and claude.is_configured():
                translated = await translate_quotes_to_korean(items, claude)
                if translated:
                    await ctx.update_subtask(key, log_message=f"해외 커뮤니티 인용문 {translated}건 한국어 번역")
            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.provider == "SCRAPECREATORS",
                        RawSourceItem.channel == REDDIT_CHANNEL,
                        new_items=items,
                    )
                    await session.commit()
            return items
        except Exception as exc:
            logger.warning("Reddit VOC collection failed: %s", exc)
            await ctx.update_subtask(key, log_message=f"해외 커뮤니티(Reddit) 수집 건너뜀: {exc}")
            return []

    async def _run_creative_analysis(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        """장표 게시물 크리에이티브 5기준 평가 + 시즌·밈 리서치 + 종합 (#146).

        평가는 게시물 주소 기준으로 한 번만 한다 (force_refresh 여도 다시 평가하지 않음 — 비용 보호).
        배치·리서치 하나가 실패해도 나머지는 저장한다.
        """
        key = "creative_analysis"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=5, log_message="크리에이티브 분석 대상 게시물 확인")
        claude = AnthropicClient()
        if not claude.is_configured():
            await ctx.update_subtask(
                key, status="FAILED", progress_pct=100,
                error_message="ANTHROPIC_API_KEY 미설정", log_message="실패: Claude API 키가 없어 크리에이티브 분석을 건너뜀",
            )
            return
        try:
            async with self.session_factory() as session:
                posts = list(
                    (await session.execute(select(SnsTopPost).where(SnsTopPost.project_id == project.id))).scalars().all()
                )
                asset_ids = [p.media_asset_id for p in posts if p.media_asset_id]
                assets = (
                    list((await session.execute(select(MediaAsset).where(MediaAsset.id.in_(asset_ids)))).scalars().all())
                    if asset_ids
                    else []
                )
                done_rows = list(
                    (
                        await session.execute(
                            select(SnsCreativeAnalysis).where(SnsCreativeAnalysis.project_id == project.id)
                        )
                    ).scalars().all()
                )
            path_by_asset = {a.id: a.local_path for a in assets if a.is_valid and a.local_path}
            thumb_by_url = {
                p.post_url: path_by_asset[p.media_asset_id] for p in posts if p.media_asset_id in path_by_asset
            }
            analyses: dict[str, Any] = {r.post_url: {"scores": r.scores, "summary": r.summary} for r in done_rows}
            targets = select_posts_for_analysis(posts)
            todo = [p for p in targets if p.post_url not in analyses]
            batches = [todo[i : i + CREATIVE_BATCH_SIZE] for i in range(0, len(todo), CREATIVE_BATCH_SIZE)]
            await ctx.update_subtask(
                key, progress_pct=10,
                log_message=f"대상 {len(targets)}건 중 새로 평가 {len(todo)}건 ({len(batches)}회 호출), 기존 평가 {len(targets) - len(todo)}건 재사용",
            )
            failed_batches = 0
            for b_idx, batch in enumerate(batches, start=1):
                items = [(p, group_label(p, project.brand_name), encode_thumbnail(thumb_by_url.get(p.post_url))) for p in batch]
                try:
                    async with heartbeat(ctx, key, f"크리에이티브 평가 {b_idx}/{len(batches)} 응답 대기 중"):
                        raw = await claude.complete_json(
                            system_prompt=CREATIVE_SYSTEM_PROMPT,
                            user_prompt="",
                            user_content=build_batch_content(items),
                            max_tokens=4096,
                        )
                except Exception as exc:
                    failed_batches += 1
                    logger.warning("Creative batch %d failed for %s: %s", b_idx, project.id, exc)
                    await ctx.update_subtask(key, log_message=f"크리에이티브 평가 {b_idx}/{len(batches)} 실패: {exc}")
                    continue
                parsed = parse_batch_result(raw, len(batch))
                now = utcnow_naive()
                rows = []
                for idx, (p, _g, image) in enumerate(items, start=1):
                    res = parsed.get(idx)
                    if res is None:
                        continue
                    analyses[p.post_url] = res
                    rows.append(
                        SnsCreativeAnalysis(
                            project_id=project.id,
                            post_url=p.post_url,
                            platform=p.platform,
                            scores=res["scores"],
                            summary=res["summary"],
                            used_image=image is not None,
                            model=claude.model,
                            analyzed_at=now,
                        )
                    )
                if rows:
                    async with self._db_write_lock:
                        async with self.session_factory() as session:
                            session.add_all(rows)
                            await session.commit()
                await ctx.update_subtask(
                    key,
                    progress_pct=10 + int(b_idx / max(1, len(batches)) * 50),
                    log_message=f"크리에이티브 평가 {b_idx}/{len(batches)} — {len(rows)}/{len(batch)}건 저장",
                )

            # 시즌·밈 우수 사례 리서치
            research: list[dict[str, Any]] = []
            perplexity = PerplexityClient()
            queries = build_season_meme_queries(project)
            await ctx.update_subtask(key, progress_pct=62, log_message=f"시즌·밈 우수 사례 리서치 {len(queries)}건 요청")
            try:
                async with heartbeat(ctx, key, "시즌·밈 리서치 응답 대기 중"):
                    outcomes = await asyncio.gather(
                        *(
                            perplexity.research_topic(
                                topic_title=q.title,
                                query_prompt=q.prompt + exclusion_prompt_note(project),
                                force_refresh=force_refresh,
                            )
                            for q in queries
                        ),
                        return_exceptions=True,
                    )
            except Exception as exc:  # 키 미설정 등
                outcomes = [exc]
            research_items: list[RawSourceItem] = []
            for q, out in zip(queries, outcomes):
                if isinstance(out, Exception):
                    logger.warning("Season/meme research failed for %s: %s", project.id, out)
                    continue
                content = str(out.get("content") or "")
                citations = [str(c) for c in (out.get("citations") or []) if str(c).startswith("http")][
                    :SEASON_MEME_CITATION_LIMIT
                ]
                if not content:
                    continue
                research.append({"title": q.title, "content": content, "citations": citations})
                quote = extract_best_evidence_quote(content, [project.brand_name, project.industry_category])
                spans, verified = compute_highlight_spans(content, quote)
                research_items.append(
                    RawSourceItem(
                        project_id=project.id,
                        section_code=SectionCode.TREND_BENCHMARK.value,
                        provider="PERPLEXITY",
                        channel=SEASON_MEME_CHANNEL,
                        title=q.title[:480],
                        content=content,
                        source_url=sanitize_source_url(citations[0]) if citations else None,
                        published_at=utcnow_naive(),
                        evidence_quote=quote,
                        highlight_spans=spans,
                        sentiment="NEUTRAL",
                        review_status="PENDING",
                        metadata_json={
                            "citations": citations,
                            "citation_titles": {
                                str(sr.get("url")): str(sr.get("title"))[:120]
                                for sr in (out.get("search_results") or [])
                                if isinstance(sr, dict) and sr.get("url") and sr.get("title")
                            },
                            "is_quote_verified": verified,
                            "is_season_meme_research": True,
                        },
                    )
                )
            if research_items:
                async with self._db_write_lock:
                    async with self.session_factory() as session:
                        await replace_source_items(
                            session,
                            RawSourceItem.project_id == project.id,
                            RawSourceItem.channel == SEASON_MEME_CHANNEL,
                            new_items=research_items,
                        )
                        await session.commit()

            # 종합 1회 — 묶음별 평균·기준별 최고 사례 + 리서치 → 공통 패턴·시즌·밈 사례 표
            aggregate = aggregate_scores(targets, analyses, brand_name=project.brand_name, thumbnail_by_url=thumb_by_url)
            insight_saved = False
            if aggregate["analyzed"] or research:
                await ctx.update_subtask(key, progress_pct=80, log_message="크리에이티브 공통 패턴·시즌·밈 사례 종합 중")
                try:
                    async with heartbeat(ctx, key, "종합 응답 대기 중"):
                        raw_insight = await claude.complete_json(
                            system_prompt=SYNTHESIS_SYSTEM_PROMPT,
                            user_prompt=build_synthesis_prompt(aggregate, research, brand_name=project.brand_name),
                            max_tokens=3000,
                        )
                    allowed = {u for r in research for u in r["citations"]}
                    insight = sanitize_insight(raw_insight, allowed)
                    async with self._db_write_lock:
                        async with self.session_factory() as session:
                            await session.execute(delete(CreativeInsight).where(CreativeInsight.project_id == project.id))
                            session.add(CreativeInsight(project_id=project.id, payload=insight))
                            await session.commit()
                    insight_saved = True
                except Exception as exc:
                    logger.warning("Creative synthesis failed for %s: %s", project.id, exc)
                    await ctx.update_subtask(key, log_message=f"종합 실패: {exc}")

            analyzed = aggregate["analyzed"]
            if not analyzed and not research:
                raise RuntimeError("평가된 게시물과 리서치 결과가 모두 없음")
            msg = (
                f"게시물 {analyzed}/{len(targets)}건 크리에이티브 평가 · 시즌·밈 리서치 {len(research)}/{len(queries)}건"
                + (" · 종합 저장" if insight_saved else "")
            )
            if failed_batches:
                msg += f" (평가 호출 {failed_batches}회 실패)"
            await ctx.update_subtask(key, status="COMPLETED", progress_pct=100, collected_count=analyzed, log_message=msg)
        except Exception as exc:
            logger.exception("Creative analysis failed for %s", project.id)
            await ctx.update_subtask(
                key, status="FAILED", progress_pct=100, error_message=str(exc), log_message=f"실패: {exc}"
            )

    async def _research_items(
        self, project: Project, outcomes: list[tuple[str, Any]], *, channel: str, limit: int
    ) -> tuple[list[dict[str, Any]], list[RawSourceItem]]:
        """Perplexity 결과 → (프롬프트용 dict, 저장용 원문 자료). 실패·빈 응답은 건너뛴다."""
        research: list[dict[str, Any]] = []
        items: list[RawSourceItem] = []
        for title, out in outcomes:
            if isinstance(out, Exception) or not isinstance(out, dict):
                continue
            content = str(out.get("content") or "")
            citations = [str(c) for c in (out.get("citations") or []) if str(c).startswith("http")][:limit]
            if not content:
                continue
            research.append({"title": title, "content": content, "citations": citations})
            quote = extract_best_evidence_quote(content, [project.brand_name, project.industry_category])
            spans, verified = compute_highlight_spans(content, quote)
            items.append(
                RawSourceItem(
                    project_id=project.id,
                    section_code=SectionCode.TREND_BENCHMARK.value,
                    provider="PERPLEXITY",
                    channel=channel,
                    title=title[:480],
                    content=content,
                    source_url=sanitize_source_url(citations[0]) if citations else None,
                    published_at=utcnow_naive(),
                    evidence_quote=quote,
                    highlight_spans=spans,
                    sentiment="NEUTRAL",
                    review_status="PENDING",
                    metadata_json={
                        "citations": citations,
                        "citation_titles": {
                            str(sr.get("url")): str(sr.get("title"))[:120]
                            for sr in (out.get("search_results") or [])
                            if isinstance(sr, dict) and sr.get("url") and sr.get("title")
                        },
                        "is_quote_verified": verified,
                    },
                )
            )
        return research, items

    async def _run_award_case_study(
        self, ctx: JobContext, project: Project, force_refresh: bool
    ) -> None:
        """광고제 수상작 Case Study (#148): 후보 리서치 → 사례 선정 → 사례별 심층 리서치·케이스 필름 자막 → 11개 항목 정리.

        후보 리서치는 선정에만 쓰고 저장하지 않는다 (부록 출처는 사례 근거만). 사례 하나가 실패해도 나머지는 저장한다.
        """
        key = "award_case_study"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=5, log_message="광고제 수상작 후보 리서치 시작")
        claude = AnthropicClient()
        if not claude.is_configured():
            await ctx.update_subtask(
                key, status="FAILED", progress_pct=100,
                error_message="ANTHROPIC_API_KEY 미설정", log_message="실패: Claude API 키가 없어 수상작 분석을 건너뜀",
            )
            return
        perplexity = PerplexityClient()
        try:
            queries = build_discovery_queries(project)
            async with heartbeat(ctx, key, "수상작 후보 리서치 응답 대기 중"):
                outs = await asyncio.gather(
                    *(
                        perplexity.research_topic(
                            topic_title=q.title,
                            query_prompt=q.prompt + exclusion_prompt_note(project),
                            recency_filter=None,
                            force_refresh=force_refresh,
                        )
                        for q in queries
                    ),
                    return_exceptions=True,
                )
            discovery, _ = await self._research_items(
                project, [(q.title, o) for q, o in zip(queries, outs)], channel=AWARD_CASE_CHANNEL, limit=AWARD_CITATION_LIMIT
            )
            if not discovery:
                raise RuntimeError("수상작 후보 리서치 결과 없음")
            await ctx.update_subtask(key, progress_pct=25, log_message=f"후보 리서치 {len(discovery)}/{len(queries)}건 — 사례 선정 중")

            async with heartbeat(ctx, key, "사례 선정 응답 대기 중"):
                raw_sel = await claude.complete_json(
                    system_prompt=SELECTION_SYSTEM_PROMPT,
                    user_prompt=build_selection_prompt(project, discovery),
                    max_tokens=1500,
                )
            allowed = {u for r in discovery for u in r["citations"]}
            cases = sanitize_selection(raw_sel, allowed)
            if not cases:
                raise RuntimeError("수상 출처가 확인된 사례 없음")
            await ctx.update_subtask(
                key, progress_pct=35,
                log_message=f"사례 {len(cases)}건 선정: " + ", ".join(f"{c['brand']} '{c['campaign']}'" for c in cases),
            )

            deep_queries = [build_deep_dive_query(c) for c in cases]
            async with heartbeat(ctx, key, "사례별 심층 리서치 응답 대기 중"):
                deep_outs = await asyncio.gather(
                    *(
                        perplexity.research_topic(
                            topic_title=q.title,
                            query_prompt=q.prompt + exclusion_prompt_note(project),
                            recency_filter=None,
                            force_refresh=force_refresh,
                        )
                        for q in deep_queries
                    ),
                    return_exceptions=True,
                )
            scrape = ScrapeCreatorsClient()
            downloader = MediaDownloader()
            doc_extractor = WebDocumentImageExtractor(downloader=downloader)
            saved_cases: list[AwardCaseStudy] = []
            research_items: list[RawSourceItem] = []
            for idx, (case, q, out) in enumerate(zip(cases, deep_queries, deep_outs), start=1):
                research, items = await self._research_items(
                    project, [(q.title, out)], channel=AWARD_CASE_CHANNEL, limit=AWARD_CITATION_LIMIT
                )
                if not research:
                    await ctx.update_subtask(key, log_message=f"'{case['campaign']}' 심층 리서치 실패 — 건너뜀")
                    continue
                res = research[0]
                # 선정 근거가 된 수상 출처도 인용에 넣어 Why 항목이 가리킬 수 있게 한다
                citations = list(res["citations"])
                if case["source_url"] not in citations:
                    citations.append(case["source_url"])
                res["citations"] = citations
                items[0].metadata_json = {**(items[0].metadata_json or {}), "citations": citations}
                film = find_case_film_url(res["content"], citations)
                transcript = ""
                if film:
                    try:
                        transcript = await scrape.fetch_youtube_transcript(
                            video_url=film, force_refresh=force_refresh, max_chars=AWARD_TRANSCRIPT_MAX
                        )
                    except Exception:
                        transcript = ""
                try:
                    async with heartbeat(ctx, key, f"사례 {idx}/{len(cases)} 정리 응답 대기 중"):
                        raw_case = await claude.complete_json(
                            system_prompt=STRUCTURE_SYSTEM_PROMPT,
                            user_prompt=build_structure_prompt(case, res, transcript),
                            max_tokens=2500,
                        )
                except Exception as exc:
                    await ctx.update_subtask(key, log_message=f"'{case['campaign']}' 정리 실패: {exc}")
                    continue
                data = sanitize_case(raw_case, case, citations, film)
                if data is None:
                    await ctx.update_subtask(key, log_message=f"'{case['campaign']}' 수상 근거 출처 확인 불가 — 제외")
                    continue
                images: list[dict[str, Any]] = []
                thumb = youtube_thumbnail_url(film)
                if thumb:
                    dl = await downloader.download_image(project_id=project.id, image_url=thumb, prefix="award")
                    if dl and dl.get("local_path"):
                        images.append({"local_path": dl["local_path"], "caption": "케이스 필름", "source_url": film})
                for page in data["sources"][:3]:
                    if len(images) >= 2:
                        break
                    if page == film:
                        continue
                    try:
                        got = await doc_extractor.extract_and_download(project_id=project.id, page_url=page, max_images=1)
                    except Exception:
                        got = []
                    if got and got[0].get("local_path"):
                        images.append({"local_path": got[0]["local_path"], "caption": site_name(page), "source_url": page})
                saved_cases.append(
                    AwardCaseStudy(
                        project_id=project.id,
                        rank_order=len(saved_cases) + 1,
                        brand=data["brand"],
                        campaign=data["campaign"],
                        award=data["award"],
                        headline=data["headline"],
                        items=data["items"],
                        case_film_url=film,
                        images=images,
                        sources=data["sources"],
                    )
                )
                research_items.extend(items)
                filled = sum(1 for c in data["items"].values() if c["source_url"])
                await ctx.update_subtask(
                    key,
                    progress_pct=35 + int(idx / len(cases) * 60),
                    log_message=(
                        f"사례 {idx}/{len(cases)} '{data['campaign']}' — 11개 항목 중 출처 확인 {filled}개"
                        + (" · 케이스 필름 자막 반영" if transcript else "")
                        + f" · 이미지 {len(images)}장"
                    ),
                )

            if not saved_cases:
                raise RuntimeError("저장할 수 있는 사례 없음 (수상 근거 출처 확인 실패)")
            async with self._db_write_lock:
                async with self.session_factory() as session:
                    await session.execute(delete(AwardCaseStudy).where(AwardCaseStudy.project_id == project.id))
                    session.add_all(saved_cases)
                    await replace_source_items(
                        session,
                        RawSourceItem.project_id == project.id,
                        RawSourceItem.channel == AWARD_CASE_CHANNEL,
                        new_items=research_items,
                    )
                    await session.commit()
            await ctx.update_subtask(
                key, status="COMPLETED", progress_pct=100, collected_count=len(saved_cases),
                log_message=f"광고제 수상작 사례 {len(saved_cases)}/{len(cases)}건 저장",
            )
        except Exception as exc:
            logger.exception("Award case study failed for %s", project.id)
            await ctx.update_subtask(
                key, status="FAILED", progress_pct=100, error_message=str(exc), log_message=f"실패: {exc}"
            )

    async def _run_media_archiving(self, ctx: JobContext, project_id: str) -> None:
        key = "media_archiving"
        await ctx.update_subtask(key, status="RUNNING", progress_pct=15, log_message="참조·근거 문서 이미지 로컬 아카이빙 중")
        downloader = MediaDownloader()
        doc_extractor = WebDocumentImageExtractor(downloader=downloader)
        archived_count = 0
        doc_archived_count = 0
        try:
            async with self.session_factory() as session:
                posts = list(
                    (
                        await session.execute(
                            select(SnsTopPost).where(SnsTopPost.project_id == project_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                all_raw_items = list(
                    (
                        await session.execute(
                            select(RawSourceItem).where(RawSourceItem.project_id == project_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                sns_raw_items = [r for r in all_raw_items if r.provider == "SCRAPECREATORS"]
                url_by_post_url = {
                    r.source_url: (r.metadata_json or {}).get("thumbnail_url")
                    for r in sns_raw_items
                    if r.source_url
                }
                raw_id_by_post_url = {
                    r.source_url: r.id
                    for r in sns_raw_items
                    if r.source_url and not (r.metadata_json or {}).get("is_account_profile")
                }

                for post in posts:
                    rank_label = {"BREAKOUT": "급성장", "KEYWORD": "키워드"}.get(post.rank_kind, "TOP")
                    candidate_urls: list[str] = []
                    raw_url = url_by_post_url.get(post.post_url)
                    if raw_url:
                        candidate_urls.append(str(raw_url))
                    if post.platform == "YOUTUBE" and post.post_url:
                        vid_match = re.search(r"(?:v=|/shorts/|youtu\.be/)([A-Za-z0-9_-]{6,})", post.post_url)
                        if vid_match:
                            vid = vid_match.group(1)
                            for q in ("hqdefault.jpg", "mqdefault.jpg"):
                                yt_url = f"https://i.ytimg.com/vi/{vid}/{q}"
                                if yt_url not in candidate_urls:
                                    candidate_urls.append(yt_url)

                    downloaded = None
                    for cand_url in candidate_urls:
                        downloaded = await downloader.download_image(
                            project_id=project_id,
                            image_url=cand_url,
                            prefix=f"sns_{post.rank_order}",
                        )
                        if downloaded is not None:
                            break
                    if downloaded is None:
                        downloaded = downloader.create_placeholder_card(
                            project_id=project_id,
                            filename=f"sns_{post.owner_type.lower()}_{post.rank_order}_{post.id[:8]}.png",
                            title=f"{post.brand_label} | {post.platform} {rank_label} {post.rank_order}",
                            subtitle=post.key_takeaway or post.caption[:60],
                        )
                    asset = MediaAsset(
                        project_id=project_id,
                        source_item_id=raw_id_by_post_url.get(post.post_url),
                        asset_type="SNS_THUMBNAIL",
                        original_url=sanitize_source_url(downloaded.get("original_url")),
                        local_path=downloaded["local_path"],
                        caption=f"[{post.brand_label}] {post.platform} {rank_label} {post.rank_order}",
                        annotation_text=post.key_takeaway,
                        width=downloaded["width"],
                        height=downloaded["height"],
                        is_valid=downloaded["is_valid"],
                    )
                    session.add(asset)
                    await session.flush()
                    post.media_asset_id = asset.id
                    archived_count += 1
                    if archived_count % 5 == 0 or archived_count == len(posts):
                        await ctx.update_subtask(
                            key,
                            progress_pct=15 + int(archived_count / max(1, len(posts)) * 35),
                            log_message=f"SNS 썸네일 {archived_count}/{len(posts)}건 저장",
                        )

                # 근거 문서(뉴스·블로그·카페·커뮤니티·리서치 출처 URL) 대표 이미지 크롤링
                await session.execute(
                    delete(MediaAsset).where(
                        MediaAsset.project_id == project_id,
                        MediaAsset.asset_type == "DOCUMENT_IMAGE",
                    )
                )
                doc_candidates: list[tuple[RawSourceItem, list[str]]] = []
                # 5_TREND_BENCHMARK 리서치 출처는 브랜드별 사례 이미지 확보를 위해 최우선 처리
                prioritized_items = sorted(
                    all_raw_items,
                    key=lambda r: (
                        0 if r.section_code == SectionCode.TREND_BENCHMARK.value else 1,
                        0 if r.provider == "PERPLEXITY" else 1,
                    ),
                )
                for item in prioritized_items:
                    if item.provider == "SCRAPECREATORS" or item.provider == "KOSIS":
                        continue
                    is_trend_ppx = (
                        item.section_code == SectionCode.TREND_BENCHMARK.value
                        and item.provider == "PERPLEXITY"
                    )
                    urls: list[str] = []
                    if item.source_url and item.source_url.startswith(("http://", "https://")):
                        urls.append(item.source_url)
                    cit_limit = 10 if is_trend_ppx else 3
                    for cit in ((item.metadata_json or {}).get("citations") or [])[:cit_limit]:
                        c_url = str(cit or "").strip()
                        if c_url.startswith(("http://", "https://")) and c_url not in urls:
                            urls.append(c_url)
                    if urls:
                        doc_candidates.append((item, urls))
                doc_candidates = doc_candidates[:DOC_IMAGE_ARCHIVE_LIMIT]

                if doc_candidates:
                    await ctx.update_subtask(
                        key,
                        progress_pct=55,
                        log_message=f"근거 문서 {len(doc_candidates)}건 대표 이미지 크롤링 중",
                    )
                    sem = asyncio.Semaphore(6)

                    async def _fetch_doc_images(
                        src_item: RawSourceItem, candidate_pages: list[str]
                    ) -> tuple[RawSourceItem, list[dict[str, Any]]]:
                        async with sem:
                            found: list[dict[str, Any]] = []
                            is_trend_ppx = (
                                src_item.section_code == SectionCode.TREND_BENCHMARK.value
                                and src_item.provider == "PERPLEXITY"
                            )
                            max_imgs = 8 if is_trend_ppx else (2 if src_item.provider == "PERPLEXITY" else 1)
                            per_page_limit = 1 if is_trend_ppx else max_imgs
                            cit_titles = (
                                (src_item.metadata_json or {}).get("citation_titles")
                                if isinstance(src_item.metadata_json, dict)
                                else {}
                            ) or {}
                            for page_url in candidate_pages:
                                imgs = await doc_extractor.extract_and_download(
                                    project_id=project_id,
                                    page_url=page_url,
                                    max_images=min(per_page_limit, max_imgs - len(found)),
                                )
                                for img in imgs:
                                    img["_page_url"] = page_url
                                    img["_page_title"] = cit_titles.get(page_url) or src_item.title
                                found.extend(imgs)
                                if len(found) >= max_imgs:
                                    break
                            return src_item, found

                    doc_results = await asyncio.gather(
                        *(_fetch_doc_images(it, urls) for it, urls in doc_candidates),
                        return_exceptions=True,
                    )
                    for res_entry in doc_results:
                        if isinstance(res_entry, Exception):
                            continue
                        src_item, imgs = res_entry
                        for dl in imgs:
                            page_title = str(dl.get("_page_title") or src_item.title or "근거 문서 이미지")
                            page_url = str(dl.get("_page_url") or "")
                            session.add(
                                MediaAsset(
                                    project_id=project_id,
                                    source_item_id=src_item.id,
                                    asset_type="DOCUMENT_IMAGE",
                                    original_url=sanitize_source_url(dl.get("original_url")),
                                    local_path=dl["local_path"],
                                    caption=page_title[:480],
                                    annotation_text=(
                                        page_url[:480]
                                        if page_url and src_item.section_code == SectionCode.TREND_BENCHMARK.value
                                        else (src_item.evidence_quote[:480] if src_item.evidence_quote else None)
                                    ),
                                    width=dl["width"],
                                    height=dl["height"],
                                    is_valid=dl["is_valid"],
                                )
                            )
                            doc_archived_count += 1

                await session.commit()

            total_archived = archived_count + doc_archived_count
            await ctx.update_subtask(
                key,
                status="COMPLETED",
                progress_pct=100,
                collected_count=total_archived,
                log_message=f"SNS 썸네일 {archived_count}건 · 근거 문서 이미지 {doc_archived_count}건 아카이빙 완료",
            )
        except Exception as exc:
            await ctx.update_subtask(
                key,
                status="FAILED",
                progress_pct=100,
                error_message=str(exc),
                log_message=f"미디어 아카이빙 오류: {exc}",
            )
