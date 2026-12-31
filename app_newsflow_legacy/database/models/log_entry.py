"""LogEntry ORM model.

File: app/database/models/log_entry.py
Purpose: Persist application log records (WARNING and above) for the in-app Logs page.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app_newsflow_legacy.database.base import Base, IntPKMixin


class LogEntry(Base, IntPKMixin):
    """A persisted log record.

    Attributes:
        level: Log level name (e.g. ``"WARNING"``).
        module: Logger/module name that emitted the record.
        message: The log message.
        details: Optional structured details as JSON.
        run_id: Correlation id for the pipeline run.
        created_at: When the record was created.
    """

    __tablename__ = "logs"
    __table_args__ = (
        Index("ix_logs_level_created", "level", "created_at"),
        Index("ix_logs_job_created", "job_id", "created_at"),
        Index("ix_logs_video_created", "video_id", "created_at"),
        Index("ix_logs_account_created", "account_id", "created_at"),
    )

    level: Mapped[str] = mapped_column(String(16), nullable=False)
    module: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    video_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
