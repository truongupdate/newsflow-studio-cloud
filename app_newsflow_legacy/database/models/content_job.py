"""Content Job ORM model.

File: app/database/models/content_job.py
Purpose: Persist a Content Job — a unit of AI content production for one source
    article, tracking its pipeline status, progress, and generated result.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import ContentJobStatus, ContentJobStep
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article import Article
    from app_newsflow_legacy.database.models.script import Script
    from app_newsflow_legacy.database.models.video import Video


class ContentJob(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A Content Job in the AI Content Studio queue.

    Each job represents one article being processed through the AI content
    pipeline (analyze → summary → script → caption → hashtags → thumbnail text
    → gather images → save result).

    Attributes:
        article_id: FK to the source :class:`Article`.
        status: Current job status.
        current_step: The pipeline step currently executing or last completed.
        progress: Fine-grained progress in ``[0.0, 1.0]``.
        duration_type: Script length preset (e.g. ``"medium_30"``).
        template: Video template identifier (e.g. ``"tiktok_news"``).
        summary: Generated article summary (populated on completion).
        script_text: Generated narration script (populated on completion).
        caption: Generated social caption (populated on completion).
        hashtags: Generated hashtag list as JSON (populated on completion).
        keywords: Generated keyword list as JSON (populated on completion).
        thumbnail_text: Generated thumbnail overlay text (populated on completion).
        images: Selected visual URLs/paths as JSON (populated on completion).
        timeline: Step execution timeline as JSON (populated on completion).
        selected_angle: Operator-selected angle metadata used by the pipeline.
        script_id: FK to the persisted :class:`Script` (set on handoff).
        video_id: FK to the created :class:`Video` (set on handoff).
        error_message: Last error message if the job failed.
        article: The source article relationship.
    """

    __tablename__ = "content_jobs"
    __table_args__ = (
        Index("ix_content_jobs_status", "status"),
        Index("ix_content_jobs_article_id", "article_id"),
        Index("ix_content_jobs_status_created", "status", "created_at"),
    )

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[ContentJobStatus] = mapped_column(
        str_enum_column(ContentJobStatus),
        nullable=False,
        default=ContentJobStatus.WAITING,
    )
    current_step: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ContentJobStep.QUEUED.value,
    )
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    duration_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="medium_30"
    )
    template: Mapped[str] = mapped_column(
        String(32), nullable=False, default="tiktok_news"
    )

    # --- Result columns (populated on COMPLETED) ---
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    script_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True
    )
    keywords: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True
    )
    thumbnail_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    images: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True
    )
    timeline: Mapped[list[dict[str, str]] | None] = mapped_column(
        JSON, nullable=True
    )
    selected_angle: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )

    # --- Handoff FKs (set when sent to Video Studio) ---
    script_id: Mapped[int | None] = mapped_column(
        ForeignKey("scripts.id", ondelete="SET NULL"),
        nullable=True,
    )
    video_id: Mapped[int | None] = mapped_column(
        ForeignKey("videos.id", ondelete="SET NULL"),
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # --- Relationships ---
    article: Mapped[Article] = relationship()
    script: Mapped[Script | None] = relationship()
    video: Mapped[Video | None] = relationship()
