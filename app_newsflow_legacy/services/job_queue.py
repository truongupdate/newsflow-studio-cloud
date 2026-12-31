# Durable central job queue, resource locks, pipelines, and worker pool.
from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_newsflow_legacy.core.constants import JobStatus, JobType
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.database.models.job import Job, JobDependency, ResourceLock

logger = get_logger(__name__)
SessionFactory = Callable[[], AsyncSession]
ProgressReporter = Callable[[int], Awaitable[None]]


@dataclass(frozen=True)
class QueueJob:
    id: str
    type: JobType
    title: str
    source_article_id: str | None = None
    video_id: str | None = None
    account_id: str | None = None
    input: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)
    status: JobStatus = JobStatus.PENDING
    priority: int = 0
    progress: int = 0
    retry_count: int = 0
    max_retries: int = 3
    error_message: str | None = None
    worker_id: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    next_retry_at: datetime | None = None
    depends_on: tuple[str, ...] = ()


JobHandler = Callable[[QueueJob, ProgressReporter], Awaitable[dict[str, Any] | None]]


@dataclass
class WorkerPoolConfig:
    max_workers: int = 2
    max_render_workers: int = 1
    max_tiktok_workers: int = 1
    max_ai_workers: int = 2
    max_download_workers: int = 4
    delay_between_jobs_seconds: float = 2.0
    random_delay_enabled: bool = True
    random_delay_min_seconds: float = 2.0
    random_delay_max_seconds: float = 8.0


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def _now() -> datetime:
    return datetime.now(UTC)


def _coerce_job_type(value: JobType | str) -> JobType:
    return value if isinstance(value, JobType) else JobType(str(value))


def _coerce_job_status(value: JobStatus | str) -> JobStatus:
    return value if isinstance(value, JobStatus) else JobStatus(str(value))


def _job_group(value: JobType | str) -> str:
    return _coerce_job_type(value).worker_group


def _lock_id(lock_type: str, resource_id: str) -> str:
    return f"{lock_type}:{resource_id}"


def _as_due_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _is_retry_due(value: datetime | None, now: datetime) -> bool:
    due_at = _as_due_datetime(value)
    return due_at is None or due_at <= now


def _job_from_row(row: Job, *, depends_on: Iterable[str] = ()) -> QueueJob:
    return QueueJob(
        id=row.id,
        type=_coerce_job_type(row.type),
        title=row.title or "",
        source_article_id=row.source_article_id,
        video_id=row.video_id,
        account_id=row.account_id,
        input=dict(row.input_json or {}),
        output=dict(row.output_json or {}),
        status=_coerce_job_status(row.status),
        priority=int(row.priority or 0),
        progress=int(row.progress or 0),
        retry_count=int(row.retry_count or 0),
        max_retries=int(row.max_retries or 0),
        error_message=row.error_message,
        worker_id=row.worker_id,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        next_retry_at=row.next_retry_at,
        depends_on=tuple(depends_on),
    )


def _resource_specs(row: Job) -> list[tuple[str, str]]:
    specs: list[tuple[str, str]] = []
    job_type = _coerce_job_type(row.type)
    data = dict(row.input_json or {})
    if row.account_id:
        specs.append(("account", str(row.account_id)))
    if row.video_id and job_type in {JobType.RENDER, JobType.EXPORT, JobType.TIKTOK_UPLOAD}:
        specs.append(("video", str(row.video_id)))
    for key in ("video_path", "file_path", "path"):
        value = data.get(key)
        if value:
            specs.append(("file", str(value)))
            break
    model_id = data.get("model_id")
    if data.get("model_lock") and model_id:
        specs.append(("model", str(model_id)))
    return list(dict.fromkeys(specs))


