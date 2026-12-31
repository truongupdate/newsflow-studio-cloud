"""VideoRenderLog ORM model.

File: app/database/models/video_render_log.py
Purpose: Persist a per-stage entry in a video's render pipeline (summarize →
    script → voice → subtitles → assets → render) so the Video Queue detail
    panel can show an auditable timeline of what happened, when, and why a
    render failed.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Float, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import RenderStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.video import Video


class VideoRenderLog(Base, IntPKMixin, TimestampMixin):
    """A single render-pipeline stage event for a video.

    Attributes:
        video_id: FK to the owning :class:`Video`.
        stage: The :class:`RenderStatus` stage this entry records.
        progress: Progress fraction in ``[0.0, 1.0]`` at the time of the entry.
        message: Optional human-readable detail or error text.
        video: The owning video.
    """

    __tablename__ = "video_render_logs"
    __table_args__ = (
        Index("ix_video_render_logs_video_id", "video_id"),
    )

    video_id: Mapped[int] = mapped_column(
        ForeignKey("videos.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage: Mapped[RenderStatus] = mapped_column(
        str_enum_column(RenderStatus),
        nullable=False,
    )
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="info")

    video: Mapped[Video] = relationship(back_populates="render_logs")
