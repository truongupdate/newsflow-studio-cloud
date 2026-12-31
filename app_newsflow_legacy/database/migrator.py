"""Programmatic migration runner.

File: app/database/migrator.py
Purpose: Apply Alembic migrations from application code (e.g. on startup) and
    query the current revision, without shelling out to the alembic CLI.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine

from app_newsflow_legacy.core.exceptions import DatabaseError

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_ALEMBIC_INI = _PROJECT_ROOT / "alembic.ini"


def _make_config(db_path: Path | str) -> Config:
    """Build an Alembic Config pointed at the given database path.

    Args:
        db_path: Path to the SQLite database (or ``":memory:"``).

    Returns:
        A configured Alembic :class:`Config`.
    """
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    # env.py reads NEWSFLOW_DB_PATH to resolve the URL.
    os.environ["NEWSFLOW_DB_PATH"] = str(db_path)
    # Prevent Alembic's env.py from calling logging.config.fileConfig(), which
    # would reset the root logger from alembic.ini (level WARNING, Alembic-only
    # handler) and disable existing ``app.*`` loggers. Doing so on app startup
    # silently strips the handlers installed by ``configure_logging`` (file,
    # console, and the in-app LogPanel), which is why no logs appeared in the UI.
    os.environ["NEWSFLOW_SKIP_ALEMBIC_LOGGING"] = "1"
    return config


def upgrade_to_head(db_path: Path | str) -> None:
    """Upgrade the database schema to the latest revision.

    Args:
        db_path: Path to the SQLite database.

    Raises:
        DatabaseError: If the upgrade fails.
    """
    try:
        config = _make_config(db_path)
        command.upgrade(config, "head")
    except Exception as exc:
        raise DatabaseError(f"Migration upgrade failed: {exc}") from exc


def downgrade_to(db_path: Path | str, revision: str) -> None:
    """Downgrade the database schema to a specific revision.

    Args:
        db_path: Path to the SQLite database.
        revision: Target revision identifier (e.g. ``"base"``).

    Raises:
        DatabaseError: If the downgrade fails.
    """
    try:
        config = _make_config(db_path)
        command.downgrade(config, revision)
    except Exception as exc:
        raise DatabaseError(f"Migration downgrade failed: {exc}") from exc


def current_revision(db_path: Path | str) -> str | None:
    """Return the current schema revision of the database.

    Args:
        db_path: Path to the SQLite database.

    Returns:
        The current revision id, or None if the database is unversioned.
    """
    if db_path == ":memory:":
        return None
    url = f"sqlite:///{Path(db_path).as_posix()}"
    engine = create_engine(url, future=True)
    try:
        with engine.connect() as connection:
            ctx = MigrationContext.configure(connection)
            return ctx.get_current_revision()
    finally:
        engine.dispose()
