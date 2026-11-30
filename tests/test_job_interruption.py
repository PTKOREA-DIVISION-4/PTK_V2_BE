import asyncio
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core import job_manager as jm
from app.core.job_manager import INTERRUPTED_MESSAGE, JobManager
from app.models.job import AsyncJob, JobSubtask
from app.models.project import Project


def test_log_clock_is_korean_time(monkeypatch) -> None:
    """#61 로그 시각은 서버 TZ 와 무관하게 한국 시간(UTC+9)으로 찍는다."""
    fixed = datetime(2026, 11, 30, 5, 8, 23, tzinfo=timezone.utc)

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

    monkeypatch.setattr(jm, "datetime", _DT)
    assert jm.log_clock() == "14:08:23"


async def _seed(factory) -> None:
    async with factory() as s:
        s.add(Project(id="p-1", name="알파", brand_name="알파브랜드", product_name="캐리어",
                      industry_category="패션/어패럴", analysis_track="PRODUCT",
                      period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)))
        await s.commit()


async def _job(factory, job_id: str) -> AsyncJob:
    async with factory() as s:
        return (await s.execute(select(AsyncJob).options(selectinload(AsyncJob.subtasks)).where(AsyncJob.id == job_id))).scalar_one()


def test_shutdown_cancel_is_not_reported_as_user_cancel(test_session_factory) -> None:
    async def run():
        await _seed(test_session_factory)
        manager = JobManager(test_session_factory)
        started = asyncio.Event()

        async def slow(ctx):
            started.set()
            await asyncio.sleep(60)

        async with test_session_factory() as s:
            a = await manager.start_job(s, project_id="p-1", job_type="COLLECTION",
                                        subtasks=[("news_press", "언론")], coro_factory=slow)
        await started.wait()
        manager._running_tasks[a.id].cancel()  # 서버 종료로 태스크가 끊긴 상황
        await asyncio.gather(manager._running_tasks.get(a.id) or asyncio.sleep(0), return_exceptions=True)
        await asyncio.sleep(0.05)
        interrupted = await _job(test_session_factory, a.id)

        started.clear()
        async with test_session_factory() as s:
            b = await manager.start_job(s, project_id="p-1", job_type="SLIDE_GENERATION",
                                        subtasks=[("x", "x")], coro_factory=slow)
        await started.wait()
        async with test_session_factory() as s:
            await manager.cancel_job(s, b.id)  # 사용자가 취소
        await asyncio.sleep(0.05)
        cancelled = await _job(test_session_factory, b.id)
        return interrupted, cancelled

    interrupted, cancelled = asyncio.run(run())
    assert interrupted.status == "FAILED"
    assert interrupted.logs_json[-1].endswith(INTERRUPTED_MESSAGE)
    assert not any("사용자 요청" in line for line in interrupted.logs_json)
    assert interrupted.subtasks[0].status == "FAILED"  # 실패 항목 재수집 버튼이 동작하도록
    assert cancelled.status == "CANCELLED"
    assert cancelled.subtasks[0].status == "FAILED"  # 취소된 작업 안에 '진행 중' 항목이 남지 않는다
    assert "사용자 요청으로 작업이 취소되었습니다." in cancelled.logs_json[-1]


def test_startup_recovers_jobs_left_running(test_session_factory) -> None:
    async def run():
        await _seed(test_session_factory)
        async with test_session_factory() as s:
            s.add(AsyncJob(id="j-old", project_id="p-1", job_type="COLLECTION", status="RUNNING", logs_json=[]))
            s.add(AsyncJob(id="j-done", project_id="p-1", job_type="COLLECTION", status="COMPLETED", logs_json=[]))
            await s.commit()
        n = await JobManager(test_session_factory).recover_interrupted_jobs()
        return n, await _job(test_session_factory, "j-old"), await _job(test_session_factory, "j-done")

    n, old, done = asyncio.run(run())
    assert n == 1
    assert old.status == "FAILED" and old.error_message == INTERRUPTED_MESSAGE
    assert done.status == "COMPLETED"


def test_startup_closes_subtasks_left_running_in_finished_jobs(test_session_factory) -> None:
    """이전 버전에서 취소된 작업은 작업만 CANCELLED 이고 하위 항목이 RUNNING 으로 남아 화면이 '진행 중'으로 보였다."""

    async def run():
        await _seed(test_session_factory)
        async with test_session_factory() as s:
            s.add(AsyncJob(id="j-c", project_id="p-1", job_type="COLLECTION", status="CANCELLED", logs_json=[]))
            s.add(JobSubtask(job_id="j-c", subtask_key="sns_official_top5", label="SNS", status="RUNNING", progress_pct=15, collected_count=0))
            s.add(JobSubtask(job_id="j-c", subtask_key="media_archiving", label="이미지", status="PENDING", progress_pct=0, collected_count=0))
            s.add(JobSubtask(job_id="j-c", subtask_key="news_press", label="언론", status="COMPLETED", progress_pct=100, collected_count=38))
            await s.commit()
        await JobManager(test_session_factory).recover_interrupted_jobs()
        return await _job(test_session_factory, "j-c")

    job = asyncio.run(run())
    by_key = {s.subtask_key: s.status for s in job.subtasks}
    assert job.status == "CANCELLED"
    assert by_key == {"sns_official_top5": "FAILED", "media_archiving": "FAILED", "news_press": "COMPLETED"}
