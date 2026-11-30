from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class ApiCostBucket(BaseModel):
    calls: int = 0
    cost_usd: float = 0.0
    cost_krw: float = 0.0
    unknown_calls: int = Field(0, description="금액을 확인하지 못한 호출 수 (합계에 포함되지 않음)")


class ApiCostProviderRow(ApiCostBucket):
    provider: str
    label: str
    basis: list[str] = Field(default_factory=list, description="REPORTED·PRICE_TABLE·FREE·UNKNOWN")


class ApiCostStageRow(ApiCostBucket):
    stage: str


class ProjectApiCostResponse(BaseModel):
    project_id: str
    has_records: bool
    total: ApiCostBucket
    by_provider: list[ApiCostProviderRow]
    by_stage: list[ApiCostStageRow]
    first_call_at: datetime | None = None
    last_call_at: datetime | None = None
    fx_rate_min: float | None = None
    fx_rate_max: float | None = None


class ProjectApiCostTotal(BaseModel):
    cost_krw: float
    calls: int
    unknown_calls: int
