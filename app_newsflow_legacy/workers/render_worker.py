"""Video render worker (Requirement 11.6, 11.8).

File: app/workers/render_worker.py
Purpose: Run a render on a background QThread, delegating the CPU-bound encode
    to a :class:`ProcessPoolExecutor` so FFmpeg/MoviePy work runs in a separate
    process (avoiding the GIL and containing memory growth across consecutive
    renders). Emits progress, completion (output path), and error signals.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio

from PySide6.QtCore import QThread, Signal

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.render_service import RenderResult, RenderService, RenderSpec

logger = get_logger(__name__)

__all__ = ["RenderWorker"]


class RenderWorker(QThread):
    """Render a single video on a background thread.

    Emits :attr:`progress` as ``(done, total)``, :attr:`finished_ok` with the
    output file path on success, and :attr:`error` with a message on failure.
    The :class:`RenderService` itself dispatches the heavy encode to a process
    pool via its injected backend, keeping memory isolated per render
    (Requirement 11.8).
    """

    #: Emitted as ``(done, total)`` while rendering.
    progress = Signal(int, int)
    #: Emitted with the output file path on success.
    finished_ok = Signal(str)
    #: Emitted with an error message on failure.
    error = Signal(str)

    def __init__(
        self, service: RenderService, spec: RenderSpec, *, resolution: str
    ) -> None:
        """Initialize the worker.

        Args:
            service: The render service to drive.
            spec: The render specification.
            resolution: Target output resolution label.
        """
        super().__init__()
        self._service = service
        self._spec = spec
        self._resolution = resolution

    async def _coro(self) -> RenderResult:
        """Render the configured spec and return its result."""
        self.progress.emit(0, 1)
        logger.info("Render started (resolution=%s).", self._resolution)
        result = await self._service.render(self._spec, resolution=self._resolution)
        self.progress.emit(1, 1)
        return result

    def run(self) -> None:  # pragma: no cover - exercised via thread start
        """Render on a private event loop and emit the outcome."""
        try:
            result = asyncio.run(self._coro())
        except Exception as exc:
            logger.exception("Render worker failed: %s", exc)
            self.error.emit(str(exc))
            return
        logger.info("Render finished: %s", result.output_path)
        self.finished_ok.emit(str(result.output_path))
