from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.exceptions import NotFoundError
from app.models.project import Project
from app.models.qa_feedback import QaFeedback
from app.schemas.common import ErrorEnvelope
from app.schemas.qa_feedback import QaFeedbackCreateRequest, QaFeedbackResponse

router = APIRouter(
    prefix="/projects/{project_id}/qa-feedbacks",
    tags=["QA Feedback"],
    responses={404: {"model": ErrorEnvelope}},
)


@router.get("", response_model=list[QaFeedbackResponse], summary="프로젝트 피드백 목록 조회")
async def list_project_qa_feedbacks(
    project_id: str,
    db: AsyncSession = Depends(get_db),
) -> list[QaFeedbackResponse]:
    project = await db.get(Project, project_id)
    if not project:
        raise NotFoundError(f"프로젝트({project_id})를 찾을 수 없습니다.")
    stmt = (
        select(QaFeedback)
        .where(QaFeedback.project_id == project_id)
        .order_by(QaFeedback.created_at.desc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [QaFeedbackResponse.model_validate(r) for r in rows]


@router.post(
    "",
    response_model=QaFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
    summary="프로젝트/슬라이드 피드백 작성",
)
async def create_qa_feedback(
    project_id: str,
    payload: QaFeedbackCreateRequest,
    db: AsyncSession = Depends(get_db),
) -> QaFeedbackResponse:
    project = await db.get(Project, project_id)
    if not project:
        raise NotFoundError(f"프로젝트({project_id})를 찾을 수 없습니다.")

    row = QaFeedback(
        project_id=project.id,
        project_name=project.name,
        scope=payload.scope,
        stage=payload.stage,
        slide_id=payload.slide_id if payload.scope == "SLIDE" else None,
        slide_order=payload.slide_order if payload.scope == "SLIDE" else None,
        slide_type=payload.slide_type if payload.scope == "SLIDE" else None,
        section_code=payload.section_code if payload.scope == "SLIDE" else None,
        category=payload.category,
        content=payload.content.strip(),
        status="OPEN",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return QaFeedbackResponse.model_validate(row)


@router.delete(
    "/{feedback_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="피드백 삭제",
)
async def delete_qa_feedback(
    project_id: str,
    feedback_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    row = await db.get(QaFeedback, feedback_id)
    if not row or row.project_id != project_id:
        raise NotFoundError(f"피드백({feedback_id})을 찾을 수 없습니다.")
    await db.delete(row)
    await db.commit()


global_router = APIRouter(
    prefix="/qa-feedbacks",
    tags=["QA Feedback"],
    responses={404: {"model": ErrorEnvelope}},
)


@global_router.get("", response_model=list[QaFeedbackResponse], summary="전역(페이지) 피드백 목록 조회")
async def list_global_qa_feedbacks(
    db: AsyncSession = Depends(get_db),
) -> list[QaFeedbackResponse]:
    stmt = select(QaFeedback).order_by(QaFeedback.created_at.desc()).limit(50)
    rows = (await db.execute(stmt)).scalars().all()
    return [QaFeedbackResponse.model_validate(r) for r in rows]


@global_router.post(
    "",
    response_model=QaFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
    summary="전역(프로젝트 외부 포함) 피드백 작성",
)
async def create_global_qa_feedback(
    payload: QaFeedbackCreateRequest,
    db: AsyncSession = Depends(get_db),
) -> QaFeedbackResponse:
    row = QaFeedback(
        project_id=None,
        project_name="서비스 전반",
        scope=payload.scope,
        stage=payload.stage,
        slide_id=None,
        slide_order=None,
        slide_type=None,
        section_code=None,
        category=payload.category,
        content=payload.content.strip(),
        status="OPEN",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return QaFeedbackResponse.model_validate(row)


@global_router.delete(
    "/{feedback_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="전역 피드백 삭제",
)
async def delete_global_qa_feedback(
    feedback_id: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    row = await db.get(QaFeedback, feedback_id)
    if not row:
        raise NotFoundError(f"피드백({feedback_id})을 찾을 수 없습니다.")
    await db.delete(row)
    await db.commit()
