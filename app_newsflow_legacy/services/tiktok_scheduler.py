"""TikTok scheduled-post orchestration."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import TikTokUploadStatus
from app_newsflow_legacy.services.tiktok_queue import TikTokQueueService


class TikTokScheduledPostRepositoryProtocol(Protocol):
    async def create(self, **fields: Any) -> Any: ...
    async def update(self, id_: int, **fields: Any) -> Any | None: ...
    async def delete(self, id_: int) -> bool: ...
    async def due(self, now: datetime) -> list[Any]: ...

class TikTokSchedulerService:
    """Manage TikTok scheduled posts and enqueue due items."""

    def __init__(
        self,
        *,
        scheduled_repo: TikTokScheduledPostRepositoryProtocol,
        queue_service: TikTokQueueService,
    ) -> None:
        self._scheduled = scheduled_repo
        self._queue = queue_service

    async def schedule(
        self,
        *,
        account_id: int,
        video_path: str,
        caption: str,
        scheduled_time: datetime,
        hashtags: str | None = None,
        mentions: str | None = None,
        comments_enabled: bool = True,
        duet_enabled: bool = True,
        stitch_enabled: bool = True,
        group_name: str | None = None,
        video_id: int | None = None,
        video_hash: str | None = None,
        batch_id: str | None = None,
        distribution_mode: str | None = None,
        delete_after_success: bool = False,
        move_to_uploaded: bool = False,
        uploaded_dir: str | None = None,
        max_retries: int = 3,
    ) -> Any:
        """Create a scheduled TikTok upload."""
        when = scheduled_time if scheduled_time.tzinfo else scheduled_time.replace(tzinfo=UTC)
        resolved_hash = video_hash
        if resolved_hash is None and Path(video_path).is_file():
            resolved_hash = TikTokQueueService.compute_video_hash(video_path)
        return await self._scheduled.create(
            account_id=account_id,
            video_id=video_id,
            video_path=video_path,
            group_name=group_name,
            video_hash=resolved_hash,
            batch_id=batch_id,
            distribution_mode=distribution_mode,
            caption=caption,
            hashtags=hashtags,
            mentions=mentions,
            scheduled_time=when.astimezone(UTC),
            status=TikTokUploadStatus.SCHEDULED,
            comments_enabled=comments_enabled,
            duet_enabled=duet_enabled,
            stitch_enabled=stitch_enabled,
            delete_after_success=delete_after_success,
            move_to_uploaded=move_to_uploaded,
            uploaded_dir=uploaded_dir,
            max_retries=max(0, int(max_retries)),
        )

    async def schedule_bulk(
        self,
        *,
        account_ids: Sequence[int],
        video_paths: Sequence[str],
        caption: str,
        start_time: datetime,
        delay_minutes: int = 15,
        min_delay_per_account_minutes: int = 10,
        distribution_mode: str = "round_robin",
        custom_assignments: Mapping[str, Sequence[int]] | None = None,
        folder_assignments: Mapping[int | str, str] | None = None,
        captions_by_path: Mapping[str, str | None] | None = None,
        hashtags_by_path: Mapping[str, str | None] | None = None,
        mentions_by_path: Mapping[str, str | None] | None = None,
        video_ids_by_path: Mapping[str, int | None] | None = None,
        hashtags: str | None = None,
        mentions: str | None = None,
        comments_enabled: bool = True,
        duet_enabled: bool = True,
        stitch_enabled: bool = True,
        group_name: str | None = None,
        batch_id: str | None = None,
        delete_after_success: bool = False,
        move_to_uploaded: bool = False,
        uploaded_dir: str | None = None,
        max_retries: int = 3,
    ) -> list[Any]:
        """Create many scheduled TikTok uploads with spacing controls."""
        pairs = TikTokQueueService.build_bulk_jobs(
            account_ids=account_ids,
            video_paths=video_paths,
            distribution_mode=distribution_mode,
            custom_assignments=custom_assignments,
            folder_assignments=folder_assignments,
        )
        when = start_time if start_time.tzinfo else start_time.replace(tzinfo=UTC)
        next_account_time: dict[int, datetime] = {}
        rows: list[Any] = []
        for index, (account_id, video_path) in enumerate(pairs):
            scheduled_time = when.astimezone(UTC) + timedelta(
                minutes=max(0, int(delay_minutes)) * index
            )
            account_ready_at = next_account_time.get(account_id)
            if account_ready_at is not None and scheduled_time < account_ready_at:
                scheduled_time = account_ready_at
            next_account_time[account_id] = scheduled_time + timedelta(
                minutes=max(0, int(min_delay_per_account_minutes))
            )
            rows.append(
                await self.schedule(
                    account_id=account_id,
                    video_path=video_path,
                    caption=TikTokQueueService._metadata_for_path(
                        captions_by_path,
                        video_path,
                        caption,
                    ) or "",
                    scheduled_time=scheduled_time,
                    hashtags=TikTokQueueService._metadata_for_path(
                        hashtags_by_path,
                        video_path,
                        hashtags,
                    ),
                    mentions=TikTokQueueService._metadata_for_path(
                        mentions_by_path,
                        video_path,
                        mentions,
                    ),
                    comments_enabled=comments_enabled,
                    duet_enabled=duet_enabled,
                    stitch_enabled=stitch_enabled,
                    group_name=group_name,
                    video_id=TikTokQueueService._int_metadata_for_path(
                        video_ids_by_path,
                        video_path,
                    ),
                    batch_id=batch_id,
                    distribution_mode=distribution_mode,
                    delete_after_success=delete_after_success,
                    move_to_uploaded=move_to_uploaded,
                    uploaded_dir=uploaded_dir,
                    max_retries=max_retries,
                )
            )
        return rows

    async def cancel(self, scheduled_id: int) -> Any | None:
        """Mark a scheduled post as cancelled."""
        return await self._scheduled.update(
            scheduled_id,
            status=TikTokUploadStatus.CANCELLED,
        )

    async def enqueue_due(self, now: datetime | None = None) -> int:
        """Enqueue every scheduled post due at or before ``now``."""
        reference = now or datetime.now(UTC)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        due_posts = await self._scheduled.due(reference.astimezone(UTC))
        count = 0
        for post in due_posts:
            block_reason = await self._due_post_block_reason(post)
            if block_reason is not None:
                await self._mark_scheduled_blocked(post, block_reason)
                continue
            row = await self._queue.enqueue(
                account_id=int(post.account_id),
                video_path=str(post.video_path),
                caption=str(getattr(post, "caption", "") or ""),
                hashtags=getattr(post, "hashtags", None),
                mentions=getattr(post, "mentions", None),
                group_name=getattr(post, "group_name", None),
                video_id=getattr(post, "video_id", None),
                video_hash=getattr(post, "video_hash", None),
                scheduled_time=getattr(post, "scheduled_time", None),
                batch_id=getattr(post, "batch_id", None),
                distribution_mode=getattr(post, "distribution_mode", None),
                comments_enabled=bool(getattr(post, "comments_enabled", True)),
                duet_enabled=bool(getattr(post, "duet_enabled", True)),
                stitch_enabled=bool(getattr(post, "stitch_enabled", True)),
                delete_after_success=bool(
                    getattr(post, "delete_after_success", False)
                ),
                move_to_uploaded=bool(getattr(post, "move_to_uploaded", False)),
                uploaded_dir=getattr(post, "uploaded_dir", None),
                max_retries=int(getattr(post, "max_retries", 3) or 0),
                prevent_duplicates=True,
            )
            if row is None:
                await self._mark_scheduled_blocked(
                    post,
                    "TikTok scheduled post could not be enqueued.",
                )
                continue
            await self._scheduled.update(
                int(post.id),
                status=TikTokUploadStatus.PENDING,
                error_message=None,
            )
            count += 1
        return count

    async def _due_post_block_reason(self, post: Any) -> str | None:
        account_id = int(post.account_id)
        account_checker = getattr(self._queue, "account_enqueue_block_reason", None)
        if callable(account_checker):
            reason = await account_checker(account_id)
            if reason is not None:
                return str(reason)
        video_hash = str(getattr(post, "video_hash", "") or "").strip()
        duplicate_checker = getattr(self._queue, "duplicate_upload_block_reason", None)
        if video_hash and callable(duplicate_checker):
            reason = await duplicate_checker(account_id, video_hash)
            if reason is not None:
                return str(reason)
        return None

    async def _mark_scheduled_blocked(self, post: Any, reason: str) -> Any | None:
        return await self._scheduled.update(
            int(post.id),
            status=TikTokUploadStatus.BLOCKED,
            error_message=reason,
        )
