from __future__ import annotations

from datetime import date, datetime, timedelta

import httpx
import pytest

from app.core.config import get_settings
from app.models.api_usage import ApiUsageEvent
from app.models.base import utcnow_naive
from app.models.job import AsyncJob, JobSubtask
from app.models.project import Project
from app.services import monitor_service

TOKEN = "test-admin-token"


@pytest.fixture
def admin_token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("ADMIN_TOKEN", TOKEN)
    get_settings.cache_clear()
    return TOKEN


def _project() -> Project:
    return Project(
        name="알파브랜드 팩트북",
        brand_name="알파브랜드",
        product_name="주력 라인",
        industry_category="식품",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )


@pytest.mark.asyncio
async def test_monitor_is_closed_without_admin_token(async_client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_TOKEN", "")
    get_settings.cache_clear()
    res = await async_client.get("/api/v1/admin/monitor/overview")
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "ADMIN_DISABLED"


@pytest.mark.asyncio
async def test_monitor_rejects_wrong_token(async_client, admin_token) -> None:
    res = await async_client.get("/api/v1/admin/monitor/overview", headers={"X-Admin-Token": "wrong"})
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ADMIN_FORBIDDEN"


@pytest.mark.asyncio
async def test_overview_reports_failures_running_jobs_and_costs(
    async_client, admin_token, test_session_factory
) -> None:
    now = utcnow_naive()
    async with test_session_factory() as s:
        p = _project()
        s.add(p)
        await s.flush()
        failed = AsyncJob(
            project_id=p.id, job_type="COLLECTION", status="PARTIAL_SUCCESS",
            started_at=now - timedelta(minutes=5), finished_at=now - timedelta(minutes=1),
        )
        stalled = AsyncJob(
            project_id=p.id, job_type="SLIDE_GENERATION", status="RUNNING", progress_pct=40,
            started_at=now - timedelta(minutes=30), logs_json=["장표 12/40 생성"],
        )
        s.add_all([failed, stalled])
        await s.flush()
        stalled.updated_at = now - timedelta(minutes=20)
        s.add_all(
            [
                JobSubtask(job_id=failed.id, subtask_key="creator_collab", label="협업 크리에이터",
                           status="FAILED", error_message="scrapecreators 호출이 3회 재시도 후 실패했습니다: 연결 시간 초과(45초)"),
                JobSubtask(job_id=failed.id, subtask_key="naver_datalab", label="데이터랩", status="COMPLETED"),
                ApiUsageEvent(project_id=p.id, provider="anthropic", operation="messages",
                              cost_basis="PRICE_TABLE", cost_usd=0.1, cost_krw=140.0),
                ApiUsageEvent(project_id=p.id, provider="perplexity", operation="chat",
                              cost_basis="UNKNOWN", cost_usd=None, cost_krw=None),
            ]
        )
        await s.commit()

    res = await async_client.get("/api/v1/admin/monitor/overview", headers={"X-Admin-Token": TOKEN})
    assert res.status_code == 200
    body = res.json()

    assert body["server"]["db"]["ok"] is True
    assert body["server"]["disk"]["total_bytes"] > 0

    jobs = body["jobs"]
    assert [r["stalled"] for r in jobs["running"]] == [True]
    assert jobs["running"][0]["last_log"] == "장표 12/40 생성"
    failure = jobs["recent_failures"][0]
    assert failure["project_name"] == "알파브랜드 팩트북"
    assert failure["failed_subtasks"][0]["key"] == "creator_collab"
    assert "연결 시간 초과" in failure["failed_subtasks"][0]["error_message"]
    assert "sources_7d" not in jobs
    assert len(jobs["daily_14d"]) == 14
    assert sum(d["PARTIAL_SUCCESS"] for d in jobs["daily_14d"]) == 1

    costs = body["costs"]
    assert costs["month"] == {"cost_krw": 140.0, "calls": 2, "unknown_calls": 1}
    assert costs["by_provider_month"][0]["provider"] == "anthropic"
    assert costs["top_projects_month"][0]["project_name"] == "알파브랜드 팩트북"
    assert len(costs["daily_14d"]) == 14
    assert sum(d["by_provider"].get("anthropic", 0) for d in costs["daily_14d"]) == 140.0


def test_kst_boundaries_convert_back_to_utc() -> None:
    # KST 12/1 08:00 == UTC 11/30 23:00 → KST 기준 '오늘'은 UTC 11/30 15:00 부터
    now = datetime(2026, 11, 30, 23, 0)
    assert monitor_service._kst_day_start_utc(now) == datetime(2026, 11, 30, 15, 0)
    assert monitor_service._kst_month_start_utc(now) == datetime(2026, 11, 30, 15, 0)


@pytest.mark.asyncio
async def test_connectivity_reports_http_response_as_reachable_and_timeout_reason(
    async_client, admin_token, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.scrapecreators.com":
            raise httpx.ConnectTimeout("")
        return httpx.Response(401)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(monitor_service.httpx, "AsyncClient", fake_client)
    res = await async_client.get("/api/v1/admin/monitor/connectivity", headers={"X-Admin-Token": TOKEN})
    assert res.status_code == 200
    by_key = {r["key"]: r for r in res.json()["results"]}
    assert by_key["anthropic"]["ok"] is True and by_key["anthropic"]["status_code"] == 401
    assert by_key["scrapecreators"]["ok"] is False
    assert by_key["scrapecreators"]["error"].startswith("연결 시간 초과")
    last = res.json()["history"][-1]["latency_ms"]
    assert last["scrapecreators"] is None and last["anthropic"] is not None


@pytest.mark.asyncio
async def test_persistent_logging_records_422_and_monitor_logs_reads_tail(
    async_client, admin_token, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import logging
    from app.core.logging_setup import configure_persistent_logging

    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    logs_dir = tmp_path / "logs"

    log_path = configure_persistent_logging(logs_dir)
    configure_persistent_logging(logs_dir)

    app_logger = logging.getLogger("app")
    matching = [
        h for h in app_logger.handlers
        if getattr(h, "baseFilename", None) == str(log_path)
    ]
    assert len(matching) == 1

    try:
        res_422 = await async_client.post("/api/v1/projects", json={})
        assert res_422.status_code == 422

        res_logs = await async_client.get(
            "/api/v1/admin/monitor/logs",
            params={"q": "422", "lines": 50},
            headers={"X-Admin-Token": TOKEN},
        )
        assert res_logs.status_code == 200
        body = res_logs.json()
        assert body["log_file"] == str(log_path)
        assert body["count"] >= 1
        assert any("422 ValidationError" in line for line in body["lines"])
    finally:
        for logger_name in ("app", "uvicorn.error", "uvicorn.access"):
            lg = logging.getLogger(logger_name)
            for h in list(lg.handlers):
                if getattr(h, "baseFilename", None) == str(log_path):
                    lg.removeHandler(h)
                    h.close()
        get_settings.cache_clear()
