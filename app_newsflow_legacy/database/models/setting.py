"""Setting ORM model.

File: app/database/models/setting.py
Purpose: Persist user-tunable key/value settings with a type tag so values can be
    coerced back to their original Python type on load.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app_newsflow_legacy.database.base import Base, UpdatedAtMixin


class Setting(Base, UpdatedAtMixin):
    """A single persisted application setting.

    Attributes:
        key: Unique setting identifier (primary key).
        value: Serialized value stored as text.
        type: Name of the original Python type (``str``, ``int``, ``float``, ``bool``, ``json``).
    """

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="str")
