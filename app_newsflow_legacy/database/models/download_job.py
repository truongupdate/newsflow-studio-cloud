"""Multi-platform video downloader ORM models.

File: app_newsflow_legacy/database/models/download_job.py
Purpose: Persist queue items, source presets, history records and per-job
    settings for the "Tải video đa nền tảng" feature backed by yt-dlp.
Author: NewsFlow AI Team
Date: 2026-06-17
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin


class DownloadJob(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A single download job tracked by the queue manager.

    Mirrors a row in the queue/lịch sử tải views. ``status`` follows the state
    machine documented in the page (queued -> analyzing -> downloading ->
    postprocessing -> completed/failed/cancelled).
    """

    __tablename__ = "download_jobs"

    original_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    extractor: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    video_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploader: Mapped[str | None] = mapped_column(String(255), nullable=True)
    playlist: Mapped[str | None] = mapped_column(String(255), nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    downloaded_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    speed: Mapped[float | None] = mapped_column(Float, nullable=True)
    eta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_format: Mapped[str | None] = mapped_column(String(255), nullable=True)
    final_format: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    options_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    upload_date: Mapped[str | None] = mapped_column(String(16), nullable=True)


class DownloadSource(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A persisted channel / playlist / profile entry used in the Kênh tab."""

    __tablename__ = "download_sources"

    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    extractor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Integer, nullable=False, default=1)
    limit_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order: Mapped[str] = mapped_column(String(32), nullable=False, default="newest")
    date_after: Mapped[str | None] = mapped_column(String(16), nullable=True)
    date_before: Mapped[str | None] = mapped_column(String(16), nullable=True)
    skip_live: Mapped[bool] = mapped_column(Integer, nullable=False, default=0)
    only_finished_live: Mapped[bool] = mapped_column(Integer, nullable=False, default=0)
    min_duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    options_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class DownloadHistory(Base, IntPKMixin, TimestampMixin):
    """A completed-or-failed history row, kept independent of the live queue."""

    __tablename__ = "download_history"

    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    extractor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    uploader: Mapped[str | None] = mapped_column(String(255), nullable=True)
    output_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DownloadPreset(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """User-defined or built-in download configuration preset."""

    __tablename__ = "download_presets"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    options_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    is_builtin: Mapped[bool] = mapped_column(Integer, nullable=False, default=0)
