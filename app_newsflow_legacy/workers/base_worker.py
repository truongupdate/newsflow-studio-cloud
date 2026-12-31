"""Reusable QThread + asyncio worker bridge.

File: app/workers/base_worker.py
Purpose: Run an ``async`` coroutine on a dedicated background thread (its own
    asyncio event loop) and surface results to the Qt UI thread through
    ``progress(int, int)``, ``finished(object)``, and ``error(str)`` signals.

Design notes:
    Rather than subclassing :class:`QThread` and shadowing its built-in
    ``finished`` signal, this worker is a :class:`QObject` that *owns* a
    :class:`QThread` and is moved onto it. That keeps the QThread lifecycle
    signals intact while letting us define a ``finished(object)`` signal that
    carries the coroutine's result, exactly as the Worker contract requires.

Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from app_newsflow_legacy.core.exceptions import NewsFlowError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

# A callback the running coroutine may invoke to report progress as
# (current, total). It is thread-safe to call from the worker thread because the
# underlying Qt signal uses a queued cross-thread connection.
ProgressCallback = Callable[[int, int], None]

# A factory that, given a progress callback, returns the coroutine to run. Using
# a factory (instead of a bare coroutine) means each worker run gets a fresh
# coroutine and the coroutine has a handle for reporting progress.
CoroutineFactory = Callable[[ProgressCallback], Coroutine[Any, Any, Any]]


class AsyncWorker(QObject):
    """Run a coroutine on a background thread and emit Qt signals.

    Lifecycle:
        1. Construct with a :data:`CoroutineFactory`.
        2. Connect to :attr:`progress`, :attr:`finished`, and :attr:`error`.
        3. Call :meth:`start`.
        4. The coroutine runs on a private event loop in a worker thread.
        5. Exactly one of :attr:`finished` or :attr:`error` is emitted, after
           which the worker thread quits and :attr:`stopped` fires.

    The worker is single-use: create a new instance per run. Calling
    :meth:`cancel` requests cooperative cancellation of the running coroutine.
    """

    #: Emitted as work progresses, carrying (current, total).
    progress = Signal(int, int)
    #: Emitted once on success with the coroutine's return value.
    finished = Signal(object)
    #: Emitted once on failure with a human-readable message.
    error = Signal(str)
    #: Emitted when the coroutine is cancelled before completing.
    cancelled = Signal()
    #: Emitted after the worker thread has fully stopped (always fires last).
    stopped = Signal()

    def __init__(
        self,
        coro_factory: CoroutineFactory,
        parent: QObject | None = None,
    ) -> None:
        """Initialize the worker.

        Args:
            coro_factory: Callable receiving a progress callback and returning the
                coroutine to execute.
            parent: Optional Qt parent for the worker object.
        """
        super().__init__(parent)
        self._coro_factory = coro_factory
        self._thread = QThread()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[Any] | None = None
        self._cancel_requested = False

        self.moveToThread(self._thread)
        self._thread.started.connect(self._run)
        # When the thread finishes, announce it on the UI side.
        self._thread.finished.connect(self.stopped.emit)

    @property
    def is_running(self) -> bool:
        """Return whether the worker thread is currently running."""
        return self._thread.isRunning()

    def start(self) -> None:
        """Start the worker thread and begin executing the coroutine."""
        self._thread.start()

    def cancel(self) -> None:
        """Request cooperative cancellation of the running coroutine.

        Safe to call from the UI thread. If the coroutine has not started yet,
        cancellation is applied as soon as it does. Cancellation results in the
        :attr:`cancelled` signal rather than :attr:`finished`.
        """
        self._cancel_requested = True
        loop = self._loop
        task = self._task
        if loop is not None and task is not None:
            loop.call_soon_threadsafe(task.cancel)

    def wait(self, timeout_ms: int | None = None) -> bool:
        """Block until the worker thread finishes (primarily for tests).

        Args:
            timeout_ms: Optional timeout in milliseconds; ``None`` waits forever.

        Returns:
            True if the thread finished, False if the wait timed out.
        """
        if timeout_ms is None:
            return bool(self._thread.wait())
        return bool(self._thread.wait(timeout_ms))

    def _emit_progress(self, current: int, total: int) -> None:
        """Emit a progress update (invoked from the worker thread)."""
        self.progress.emit(current, total)

    def _run(self) -> None:
        """Worker-thread entry point: drive the coroutine on a private loop."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            self._execute(loop)
        finally:
            asyncio.set_event_loop(None)
            loop.close()
            self._loop = None
            self._task = None
            self._thread.quit()

    def _execute(self, loop: asyncio.AbstractEventLoop) -> None:
        """Create and run the coroutine task, emitting the outcome signal.

        Args:
            loop: The event loop owned by this worker thread.
        """
        logger.info("AsyncWorker started.")
        try:
            coro = self._coro_factory(self._emit_progress)
            task = loop.create_task(coro)
            self._task = task
            if self._cancel_requested:
                task.cancel()
            result = loop.run_until_complete(task)
        except asyncio.CancelledError:
            logger.info("AsyncWorker cancelled.")
            self.cancelled.emit()
        except Exception as exc:
            logger.exception("AsyncWorker failed: %s", exc)
            self.error.emit(str(exc))
        else:
            logger.info("AsyncWorker finished successfully.")
            self.finished.emit(result)


class CallableWorker(QThread):
    """Run a zero-argument coroutine factory on a background thread."""

    progress = Signal(str)
    finished_ok = Signal(object)
    error = Signal(str)

    def __init__(self, coro_factory: Callable[[], Coroutine[Any, Any, Any]]) -> None:
        super().__init__()
        self._coro_factory = coro_factory

    async def _coro(self) -> Any:
        """Invoke the configured coroutine factory."""
        return await self._coro_factory()

    def run(self) -> None:  # pragma: no cover - exercised directly in unit tests
        """Execute the coroutine on a fresh event loop and emit the outcome."""
        logger.info("CallableWorker started.")
        try:
            result: Any = asyncio.run(self._coro())
        except NewsFlowError as exc:
            logger.warning("CallableWorker failed: %s", exc)
            self.error.emit(str(exc))
            return
        except Exception as exc:
            logger.exception("CallableWorker failed: %s", exc)
            self.error.emit(str(exc))
            return
        logger.info("CallableWorker finished successfully.")
        self.finished_ok.emit(result)


def run_coroutine(
    coro_factory: CoroutineFactory,
    *,
    on_finished: Callable[[Any], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    on_progress: ProgressCallback | None = None,
    parent: QObject | None = None,
) -> AsyncWorker:
    """Convenience helper: build, wire, and start an :class:`AsyncWorker`.

    Args:
        coro_factory: Factory returning the coroutine to run.
        on_finished: Optional slot for the result.
        on_error: Optional slot for an error message.
        on_progress: Optional slot for (current, total) progress.
        parent: Optional Qt parent for the worker.

    Returns:
        The started :class:`AsyncWorker` (keep a reference until it finishes).
    """
    worker = AsyncWorker(coro_factory, parent=parent)
    if on_finished is not None:
        worker.finished.connect(on_finished)
    if on_error is not None:
        worker.error.connect(on_error)
    if on_progress is not None:
        worker.progress.connect(on_progress)
    worker.start()
    return worker