class ResourceLockManager:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    async def acquire(
        self, lock_type: str, resource_id: str, *, job_id: str, worker_id: str | None = None
    ) -> bool:
        async with self._session_factory() as session, session.begin():
            existing = await session.get(ResourceLock, _lock_id(lock_type, resource_id))
            if existing is not None:
                return False
            session.add(
                ResourceLock(
                    id=_lock_id(lock_type, resource_id),
                    lock_type=lock_type,
                    resource_id=resource_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    acquired_at=_now(),
                )
            )
            return True

    async def release(self, lock_type: str, resource_id: str) -> bool:
        async with self._session_factory() as session, session.begin():
            lock = await session.get(ResourceLock, _lock_id(lock_type, resource_id))
            if lock is None:
                return False
            await session.delete(lock)
            return True

    async def release_by_job(self, job_id: str) -> int:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                select(ResourceLock).where(ResourceLock.job_id == job_id)
            )
            locks = list(result.scalars().all())
            for lock in locks:
                await session.delete(lock)
            return len(locks)

    async def is_locked(self, lock_type: str, resource_id: str) -> bool:
        async with self._session_factory() as session:
            lock = await session.get(ResourceLock, _lock_id(lock_type, resource_id))
            return lock is not None

    async def acquire_account_lock(
        self, account_id: str, *, job_id: str, worker_id: str | None = None
    ) -> bool:
        return await self.acquire("account", account_id, job_id=job_id, worker_id=worker_id)

    async def release_account_lock(self, account_id: str) -> bool:
        return await self.release("account", account_id)

    async def acquire_video_lock(
        self, video_id: str, *, job_id: str, worker_id: str | None = None
    ) -> bool:
        return await self.acquire("video", video_id, job_id=job_id, worker_id=worker_id)

    async def release_video_lock(self, video_id: str) -> bool:
        return await self.release("video", video_id)

    async def acquire_file_lock(
        self, path: str, *, job_id: str, worker_id: str | None = None
    ) -> bool:
        return await self.acquire("file", path, job_id=job_id, worker_id=worker_id)

    async def release_file_lock(self, path: str) -> bool:
        return await self.release("file", path)


