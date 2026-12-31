"""Content Job service — enqueue, lifecycle, and projection.

File: app/services/content_job_service.py
Purpose: Manage the Content Job queue: enqueue articles as jobs, control their
    lifecycle (start/pause/retry/delete), project queue items for the UI, and
    hand off completed jobs to the Video Studio.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import ContentJobStatus, ContentJobStep, ScriptDuration
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.repositories.content_job_repository import (
    ContentJobRepository,
    ContentJobResult,
)
from app_newsflow_legacy.services.content_job_pipeline import ContentJobInput

logger = get_logger(__name__)


# --- DTOs ---


@dataclass(frozen=True)
class ContentJobItem:
    """UI-facing projection of a Content Job for the queue table."""

    id: int
    article_id: int
    title: str
    source_name: str
    category: str
    status: ContentJobStatus
    current_step: str
    progress: float
    created_at: str
    error_message: str | None = None


@dataclass(frozen=True)
class ContentJobResultView:
    """UI-facing projection of a completed job's result."""

    summary: str | None = None
    script_text: str | None = None
    caption: str | None = None
    hashtags: list[str] | None = None
    keywords: list[str] | None = None
    thumbnail_text: str | None = None
    images: list[str] | None = None
    timeline: list[dict[str, str]] | None = None
    selected_angle: dict[str, Any] | None = None


@dataclass
class EnqueueOutcome:
    """Result of an enqueue operation."""

    created_ids: list[int] = field(default_factory=list)
    skipped_article_ids: list[int] = field(default_factory=list)
    failed_article_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class BatchHandoffOutcome:
    """Result of handing many completed Content Jobs to Video Studio."""

    created_video_ids: list[int] = field(default_factory=list)
    skipped_job_ids: list[int] = field(default_factory=list)
    failed_job_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

@dataclass
class BatchRunOutcome:
    """Result of running many Content Jobs through the AI pipeline."""

    completed_job_ids: list[int] = field(default_factory=list)
    skipped_job_ids: list[int] = field(default_factory=list)
    failed_job_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class BulkOp(str, Enum):
    """Supported bulk operations on the queue."""

    START_SELECTED = "start_selected"
    START_ALL = "start_all"
    PAUSE_SELECTED = "pause_selected"
    PAUSE_ALL = "pause_all"
    DELETE_SELECTED = "delete_selected"
    DELETE_ALL = "delete_all"


# --- Ports ---


class ContentDraftPort(Protocol):
    """Port for creating a video draft from a completed job (handoff)."""

    async def create_draft(
        self,
        article_id: int,
        script_version: int,
        template: str,
        *,
        images: list[str] | None = None,
        script_id: int | None = None,
    ) -> int:
        """Create a draft video and return its id."""
        ...


class ProviderAvailabilityPort(Protocol):
    """Port to check whether an AI provider is configured."""

    def has_provider(self) -> bool:
        """Return True if at least one AI provider is available."""
        ...

class ContentPipelinePort(Protocol):
    """Port for executing a single Content Job pipeline."""

    async def run(
        self,
        job: ContentJobInput,
        *,
        on_step: Any | None = None,
        is_cancelled: Any | None = None,
    ) -> ContentJobResult:
        """Run the pipeline and return generated content."""
        ...


# --- Service ---


