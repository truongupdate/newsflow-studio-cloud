"""Read News Feed crawl settings synchronously for the Auto Publish pipeline.

The News Feed page persists its source/category selection under
``news_feed.crawl`` via :class:`NewsFeedSettingsManager` (async). Auto Publish
runs on a worker thread and needs the same data — so this module reads the
SQLite ``settings`` table directly and **delegates parsing** to
:meth:`NewsFeedSettings.from_dict`. That keeps Auto Publish in lockstep with
News Feed: any new field News Feed serializes flows in for free.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from app_newsflow_legacy.services.news_feed_settings import (
    NEWS_FEED_SETTINGS_KEY,
    NewsFeedSettings,
)

logger = logging.getLogger(__name__)

_TRUE_STRINGS = {"true", "1", "yes", "on"}


def _candidate_db_paths() -> list[Path]:
    return [
        Path("data/newsflow.db"),
        Path.cwd() / "data" / "newsflow.db",
    ]


def _deserialize(value: str, type_tag: str) -> Any:
    if type_tag == "bool":
        return value.strip().lower() in _TRUE_STRINGS
    if type_tag == "int":
        try:
            return int(value)
        except ValueError:
            return 0
    if type_tag == "float":
        try:
            return float(value)
        except ValueError:
            return 0.0
    if type_tag == "json":
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return None
    return value


def load_news_feed_settings() -> NewsFeedSettings | None:
    """Return the persisted :class:`NewsFeedSettings`, or ``None`` if unset.

    The actual JSON-shape parsing is owned by :meth:`NewsFeedSettings.from_dict`
    so we never re-implement it here.
    """
    db_path = next((p for p in _candidate_db_paths() if p.exists()), None)
    if db_path is None:
        logger.info("News Feed DB not found at %s", _candidate_db_paths()[0])
        return None
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT value, type FROM settings WHERE key = ?",
                (NEWS_FEED_SETTINGS_KEY,),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Failed to read news_feed settings: %s", exc)
        return None
    if row is None:
        return None
    raw = _deserialize(row["value"], row["type"] or "str")
    if not isinstance(raw, dict):
        return None
    return NewsFeedSettings.from_dict(raw)


def news_feed_summary_lines(settings: NewsFeedSettings) -> list[tuple[str, str]]:
    """Return ``(label, value)`` pairs for the read-only News Feed summary panel."""
    lines: list[tuple[str, str]] = [
        (
            "Số bài tối đa / nguồn",
            str(settings.max_articles_per_source) or "Không giới hạn",
        ),
    ]
    enabled_sources: list[str] = []
    for key, selection in settings.sources.items():
        if not selection.enabled:
            continue
        cats = ", ".join(selection.categories) if selection.categories else "(mặc định)"
        enabled_sources.append(f"{key}: {cats}")
    lines.append(
        (
            "Nguồn đang bật",
            "\n".join(enabled_sources) if enabled_sources else "(không có)",
        )
    )
    return lines
