"""Straightforward per-entity repositories.

File: app/repositories/entity_repositories.py
Purpose: Provide repositories for entities that need only generic CRUD plus a
    handful of simple domain queries, grouped to avoid one-line modules.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from sqlalchemy import String, case, cast, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app_newsflow_legacy.core.constants import RenderStatus, TikTokAccountStatus, TikTokUploadStatus
from app_newsflow_legacy.core.exceptions import DatabaseError, RepositoryError
from app_newsflow_legacy.database.models.article import Article
from app_newsflow_legacy.database.models.article_asset import ArticleAsset
from app_newsflow_legacy.database.models.log_entry import LogEntry
from app_newsflow_legacy.database.models.script import Script
from app_newsflow_legacy.database.models.setting import Setting
from app_newsflow_legacy.database.models.thumbnail import Thumbnail
from app_newsflow_legacy.database.models.tiktok_account import TikTokAccount
from app_newsflow_legacy.database.models.tiktok_scheduled_post import TikTokScheduledPost
from app_newsflow_legacy.database.models.tiktok_upload_history import TikTokUploadHistory
from app_newsflow_legacy.database.models.tiktok_upload_queue import TikTokUploadQueue
from app_newsflow_legacy.database.models.tiktok_video import TikTokVideo
from app_newsflow_legacy.database.models.video import Video
from app_newsflow_legacy.database.models.video_render_log import VideoRenderLog
from app_newsflow_legacy.database.models.voice import Voice
from app_newsflow_legacy.repositories.base import BaseRepository


class ArticleAssetRepository(BaseRepository[ArticleAsset]):
    """Repository for :class:`ArticleAsset` rows."""

    model = ArticleAsset

    async def list_for_article(self, article_id: int) -> list[ArticleAsset]:
        """List assets belonging to an article."""
        return await self.list(filters={"article_id": article_id})

    async def delete_for_article(self, article_id: int) -> int:
        """Delete all visual assets belonging to an article.

        Used when re-selecting visuals so a fresh fetch replaces the previous
        selection instead of accumulating stale, possibly-irrelevant images.

        Args:
            article_id: The owning article id.

        Returns:
            The number of asset rows deleted.

        Raises:
            RepositoryError: If the delete fails.
        """
        try:
            async with self._transaction() as session:
                stmt = delete(ArticleAsset).where(
                    ArticleAsset.article_id == article_id
                )
                result = await session.execute(stmt)
                return int(result.rowcount or 0)
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(
                f"delete_for_article failed for {article_id}: {exc}"
            ) from exc


class ScriptRepository(BaseRepository[Script]):
    """Repository for :class:`Script` rows."""

    model = Script

    async def list_for_article(self, article_id: int) -> list[Script]:
        """List scripts generated for an article ordered by version."""
        return await self.list(filters={"article_id": article_id}, order_by="version")

    async def article_ids_with_scripts(
        self, article_ids: list[int]
    ) -> set[int]:
        """Return which of ``article_ids`` already have at least one script.

        Runs a single ``SELECT DISTINCT article_id`` so the Content Studio list
        can badge every row without an N+1 query.

        Args:
            article_ids: Candidate article primary keys.

        Returns:
            The subset of ``article_ids`` that have a persisted script.

        Raises:
            RepositoryError: If the query fails.
        """
        ids = [int(value) for value in article_ids if int(value) > 0]
        if not ids:
            return set()
        try:
            stmt = (
                select(Script.article_id)
                .where(Script.article_id.in_(ids))
                .distinct()
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return {int(row) for row in result.scalars().all()}
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(
                f"article_ids_with_scripts failed: {exc}"
            ) from exc


    async def replace_for_article(
        self, article_id: int, scripts: list[dict[str, object]]
    ) -> list[Script]:
        """Update current script versions for an article without deleting rows."""
        try:
            async with self._transaction() as session:
                result = await session.execute(
                    select(Script)
                    .where(Script.article_id == article_id)
                    .order_by(Script.version.asc(), Script.id.asc())
                )
                existing: dict[int, list[Script]] = {}
                for row in result.scalars().all():
                    existing.setdefault(int(row.version or 0), []).append(row)

                touched: list[Script] = []
                for raw_fields in scripts:
                    fields = dict(raw_fields)
                    fields["article_id"] = article_id
                    version = int(fields.get("version", 0) or 0)
                    rows = existing.get(version, [])
                    if rows:
                        for row in rows:
                            for key, value in fields.items():
                                setattr(row, key, value)
                            touched.append(row)
                        continue
                    row = Script(**fields)
                    session.add(row)
                    touched.append(row)

                await session.flush()
                for row in touched:
                    await session.refresh(row)
                    session.expunge(row)
                return touched
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(
                f"replace_for_article failed for {article_id}: {exc}"
            ) from exc

class VoiceRepository(BaseRepository[Voice]):
    """Repository for :class:`Voice` rows."""

    model = Voice

    async def find_by_text_hash(self, text_hash: str) -> Voice | None:
        """Return a cached voice by its text hash, if present.

        Args:
            text_hash: The cache key hash of (text + voice id).

        Returns:
            The cached voice, or None.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(Voice).where(Voice.text_hash == text_hash).limit(1)
            async with self._session() as session:
                result = await session.execute(stmt)
                row = result.scalar_one_or_none()
                if row is not None:
                    session.expunge(row)
                return row
        except Exception as exc:
            raise RepositoryError(f"find_by_text_hash failed: {exc}") from exc


