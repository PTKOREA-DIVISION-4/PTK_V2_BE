from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import OwnerType, ReviewStatus, SectionCode, SnsPlatform


class CollectionRunRequest(BaseModel):
    force_refresh: bool = Field(
        default=False,
        description="true일 경우 24시간 응답 캐시를 무시하고 외부 API를 새로 호출",
    )
    selected_sources: list[str] | None = Field(
        default=None,
        description="특정 서브태스크만 실행할 때 지정 (미지정 시 조사 계획 기반 전체 실행)",
        examples=[["perplexity_research", "naver_datalab", "sns_official_top5", "creator_collab", "community_voc"]],
    )


class CollectionRetryRequest(BaseModel):
    subtask_keys: list[str] = Field(
        ...,
        min_length=1,
        description="재시도할 실패/부족 서브태스크 키 목록",
        examples=[["community_voc", "sns_official_top5"]],
    )
    force_refresh: bool = True


class HighlightSpan(BaseModel):
    start: int = Field(..., ge=0)
    end: int = Field(..., ge=0)
    quote: str


class MediaAssetResponse(BaseModel):
    id: str
    asset_type: str
    original_url: str | None = None
    local_path: str
    caption: str | None = None
    annotation_text: str | None = None
    width: int = 0
    height: int = 0
    is_valid: bool = True


class SourceItemSummary(BaseModel):
    id: str
    section_code: SectionCode
    provider: str
    channel: str
    title: str
    source_url: str | None = None
    author: str | None = None
    published_at: datetime | None = None
    evidence_quote: str | None = None
    sentiment: str
    # 소비자 게시글 반응 키워드 (같은 뜻끼리 묶은 대표 키워드, #152). 판정 전·중립이면 없음
    voc_keyword: str | None = None
    # 분석 제외 브랜드(계열 브랜드) 원문으로 판정돼 장표 생성에서 빠지는지 (#156). 판정은 장표 생성 때 이뤄진다
    brand_excluded: bool = False
    review_status: ReviewStatus
    has_media: bool = False
    thumbnail_path: str | None = None


class SourceItemDetail(SourceItemSummary):
    content: str
    highlight_spans: list[HighlightSpan] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    media_assets: list[MediaAssetResponse] = Field(default_factory=list)


class SourceFacetCounts(BaseModel):
    total: int = 0
    by_review_status: dict[str, int] = Field(default_factory=dict)
    by_section: dict[str, int] = Field(default_factory=dict)
    by_channel: dict[str, int] = Field(default_factory=dict)
    by_provider: dict[str, int] = Field(default_factory=dict)


class SourceListResponse(BaseModel):
    items: list[SourceItemSummary]
    facets: SourceFacetCounts
    total: int
    page: int
    page_size: int


class SourceBulkUpdateRequest(BaseModel):
    source_ids: list[str] = Field(
        default_factory=list,
        description="대상 소스 ID 목록 (filter_all_matching=true일 경우 생략 가능)",
    )
    review_status: ReviewStatus = Field(..., examples=["APPROVED"])
    filter_section: SectionCode | None = None
    filter_channel: str | None = None
    filter_all_matching: bool = Field(
        default=False,
        description="현재 필터 조건에 해당하는 항목 전체를 일괄 채택/제외할 때 true",
    )


class SourceBulkUpdateResponse(BaseModel):
    updated_count: int
    review_status: ReviewStatus
    facets: SourceFacetCounts


class DataLabPoint(BaseModel):
    period: str
    ratio: float


class DataLabSeriesResponse(BaseModel):
    id: str
    metric_type: str
    group_label: str
    owner_type: OwnerType
    period_start: date
    period_end: date
    time_unit: str
    points: list[DataLabPoint]
    cumulative_index_sum: float
    share_of_search_pct: float
    growth_rate_pct: float
    peak_date: str | None = None
    peak_value: float
    methodology_note: str


class DataLabOverviewResponse(BaseModel):
    project_id: str
    search_trends: list[DataLabSeriesResponse] = Field(default_factory=list)
    shopping_insights: list[DataLabSeriesResponse] = Field(default_factory=list)
    methodology_summary: str


class CreativeCriterionScore(BaseModel):
    score: int = Field(ge=1, le=5)
    reason: str = ""


class SnsCreativeScoresResponse(BaseModel):
    """크리에이티브 5기준 평가 — 키: visual, storytelling, season_context, meme_trend, engagement."""

    scores: dict[str, CreativeCriterionScore] = Field(default_factory=dict)
    summary: str = ""
    used_image: bool = Field(default=False, description="썸네일을 함께 보고 평가했는지")


