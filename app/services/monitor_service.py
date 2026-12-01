"""운영 모니터링: 서버 상태, 작업 현황·실패 원인, API 비용, 외부 API 연결 점검 (#97).

DB 는 naive UTC 로 저장하므로 '오늘'·'이번 달' 경계는 KST 로 계산한 뒤 UTC 로 바꿔 비교한다.
"""

from __future__ import annotations

import asyncio
import os
from collections import deque
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.integrations.base_client import describe_failure
from app.models.api_usage import ApiUsageEvent
from app.models.base import utcnow_naive
from app.models.job import AsyncJob, JobSubtask
from app.models.project import Project
from app.services.api_cost_service import PROVIDER_LABELS

KST = timedelta(hours=9)
PROCESS_STARTED_AT = utcnow_naive()
# 진행 중인데 이 시간 동안 갱신이 없으면 멈춘 것으로 본다
STALL_AFTER = timedelta(minutes=10)
FAILED_JOB_STATUSES = ("FAILED", "PARTIAL_SUCCESS")
JOB_TYPE_LABELS = {
    "COLLECTION": "데이터 수집",
    "SLIDE_GENERATION": "장표 생성",
    "EXPORT": "PPTX 내보내기",
}
CONNECTIVITY_TIMEOUT_SECONDS = 10.0
# 최근 점검 결과를 프로세스 메모리에 남겨 응답 시간 추이를 그린다 (재배포하면 비워진다)
CONNECTIVITY_HISTORY: deque[dict[str, Any]] = deque(maxlen=60)


def _kst_day_start_utc(now_utc: datetime) -> datetime:
    kst = now_utc + KST
    return datetime(kst.year, kst.month, kst.day) - KST


def _kst_month_start_utc(now_utc: datetime) -> datetime:
    kst = now_utc + KST
    return datetime(kst.year, kst.month, 1) - KST


def _seconds(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None:
        return None
    return round((b - a).total_seconds(), 1)


# ---------------------------------------------------------------- 서버 상태


def _memory() -> dict[str, Any] | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    values: dict[str, int] = {}
    for line in meminfo.read_text().splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[key] = int(parts[0]) * 1024
    total = values.get("MemTotal")
    available = values.get("MemAvailable")
    if not total or available is None:
        return None
    return {"total_bytes": total, "available_bytes": available, "used_pct": round((1 - available / total) * 100, 1)}


def _disk(path: Path) -> dict[str, Any]:
    usage = shutil.disk_usage(path)
    return {
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "used_pct": round(usage.used / usage.total * 100, 1) if usage.total else None,
    }


async def _db_check(session: AsyncSession) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        await session.execute(text("SELECT 1"))
        return {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 1), "error": None}
    except Exception as exc:  # DB 가 죽어도 화면은 떠야 한다
        return {"ok": False, "latency_ms": None, "error": type(exc).__name__}


async def server_status(session: AsyncSession, now: datetime) -> dict[str, Any]:
    settings = get_settings()
    try:
        load = [round(v, 2) for v in os.getloadavg()]
    except OSError:
        load = None
    return {
        "commit": settings.APP_COMMIT or None,
        "app_env": settings.APP_ENV,
        "started_at": PROCESS_STARTED_AT,
        "uptime_seconds": _seconds(PROCESS_STARTED_AT, now),
        "disk": _disk(settings.storage_root_path),
        "memory": _memory(),
        "load_avg": load,
        "db": await _db_check(session),
        "api_keys": settings.api_key_readiness(),
    }


# ---------------------------------------------------------------- 작업 현황


