"""Alembic migration environment.

File: app/database/migrations/env.py
Purpose: Wire Alembic to the application's metadata and database URL, supporting
    both offline and online migration runs. The URL can be overridden via the
    ``NEWSFLOW_DB_PATH`` environment variable for tests.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from app_newsflow_legacy.database.models import Base

config = context.config

# ``fileConfig`` reconfigures the *root* logger from ``alembic.ini`` and, with
# its default ``disable_existing_loggers=True``, disables every already-created
# ``app.*`` logger. When migrations run from within the desktop app (on startup)
# that wipes the handlers installed by ``configure_logging`` — including the
# in-app LogPanel handler — so no further logs ever reach the UI. The app's
# migrator sets ``NEWSFLOW_SKIP_ALEMBIC_LOGGING=1`` to skip this; the Alembic
# CLI leaves it unset so standalone runs still get console logging.
if (
    config.config_file_name is not None
    and os.environ.get("NEWSFLOW_SKIP_ALEMBIC_LOGGING") != "1"
):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _resolve_url() -> str:
    """Resolve the database URL, preferring the NEWSFLOW_DB_PATH env var."""
    db_path = os.environ.get("NEWSFLOW_DB_PATH")
    if db_path:
        if db_path == ":memory:":
            return "sqlite:///:memory:"
        return f"sqlite:///{Path(db_path).as_posix()}"
    return config.get_main_option("sqlalchemy.url", "sqlite:///data/newsflow.db")


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL without a DBAPI connection)."""
    context.configure(
        url=_resolve_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode against a live connection."""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _resolve_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
