"""Filesystem / job-status helpers for the Reup folder-watch feature.

Extracted from ``reup_tab.py``. These functions are pure: they take plain
paths, extension lists and job dicts, and never touch the widget tree. The
pane keeps the widget-bound orchestration (reading checkboxes, filling the
table) and calls into these helpers.
"""

from __future__ import annotations

import time as time_module
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

from app.core.media_scan import is_uploadable_media_path

DEFAULT_VIDEO_EXTENSIONS = ["mp4", "mov", "mkv", "avi", "webm"]

# Seconds a file must be unchanged before it is considered "stable" (done copying).
FILE_STABILITY_SECONDS = 10

# Job statuses that mean "currently being uploaded / queued".
ACTIVE_JOB_STATUSES = {"pending", "ready", "waiting_schedule", "processing", "uploading", "retrying"}


def iter_folder_videos(root: Path, extensions: Iterable[str], *, recursive: bool) -> list[Path]:
    """Return sorted video files under ``root`` matching ``extensions``.

    ``extensions`` are bare suffixes without a leading dot (e.g. ``"mp4"``).
    """
    suffixes = {f".{ext.lstrip('.').lower()}" for ext in extensions}
    iterator = root.rglob("*") if recursive else root.glob("*")
    return sorted(path for path in iterator if is_uploadable_media_path(path, suffixes))


def is_file_stable(
    path: Path,
    state_cache: MutableMapping[str, tuple[int, float]],
    *,
    stability_seconds: int = FILE_STABILITY_SECONDS,
) -> bool:
    """Return ``True`` if ``path`` looks fully written (not still being copied).

    Uses ``state_cache`` (keyed by string path) to remember the last observed
    size/time so repeated calls can detect a file that has stopped growing.
    """
    now = time_module.monotonic()
    try:
        stat = path.stat()
        size = stat.st_size
    except OSError:
        return False
    old = state_cache.get(str(path))
    state_cache[str(path)] = (size, now)
    if old is None:
        try:
            age_seconds = max(time_module.time() - float(stat.st_mtime), 0.0)
        except OSError:
            age_seconds = 0.0
        return age_seconds >= stability_seconds
    old_size, old_time = old
    return old_size == size and now - old_time >= stability_seconds


def active_job_status_by_path(jobs: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Map video paths to a display status derived from existing reup jobs.

    "published" wins over everything; otherwise an active (queued/uploading)
    job marks the path as currently uploading; a failed job marks failure only
    if nothing better was recorded.
    """
    statuses: dict[str, str] = {}
    for job in jobs:
        path = str(job.get("video_path") or "").strip()
        if not path:
            continue
        status = str(job.get("status") or "").strip().lower()
        if status == "published":
            statuses[path] = "đã đăng"
        elif status in ACTIVE_JOB_STATUSES and statuses.get(path) != "đã đăng":
            statuses[path] = "đang đăng"
        elif status == "failed" and path not in statuses:
            statuses[path] = "failed"
    return statuses
