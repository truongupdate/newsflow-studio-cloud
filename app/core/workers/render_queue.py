from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QThreadPool, Signal

from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.render.render_pipeline import RenderPipeline, RenderResult
from app.core.workers.worker import FunctionWorker


@dataclass(slots=True)
class RenderJob:
    input_path: str
    output_path: str
    transform: VideoTransformConfig
    audio: AudioMixConfig
    render: RenderConfig


class RenderQueue(QObject):
    job_started = Signal(str)
    job_finished = Signal(object)
    job_failed = Signal(str)
    log = Signal(str)
    job_progress = Signal(int, str)
    queue_state_changed = Signal(str)

    def __init__(self, pipeline: RenderPipeline, thread_pool: QThreadPool | None = None):
        super().__init__()
        self.pipeline = pipeline
        self.thread_pool = thread_pool or QThreadPool.globalInstance()
        self.jobs: deque[RenderJob] = deque()
        self.running = False
        self.paused = False
        self.cancel_event = Event()
        self.current_job: RenderJob | None = None
        self.current_expected_seconds: float | None = None

    def add_job(self, job: RenderJob) -> None:
        self.jobs.append(job)
        self.log.emit(f"[render-queue] queued={Path(job.output_path).name} pending={len(self.jobs)}")
        if not self.running and not self.paused:
            self._start_next()

    def cancel(self) -> None:
        pending = len(self.jobs)
        self.cancel_event.set()
        self.jobs.clear()
        self.log.emit(f"[render-queue] cancel_requested pending_cleared={pending}")
        self.queue_state_changed.emit("cancel_requested")

    def pause(self) -> None:
        self.paused = True
        self.log.emit("[render-queue] paused=true")
        self.queue_state_changed.emit("paused")

    def resume(self) -> None:
        if not self.paused:
            return
        self.paused = False
        self.log.emit("[render-queue] paused=false")
        self.queue_state_changed.emit("running" if self.running else "resumed")
        if not self.running:
            self._start_next()

    def _start_next(self) -> None:
        if self.paused:
            self.running = False
            return
        if not self.jobs:
            self.running = False
            self.queue_state_changed.emit("idle")
            return
        self.running = True
        self.cancel_event.clear()
        job = self.jobs.popleft()
        self.current_job = job
        self.current_expected_seconds = self._expected_output_duration_seconds(job.render)
        self.log.emit(
            f"[render-queue] started={Path(job.output_path).name} remaining={len(self.jobs)} "
            f"quality={job.render.quality}"
        )
        self.queue_state_changed.emit("running")
        self.job_started.emit(job.output_path)

        def _render() -> RenderResult:
            return self.pipeline.render(
                job.input_path,
                job.output_path,
                job.transform,
                job.audio,
                job.render,
                on_log=self._handle_log,
                cancel_event=self.cancel_event,
            )

        worker = FunctionWorker(_render)
        worker.signals.finished.connect(self._on_finished)
        worker.signals.error.connect(self._on_error)
        self.thread_pool.start(worker)

    def _on_finished(self, result: RenderResult) -> None:
        self.current_job = None
        self.current_expected_seconds = None
        self.running = False
        self.log.emit(f"[render-queue] finished={Path(result.output_path).name}")
        self.job_finished.emit(result)
        self._start_next()

    def _on_error(self, message: str, trace: str) -> None:
        del trace
        self.current_job = None
        self.current_expected_seconds = None
        self.running = False
        self.log.emit(f"[render-queue] failed={message}")
        self.job_failed.emit(message)
        self._start_next()

    def _handle_log(self, line: str) -> None:
        self.log.emit(line)
        progress = self._parse_progress(line)
        if progress is None:
            return
        percent, status = progress
        self.job_progress.emit(percent, status)

    def _parse_progress(self, line: str) -> tuple[int, str] | None:
        if not self.current_job:
            return None
        expected_seconds = self.current_expected_seconds
        if not expected_seconds or expected_seconds <= 0:
            return None
        match = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
        if not match:
            return None
        hours = int(match.group(1))
        minutes = int(match.group(2))
        seconds = float(match.group(3))
        current_seconds = hours * 3600 + minutes * 60 + seconds
        percent = max(0, min(99, int((current_seconds / expected_seconds) * 100)))
        speed_match = re.search(r"speed=\s*([0-9.]+)x", line)
        speed = float(speed_match.group(1)) if speed_match else None
        remaining = max(expected_seconds - current_seconds, 0.0)
        eta_text = ""
        if speed and speed > 0 and remaining > 0:
            eta_text = f" | ETA {self._format_seconds(remaining / speed)}"
        quality_label = "xem thử" if self.current_job.render.quality == "preview" else "bản cuối"
        status = (
            f"Đang xuất {quality_label} {Path(self.current_job.output_path).name} - "
            f"{percent}% ({self._format_seconds(current_seconds)} / {self._format_seconds(expected_seconds)})"
        )
        if speed:
            status += f" | {speed:.2f}x"
        status += eta_text
        return percent, status

    def _expected_output_duration_seconds(self, render: RenderConfig) -> float | None:
        duration = None
        if render.use_timeline_range and render.clip_duration_ms() is not None:
            duration = render.clip_duration_ms() / 1000
        elif render.expected_output_duration_ms:
            duration = render.expected_output_duration_ms / 1000
        if render.quality == "preview" and render.preview_seconds > 0:
            if duration is None:
                duration = float(render.preview_seconds)
            else:
                duration = min(duration, float(render.preview_seconds))
        return duration

    def _format_seconds(self, total_seconds: float) -> str:
        seconds = max(int(total_seconds), 0)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02}:{minutes:02}:{seconds:02}"
        return f"{minutes:02}:{seconds:02}"
