"""Column helpers for storing string enums.

File: app/database/models/_enum.py
Purpose: Provide a single, typed factory for mapping :class:`str` ``Enum`` types
    to portable VARCHAR columns that persist the enum *value* (e.g. ``"new"``)
    rather than its member name, keeping stored data human-readable.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum

from sqlalchemy import Enum as SAEnum

# Longest enum value (``"approved_for_render"``) is 19 chars; 32 leaves headroom.
_ENUM_LENGTH = 32


def str_enum_column(enum_cls: type[Enum]) -> SAEnum:
    """Build a non-native :class:`~sqlalchemy.Enum` column type for a string enum.

    The resulting column stores each member's ``.value`` as VARCHAR so the
    database holds readable values (``"new"``) instead of member names
    (``"NEW"``). ``native_enum=False`` keeps the type portable across SQLite.

    Args:
        enum_cls: The :class:`enum.Enum` subclass to persist.

    Returns:
        A configured :class:`sqlalchemy.Enum` type instance.
    """

    def _values(enum: type[Enum]) -> Sequence[str]:
        return [str(member.value) for member in enum]

    return SAEnum(
        enum_cls,
        native_enum=False,
        length=_ENUM_LENGTH,
        create_constraint=False,
        values_callable=_values,
    )
