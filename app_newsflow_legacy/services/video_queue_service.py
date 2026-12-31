"""Video Queue service (read-side aggregation + queue lifecycle).

File: app/services/video_queue_service.py
Purpose: Power the Video Queue page as a production-management view. This service
    turns the normalized ``videos`` table (plus its related article, source,
    script, voice, and thumbnail rows) into flat, UI-ready
    :class:`VideoQueueItem` DTOs, and exposes the queue lifecycle operations the
    toolbar needs: pause/resume the queue, retry failed renders, delete videos,
    and record render-pipeline progress.

Design:
    The service depends only on repository *ports* (typed Protocols) so it is
    fully unit-testable without a database and adheres to Clean Architecture /
    Dependency Inversion. Heavy work (the actual encode) lives in the existing
    :class:`~app.services.render_service.RenderService`; this service owns the
    queue's state and the projection of rows into DTOs.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import RenderStatus, TikTokUploadStatus, render_progress_for
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "TikTokUploadState",
    "VideoDetail",
    "VideoQueueItem",
    "VideoQueueService",
    "VideoRenderLogPort",
    "VideoRepositoryPort",
]


# --- Repository ports --------------------------------------------------------


class VideoRepositoryPort(Protocol):
    """Read/write port for videos (satisfied by ``VideoRepository``)."""

    async def list_detailed(
        self,
        *,
        status: RenderStatus | None = ...,
        search: str | None = ...,
        order_by: str = ...,
        descending: bool = ...,
        limit: int | None = ...,
        offset: int | None = ...,
    ) -> list[Any]:
        """Return videos with relationships eagerly loaded."""
        ...

    async def get_detailed(self, video_id: int) -> Any | None:
        """Return a single video with relationships eagerly loaded."""
        ...

    async def count(self, *, filters: dict[str, Any] | None = ...) -> int:
        """Count videos matching optional equality filters."""
        ...

    async def count_by_status(self) -> dict[str, int]:
        """Count videos grouped by render status."""
        ...

    async def update_progress(
        self,
        video_id: int,
        *,
        status: RenderStatus,
        progress: float,
        error_message: str | None = ...,
        completed_at: datetime | None = ...,
    ) -> Any | None:
        """Update a video's render status/progress/completion metadata."""
        ...

    async def delete(self, id_: int) -> bool:
        """Delete a video by id."""
        ...

    async def delete_by_status(self, status: RenderStatus) -> int:
        """Delete videos matching the given render status."""
        ...


class VideoRenderLogPort(Protocol):
    """Write/read port for render-log entries (satisfied by the log repo)."""

    async def create(self, **fields: Any) -> Any:
        """Persist a render-log entry."""
        ...

    async def list_for_video(self, video_id: int) -> list[Any]:
        """List render-log entries for a video."""
        ...


# --- DTOs --------------------------------------------------------------------


@dataclass(frozen=True)
class TikTokUploadState:
    """The TikTok upload state shown beside a rendered video.

    Attributes:
        status: Current TikTok upload status.
        platforms: Target platform labels. This app is TikTok-only.
        post_count: Number of successful TikTok posts represented by this state.
    """

    status: TikTokUploadStatus
    platforms: tuple[str, ...] = ("TikTok",)
    post_count: int = 0

    @property
    def label(self) -> str:
        """Return a UI label for the TikTok upload status."""
        return self.status.label


@dataclass(frozen=True)
class VideoQueueItem:
    """A flat, UI-ready projection of a video for the queue table.

    Every field is a plain value (no ORM/lazy attributes) so the row survives
    after the database session closes and is safe to hand to a Qt model.
    """

    id: int
    title: str
    article_id: int | None
    article_title: str
    source_name: str
    category: str
    duration_sec: float | None
    template: str
    voice_label: str
    resolution: str
    render_status: RenderStatus
    render_progress: float
    publish: TikTokUploadState
    thumbnail_path: str | None
    file_path: str | None
    created_at: datetime | None
    completed_at: datetime | None

    @property
    def render_status_label(self) -> str:
        """Return the human-readable render-status label."""
        return self.render_status.label

    @property
    def progress_percent(self) -> int:
        """Return render progress as an integer percentage in ``[0, 100]``."""
        return round(max(0.0, min(1.0, self.render_progress)) * 100)


@dataclass(frozen=True)
class VideoDetail:
    """Full detail of a single video for the right-hand detail panel."""

    item: VideoQueueItem
    original_url: str
    published_at: datetime | None
    language: str
    country: str
    summary: str
    script_text: str
    script_title: str
    hashtags: list[str]
    keywords: list[str]
    seo_title: str
    voice_provider: str
    voice_path: str | None
    subtitle_path: str | None
    images: list[str] = field(default_factory=list)
    render_logs: list[tuple[datetime | None, str, str]] = field(default_factory=list)


# --- Projection helpers ------------------------------------------------------


