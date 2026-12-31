"""Generic asynchronous repository.

File: app/repositories/base.py
Purpose: Provide a typed, generic CRUD repository over SQLAlchemy ORM models so
    every entity repository shares consistent data-access behavior.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Generic, TypeVar

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app_newsflow_legacy.core.exceptions import DatabaseError, RepositoryError
from app_newsflow_legacy.database.base import Base

ModelT = TypeVar("ModelT", bound=Base)


class BaseRepository(Generic[ModelT]):
    """Async CRUD repository for a single ORM model type.

    Subclasses set :attr:`model` to their ORM class and may add domain-specific
    query methods. All methods open their own session from the injected
    ``session_factory`` (a zero-argument callable returning an
    :class:`~sqlalchemy.ext.asyncio.AsyncSession`), running writes inside a
    transaction that commits on success and rolls back on failure.
    """

    model: type[ModelT]

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        """Initialize with an async session factory.

        Args:
            session_factory: Zero-argument callable producing a new
                :class:`AsyncSession` (e.g. an ``async_sessionmaker`` or
                ``SessionManager.session_factory``).

        Raises:
            RepositoryError: If the subclass did not define ``model``.
        """
        if not hasattr(self, "model"):
            raise RepositoryError(
                f"{type(self).__name__} must define a 'model' class attribute."
            )
        self._session_factory = session_factory

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session without an implicit transaction (read operations).

        Yields:
            An :class:`AsyncSession` closed on exit.
        """
        async with self._session_factory() as session:
            yield session

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        """Yield a session wrapped in a transaction (write operations).

        Commits on success; rolls back and raises :class:`DatabaseError` on
        failure.

        Yields:
            An :class:`AsyncSession` bound to an open transaction.

        Raises:
            DatabaseError: If the transaction fails and is rolled back.
        """
        async with self._session_factory() as session:
            try:
                async with session.begin():
                    yield session
            except Exception as exc:
                raise DatabaseError(
                    f"Transaction failed and was rolled back: {exc}"
                ) from exc

    async def create(self, **values: Any) -> ModelT:
        """Insert a new row and return the persisted instance.

        Args:
            **values: Column values for the new row.

        Returns:
            The created model instance, refreshed with generated fields.

        Raises:
            RepositoryError: If the insert fails (e.g. constraint violation).
        """
        try:
            async with self._transaction() as session:
                instance = self.model(**values)
                session.add(instance)
                await session.flush()
                await session.refresh(instance)
                session.expunge(instance)
                return instance
        except RepositoryError:
            raise
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"Failed to create {self.model.__name__}: {exc}") from exc

    async def get(self, id_: int) -> ModelT | None:
        """Fetch a row by primary key.

        Args:
            id_: Primary key value.

        Returns:
            The instance, or None if not found.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            async with self._session() as session:
                return await session.get(self.model, id_)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"Failed to get {self.model.__name__} {id_}: {exc}") from exc

    async def update(self, id_: int, **values: Any) -> ModelT | None:
        """Update a row by primary key and return the updated instance.

        Args:
            id_: Primary key value.
            **values: Columns to update.

        Returns:
            The updated instance, or None if the row does not exist.

        Raises:
            RepositoryError: If the update fails.
        """
        try:
            async with self._transaction() as session:
                instance = await session.get(self.model, id_)
                if instance is None:
                    return None
                for key, value in values.items():
                    setattr(instance, key, value)
                await session.flush()
                await session.refresh(instance)
                session.expunge(instance)
                return instance
        except RepositoryError:
            raise
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"Failed to update {self.model.__name__} {id_}: {exc}") from exc

    async def delete(self, id_: int) -> bool:
        """Delete a row by primary key.

        Args:
            id_: Primary key value.

        Returns:
            True if a row was deleted, False if it did not exist.

        Raises:
            RepositoryError: If the delete fails.
        """
        try:
            async with self._transaction() as session:
                instance = await session.get(self.model, id_)
                if instance is None:
                    return False
                await session.delete(instance)
                return True
        except RepositoryError:
            raise
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"Failed to delete {self.model.__name__} {id_}: {exc}") from exc

    async def list(
        self,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ModelT]:
        """List rows with optional equality filters, ordering, and pagination.

        Args:
            filters: Column-name to value equality filters.
            order_by: Column name to order by.
            descending: If True, order descending.
            limit: Maximum number of rows.
            offset: Number of rows to skip.

        Returns:
            A list of matching instances.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(self.model)
            if filters:
                for column, value in filters.items():
                    stmt = stmt.where(getattr(self.model, column) == value)
            if order_by is not None:
                column_attr = getattr(self.model, order_by)
                stmt = stmt.order_by(column_attr.desc() if descending else column_attr.asc())
            if limit is not None:
                stmt = stmt.limit(limit)
            if offset is not None:
                stmt = stmt.offset(offset)

            async with self._session() as session:
                result = await session.execute(stmt)
                rows: Sequence[ModelT] = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"Failed to list {self.model.__name__}: {exc}") from exc

    async def count(self, *, filters: dict[str, Any] | None = None) -> int:
        """Count rows matching optional equality filters.

        Args:
            filters: Column-name to value equality filters.

        Returns:
            The number of matching rows.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(func.count()).select_from(self.model)
            if filters:
                for column, value in filters.items():
                    stmt = stmt.where(getattr(self.model, column) == value)
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"Failed to count {self.model.__name__}: {exc}") from exc
