from __future__ import annotations

from sqlalchemy import Float, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ApiUsageEvent(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """실제로 외부 API 를 호출한 1건의 비용 기록 (캐시 재사용은 비용이 없으므로 기록하지 않는다).

    단가와 환율은 호출 시점 값을 그대로 저장해, 나중에 단가·환율이 바뀌어도 그 당시 금액이 유지된다.
    """

    __tablename__ = "api_usage_events"

    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    job_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # REPORTED: API 가 청구 금액을 직접 알려줌 / PRICE_TABLE: 사용량 × 공시 단가 / FREE: 무료 API / UNKNOWN: 금액 확인 못 함
    cost_basis: Mapped[str] = mapped_column(String(16), nullable=False)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    pricing_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usd_krw_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fx_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cost_krw: Mapped[float | None] = mapped_column(Float, nullable=True)
