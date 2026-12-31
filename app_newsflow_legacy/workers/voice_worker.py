"""Batch voice generation worker (Requirement 9.5).

File: app/workers/voice_worker.py
Purpose: Run :meth:`VoiceService.generate_batch` on a background QThread so
    batch narration synthesis never blocks the UI, emitting per-item progress.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio

from PySide6.QtCore import QThread, Signal

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.voice_service import VoiceResult, VoiceService

logger = get_logger(__name__)

__all__ = ["BatchVoiceWorker"]


class BatchVoiceWorker(QThread):
    """Generate voices for several scripts on a background thread.

    Emits :attr:`progress` as ``(done, total)`` per item and
    :attr:`finished_ok` with the count of successfully generated voices.
    """

    #: Emitted as ``(done, total)`` while generating.
    progress = Signal(int, int)
    #: Emitted with the number of successfully generated voices on completion.
    finished_ok = Signal(int)
    #: Emitted with an error message on failure.
    error = Signal(str)

    def __init__(
        self, service: VoiceService, items: list[tuple[int, str, str]]
    ) -> None:
        """Initialize the worker.

        Args:
            service: The voice service to drive.
            items: List of ``(script_id, text, voice_id)`` tuples to synthesize.
        """
        super().__init__()
        self._service = service
        self._items = items

    async def _coro(self) -> list[VoiceResult]:
        """Drive the batch generation forwarding progress signals."""
        logger.info("Batch voice generation started for %d item(s).", len(self._items))
        return await self._service.generate_batch(
            self._items, progress=lambda done, total: self.progress.emit(done, total)
        )

    def run(self) -> None:  # pragma: no cover - exercised via thread start
        """Generate all voices on a private event loop, emitting the outcome."""
        try:
            results = asyncio.run(self._coro())
        except Exception as exc:
            logger.exception("Batch voice worker failed: %s", exc)
            self.error.emit(str(exc))
            return
        logger.info("Batch voice generation finished: %d voice(s) generated.", len(results))
        self.finished_ok.emit(len(results))
