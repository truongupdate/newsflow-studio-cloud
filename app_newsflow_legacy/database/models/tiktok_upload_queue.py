"""TikTok upload queue ORM model."""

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

class TikTokUploadQueue(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A queued TikTok upload item processed sequentially."""

    __tablename__ = "tiktok_upload_queue"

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
    scheduled_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    distribution_mode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    mentions: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[TikTokUploadStatus] = mapped_column(
        str_enum_column(TikTokUploadStatus),
        nullable=False,
        default=TikTokUploadStatus.PENDING,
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
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    post_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    account: Mapped[TikTokAccount] = relationship(back_populates="upload_queue")
    video: Mapped[TikTokVideo | None] = relationship(back_populates="upload_queue")
