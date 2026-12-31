"""TikTok scheduled post ORM model."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import TikTokUploadStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.tiktok_account import TikTokAccount
    from app_newsflow_legacy.database.models.tiktok_video import TikTokVideo

class TikTokScheduledPost(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A video scheduled for TikTok upload by the app scheduler."""

    __tablename__ = "tiktok_scheduled_posts"

    account_id: Mapped[int] = mapped_column(
        ForeignKey("tiktok_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    video_id: Mapped[int | None] = mapped_column(
        ForeignKey("tiktok_videos.id", ondelete="SET NULL"),
        nullable=True,
    )
    video_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    video_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    distribution_mode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    mentions: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    status: Mapped[TikTokUploadStatus] = mapped_column(
        str_enum_column(TikTokUploadStatus),
        nullable=False,
        default=TikTokUploadStatus.SCHEDULED,
    )
    comments_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    duet_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    stitch_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    delete_after_success: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    move_to_uploaded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    uploaded_dir: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    account: Mapped[TikTokAccount] = relationship(back_populates="scheduled_posts")
    video: Mapped[TikTokVideo | None] = relationship(back_populates="scheduled_posts")