class VideoRepository(BaseRepository[Video]):
    """Repository for :class:`Video` rows."""

    model = Video

    async def list_for_article(self, article_id: int) -> list[Video]:
        """List videos rendered for an article."""
        return await self.list(filters={"article_id": article_id})

    async def list_detailed(
        self,
        *,
        status: RenderStatus | None = None,
        search: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Video]:
        """List videos with their related rows eagerly loaded for the queue view.

        Eagerly loads the source article (and its source outlet), the script,
        the voice and thumbnails so the Video Queue can render a
        rich row and detail panel without triggering lazy loads after the
        session closes.

        Args:
            status: Optional render-status filter.
            search: Optional case-insensitive substring matched against the
                video title and the source article title.
            order_by: Column on ``videos`` to order by.
            descending: Whether to order descending.
            limit: Maximum number of rows (pagination page size).
            offset: Number of rows to skip (pagination offset).

        Returns:
            Detached :class:`Video` rows with relationships populated.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = (
                select(Video)
                .options(
                    joinedload(Video.article).joinedload(Article.source),
                    joinedload(Video.article).selectinload(Article.assets),
                    joinedload(Video.script),
                    joinedload(Video.voice),
                    selectinload(Video.thumbnails),
                )
                .outerjoin(Article, Video.article_id == Article.id)
            )
            if status is not None:
                stmt = stmt.where(Video.render_status == status)
            if search:
                pattern = f"%{search.strip().lower()}%"
                stmt = stmt.where(
                    func.lower(func.coalesce(Video.title, ""))
                    .like(pattern)
                    | func.lower(func.coalesce(Article.title, "")).like(pattern)
                )
            if created_from is not None:
                stmt = stmt.where(Video.created_at >= created_from)
            if created_to is not None:
                stmt = stmt.where(Video.created_at <= created_to)
            order_column = getattr(Video, order_by, Video.created_at)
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
            raise RepositoryError(f"list_detailed failed: {exc}") from exc

    async def get_detailed(self, video_id: int) -> Video | None:
        """Fetch a single video with all related rows eagerly loaded.

        Args:
            video_id: The video primary key.

        Returns:
            The detached :class:`Video` with relationships populated, or None.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = (
                select(Video)
                .where(Video.id == video_id)
                .options(
                    joinedload(Video.article).joinedload(Article.source),
                    joinedload(Video.article).selectinload(Article.assets),
                    joinedload(Video.script),
                    joinedload(Video.voice),
                    selectinload(Video.thumbnails),
                    selectinload(Video.render_logs),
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

    async def count_by_status(
        self,
        *,
        status: RenderStatus | None = None,
        search: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> dict[str, int]:
        """Count videos grouped by render status.

        Returns:
            A mapping of render-status value to the number of videos in it.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = (
                select(Video.render_status, func.count())
                .outerjoin(Article, Video.article_id == Article.id)
                .group_by(Video.render_status)
            )
            stmt = self._apply_dashboard_filters(
                stmt,
                status=status,
                search=search,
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

    async def count_detailed(
        self,
        *,
        status: RenderStatus | None = None,
        search: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> int:
        """Count videos matching Dashboard table filters."""
        try:
            stmt = select(func.count()).select_from(Video).outerjoin(
                Article, Video.article_id == Article.id
            )
            stmt = self._apply_dashboard_filters(
                stmt,
                status=status,
                search=search,
                created_from=created_from,
                created_to=created_to,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_detailed failed: {exc}") from exc

    async def count_by_day(
        self,
        *,
        status: RenderStatus | None = None,
        search: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 14,
    ) -> list[tuple[str, int]]:
        """Count videos per creation day for Dashboard trend charts."""
        try:
            day = func.date(Video.created_at)
            stmt = (
                select(day, func.count())
                .select_from(Video)
                .outerjoin(Article, Video.article_id == Article.id)
                .group_by(day)
                .order_by(day.desc())
                .limit(limit)
            )
            stmt = self._apply_dashboard_filters(
                stmt,
                status=status,
                search=search,
                created_from=created_from,
                created_to=created_to,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = [(str(day_value), int(total)) for day_value, total in result.all()]
            return list(reversed(rows))
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_by_day failed: {exc}") from exc

    @staticmethod
    def _apply_dashboard_filters(
        stmt: object,
        *,
        status: RenderStatus | None,
        search: str | None,
        created_from: datetime | None,
        created_to: datetime | None,
    ) -> object:
        """Apply Dashboard filters shared by video list/count queries."""
        if status is not None:
            stmt = stmt.where(Video.render_status == status)
        if search:
            stripped = search.strip()
            pattern = f"%{stripped.lower()}%"
            clauses = [
                func.lower(func.coalesce(Video.title, "")).like(pattern),
                func.lower(func.coalesce(Article.title, "")).like(pattern),
                func.lower(func.coalesce(Video.file_path, "")).like(pattern),
                func.lower(func.coalesce(Video.error_message, "")).like(pattern),
                func.lower(cast(Video.render_status, String)).like(pattern),
                func.date(Video.created_at).like(pattern),
            ]
            if stripped.isdigit():
                clauses.append(Video.id == int(stripped))
            stmt = stmt.where(or_(*clauses))
        if created_from is not None:
            stmt = stmt.where(Video.created_at >= created_from)
        if created_to is not None:
            stmt = stmt.where(Video.created_at <= created_to)
        return stmt

    async def delete_by_status(self, status: RenderStatus) -> int:
        """Delete videos that are currently in the given render status.

        Args:
            status: Render status to remove.

        Returns:
            Number of deleted video rows.

        Raises:
            RepositoryError: If the delete fails.
        """
        try:
            stmt = select(Video).where(Video.render_status == status)
            async with self._transaction() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    await session.delete(row)
                return len(rows)
        except RepositoryError:
            raise
        except SQLAlchemyError as exc:
            raise RepositoryError(f"delete_by_status failed: {exc}") from exc

    async def update_progress(
        self,
        video_id: int,
        *,
        status: RenderStatus,
        progress: float,
        error_message: str | None = None,
        completed_at: datetime | None = None,
        file_path: str | None = None,
        duration_sec: float | None = None,
    ) -> Video | None:
        """Update a video's render status, progress, and completion metadata.

        Args:
            video_id: The video primary key.
            status: The new render status.
            progress: Progress fraction in ``[0.0, 1.0]``.
            error_message: Error text to record (for the failed state).
            completed_at: Completion timestamp (for terminal states).
            file_path: Path to the produced media file (recorded on completion
                so the UI can open/play it).
            duration_sec: Final video duration in seconds, when known.

        Returns:
            The updated, detached :class:`Video`, or None if it does not exist.
        """
        values: dict[str, object] = {
            "render_status": status,
            "render_progress": max(0.0, min(1.0, progress)),
        }
        if error_message is not None:
            values["error_message"] = error_message
        if completed_at is not None:
            values["completed_at"] = completed_at
        if file_path is not None:
            values["file_path"] = file_path
        if duration_sec is not None:
            values["duration_sec"] = duration_sec
        return await self.update(video_id, **values)


class VideoRenderLogRepository(BaseRepository[VideoRenderLog]):
    """Repository for :class:`VideoRenderLog` rows."""

    model = VideoRenderLog

    async def list_for_video(self, video_id: int) -> list[VideoRenderLog]:
        """List render-log entries for a video, oldest first.

        Args:
            video_id: The owning video id.

        Returns:
            Render-log entries ordered by primary key ascending.
        """
        return await self.list(filters={"video_id": video_id}, order_by="id")


class ThumbnailRepository(BaseRepository[Thumbnail]):
    """Repository for :class:`Thumbnail` rows."""

    model = Thumbnail

    async def list_for_video(self, video_id: int) -> list[Thumbnail]:
        """List thumbnails for a video."""
        return await self.list(filters={"video_id": video_id})



class TikTokAccountRepository(BaseRepository[TikTokAccount]):
    """Repository for TikTok account rows."""

    model = TikTokAccount

    async def list_active(self) -> list[TikTokAccount]:
        """List accounts whose session is currently usable."""
        return await self.list(
            filters={"status": TikTokAccountStatus.LOGGED_IN},
            order_by="created_at",
            descending=True,
        )


    async def count_posts_today(
        self,
        account_id: int,
        start: datetime,
        end: datetime,
    ) -> int:
        """Count successful uploads for an account in a day window."""
        try:
            stmt = (
                select(func.count())
                .select_from(TikTokUploadHistory)
                .where(
                    (TikTokUploadHistory.account_id == account_id)
                    & (TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS)
                    & (TikTokUploadHistory.upload_time >= start)
                    & (TikTokUploadHistory.upload_time < end)
                )
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_posts_today failed: {exc}") from exc

    async def list_with_today_counts(
        self,
        start: datetime,
        end: datetime,
    ) -> list[tuple[TikTokAccount, int]]:
        """List TikTok accounts with successful upload counts for a day window."""
        try:
            success_count = func.sum(
                case(
                    (
                        (TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS)
                        & (TikTokUploadHistory.upload_time >= start)
                        & (TikTokUploadHistory.upload_time < end),
                        1,
                    ),
                    else_=0,
                )
            )
            stmt = (
                select(TikTokAccount, success_count)
                .outerjoin(
                    TikTokUploadHistory,
                    TikTokUploadHistory.account_id == TikTokAccount.id,
                )
                .group_by(TikTokAccount.id)
                .order_by(TikTokAccount.created_at.desc())
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.all()
                output: list[tuple[TikTokAccount, int]] = []
                for account, count in rows:
                    session.expunge(account)
                    output.append((account, int(count or 0)))
                return output
        except SQLAlchemyError as exc:
            raise RepositoryError(f"list_with_today_counts failed: {exc}") from exc

class TikTokVideoRepository(BaseRepository[TikTokVideo]):
    """Repository for imported TikTok source videos."""

    model = TikTokVideo

    async def upsert_imported(
        self,
        *,
        file_path: str,
        caption: str = "",
        hashtags: str | None = None,
        mentions: str | None = None,
        assigned_groups: list[str] | None = None,
        video_hash: str | None = None,
        file_size: int | None = None,
        status: object | None = None,
    ) -> TikTokVideo:
        """Insert or update an imported video by normalized file path."""
        path = Path(file_path)
        normalized_path = str(path)
        size = int(
            file_size if file_size is not None else (path.stat().st_size if path.is_file() else 0)
        )
        values: dict[str, object] = {
            "file_path": normalized_path,
            "file_name": path.name,
            "source_folder": str(path.parent) if str(path.parent) != "." else None,
            "file_size": size,
            "video_hash": video_hash,
            "caption": caption,
            "hashtags": hashtags,
            "mentions": mentions,
            "assigned_groups": self._normalize_groups(assigned_groups),
        }
        if status is not None:
            values["status"] = status
        try:
            async with self._transaction() as session:
                result = await session.execute(
                    select(TikTokVideo)
                    .where(TikTokVideo.file_path == normalized_path)
                    .limit(1)
                )
                row = result.scalar_one_or_none()
                if row is None:
                    row = TikTokVideo(**values)
                    session.add(row)
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
                await session.flush()
                await session.refresh(row)
                session.expunge(row)
                return row
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"upsert_imported failed: {exc}") from exc

    async def bulk_update_metadata(
        self,
        video_ids: list[int],
        *,
        caption: str | None = None,
        hashtags: str | None = None,
        mentions: str | None = None,
        assigned_groups: list[str] | None = None,
        status: object | None = None,
    ) -> int:
        """Update editable metadata for multiple imported videos."""
        if not video_ids:
            return 0
        try:
            async with self._transaction() as session:
                result = await session.execute(
                    select(TikTokVideo).where(TikTokVideo.id.in_(video_ids))
                )
                rows = list(result.scalars().all())
                for row in rows:
                    if caption is not None:
                        row.caption = caption
                    if hashtags is not None:
                        row.hashtags = hashtags
                    if mentions is not None:
                        row.mentions = mentions
                    if assigned_groups is not None:
                        row.assigned_groups = self._normalize_groups(assigned_groups)
                    if status is not None:
                        row.status = status
                return len(rows)
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"bulk_update_metadata failed: {exc}") from exc

    @staticmethod
    def _normalize_groups(groups: list[str] | None) -> list[str]:
        """Return clean, unique group names preserving input order."""
        output: list[str] = []
        seen: set[str] = set()
        for value in groups or []:
            group = str(value).strip()
            if not group or group.casefold() in seen:
                continue
            seen.add(group.casefold())
            output.append(group)
        return output

class TikTokScheduledPostRepository(BaseRepository[TikTokScheduledPost]):
    """Repository for TikTok scheduled posts."""

    model = TikTokScheduledPost

    async def due(self, now: datetime) -> list[TikTokScheduledPost]:
        """Return scheduled posts ready to enqueue/upload."""
        try:
            stmt = select(TikTokScheduledPost).where(
                (TikTokScheduledPost.status == TikTokUploadStatus.SCHEDULED)
                & (TikTokScheduledPost.scheduled_time <= now)
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"TikTok due scheduled query failed: {exc}") from exc


class TikTokUploadHistoryRepository(BaseRepository[TikTokUploadHistory]):
    """Repository for TikTok upload history."""

    model = TikTokUploadHistory

    async def list_for_account(self, account_id: int) -> list[TikTokUploadHistory]:
        """List upload history for a single account, newest first."""
        return await self.list(
            filters={"account_id": account_id},
            order_by="upload_time",
            descending=True,
        )

    async def count_success(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> int:
        """Count successful TikTok uploads in an optional time window."""
        try:
            stmt = select(func.count()).select_from(TikTokUploadHistory).where(
                TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS
            )
            stmt = self._apply_upload_time_filter(
                stmt, created_from=created_from, created_to=created_to
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_success failed: {exc}") from exc

    async def count_attempts(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> int:
        """Count all TikTok upload attempts in an optional time window."""
        try:
            stmt = select(func.count()).select_from(TikTokUploadHistory)
            stmt = self._apply_upload_time_filter(
                stmt, created_from=created_from, created_to=created_to
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one())
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_attempts failed: {exc}") from exc

    async def count_by_account(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> list[tuple[int, str, str, int, int, int, datetime | None]]:
        """Count TikTok upload attempts grouped by account/channel."""
        try:
            success_count = func.sum(
                case((TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS, 1), else_=0)
            )
            failed_count = func.sum(
                case((TikTokUploadHistory.status == TikTokUploadStatus.FAILED, 1), else_=0)
            )
            stmt = (
                select(
                    TikTokAccount.id,
                    TikTokAccount.username,
                    TikTokAccount.display_name,
                    success_count,
                    failed_count,
                    func.count(TikTokUploadHistory.id),
                    func.max(TikTokUploadHistory.upload_time),
                )
                .select_from(TikTokUploadHistory)
                .join(TikTokAccount, TikTokUploadHistory.account_id == TikTokAccount.id)
                .group_by(TikTokAccount.id, TikTokAccount.username, TikTokAccount.display_name)
                .order_by(success_count.desc(), func.count(TikTokUploadHistory.id).desc())
            )
            stmt = self._apply_upload_time_filter(
                stmt, created_from=created_from, created_to=created_to
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return [
                    (
                        int(account_id),
                        str(username or ""),
                        str(display_name or username or ""),
                        int(success or 0),
                        int(failed or 0),
                        int(total or 0),
                        latest,
                    )
                    for account_id, username, display_name, success, failed, total, latest
                    in result.all()
                ]
        except SQLAlchemyError as exc:
            raise RepositoryError(f"count_by_account failed: {exc}") from exc

    async def latest_success_time(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> datetime | None:
        """Return the latest successful TikTok upload time in a time window."""
        try:
            stmt = (
                select(TikTokUploadHistory.upload_time)
                .where(TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS)
                .order_by(TikTokUploadHistory.upload_time.desc())
                .limit(1)
            )
            stmt = self._apply_upload_time_filter(
                stmt, created_from=created_from, created_to=created_to
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return result.scalar_one_or_none()
        except SQLAlchemyError as exc:
            raise RepositoryError(f"latest_success_time failed: {exc}") from exc

    async def has_successful_hash(self, video_hash: str) -> bool:
        """Return whether a video hash has already uploaded successfully."""
        try:
            stmt = (
                select(func.count())
                .select_from(TikTokUploadHistory)
                .where(
                    (TikTokUploadHistory.video_hash == video_hash)
                    & (TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS)
                )
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one()) > 0
        except SQLAlchemyError as exc:
            raise RepositoryError(f"has_successful_hash failed: {exc}") from exc

    async def has_successful_hash_for_account(
        self,
        account_id: int,
        video_hash: str,
    ) -> bool:
        """Return whether an account has already uploaded a video hash."""
        try:
            stmt = (
                select(func.count())
                .select_from(TikTokUploadHistory)
                .where(
                    (TikTokUploadHistory.account_id == account_id)
                    & (TikTokUploadHistory.video_hash == video_hash)
                    & (TikTokUploadHistory.status == TikTokUploadStatus.SUCCESS)
                )
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                return int(result.scalar_one()) > 0
        except SQLAlchemyError as exc:
            raise RepositoryError(
                f"has_successful_hash_for_account failed: {exc}"
            ) from exc

    async def report_summary(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> dict[str, int]:
        """Return aggregate TikTok upload counts for reports/export headers."""
        try:
            stmt = (
                select(
                    TikTokUploadHistory.account_id,
                    TikTokUploadHistory.status,
                    TikTokUploadHistory.error_message,
                    TikTokAccount.status,
                    TikTokAccount.last_error,
                )
                .select_from(TikTokUploadHistory)
                .outerjoin(TikTokAccount, TikTokUploadHistory.account_id == TikTokAccount.id)
            )
            stmt = self._apply_upload_time_filter(
                stmt,
                created_from=created_from,
                created_to=created_to,
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.all()

            success_accounts: set[int] = set()
            error_accounts: set[int] = set()
            checkpoint_accounts: set[int] = set()
            total_success = 0
            total_failed = 0
            total_blocked = 0
            total_dry_run = 0

            for account_id, upload_status, error, account_status, last_error in rows:
                if upload_status == TikTokUploadStatus.SUCCESS:
                    total_success += 1
                    success_accounts.add(int(account_id))
                if upload_status == TikTokUploadStatus.FAILED:
                    total_failed += 1
                    error_accounts.add(int(account_id))
                if upload_status == TikTokUploadStatus.BLOCKED:
                    total_blocked += 1
                    error_accounts.add(int(account_id))
                if upload_status == TikTokUploadStatus.DRY_RUN:
                    total_dry_run += 1
                if account_status in {
                    TikTokAccountStatus.EXPIRED,
                    TikTokAccountStatus.INVALID,
                }:
                    error_accounts.add(int(account_id))
                error_text = f"{error or ''} {last_error or ''}".casefold()
                if "checkpoint" in error_text:
                    checkpoint_accounts.add(int(account_id))

            return {
                "total_attempts": len(rows),
                "total_success": total_success,
                "total_failed": total_failed,
                "total_blocked": total_blocked,
                "total_dry_run": total_dry_run,
                "successful_accounts": len(success_accounts),
                "error_accounts": len(error_accounts),
                "checkpoint_accounts": len(checkpoint_accounts),
            }
        except SQLAlchemyError as exc:
            raise RepositoryError(f"report_summary failed: {exc}") from exc

    @staticmethod
    def _apply_upload_time_filter(
        stmt: object,
        *,
        created_from: datetime | None,
        created_to: datetime | None,
    ) -> object:
        """Apply Dashboard time filters to TikTok upload history queries."""
        if created_from is not None:
            stmt = stmt.where(TikTokUploadHistory.upload_time >= created_from)
        if created_to is not None:
            stmt = stmt.where(TikTokUploadHistory.upload_time <= created_to)
        return stmt


class TikTokUploadQueueRepository(BaseRepository[TikTokUploadQueue]):
    """Repository for TikTok upload queue items."""

    model = TikTokUploadQueue

    async def next_pending(self) -> TikTokUploadQueue | None:
        """Return the highest-priority pending queue item."""
        try:
            stmt = (
                select(TikTokUploadQueue)
                .where(
                    TikTokUploadQueue.status.in_(
                        [TikTokUploadStatus.PENDING, TikTokUploadStatus.RETRYING]
                    )
                )
                .order_by(TikTokUploadQueue.priority.asc(), TikTokUploadQueue.id.asc())
                .limit(1)
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                row = result.scalar_one_or_none()
                if row is not None:
                    session.expunge(row)
                return row
        except SQLAlchemyError as exc:
            raise RepositoryError(f"TikTok queue lookup failed: {exc}") from exc

    async def list_open(self) -> list[TikTokUploadQueue]:
        """List pending, scheduled, uploading, or failed queue items."""
        try:
            stmt = (
                select(TikTokUploadQueue)
                .where(
                    or_(
                        TikTokUploadQueue.status == TikTokUploadStatus.PENDING,
                        TikTokUploadQueue.status == TikTokUploadStatus.RETRYING,
                        TikTokUploadQueue.status == TikTokUploadStatus.SCHEDULED,
                        TikTokUploadQueue.status == TikTokUploadStatus.UPLOADING,
                        TikTokUploadQueue.status == TikTokUploadStatus.BLOCKED,
                        TikTokUploadQueue.status == TikTokUploadStatus.FAILED,
                    )
                )
                .order_by(TikTokUploadQueue.priority.asc(), TikTokUploadQueue.id.asc())
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"TikTok queue list failed: {exc}") from exc


    async def list_by_video_hash(self, video_hash: str) -> list[TikTokUploadQueue]:
        """List queue rows sharing a video content hash."""
        try:
            stmt = (
                select(TikTokUploadQueue)
                .where(TikTokUploadQueue.video_hash == video_hash)
                .order_by(TikTokUploadQueue.id.asc())
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"TikTok queue hash list failed: {exc}") from exc

class LogRepository(BaseRepository[LogEntry]):
    """Repository for :class:`LogEntry` rows."""

    model = LogEntry

    async def recent(self, *, limit: int = 200) -> list[LogEntry]:
        """Return the most recent log entries.

        Ordered by the monotonic primary key descending so the result is
        deterministic even when several entries share the same ``created_at``
        second (SQLite stores ``CURRENT_TIMESTAMP`` at one-second granularity).

        Args:
            limit: Maximum number of rows.

        Returns:
            The newest log entries first.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = select(LogEntry).order_by(LogEntry.id.desc()).limit(limit)
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"recent failed: {exc}") from exc

    async def list_by_level(self, level: str, *, limit: int = 200) -> list[LogEntry]:
        """List log entries with a given level, newest first.

        Args:
            level: Log level name (e.g. ``"WARNING"``).
            limit: Maximum number of rows.

        Returns:
            Matching log entries ordered by primary key descending.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            stmt = (
                select(LogEntry)
                .where(LogEntry.level == level)
                .order_by(LogEntry.id.desc())
                .limit(limit)
            )
            async with self._session() as session:
                result = await session.execute(stmt)
                rows = result.scalars().all()
                for row in rows:
                    session.expunge(row)
                return list(rows)
        except SQLAlchemyError as exc:
            raise RepositoryError(f"list_by_level failed: {exc}") from exc


class SettingRepository(BaseRepository[Setting]):
    """Repository for :class:`Setting` rows.

    The ``settings`` table is keyed by a string ``key`` primary key rather than
    an integer ``id``, so this repository exposes key-based domain queries in
    addition to the generic CRUD inherited from :class:`BaseRepository`.
    """

    model = Setting

    async def get_by_key(self, key: str) -> Setting | None:
        """Fetch a setting by its string key.

        Args:
            key: The setting key (primary key).

        Returns:
            The setting row, or None if absent.

        Raises:
            RepositoryError: If the query fails.
        """
        try:
            async with self._session() as session:
                row = await session.get(Setting, key)
                if row is not None:
                    session.expunge(row)
                return row
        except SQLAlchemyError as exc:
            raise RepositoryError(f"get_by_key failed: {exc}") from exc

    async def upsert(self, key: str, value: str, *, type_tag: str = "str") -> Setting:
        """Insert or update a setting by key and return the stored row.

        Args:
            key: The setting key (primary key).
            value: The serialized value to store.
            type_tag: Type tag describing how to deserialize ``value``.

        Returns:
            The persisted setting row.

        Raises:
            RepositoryError: If the write fails.
        """
        try:
            async with self._transaction() as session:
                row = await session.get(Setting, key)
                if row is None:
                    row = Setting(key=key, value=value, type=type_tag)
                    session.add(row)
                else:
                    row.value = value
                    row.type = type_tag
                await session.flush()
                await session.refresh(row)
                session.expunge(row)
                return row
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"upsert failed for key '{key}': {exc}") from exc

    async def delete_by_key(self, key: str) -> bool:
        """Delete a setting by its string key.

        Args:
            key: The setting key (primary key).

        Returns:
            True if a row was deleted, False if it did not exist.

        Raises:
            RepositoryError: If the delete fails.
        """
        try:
            async with self._transaction() as session:
                row = await session.get(Setting, key)
                if row is None:
                    return False
                await session.delete(row)
                return True
        except (SQLAlchemyError, DatabaseError) as exc:
            raise RepositoryError(f"delete_by_key failed for key '{key}': {exc}") from exc
