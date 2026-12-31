"""Article repository.

File: app/repositories/article_repository.py
Purpose: Data access for articles, including duplicate detection and status queries.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app_newsflow_legacy.core.constants import ArticleStatus, NewsCategory
from app_newsflow_legacy.core.exceptions import DatabaseError, RepositoryError
from app_newsflow_legacy.database.models.article import Article
from app_newsflow_legacy.database.models.news_source import NewsSource
from app_newsflow_legacy.repositories.base import BaseRepository


class ArticleRepository(BaseRepository[Article]):
    """Repository for :class:`Article` rows."""

    model = Article

    async def exists_by_hash(self, url_hash: str, title_hash: str) -> bool:
        """Return whether an article with the given hashes already exists.

        Args:
            url_hash: Hash of the article URL.
            title_hash: Hash of the first 100 chars of the title.

        Returns:
            True if a matching article exists.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(
                exists().where(
                    (Article.url_hash == url_hash) | (Article.title_hash == title_hash)
                )
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return bool(result.scalar())
        except Exception as exc:
            raise RepositoryError(f"exists_by_hash failed: {exc}") from exc

    async def list_by_status(
        self, status: ArticleStatus, *, limit: int | None = None
    ) -> list[Article]:
        """List articles with a given pipeline status.

        Args:
            status: The status to filter on.
            limit: Optional maximum number of rows.

        Returns:
            Matching articles ordered by creation time (newest first).
        """
        return await self.list(
            filters={"status": status},
            order_by="created_at",
            descending=True,
            limit=limit,
        )

    async def list_approved(self, *, limit: int | None = None) -> list[Article]:
        """List articles approved for rendering.

        Args:
            limit: Optional maximum number of rows.

        Returns:
            Articles with status ``approved_for_render``.
        """
        return await self.list_by_status(ArticleStatus.APPROVED_FOR_RENDER, limit=limit)

    async def list_feed(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        category: NewsCategory | None = None,
        source_id: int | None = None,
        language: str | None = None,
        country: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Article]:
        """List articles for the News Feed with the source outlet eagerly loaded.

        Eagerly loads each article's :class:`~app.database.models.news_source.NewsSource`
        and its image assets so the feed can render source name, author, and a
        thumbnail without triggering lazy loads after the session closes.

        Args:
            search: Optional case-insensitive substring matched against the
                article title, summary, and author.
            status: Optional pipeline-status filter.
            category: Optional category filter.
            source_id: Optional source-outlet filter.
            language: Optional ISO language-code filter.
            country: Optional country filter.
            order_by: Column on ``articles`` to order by.
            descending: Whether to order descending.
            limit: Maximum number of rows (pagination page size).
            offset: Number of rows to skip (pagination offset).

        Returns:
            Detached :class:`Article` rows with ``source``/``assets`` populated.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(Article).options(
                joinedload(Article.source),
                selectinload(Article.assets),
            )
            stmt = self._apply_feed_filters(
                stmt,
                search=search,
                status=status,
                category=category,
                source_id=source_id,
                language=language,
                country=country,
                created_from=created_from,
                created_to=created_to,
            )
            order_column = getattr(Article, order_by, Article.created_at)
            stmt = stmt.order_by(
                order_column.desc() if descending else order_column.asc()
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            if offset is not None:
                stmt = stmt.offset(offset)

            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.unique().scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"list_feed failed: {exc}") from exc

    async def get_detailed(self, article_id: int) -> Article | None:
        """Fetch a single article with its source and assets eagerly loaded.

        Args:
            article_id: The article primary key.

        Returns:
            The detached :class:`Article` with relationships populated, or None.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = (
                select(Article)
                .where(Article.id == article_id)
                .options(
                    joinedload(Article.source),
                    selectinload(Article.assets),
                )
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                row = result.unique().scalar_one_or_none()
                if row is not None:
                    session.expunge(row)
                return row
        except SQLAlchemyError as exc:
            raise RepositoryError(f"get_detailed failed: {exc}") from exc

    async def count_feed(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        category: NewsCategory | None = None,
        source_id: int | None = None,
        language: str | None = None,
        country: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> int:
        """Count articles matching the same filters as :meth:`list_feed`.

        Used by the feed's pagination to know the total number of matching rows
        so the virtualized model can lazily fetch additional pages.

        Args:
            search: Optional case-insensitive substring filter.
            status: Optional pipeline-status filter.
            category: Optional category filter.
            source_id: Optional source-outlet filter.
            language: Optional ISO language-code filter.
            country: Optional country filter.

        Returns:
            The number of matching articles.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(func.count()).select_from(Article)
            stmt = self._apply_feed_filters(
                stmt,
                search=search,
                status=status,
                category=category,
                source_id=source_id,
                language=language,
                country=country,
                created_from=created_from,
                created_to=created_to,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_feed failed: {exc}") from exc

    async def count_by_status(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> dict[str, int]:
        """Count articles grouped by pipeline status.

        Returns:
            A mapping of status value to the number of articles in it.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(Article.status, func.count()).group_by(Article.status)
            stmt = self._apply_feed_filters(
                stmt,
                search=search,
                status=status,
                category=None,
                source_id=None,
                language=None,
                country=None,
                created_from=created_from,
                created_to=created_to,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                counts: dict[str, int] = {}
                for status, total in result.all():
                    key = getattr(status, "value", status)
                    counts[str(key)] = int(total)
                return counts
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_by_status failed: {exc}") from exc

    async def count_by_day(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 14,
    ) -> list[tuple[str, int]]:
        """Count articles per creation day for Dashboard trend charts."""
        try:
            day = func.date(Article.created_at)
            stmt = select(day, func.count()).group_by(day).order_by(day.desc())
            stmt = self._apply_feed_filters(
                stmt,
                search=search,
                status=status,
                category=None,
                source_id=None,
                language=None,
                country=None,
                created_from=created_from,
                created_to=created_to,
            ).limit(limit)
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = [(str(day_value), int(total)) for day_value, total in result.all()]
            return list(reversed(rows))
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_by_day failed: {exc}") from exc

    async def count_by_source(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 8,
        **_kwargs: object,
    ) -> list[tuple[str, int]]:
        """Count articles by source outlet for Dashboard source charts."""
        try:
            stmt = (
                select(NewsSource.name, func.count())
                .select_from(Article)
                .join(NewsSource, Article.source_id == NewsSource.id)
                .group_by(NewsSource.name)
                .order_by(func.count().desc())
                .limit(limit)
            )
            stmt = self._apply_feed_filters(
                stmt,
                search=search,
                status=status,
                category=None,
                source_id=None,
                language=None,
                country=None,
                created_from=created_from,
                created_to=created_to,
                source_joined=True,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return [(str(name or "Unknown"), int(total)) for name, total in result.all()]
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_by_source failed: {exc}") from exc

    async def delete_all(self) -> int:
        """Delete every article (and its cascaded assets/scripts/videos).

        Used by the News Feed "Clear articles" action so the operator can reset
        the accumulated backlog and re-crawl with their current feed selection.
        The cascade configured on :class:`Article` relationships removes the
        dependent ``article_assets``/``scripts``/``videos`` rows.

        Returns:
            The number of articles deleted.

        Raises:
            RepositoryError: If the delete fails.
        """
        try:
            async with self._transaction() as session:
                rows = (await session.execute(select(Article))).scalars().all()
                count = len(rows)
                for row in rows:
                    await session.delete(row)
            return count
        except RepositoryError:
            raise
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"delete_all failed: {exc}") from exc

    @staticmethod
    def _apply_feed_filters(
        stmt: Any,
        *,
        search: str | None,
        status: ArticleStatus | None,
        category: NewsCategory | None,
        source_id: int | None,
        language: str | None,
        country: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        source_joined: bool = False,
    ) -> Any:
        """Apply the shared News Feed filters to a select statement.

        Centralizes the WHERE clauses so :meth:`list_feed` and
        :meth:`count_feed` stay in lockstep (a row counted is a row listed).

        Args:
            stmt: The base ``select`` statement.
            search: Optional case-insensitive substring filter.
            status: Optional pipeline-status filter.
            category: Optional category filter.
            source_id: Optional source-outlet filter.
            language: Optional ISO language-code filter.
            country: Optional country filter.

        Returns:
            The statement with all requested filters applied.
        """
        if status is not None:
            stmt = stmt.where(Article.status == status)
        if category is not None:
            category_value = getattr(category, "value", category)
            stmt = stmt.where(Article.category == category_value)
        if source_id is not None:
            stmt = stmt.where(Article.source_id == source_id)
        if language:
            stmt = stmt.where(Article.language == language)
        if country:
            stmt = stmt.where(Article.country == country)
        if created_from is not None:
            stmt = stmt.where(Article.created_at >= created_from)
        if created_to is not None:
            stmt = stmt.where(Article.created_at <= created_to)
        if search:
            stripped = search.strip()
            pattern = f"%{stripped.lower()}%"
            if not source_joined:
                stmt = stmt.outerjoin(NewsSource, Article.source_id == NewsSource.id)
            clauses = [
                func.lower(func.coalesce(Article.title, "")).like(pattern),
                func.lower(func.coalesce(Article.summary, "")).like(pattern),
                func.lower(func.coalesce(Article.author, "")).like(pattern),
                func.lower(func.coalesce(Article.url, "")).like(pattern),
                func.lower(func.coalesce(Article.category, "")).like(pattern),
                func.lower(func.coalesce(Article.country, "")).like(pattern),
                func.lower(func.coalesce(NewsSource.name, "")).like(pattern),
                func.lower(cast(Article.status, String)).like(pattern),
                func.lower(cast(Article.keywords, String)).like(pattern),
                func.date(Article.created_at).like(pattern),
            ]
            if stripped.isdigit():
                clauses.append(Article.id == int(stripped))
            stmt = stmt.where(or_(*clauses))
        return stmt
