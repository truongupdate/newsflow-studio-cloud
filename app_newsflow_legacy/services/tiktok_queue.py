"""TikTok upload queue orchestration."""

from __future__ import annotations

import hashlib
import random
import shutil
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import (
    TikTokAccountStatus,
    TikTokUploadStatus,
    TikTokVideoStatus,
)
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.tiktok_auth import TikTokSession
from app_newsflow_legacy.services.tiktok_service import (
    DEFAULT_GPM_API_URL,
    TIKTOK_BROWSER_MODE_CHROME,
    TIKTOK_BROWSER_MODE_GPM,
    TikTokService,
    TikTokUploadOptions,
    TikTokUploadRequest,
)

logger = get_logger(__name__)


class TikTokQueueRepositoryProtocol(Protocol):
    async def create(self, **fields: Any) -> Any: ...
    async def get(self, id_: int) -> Any | None: ...
    async def update(self, id_: int, **fields: Any) -> Any | None: ...
    async def next_pending(self) -> Any | None: ...
    async def list_open(self) -> list[Any]: ...
    async def list_by_video_hash(self, video_hash: str) -> list[Any]: ...


class TikTokAccountRepositoryProtocol(Protocol):
    async def get(self, id_: int) -> Any | None: ...
    async def update(self, id_: int, **fields: Any) -> Any | None: ...

    async def count_posts_today(
        self,
        account_id: int,
        start: datetime,
        end: datetime,
    ) -> int: ...


class TikTokHistoryRepositoryProtocol(Protocol):
    async def create(self, **fields: Any) -> Any: ...
    async def has_successful_hash(self, video_hash: str) -> bool: ...

    async def has_successful_hash_for_account(
        self,
        account_id: int,
        video_hash: str,
    ) -> bool: ...

class TikTokVideoRepositoryProtocol(Protocol):
    async def update(self, id_: int, **fields: Any) -> Any | None: ...


