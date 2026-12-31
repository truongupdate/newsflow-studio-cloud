from __future__ import annotations

import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Event, Lock, Thread
from typing import Any

from app.core.database import AppDatabase, JobRecord
from app.core.logger import append_batch_job_log, append_batch_job_log_lines, batch_job_log_path
from app.core.models.errors import AppError, OperationCancelledError

logger = logging.getLogger("ai_video_factory.batch_queue")

# DB progress write throttling: chỉ ghi progress xuống SQLite khi đổi >= ngưỡng %
# HOẶC đã quá khoảng thời gian tối thiểu kể từ lần ghi trước (theo từng job_id).
_PROGRESS_MIN_DELTA = 2  # phần trăm
_PROGRESS_MIN_INTERVAL = 1.0  # giây

# File log batching: gộp nhiều dòng log thành một lần ghi file thay vì mở/đóng mỗi dòng.
_LOG_FLUSH_INTERVAL = 1.0  # giây
_LOG_FLUSH_MAX_LINES = 25


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    INTERRUPTED = "interrupted"
    QUEUED = "queued"
    DONE = "done"
    SKIPPED = "skipped"


TERMINAL_STATUSES = {JobStatus.SUCCESS.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value, JobStatus.DONE.value}
RUNNABLE_STATUSES = {
    JobStatus.PENDING.value,
    JobStatus.FAILED.value,
    JobStatus.INTERRUPTED.value,
    JobStatus.QUEUED.value,
}
WAITING_STATUSES = {JobStatus.PENDING.value, JobStatus.QUEUED.value}
CANCELLABLE_STATUSES = {
    JobStatus.PENDING.value,
    JobStatus.RUNNING.value,
    JobStatus.PAUSED.value,
    JobStatus.QUEUED.value,
}


@dataclass(slots=True)
class BatchJob:
    input_path: str
    workflow_type: str
    input_type: str = "video"
    settings: dict[str, Any] = field(default_factory=dict)
    job_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    max_retries: int = 1
    attempts: int = 0

    @property
    def source(self) -> str:
        return self.input_path

    @property
    def job_type(self) -> str:
        return f"batch:{self.workflow_type}"

    @property
    def payload(self) -> dict[str, Any]:
        return self.settings

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> BatchJob:
        settings = row.get("settings") or row.get("payload") or {}
        raw_workflow = str(
            row.get("workflow_type") or row.get("job_type") or settings.get("workflow_type") or "srt_only"
        )
        if raw_workflow.startswith("batch:"):
            raw_workflow = raw_workflow.split(":", 1)[1]
        max_retries = row.get("max_retries")
        if max_retries is None:
            max_retries = settings.get("max_retries", 1)
        return cls(
            input_path=str(row.get("input_path") or row.get("source") or ""),
            input_type=str(row.get("input_type") or settings.get("input_type") or "video"),
            workflow_type=raw_workflow,
            settings=settings,
            job_id=str(row.get("job_id") or uuid.uuid4()),
            max_retries=int(max_retries),
            attempts=int(row.get("attempts") or 0),
        )


