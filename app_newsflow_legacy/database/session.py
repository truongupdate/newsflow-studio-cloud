"""Session factory and transactional context managers.

File: app/database/session.py
Purpose: Provide async session factories and convenient transactional context
    managers built on top of the configured async engine.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from app_newsflow_legacy.core.exceptions import DatabaseError


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the given engine.

    Args:
        engine: The async engine sessions will use.

    Returns:
        A configured :class:`async_sessionmaker`.
    """
    return async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
    )


class SessionManager:
    """Owns an async engine and its session factory.

    Provides a plain session context manager and a transactional context manager
    that commits on success and rolls back on failure.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        """Initialize with an async engine.

        Args:
            engine: The async engine to manage sessions for.
        """
        self._engine = engine
        self._factory = create_session_factory(engine)

    @property
    def engine(self) -> AsyncEngine:
        """Return the underlying async engine."""
        return self._engine

    @property
    def session_factory(self) -> Callable[[], AsyncSession]:
        """Return a zero-argument callable producing new sessions."""
        return self._factory

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session without an implicit transaction.

        Yields:
            An :class:`AsyncSession` that is closed on exit.
        """
        async with self._factory() as session:
            yield session

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Yield a session wrapped in a transaction.

        Commits on success; rolls back and raises :class:`DatabaseError` on failure.

        Yields:
            An :class:`AsyncSession` bound to an open transaction.

        Raises:
            DatabaseError: If the transaction fails and is rolled back.
        """
        async with self._factory() as session:
            try:
                async with session.begin():
                    yield session
            except Exception as exc:
                raise DatabaseError(f"Transaction failed and was rolled back: {exc}") from exc

    async def dispose(self) -> None:
        """Dispose of the engine's connection pool."""
        await self._engine.dispose()
