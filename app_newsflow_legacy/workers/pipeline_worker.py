"""Content-to-video pipeline worker (Requirement 20.4).

File: app/workers/pipeline_worker.py
Purpose: Drive :meth:`VideoPipelineService.run` on a background QThread so the
    full voice → visuals → render pipeline never blocks the Qt UI thread. Emits
    per-stage progress (stage value + percent), completion (output path), and
    error signals back to the UI thread.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio

from PySide6.QtCore import QThread, Signal

from app_newsflow_legacy.core.constants import RenderStatus
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.render_service import RESOLUTION_DRAFT, RenderResult
from app_newsflow_legacy.services.video_pipeline_service import VideoPipelineService

logger = get_logger(__name__)

__all__ = ["PipelineWorker"]


class PipelineWorker(QThread):
    """Run the content-to-video pipeline for one draft video on a thread.

    Emits :attr:`progress` as ``(stage_value, percent)`` per pipeline stage,
    :attr:`finished_ok` with the output file path on success, and :attr:`error`
    with a message on failure. The heavy encode itself stays isolated behind the
    render service's backend (Requirement 11.8).
    """

    #: Emitted as ``(stage_value, percent)`` while the pipeline runs.
    progress = Signal(str, int)
    #: Emitted with the output file path on success.
    finished_ok = Signal(str)
    #: Emitted with an error message on failure.
    error = Signal(str)

    def __init__(
        self,
        service: VideoPipelineService,
        video_id: int,
        *,
        resolution: str = RESOLUTION_DRAFT,
        voice_id: str | None = None,
        overlay_options: dict[str, object] | None = None,
        visuals_override: list[str] | None = None,
    ) -> None:
        """Initialize the worker.

        Args:
            service: The pipeline service to drive.
            video_id: The draft video id to produce.
            resolution: Target output resolution label.
            voice_id: Optional voice id for synthesis.
        overlay_options: Optional short-news overlay toggles forwarded to
                the pipeline (karaoke captions, news banner, progress bar).
            visuals_override: Optional explicit list of image paths/URLs (the
                operator's ticked tiles). When set, only these render.
        """
        super().__init__()
        self._service = service
        self._video_id = video_id
        self._resolution = resolution
        self._voice_id = voice_id
        self._overlay_options = overlay_options
        self._visuals_override = visuals_override

    async def _coro(self) -> RenderResult:
        """Run the pipeline, forwarding stage progress as Qt signals."""

        def on_progress(stage: RenderStatus, fraction: float) -> None:
            self.progress.emit(stage.value, round(fraction * 100))

        return await self._service.run(
            self._video_id,
            resolution=self._resolution,
            voice_id=self._voice_id,
            overlay_options=self._overlay_options,
            visuals_override=self._visuals_override,
            progress=on_progress,
        )

    def run(self) -> None:  # pragma: no cover - exercised via thread start
        """Run the pipeline on a private event loop and emit the outcome."""
        logger.info(
            "Video pipeline started for video_id=%d (resolution=%s).",
            self._video_id,
            self._resolution,
        )
        try:
            result = asyncio.run(self._coro())
        except Exception as exc:
            logger.exception("Pipeline worker failed for video_id=%d: %s", self._video_id, exc)
            self.error.emit(str(exc))
            return
        logger.info("Video pipeline finished: %s", result.output_path)
        self.finished_ok.emit(str(result.output_path))