def _enum_value(value: object) -> str:
    """Return an enum's ``.value`` (or the stringified value)."""
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _coalesce_str(value: object) -> str:
    """Return a trimmed string for a possibly-None value."""
    return "" if value is None else str(value).strip()


def _lead_thumbnail(video: Any) -> str | None:
    """Return the best available thumbnail path for a video.

    Prefers a generated thumbnail row; falls back to the source article's lead
    image when no thumbnail has been rendered yet.

    Args:
        video: The eagerly-loaded video row.

    Returns:
        A local path or remote URL, or None when nothing is available.
    """
    for thumb in getattr(video, "thumbnails", []) or []:
        path = getattr(thumb, "file_path", None)
        if path:
            return str(path)
    article = getattr(video, "article", None)
    images = getattr(article, "images", None) if article is not None else None
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, str) and first:
            return first
        if isinstance(first, dict):
            url = first.get("url")
            if isinstance(url, str) and url:
                return url
    return None


def _coerce_render_status(value: object) -> RenderStatus:
    """Coerce a stored render-status value into a :class:`RenderStatus`."""
    if isinstance(value, RenderStatus):
        return value
    try:
        return RenderStatus(str(getattr(value, "value", value)))
    except ValueError:
        return RenderStatus.PENDING


def project_video(video: Any) -> VideoQueueItem:
    """Project an eagerly-loaded video row into a :class:`VideoQueueItem`.

    Args:
        video: A video row with article/source/script/voice/thumbnail relationships
            loaded.

    Returns:
        A flat, session-independent DTO for the queue table.
    """
    article = getattr(video, "article", None)
    source = getattr(article, "source", None) if article is not None else None
    voice = getattr(video, "voice", None)

    article_title = _coalesce_str(getattr(article, "title", "")) if article else ""
    title = _coalesce_str(getattr(video, "title", "")) or article_title or (
        f"Video #{getattr(video, 'id', '')}"
    )
    status = _coerce_render_status(getattr(video, "render_status", None))
    stored_progress = getattr(video, "render_progress", None)
    progress = (
        float(stored_progress)
        if isinstance(stored_progress, int | float) and stored_progress > 0
        else render_progress_for(status)
    )

    voice_label = ""
    if voice is not None:
        provider = _coalesce_str(getattr(voice, "provider", ""))
        vid = _coalesce_str(getattr(voice, "voice_id", ""))
        voice_label = f"{provider}:{vid}".strip(":") if (provider or vid) else ""

    return VideoQueueItem(
        id=int(getattr(video, "id", 0) or 0),
        title=title,
        article_id=getattr(article, "id", None),
        article_title=article_title,
        source_name=_coalesce_str(getattr(source, "name", "")),
        category=_enum_value(getattr(article, "category", None)),
        duration_sec=getattr(video, "duration_sec", None),
        template=_coalesce_str(getattr(video, "template", "")),
        voice_label=voice_label,
        resolution=_coalesce_str(getattr(video, "resolution", "")),
        render_status=status,
        render_progress=progress,
        publish=TikTokUploadState(status=TikTokUploadStatus.PENDING),
        thumbnail_path=_lead_thumbnail(video),
        file_path=getattr(video, "file_path", None),
        created_at=getattr(video, "created_at", None),
        completed_at=getattr(video, "completed_at", None),
    )


def _project_detail(video: Any, item: VideoQueueItem) -> VideoDetail:
    """Project a fully-loaded video row into a :class:`VideoDetail`."""
    article = getattr(video, "article", None)
    script = getattr(video, "script", None)
    voice = getattr(video, "voice", None)

    images: list[str] = []
    raw_images = getattr(article, "images", None) if article is not None else None
    if isinstance(raw_images, list):
        for entry in raw_images:
            if isinstance(entry, str) and entry:
                images.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("url"), str):
                images.append(entry["url"])

    script_text = ""
    script_title = ""
    hashtags: list[str] = []
    keywords: list[str] = []
    if script is not None:
        parts = [
            _coalesce_str(getattr(script, "hook", "")),
            _coalesce_str(getattr(script, "body", "")),
            _coalesce_str(getattr(script, "ending", "")),
        ]
        script_text = "\n\n".join(p for p in parts if p)
        script_title = _coalesce_str(getattr(script, "title", ""))
        raw_tags = getattr(script, "hashtags", None)
        if isinstance(raw_tags, list):
            hashtags = [str(t) for t in raw_tags if t]
        raw_keywords = getattr(script, "keywords", None)
        if isinstance(raw_keywords, list):
            keywords = [str(k) for k in raw_keywords if k]

    logs: list[tuple[datetime | None, str, str]] = []
    for entry in getattr(video, "render_logs", []) or []:
        logs.append(
            (
                getattr(entry, "created_at", None),
                _enum_value(getattr(entry, "stage", None)),
                _coalesce_str(getattr(entry, "message", "")),
            )
        )

    return VideoDetail(
        item=item,
        original_url=_coalesce_str(getattr(article, "url", "")),
        published_at=getattr(article, "publish_date", None),
        language=_coalesce_str(getattr(article, "language", "")),
        country="",
        summary=_coalesce_str(getattr(article, "summary", "")),
        script_text=script_text,
        script_title=script_title,
        hashtags=hashtags,
        keywords=keywords,
        seo_title=script_title,
        voice_provider=_coalesce_str(getattr(voice, "provider", "")),
        voice_path=getattr(voice, "audio_path", None) if voice is not None else None,
        subtitle_path=None,
        images=images,
        render_logs=logs,
    )


