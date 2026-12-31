"""Parallel TikTok upload runner with account/profile/file locks."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.job_queue import ResourceLockManager
from app_newsflow_legacy.services.tiktok_queue import TikTokQueueService

SessionFactory = Callable[[], AsyncSession]
logger = get_logger(__name__)

class TikTokLockProtocol(Protocol):
    async def acquire_for_item(self, item: Any, account: Any | None) -> bool: ...
    async def release_for_item(self, item: Any) -> None: ...

class TikTokLockManager:
    """Acquire durable locks for TikTok queue items."""

    def __init__(self, locks: ResourceLockManager) -> None:
        self._locks = locks
        self._held: dict[int, list[tuple[str, str]]] = {}

    @classmethod
    def from_session_factory(cls, session_factory: SessionFactory) -> TikTokLockManager:
        """Build a TikTok lock manager from the shared DB session factory."""
        return cls(ResourceLockManager(session_factory))

    async def acquire_for_item(self, item: Any, account: Any | None) -> bool:
        """Acquire all locks needed to process a queue item."""
        item_id = int(item.id)
        job_id = f"tiktok-upload:{item_id}"
        acquired: list[tuple[str, str]] = []
        for lock_type, resource_id in self.lock_keys_for_item(item, account):
            ok = await self._locks.acquire(lock_type, resource_id, job_id=job_id)
            if not ok:
                await self._release_keys(acquired)
                return False
            acquired.append((lock_type, resource_id))
        self._held[item_id] = acquired
        return True

    async def release_for_item(self, item: Any) -> None:
        """Release any locks held for a queue item."""
        item_id = int(item.id)
        await self._release_keys(self._held.pop(item_id, []))

    async def _release_keys(self, keys: Iterable[tuple[str, str]]) -> None:
        for lock_type, resource_id in keys:
            await self._locks.release(lock_type, resource_id)

    @staticmethod
    def lock_keys_for_item(item: Any, account: Any | None) -> list[tuple[str, str]]:
        """Return unique lock keys for account, profile/cookie state, and file."""
        keys: list[tuple[str, str]] = []
        account_id = getattr(item, "account_id", None)
        if account_id is not None:
            keys.append(("account", str(account_id)))
        profile_key = getattr(account, "profile_key", None) if account is not None else None
        if profile_key:
            keys.append(("profile", str(profile_key)))
        for attr in ("storage_state_path", "cookies_path"):
            value = getattr(account, attr, None) if account is not None else None
            if value:
                keys.append(("cookie", str(value)))
                break
        video_path = getattr(item, "video_path", None)
        if video_path:
            keys.append(("file", str(Path(str(video_path)))))
        return list(dict.fromkeys(keys))

class TikTokUploadRunner:
    """Drain TikTok queue items while respecting account/profile/file locks."""

    def __init__(
        self,
        *,
        queue_service: TikTokQueueService,
        lock_manager: TikTokLockProtocol,
    ) -> None:
        self._queue = queue_service
        self._locks = lock_manager

    async def run_available(
        self,
        *,
        max_concurrent: int = 2,
        delay_min_seconds: float = 0,
        delay_max_seconds: float = 0,
        dry_run: bool = False,
    ) -> int:
        """Run due pending queue items up to the requested concurrency."""
        candidates = await self._queue.list_runnable_items()
        tasks: list[asyncio.Task[bool]] = []
        reserved_lock_keys: set[tuple[str, str]] = set()
        for item in candidates:
            if len(tasks) >= max(1, int(max_concurrent)):
                break
            account = await self._queue.get_account(int(item.account_id))
            item_lock_keys = set(TikTokLockManager.lock_keys_for_item(item, account))
            if reserved_lock_keys & item_lock_keys:
                logger.info(
                    "Skipping TikTok queue item %s in this runner batch because "
                    "its account/profile/cookie/file is already reserved.",
                    getattr(item, "id", "?"),
                )
                continue
            reserved_lock_keys.update(item_lock_keys)
            tasks.append(
                asyncio.create_task(
                    self._run_item(
                        item,
                        account=account,
                        delay_min_seconds=delay_min_seconds,
                        delay_max_seconds=delay_max_seconds,
                        dry_run=dry_run,
                    )
                )
            )
        if not tasks:
            return 0
        results = await asyncio.gather(*tasks)
        return sum(1 for value in results if value)

    async def run_once_for_account(self, account_id: int, *, dry_run: bool = False) -> bool:
        """Run one due pending item for a specific account."""
        for item in await self._queue.list_runnable_items():
            if int(getattr(item, "account_id", 0) or 0) == int(account_id):
                return await self._run_item(item, dry_run=dry_run)
        return False

    async def _run_item(
        self,
        item: Any,
        *,
        account: Any | None = None,
        delay_min_seconds: float = 0,
        delay_max_seconds: float = 0,
        dry_run: bool = False,
    ) -> bool:
        account_id = int(item.account_id)
        if account is None:
            account = await self._queue.get_account(account_id)
        if not await self._locks.acquire_for_item(item, account):
            return False
        try:
            delay = self._random_delay(delay_min_seconds, delay_max_seconds)
            if delay > 0:
                await asyncio.sleep(delay)
            row = await self._queue.process_item(item, dry_run=dry_run)
            return row is not None
        finally:
            await self._locks.release_for_item(item)

    @staticmethod
    def _random_delay(delay_min_seconds: float, delay_max_seconds: float) -> float:
        low = max(0.0, float(delay_min_seconds))
        high = max(0.0, float(delay_max_seconds))
        if high < low:
            low, high = high, low
        if high <= 0:
            return 0.0
        return random.uniform(low, high)
