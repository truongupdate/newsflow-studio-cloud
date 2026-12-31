"""Repository helpers for the video downloader feature.

Layered on top of :class:`BaseRepository` to provide the small queries the
queue manager and UI need (bulk status updates, recent history, dedupe
lookups) without leaking SQLAlchemy plumbing into the rest of the service.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app_newsflow_legacy.database.models.download_job import (
    DownloadHistory,
    DownloadJob,
    DownloadPreset,
    DownloadSource,
)
from app_newsflow_legacy.repositories.base import BaseRepository


class DownloadJobRepository(BaseRepository[DownloadJob]):
    """Repository for live queue rows (one row per job)."""

    model = DownloadJob

    async def find_existing(
        self,
        *,
        normalized_url: str | None,
        video_id: str | None,
    ) -> DownloadJob | None:
        """Return an existing job that matches the same identity, or ``None``.

        Identity = (extractor + video_id) when both are present, falling back
        to normalized URL.
        """
        if not normalized_url and not video_id:
            return None
        async with self._session() as session:
            stmt = select(DownloadJob)
            if video_id:
                stmt = stmt.where(DownloadJob.video_id == video_id)
            elif normalized_url:
                stmt = stmt.where(DownloadJob.normalized_url == normalized_url)
            result = await session.execute(stmt)
            return result.scalars().first()

    async def list_recent(self, limit: int = 200) -> list[DownloadJob]:
        """Return the most recently updated jobs."""
        return await self.list(order_by="updated_at", descending=True, limit=limit)

    async def reset_running_to_paused(self) -> int:
        """Mark all running jobs as paused on app restart."""
        async with self._transaction() as session:
            stmt = select(DownloadJob).where(
                DownloadJob.status.in_(["downloading", "postprocessing", "analyzing"])
            )
            result = await session.execute(stmt)
            count = 0
            for job in result.scalars().all():
                job.status = "paused"
                count += 1
            return count


class DownloadSourceRepository(BaseRepository[DownloadSource]):
    """Repository for saved channel / playlist / profile entries."""

    model = DownloadSource


class DownloadHistoryRepository(BaseRepository[DownloadHistory]):
    """Repository for completed-or-failed records."""

    model = DownloadHistory

    async def list_recent(self, limit: int = 500) -> list[DownloadHistory]:
        """Return recent history entries."""
        return await self.list(order_by="created_at", descending=True, limit=limit)


class DownloadPresetRepository(BaseRepository[DownloadPreset]):
    """Repository for user-saved preset configurations."""

    model = DownloadPreset


def make_repositories(
    session_factory: Callable[[], AsyncSession],
) -> tuple[
    DownloadJobRepository,
    DownloadSourceRepository,
    DownloadHistoryRepository,
    DownloadPresetRepository,
]:
    """Convenience factory: return all four repositories for one factory."""
    return (
        DownloadJobRepository(session_factory),
        DownloadSourceRepository(session_factory),
        DownloadHistoryRepository(session_factory),
        DownloadPresetRepository(session_factory),
    )


__all__ = [
    "DownloadHistoryRepository",
    "DownloadJobRepository",
    "DownloadPresetRepository",
    "DownloadSourceRepository",
    "make_repositories",
]