class QueueManager:
    _RUNNABLE_STATUSES = (JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RETRYING)

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory
        self._paused = False

    def pause_queue(self) -> None:
        self._paused = True

    def resume_queue(self) -> None:
        self._paused = False

    async def add_job(
        self,
        *,
        type: JobType | str,
        title: str = "",
        source_article_id: str | int | None = None,
        video_id: str | int | None = None,
        account_id: str | int | None = None,
        input: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
        status: JobStatus | str = JobStatus.PENDING,
        priority: int = 0,
        progress: int = 0,
        retry_count: int = 0,
        max_retries: int = 3,
        depends_on: Iterable[str] | None = None,
    ) -> QueueJob:
        dependencies = tuple(str(job_id) for job_id in (depends_on or ()))
        async with self._session_factory() as session, session.begin():
            row = Job(
                id=_new_id("job"),
                type=_coerce_job_type(type),
                title=title,
                source_article_id=None if source_article_id is None else str(source_article_id),
                video_id=None if video_id is None else str(video_id),
                account_id=None if account_id is None else str(account_id),
                input_json=dict(input or {}),
                output_json=dict(output or {}),
                status=_coerce_job_status(status),
                priority=int(priority),
                progress=max(0, min(100, int(progress))),
                retry_count=max(0, int(retry_count)),
                max_retries=max(0, int(max_retries)),
                created_at=_now(),
            )
            session.add(row)
            for dependency_id in dependencies:
                session.add(
                    JobDependency(
                        id=_new_id("dep"), job_id=row.id, depends_on_job_id=dependency_id
                    )
                )
            await session.flush()
            return _job_from_row(row, depends_on=dependencies)

    async def get_job(self, job_id: str) -> QueueJob | None:
        async with self._session_factory() as session:
            row = await session.get(Job, job_id)
            if row is None:
                return None
            dependencies = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=dependencies.get(row.id, ()))

    async def list_jobs(self) -> list[QueueJob]:
        async with self._session_factory() as session:
            result = await session.execute(select(Job).order_by(Job.created_at.asc(), Job.id.asc()))
            rows = list(result.scalars().all())
            dependencies = await self._dependencies_for(session, [row.id for row in rows])
            return [_job_from_row(row, depends_on=dependencies.get(row.id, ())) for row in rows]

    async def get_next_runnable_job(self, worker_group: str, *, worker_id: str) -> QueueJob | None:
        if self._paused:
            return None
        now = _now()
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                select(Job)
                .where(Job.status.in_(self._RUNNABLE_STATUSES))
                .order_by(Job.priority.desc(), Job.created_at.asc(), Job.id.asc())
            )
            for row in result.scalars().all():
                if _job_group(row.type) != worker_group:
                    continue
                if (
                    _coerce_job_status(row.status) == JobStatus.RETRYING
                    and not _is_retry_due(row.next_retry_at, now)
                ):
                    continue
                dependency_state = await self._dependency_state(session, row.id)
                if dependency_state == JobStatus.FAILED_DEPENDENCY:
                    row.status = JobStatus.FAILED_DEPENDENCY
                    row.finished_at = now
                    continue
                if dependency_state != JobStatus.SUCCESS:
                    continue
                if not await self._acquire_locks_for_row(session, row, worker_id=worker_id):
                    continue
                row.status = JobStatus.RUNNING
                row.worker_id = worker_id
                row.started_at = now
                row.finished_at = None
                await session.flush()
                dependencies = await self._dependencies_for(session, [row.id])
                return _job_from_row(row, depends_on=dependencies.get(row.id, ()))
            return None

    async def mark_success(
        self, job_id: str, *, output: dict[str, Any] | None = None
    ) -> QueueJob | None:
        """Mark a job successful and release its resource locks."""
        async with self._session_factory() as session, session.begin():
            row = await session.get(Job, job_id)
            if row is None:
                return None
            row.status = JobStatus.SUCCESS
            row.output_json = dict(output or {})
            row.progress = 100
            row.error_message = None
            row.finished_at = _now()
            row.next_retry_at = None
            await self._release_locks_for_job(session, job_id)
            dependencies = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=dependencies.get(row.id, ()))

    async def mark_failed_or_retry(
        self, job_id: str, error_message: str, *, retry_delay_seconds: float = 30.0
    ) -> QueueJob | None:
        """Mark a job failed, or retrying when attempts remain."""
        async with self._session_factory() as session, session.begin():
            row = await session.get(Job, job_id)
            if row is None:
                return None
            row.error_message = error_message
            await self._release_locks_for_job(session, job_id)
            if int(row.retry_count or 0) < int(row.max_retries or 0):
                row.retry_count = int(row.retry_count or 0) + 1
                row.status = JobStatus.RETRYING
                row.worker_id = None
                row.next_retry_at = _now() + timedelta(seconds=retry_delay_seconds)
                row.finished_at = None
            else:
                row.status = JobStatus.FAILED
                row.finished_at = _now()
                row.next_retry_at = None
            dependencies = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=dependencies.get(row.id, ()))

    async def mark_running(self, job_id: str, *, worker_id: str) -> QueueJob | None:
        async with self._session_factory() as session, session.begin():
            row = await session.get(Job, job_id)
            if row is None:
                return None
            if not await self._acquire_locks_for_row(session, row, worker_id=worker_id):
                return None
            row.status = JobStatus.RUNNING
            row.worker_id = worker_id
            row.started_at = _now()
            row.finished_at = None
            deps = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=deps.get(row.id, ()))

    async def update_status(self, job_id: str, **values: Any) -> QueueJob | None:
        async with self._session_factory() as session, session.begin():
            row = await session.get(Job, job_id)
            if row is None:
                return None
            for key, value in values.items():
                if key == "input":
                    row.input_json = dict(value or {})
                elif key == "output":
                    row.output_json = dict(value or {})
                elif key == "status":
                    row.status = _coerce_job_status(value)
                elif key == "progress":
                    row.progress = max(0, min(100, int(value)))
                else:
                    setattr(row, key, value)
            deps = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=deps.get(row.id, ()))

    async def update_progress(self, job_id: str, progress: int) -> QueueJob | None:
        return await self.update_status(job_id, progress=max(0, min(100, int(progress))))

    async def retry_job(self, job_id: str) -> QueueJob | None:
        return await self.update_status(
            job_id,
            status=JobStatus.PENDING,
            error_message=None,
            worker_id=None,
            started_at=None,
            finished_at=None,
            next_retry_at=None,
        )

    async def cancel_job(self, job_id: str) -> QueueJob | None:
        """Cancel a job and release locks."""
        async with self._session_factory() as session, session.begin():
            row = await session.get(Job, job_id)
            if row is None:
                return None
            row.status = JobStatus.CANCELLED
            row.finished_at = _now()
            await self._release_locks_for_job(session, job_id)
            dependencies = await self._dependencies_for(session, [row.id])
            return _job_from_row(row, depends_on=dependencies.get(row.id, ()))

    async def _clear_statuses(self, statuses: set[JobStatus]) -> int:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(select(Job.id).where(Job.status.in_(statuses)))
            ids = list(result.scalars().all())
            if not ids:
                return 0
            await session.execute(delete(ResourceLock).where(ResourceLock.job_id.in_(ids)))
            await session.execute(delete(JobDependency).where(JobDependency.job_id.in_(ids)))
            await session.execute(
                delete(JobDependency).where(JobDependency.depends_on_job_id.in_(ids))
            )
            await session.execute(delete(Job).where(Job.id.in_(ids)))
            return len(ids)

    async def clear_completed(self) -> int:
        return await self._clear_statuses({JobStatus.SUCCESS})

    async def clear_failed(self) -> int:
        return await self._clear_statuses({JobStatus.FAILED, JobStatus.CANCELLED})

    async def clear_all(self) -> int:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(select(Job.id))
            ids = list(result.scalars().all())
            await session.execute(delete(ResourceLock))
            await session.execute(delete(JobDependency))
            await session.execute(delete(Job))
            return len(ids)

    async def _dependencies_for(
        self, session: AsyncSession, job_ids: list[str]
    ) -> dict[str, tuple[str, ...]]:
        if not job_ids:
            return {}
        result = await session.execute(
            select(JobDependency.job_id, JobDependency.depends_on_job_id)
            .where(JobDependency.job_id.in_(job_ids))
            .order_by(JobDependency.id.asc())
        )
        grouped: dict[str, list[str]] = {job_id: [] for job_id in job_ids}
        for job_id, depends_on in result.all():
            grouped.setdefault(str(job_id), []).append(str(depends_on))
        return {job_id: tuple(values) for job_id, values in grouped.items()}

    async def _dependency_state(self, session: AsyncSession, job_id: str) -> JobStatus:
        result = await session.execute(
            select(JobDependency.depends_on_job_id).where(JobDependency.job_id == job_id)
        )
        dependency_ids = list(result.scalars().all())
        if not dependency_ids:
            return JobStatus.SUCCESS
        result = await session.execute(select(Job).where(Job.id.in_(dependency_ids)))
        dependencies = {row.id: _coerce_job_status(row.status) for row in result.scalars().all()}
        for dependency_id in dependency_ids:
            status = dependencies.get(str(dependency_id))
            if status in {JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.FAILED_DEPENDENCY}:
                return JobStatus.FAILED_DEPENDENCY
            if status != JobStatus.SUCCESS:
                return JobStatus.PENDING
        return JobStatus.SUCCESS

    async def _dependencies_succeeded(
        self, session: AsyncSession, dependency_ids: Iterable[str]
    ) -> bool:
        ids = list(dependency_ids)
        if not ids:
            return True
        result = await session.execute(select(Job.status).where(Job.id.in_(ids)))
        statuses = list(result.scalars().all())
        return len(statuses) == len(ids) and all(
            _coerce_job_status(status) == JobStatus.SUCCESS for status in statuses
        )

    async def _has_conflicting_locks(
        self, session: AsyncSession, specs: Iterable[tuple[str, str]]
    ) -> bool:
        for lock_type, resource_id in specs:
            if await session.get(ResourceLock, _lock_id(lock_type, resource_id)) is not None:
                return True
        return False

    async def _acquire_locks_for_row(
        self, session: AsyncSession, row: Job, *, worker_id: str
    ) -> bool:
        specs = _resource_specs(row)
        if not specs:
            return True
        lock_ids = [_lock_id(lock_type, resource_id) for lock_type, resource_id in specs]
        result = await session.execute(select(ResourceLock).where(ResourceLock.id.in_(lock_ids)))
        locks = list(result.scalars().all())
        if any(lock.job_id != row.id for lock in locks):
            return False
        for lock_type, resource_id in specs:
            lock_key = _lock_id(lock_type, resource_id)
            if any(lock.id == lock_key for lock in locks):
                continue
            session.add(
                ResourceLock(
                    id=lock_key,
                    lock_type=lock_type,
                    resource_id=resource_id,
                    job_id=row.id,
                    worker_id=worker_id,
                    acquired_at=_now(),
                )
            )
        return True

    async def _release_locks_for_job(self, session: AsyncSession, job_id: str) -> None:
        result = await session.execute(select(ResourceLock).where(ResourceLock.job_id == job_id))
        for lock in result.scalars().all():
            await session.delete(lock)