async def job_status(session: AsyncSession, now: datetime) -> dict[str, Any]:
    since_7d = now - timedelta(days=7)
    since_24h = now - timedelta(hours=24)

    jobs = list(
        (
            await session.execute(
                select(AsyncJob, Project.name)
                .join(Project, Project.id == AsyncJob.project_id)
                .where(
                    (AsyncJob.created_at >= _kst_day_start_utc(now) - timedelta(days=13))
                    | AsyncJob.status.in_(["PENDING", "RUNNING"])
                )
                .order_by(AsyncJob.created_at.desc())
            )
        ).all()
    )
    job_ids = [j.id for j, _ in jobs]
    subtasks: dict[str, list[JobSubtask]] = {}
    if job_ids:
        for sub in (
            await session.execute(select(JobSubtask).where(JobSubtask.job_id.in_(job_ids)))
        ).scalars():
            subtasks.setdefault(sub.job_id, []).append(sub)

    counts_24h: dict[str, int] = {}
    counts_7d: dict[str, int] = {}
    durations: dict[str, list[float]] = {}
    running: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    day_start = _kst_day_start_utc(now)
    daily_jobs: dict[str, dict[str, int]] = {
        (day_start - timedelta(days=13 - i) + KST).strftime("%Y-%m-%d"): {
            "COMPLETED": 0, "PARTIAL_SUCCESS": 0, "FAILED": 0, "CANCELLED": 0
        }
        for i in range(14)
    }

    for job, project_name in jobs:
        day = daily_jobs.get((job.created_at + KST).strftime("%Y-%m-%d"))
        if day is not None and job.status in day:
            day[job.status] += 1
        if job.created_at >= since_7d:
            counts_7d[job.status] = counts_7d.get(job.status, 0) + 1
            if job.created_at >= since_24h:
                counts_24h[job.status] = counts_24h.get(job.status, 0) + 1
        base = {
            "id": job.id,
            "project_id": job.project_id,
            "project_name": project_name,
            "job_type": job.job_type,
            "job_label": JOB_TYPE_LABELS.get(job.job_type, job.job_type),
            "status": job.status,
        }
        if job.status in ("PENDING", "RUNNING"):
            logs = list(job.logs_json or [])
            running.append(
                {
                    **base,
                    "progress_pct": job.progress_pct,
                    "started_at": job.started_at,
                    "elapsed_seconds": _seconds(job.started_at or job.created_at, now),
                    "last_log": logs[-1] if logs else None,
                    "stalled": job.updated_at is not None and now - job.updated_at > STALL_AFTER,
                }
            )
            continue
        dur = _seconds(job.started_at, job.finished_at)
        if dur is not None and job.status == "COMPLETED":
            durations.setdefault(job.job_type, []).append(dur)
        failed_subs = [s for s in subtasks.get(job.id, []) if s.status == "FAILED"]
        if job.status in FAILED_JOB_STATUSES and len(failures) < 20:
            failures.append(
                {
                    **base,
                    "error_message": job.error_message,
                    "failed_subtasks": [
                        {"key": s.subtask_key, "label": s.label, "error_message": s.error_message}
                        for s in failed_subs
                    ],
                    "finished_at": job.finished_at,
                    "duration_seconds": dur,
                }
            )

    return {
        "counts_24h": counts_24h,
        "counts_7d": counts_7d,
        "running": running,
        "recent_failures": failures,
        "daily_14d": [{"date": d, **v} for d, v in daily_jobs.items()],
        "avg_duration_seconds_7d": {
            k: round(sum(v) / len(v), 1) for k, v in durations.items() if v
        },
    }


# ---------------------------------------------------------------- 비용


def _cost_bucket() -> dict[str, Any]:
    return {"cost_krw": 0.0, "calls": 0, "unknown_calls": 0}


def _add_cost(b: dict[str, Any], krw: float | None, usd: float | None) -> None:
    b["calls"] += 1
    if krw is None or usd is None:
        b["unknown_calls"] += 1
    else:
        b["cost_krw"] += krw