# --- Service -----------------------------------------------------------------


class VideoQueueService:
    """Project videos into UI DTOs and manage the queue lifecycle.

    The queue can be paused: while paused, :meth:`is_paused` is True and the UI
    suppresses dispatch of new renders. Retry/delete operate through the
    repository so they are durable across restarts.
    """

    def __init__(
        self,
        *,
        video_repository: VideoRepositoryPort,
        render_log_repository: VideoRenderLogPort | None = None,
    ) -> None:
        """Initialize the service.

        Args:
            video_repository: Port for reading/updating videos.
            render_log_repository: Optional port for recording stage logs.
        """
        self._videos = video_repository
        self._logs = render_log_repository
        self._paused = False

    # --- Read side ---

    async def list_items(
        self,
        *,
        status: RenderStatus | None = None,
        search: str | None = None,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[VideoQueueItem]:
        """List queue items projected from detailed video rows.

        Args:
            status: Optional render-status filter.
            search: Optional title/article search term.
            order_by: Video column to order by.
            descending: Whether to order descending.
            limit: Page size for pagination.
            offset: Row offset for pagination.

        Returns:
            UI-ready :class:`VideoQueueItem` DTOs.
        """
        rows = await self._videos.list_detailed(
            status=status,
            search=search,
            order_by=order_by,
            descending=descending,
            limit=limit,
            offset=offset,
        )
        return [project_video(row) for row in rows]

    async def total_count(self) -> int:
        """Return the total number of videos in the queue."""
        return await self._videos.count()

    async def status_counts(self) -> dict[str, int]:
        """Return a mapping of render-status value to video count."""
        return await self._videos.count_by_status()

    async def get_detail(self, video_id: int) -> VideoDetail | None:
        """Return the full detail projection for a video, or None.

        Args:
            video_id: The video id to load.

        Returns:
            A :class:`VideoDetail`, or None when the video does not exist.
        """
        video = await self._videos.get_detailed(video_id)
        if video is None:
            return None
        return _project_detail(video, project_video(video))

    # --- Queue lifecycle ---

    @property
    def is_paused(self) -> bool:
        """Return whether the queue is paused."""
        return self._paused

    def pause(self) -> None:
        """Pause the queue (suppress dispatch of new renders)."""
        self._paused = True
        logger.info("Video queue paused")

    def resume(self) -> None:
        """Resume the queue."""
        self._paused = False
        logger.info("Video queue resumed")

    async def record_stage(
        self,
        video_id: int,
        *,
        stage: RenderStatus,
        progress: float | None = None,
        message: str | None = None,
        level: str = "info",
    ) -> None:
        """Persist a render status/progress transition and a log entry.

        Args:
            video_id: The video to update.
            stage: The new render stage/status.
            progress: Explicit progress; defaults to the stage's implied value.
            message: Optional log message.
            level: Log level label (``"info"``/``"error"``).
        """
        fraction = progress if progress is not None else render_progress_for(stage)
        completed = datetime.now(UTC) if stage.is_terminal else None
        error = message if stage == RenderStatus.FAILED else None
        await self._videos.update_progress(
            video_id,
            status=stage,
            progress=fraction,
            error_message=error,
            completed_at=completed,
        )
        if self._logs is not None:
            await self._logs.create(
                video_id=video_id,
                stage=stage,
                progress=fraction,
                message=message,
                level=level,
            )

    async def retry_failed(self) -> int:
        """Reset all failed videos back to pending for re-rendering.

        Returns:
            The number of videos reset.
        """
        failed = await self._videos.list_detailed(status=RenderStatus.FAILED)
        count = 0
        for video in failed:
            video_id = int(getattr(video, "id", 0) or 0)
            if video_id <= 0:
                continue
            await self._videos.update_progress(
                video_id,
                status=RenderStatus.PENDING,
                progress=0.0,
                error_message="",
            )
            count += 1
        logger.info("Reset %d failed videos to pending", count)
        return count

    async def delete_video(self, video_id: int) -> bool:
        """Delete a video from the queue.

        Args:
            video_id: The video id to delete.

        Returns:
            True if a row was deleted.
        """
        return await self._videos.delete(video_id)

    async def delete_all_drafts(self) -> int:
        """Delete all pending draft videos from the queue.

        Draft videos are represented by the pending render status. Videos that
        are rendering, failed, or completed are intentionally preserved.

        Returns:
            Number of deleted draft videos.
        """
        count = await self._videos.delete_by_status(RenderStatus.PENDING)
        logger.info("Deleted %d pending video drafts", count)
        return count
