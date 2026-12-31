"""Database engine creation and PRAGMA configuration.

File: app/database/engine.py
Purpose: Create synchronous and asynchronous SQLAlchemy engines for SQLite with
    WAL journaling and foreign-key enforcement enabled on every connection.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import Pool


def _apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable WAL mode and foreign-key enforcement on a new SQLite connection.

    Registered as a ``connect`` event listener so it runs for every pooled
    connection, including those created by the async engine's sync core.

    Args:
        dbapi_connection: The raw DB-API connection object.
        _connection_record: Pool bookkeeping record (unused).
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        # Wait up to 5s for a lock instead of failing immediately, so the
        # parallel extraction stage's concurrent writers don't hit transient
        # "database is locked" errors under WAL.
        cursor.execute("PRAGMA busy_timeout=5000;")
    finally:
        cursor.close()


def _ensure_parent_dir(db_path: Path) -> None:
    """Create the parent directory of a file-based SQLite database if needed."""
    if db_path.parent and not db_path.parent.exists():
        db_path.parent.mkdir(parents=True, exist_ok=True)


def _register_pragma_listener(target: Engine | Pool) -> None:
    """Attach the PRAGMA listener to an engine or pool exactly once."""
    if not event.contains(target, "connect", _apply_sqlite_pragmas):
        event.listen(target, "connect", _apply_sqlite_pragmas)


def create_sync_engine(db_path: Path | str, *, echo: bool = False) -> Engine:
    """Create a synchronous SQLite engine with PRAGMAs applied.

    Args:
        db_path: Filesystem path to the SQLite database. ``":memory:"`` is allowed.
        echo: If True, log all SQL emitted by the engine.

    Returns:
        A configured synchronous :class:`~sqlalchemy.Engine`.
    """
    url = _build_url(db_path, async_driver=False)
    if db_path != ":memory:":
        _ensure_parent_dir(Path(db_path))
    engine = create_engine(url, echo=echo, future=True)
    _register_pragma_listener(engine)
    return engine


def create_async_db_engine(
    db_path: Path | str,
    *,
    echo: bool = False,
    poolclass: type[Pool] | None = None,
) -> AsyncEngine:
    """Create an asynchronous SQLite engine with PRAGMAs applied.

    Args:
        db_path: Filesystem path to the SQLite database. ``":memory:"`` is allowed.
        echo: If True, log all SQL emitted by the engine.
        poolclass: Optional connection pool class. Pass :class:`~sqlalchemy.pool.NullPool`
            for a file-based database that is accessed from multiple short-lived
            event loops (e.g. background ``asyncio.run`` workers) so connections
            are never reused across loops. Do not use NullPool with ``":memory:"``
            (each connection would see a fresh, empty database).

    Returns:
        A configured :class:`~sqlalchemy.ext.asyncio.AsyncEngine`.
    """
    url = _build_url(db_path, async_driver=True)
    if db_path != ":memory:":
        _ensure_parent_dir(Path(db_path))
    kwargs: dict[str, Any] = {"echo": echo, "future": True}
    if poolclass is not None:
        kwargs["poolclass"] = poolclass
    engine = create_async_engine(url, **kwargs)
    # The async engine wraps a sync engine; attach the listener to its sync core.
    _register_pragma_listener(engine.sync_engine)
    return engine


def _build_url(db_path: Path | str, *, async_driver: bool) -> str:
    """Build a SQLAlchemy SQLite URL for the given path and driver kind."""
    driver = "sqlite+aiosqlite" if async_driver else "sqlite"
    if db_path == ":memory:":
        return f"{driver}:///:memory:"
    return f"{driver}:///{Path(db_path).as_posix()}"


def _sync_connection_pragmas(connection: Connection) -> None:  # pragma: no cover
    """Helper kept for explicit per-connection PRAGMA application if needed."""
    connection.exec_driver_sql("PRAGMA foreign_keys=ON;")