class PipelineManager:
    def __init__(self, queue: QueueManager) -> None:
        self._queue = queue

    async def create_video_pipeline(self, article: Any) -> list[QueueJob]:
        article_id = str(getattr(article, "id", "") or _new_id("article"))
        title = str(getattr(article, "title", "") or f"Article {article_id}")
        video_id = f"article_{article_id}"
        script = await self._queue.add_job(
            type=JobType.SCRIPT,
            title=f"Script: {title}",
            source_article_id=article_id,
            video_id=video_id,
            input={"article_id": article_id},
        )
        voice = await self._queue.add_job(
            type=JobType.VOICE,
            title=f"Voice: {title}",
            source_article_id=article_id,
            video_id=video_id,
            depends_on=[script.id],
        )
        image = await self._queue.add_job(
            type=JobType.IMAGE,
            title=f"Images: {title}",
            source_article_id=article_id,
            video_id=video_id,
            depends_on=[script.id],
        )
        cover = await self._queue.add_job(
            type=JobType.COVER,
            title=f"Cover: {title}",
            source_article_id=article_id,
            video_id=video_id,
            depends_on=[image.id],
        )
        render = await self._queue.add_job(
            type=JobType.RENDER,
            title=f"Render: {title}",
            source_article_id=article_id,
            video_id=video_id,
            depends_on=[voice.id, image.id, cover.id],
        )
        export = await self._queue.add_job(
            type=JobType.EXPORT,
            title=f"Export: {title}",
            source_article_id=article_id,
            video_id=video_id,
            depends_on=[render.id],
        )
        return [script, voice, image, cover, render, export]

    async def create_bulk_video_pipeline(self, articles: Iterable[Any]) -> list[QueueJob]:
        jobs: list[QueueJob] = []
        for article in articles:
            jobs.extend(await self.create_video_pipeline(article))
        return jobs

    async def create_tiktok_upload_pipeline(
        self, videos: Iterable[Any], accounts: Iterable[Any], *, mode: str = "round_robin"
    ) -> list[QueueJob]:
        video_list = list(videos)
        account_list = list(accounts)
        if not video_list or not account_list:
            return []
        if mode == "all_accounts":
            pairs = [(video, account) for video in video_list for account in account_list]
        elif mode == "one_video_one_account":
            pairs = list(zip(video_list, account_list, strict=False))
        elif mode == "random":
            pairs = [(video, random.choice(account_list)) for video in video_list]
        else:
            pairs = [
                (video, account_list[index % len(account_list)])
                for index, video in enumerate(video_list)
            ]
        jobs: list[QueueJob] = []
        for video, account in pairs:
            video_id = str(getattr(video, "id", "") or getattr(video, "video_id", ""))
            account_id = str(getattr(account, "id", "") or getattr(account, "account_id", ""))
            path = str(getattr(video, "file_path", "") or getattr(video, "video_path", ""))
            label = video_id or path or "video"
            jobs.append(
                await self._queue.add_job(
                    type=JobType.TIKTOK_UPLOAD,
                    title=f"TikTok upload: {label}",
                    video_id=video_id or None,
                    account_id=account_id or None,
                    input={"video_path": path, "mode": mode},
                )
            )
        return jobs


