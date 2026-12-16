from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routers import (
    admin_monitor,
    collections,
    exports,
    jobs,
    projects,
    qa_feedbacks,
    research_plans,
    reviews,
)
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, init_db
from app.core.exceptions import AppException
from app.core.job_manager import JobManager
from app.core.logging_setup import configure_persistent_logging
from app.core.usage_scope import UsageScope, current_usage_scope

logger = logging.getLogger("app.http")

_PROJECT_PATH_RE = re.compile(r"/projects/([0-9a-fA-F-]{36})(?:/|$)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.session_factory = AsyncSessionLocal
    app.state.job_manager = JobManager(AsyncSessionLocal)
    if settings.DB_AUTO_CREATE_TABLES:
        await init_db()
    await app.state.job_manager.recover_interrupted_jobs()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    configure_persistent_logging(settings.logs_dir)
    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description=(
            "PTKOREA Factbook Generator Backend API. "
            "단일 브랜드·제품 단위 리서치, 5종 API 비동기 수집, 일괄 검수·기획자 코멘트 윤문, "
            "사전 QC 검증 및 0~5장 표준 목차 PPTX 출력을 제공합니다."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_origin_regex=settings.CORS_ORIGIN_REGEX or None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def attach_usage_scope(request: Request, call_next):
        # /projects/{id}/... 요청 안에서 바로 나가는 API 호출(코멘트 윤문 등)도 그 팩트북 비용으로 기록
        match = _PROJECT_PATH_RE.search(request.url.path)
        factory = getattr(request.app.state, "session_factory", None)
        token = (
            current_usage_scope.set(UsageScope(project_id=match.group(1), session_factory=factory))
            if match
            else None
        )
        try:
            return await call_next(request)
        finally:
            if token is not None:
                current_usage_scope.reset(token)

    @app.exception_handler(AppException)
    async def handle_app_exception(request: Request, exc: AppException) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("%s %s -> %s (%s): %s", request.method, request.url.path, exc.status_code, exc.code, exc.message)
        else:
            logger.warning("%s %s -> %s (%s): %s", request.method, request.url.path, exc.status_code, exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=exc.to_error_envelope())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        logger.warning(
            "422 ValidationError %s %s -> %s",
            request.method,
            request.url.path,
            exc.errors(),
        )
        return JSONResponse(
            status_code=422,
            content=jsonable_encoder(
                {
                    "error": {
                        "code": "REQUEST_VALIDATION_ERROR",
                        "message": "요청 데이터 형식이 올바르지 않습니다.",
                        "user_action_hint": "필수 입력 항목과 날짜/URL 형식을 확인해 주세요.",
                        "details": exc.errors(),
                        "retryable": False,
                    }
                }
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("500 UnhandledException %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "서버 내부 오류가 발생했습니다.",
                    "user_action_hint": "잠시 후 다시 시도해 주세요. 문제가 계속되면 서버 로그를 확인해 주세요.",
                    "details": [],
                    "retryable": True,
                }
            },
        )

    @app.get("/health", tags=["System"])
    async def health_check() -> dict[str, object]:
        return {
            "status": "ok",
            "app_name": settings.APP_NAME,
            "api_readiness": settings.api_key_readiness(),
        }

    prefix = settings.API_V1_PREFIX
    app.include_router(projects.router, prefix=prefix)
    app.include_router(research_plans.router, prefix=prefix)
    app.include_router(collections.router, prefix=prefix)
    app.include_router(reviews.router, prefix=prefix)
    app.include_router(exports.router, prefix=prefix)
    app.include_router(jobs.router, prefix=prefix)
    app.include_router(qa_feedbacks.router, prefix=prefix)
    app.include_router(qa_feedbacks.global_router, prefix=prefix)
    app.include_router(admin_monitor.router, prefix=prefix)

    # Serve locally archived thumbnails & captures for frontend review UI
    app.mount("/media", StaticFiles(directory=str(settings.media_dir)), name="media")

    return app


app = create_app()
