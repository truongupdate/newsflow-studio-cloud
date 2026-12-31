"""Multi-platform video downloader services (yt-dlp adapter + queue manager).

The public façade is :class:`VideoDownloaderFacade` which wires the service,
queue manager, and repositories into one object the UI can talk to.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app_newsflow_legacy.repositories.download_repository import (
    DownloadHistoryRepository,
    DownloadJobRepository,
    DownloadPresetRepository,
    DownloadSourceRepository,
    make_repositories,
)
from app_newsflow_legacy.services.video_downloader.error_classifier import (
    ClassifiedError,
    classify_error,
    redact_sensitive,
)
from app_newsflow_legacy.services.video_downloader.options_builder import (
    AUDIO_FORMATS,
    BUILTIN_PRESETS,
    COOKIE_BROWSER_CHOICES,
    DUPLICATE_POLICY_CHOICES,
    ORDER_CHOICES,
    OUTPUT_FORMATS,
    QUALITY_PRESETS,
    DownloadConfig,
    apply_preset,
    build_yt_dlp_options,
)
from app_newsflow_legacy.services.video_downloader.path_utils import (
    safe_join,
    sanitize_filename,
    shorten_path,
)
from app_newsflow_legacy.services.video_downloader.queue_manager import (
    DownloadQueueManager,
    QueueJob,
    aggregate_metrics,
    derive_output_dir,
    normalized_identity,
)
from app_newsflow_legacy.services.video_downloader.url_utils import (
    deduplicate_urls,
    detect_platform,
    is_probable_url,
    normalize_url,
    parse_url_list,
)
from app_newsflow_legacy.services.video_downloader.yt_dlp_service import (
    DependencyStatus,
    ProgressEvent,
    YtDlpDependencyError,
    YtDlpDownloadError,
    YtDlpService,
    open_in_file_manager,
)


@dataclass
class VideoDownloaderFacade:
    """Bundle the downloader services that the UI page needs."""

    service: YtDlpService
    queue: DownloadQueueManager
    job_repository: DownloadJobRepository
    source_repository: DownloadSourceRepository
    history_repository: DownloadHistoryRepository
    preset_repository: DownloadPresetRepository
    default_output_dir: Path

    def shutdown(self) -> None:
        """Stop the queue manager (called on app exit)."""
        self.queue.shutdown(wait=False)


def build_facade(
    session_factory: Callable[[], AsyncSession],
    *,
    default_output_dir: Path | str | None = None,
    concurrency: int = 3,
    ffmpeg_path: str | None = None,
) -> VideoDownloaderFacade:
    """Construct a fully wired :class:`VideoDownloaderFacade`."""
    output_dir = Path(default_output_dir or Path.home() / "Downloads" / "NewsFlowAI")
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError:  # pragma: no cover - first-run permissions
        output_dir = Path.home()
    service = YtDlpService(ffmpeg_path=ffmpeg_path)
    job_repo, source_repo, history_repo, preset_repo = make_repositories(session_factory)
    queue = DownloadQueueManager(service, concurrency=concurrency)
    return VideoDownloaderFacade(
        service=service,
        queue=queue,
        job_repository=job_repo,
        source_repository=source_repo,
        history_repository=history_repo,
        preset_repository=preset_repo,
        default_output_dir=output_dir,
    )


__all__ = [
    "AUDIO_FORMATS",
    "BUILTIN_PRESETS",
    "COOKIE_BROWSER_CHOICES",
    "ClassifiedError",
    "DUPLICATE_POLICY_CHOICES",
    "DependencyStatus",
    "DownloadConfig",
    "DownloadHistoryRepository",
    "DownloadJobRepository",
    "DownloadPresetRepository",
    "DownloadQueueManager",
    "DownloadSourceRepository",
    "ORDER_CHOICES",
    "OUTPUT_FORMATS",
    "ProgressEvent",
    "QUALITY_PRESETS",
    "QueueJob",
    "VideoDownloaderFacade",
    "YtDlpDependencyError",
    "YtDlpDownloadError",
    "YtDlpService",
    "aggregate_metrics",
    "apply_preset",
    "build_facade",
    "build_yt_dlp_options",
    "classify_error",
    "deduplicate_urls",
    "derive_output_dir",
    "detect_platform",
    "is_probable_url",
    "normalize_url",
    "normalized_identity",
    "open_in_file_manager",
    "parse_url_list",
    "redact_sensitive",
    "safe_join",
    "sanitize_filename",
    "shorten_path",
]
