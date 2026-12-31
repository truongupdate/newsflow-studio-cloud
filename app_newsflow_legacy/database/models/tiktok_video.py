"""TikTok imported video ORM model."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import TikTokVideoStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.tiktok_scheduled_post import TikTokScheduledPost
    from app_newsflow_legacy.database.models.tiktok_upload_history import TikTokUploadHistory
    from app_newsflow_legacy.database.models.tiktok_upload_queue import TikTokUploadQueue

class TikTokVideo(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A persisted local source video imported for TikTok posting."""

    __tablename__ = "tiktok_videos"

    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    source_folder: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    video_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    mentions: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[TikTokVideoStatus] = mapped_column(
        str_enum_column(TikTokVideoStatus),
        nullable=False,
        default=TikTokVideoStatus.NOT_POSTED,
    )
    assigned_groups: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    uploaded_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    moved_to_uploaded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    upload_queue: Mapped[list[TikTokUploadQueue]] = relationship(
        back_populates="video",
    )
    scheduled_posts: Mapped[list[TikTokScheduledPost]] = relationship(
        back_populates="video",
    )
    upload_history: Mapped[list[TikTokUploadHistory]] = relationship(
        back_populates="video",
    )

    def assigned_group_list(self) -> list[str]:
        """Return normalized assigned account groups."""
        raw: Any = self.assigned_groups or []
        if not isinstance(raw, list):
            return []
        return [str(value).strip() for value in raw if str(value).strip()]
