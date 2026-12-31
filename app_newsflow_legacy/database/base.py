"""Declarative base and shared model mixins.

File: app/database/base.py
Purpose: Provide the SQLAlchemy declarative base plus reusable id and timestamp
    mixins inherited by all ORM models.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base class for all ORM models."""


class IntPKMixin:
    """Adds an autoincrementing integer primary key named ``id``."""

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)


class TimestampMixin:
    """Adds ``created_at`` (and where used ``updated_at``) timestamp columns."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


class UpdatedAtMixin:
    """Adds an ``updated_at`` column that refreshes on update."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
