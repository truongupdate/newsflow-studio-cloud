"""Content Job repository.

File: app/repositories/content_job_repository.py
Purpose: Provide async CRUD and domain queries for Content Jobs in the AI
    Content Studio queue.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from app_newsflow_legacy.core.constants import ContentJobStatus, ContentJobStep
from app_newsflow_legacy.core.exceptions import DatabaseError, RepositoryError
from app_newsflow_legacy.database.models.article import Article
from app_newsflow_legacy.database.models.content_job import ContentJob
from app_newsflow_legacy.repositories.base import BaseRepository


@dataclass(frozen=True)
class ContentJobResult:
    """Value object holding the generated result of a completed Content Job."""

    summary: str | None = None
    script_text: str | None = None
    caption: str | None = None
    hashtags: list[str] | None = None
    keywords: list[str] | None = None
    thumbnail_text: str | None = None
    images: list[str] | None = None
    timeline: list[dict[str, str]] | None = None
    script_id: int | None = None


class ContentJobRepository(BaseRepository[ContentJob]):
    """Async repository for :class:`ContentJob` entities."""

    model = ContentJob

    async def list_queue(
        self,
        *,
        status: ContentJobStatus | None = None,
        search: str | None = None,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ContentJob]:
        """List Content Jobs with optional filtering and pagination.

        Args:
            status: Filter by job status.
            search: Filter by article title substring (case-insensitive).
            order_by: Column name to order by.
            descending: If True, order descending.
            limit: Maximum number of rows.
            offset: Number of rows to skip.

        Returns:
            A list of matching Content Jobs with their article eagerly loaded.
        """
        try:
            stmt = select(ContentJob).options(
                joinedload(ContentJob.article).joinedload(Article.source)
            )
            if status is not None:
                stmt = stmt.where(ContentJob.status == status)
            if search:
                stmt = stmt.join(Article).where(
                    Article.title.ilike(f"%{search}%")
                )
            col = getattr(ContentJob, order_by, ContentJob.created_at)
            stmt = stmt.order_by(col.desc() if descending else col.asc())
            if limit is not None:
                stmt = stmt.limit(limit)
            if offset is not None:
                stmt = stmt.offset(offset)

            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.unique().scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"Failed to list content jobs: {exc}") from exc

    async def active_for_article(self, article_id: int) -> ContentJob | None:
        """Return the non-terminal job for an article, if any.

        A non-terminal job is one with status WAITING, RUNNING, or PAUSED.

        Args:
            article_id: The article to check.

        Returns:
            The active Content Job, or None if no active job exists.
        """
        try:
            stmt = (
                select(ContentJob)
                .where(ContentJob.article_id == article_id)
                .where(
                    ContentJob.status.in_([
                        ContentJobStatus.WAITING,
                        ContentJobStatus.RUNNING,
                        ContentJobStatus.PAUSED,
                    ])
                )
                .limit(1)
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                row = result.scalars().first()
                if row is not None:
                    session.expunge(row)
                return row
        except SQLAlchemyError as exc:
            raise RepositoryError(
                f"Failed to check active job for article {article_id}: {exc}"
            ) from exc

    async def count_by_status(self) -> dict[str, int]:
        """Return a count of jobs grouped by status.

        Returns:
            A dict mapping status value strings to their count.
        """
        try:
            stmt = (
                select(ContentJob.status, func.count())
                .group_by(ContentJob.status)
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return {
                    str(row[0].value if hasattr(row[0], "value") else row[0]): int(row[1])
                    for row in result.all()
                }
        except SQLAlchemyError as exc:
            raise RepositoryError(f"Failed to count content jobs by status: {exc}") from exc

    async def reset_running_to_waiting(self) -> int:
        """Reset interrupted RUNNING jobs so they can resume after restart.

        Content Job workers live in the desktop process. If the app exits while
        jobs are RUNNING, no worker survives to finish them, so startup recovery
        must put those rows back into the runnable queue.

        Returns:
            Number of jobs reset.
        """
        try:
            stmt = (
                update(ContentJob)
                .where(ContentJob.status == ContentJobStatus.RUNNING)
                .values(
                    status=ContentJobStatus.WAITING,
                    current_step=ContentJobStep.QUEUED.value,
                    progress=0.0,
                    error_message=None,
                )
            )
            async with self._transaction() as session:
                result = await session.execute(stmt)
                return int(result.rowcount or 0)
        except RepositoryError:
            raise
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(
                f"Failed to reset running content jobs: {exc}"
            ) from exc

    async def update_progress(
        self,
        job_id: int,
        *,
        status: ContentJobStatus | None = None,
        step: str | None = None,
        progress: float | None = None,
        error_message: str | None = None,
    ) -> ContentJob | None:
        """Update a job's progress fields atomically.

        Args:
            job_id: The job to update.
            status: New status (if changing).
            step: New current step.
            progress: New progress value (0.0-1.0).
            error_message: Error message (for FAILED status).

        Returns:
            The updated job, or None if not found.
        """
        values: dict[str, Any] = {}
        if status is not None:
            values["status"] = status
        if step is not None:
            values["current_step"] = step
        if progress is not None:
            values["progress"] = progress
        if error_message is not None:
            values["error_message"] = error_message
        if not values:
            return await self.get(job_id)
        return await self.update(job_id, **values)

    async def save_result(
        self, job_id: int, *, result: ContentJobResult
    ) -> ContentJob | None:
        """Persist a completed job's result and mark it COMPLETED.

        Args:
            job_id: The job to update.
            result: The generated content result.

        Returns:
            The updated job, or None if not found.
        """
        values: dict[str, Any] = {
            "status": ContentJobStatus.COMPLETED,
            "current_step": "done",
            "progress": 1.0,
            "summary": result.summary,
            "script_text": result.script_text,
            "caption": result.caption,
            "hashtags": result.hashtags,
            "keywords": result.keywords,
            "thumbnail_text": result.thumbnail_text,
            "images": result.images,
            "timeline": result.timeline,
        }
        if result.script_id is not None:
            values["script_id"] = result.script_id
        return await self.update(job_id, **values)

    async def claim_next(self) -> ContentJob | None:
        """Claim the next WAITING job (oldest first) by setting it to RUNNING.

        This is used by the concurrency guard to pick up the next job to execute.

        Returns:
            The claimed job (now RUNNING), or None if no WAITING jobs exist.
        """
        try:
            async with self._transaction() as session:
                # Find the oldest WAITING job.
                stmt = (
                    select(ContentJob)
                    .where(ContentJob.status == ContentJobStatus.WAITING)
                    .order_by(ContentJob.created_at.asc())
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                result = await session.execute(stmt)
                job = result.scalars().first()
                if job is None:
                    return None
                job.status = ContentJobStatus.RUNNING
                await session.flush()
                await session.refresh(job)
                session.expunge(job)
                return job
        except RepositoryError:
            raise
        except (SQLAlchemyError, Exception) as exc:
            raise RepositoryError(f"Failed to claim next content job: {exc}") from exc
