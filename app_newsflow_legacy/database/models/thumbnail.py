"""Thumbnail ORM model.

File: app/database/models/thumbnail.py
Purpose: Persist a generated thumbnail image (with A/B variant label) linked to
    a rendered video.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Float, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.video import Video


class Thumbnail(Base, IntPKMixin, TimestampMixin):
    """A generated thumbnail for a video.

    Attributes:
        video_id: FK to the owning :class:`Video`.
        file_path: Filesystem path to the thumbnail image.
        template: Template preset used to generate it.
        ab_variant: A/B variant label (e.g. ``"A"``, ``"B"``).
        click_rate: Observed click-through rate, if tracked.
        video: The owning video.
    """

    __tablename__ = "thumbnails"

    video_id: Mapped[int] = mapped_column(
        ForeignKey("videos.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    template: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ab_variant: Mapped[str | None] = mapped_column(String(8), nullable=True)
    click_rate: Mapped[float | None] = mapped_column(Float, nullable=True)

    video: Mapped[Video] = relationship(back_populates="thumbnails")
