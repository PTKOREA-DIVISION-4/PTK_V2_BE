from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, LongText, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.project import Project


class RawSourceItem(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Collected raw document, post, review, or research snippet with evidence span."""

    __tablename__ = "raw_source_items"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    section_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    content: Mapped[str] = mapped_column(LongText, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    author: Mapped[str | None] = mapped_column(String(160), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    evidence_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    highlight_spans: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    sentiment: Mapped[str] = mapped_column(String(16), nullable=False, default="NEUTRAL")
    review_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PENDING", index=True
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )

    project: Mapped["Project"] = relationship(back_populates="raw_sources")
    media_assets: Mapped[list["MediaAsset"]] = relationship(
        back_populates="source_item",
        cascade="all, delete-orphan",
    )


class MediaAsset(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Archived local visual asset (SNS thumbnail, video keyframe, annotated example, chart)."""

    __tablename__ = "media_assets"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_item_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("raw_source_items.id", ondelete="SET NULL"), nullable=True
    )
    asset_type: Mapped[str] = mapped_column(String(32), nullable=False)
    original_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    local_path: Mapped[str] = mapped_column(String(512), nullable=False)
    caption: Mapped[str | None] = mapped_column(String(500), nullable=True)
    annotation_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    project: Mapped["Project"] = relationship(back_populates="media_assets")
    source_item: Mapped["RawSourceItem | None"] = relationship(back_populates="media_assets")


class DataLabSeries(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Naver DataLab Search Trend / Shopping Insight time-series and transparent metrics."""

    __tablename__ = "datalab_series"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    metric_type: Mapped[str] = mapped_column(String(32), nullable=False)  # SEARCH_TREND | SHOPPING_INSIGHT
    group_label: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_type: Mapped[str] = mapped_column(String(24), nullable=False)  # OWN | COMPETITOR | INDUSTRY
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    time_unit: Mapped[str] = mapped_column(String(16), nullable=False, default="week")
    points_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    cumulative_index_sum: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    share_of_search_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    growth_rate_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    peak_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    peak_value: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    methodology_note: Mapped[str] = mapped_column(String(500), nullable=False)

    project: Mapped["Project"] = relationship(back_populates="datalab_series")


class SnsTopPost(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Period-filtered TOP 5 official SNS posts or creator collaboration posts per brand."""

    __tablename__ = "sns_top_posts"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_type: Mapped[str] = mapped_column(String(24), nullable=False)  # OWN | COMPETITOR
    brand_label: Mapped[str] = mapped_column(String(120), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    post_url: Mapped[str] = mapped_column(Text, nullable=False)
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    views: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    likes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    comments: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    engagement_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rank_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 공유 수 — TikTok·Facebook 공유, X 리트윗+인용 (인스타그램·유튜브는 미제공 → 0)
    shares: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 급성장 지표: 게시 후 하루 평균 조회(조회 미제공 채널은 반응 수), 계정 기간 내 중앙값 대비 배수
    views_per_day: Mapped[float | None] = mapped_column(Float, nullable=True)
    breakout_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 위 두 지표의 기준: views(조회수) | reactions(좋아요+댓글+공유) — 계정 단위로 정해진다
    growth_basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 직전 스냅샷 대비 최근 증가 (같은 기준 수치) — 직전 수집이 없으면 모두 None
    recent_delta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recent_growth_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    recent_interval_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 하루 평균 최근 증가량의 계정 중앙값 대비 배수
    recent_growth_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    # TOP = 누적 반응 TOP 5, BREAKOUT = 계정 평소 대비 급성장 게시물 (같은 게시물이 둘 다일 수 있음)
    rank_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="TOP", server_default="TOP")
    is_creator_collab: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    media_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("media_assets.id", ondelete="SET NULL"), nullable=True
    )
    key_takeaway: Mapped[str | None] = mapped_column(String(500), nullable=True)

    project: Mapped["Project"] = relationship(back_populates="sns_top_posts")


class SnsPostSnapshot(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """수집할 때마다 남기는 게시물 수치 기록 — 다음 수집에서 최근 증가량·증가율을 계산한다.

    재수집해도 지우지 않는다 (프로젝트 삭제 시 FK CASCADE 로 함께 삭제).
    """

    __tablename__ = "sns_post_snapshots"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_type: Mapped[str] = mapped_column(String(24), nullable=False)
    brand_label: Mapped[str] = mapped_column(String(120), nullable=False)
    post_url: Mapped[str] = mapped_column(Text, nullable=False)
    views: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    likes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    comments: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shares: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 수치의 시각 — 캐시 응답이면 캐시 저장 시각 (같은 시각 기록은 다시 남기지 않는다)
    captured_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class SnsCreativeAnalysis(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """게시물 1건의 크리에이티브 5기준 평가 (Claude 가 썸네일·캡션·지표를 보고 1~5점 + 근거).

    게시물 주소 기준으로 한 번 평가하면 재수집 때 다시 평가하지 않는다 (비용 절감).
    `scores` = {기준 키: {"score": 1~5, "reason": 근거 한 줄}} — 키는 creative_analysis_service.CREATIVE_CRITERIA.
    """

    __tablename__ = "sns_creative_analyses"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    post_url: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    scores: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    summary: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    # 썸네일을 함께 보고 평가했는지 (없으면 캡션·지표만으로 평가)
    used_image: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    analyzed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class CreativeInsight(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """프로젝트별 크리에이티브 종합 — 공통 패턴 문장과 시즌·밈 우수 사례 (수집할 때마다 교체).

    `payload` = {"headcopy", "patterns": [...], "own_gap", "cases": [{brand, campaign, season_context,
    meme_usage, performance, implication, source_url}]}
    """

    __tablename__ = "creative_insights"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class AwardCaseStudy(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """광고제 수상작·우수 캠페인 사례 1건 — 11개 세부 분석 항목과 출처 (수집할 때마다 교체).

    `items` = {항목 키: {"text": 한 문장, "source_url": 출처 또는 null}} — 키는 award_case_service.AWARD_CASE_ITEMS.
    `images` = [{"local_path", "caption", "source_url"}]
    """

    __tablename__ = "award_case_studies"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rank_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    brand: Mapped[str] = mapped_column(String(120), nullable=False)
    campaign: Mapped[str] = mapped_column(String(200), nullable=False)
    award: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    headline: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    items: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    case_film_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    images: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
