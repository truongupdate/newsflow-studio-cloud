"""TikTok upload history ORM model."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import TikTokUploadStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.tiktok_account import TikTokAccount
    from app_newsflow_legacy.database.models.tiktok_video import TikTokVideo

class TikTokUploadHistory(Base, IntPKMixin, TimestampMixin):
    """A durable record of a TikTok upload attempt."""

    __tablename__ = "tiktok_upload_history"

    account_id: Mapped[int] = mapped_column(
        ForeignKey("tiktok_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    queue_id: Mapped[int | None] = mapped_column(
        ForeignKey("tiktok_upload_queue.id", ondelete="SET NULL"),
        nullable=True,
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
    upload_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    status: Mapped[TikTokUploadStatus] = mapped_column(
        str_enum_column(TikTokUploadStatus),
        nullable=False,
        default=TikTokUploadStatus.PENDING,
    )
    post_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    account: Mapped[TikTokAccount] = relationship(back_populates="upload_history")
    video: Mapped[TikTokVideo | None] = relationship(back_populates="upload_history")
