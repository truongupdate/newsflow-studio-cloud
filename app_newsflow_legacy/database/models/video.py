"""Video ORM model.

File: app/database/models/video.py
Purpose: Persist a rendered MP4 produced from a script, voice, visuals, and a
    template, tracking its render status and output metadata.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import RenderStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article import Article
    from app_newsflow_legacy.database.models.script import Script
    from app_newsflow_legacy.database.models.thumbnail import Thumbnail
    from app_newsflow_legacy.database.models.video_render_log import VideoRenderLog
    from app_newsflow_legacy.database.models.voice import Voice


class Video(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A rendered vertical news video.

    Attributes:
        article_id: FK to the source :class:`Article`.
        script_id: FK to the :class:`Script` used.
        voice_id: FK to the :class:`Voice` track used, if any.
        template: Template identifier (e.g. ``"breaking_news"``).
        resolution: Output resolution label (e.g. ``"1080x1920"``).
        title: Optional human-friendly video title (defaults to the article's).
        file_path: Filesystem path to the rendered file.
        duration_sec: Video duration in seconds.
        size_bytes: File size in bytes.
        render_status: Current :class:`RenderStatus`.
        render_progress: Fine-grained render progress in ``[0.0, 1.0]``.
        error_message: Last render error, if the render failed.
        completed_at: When the render finished (done or failed).
        updated_at: When the row was last modified (edit time).
        article: The source article.
        script: The script used.
        voice: The voice track used, if any.
        thumbnails: Thumbnails generated for this video.
        render_logs: Per-stage render log entries for this video.
    """

    __tablename__ = "videos"

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
    )
    script_id: Mapped[int] = mapped_column(
        ForeignKey("scripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    voice_id: Mapped[int | None] = mapped_column(
        ForeignKey("voices.id", ondelete="SET NULL"),
        nullable=True,
    )
    template: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    render_status: Mapped[RenderStatus] = mapped_column(
        str_enum_column(RenderStatus),
        nullable=False,
        default=RenderStatus.PENDING,
    )
    render_progress: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    article: Mapped[Article] = relationship(back_populates="videos")
    script: Mapped[Script] = relationship()
    voice: Mapped[Voice | None] = relationship(back_populates="videos")
    thumbnails: Mapped[list[Thumbnail]] = relationship(
        back_populates="video",
        cascade="all, delete-orphan",
    )
    render_logs: Mapped[list[VideoRenderLog]] = relationship(
        back_populates="video",
        cascade="all, delete-orphan",
    )
