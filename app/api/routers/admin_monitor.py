from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin_token
from app.schemas.common import ErrorEnvelope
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
