from __future__ import annotations

import hmac

from fastapi import Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.exceptions import AppException
from app.core.job_manager import JobManager


def get_job_manager(request: Request) -> JobManager:
    jm = getattr(request.app.state, "job_manager", None)
    if jm is None:
        jm = JobManager(AsyncSessionLocal)
        request.app.state.job_manager = jm
    return jm


def get_session_factory(request: Request):
    return getattr(request.app.state, "session_factory", AsyncSessionLocal)


def get_idempotency_key(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str | None:
    return idempotency_key.strip() if idempotency_key else None


def require_admin_token(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    expected = get_settings().ADMIN_TOKEN.strip()
    if not expected:
        raise AppException(
            code="ADMIN_DISABLED",
            message="관리자 토큰이 설정되지 않아 모니터링을 쓸 수 없습니다.",
            user_action_hint="서버 .env 에 ADMIN_TOKEN 을 설정해 주세요.",
            status_code=503,
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise AppException(
            code="ADMIN_FORBIDDEN",
            message="관리자 토큰이 올바르지 않습니다.",
            user_action_hint="관리자 토큰을 다시 입력해 주세요.",
            status_code=403,
        )


__all__ = ["AsyncSession", "get_db", "get_job_manager", "get_session_factory", "get_idempotency_key", "require_admin_token"]
