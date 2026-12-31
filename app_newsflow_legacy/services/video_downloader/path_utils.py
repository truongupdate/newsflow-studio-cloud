"""Filename / path safety helpers for the multi-platform downloader.

Sanitizes filenames against the most restrictive ruleset across Windows / macOS
/ Linux and shortens overlong names so yt-dlp's ``outtmpl`` cannot accidentally
escape the configured output directory or trip path-length limits on Windows.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# Reserved characters that must NEVER appear in a single path component on
# Windows: control chars (0x00-0x1f), <>:"/\\|?* plus reserved DOS device names.
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Conservative max length for a single path component. Many real-world FAT/NTFS
# combinations cap at 255; staying below leaves room for yt-dlp's part suffixes.
_MAX_COMPONENT = 200


def sanitize_filename(name: str) -> str:
    """Return a filesystem-safe version of ``name``.

    Removes reserved characters, collapses whitespace, and trims trailing
    dots/spaces (Windows refuses both). When the input is empty after
    sanitization, a safe placeholder is returned so callers always get a usable
    string.
    """
    if not name:
        return "video"
    cleaned = _INVALID_CHARS_RE.sub("_", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.rstrip(". ")
    if not cleaned:
        return "video"

    base, ext = os.path.splitext(cleaned)
    base_root = base.split(".", 1)[0].upper()
    if base_root in _RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > _MAX_COMPONENT:
        head = cleaned[: _MAX_COMPONENT - len(ext) - 1]
        cleaned = f"{head}{ext}"
    return cleaned


def safe_join(base: Path, *parts: str) -> Path:
    """Join ``parts`` onto ``base`` without escaping the base directory.

    Each component is sanitized; any attempt to traverse with ``..`` is
    flattened by resolving the final path and verifying it stays under
    ``base``. Returns ``base`` itself when the joined path would escape.
    """
    base_resolved = base.resolve()
    cleaned_parts = [sanitize_filename(part) for part in parts if part is not None]
    candidate = base.joinpath(*cleaned_parts)
    try:
        candidate_resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return base_resolved
    try:
        candidate_resolved.relative_to(base_resolved)
    except ValueError:
        return base_resolved
    return candidate_resolved


def shorten_path(path: Path, max_total: int = 240) -> Path:
    """Truncate the basename when the full path would exceed ``max_total``.

    Used as a defensive guard before yt-dlp opens a sink file on Windows where
    255 chars of full path is the legacy limit. The directory part is never
    shortened, only the basename.
    """
    full = str(path)
    if len(full) <= max_total:
        return path
    parent = path.parent
    stem = path.stem
    suffix = path.suffix
    overflow = len(full) - max_total
    new_stem_len = max(8, len(stem) - overflow - 1)
    return parent / f"{stem[:new_stem_len]}{suffix}"


__all__ = ["safe_join", "sanitize_filename", "shorten_path"]