class ContentJobService:
    """Manages the Content Job queue lifecycle.

    Attributes:
        _repo: The Content Job repository.
        _draft_port: Optional port for creating video drafts on handoff.
        _provider_port: Optional port for checking provider availability.
        _max_concurrent: Maximum number of concurrently running jobs.
    """

    def __init__(
        self,
        repository: ContentJobRepository,
        *,
        draft_port: ContentDraftPort | None = None,
        provider_port: ProviderAvailabilityPort | None = None,
        pipeline: ContentPipelinePort | None = None,
        max_concurrent: int = 1,
    ) -> None:
        self._repo = repository
        self._draft_port = draft_port
        self._provider_port = provider_port
        self._pipeline = pipeline
        self._max_concurrent = max(1, max_concurrent)

    # --- Enqueue ---

    async def enqueue(
        self,
        article_ids: Sequence[int],
        *,
        duration: str = ScriptDuration.MEDIUM_30.value,
        template: str = "tiktok_news",
        auto_start: bool = False,
        selected_angle: dict[str, Any] | None = None,
    ) -> EnqueueOutcome:
        """Enqueue one Content Job per article (Req 22.1).

        Deduplicates: skips articles that already have a non-terminal job
        (Req 22.5). Isolates failures per article (Req 22.8).

        Args:
            article_ids: Article IDs to enqueue.
            duration: Script length preset.
            template: Video template identifier.
            auto_start: If True, transition new jobs to RUNNING (Req 22.7).

        Returns:
            An :class:`EnqueueOutcome` summarizing created, skipped, and failed.
        """
        outcome = EnqueueOutcome()
        for article_id in article_ids:
            try:
                # Dedupe check (Req 22.5).
                existing = await self._repo.active_for_article(article_id)
                if existing is not None:
                    outcome.skipped_article_ids.append(article_id)
                    continue

                status = (
                    ContentJobStatus.RUNNING if auto_start
                    else ContentJobStatus.WAITING
                )
                job = await self._repo.create(
                    article_id=article_id,
                    duration_type=duration,
                    template=template,
                    status=status,
                    selected_angle=selected_angle,
                )
                outcome.created_ids.append(job.id)
            except Exception as exc:
                outcome.failed_article_ids.append(article_id)
                outcome.errors.append(f"Article {article_id}: {exc}")
                logger.warning("Failed to enqueue article %d: %s", article_id, exc)
        return outcome

    # --- Recovery ---

    async def recover_interrupted_jobs(self) -> int:
        """Reset persisted RUNNING jobs left behind by a prior process.

        Returns:
            Number of stale jobs moved back to WAITING.
        """
        return await self._repo.reset_running_to_waiting()

    # --- Lifecycle ---

    async def start(self, job_id: int) -> bool:
        """Start a job (WAITING/PAUSED/FAILED/CANCELLED → RUNNING).

        Returns False if the job cannot be started (wrong status or no provider).
        """
        if not self._check_provider():
            return False
        job = await self._repo.get(job_id)
        if job is None or not job.status.can_start:
            return False
        # Concurrency guard (Req 23.12).
        if not await self._can_run_more():
            return False
        await self._repo.update_progress(
            job_id,
            status=ContentJobStatus.RUNNING,
            step=ContentJobStep.ANALYZE.value,
            progress=0.0,
        )
        return True

    async def pause(self, job_id: int) -> bool:
        """Pause a running job (RUNNING → PAUSED)."""
        job = await self._repo.get(job_id)
        if job is None or job.status != ContentJobStatus.RUNNING:
            return False
        await self._repo.update_progress(job_id, status=ContentJobStatus.PAUSED)
        return True

    async def retry(self, job_id: int) -> bool:
        """Retry a failed/cancelled job (FAILED/CANCELLED → WAITING)."""
        job = await self._repo.get(job_id)
        if job is None or job.status not in (
            ContentJobStatus.FAILED,
            ContentJobStatus.CANCELLED,
        ):
            return False
        await self._repo.update_progress(
            job_id,
            status=ContentJobStatus.WAITING,
            step=ContentJobStep.QUEUED.value,
            progress=0.0,
            error_message="",
        )
        return True

    async def delete(self, job_id: int) -> bool:
        """Delete a job from the queue."""
        return await self._repo.delete(job_id)

    async def bulk(
        self, op: BulkOp, job_ids: Sequence[int] | None = None
    ) -> int:
        """Execute a bulk operation on the queue (Req 23.9).

        Args:
            op: The bulk operation to perform.
            job_ids: Specific job IDs (for *_SELECTED ops); None means all.

        Returns:
            The number of jobs affected.
        """
        count = 0
        if op == BulkOp.START_ALL:
            jobs = await self._repo.list_queue(status=ContentJobStatus.WAITING)
            for job in jobs:
                if await self.start(job.id):
                    count += 1
        elif op == BulkOp.START_SELECTED:
            for jid in (job_ids or []):
                if await self.start(jid):
                    count += 1
        elif op == BulkOp.PAUSE_ALL:
            jobs = await self._repo.list_queue(status=ContentJobStatus.RUNNING)
            for job in jobs:
                if await self.pause(job.id):
                    count += 1
        elif op == BulkOp.PAUSE_SELECTED:
            for jid in (job_ids or []):
                if await self.pause(jid):
                    count += 1
        elif op == BulkOp.DELETE_ALL:
            jobs = await self._repo.list_queue()
            for job in jobs:
                if await self.delete(job.id):
                    count += 1
        elif op == BulkOp.DELETE_SELECTED:
            for jid in (job_ids or []):
                if await self.delete(jid):
                    count += 1
        return count

    async def run_many(
        self,
        job_ids: Sequence[int],
        *,
        max_concurrent: int | None = None,
    ) -> BatchRunOutcome:
        """Run many Content Jobs through the content pipeline.

        Jobs are isolated: one failure marks that job as FAILED and the batch
        continues. Results are reported in the same order as ``job_ids`` so the
        UI can present deterministic summaries.
        """
        outcome = BatchRunOutcome()
        ids = [int(job_id) for job_id in job_ids if int(job_id) > 0]
        if self._pipeline is None or not self._check_provider():
            outcome.skipped_job_ids.extend(ids)
            return outcome

        limit = max(1, int(max_concurrent or self._max_concurrent))
        semaphore = asyncio.Semaphore(limit)

        async def _guarded(job_id: int) -> tuple[str, int, str | None]:
            async with semaphore:
                return await self._run_one(job_id)

        results = await asyncio.gather(*(_guarded(job_id) for job_id in ids))
        for kind, job_id, error in results:
            if kind == "completed":
                outcome.completed_job_ids.append(job_id)
            elif kind == "failed":
                outcome.failed_job_ids.append(job_id)
                if error:
                    outcome.errors.append(f"Job {job_id}: {error}")
            else:
                outcome.skipped_job_ids.append(job_id)
        return outcome

    async def _run_one(self, job_id: int) -> tuple[str, int, str | None]:
        """Run one content job and persist progress/result state."""
        assert self._pipeline is not None
        job = await self._repo.get(job_id)
        if job is None or not job.status.can_start:
            return ("skipped", job_id, None)

        await self._repo.update_progress(
            job_id,
            status=ContentJobStatus.RUNNING,
            step=ContentJobStep.ANALYZE.value,
            progress=0.0,
            error_message="",
        )
        progress_tasks: list[asyncio.Task[Any]] = []

        def on_step(step: ContentJobStep, progress: float) -> None:
            progress_tasks.append(
                asyncio.create_task(
                    self._repo.update_progress(
                        job_id,
                        status=ContentJobStatus.RUNNING,
                        step=step.value,
                        progress=max(0.0, min(1.0, float(progress))),
                    )
                )
            )

        try:
            result = await self._pipeline.run(
                ContentJobInput(
                    job_id=job.id,
                    article_id=job.article_id,
                    duration_type=job.duration_type,
                    template=job.template,
                    selected_angle=getattr(job, "selected_angle", None),
                ),
                on_step=on_step,
            )
            if progress_tasks:
                await asyncio.gather(*progress_tasks, return_exceptions=True)
            await self._repo.save_result(job_id, result=result)
            return ("completed", job_id, None)
        except Exception as exc:
            if progress_tasks:
                await asyncio.gather(*progress_tasks, return_exceptions=True)
            message = str(exc)
            await self._repo.update_progress(
                job_id,
                status=ContentJobStatus.FAILED,
                progress=0.0,
                error_message=message,
            )
            logger.warning("Content job %d failed: %s", job_id, message)
            return ("failed", job_id, message)

    # --- Projection ---

    async def list_items(
        self,
        *,
        status: ContentJobStatus | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ContentJobItem]:
        """List queue items projected for the UI (Req 23.1)."""
        jobs = await self._repo.list_queue(
            status=status, search=search, limit=limit, offset=offset
        )
        items: list[ContentJobItem] = []
        for job in jobs:
            article = job.article
            items.append(
                ContentJobItem(
                    id=job.id,
                    article_id=job.article_id,
                    title=getattr(article, "title", "") or "",
                    source_name=(
                        getattr(getattr(article, "source", None), "name", "") or ""
                    ),
                    category=getattr(article, "category", "") or "",
                    status=job.status,
                    current_step=job.current_step,
                    progress=job.progress,
                    created_at=str(job.created_at) if job.created_at else "",
                    error_message=job.error_message,
                )
            )
        return items

    async def get_result(self, job_id: int) -> ContentJobResultView | None:
        """Get the result of a completed job (Req 24.1/24.4)."""
        job = await self._repo.get(job_id)
        if job is None or job.status != ContentJobStatus.COMPLETED:
            return None
        return ContentJobResultView(
            summary=job.summary,
            script_text=job.script_text,
            caption=job.caption,
            hashtags=job.hashtags,
            keywords=job.keywords,
            thumbnail_text=job.thumbnail_text,
            images=job.images,
            timeline=job.timeline,
            selected_angle=getattr(job, "selected_angle", None),
        )

    async def handoff_to_video(self, job_id: int) -> int | None:
        """Hand off a completed job to the Video Studio (Req 24.3).

        Creates a draft video via the draft port and records the video_id on
        the job (best-effort — FK failures are logged but do not block handoff).

        Returns:
            The created video ID, or None if handoff is not possible.
        """
        job = await self._repo.get(job_id)
        if job is None or job.status != ContentJobStatus.COMPLETED:
            return None
        existing_video_id = getattr(job, "video_id", None)
        if existing_video_id:
            return int(existing_video_id)
        if self._draft_port is None:
            return None
        video_id = await self._draft_port.create_draft(
            article_id=job.article_id,
            script_version=1,
            template=job.template,
            images=job.images,
            script_id=getattr(job, "script_id", None),
        )
        try:
            await self._repo.update(job_id, video_id=video_id)
        except Exception as exc:
            logger.warning("Failed to record video_id on job %d: %s", job_id, exc)
        return video_id

    async def handoff_many_to_video(
        self, job_ids: Sequence[int]
    ) -> BatchHandoffOutcome:
        """Hand off many completed jobs to the Video Studio.

        Each job is handled independently: ineligible jobs are skipped, draft
        creation failures are recorded, and later jobs still run. Jobs that
        already have a ``video_id`` are skipped to avoid duplicate drafts.

        Args:
            job_ids: Content Job ids to convert into draft videos.

        Returns:
            A :class:`BatchHandoffOutcome` summarizing created, skipped, and
            failed jobs.
        """
        outcome = BatchHandoffOutcome()
        if self._draft_port is None:
            outcome.skipped_job_ids.extend(int(jid) for jid in job_ids)
            return outcome

        for job_id in job_ids:
            try:
                job = await self._repo.get(int(job_id))
                if (
                    job is None
                    or job.status != ContentJobStatus.COMPLETED
                    or getattr(job, "video_id", None)
                ):
                    outcome.skipped_job_ids.append(int(job_id))
                    continue

                video_id = await self._draft_port.create_draft(
                    article_id=job.article_id,
                    script_version=1,
                    template=job.template,
                    images=job.images,
                    script_id=getattr(job, "script_id", None),
                )
                try:
                    await self._repo.update(job.id, video_id=video_id)
                except Exception as exc:
                    logger.warning(
                        "Failed to record video_id on job %d: %s", job.id, exc
                    )
                outcome.created_video_ids.append(video_id)
            except Exception as exc:
                outcome.failed_job_ids.append(int(job_id))
                outcome.errors.append(f"Job {job_id}: {exc}")
                logger.warning("Failed to hand off job %d: %s", job_id, exc)
        return outcome

    # --- Internal helpers ---

    def _check_provider(self) -> bool:
        """Return True if an AI provider is available (Req 23.13)."""
        if self._provider_port is None:
            return True
        return self._provider_port.has_provider()

    async def _can_run_more(self) -> bool:
        """Return True if the concurrency limit allows another running job."""
        counts = await self._repo.count_by_status()
        running = counts.get("running", 0)
        return running < self._max_concurrent
