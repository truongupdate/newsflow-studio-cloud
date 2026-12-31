"""TikTok account ORM model."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import TikTokAccountStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.tiktok_scheduled_post import TikTokScheduledPost
    from app_newsflow_legacy.database.models.tiktok_upload_history import TikTokUploadHistory
    from app_newsflow_legacy.database.models.tiktok_upload_queue import TikTokUploadQueue

class TikTokAccount(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A TikTok account with isolated session/cookie/proxy state."""

    __tablename__ = "tiktok_accounts"

    username: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cookies_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    session_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_state_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    proxy: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    profile_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    daily_post_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_post_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    total_posts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[TikTokAccountStatus] = mapped_column(
        str_enum_column(TikTokAccountStatus),
        nullable=False,
        default=TikTokAccountStatus.UNKNOWN,
    )

    scheduled_posts: Mapped[list[TikTokScheduledPost]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    upload_history: Mapped[list[TikTokUploadHistory]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    upload_queue: Mapped[list[TikTokUploadQueue]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
