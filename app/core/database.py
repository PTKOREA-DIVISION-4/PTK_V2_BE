from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings


def build_engine(database_url: str | None = None, echo: bool | None = None) -> AsyncEngine:
    settings = get_settings()
    url = database_url or settings.DATABASE_URL
    is_sqlite = url.startswith("sqlite")

    kwargs: dict[str, Any] = {
        "echo": settings.DEBUG if echo is None else echo,
        "future": True,
    }
    if not is_sqlite:
        kwargs.update(
            {
                "pool_pre_ping": True,
                "pool_recycle": 1800,
                "pool_size": 10,
                "max_overflow": 20,
            }
        )
    return create_async_engine(url, **kwargs)


engine: AsyncEngine = build_engine()
AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async SQLAlchemy session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


def _ensure_project_columns(sync_conn: Any) -> None:
    """Idempotently add newer optional columns to existing projects tables (MySQL & SQLite)."""
    inspector = inspect(sync_conn)
    if not inspector.has_table("projects"):
        return
    existing = {col["name"] for col in inspector.get_columns("projects")}
    dialect = sync_conn.dialect.name
    additions = [
        ("target_audience", "VARCHAR(160) NULL"),
        ("benchmark_brands", "JSON NULL" if dialect != "sqlite" else "TEXT NULL"),
        ("excluded_brands", "JSON NULL" if dialect != "sqlite" else "TEXT NULL"),
        ("brief_note", "TEXT NULL"),
        ("product_category", "VARCHAR(80) NULL"),
    ]
    for col_name, col_ddl in additions:
        if col_name not in existing:
            sync_conn.execute(text(f"ALTER TABLE projects ADD COLUMN {col_name} {col_ddl}"))


def _ensure_slide_draft_columns(sync_conn: Any) -> None:
    """Idempotently add newer optional columns to existing slide_drafts tables (MySQL & SQLite)."""
    inspector = inspect(sync_conn)
    if not inspector.has_table("slide_drafts"):
        return
    existing = {col["name"] for col in inspector.get_columns("slide_drafts")}
    dialect = sync_conn.dialect.name
    additions = [
        ("evidence_map_json", "JSON NULL" if dialect != "sqlite" else "TEXT NULL"),
    ]
    for col_name, col_ddl in additions:
        if col_name not in existing:
            sync_conn.execute(text(f"ALTER TABLE slide_drafts ADD COLUMN {col_name} {col_ddl}"))


def _ensure_sns_top_post_columns(sync_conn: Any) -> None:
    """Idempotently add SNS growth-metric columns to existing sns_top_posts tables (MySQL & SQLite)."""
    inspector = inspect(sync_conn)
    if not inspector.has_table("sns_top_posts"):
        return
    existing = {col["name"] for col in inspector.get_columns("sns_top_posts")}
    additions = [
        ("shares", "INTEGER NOT NULL DEFAULT 0"),
        ("views_per_day", "FLOAT NULL"),
        ("breakout_ratio", "FLOAT NULL"),
        ("growth_basis", "VARCHAR(16) NULL"),
        ("recent_delta", "INTEGER NULL"),
        ("recent_growth_pct", "FLOAT NULL"),
        ("recent_interval_hours", "FLOAT NULL"),
        ("recent_growth_ratio", "FLOAT NULL"),
        ("rank_kind", "VARCHAR(16) NOT NULL DEFAULT 'TOP'"),
    ]
    for col_name, col_ddl in additions:
        if col_name not in existing:
            sync_conn.execute(text(f"ALTER TABLE sns_top_posts ADD COLUMN {col_name} {col_ddl}"))


def _ensure_url_text_columns(sync_conn: Any) -> None:
    """Idempotently widen legacy VARCHAR(1024) URL columns to TEXT on MySQL so long tracking URLs never fail with 1406."""
    if sync_conn.dialect.name == "sqlite":
        return
    inspector = inspect(sync_conn)
    targets = (
        ("raw_source_items", "source_url", "TEXT NULL"),
        ("media_assets", "original_url", "TEXT NULL"),
        ("sns_top_posts", "post_url", "TEXT NOT NULL"),
        ("sns_accounts", "account_url", "TEXT NOT NULL"),
        ("fact_items", "source_url", "TEXT NULL"),
    )
    for table_name, col_name, col_ddl in targets:
        if not inspector.has_table(table_name):
            continue
        col_map = {col["name"]: col for col in inspector.get_columns(table_name)}
        col_info = col_map.get(col_name)
        if not col_info:
            continue
        type_str = str(col_info.get("type") or "").upper()
        if "TEXT" not in type_str:
            sync_conn.execute(text(f"ALTER TABLE {table_name} MODIFY COLUMN {col_name} {col_ddl}"))


def _ensure_qa_feedback_nullable(sync_conn: Any) -> None:
    """Allow qa_feedbacks.project_id to be NULL on existing MySQL tables for global page feedback."""
    if sync_conn.dialect.name == "sqlite":
        return
    inspector = inspect(sync_conn)
    if not inspector.has_table("qa_feedbacks"):
        return
    col_map = {col["name"]: col for col in inspector.get_columns("qa_feedbacks")}
    proj_col = col_map.get("project_id")
    if proj_col and not proj_col.get("nullable", True):
        sync_conn.execute(text("ALTER TABLE qa_feedbacks MODIFY COLUMN project_id VARCHAR(36) NULL"))


async def init_db(target_engine: AsyncEngine | None = None) -> None:
    """Create all ORM tables if they do not exist yet and apply safe additive columns."""
    from app.models import Base  # noqa: F401 - ensures all models are registered

    eng = target_engine or engine
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_project_columns)
        await conn.run_sync(_ensure_slide_draft_columns)
        await conn.run_sync(_ensure_sns_top_post_columns)
        await conn.run_sync(_ensure_url_text_columns)
        await conn.run_sync(_ensure_qa_feedback_nullable)
