from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.exceptions import ConflictError, NotFoundError
from app.core.usage_scope import UsageScope, current_usage_scope
from app.models.job import AsyncJob, JobSubtask


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# 화면에 보이는 작업 로그 시각은 한국 시간으로 찍는다 (DB 의 created_at 등은 UTC 그대로).
# 한국은 서머타임이 없어 고정 +9 시간으로 충분하고, 서버 TZ 설정에 의존하지 않는다.
KST = timezone(timedelta(hours=9), "KST")


def log_clock() -> str:
    return datetime.now(KST).strftime("%H:%M:%S")


INTERRUPTED_MESSAGE = "서버가 재시작(배포 등)되어 작업이 중단되었습니다. 실패한 항목을 다시 수집해 주세요."
UNFINISHED_STATUSES = ("PENDING", "RUNNING")


def close_unfinished_subtasks(job: AsyncJob, message: str) -> int:
    """작업이 끝났는데 '대기/진행 중'으로 남은 하위 항목을 실패로 닫는다.

    작업만 끝 상태로 바꾸고 하위 항목을 두면 화면이 계속 '진행 중'으로 보이고 재수집 대상에도 안 잡힌다.
    """
    closed = 0
    for sub in job.subtasks:
        if sub.status in UNFINISHED_STATUSES:
            sub.status = "FAILED"
            sub.error_message = message[:1000]
            closed += 1
    return closed


# 수집 중간 로그(항목별·경과 시간)가 늘어나 앞부분이 잘리지 않도록 넉넉히 보관한다
MAX_JOB_LOG_LINES = 300

JobCoroutineFactory = Callable[["JobContext"], Awaitable[None]]