class BatchQueue:
    def __init__(self, database: AppDatabase | None = None, *, max_parallel: int = 1):
        self.database = database or AppDatabase()
        self.max_parallel = max(1, int(max_parallel))
        self.pause_event = Event()
        self.cancel_event = Event()
        self.running = False
        self._thread: Thread | None = None
        self._lock = Lock()
        # Trạng thái throttle ghi progress xuống DB, theo job_id.
        self._progress_state_lock = Lock()
        self._last_progress_written: dict[str, int] = {}
        self._last_progress_time: dict[str, float] = {}
        self._last_step_written: dict[str, str] = {}
        # Buffer dòng log để ghi file theo lô, theo job_id.
        self._log_buffer_lock = Lock()
        self._log_buffers: dict[str, list[str]] = {}
        self._log_last_flush: dict[str, float] = {}
        self._log_path_persisted: set[str] = set()

    def add_job(self, job: BatchJob) -> str:
        settings = dict(job.settings)
        settings.setdefault("workflow_type", job.workflow_type)
        settings.setdefault("input_type", job.input_type)
        settings.setdefault("max_retries", job.max_retries)
        self.database.upsert_job(
            JobRecord(
                job_id=job.job_id,
                source=job.input_path,
                job_type=job.job_type,
                status=JobStatus.PENDING.value,
                step="pending",
                progress=0,
                payload=settings,
                input_path=job.input_path,
                input_type=job.input_type,
                workflow_type=job.workflow_type,
            )
        )
        self.database.update_job(job.job_id, max_retries=job.max_retries, attempts=job.attempts)
        self._log_job(job.job_id, f"Đã thêm job batch: workflow={job.workflow_type}, input={job.input_path}", flush=True)
        logger.info("Queued batch job %s input=%s workflow=%s", job.job_id, job.input_path, job.workflow_type)
        return job.job_id

    def add_jobs(self, jobs: list[BatchJob]) -> list[str]:
        return [self.add_job(job) for job in jobs]

    def mark_interrupted_running_jobs(self) -> int:
        count = 0
        for row in self.database.list_jobs_by_type("batch", statuses={JobStatus.RUNNING.value}):
            last_step = str(row.get("current_step") or row.get("step") or "running")
            last_progress = int(row.get("progress") or 0)
            message = f"Ứng dụng đã đóng khi job đang chạy ở bước {last_step} ({last_progress}%). Có thể retry/resume để chạy lại từ cache."
            self.database.update_job(
                row["job_id"],
                status=JobStatus.INTERRUPTED.value,
                current_step=last_step,
                step=last_step,
                progress=last_progress,
                error_message=message,
                error=message,
            )
            self._log_job(str(row["job_id"]), message, flush=True)
            count += 1
        return count

    def pause(self) -> None:
        self.pause_event.set()
        for row in self.database.list_jobs_by_type("batch", statuses=set(WAITING_STATUSES)):
            self.database.update_job(
                row["job_id"],
                status=JobStatus.PAUSED.value,
                current_step=row.get("current_step") or row.get("step") or "paused",
                step="paused",
            )
            self._log_job(str(row["job_id"]), "Queue đã tạm dừng job đang chờ.", flush=True)
        logger.info("Batch queue paused")

    def resume(self) -> None:
        self.pause_event.clear()
        for row in self.database.list_jobs_by_type("batch", statuses={JobStatus.PAUSED.value}):
            self.database.update_job(row["job_id"], status=JobStatus.PENDING.value, current_step="pending")
            self._log_job(str(row["job_id"]), "Queue đã resume, job quay lại trạng thái pending.", flush=True)
        logger.info("Batch queue resumed")

    def cancel_all(self) -> None:
        self.cancel_event.set()
        for row in self.database.list_jobs_by_type("batch", statuses=set(CANCELLABLE_STATUSES)):
            message = "Người dùng đã hủy job."
            self.database.update_job(
                row["job_id"],
                status=JobStatus.CANCELLED.value,
                current_step="cancelled",
                step="cancelled",
                error_message=message,
                error=message,
            )
            self._log_job(str(row["job_id"]), message, flush=True)
        logger.info("Batch queue cancel requested")

    def retry_failed(self, job_ids: list[str] | None = None) -> list[str]:
        retried: list[str] = []
        rows = self.database.list_jobs_by_type(
            "batch",
            statuses={JobStatus.FAILED.value, JobStatus.INTERRUPTED.value, JobStatus.CANCELLED.value},
        )
        selected = set(job_ids or [])
        for row in rows:
            if selected and row["job_id"] not in selected:
                continue
            self.database.update_job(
                row["job_id"],
                status=JobStatus.PENDING.value,
                current_step="retry",
                step="retry",
                progress=0,
                output_path="",
                error_message="",
                error="",
                attempts=0,
            )
            self._log_job(str(row["job_id"]), "Đã đưa job về pending để retry.", flush=True)
            retried.append(row["job_id"])
        return retried

    def run_async(
        self,
        job_ids: list[str],
        handler: Callable[[BatchJob, Event, Event, Callable[[dict[str, Any]], None]], str],
        *,
        max_parallel: int | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> Thread:
        self.max_parallel = max(1, int(max_parallel or self.max_parallel))
        self.cancel_event.clear()
        self._begin_run()
        self._thread = Thread(
            target=self._run_loop,
            args=(job_ids, handler),
            kwargs={"on_event": on_event, "already_running": True},
            daemon=True,
        )
        self._thread.start()
        return self._thread

    def run(
        self,
        job_ids: list[str],
        handler: Callable[[BatchJob, Event, Event, Callable[[dict[str, Any]], None]], str],
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._run_loop(job_ids, handler, on_event=on_event)

    def _run_loop(
        self,
        job_ids: list[str],
        handler: Callable[[BatchJob, Event, Event, Callable[[dict[str, Any]], None]], str],
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        already_running: bool = False,
    ) -> None:
        if not already_running:
            self._begin_run()
        try:
            jobs = self._load_jobs(job_ids)
            self._emit(on_event, {"type": "queue_started", "job_count": len(jobs), "max_parallel": self.max_parallel})
            with ThreadPoolExecutor(max_workers=self.max_parallel) as executor:
                pending = list(jobs)
                running: dict[Any, BatchJob] = {}
                while (pending or running) and not self.cancel_event.is_set():
                    while self.pause_event.is_set() and not self.cancel_event.is_set():
                        time.sleep(0.2)
                    while pending and len(running) < self.max_parallel and not self.cancel_event.is_set():
                        job = pending.pop(0)
                        future = executor.submit(self._run_one, job, handler, on_event)
                        running[future] = job
                    if not running:
                        continue
                    done, _ = wait(running.keys(), timeout=0.2, return_when=FIRST_COMPLETED)
                    for future in done:
                        running.pop(future, None)
                        future.result()
                if self.cancel_event.is_set():
                    for job in pending:
                        message = "Người dùng đã hủy job."
                        self.database.update_job(
                            job.job_id,
                            status=JobStatus.CANCELLED.value,
                            current_step="cancelled",
                            step="cancelled",
                            error_message=message,
                            error=message,
                        )
                        self._log_job(job.job_id, message, flush=True)
        finally:
            self._finish_run()
            self._emit(on_event, {"type": "queue_finished"})

    def _load_jobs(self, job_ids: list[str]) -> list[BatchJob]:
        selected = set(job_ids)
        rows = []
        for row in self.database.list_jobs_by_type("batch", statuses=set(RUNNABLE_STATUSES), limit=5000):
            if selected and row["job_id"] not in selected:
                continue
            if row.get("status") in {JobStatus.FAILED.value, JobStatus.INTERRUPTED.value}:
                row = dict(row)
                row["attempts"] = 0
            rows.append(row)
        rows.sort(key=lambda row: float(row.get("created_at") or 0.0))
        return [BatchJob.from_row(row) for row in rows]

    def _run_one(
        self,
        job: BatchJob,
        handler: Callable[[BatchJob, Event, Event, Callable[[dict[str, Any]], None]], str],
        on_event: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        max_retries = max(0, int(job.max_retries))
        attempt = int(job.attempts or 0)
        log_path = str(batch_job_log_path(job.job_id))
        self.database.update_job(job.job_id, log_path=log_path)
        with self._log_buffer_lock:
            self._log_path_persisted.add(job.job_id)
        try:
            while attempt <= max_retries and not self.cancel_event.is_set():
                attempt += 1
                try:
                    claimed = self.database.try_update_job_status(
                        job.job_id,
                        RUNNABLE_STATUSES,
                        status=JobStatus.RUNNING.value,
                        current_step="starting",
                        step="starting",
                        progress=1,
                        attempts=attempt,
                        error_message="",
                        error="",
                        log_path=log_path,
                    )
                    if not claimed:
                        self._log_job(
                            job.job_id,
                            "Bỏ qua job vì trạng thái đã thay đổi hoặc đang được queue khác xử lý.",
                            flush=True,
                        )
                        self._emit(
                            on_event, {"type": "job_skipped", "job_id": job.job_id, "status": JobStatus.SKIPPED.value}
                        )
                        return
                    # Seed throttle baseline so the first progress ticks of this attempt
                    # are debounced relative to the "starting" checkpoint we just wrote.
                    self._seed_progress_state(job.job_id, step="starting", progress=1)
                    self._log_job(job.job_id, f"Bắt đầu attempt {attempt}/{max_retries + 1}.", flush=True)
                    self._emit(on_event, {"type": "job_started", "job_id": job.job_id, "attempt": attempt})
                    output = handler(
                        job,
                        self.cancel_event,
                        self.pause_event,
                        lambda event: self._handle_job_event(job, event, on_event),
                    )
                    if self.cancel_event.is_set():
                        raise RuntimeError("Job bị hủy.")
                    self.database.update_job(
                        job.job_id,
                        status=JobStatus.SUCCESS.value,
                        current_step="done",
                        step="done",
                        progress=100,
                        output_path=output,
                        error_message="",
                        error="",
                    )
                    self._log_job(job.job_id, f"Hoàn tất job, output={output}", flush=True)
                    self._emit(
                        on_event,
                        {
                            "type": "job_finished",
                            "job_id": job.job_id,
                            "status": JobStatus.SUCCESS.value,
                            "output_path": output,
                        },
                    )
                    return
                except Exception as exc:
                    logger.exception("Batch job failed job_id=%s attempt=%s", job.job_id, attempt)
                    friendly_message, error_details = _job_error_text(exc)
                    # Lưu thông báo thân thiện vào DB (hiển thị cho người dùng), còn
                    # chi tiết kỹ thuật ghi vào log file để debug.
                    if error_details and error_details != friendly_message:
                        with contextlib.suppress(OSError):
                            append_batch_job_log(job.job_id, f"[error] {error_details}")
                    if self.cancel_event.is_set() or isinstance(exc, OperationCancelledError):
                        # OperationCancelledError = người dùng chủ động hủy (kể cả khi
                        # cancel_event của queue chưa set, vd hủy từ pipeline con) ->
                        # đánh dấu CANCELLED, KHÔNG retry, KHÔNG coi là FAILED.
                        self.database.update_job(
                            job.job_id,
                            status=JobStatus.CANCELLED.value,
                            current_step="cancelled",
                            step="cancelled",
                            error_message=friendly_message,
                            error=friendly_message,
                        )
                        self._log_job(job.job_id, f"Job đã hủy: {friendly_message}", flush=True)
                        self._emit(
                            on_event,
                            {
                                "type": "job_finished",
                                "job_id": job.job_id,
                                "status": JobStatus.CANCELLED.value,
                                "error": friendly_message,
                            },
                        )
                        return
                    if attempt > max_retries:
                        self.database.update_job(
                            job.job_id,
                            status=JobStatus.FAILED.value,
                            current_step="failed",
                            step="failed",
                            error_message=friendly_message,
                            error=friendly_message,
                            attempts=attempt,
                        )
                        self._log_job(job.job_id, f"Job lỗi sau {attempt} attempt: {friendly_message}", flush=True)
                        self._emit(
                            on_event,
                            {
                                "type": "job_finished",
                                "job_id": job.job_id,
                                "status": JobStatus.FAILED.value,
                                "error": friendly_message,
                            },
                        )
                        return
                    self.database.update_job(
                        job.job_id,
                        status=JobStatus.PENDING.value,
                        current_step=f"retry_{attempt}",
                        step=f"retry_{attempt}",
                        error_message=friendly_message,
                        error=friendly_message,
                        attempts=attempt,
                    )
                    self._log_job(job.job_id, f"Lỗi attempt {attempt}: {friendly_message}. Sẽ retry.", flush=True)
                    self._emit(
                        on_event,
                        {"type": "job_retry", "job_id": job.job_id, "attempt": attempt, "error": friendly_message},
                    )
                    self._sleep_with_cancel(min(4.0, 0.8 * attempt))
        finally:
            # Always flush buffered log lines and drop per-job throttle state so a
            # short job persists everything and long-running queues don't leak memory.
            self._cleanup_job_state(job.job_id)

    def _handle_job_event(
        self, job: BatchJob, event: dict[str, Any], on_event: Callable[[dict[str, Any]], None] | None
    ) -> None:
        progress_val: int | None = None
        if "progress" in event:
            progress_val = max(0, min(100, _safe_progress(event["progress"])))
        step_val = str(event["step"]) if "step" in event else None
        output_val = str(event["output_path"]) if "output_path" in event else None

        # Decide what (if anything) to persist. Milestones — step change, output_path —
        # write immediately. A bare progress tick is throttled per job_id so dense
        # pipelines don't hammer SQLite. log_path is intentionally NOT re-persisted
        # here: it is constant and already set once in _run_one.
        persist: dict[str, Any] = {}
        with self._progress_state_lock:
            if step_val is not None and step_val != self._last_step_written.get(job.job_id):
                persist["current_step"] = step_val
                persist["step"] = step_val
                self._last_step_written[job.job_id] = step_val
            if output_val:
                persist["output_path"] = output_val
            milestone = bool(persist)
            if progress_val is not None:
                last_prog = self._last_progress_written.get(job.job_id)
                last_time = self._last_progress_time.get(job.job_id, 0.0)
                now = time.monotonic()
                if (
                    milestone
                    or last_prog is None
                    or abs(progress_val - last_prog) >= _PROGRESS_MIN_DELTA
                    or (now - last_time) >= _PROGRESS_MIN_INTERVAL
                ):
                    persist["progress"] = progress_val
                    self._last_progress_written[job.job_id] = progress_val
                    self._last_progress_time[job.job_id] = now
        if persist:
            self.database.update_job(job.job_id, **persist)

        message = str(event.get("message") or "")
        if message and not event.get("log_path"):
            # Buffered: the handler owns its own log file when it sends log_path,
            # so we only persist messages the handler did not already write.
            self._log_job(job.job_id, message)
        # UI listeners must always see every event in realtime, regardless of throttling.
        payload = {"type": "job_event", "job_id": job.job_id, **event}
        self._emit(on_event, payload)

    def _begin_run(self) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError("Batch queue đang chạy.")
            self.running = True

    def _finish_run(self) -> None:
        with self._lock:
            self.running = False

    def _sleep_with_cancel(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < deadline and not self.cancel_event.is_set():
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

    def _log_job(self, job_id: str, message: str, *, flush: bool = False) -> None:
        """Buffer a log line for the job, flushing to file in batches.

        log_path is set once in _run_one, so we never re-persist it here. Lines are
        flushed when the buffer is large, enough time has passed, or `flush=True`
        (used for milestones like start/finish/fail/cancel so they hit disk promptly).
        """
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}"
        to_write: list[str] | None = None
        with self._log_buffer_lock:
            buffer = self._log_buffers.setdefault(job_id, [])
            buffer.append(line)
            now = time.monotonic()
            last_flush = self._log_last_flush.get(job_id, 0.0)
            should_flush = (
                flush or len(buffer) >= _LOG_FLUSH_MAX_LINES or (now - last_flush) >= _LOG_FLUSH_INTERVAL
            )
            if should_flush:
                to_write = buffer[:]
                buffer.clear()
                self._log_last_flush[job_id] = now
        if to_write:
            self._write_log_lines(job_id, to_write)

    def _write_log_lines(self, job_id: str, lines: list[str]) -> None:
        try:
            append_batch_job_log_lines(job_id, lines)
        except Exception:
            logger.exception("Cannot write batch job log job_id=%s", job_id)
        self._ensure_log_path_persisted(job_id)

    def _ensure_log_path_persisted(self, job_id: str) -> None:
        # Persist log_path exactly once per job (covers paths that log before
        # _run_one set it, e.g. add_job/pause/cancel on queued jobs).
        with self._log_buffer_lock:
            if job_id in self._log_path_persisted:
                return
            self._log_path_persisted.add(job_id)
        try:
            self.database.update_job(job_id, log_path=str(batch_job_log_path(job_id)))
        except Exception:
            logger.exception("Cannot persist batch job log_path job_id=%s", job_id)

    def _seed_progress_state(self, job_id: str, *, step: str, progress: int) -> None:
        with self._progress_state_lock:
            self._last_step_written[job_id] = step
            self._last_progress_written[job_id] = progress
            self._last_progress_time[job_id] = time.monotonic()

    def _flush_log_buffer(self, job_id: str) -> None:
        with self._log_buffer_lock:
            buffer = self._log_buffers.get(job_id)
            to_write = buffer[:] if buffer else []
            if buffer:
                buffer.clear()
                self._log_last_flush[job_id] = time.monotonic()
        if to_write:
            self._write_log_lines(job_id, to_write)

    def _cleanup_job_state(self, job_id: str) -> None:
        self._flush_log_buffer(job_id)
        with self._progress_state_lock:
            self._last_progress_written.pop(job_id, None)
            self._last_progress_time.pop(job_id, None)
            self._last_step_written.pop(job_id, None)
        with self._log_buffer_lock:
            self._log_buffers.pop(job_id, None)
            self._log_last_flush.pop(job_id, None)
            self._log_path_persisted.discard(job_id)

    def _emit(self, on_event: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
        if not on_event:
            return
        # The event callback crosses into UI/host code. A buggy listener must
        # never break queue orchestration (which would silently abandon every
        # remaining job), so failures here are logged and swallowed.
        try:
            on_event(event)
        except Exception:
            logger.exception("Batch queue event callback raised for event=%s", event.get("type"))


def _safe_progress(value: Any) -> int:
    """Coerce a progress value to int, tolerating floats/strings/None.

    A malformed progress value from a handler must not raise (which would mark
    an otherwise-successful job as failed); fall back to 0 instead.
    """
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _job_error_text(exc: Exception) -> tuple[str, str]:
    """Tách lỗi job thành (thông báo thân thiện, chi tiết kỹ thuật).

    - AppError: dùng ``message`` thân thiện cho UI/DB và gộp ``title`` + ``details``
      kỹ thuật cho log/debug.
    - Lỗi lạ khác: giữ nguyên ``str(exc)`` để vẫn đủ thông tin debug.
    """
    if isinstance(exc, AppError):
        friendly = exc.message or str(exc) or exc.title
        detail_parts = [f"{type(exc).__name__}: {exc.message}"]
        if exc.details:
            detail_parts.append(str(exc.details))
        return friendly, "\n".join(detail_parts)
    text = str(exc) or exc.__class__.__name__
    return text, f"{type(exc).__name__}: {text}"



def cache_recap_chunks(
    database: AppDatabase, *, source: str, chunks: list[dict[str, Any]], job_prefix: str
) -> list[str]:
    job_ids: list[str] = []
    for chunk in chunks:
        chunk_index = int(chunk.get("index") or len(job_ids) + 1)
        job_id = f"{job_prefix}:chunk:{chunk_index:04d}"
        database.upsert_job(
            JobRecord(
                job_id=job_id,
                source=source,
                job_type="recap_chunk",
                status=JobStatus.SUCCESS.value,
                step="chunked",
                progress=100,
                payload=chunk,
                input_path=source,
                input_type="video",
                workflow_type="recap_chunk",
            )
        )
        job_ids.append(job_id)
    return job_ids


def cache_recap_result(database: AppDatabase, *, source: str, payload: dict[str, Any], job_id: str) -> None:
    database.upsert_job(
        JobRecord(
            job_id=job_id,
            source=source,
            job_type="recap_result",
            status=JobStatus.SUCCESS.value,
            step="done",
            progress=100,
            output_path=str(payload.get("output_path") or ""),
            payload=payload,
            input_path=source,
            input_type="video",
            workflow_type="recap_result",
        )
    )
