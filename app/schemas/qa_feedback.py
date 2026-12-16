from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

QaFeedbackScope = Literal["SLIDE", "STAGE", "OVERALL"]
QaFeedbackStage = Literal["HOME", "WIZARD", "COLLECT", "REVIEW", "OVERVIEW", "EXPORT"]
QaFeedbackCategory = Literal[
    "FACT_ERROR",
    "COPY_TONE",
    "LAYOUT_CHART",
    "DATA_MISSING",
    "UX_REQUEST",
    "OTHER",
]
QaFeedbackStatus = Literal["OPEN", "REVIEWED", "RESOLVED"]


class QaFeedbackCreateRequest(BaseModel):
    scope: QaFeedbackScope = "SLIDE"
    stage: QaFeedbackStage = "REVIEW"
    slide_id: str | None = Field(default=None, max_length=36)
    slide_order: int | None = Field(default=None, ge=1)
    slide_type: str | None = Field(default=None, max_length=60)
    section_code: str | None = Field(default=None, max_length=10)
    category: QaFeedbackCategory = "OTHER"
    content: str = Field(min_length=2, max_length=4000)


class QaFeedbackStatusUpdateRequest(BaseModel):
    status: QaFeedbackStatus


class QaFeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str | None = None
    project_name: str
    scope: QaFeedbackScope
    stage: QaFeedbackStage
    slide_id: str | None = None
    slide_order: int | None = None
    slide_type: str | None = None
    section_code: str | None = None
    category: QaFeedbackCategory
    content: str
    status: QaFeedbackStatus
    created_at: datetime
    updated_at: datetime
