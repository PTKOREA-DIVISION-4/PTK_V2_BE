from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_admin_token
from app.core.config import get_settings
from app.core.logging_setup import read_recent_logs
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
