from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

TEMPORARY_MEDIA_MARKERS = (
    ".tmp.",
    "temp_mpy",
    ".part",
    ".partial",
    ".download",
    ".crdownload",
)


def is_temporary_media_path(path: str | Path) -> bool:
    """Return True for renderer/downloader temporary media files."""
    name = Path(path).name.lower()
    return any(marker in name for marker in TEMPORARY_MEDIA_MARKERS)


def is_uploadable_media_path(path: Path, extensions: Iterable[str]) -> bool:
    """Return True when a file should be imported into upload queues."""
    suffixes = {ext if ext.startswith(".") else f".{ext}" for ext in extensions}
    suffixes = {ext.lower() for ext in suffixes}
    return (
        path.is_file()
        and path.suffix.lower() in suffixes
        and not is_temporary_media_path(path)
    )