async def cost_status(session: AsyncSession, now: datetime) -> dict[str, Any]:
    day_start = _kst_day_start_utc(now)
    month_start = _kst_month_start_utc(now)
    since_14d = day_start - timedelta(days=13)
    rows = (
        await session.execute(
            select(
                ApiUsageEvent.created_at,
                ApiUsageEvent.provider,
                ApiUsageEvent.project_id,
                ApiUsageEvent.cost_krw,
                ApiUsageEvent.cost_usd,
            ).where(ApiUsageEvent.created_at >= min(month_start, since_14d))
        )
    ).all()
    names = dict((await session.execute(select(Project.id, Project.name))).all())

    today, month = _cost_bucket(), _cost_bucket()
    by_provider: dict[str, dict[str, Any]] = {}
    by_project: dict[str, dict[str, Any]] = {}
    daily: dict[str, float] = {
        (since_14d + KST + timedelta(days=i)).strftime("%Y-%m-%d"): 0.0 for i in range(14)
    }
    daily_by_provider: dict[str, dict[str, float]] = {d: {} for d in daily}
    for created_at, provider, project_id, krw, usd in rows:
        day_key = (created_at + KST).strftime("%Y-%m-%d")
        if day_key in daily and krw is not None:
            daily[day_key] += krw
            bucket = daily_by_provider[day_key]
            bucket[provider] = bucket.get(provider, 0.0) + krw
        if created_at >= day_start:
            _add_cost(today, krw, usd)
        if created_at >= month_start:
            _add_cost(month, krw, usd)
            _add_cost(by_provider.setdefault(provider, _cost_bucket()), krw, usd)
            _add_cost(by_project.setdefault(project_id, _cost_bucket()), krw, usd)

    return {
        "today": today,
        "month": month,
        "by_provider_month": [
            {"provider": p, "label": PROVIDER_LABELS.get(p, p), **v}
            for p, v in sorted(by_provider.items(), key=lambda kv: -kv[1]["cost_krw"])
        ],
        "top_projects_month": [
            {"project_id": pid, "project_name": names.get(pid, pid), **v}
            for pid, v in sorted(by_project.items(), key=lambda kv: -kv[1]["cost_krw"])[:10]
        ],
        "daily_14d": [
            {
                "date": d,
                "cost_krw": round(v, 1),
                "by_provider": {p: round(x, 1) for p, x in daily_by_provider[d].items()},
            }
            for d, v in daily.items()
        ],
        "provider_labels": PROVIDER_LABELS,
    }


async def build_overview(session: AsyncSession) -> dict[str, Any]:
    now = utcnow_naive()
    return {
        "generated_at": now,
        "server": await server_status(session, now),
        "jobs": await job_status(session, now),
        "costs": await cost_status(session, now),
    }


# ---------------------------------------------------------------- 외부 연결 점검


def connectivity_targets() -> list[dict[str, str]]:
    """인증 없이 접속만 확인한다. HTTP 응답이 오면(401·404 포함) 연결은 된 것이다."""
    s = get_settings()
    return [
        {"key": "anthropic", "label": "Claude (Anthropic)", "url": s.ANTHROPIC_BASE_URL},
        {"key": "perplexity", "label": "Perplexity", "url": s.PERPLEXITY_BASE_URL},
        {"key": "scrapecreators", "label": "ScrapeCreators (SNS)", "url": s.SCRAPECREATORS_BASE_URL},
        {"key": "naver_datalab", "label": "네이버 API", "url": s.NAVER_APIGW_BASE_URL},
        {"key": "kosis", "label": "통계청 KOSIS", "url": s.KOSIS_BASE_URL},
        {"key": "apify", "label": "Apify", "url": s.APIFY_BASE_URL},
        {"key": "google", "label": "Google (이미지·썸네일)", "url": "https://www.google.com"},
        {"key": "fx", "label": "환율 API", "url": s.FX_RATE_URL},
    ]


async def _probe(client: httpx.AsyncClient, target: dict[str, str]) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        res = await client.get(target["url"])
        return {
            **target,
            "ok": True,
            "status_code": res.status_code,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "error": None,
        }
    except Exception as exc:
        return {
            **target,
            "ok": False,
            "status_code": None,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "error": describe_failure(exc, CONNECTIVITY_TIMEOUT_SECONDS),
        }


async def check_connectivity() -> dict[str, Any]:
    targets = connectivity_targets()
    async with httpx.AsyncClient(timeout=CONNECTIVITY_TIMEOUT_SECONDS, follow_redirects=False) as client:
        results = await asyncio.gather(*(_probe(client, t) for t in targets))
    checked_at = utcnow_naive()
    CONNECTIVITY_HISTORY.append(
        {
            "checked_at": checked_at,
            "latency_ms": {r["key"]: (r["latency_ms"] if r["ok"] else None) for r in results},
        }
    )
    return {"checked_at": checked_at, "results": list(results), "history": list(CONNECTIVITY_HISTORY)}
