# Central durable job queue panel used by Video Studio.
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import JobStatus, JobType
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.services.job_queue import QueueJob, QueueManager
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_or_selected_table_rows,
    install_table_checkboxes,
    make_checkable_item,
)

_COLUMN_LABEL_KEYS = (
    "job_queue.col_id",
    "job_queue.col_type",
    "job_queue.col_title",
    "job_queue.col_video",
    "job_queue.col_account",
    "job_queue.col_status",
    "job_queue.col_progress",
    "job_queue.col_worker",
    "job_queue.col_retries",
    "job_queue.col_error",
)

def _job_type_label(value: JobType) -> str:
    """Return a translated durable-job type label."""
    label = tr(f"job_type.{value.value}")
    return value.value if label.startswith("job_type.") else label

def _job_status_label(value: JobStatus) -> str:
    """Return a translated durable-job status label."""
    label = tr(f"job_status.{value.value}")
    return value.value if label.startswith("job_status.") else label


def _value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(getattr(value, "value", value))


class JobQueuePanel(QWidget):
    status_message = Signal(str)

    def __init__(
        self,
        *,
        queue_manager: QueueManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._queue = queue_manager
        self._workers: list[Any] = []
        self._row_job_ids: list[str] = []
        self._build_ui()
        self._set_actions_enabled(queue_manager is not None)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.title_label = QLabel(tr("job_queue.title"))
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.refresh_button = QPushButton(tr("common.refresh"))
        self.pause_button = QPushButton(tr("job_queue.pause"))
        self.resume_button = QPushButton(tr("job_queue.resume"))
        self.retry_button = QPushButton(tr("job_queue.retry"))
        self.cancel_button = QPushButton(tr("job_queue.cancel"))
        self.clear_done_button = QPushButton(tr("job_queue.clear_done"))
        self.clear_failed_button = QPushButton(tr("job_queue.clear_failed"))
        for button in (
            self.refresh_button,
            self.pause_button,
            self.resume_button,
            self.retry_button,
            self.cancel_button,
            self.clear_done_button,
            self.clear_failed_button,
        ):
            header.addWidget(button)
        layout.addLayout(header)

        self.table = QTableWidget(0, len(_COLUMN_LABEL_KEYS))
        self.table.setHorizontalHeaderLabels([tr(key) for key in _COLUMN_LABEL_KEYS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        install_table_checkboxes(self.table)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(180)
        layout.addWidget(self.table, 1)

        self.refresh_button.clicked.connect(self.refresh)
        self.pause_button.clicked.connect(self.pause_queue)
        self.resume_button.clicked.connect(self.resume_queue)
        self.retry_button.clicked.connect(self.retry_selected)
        self.cancel_button.clicked.connect(self.cancel_selected)
        self.clear_done_button.clicked.connect(self.clear_completed)
        self.clear_failed_button.clicked.connect(self.clear_failed)

    def retranslate_ui(self) -> None:
        """Update labels/buttons/table headers in the active language."""
        self.title_label.setText(tr("job_queue.title"))
        self.refresh_button.setText(tr("common.refresh"))
        self.pause_button.setText(tr("job_queue.pause"))
        self.resume_button.setText(tr("job_queue.resume"))
        self.retry_button.setText(tr("job_queue.retry"))
        self.cancel_button.setText(tr("job_queue.cancel"))
        self.clear_done_button.setText(tr("job_queue.clear_done"))
        self.clear_failed_button.setText(tr("job_queue.clear_failed"))
        self.table.setHorizontalHeaderLabels([tr(key) for key in _COLUMN_LABEL_KEYS])

    def set_queue_manager(self, queue_manager: QueueManager) -> None:
        self._queue = queue_manager
        self._set_actions_enabled(True)
        self.refresh()

    def selected_job_ids(self) -> list[str]:
        rows = checked_or_selected_table_rows(self.table)
        return [self._row_job_ids[row] for row in rows if 0 <= row < len(self._row_job_ids)]

    def refresh(self) -> None:
        if self._queue is None:
            return
        worker = self._spawn(self._queue.list_jobs)
        worker.finished_ok.connect(self._apply_jobs)
        worker.error.connect(self._emit_error)
        worker.start()

    def pause_queue(self) -> None:
        if self._queue is None:
            return
        self._queue.pause_queue()
        self.status_message.emit(tr("job_queue.paused"))

    def resume_queue(self) -> None:
        if self._queue is None:
            return
        self._queue.resume_queue()
        self.status_message.emit(tr("job_queue.resumed"))

    def retry_selected(self) -> None:
        self._run_selected_action(self._retry_selected_jobs, "job_queue.retried")

    def cancel_selected(self) -> None:
        self._run_selected_action(self._cancel_selected_jobs, "job_queue.cancelled")

    def clear_completed(self) -> None:
        self._run_queue_action(
            lambda: self._queue.clear_completed(), "job_queue.cleared_done"
        )

    def clear_failed(self) -> None:
        self._run_queue_action(lambda: self._queue.clear_failed(), "job_queue.cleared_failed")

    async def _retry_selected_jobs(self) -> int:
        assert self._queue is not None
        count = 0
        for job_id in self.selected_job_ids():
            if await self._queue.retry_job(job_id) is not None:
                count += 1
        return count

    async def _cancel_selected_jobs(self) -> int:
        assert self._queue is not None
        count = 0
        for job_id in self.selected_job_ids():
            if await self._queue.cancel_job(job_id) is not None:
                count += 1
        return count

    def _run_selected_action(
        self,
        action: Callable[[], Awaitable[int]],
        message: str,
    ) -> None:
        if self._queue is None:
            return
        if not self.selected_job_ids():
            self.status_message.emit(tr("job_queue.select_first"))
            return
        self._run_queue_action(action, message)

    def _run_queue_action(
        self,
        action: Callable[[], Awaitable[int]],
        message: str,
    ) -> None:
        if self._queue is None:
            return
        worker = self._spawn(action)
        worker.finished_ok.connect(lambda count: self._on_action_finished(count, message))
        worker.error.connect(self._emit_error)
        worker.start()

    def _on_action_finished(self, count: object, message: str) -> None:
        total = count if isinstance(count, int) else 0
        self.status_message.emit(tr(message, count=total))
        self.refresh()

    def _apply_jobs(self, jobs: object) -> None:
        if not isinstance(jobs, list):
            return
        self._row_job_ids = []
        self.table.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            if not isinstance(job, QueueJob):
                continue
            self._row_job_ids.append(job.id)
            values = (
                job.id,
                _job_type_label(job.type),
                job.title,
                _value(job.video_id),
                _value(job.account_id),
                _job_status_label(job.status),
                f"{job.progress}%",
                _value(job.worker_id),
                f"{job.retry_count}/{job.max_retries}",
                _value(job.error_message),
            )
            for column, text in enumerate(values):
                item = (
                    make_checkable_item(text, data=job.id)
                    if column == 0
                    else QTableWidgetItem(text)
                )
                if column not in (2, 9):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
        self.status_message.emit(tr("job_queue.loaded", count=len(self._row_job_ids)))

    def _set_actions_enabled(self, enabled: bool) -> None:
        for button in (
            self.refresh_button,
            self.pause_button,
            self.resume_button,
            self.retry_button,
            self.cancel_button,
            self.clear_done_button,
            self.clear_failed_button,
        ):
            button.setEnabled(enabled)

    def _emit_error(self, message: str) -> None:
        self.status_message.emit(tr("job_queue.error", message=message))

    def _spawn(self, coro_factory: Callable[[], Awaitable[object]]) -> Any:
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)
        return worker
