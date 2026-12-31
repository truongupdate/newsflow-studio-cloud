"""CSV helpers for the Reup mapping table.

Extracted from ``reup_tab.py``. The header order and the row-normalisation
logic for importing mapping CSVs are pure data transforms, so they live here
and can be tested without a Qt table. Writing/reading files and filling the
table stay in the pane.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

MAPPING_CSV_HEADERS = [
    "video_path",
    "account_id",
    "platform",
    "title",
    "description",
    "tags",
    "thumbnail_path",
    "privacy",
    "schedule_time",
    "status",
    "progress",
    "error",
    "link",
]


def parse_mapping_csv_row(row: Mapping[str, Any]) -> dict[str, str] | None:
    """Normalise one CSV ``DictReader`` row into mapping-row keyword arguments.

    Accepts a few legacy column aliases (``video``/``channel``/``hashtag``/
    ``thumbnail``/``schedule``). Returns ``None`` when the row lacks the
    required ``video_path`` and ``account_id`` so callers can skip it.
    """
    video_path = str(row.get("video_path") or row.get("video") or "").strip()
    account_id = str(row.get("account_id") or row.get("channel") or "").strip()
    if not video_path or not account_id:
        return None
    return {
        "video_path": video_path,
        "account_id": account_id,
        "title": str(row.get("title") or Path(video_path).stem),
        "description": str(row.get("description") or ""),
        "tags": str(row.get("tags") or row.get("hashtag") or ""),
        "thumbnail": str(row.get("thumbnail_path") or row.get("thumbnail") or ""),
        "schedule": str(row.get("schedule_time") or row.get("schedule") or ""),
        "privacy": str(row.get("privacy") or "private"),
        "status": str(row.get("status") or "Chưa tạo job"),
    }