class JobContext:
    """Thread-safe/async helper passed into background jobs to report subtask progress & logs."""

    def __init__(
        self,
        *,
        job_id: str,
        project_id: str,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.job_id = job_id
        self.project_id = project_id
        self.session_factory = session_factory
        self._lock = asyncio.Lock()

    async def append_log(self, message: str) -> None:
        async with self._lock:
            async with self.session_factory() as session:
                job = await session.get(AsyncJob, self.job_id)
                if not job:
                    return
                logs = list(job.logs_json or [])
                timestamp = log_clock()
                logs.append(f"[{timestamp}] {message}")
                job.logs_json = logs[-MAX_JOB_LOG_LINES:]
                await session.commit()

    async def update_subtask(
        self,
        subtask_key: str,
        *,
        status: str | None = None,
        progress_pct: int | None = None,
        collected_count: int | None = None,
        error_message: str | None = None,
        log_message: str | None = None,
    ) -> None:
        async with self._lock:
            async with self.session_factory() as session:
                stmt = (
                    select(AsyncJob)
                    .options(selectinload(AsyncJob.subtasks))
                    .where(AsyncJob.id == self.job_id)
                )
                result = await session.execute(stmt)
                job = result.scalar_one_or_none()
                if not job:
                    return

                target = next(
                    (s for s in job.subtasks if s.subtask_key == subtask_key),
                    None,
                )
                if target:
                    if status is not None:
                        target.status = status
                    if progress_pct is not None:
                        target.progress_pct = max(0, min(100, progress_pct))
                    if collected_count is not None:
                        target.collected_count = collected_count
                    if error_message is not None:
                        target.error_message = error_message[:1000]

                if job.subtasks:
                    avg = sum(s.progress_pct for s in job.subtasks) / len(job.subtasks)
                    job.progress_pct = int(round(avg))

                if log_message:
                    logs = list(job.logs_json or [])
                    timestamp = log_clock()
                    logs.append(f"[{timestamp}] [{subtask_key}] {log_message}")
                    job.logs_json = logs[-MAX_JOB_LOG_LINES:]

                await session.commit()

    async def set_progress(self, progress_pct: int, log_message: str | None = None) -> None:
        async with self._lock:
            async with self.session_factory() as session:
                job = await session.get(AsyncJob, self.job_id)
                if not job:
                    return
                job.progress_pct = max(0, min(100, progress_pct))
                if log_message:
                    logs = list(job.logs_json or [])
                    timestamp = log_clock()
                    logs.append(f"[{timestamp}] {log_message}")
                    job.logs_json = logs[-MAX_JOB_LOG_LINES:]
                await session.commit()


class JobManager:
    """Coordinates long-running collection, structuring, and PPTX export jobs."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory
        self._running_tasks: dict[str, asyncio.Task[Any]] = {}
        # 사용자가 취소 API 로 멈춘 작업. 여기에 없는데 취소되면 서버 종료로 끊긴 것이다
        self._user_cancelled: set[str] = set()

    async def get_active_job(
        self,
        session: AsyncSession,
        *,
        project_id: str,
        job_type: str,
    ) -> AsyncJob | None:
        stmt = (
            select(AsyncJob)
            .where(
                AsyncJob.project_id == project_id,
                AsyncJob.job_type == job_type,
                AsyncJob.status.in_(["PENDING", "RUNNING"]),
            )
            .order_by(AsyncJob.created_at.desc())
        )
        res = await session.execute(stmt)
        return res.scalar_one_or_none()

    async def find_by_idempotency_key(
        self,
        session: AsyncSession,
        *,
        project_id: str,
        job_type: str,
        idempotency_key: str,
    ) -> AsyncJob | None:
        stmt = (
            select(AsyncJob)
            .options(selectinload(AsyncJob.subtasks))
            .where(
                AsyncJob.project_id == project_id,
                AsyncJob.job_type == job_type,
                AsyncJob.idempotency_key == idempotency_key,
            )
            .order_by(AsyncJob.created_at.desc())
        )
        res = await session.execute(stmt)
        return res.scalar_one_or_none()

    async def start_job(
        self,
        session: AsyncSession,
        *,
        project_id: str,
        job_type: str,
        subtasks: list[tuple[str, str]],
        coro_factory: JobCoroutineFactory,
        idempotency_key: str | None = None,
    ) -> AsyncJob:
        if idempotency_key:
            existing_idem = await self.find_by_idempotency_key(
                session,
                project_id=project_id,
                job_type=job_type,
                idempotency_key=idempotency_key,
            )
            if existing_idem is not None:
                return existing_idem

        active = await self.get_active_job(
            session, project_id=project_id, job_type=job_type
        )
        if active is not None:
            raise ConflictError(
                message=f"이미 진행 중인 {job_type} 작업({active.id})이 있습니다.",
                code="JOB_ALREADY_RUNNING",
                details=[{"active_job_id": active.id}],
            )

        job = AsyncJob(
            project_id=project_id,
            job_type=job_type,
            status="PENDING",
            progress_pct=0,
            idempotency_key=idempotency_key,
            logs_json=[f"[{log_clock()}] 작업이 대기열에 등록되었습니다."],
        )
        session.add(job)
        await session.flush()

        for key, label in subtasks:
            session.add(
                JobSubtask(
                    job_id=job.id,
                    subtask_key=key,
                    label=label,
                    status="PENDING",
                    progress_pct=0,
                    collected_count=0,
                )
            )
        await session.commit()

        stmt = (
            select(AsyncJob)
            .options(selectinload(AsyncJob.subtasks))
            .where(AsyncJob.id == job.id)
        )
        created = (await session.execute(stmt)).scalar_one()

        ctx = JobContext(
            job_id=created.id,
            project_id=project_id,
            session_factory=self.session_factory,
        )
        # 이 작업에서 나가는 외부 API 비용을 이 팩트북·작업에 귀속 (태스크가 생성 시점 문맥을 복사함)
        scope_token = current_usage_scope.set(
            UsageScope(
                project_id=project_id,
                job_id=created.id,
                job_type=job_type,
                session_factory=self.session_factory,
            )
        )
        try:
            task = asyncio.create_task(self._run_wrapper(created.id, ctx, coro_factory))
        finally:
            current_usage_scope.reset(scope_token)
        self._running_tasks[created.id] = task
        task.add_done_callback(lambda _: self._running_tasks.pop(created.id, None))
        return created

    async def _run_wrapper(
        self,
        job_id: str,
        ctx: JobContext,
        coro_factory: JobCoroutineFactory,
    ) -> None:
        async with self.session_factory() as session:
            job = await session.get(AsyncJob, job_id)
            if not job:
                return
            job.status = "RUNNING"
            job.started_at = utcnow()
            await session.commit()

        try:
            await coro_factory(ctx)
        except asyncio.CancelledError:
            if job_id in self._user_cancelled:
                self._user_cancelled.discard(job_id)
                async with self.session_factory() as session:
                    job = await self._load(session, job_id)
                    if job:
                        job.status = "CANCELLED"
                        job.finished_at = utcnow()
                        close_unfinished_subtasks(job, "작업이 취소되어 이 항목은 끝나지 않았습니다. 필요하면 다시 수집해 주세요.")
                        logs = list(job.logs_json or [])
                        logs.append(f"[{log_clock()}] 사용자 요청으로 작업이 취소되었습니다.")
                        job.logs_json = logs[-MAX_JOB_LOG_LINES:]
                        await session.commit()
            else:
                # 사용자 취소가 아니면 서버 종료로 태스크가 끊긴 것 — '사용자 취소'로 적지 않는다
                async with self.session_factory() as session:
                    await self._mark_interrupted(session, [job_id])
            return
        except Exception as exc:
            async with self.session_factory() as session:
                job = await self._load(session, job_id)
                if job:
                    job.status = "FAILED"
                    job.error_message = str(exc)[:1000]
                    job.finished_at = utcnow()
                    close_unfinished_subtasks(job, f"작업 오류로 중단되었습니다: {exc}")
                    logs = list(job.logs_json or [])
                    logs.append(f"[{log_clock()}] 치명적 오류: {exc}")
                    job.logs_json = logs[-MAX_JOB_LOG_LINES:]
                    await session.commit()
            return

        async with self.session_factory() as session:
            stmt = (
                select(AsyncJob)
                .options(selectinload(AsyncJob.subtasks))
                .where(AsyncJob.id == job_id)
            )
            job = (await session.execute(stmt)).scalar_one_or_none()
            if not job:
                return
            close_unfinished_subtasks(job, "완료 신호 없이 작업이 끝났습니다. 다시 수집해 주세요.")
            subtasks = list(job.subtasks)
            if subtasks:
                failed = [s for s in subtasks if s.status == "FAILED"]
                succeeded = [s for s in subtasks if s.status == "COMPLETED"]
                if failed and succeeded:
                    job.status = "PARTIAL_SUCCESS"
                elif failed and not succeeded:
                    job.status = "FAILED"
                else:
                    job.status = "COMPLETED"
                    job.progress_pct = 100
            else:
                job.status = "COMPLETED"
                job.progress_pct = 100
            job.finished_at = utcnow()
            await session.commit()

    async def cancel_job(self, session: AsyncSession, job_id: str) -> AsyncJob:
        stmt = (
            select(AsyncJob)
            .options(selectinload(AsyncJob.subtasks))
            .where(AsyncJob.id == job_id)
        )
        job = (await session.execute(stmt)).scalar_one_or_none()
        if not job:
            raise NotFoundError(f"작업({job_id})을 찾을 수 없습니다.")
        if job.status in ("COMPLETED", "FAILED", "CANCELLED", "PARTIAL_SUCCESS"):
            return job
        task = self._running_tasks.get(job_id)
        if task and not task.done():
            self._user_cancelled.add(job_id)
            task.cancel()
        else:
            job.status = "CANCELLED"
            job.finished_at = utcnow()
            await session.commit()
        return job

    @staticmethod
    async def _load(session: AsyncSession, job_id: str) -> AsyncJob | None:
        stmt = select(AsyncJob).options(selectinload(AsyncJob.subtasks)).where(AsyncJob.id == job_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _mark_interrupted(self, session: AsyncSession, job_ids: list[str]) -> int:
        if not job_ids:
            return 0
        jobs = list(
            (
                await session.execute(
                    select(AsyncJob).options(selectinload(AsyncJob.subtasks)).where(AsyncJob.id.in_(job_ids))
                )
            )
            .scalars()
            .all()
        )
        for job in jobs:
            job.status = "FAILED"
            job.error_message = INTERRUPTED_MESSAGE
            job.finished_at = utcnow()
            close_unfinished_subtasks(job, INTERRUPTED_MESSAGE)
            logs = list(job.logs_json or [])
            logs.append(f"[{log_clock()}] {INTERRUPTED_MESSAGE}")
            job.logs_json = logs[-MAX_JOB_LOG_LINES:]
        await session.commit()
        return len(jobs)

    async def recover_interrupted_jobs(self) -> int:
        """서버 시작 시, 이전 프로세스에서 끝나지 못한 작업을 '중단'으로 정리한다.

        정리하지 않으면 화면이 계속 '수집 중'으로 폴링하고, 같은 종류의 새 작업도 '이미 진행 중'으로 막힌다.
        (배포는 이전 컨테이너를 멈춘 뒤 새 컨테이너를 띄우므로, 시작 시점에 살아 있는 작업은 없다)
        """
        async with self.session_factory() as session:
            ids = list(
                (
                    await session.execute(
                        select(AsyncJob.id).where(AsyncJob.status.in_(["PENDING", "RUNNING"]))
                    )
                )
                .scalars()
                .all()
            )
            n = await self._mark_interrupted(session, ids)
            # 이미 끝난 작업인데 하위 항목이 '진행 중'으로 남은 기존 기록도 함께 정리 (이전 버전의 취소 처리 등)
            stale = list(
                (
                    await session.execute(
                        select(AsyncJob)
                        .options(selectinload(AsyncJob.subtasks))
                        .where(
                            AsyncJob.status.not_in(UNFINISHED_STATUSES),
                            AsyncJob.subtasks.any(JobSubtask.status.in_(UNFINISHED_STATUSES)),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for job in stale:
                close_unfinished_subtasks(job, "작업이 중단되어 이 항목은 끝나지 않았습니다. 다시 수집해 주세요.")
            if stale:
                await session.commit()
            return n

    async def wait_for_job(self, job_id: str, timeout: float = 30.0) -> None:
        """Helper mainly for tests or synchronous awaiters to await completion."""
        task = self._running_tasks.get(job_id)
        if task:
            await asyncio.wait_for(task, timeout=timeout)