class BaseWorker:
    def __init__(
        self,
        queue: QueueManager,
        *,
        worker_id: str,
        worker_group: str,
        handlers: dict[JobType, JobHandler],
    ) -> None:
        self._queue = queue
        self.worker_id = worker_id
        self.worker_group = worker_group
        self._handlers = handlers

    async def run_once(self) -> bool:
        job = await self._queue.get_next_runnable_job(self.worker_group, worker_id=self.worker_id)
        if job is None:
            return False
        handler = self._handlers.get(job.type)
        if handler is None:
            await self._queue.mark_failed_or_retry(
                job.id, f"No handler registered for {job.type.value}"
            )
            return True

        async def report_progress(progress: int) -> None:
            await self._queue.update_progress(job.id, progress)

        try:
            output = await handler(job, report_progress)
        except Exception as exc:
            logger.warning("Job %s failed: %s", job.id, exc)
            await self._queue.mark_failed_or_retry(job.id, str(exc))
        else:
            await self._queue.mark_success(job.id, output=output or {})
        return True


class WorkerPool:
    def __init__(
        self,
        queue: QueueManager,
        *,
        handlers: dict[JobType, JobHandler] | None = None,
        config: WorkerPoolConfig | None = None,
    ) -> None:
        self._queue = queue
        self._handlers = handlers or {}
        self.config = config or WorkerPoolConfig()
        self._running = False
        self._paused = False
        self._tasks: list[asyncio.Task[None]] = []

    def set_max_workers(self, value: int) -> None:
        self.config.max_workers = max(1, int(value))

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        for group in ("ai", "media", "tts", "render", "tiktok"):
            for index in range(self._limit_for_group(group)):
                self._tasks.append(asyncio.create_task(self._worker_loop(group, index)))

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def pause(self) -> None:
        self._paused = True
        self._queue.pause_queue()

    def resume(self) -> None:
        self._paused = False
        self._queue.resume_queue()

    async def run_until_idle(self, *, worker_group: str, max_jobs: int = 100) -> int:
        count = 0
        worker = BaseWorker(
            self._queue,
            worker_id=f"{worker_group}-drain",
            worker_group=worker_group,
            handlers=self._handlers,
        )
        while count < max_jobs and await worker.run_once():
            count += 1
        return count

    async def _worker_loop(self, worker_group: str, index: int) -> None:
        worker = BaseWorker(
            self._queue,
            worker_id=f"{worker_group}-{index + 1}",
            worker_group=worker_group,
            handlers=self._handlers,
        )
        while self._running:
            if self._paused:
                await asyncio.sleep(0.25)
                continue
            processed = await worker.run_once()
            await asyncio.sleep(self._next_delay(processed))

    def _limit_for_group(self, group: str) -> int:
        if group == "render":
            return max(0, min(self.config.max_workers, self.config.max_render_workers))
        if group == "tiktok":
            return max(0, min(self.config.max_workers, self.config.max_tiktok_workers))
        if group == "ai":
            return max(0, min(self.config.max_workers, self.config.max_ai_workers))
        if group == "media":
            return max(0, min(self.config.max_workers, self.config.max_download_workers))
        return max(0, self.config.max_workers)

    def _next_delay(self, processed: bool) -> float:
        if not processed:
            return 1.0
        if self.config.random_delay_enabled:
            return random.uniform(
                self.config.random_delay_min_seconds, self.config.random_delay_max_seconds
            )
        return max(0.0, self.config.delay_between_jobs_seconds)


__all__ = [
    "BaseWorker",
    "PipelineManager",
    "QueueJob",
    "QueueManager",
    "ResourceLockManager",
    "WorkerPool",
    "WorkerPoolConfig",
]
