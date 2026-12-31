"""Concurrent download queue manager for the multi-platform downloader.

Holds a thread pool of yt-dlp workers (max ``concurrency`` jobs at a time) and
exposes Qt-style signals for the UI. Each job runs on a dedicated worker
thread so a slow / hanging job never freezes the GUI.

The manager is intentionally Qt-aware: PySide6 is already a hard dependency of
the desktop app, and signals are the natural way to push progress updates back
to the page.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.video_downloader.error_classifier import classify_error
from app_newsflow_legacy.services.video_downloader.options_builder import DownloadConfig
from app_newsflow_legacy.services.video_downloader.path_utils import sanitize_filename
from app_newsflow_legacy.services.video_downloader.url_utils import detect_platform, normalize_url
from app_newsflow_legacy.services.video_downloader.yt_dlp_service import (
    ProgressEvent,
    YtDlpDownloadError,
    YtDlpService,
)

logger = get_logger(__name__)


@dataclass
class QueueJob:
    """A single, in-memory job tracked by the queue manager.

    Mirrors the ``DownloadJob`` ORM row but stays in-memory while running so we
    can throttle DB writes (one persist per status transition + one per N
    progress ticks).
    """

    id: int  # local, non-DB id used by the queue
    url: str
    config: DownloadConfig
    title: str | None = None
    extractor: str | None = None
    platform: str | None = None
    output_dir: str | None = None
    output_template: str | None = None
    status: str = "queued"
    progress: float = 0.0
    speed: float | None = None
    eta: int | None = None
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    final_path: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    db_id: int | None = None
    source_id: int | None = None
    retry_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class DownloadQueueManager(QObject):
    """Coordinate concurrent yt-dlp downloads across worker threads.

    Signals:
        job_added: emitted when a job is queued.
        job_updated: emitted whenever a job's progress / status changes.
        job_finished: emitted on success / error / cancel (always exactly once).
        queue_changed: emitted whenever the set of jobs changes (added /
            removed) so the UI can re-render aggregates.
    """

    job_added = Signal(object)
    job_updated = Signal(object)
    job_finished = Signal(object)
    queue_changed = Signal()

    _PROGRESS_THROTTLE_SEC = 0.18  # ~5-6 UI updates / second per job

    def __init__(
        self,
        service: YtDlpService,
        *,
        concurrency: int = 3,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(concurrency)),
            thread_name_prefix="ytdlp-job",
        )
        self._jobs: dict[int, QueueJob] = {}
        self._futures: dict[int, Future[Any]] = {}
        self._next_id = 1
        self._lock = threading.RLock()
        self._last_progress_emit: dict[int, float] = {}
        self._global_pause = threading.Event()
        self._stopped = False
        self._concurrency = max(1, int(concurrency))

    # --- Public API ----------------------------------------------------------

    @property
    def concurrency(self) -> int:
        """Currently configured worker concurrency."""
        return self._concurrency

    def set_concurrency(self, value: int) -> None:
        """Resize the executor by replacing it (drains running jobs first)."""
        value = max(1, int(value))
        if value == self._concurrency:
            return
        with self._lock:
            self._concurrency = value
            old_executor = self._executor
            self._executor = ThreadPoolExecutor(
                max_workers=value,
                thread_name_prefix="ytdlp-job",
            )
        old_executor.shutdown(wait=False)

    def add_job(
        self,
        url: str,
        config: DownloadConfig,
        *,
        title: str | None = None,
        extractor: str | None = None,
        output_dir: str | None = None,
        output_template: str | None = None,
        source_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> QueueJob:
        """Register a new job and immediately schedule it for execution."""
        with self._lock:
            job_id = self._next_id
            self._next_id += 1
            job = QueueJob(
                id=job_id,
                url=url,
                config=config,
                title=title,
                extractor=extractor or detect_platform(url),
                platform=extractor or detect_platform(url),
                output_dir=output_dir,
                output_template=output_template,
                source_id=source_id,
                metadata=metadata or {},
            )
            self._jobs[job_id] = job
        self.job_added.emit(job)
        self.queue_changed.emit()
        self._schedule(job)
        return job

    def list_jobs(self) -> list[QueueJob]:
        """Return all jobs in insertion order."""
        with self._lock:
            return list(self._jobs.values())

    def get(self, job_id: int) -> QueueJob | None:
        """Return the job for ``job_id`` if registered."""
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: int) -> bool:
        """Cancel a running or queued job. Returns True when found."""
        with self._lock:
            job = self._jobs.get(job_id)
            future = self._futures.get(job_id)
        if job is None:
            return False
        if future is not None and not future.done():
            future.cancel()
        # Trigger the cooperative cancel inside the running yt-dlp call.
        self._service.cancel(job_id)
        if job.status in ("queued", "paused"):
            job.status = "cancelled"
            job.completed_at = datetime.now(UTC)
            self.job_updated.emit(job)
            self.job_finished.emit(job)
            self.queue_changed.emit()
        return True

    def cancel_all(self) -> int:
        """Cancel every queued / running job. Returns count cancelled."""
        with self._lock:
            ids = list(self._jobs.keys())
        n = 0
        for job_id in ids:
            if self.cancel(job_id):
                n += 1
        return n

    def remove(self, job_id: int) -> bool:
        """Remove a finished job from the in-memory queue."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.status in ("downloading", "postprocessing"):
                return False
            self._jobs.pop(job_id, None)
            self._futures.pop(job_id, None)
        self.queue_changed.emit()
        return True

    def retry(self, job_id: int) -> bool:
        """Re-queue a failed job for a fresh attempt."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.status not in ("failed", "cancelled", "paused"):
                return False
            job.status = "queued"
            job.error_code = None
            job.error_message = None
            job.progress = 0.0
            job.downloaded_bytes = 0
            job.retry_count += 1
        self.job_updated.emit(job)
        self._schedule(job)
        return True

    def shutdown(self, *, wait: bool = False) -> None:
        """Cancel all jobs and stop the executor. Safe to call multiple times."""
        if self._stopped:
            return
        self._stopped = True
        self.cancel_all()
        try:
            self._executor.shutdown(wait=wait, cancel_futures=True)
        except TypeError:  # pragma: no cover - py<3.9 fallback
            self._executor.shutdown(wait=wait)

    # --- Internal worker plumbing -------------------------------------------

    def _schedule(self, job: QueueJob) -> None:
        if self._stopped:
            return
        job.status = "queued"
        future = self._executor.submit(self._run_job, job)
        with self._lock:
            self._futures[job.id] = future
        future.add_done_callback(lambda _f, jid=job.id: self._on_future_done(jid))

    def _run_job(self, job: QueueJob) -> None:
        if self._stopped:
            job.status = "cancelled"
            return
        job.status = "downloading"
        job.started_at = datetime.now(UTC)
        self.job_updated.emit(job)

        try:
            output_dir = job.output_dir or job.config.output_dir or "downloads"
            template = job.output_template or job.config.output_template
            sanitized_template = template
            try:
                Path(output_dir).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning("Cannot create output dir %s: %s", output_dir, exc)

            info = self._service.download(
                job.url,
                job.config,
                job_id=job.id,
                output_dir=output_dir,
                output_template=sanitized_template,
                progress_callback=lambda evt: self._on_progress(job, evt),
                postprocessor_callback=lambda evt: self._on_postprocess(job, evt),
            )
        except YtDlpDownloadError as exc:
            classified = exc.classified
            job.status = "failed"
            job.error_code = classified.code
            job.error_message = exc.original_message
            job.completed_at = datetime.now(UTC)
            self.job_updated.emit(job)
            self.job_finished.emit(job)
            return
        except Exception as exc:  # noqa: BLE001 - convert to classified error
            classified = classify_error(exc)
            job.status = "failed"
            job.error_code = classified.code
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            self.job_updated.emit(job)
            self.job_finished.emit(job)
            return

        job.status = "completed"
        job.progress = 100.0
        job.completed_at = datetime.now(UTC)
        if isinstance(info, dict):
            job.title = info.get("title") or job.title
            requested = info.get("requested_downloads") or []
            if requested and isinstance(requested[0], dict):
                job.final_path = requested[0].get("filepath") or job.final_path
            elif info.get("filepath"):
                job.final_path = info["filepath"]
            elif info.get("_filename"):
                job.final_path = info["_filename"]
            job.metadata.update(
                {
                    "duration": info.get("duration"),
                    "uploader": info.get("uploader"),
                    "upload_date": info.get("upload_date"),
                    "thumbnail": info.get("thumbnail"),
                    "extractor_key": info.get("extractor_key"),
                }
            )
        self.job_updated.emit(job)
        self.job_finished.emit(job)

    def _on_future_done(self, job_id: int) -> None:
        with self._lock:
            self._futures.pop(job_id, None)

    def _on_progress(self, job: QueueJob, event: ProgressEvent) -> None:
        now = time.monotonic()
        last = self._last_progress_emit.get(job.id, 0.0)
        # Always update final state ticks (status==finished/error) immediately.
        is_terminal = event.status in {"finished", "error"}
        if not is_terminal and (now - last) < self._PROGRESS_THROTTLE_SEC:
            # Still update internal state but skip noisy UI emissions.
            self._mutate_job_from_event(job, event)
            return
        self._last_progress_emit[job.id] = now
        self._mutate_job_from_event(job, event)
        self.job_updated.emit(job)

    def _on_postprocess(self, job: QueueJob, event: ProgressEvent) -> None:
        if event.status in {"started", "processing"}:
            job.status = "postprocessing"
        self.job_updated.emit(job)

    @staticmethod
    def _mutate_job_from_event(job: QueueJob, event: ProgressEvent) -> None:
        if event.status:
            if event.status == "downloading":
                job.status = "downloading"
            elif event.status == "finished":
                job.status = "merging"
        if event.downloaded_bytes:
            job.downloaded_bytes = event.downloaded_bytes
        if event.total_bytes:
            job.total_bytes = event.total_bytes
            if event.total_bytes > 0:
                job.progress = round(
                    100.0 * event.downloaded_bytes / max(1, event.total_bytes), 2
                )
        if event.speed is not None:
            job.speed = event.speed
        if event.eta is not None:
            job.eta = event.eta
        if event.filename and not job.final_path:
            job.final_path = event.filename


def aggregate_metrics(jobs: list[QueueJob]) -> dict[str, Any]:
    """Return summary metrics for the queue dashboard cards."""
    counts = {
        "queued": 0,
        "running": 0,
        "completed": 0,
        "failed": 0,
        "cancelled": 0,
        "skipped": 0,
    }
    total_speed = 0.0
    total_downloaded = 0
    total_eta = 0
    eta_count = 0
    for job in jobs:
        if job.status in ("queued",):
            counts["queued"] += 1
        elif job.status in ("downloading", "postprocessing", "merging"):
            counts["running"] += 1
        elif job.status == "completed":
            counts["completed"] += 1
        elif job.status == "failed":
            counts["failed"] += 1
        elif job.status == "cancelled":
            counts["cancelled"] += 1
        elif job.status == "skipped":
            counts["skipped"] += 1
        if job.speed:
            total_speed += float(job.speed)
        if job.downloaded_bytes:
            total_downloaded += int(job.downloaded_bytes)
        if job.eta:
            total_eta += int(job.eta)
            eta_count += 1
    return {
        "counts": counts,
        "total_speed_bps": total_speed,
        "total_downloaded_bytes": total_downloaded,
        "average_eta_sec": int(total_eta / eta_count) if eta_count else 0,
        "total_jobs": len(jobs),
    }


def derive_output_dir(
    base_dir: str | Path,
    *,
    platform: str | None = None,
    channel: str | None = None,
    playlist: str | None = None,
    upload_date: str | None = None,
    layout: str = "flat",
) -> Path:
    """Compute the output directory for a job using the chosen folder layout.

    ``layout`` values:
        flat              -> base_dir
        platform          -> base_dir / <platform>
        channel           -> base_dir / <channel>
        playlist          -> base_dir / <playlist>
        date              -> base_dir / YYYY / MM / DD
        platform_channel  -> base_dir / <platform> / <channel> / <playlist>
    """
    base = Path(base_dir).expanduser()
    if layout == "flat":
        return base
    if layout == "platform":
        return base / sanitize_filename(platform or "other")
    if layout == "channel":
        return base / sanitize_filename(channel or "channel")
    if layout == "playlist":
        return base / sanitize_filename(playlist or "playlist")
    if layout == "date" and upload_date and len(upload_date) >= 8:
        return base / upload_date[:4] / upload_date[4:6] / upload_date[6:8]
    if layout == "platform_channel":
        parts = [
            sanitize_filename(platform or "other"),
            sanitize_filename(channel or "channel"),
        ]
        if playlist:
            parts.append(sanitize_filename(playlist))
        return base.joinpath(*parts)
    return base


def normalized_identity(url: str, info: dict[str, Any] | None = None) -> tuple[str, str | None, str | None]:
    """Return ``(normalized_url, extractor, video_id)`` for dedupe lookups."""
    norm = normalize_url(url)
    extractor = None
    video_id = None
    if info:
        extractor = info.get("extractor_key") or info.get("extractor")
        video_id = info.get("id")
    return norm, extractor, video_id


__all__ = [
    "DownloadQueueManager",
    "QueueJob",
    "aggregate_metrics",
    "derive_output_dir",
    "normalized_identity",
]
