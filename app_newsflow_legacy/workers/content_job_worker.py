"""Content Job worker — runs a single job's pipeline on a background thread.

File: app/workers/content_job_worker.py
Purpose: Drive :meth:`ContentJobPipeline.run` on a background QThread so the
    AI content production steps never block the Qt UI thread. Emits per-step
    progress, completion, and error signals back to the UI thread.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio

from PySide6.QtCore import QThread, Signal

from app_newsflow_legacy.core.constants import ContentJobStep
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.repositories.content_job_repository import ContentJobResult
from app_newsflow_legacy.services.content_job_pipeline import ContentJobInput, ContentJobPipeline

logger = get_logger(__name__)

__all__ = ["ContentJobWorker"]


class ContentJobWorker(QThread):
    """Run the content production pipeline for one job on a thread.

    Emits :attr:`step_changed` as ``(step_value, percent)`` per pipeline step,
    :attr:`finished_ok` with the job_id on success, and :attr:`error` with
    ``(job_id, message)`` on failure.
    """

    #: Emitted as ``(step_value, percent)`` while the pipeline runs.
    step_changed = Signal(str, int)
    #: Emitted with ``percent`` (0-100) for overall progress.
    progress = Signal(int)
    #: Emitted with the job_id on successful completion.
    finished_ok = Signal(int)
    #: Emitted with ``(job_id, error_message)`` on failure.
    error = Signal(int, str)

    def __init__(
        self,
        pipeline: ContentJobPipeline,
        job_input: ContentJobInput,
    ) -> None:
        """Initialize the worker.

        Args:
            pipeline: The pipeline to execute.
            job_input: The job input data.
        """
        super().__init__()
        self._pipeline = pipeline
        self._job_input = job_input
        self._cancelled = False

    def cancel(self) -> None:
        """Request cancellation at the next step boundary."""
        self._cancelled = True

    def _is_cancelled(self) -> bool:
        """Return whether cancellation has been requested."""
        return self._cancelled

    async def _coro(self) -> ContentJobResult:
        """Run the pipeline, forwarding step progress as Qt signals."""

        def on_step(step: ContentJobStep, fraction: float) -> None:
            self.step_changed.emit(step.value, round(fraction * 100))
            self.progress.emit(round(fraction * 100))

        return await self._pipeline.run(
            self._job_input,
            on_step=on_step,
            is_cancelled=self._is_cancelled,
        )

    def run(self) -> None:
        """Run the pipeline on a private event loop and emit the outcome."""
        logger.info("Content job %d pipeline started.", self._job_input.job_id)
        try:
            asyncio.run(self._coro())
        except Exception as exc:
            logger.exception(
                "Content job worker failed for job %d: %s",
                self._job_input.job_id,
                exc,
            )
            self.error.emit(self._job_input.job_id, str(exc))
            return
        logger.info(
            "Content job %d pipeline finished successfully.",
            self._job_input.job_id,
        )
        self.finished_ok.emit(self._job_input.job_id)