class SnsTopPostResponse(BaseModel):
    id: str
    owner_type: OwnerType
    brand_label: str
    platform: SnsPlatform
    post_url: str
    caption: str
    published_at: datetime
    views: int
    likes: int
    comments: int
    engagement_score: float
    rank_order: int
    is_creator_collab: bool
    media_asset: MediaAssetResponse | None = None
    key_takeaway: str | None = None
    shares: int = Field(default=0, description="공유 수 (TikTok·Facebook 공유, X 리트윗+인용 / 인스타그램·유튜브 미제공 0)")
    views_per_day: float | None = Field(
        default=None, description="게시 후 경과일 대비 하루 평균 조회 (조회 미제공 계정은 좋아요+댓글+공유)"
    )
    breakout_ratio: float | None = Field(
        default=None, description="같은 계정 기간 내 게시물 중앙값 대비 배수 (기간 내 게시물 5건 미만이면 null)"
    )
    growth_basis: str | None = Field(
        default=None, description="views_per_day·breakout_ratio 의 기준: views(조회수) | reactions(좋아요+댓글+공유)"
    )
    recent_delta: int | None = Field(
        default=None, description="직전 수집 대비 증가량 (growth_basis 기준 수치, 직전 수집이 6시간 이상 앞설 때만)"
    )
    recent_growth_pct: float | None = Field(default=None, description="직전 수집 대비 증가율(%)")
    recent_interval_hours: float | None = Field(default=None, description="직전 수집과의 간격(시간)")
    recent_growth_ratio: float | None = Field(
        default=None, description="하루 평균 최근 증가량의 계정 중앙값 대비 배수 (표본 5건 미만이면 null)"
    )
    rank_kind: str = Field(default="TOP", description="TOP = 누적 반응 TOP 5, BREAKOUT = 계정 평소 대비 급성장 게시물")
    creative: SnsCreativeScoresResponse | None = Field(
        default=None, description="크리에이티브 5기준 평가 (creative_analysis 수집 전이면 null)"
    )


class SeasonMemeCaseResponse(BaseModel):
    brand: str
    campaign: str
    season_context: str = ""
    meme_usage: str = ""
    performance: str = ""
    implication: str = ""
    source_url: str


class CreativeSummaryResponse(BaseModel):
    headcopy: str = Field(default="", description="크리에이티브 격차 핵심 한 문장")
    patterns: list[str] = Field(default_factory=list, description="공통 성공 패턴·자사 공백·적용 방향")
    cases: list[SeasonMemeCaseResponse] = Field(
        default_factory=list, description="시즌·문화 맥락·밈 활용 우수 사례 (리서치 인용 출처가 있는 것만)"
    )


class AwardCaseItem(BaseModel):
    text: str
    source_url: str | None = Field(default=None, description="근거 출처 (리서치 인용 또는 케이스 필름). 없으면 text 는 '공개 자료 없음'")


class AwardCaseImage(BaseModel):
    local_path: str
    caption: str = ""
    source_url: str | None = None


class AwardCaseResponse(BaseModel):
    rank_order: int
    brand: str
    campaign: str
    award: str = Field(default="", description="광고제·연도·부문·등급")
    headline: str = ""
    items: dict[str, AwardCaseItem] = Field(
        default_factory=dict,
        description="11개 세부 분석 항목 — 키: background, objective, insight, creative_idea, storytelling, usp, "
        "visual_production, differentiation, why, performance, implication",
    )
    case_film_url: str | None = None
    images: list[AwardCaseImage] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)


class AwardCasesResponse(BaseModel):
    project_id: str
    cases: list[AwardCaseResponse] = Field(default_factory=list)


class SnsTopPostsOverviewResponse(BaseModel):
    project_id: str
    period_start: date
    period_end: date
    own_top_posts: list[SnsTopPostResponse] = Field(default_factory=list)
    competitor_top_posts: list[SnsTopPostResponse] = Field(default_factory=list)
    creator_collabs: list[SnsTopPostResponse] = Field(default_factory=list)
    keyword_posts: list[SnsTopPostResponse] = Field(
        default_factory=list,
        description="키워드·해시태그 검색으로 찾은 공식 계정 밖 인기·급성장 게시물 (owner_type INDUSTRY, brand_label = 걸린 검색어)",
    )
    breakout_posts: list[SnsTopPostResponse] = Field(
        default_factory=list,
        description="계정 평소 대비 반응 2배 이상 급성장 게시물 (자사·경쟁사, 계정당 최대 3건, TOP 5 와 겹칠 수 있음)",
    )
    creative_summary: CreativeSummaryResponse | None = Field(
        default=None, description="크리에이티브 종합 (creative_analysis 수집 전이면 null)"
    )
