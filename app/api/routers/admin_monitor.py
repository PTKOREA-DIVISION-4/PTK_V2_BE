from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin_token
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.core.logging_setup import read_recent_logs
from app.models.qa_feedback import QaFeedback
from app.schemas.common import ErrorEnvelope
from app.schemas.qa_feedback import (
    QaFeedbackCategory,
    QaFeedbackResponse,
    QaFeedbackStatus,
    QaFeedbackStatusUpdateRequest,
)
from app.services import monitor_service

router = APIRouter(
    prefix="/admin/monitor",
    tags=["Admin. Monitoring"],
    dependencies=[Depends(require_admin_token)],
    responses={403: {"model": ErrorEnvelope}, 503: {"model": ErrorEnvelope}},
)


@router.get("/overview", summary="운영 현황: 서버 상태·작업 현황과 실패 원인·API 비용")
async def get_overview(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await monitor_service.build_overview(db)


@router.get("/connectivity", summary="컨테이너에서 외부 API 접속 점검 (응답 시간·실패 원인)")
async def get_connectivity() -> dict[str, Any]:
    return await monitor_service.check_connectivity()


@router.get("/logs", summary="영구 볼륨 파일 로그(api.log) 최근 줄 조회")
async def get_recent_logs(
    lines: int = Query(default=200, ge=1, le=2000),
    q: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    logs_dir = get_settings().logs_dir
    matched = read_recent_logs(logs_dir, lines=lines, query=q)
    return {
        "log_file": str(logs_dir / "api.log"),
        "count": len(matched),
        "lines": matched,
    }


@router.get(
    "/qa-feedbacks",
    response_model=list[QaFeedbackResponse],
    summary="전체 프로젝트 PoC 피드백 취합 조회",
)
async def list_all_qa_feedbacks(
    status: QaFeedbackStatus | None = Query(default=None),
    category: QaFeedbackCategory | None = Query(default=None),
    project_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
) -> list[QaFeedbackResponse]:
    stmt = select(QaFeedback).order_by(QaFeedback.created_at.desc()).limit(limit)
    if status is not None:
        stmt = stmt.where(QaFeedback.status == status)
    if category is not None:
        stmt = stmt.where(QaFeedback.category == category)
    if project_id is not None:
        stmt = stmt.where(QaFeedback.project_id == project_id)
    rows = (await db.execute(stmt)).scalars().all()
    return [QaFeedbackResponse.model_validate(r) for r in rows]


@router.patch(
    "/qa-feedbacks/{feedback_id}",
    response_model=QaFeedbackResponse,
    summary="피드백 처리 상태 변경",
)
async def update_qa_feedback_status(
    feedback_id: str,
    payload: QaFeedbackStatusUpdateRequest,
    db: AsyncSession = Depends(get_db),
) -> QaFeedbackResponse:
    row = await db.get(QaFeedback, feedback_id)
    if not row:
        raise NotFoundError(f"피드백({feedback_id})을 찾을 수 없습니다.")
    row.status = payload.status
    await db.commit()
    await db.refresh(row)
    return QaFeedbackResponse.model_validate(row)


@router.get("/qa-feedbacks/export.csv", summary="PoC 피드백 CSV 다운로드")
async def export_qa_feedbacks_csv(db: AsyncSession = Depends(get_db)) -> Response:
    stmt = select(QaFeedback).order_by(QaFeedback.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ID",
            "작성일시(UTC)",
            "프로젝트명",
            "범위",
            "단계",
            "슬라이드번호",
            "슬라이드유형",
            "유형",
            "내용",
            "상태",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r.id,
                r.created_at.isoformat() if r.created_at else "",
                r.project_name,
                r.scope,
                r.stage,
                r.slide_order or "",
                r.slide_type or "",
                r.category,
                r.content,
                r.status,
            ]
        )

    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="poc_qa_feedbacks.csv"'},
    )
