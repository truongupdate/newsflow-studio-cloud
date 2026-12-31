"""Runtime settings manager.

File: app/core/settings.py
Purpose: Provide typed get/set access to user-tunable settings persisted in the
    SQLite ``settings`` table, with an in-memory cache and JSON support for
    complex values.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app_newsflow_legacy.core.exceptions import RepositoryError
from app_newsflow_legacy.database.models.setting import Setting
from app_newsflow_legacy.database.session import SessionManager

_TRUE_STRINGS = {"true", "1", "yes", "on"}


def _serialize(value: Any) -> tuple[str, str]:
    """Serialize a Python value to a (text, type-tag) pair.

    Args:
        value: The value to serialize.

    Returns:
        A tuple of the string representation and a type tag.
    """
    if isinstance(value, bool):
        return ("true" if value else "false", "bool")
    if isinstance(value, int):
        return (str(value), "int")
    if isinstance(value, float):
        return (str(value), "float")
    if isinstance(value, str):
        return (value, "str")
    return (json.dumps(value), "json")


def _deserialize(value: str, type_tag: str) -> Any:
    """Deserialize a stored (text, type-tag) pair back to a Python value.

    Args:
        value: The stored text value.
        type_tag: The stored type tag.

    Returns:
        The reconstructed Python value.
    """
    if type_tag == "bool":
        return value.strip().lower() in _TRUE_STRINGS
    if type_tag == "int":
        return int(value)
    if type_tag == "float":
        return float(value)
    if type_tag == "json":
        return json.loads(value)
    return value


class SettingsManager:
    """Read/write persisted settings with an in-memory cache.

    Note:
        This manager performs its own async DB access through a
        :class:`SessionManager`. It intentionally does not depend on the UI;
        change notifications for the UI are layered on separately.
    """

    def __init__(self, session_manager: SessionManager) -> None:
        """Initialize with a session manager.

        Args:
            session_manager: Provides transactional database sessions.
        """
        self._sessions = session_manager
        self._cache: dict[str, Any] = {}

    async def load_all(self) -> dict[str, Any]:
        """Load all settings from the database into the cache.

        Returns:
            A mapping of all settings.

        Raises:
            RepositoryError: If the load fails.
        """
        try:
            async with self._sessions.session() as session:
                result = await session.execute(select(Setting))
                rows = result.scalars().all()
        except Exception as exc:
            raise RepositoryError(f"Failed to load settings: {exc}") from exc

        self._cache = {row.key: _deserialize(row.value, row.type) for row in rows}
        return dict(self._cache)

    async def get(self, key: str, default: Any = None) -> Any:
        """Get a setting value, consulting the cache first.

        Args:
            key: The setting key.
            default: Value returned if the key is absent.

        Returns:
            The setting value, or ``default`` if not set.
        """
        if key in self._cache:
            return self._cache[key]

        async with self._sessions.session() as session:
            row = await session.get(Setting, key)
        if row is None:
            return default
        value = _deserialize(row.value, row.type)
        self._cache[key] = value
        return value

    async def set(self, key: str, value: Any) -> None:
        """Persist a setting value and update the cache.

        Args:
            key: The setting key.
            value: The value to persist (str/int/float/bool/JSON-serializable).

        Raises:
            RepositoryError: If the write fails.
        """
        text, type_tag = _serialize(value)
        try:
            async with self._sessions.transaction() as session:
                row = await session.get(Setting, key)
                if row is None:
                    session.add(Setting(key=key, value=text, type=type_tag))
                else:
                    row.value = text
                    row.type = type_tag
        except Exception as exc:
            raise RepositoryError(f"Failed to persist setting '{key}': {exc}") from exc

        self._cache[key] = value

    def cached(self, key: str, default: Any = None) -> Any:
        """Return a cached setting without touching the database.

        Args:
            key: The setting key.
            default: Value returned if the key is not cached.

        Returns:
            The cached value or ``default``.
        """
        return self._cache.get(key, default)
