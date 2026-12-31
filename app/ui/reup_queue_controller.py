"""Queue lifecycle controller for the Reup tab.

Extracted from ``reup_tab.py`` to isolate the worker/queue orchestration from
the (large) widget code. ``ReupTab`` owns one ``ReupQueueController`` and keeps
thin delegating methods so its public API (``run_jobs``, ``pause_queue`` ...)
and the ``owner.queue`` attribute used by sibling pages stay unchanged.

The controller never touches widgets directly; it calls back into the owner for
UI side effects (logging, refresh, running-state toggling) and to resolve the
list of jobs to run when none are supplied.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QThreadPool

from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.reup.queue import ReupQueue
from app.core.reup.token_store import TokenVault
from app.core.workers.worker import FunctionWorker
from app.ui.reup_preflight import compute_due_scheduled_job_ids


class ReupQueueController:
    """Owns the ``ReupQueue`` and the background worker that runs it."""

    def __init__(self, owner: Any, database: AppDatabase, config: AppConfig, vault: TokenVault):
        self.owner = owner
        self.database = database
        self.config = config
        self.vault = vault
        self.thread_pool = QThreadPool.globalInstance()
        self.queue = self._new_queue()
        self._worker: FunctionWorker | None = None

    # -- queue construction -------------------------------------------------
    def _new_queue(self) -> ReupQueue:
        return ReupQueue(
            self.database,
            vault=self.vault,
            delay_seconds=5,
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            output_dir=self.config.output_dir,
        )

    def mark_interrupted_running_jobs(self) -> int:
        return self.queue.mark_interrupted_running_jobs()

    @property
    def is_running(self) -> bool:
        return self._worker is not None

    # -- run / schedule -----------------------------------------------------
    def run_jobs(self, job_ids: list[str] | None = None) -> None:
        if self._worker is not None:
            self.owner.append_log("Reup Queue đang chạy, hãy chờ hoặc bấm hủy.")
            return
        selected = job_ids or self.owner.current_pane().selected_or_pending_job_ids()
        if not selected:
            self.owner.append_log("Không có job pending/failed/retrying để chạy.")
            return
        self.queue = self._new_queue()
        self.owner._set_running(True)
        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            self.queue.run(selected, on_event=lambda event: worker.signals.status.emit(event))
            return {"job_ids": selected}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._worker = worker
        worker.signals.status.connect(self.owner.handle_queue_event)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_queue_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_queue_error(message, trace, worker))
        self.thread_pool.start(worker)

    def run_due_scheduled_jobs(self) -> None:
        if self._worker is not None:
            return
        due_ids = compute_due_scheduled_job_ids(self.database)
        if due_ids:
            self.owner.append_log(f"Đến giờ đăng: tự chạy {len(due_ids)} job đã hẹn lịch.")
            self.run_jobs(due_ids)

    # -- queue commands -----------------------------------------------------
    def cancel(self, job_id: str | None = None) -> None:
        if job_id:
            self.queue.cancel(job_id)
        else:
            self.queue.cancel()

    def pause(self) -> None:
        self.queue.pause()

    def resume(self) -> None:
        self.queue.resume()

    def retry_job(self, job_id: str) -> None:
        self.queue.retry_job(job_id)

    def add_job(self, job, *, draft: bool = False) -> str:
        return self.queue.add_job(job, draft=draft)

    # -- worker callbacks ---------------------------------------------------
    def _on_queue_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        if self._worker is worker:
            self._worker = None
        self.owner._set_running(False)
        self.owner.refresh_all()
        self.owner.append_log(f"Reup Queue hoàn tất lượt chạy {len(result.get('job_ids') or [])} job.")

    def _on_queue_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        del trace
        if self._worker is worker:
            self._worker = None
        self.owner._set_running(False)
        self.owner.refresh_all()
        self.owner.append_log(f"Reup Queue lỗi: {message}")