class TikTokQueueService:
    """Sequential TikTok upload queue processor."""

    def __init__(
        self,
        *,
        queue_repo: TikTokQueueRepositoryProtocol,
        account_repo: TikTokAccountRepositoryProtocol,
        history_repo: TikTokHistoryRepositoryProtocol,
        tiktok_service: TikTokService,
        video_repo: TikTokVideoRepositoryProtocol | None = None,
    ) -> None:
        self._queue = queue_repo
        self._accounts = account_repo
        self._history = history_repo
        self._tiktok = tiktok_service
        self._videos = video_repo
        self._browser_mode = TIKTOK_BROWSER_MODE_CHROME
        self._gpm_api_url = DEFAULT_GPM_API_URL

    def set_upload_browser_mode(self, mode: str, *, gpm_api_url: str | None = None) -> None:
        """Set the runtime browser mode used for future upload requests."""
        normalized = str(mode or TIKTOK_BROWSER_MODE_CHROME).strip().lower()
        self._browser_mode = (
            TIKTOK_BROWSER_MODE_GPM
            if normalized == TIKTOK_BROWSER_MODE_GPM
            else TIKTOK_BROWSER_MODE_CHROME
        )
        if gpm_api_url is not None:
            self._gpm_api_url = str(gpm_api_url).strip() or DEFAULT_GPM_API_URL

    async def enqueue(
        self,
        *,
        account_id: int,
        video_path: str,
        caption: str = "",
        hashtags: str | None = None,
        mentions: str | None = None,
        priority: int = 100,
        comments_enabled: bool = True,
        duet_enabled: bool = True,
        stitch_enabled: bool = True,
        group_name: str | None = None,
        video_id: int | None = None,
        video_hash: str | None = None,
        scheduled_time: datetime | None = None,
        batch_id: str | None = None,
        distribution_mode: str | None = None,
        delete_after_success: bool = False,
        move_to_uploaded: bool = False,
        uploaded_dir: str | None = None,
        max_retries: int = 3,
        prevent_duplicates: bool = False,
        reserved_posts_for_account: int = 0,
        article_title: str = "",
    ) -> Any | None:
        """Add a video to the TikTok upload queue."""
        if not str(caption).strip() and str(article_title).strip():
            caption = str(article_title).strip()[:2200]
        resolved_hash = video_hash or self._safe_video_hash(video_path)
        if (
            prevent_duplicates
            and resolved_hash
            and await self._has_successful_hash_for_account(account_id, resolved_hash)
        ):
            logger.info(
                "Skipping duplicate TikTok video hash %s for account %s",
                resolved_hash,
                account_id,
            )
            return None

        if not await self.account_can_enqueue(
            account_id,
            reserved_posts=reserved_posts_for_account,
        ):
            logger.info("Skipping TikTok account %s because it is not eligible", account_id)
            return None

        row = await self._queue.create(
            account_id=account_id,
            video_id=video_id,
            video_path=video_path,
            group_name=group_name,
            video_hash=resolved_hash,
            scheduled_time=scheduled_time,
            batch_id=batch_id,
            distribution_mode=distribution_mode,
            caption=caption,
            hashtags=hashtags,
            mentions=mentions,
            priority=priority,
            status=TikTokUploadStatus.PENDING,
            comments_enabled=comments_enabled,
            duet_enabled=duet_enabled,
            stitch_enabled=stitch_enabled,
            delete_after_success=delete_after_success,
            move_to_uploaded=move_to_uploaded,
            uploaded_dir=uploaded_dir,
            retry_count=0,
            max_retries=max(0, int(max_retries)),
            error_message=None,
        )
        await self._update_video_status(
            video_id,
            status=TikTokVideoStatus.QUEUED,
            last_error=None,
        )
        return row

    async def enqueue_bulk(
        self,
        *,
        account_ids: Sequence[int],
        video_paths: Sequence[str],
        caption: str = "",
        hashtags: str | None = None,
        mentions: str | None = None,
        priority: int = 100,
        comments_enabled: bool = True,
        duet_enabled: bool = True,
        stitch_enabled: bool = True,
        group_name: str | None = None,
        distribution_mode: str = "round_robin",
        custom_assignments: Mapping[str, Sequence[int]] | None = None,
        folder_assignments: Mapping[int | str, str] | None = None,
        captions_by_path: Mapping[str, str | None] | None = None,
        hashtags_by_path: Mapping[str, str | None] | None = None,
        mentions_by_path: Mapping[str, str | None] | None = None,
        video_ids_by_path: Mapping[str, int | None] | None = None,
        article_titles_by_path: Mapping[str, str | None] | None = None,
        assigned_groups_by_path: Mapping[str, Sequence[str]] | None = None,
        account_groups_by_id: Mapping[int, str | None] | None = None,
        scheduled_time: datetime | None = None,
        batch_id: str | None = None,
        delete_after_success: bool = False,
        move_to_uploaded: bool = False,
        uploaded_dir: str | None = None,
        prevent_duplicates: bool = False,
        max_retries: int = 3,
    ) -> list[Any]:
        """Create many queue jobs from selected accounts and videos."""
        pairs = self.build_bulk_jobs(
            account_ids=account_ids,
            video_paths=video_paths,
            distribution_mode=distribution_mode,
            custom_assignments=custom_assignments,
            folder_assignments=folder_assignments,
        )
        all_paths = list(
            dict.fromkeys([str(path) for path in video_paths] + [path for _, path in pairs])
        )
        hashes = {path: self._safe_video_hash(path) for path in all_paths}

        rows: list[Any] = []
        reserved_by_account: dict[int, int] = {}
        for account_id, video_path in pairs:
            video_hash = hashes.get(video_path)
            if not self._video_allowed_for_account(
                account_id=account_id,
                video_path=video_path,
                assigned_groups_by_path=assigned_groups_by_path,
                account_groups_by_id=account_groups_by_id,
            ):
                continue
            if (
                prevent_duplicates
                and video_hash
                and await self._has_successful_hash_for_account(account_id, video_hash)
            ):
                logger.info(
                    "Skipping duplicate TikTok video path %s for account %s",
                    video_path,
                    account_id,
                )
                continue
            row = await self.enqueue(
                account_id=account_id,
                video_path=video_path,
                caption=self._metadata_for_path(
                    captions_by_path,
                    video_path,
                    caption,
                ) or "",
                hashtags=self._metadata_for_path(
                    hashtags_by_path,
                    video_path,
                    hashtags,
                ),
                mentions=self._metadata_for_path(
                    mentions_by_path,
                    video_path,
                    mentions,
                ),
                priority=priority,
                comments_enabled=comments_enabled,
                duet_enabled=duet_enabled,
                stitch_enabled=stitch_enabled,
                group_name=group_name,
                video_id=self._int_metadata_for_path(video_ids_by_path, video_path),
                video_hash=video_hash,
                scheduled_time=scheduled_time,
                batch_id=batch_id,
                distribution_mode=distribution_mode,
                delete_after_success=delete_after_success,
                move_to_uploaded=move_to_uploaded,
                uploaded_dir=uploaded_dir,
                max_retries=max_retries,
                prevent_duplicates=False,
                reserved_posts_for_account=reserved_by_account.get(account_id, 0),
                article_title=self._metadata_for_path(
                    article_titles_by_path,
                    video_path,
                    "",
                ) or "",
            )
            if row is not None:
                rows.append(row)
                reserved_by_account[account_id] = reserved_by_account.get(account_id, 0) + 1
        return rows

    async def process_next(self, *, dry_run: bool = False) -> Any | None:
        """Upload the next pending item, recording history."""
        runnable = await self.list_runnable_items()
        if not runnable:
            return None
        return await self.process_item(runnable[0], dry_run=dry_run)

    async def process_item(self, item: Any, *, dry_run: bool = False) -> Any | None:
        """Upload a specific pending item, recording history and retry state."""
        item_id = int(item.id)
        video_hash = self._item_video_hash(item)
        account = await self._accounts.get(int(item.account_id))
        if account is None:
            return await self._mark_item_failed(
                item,
                message="TikTok account not found.",
                video_hash=video_hash,
            )
        block_reason = await self._account_enqueue_block_reason(int(item.account_id))
        if block_reason is not None:
            return await self._mark_item_blocked(
                item,
                message=block_reason,
                video_hash=video_hash,
            )
        duplicate_reason = await self.duplicate_upload_block_reason(
            int(item.account_id),
            video_hash,
        )
        if duplicate_reason is not None:
            return await self._mark_item_blocked(
                item,
                message=duplicate_reason,
                video_hash=video_hash,
            )

        if dry_run:
            try:
                self._tiktok.validate_upload_request(
                    self._request_from_item(item, account)
                )
            except Exception as exc:
                return await self._mark_item_failed(
                    item,
                    message=str(exc),
                    video_hash=video_hash,
                )
            return await self._mark_item_dry_run(
                item,
                video_hash=video_hash,
            )

        started_at = datetime.now(UTC)
        await self._queue.update(
            item_id,
            status=TikTokUploadStatus.UPLOADING,
            started_at=started_at,
        )
        await self._update_video_status(
            getattr(item, "video_id", None),
            status=TikTokVideoStatus.UPLOADING,
            last_error=None,
        )
        try:
            request = self._request_from_item(item, account)
            result = await self._tiktok.upload_video(request)
            await self._history.create(
                account_id=item.account_id,
                queue_id=item_id,
                video_id=getattr(item, "video_id", None),
                video_path=item.video_path,
                group_name=getattr(item, "group_name", None),
                video_hash=video_hash,
                batch_id=getattr(item, "batch_id", None),
                distribution_mode=getattr(item, "distribution_mode", None),
                caption=getattr(item, "caption", "") or "",
                upload_time=datetime.now(UTC),
                status=TikTokUploadStatus.SUCCESS,
                post_url=result.post_url,
                error_message=None,
            )
            finished_at = datetime.now(UTC)
            await self._accounts.update(
                int(item.account_id),
                last_post_at=finished_at,
                total_posts=int(getattr(account, "total_posts", 0) or 0) + 1,
                last_error=None,
            )
            row = await self._queue.update(
                item_id,
                status=TikTokUploadStatus.SUCCESS,
                error_message=None,
                finished_at=finished_at,
                post_url=result.post_url,
            )
            post_action = await self._handle_success_post_actions(row or item, video_hash)
            await self._update_video_status(
                getattr(item, "video_id", None),
                status=TikTokVideoStatus.UPLOADED,
                last_error=None,
                **post_action,
            )
            return row
        except Exception as exc:
            return await self._mark_item_failed(
                item,
                message=str(exc),
                video_hash=video_hash,
            )

    async def _mark_item_failed(
        self,
        item: Any,
        *,
        message: str,
        video_hash: str | None,
    ) -> Any | None:
        item_id = int(item.id)
        logger.warning("TikTok queue item %s failed: %s", item_id, message)
        await self._history.create(
            account_id=item.account_id,
            queue_id=item_id,
            video_id=getattr(item, "video_id", None),
            video_path=item.video_path,
            group_name=getattr(item, "group_name", None),
            video_hash=video_hash,
            batch_id=getattr(item, "batch_id", None),
            distribution_mode=getattr(item, "distribution_mode", None),
            caption=getattr(item, "caption", "") or "",
            upload_time=datetime.now(UTC),
            status=TikTokUploadStatus.FAILED,
            post_url=None,
            error_message=message,
        )
        await self._accounts.update(int(item.account_id), last_error=message)
        retry_count = int(getattr(item, "retry_count", 0) or 0) + 1
        max_retries = max(1, int(getattr(item, "max_retries", 1) or 1))
        next_status = (
            TikTokUploadStatus.RETRYING
            if retry_count < max_retries
            else TikTokUploadStatus.FAILED
        )
        await self._update_video_status(
            getattr(item, "video_id", None),
            status=(
                TikTokVideoStatus.QUEUED
                if next_status is TikTokUploadStatus.RETRYING
                else TikTokVideoStatus.FAILED
            ),
            last_error=message,
        )
        return await self._queue.update(
            item_id,
            status=next_status,
            retry_count=retry_count,
            error_message=message,
            finished_at=datetime.now(UTC),
        )

    async def _mark_item_blocked(
        self,
        item: Any,
        *,
        message: str,
        video_hash: str | None,
    ) -> Any | None:
        """Record an operator-visible skip without spending retry budget."""
        item_id = int(item.id)
        logger.info("TikTok queue item %s blocked: %s", item_id, message)
        await self._history.create(
            account_id=item.account_id,
            queue_id=item_id,
            video_id=getattr(item, "video_id", None),
            video_path=item.video_path,
            group_name=getattr(item, "group_name", None),
            video_hash=video_hash,
            batch_id=getattr(item, "batch_id", None),
            distribution_mode=getattr(item, "distribution_mode", None),
            caption=getattr(item, "caption", "") or "",
            upload_time=datetime.now(UTC),
            status=TikTokUploadStatus.BLOCKED,
            post_url=None,
            error_message=message,
        )
        await self._accounts.update(int(item.account_id), last_error=message)
        await self._update_video_status(
            getattr(item, "video_id", None),
            status=TikTokVideoStatus.QUEUED,
            last_error=message,
        )
        return await self._queue.update(
            item_id,
            status=TikTokUploadStatus.BLOCKED,
            error_message=message,
            finished_at=datetime.now(UTC),
        )

    async def _mark_item_dry_run(
        self,
        item: Any,
        *,
        video_hash: str | None,
    ) -> Any | None:
        """Record a no-network validation pass for a queue item."""
        item_id = int(item.id)
        now = datetime.now(UTC)
        message = "Dry run: uploader not called."
        await self._history.create(
            account_id=item.account_id,
            queue_id=item_id,
            video_id=getattr(item, "video_id", None),
            video_path=item.video_path,
            group_name=getattr(item, "group_name", None),
            video_hash=video_hash,
            batch_id=getattr(item, "batch_id", None),
            distribution_mode=getattr(item, "distribution_mode", None),
            caption=getattr(item, "caption", "") or "",
            upload_time=now,
            status=TikTokUploadStatus.DRY_RUN,
            post_url=None,
            error_message=message,
        )
        await self._update_video_status(
            getattr(item, "video_id", None),
            status=TikTokVideoStatus.QUEUED,
            last_error=message,
        )
        return await self._queue.update(
            item_id,
            status=TikTokUploadStatus.DRY_RUN,
            error_message=message,
            started_at=now,
            finished_at=now,
            post_url=None,
        )

    async def process_all(
        self,
        *,
        max_jobs: int | None = None,
        dry_run: bool = False,
    ) -> list[Any]:
        """Process pending queue items until no pending jobs remain."""
        rows: list[Any] = []
        processed = 0
        while max_jobs is None or processed < max_jobs:
            row = await self.process_next(dry_run=dry_run)
            if row is None:
                break
            rows.append(row)
            processed += 1
        return rows

    async def retry_failed(self, queue_id: int) -> Any | None:
        """Move a failed queue item back to pending for another upload attempt."""
        return await self._queue.update(
            queue_id,
            status=TikTokUploadStatus.PENDING,
            error_message=None,
        )

    async def cancel(self, queue_id: int) -> Any | None:
        """Cancel a queued TikTok upload item."""
        return await self._queue.update(queue_id, status=TikTokUploadStatus.CANCELLED)

    @staticmethod
    def build_bulk_jobs(
        *,
        account_ids: Sequence[int],
        video_paths: Sequence[str],
        distribution_mode: str = "round_robin",
        custom_assignments: Mapping[str, Sequence[int]] | None = None,
        folder_assignments: Mapping[int | str, str] | None = None,
    ) -> list[tuple[int, str]]:
        """Return account/video pairs for a bulk distribution mode."""
        accounts = [int(account_id) for account_id in account_ids]
        videos = [str(path) for path in video_paths]
        if not accounts:
            return []

        mode = distribution_mode.strip().lower()
        if mode == "folder_per_account":
            return TikTokQueueService._folder_bulk_jobs(
                accounts=accounts,
                folder_assignments=folder_assignments,
            )
        if not videos:
            return []
        if mode == "all_accounts":
            return [(account_id, video_path) for video_path in videos for account_id in accounts]
        if mode == "random":
            return [(account_id, random.choice(videos)) for account_id in accounts]
        if mode == "custom":
            return TikTokQueueService._custom_bulk_jobs(
                accounts=accounts,
                videos=videos,
                custom_assignments=custom_assignments,
            )
        if mode == "one_video_one_account":
            return list(zip(accounts, videos, strict=False))
        if mode == "round_robin":
            return [
                (accounts[index % len(accounts)], video_path)
                for index, video_path in enumerate(videos)
            ]
        raise ValueError(f"Unsupported TikTok distribution mode: {distribution_mode}")

    async def account_can_enqueue(
        self,
        account_id: int,
        *,
        reserved_posts: int = 0,
    ) -> bool:
        """Return whether an account can receive another queued upload now."""
        return (
            await self._account_enqueue_block_reason(
                account_id,
                reserved_posts=reserved_posts,
            )
            is None
        )

    async def account_enqueue_block_reason(
        self,
        account_id: int,
        *,
        reserved_posts: int = 0,
    ) -> str | None:
        """Return an operator-facing reason when an account cannot enqueue."""
        return await self._account_enqueue_block_reason(
            account_id,
            reserved_posts=reserved_posts,
        )

    async def duplicate_upload_block_reason(
        self,
        account_id: int,
        video_hash: str | None,
    ) -> str | None:
        """Return a reason when this account already posted a video hash."""
        normalized_hash = str(video_hash or "").strip()
        if not normalized_hash:
            return None
        if await self._has_successful_hash_for_account(account_id, normalized_hash):
            return "TikTok account already uploaded this video hash."
        return None

    async def _account_enqueue_block_reason(
        self,
        account_id: int,
        *,
        reserved_posts: int = 0,
    ) -> str | None:
        """Return a clear reason when an account cannot receive/run a job."""
        account = await self._accounts.get(account_id)
        if account is None:
            return None
        if getattr(account, "is_enabled", True) is False:
            return "TikTok account is disabled."
        status = getattr(account, "status", None)
        status_value = self._enum_value(status)
        if status_value == TikTokAccountStatus.EXPIRED.value:
            return "TikTok account session is expired."
        if status_value == TikTokAccountStatus.INVALID.value:
            return "TikTok account session is invalid."
        limit = int(getattr(account, "daily_post_limit", 0) or 0)
        if limit <= 0:
            return None
        start, end = self._local_day_window()
        posts_today = await self._count_posts_today(account_id, start, end)
        if posts_today + max(0, int(reserved_posts)) >= limit:
            return "TikTok account daily quota reached."
        return None

    async def get_account(self, account_id: int) -> Any | None:
        """Return the account row used by queue/runner orchestration."""
        return await self._accounts.get(account_id)

    async def list_runnable_items(self, now: datetime | None = None) -> list[Any]:
        """Return pending queue items whose scheduled time is due."""
        reference = now or datetime.now(UTC)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        items = await self._queue.list_open()
        runnable: list[Any] = []
        for item in items:
            status_value = self._enum_value(getattr(item, "status", None))
            if status_value not in {
                TikTokUploadStatus.PENDING.value,
                TikTokUploadStatus.RETRYING.value,
            }:
                continue
            scheduled_time = getattr(item, "scheduled_time", None)
            if scheduled_time is not None:
                if scheduled_time.tzinfo is None:
                    scheduled_time = scheduled_time.replace(tzinfo=UTC)
                if scheduled_time.astimezone(UTC) > reference.astimezone(UTC):
                    continue
            runnable.append(item)
        return runnable

    @staticmethod
    def compute_video_hash(path: str | Path) -> str:
        """Compute a stable SHA-256 hash for duplicate upload detection."""
        digest = hashlib.sha256()
        with Path(path).open("rb") as file_obj:
            for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _custom_bulk_jobs(
        *,
        accounts: Sequence[int],
        videos: Sequence[str],
        custom_assignments: Mapping[str, Sequence[int]] | None,
    ) -> list[tuple[int, str]]:
        if not custom_assignments:
            return []
        account_set = set(accounts)
        video_set = set(videos)
        pairs: list[tuple[int, str]] = []
        for video_path, assigned_accounts in custom_assignments.items():
            normalized_path = str(video_path)
            if normalized_path not in video_set:
                continue
            for account_id in assigned_accounts:
                normalized_account_id = int(account_id)
                if normalized_account_id in account_set:
                    pairs.append((normalized_account_id, normalized_path))
        return pairs

    @staticmethod
    def _folder_bulk_jobs(
        *,
        accounts: Sequence[int],
        folder_assignments: Mapping[int | str, str] | None,
    ) -> list[tuple[int, str]]:
        if not folder_assignments:
            return []
        suffixes = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
        pairs: list[tuple[int, str]] = []
        for account_id in accounts:
            folder_value = folder_assignments.get(account_id)
            if folder_value is None:
                folder_value = folder_assignments.get(str(account_id))
            if not folder_value:
                continue
            folder = Path(str(folder_value))
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir(), key=lambda item: item.name.lower()):
                if path.is_file() and path.suffix.lower() in suffixes:
                    pairs.append((account_id, str(path)))
        return pairs

    async def _has_successful_hash_for_account(
        self,
        account_id: int,
        video_hash: str,
    ) -> bool:
        checker = getattr(self._history, "has_successful_hash_for_account", None)
        if checker is not None:
            return bool(await checker(account_id, video_hash))
        return bool(await self._history.has_successful_hash(video_hash))

    async def _count_posts_today(
        self,
        account_id: int,
        start: datetime,
        end: datetime,
    ) -> int:
        counter = getattr(self._accounts, "count_posts_today", None)
        if counter is None:
            account = await self._accounts.get(account_id)
            return int(getattr(account, "posts_today", 0) or 0) if account else 0
        return int(await counter(account_id, start, end))

    @staticmethod
    def _local_day_window() -> tuple[datetime, datetime]:
        now = datetime.now().astimezone()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)

    @staticmethod
    def _video_allowed_for_account(
        *,
        account_id: int,
        video_path: str,
        assigned_groups_by_path: Mapping[str, Sequence[str]] | None,
        account_groups_by_id: Mapping[int, str | None] | None,
    ) -> bool:
        if not assigned_groups_by_path:
            return True
        groups = assigned_groups_by_path.get(video_path) or []
        clean_groups = {
            str(group).strip().casefold()
            for group in groups
            if str(group).strip()
        }
        if not clean_groups or not account_groups_by_id:
            return True
        account_group = str(account_groups_by_id.get(account_id) or "").strip()
        return account_group.casefold() in clean_groups

    async def _handle_success_post_actions(
        self,
        item: Any,
        video_hash: str | None,
    ) -> dict[str, object]:
        if bool(getattr(item, "delete_after_success", False)):
            deleted = await self._delete_video_after_success_if_ready(item, video_hash)
            return {"deleted_at": datetime.now(UTC)} if deleted else {}
        if bool(getattr(item, "move_to_uploaded", False)):
            moved_path = await self._move_video_after_success_if_ready(item, video_hash)
            if moved_path is not None:
                return {
                    "uploaded_path": str(moved_path),
                    "moved_to_uploaded_at": datetime.now(UTC),
                }
        return {}

    async def _delete_video_after_success_if_ready(
        self,
        item: Any,
        video_hash: str | None,
    ) -> bool:
        if not bool(getattr(item, "delete_after_success", False)) or not video_hash:
            return False
        video_path = Path(str(getattr(item, "video_path", "")))
        if not video_path.exists():
            return False
        related = await self._queue.list_by_video_hash(video_hash)
        related = await self._related_queue_rows(item, video_hash, related)
        if any(
            self._enum_value(getattr(row, "status", None))
            != TikTokUploadStatus.SUCCESS.value
            for row in related
        ):
            return False
        try:
            video_path.unlink()
            logger.info("Deleted TikTok source video after successful uploads: %s", video_path)
            return True
        except OSError as exc:
            logger.warning("Could not delete TikTok source video %s: %s", video_path, exc)
            return False

    async def _move_video_after_success_if_ready(
        self,
        item: Any,
        video_hash: str | None,
    ) -> Path | None:
        if not video_hash:
            return None
        video_path = Path(str(getattr(item, "video_path", "")))
        if not video_path.exists():
            return None
        related = await self._queue.list_by_video_hash(video_hash)
        related = await self._related_queue_rows(item, video_hash, related)
        if any(
            self._enum_value(getattr(row, "status", None))
            != TikTokUploadStatus.SUCCESS.value
            for row in related
        ):
            return None
        uploaded_dir = Path(
            str(getattr(item, "uploaded_dir", "") or video_path.parent / "Uploaded")
        )
        try:
            uploaded_dir.mkdir(parents=True, exist_ok=True)
            target = self._unique_destination(uploaded_dir / video_path.name)
            shutil.move(str(video_path), str(target))
            logger.info("Moved TikTok source video after successful uploads: %s", target)
            return target
        except OSError as exc:
            logger.warning("Could not move TikTok source video %s: %s", video_path, exc)
            return None

    async def _related_queue_rows(
        self,
        item: Any,
        video_hash: str | None,
        hash_rows: Sequence[Any] | None = None,
    ) -> list[Any]:
        """Return queue rows that could still mutate the same source file."""
        related: list[Any] = list(hash_rows or [])
        item_path = self._normalized_path(getattr(item, "video_path", None))
        for row in await self._queue.list_open():
            row_hash = getattr(row, "video_hash", None)
            same_hash = bool(
                video_hash
                and row_hash
                and str(row_hash) == video_hash
            )
            same_path = (
                item_path is not None
                and self._normalized_path(getattr(row, "video_path", None)) == item_path
            )
            if same_hash or same_path:
                related.append(row)
        related.append(item)
        deduped: list[Any] = []
        seen: set[tuple[str, str]] = set()
        for row in related:
            key = (
                str(getattr(row, "id", "")),
                self._normalized_path(getattr(row, "video_path", None)) or "",
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        return deduped

    @staticmethod
    def _normalized_path(value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        return str(Path(text))

    @staticmethod
    def _enum_value(value: object) -> str:
        return str(getattr(value, "value", value) or "")

    async def _update_video_status(
        self,
        video_id: object,
        **fields: object,
    ) -> None:
        if self._videos is None or video_id is None:
            return
        if not isinstance(video_id, int | str):
            return
        try:
            normalized_id = int(video_id)
        except (TypeError, ValueError):
            return
        if normalized_id <= 0:
            return
        await self._videos.update(normalized_id, **fields)

    @staticmethod
    def _unique_destination(path: Path) -> Path:
        if not path.exists():
            return path
        for index in range(1, 10_000):
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            if not candidate.exists():
                return candidate
        return path.with_name(f"{path.stem}_{datetime.now(UTC).timestamp():.0f}{path.suffix}")

    def _request_from_item(self, item: Any, account: Any) -> TikTokUploadRequest:
        """Build a TikTok upload request from queue and account rows."""
        browser_mode = self._browser_mode
        gpm_profile_id = str(getattr(account, "profile_key", "") or "").strip() or None
        return TikTokUploadRequest(
            video_path=Path(str(item.video_path)),
            caption=str(getattr(item, "caption", "") or ""),
            hashtags=self._split_words(getattr(item, "hashtags", None)),
            mentions=self._split_words(getattr(item, "mentions", None)),
            session=TikTokSession.from_json(getattr(account, "session_data", None)),
            proxy=str(getattr(account, "proxy", "") or "") or None,
            options=TikTokUploadOptions(
                comments_enabled=bool(getattr(item, "comments_enabled", True)),
                duet_enabled=bool(getattr(item, "duet_enabled", True)),
                stitch_enabled=bool(getattr(item, "stitch_enabled", True)),
                browser_mode=browser_mode,
                gpm_profile_id=gpm_profile_id if browser_mode == TIKTOK_BROWSER_MODE_GPM else None,
                gpm_api_url=self._gpm_api_url,
            ),
        )

    def _item_video_hash(self, item: Any) -> str | None:
        return str(getattr(item, "video_hash", "") or "") or self._safe_video_hash(
            str(getattr(item, "video_path", ""))
        )

    def _safe_video_hash(self, video_path: str) -> str | None:
        path = Path(video_path)
        if not path.is_file():
            return None
        return self.compute_video_hash(path)

    @staticmethod
    def _split_words(value: object) -> list[str]:
        if value is None:
            return []
        text = str(value).replace(",", " ")
        return [part.strip() for part in text.split() if part.strip()]

    @staticmethod
    def _metadata_for_path(
        values_by_path: Mapping[str, str | None] | None,
        video_path: str,
        fallback: str | None,
    ) -> str | None:
        if not values_by_path:
            return fallback
        value = values_by_path.get(video_path)
        if value is None:
            return fallback
        return str(value).strip() or fallback

    @staticmethod
    def _int_metadata_for_path(
        values_by_path: Mapping[str, int | None] | None,
        video_path: str,
    ) -> int | None:
        if not values_by_path:
            return None
        value = values_by_path.get(video_path)
        if value is None:
            return None
        return int(value)
