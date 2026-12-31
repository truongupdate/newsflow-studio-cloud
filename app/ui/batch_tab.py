from __future__ import annotations

import csv
import uuid
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
)

from app.core.batch_queue import BatchJob, BatchQueue, JobStatus
from app.core.database import AppDatabase
from app.ui.base_tab import BaseTab


class BatchTab(BaseTab):
    run_selected_requested = Signal(list)
    run_all_requested = Signal()
    pause_requested = Signal()
    resume_requested = Signal()
    cancel_requested = Signal()
    stop_all_requested = Signal()
    retry_failed_requested = Signal(list)

    def __init__(self, database: AppDatabase):
        super().__init__("Batch Queue", "Quản lý nhiều job video thật, lưu SQLite, retry lỗi và chạy song song.")
        self.database = database
        self.job_rows: dict[str, int] = {}

        self._build_add_panel()
        self._build_control_panel()
        self._build_table_panel()
        self.refresh()
        self.set_running(False)
        self.update_config_summary()

    def _build_add_panel(self) -> None:
        _frame, layout = self.panel("Thêm job")
        form = QFormLayout()
        self.workflow = QComboBox()
        for label, value in [
            ("Chỉ tạo SRT", "srt_only"),
            ("Tạo SRT + dịch", "srt_translate"),
            ("Tạo SRT + dịch + TTS", "srt_translate_tts"),
            ("Vietsub + lồng tiếng + render", "vietsub_voice_render"),
            ("Review recap", "review_recap"),
            ("Render từ video + SRT có sẵn", "render_with_srt"),
            ("Merge video", "merge_video"),
            ("AI video generation batch", "ai_video_batch"),
        ]:
            self.workflow.addItem(label, value)
        self.workflow.addItem("Full auto da ngon ngu + eval/retry", "auto_translate_eval")
        form.addRow("Workflow", self.workflow)
        layout.addLayout(form)
        _queue_frame, queue_layout = self.config_panel("Retry / Timeout", "Retry / quyền xử lý")
        queue_form = QFormLayout()
        self.max_retries = QSpinBox()
        self.max_retries.setRange(0, 10)
        self.max_retries.setValue(1)
        self.rights_confirmed = QCheckBox("Tôi có quyền xử lý/tải các URL đã thêm")
        queue_form.addRow("Retry/job", self.max_retries)
        queue_form.addRow("", self.rights_confirmed)
        queue_layout.addLayout(queue_form)
        row, buttons = self.button_row(
            [
                ("files", "Thêm file video"),
                ("folder", "Thêm folder video"),
                ("urls", "Thêm danh sách URL"),
                ("import", "Import CSV/TXT"),
                ("refresh", "Refresh"),
            ]
        )
        layout.addLayout(row)
        buttons["files"].clicked.connect(self.add_video_files)
        buttons["folder"].clicked.connect(self.add_video_folder)
        buttons["urls"].clicked.connect(self.add_url_list)
        buttons["import"].clicked.connect(self.import_list_file)
        buttons["refresh"].clicked.connect(self.refresh)

    def _build_control_panel(self) -> None:
        _frame, layout = self.panel("Điều khiển queue")
        _control_config, control_config_layout = self.config_panel("Song song", "Song song / concurrency")
        form = QFormLayout()
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 16)
        self.parallel.setValue(1)
        form.addRow("Số job chạy song song", self.parallel)
        control_config_layout.addLayout(form)
        row, self.buttons = self.button_row(
            [
                ("run_selected", "Run selected"),
                ("run_all", "Run all"),
                ("pause", "Pause"),
                ("resume", "Resume"),
                ("cancel", "Cancel"),
                ("retry", "Retry failed"),
                ("remove", "Remove selected"),
                ("clear", "Clear completed"),
                ("stop", "Stop all"),
            ]
        )
        layout.addLayout(row)
        self.buttons["run_selected"].clicked.connect(lambda: self.run_selected_requested.emit(self.selected_job_ids()))
        self.buttons["run_all"].clicked.connect(self.run_all_requested.emit)
        self.buttons["pause"].clicked.connect(self.pause_requested.emit)
        self.buttons["resume"].clicked.connect(self.resume_requested.emit)
        self.buttons["cancel"].clicked.connect(self.cancel_requested.emit)
        self.buttons["retry"].clicked.connect(lambda: self.retry_failed_requested.emit(self.selected_job_ids()))
        self.buttons["remove"].clicked.connect(self.remove_selected)
        self.buttons["clear"].clicked.connect(self.clear_completed)
        self.buttons["stop"].clicked.connect(self.stop_all_requested.emit)
        self.total_progress = QProgressBar()
        self.total_progress.setRange(0, 100)
        layout.addWidget(self.total_progress)
        self.status_label = QLabel("Chưa chạy batch")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

    def _build_table_panel(self) -> None:
        _frame, layout = self.panel("Job queue")
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["Chọn", "Tên video", "Workflow", "Trạng thái", "Bước", "Progress", "Output", "Error", "Log", "Output"]
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(300)
        layout.addWidget(self.table)
        self.live_log = QPlainTextEdit()
        self.live_log.setReadOnly(True)
        self.live_log.setMinimumHeight(150)
        self.live_log.setPlaceholderText("Log live của batch")
        layout.addWidget(self.live_log)

    def add_video_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Thêm file video", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"
        )
        if paths:
            self._create_jobs(paths, input_type="video")

    def add_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Thêm folder video")
        if not folder:
            return
        workflow = self.workflow.currentData()
        if workflow == "merge_video":
            self._create_jobs([folder], input_type="folder")
            return
        videos = [str(path) for path in sorted(Path(folder).iterdir()) if path.suffix.lower() in VIDEO_EXTENSIONS]
        self._create_jobs(videos, input_type="video")

    def add_url_list(self) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "Thêm URL", "Mỗi dòng một URL video:")
        if ok:
            urls = [line.strip() for line in text.splitlines() if line.strip()]
            self._create_jobs(urls, input_type="url")

    def import_list_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import CSV/TXT", "", "List (*.txt *.csv);;All files (*.*)")
        if not path:
            return
        items: list[str] = []
        target = Path(path)
        if target.suffix.lower() == ".csv":
            with target.open("r", encoding="utf-8-sig", newline="") as handle:
                for row in csv.reader(handle):
                    if row and row[0].strip():
                        items.append(row[0].strip())
        else:
            items = [line.strip() for line in target.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        self._create_jobs(items, input_type="url_or_file")

    def _create_jobs(self, inputs: list[str], *, input_type: str) -> None:
        workflow = str(self.workflow.currentData() or "srt_only")
        if not inputs:
            self.append_log("Không có input hợp lệ để thêm job.")
            return
        queue = BatchQueue(self.database)
        created: list[str] = []
        if workflow == "merge_video" and len(inputs) > 1 and input_type in {"video", "url_or_file"}:
            merge_paths = [source.strip() for source in inputs if source.strip()]
            settings = {
                "workflow_type": workflow,
                "input_type": "video_list",
                "merge_paths": merge_paths,
                "rights_confirmed": self.rights_confirmed.isChecked(),
                "max_retries": self.max_retries.value(),
            }
            job = BatchJob(
                input_path=merge_paths[0],
                input_type="video_list",
                workflow_type=workflow,
                settings=settings,
                job_id=f"batch_{uuid.uuid4().hex[:12]}",
                max_retries=self.max_retries.value(),
            )
            created.append(queue.add_job(job))
            self.append_log(f"Đã thêm 1 job merge cho {len(merge_paths)} video.")
            self.refresh()
            return
        for source in inputs:
            source = source.strip()
            if not source:
                continue
            actual_type = input_type
            if input_type == "url_or_file":
                actual_type = "url" if source.startswith(("http://", "https://")) else "video"
            settings = {
                "workflow_type": workflow,
                "input_type": actual_type,
                "rights_confirmed": self.rights_confirmed.isChecked(),
                "max_retries": self.max_retries.value(),
            }
            job = BatchJob(
                input_path=source,
                input_type=actual_type,
                workflow_type=workflow,
                settings=settings,
                job_id=f"batch_{uuid.uuid4().hex[:12]}",
                max_retries=self.max_retries.value(),
            )
            created.append(queue.add_job(job))
        self.append_log(f"Đã thêm {len(created)} job thật vào SQLite.")
        self.refresh()

    def refresh(self) -> None:
        jobs = self.database.list_jobs_by_type("batch", limit=1000)
        self.job_rows = {}
        self.table.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            job_id = str(job["job_id"])
            self.job_rows[job_id] = row
            check = QTableWidgetItem("")
            check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, check)
            source = str(job.get("input_path") or job.get("source") or "")
            values = [
                Path(source).name or source,
                self._workflow_label(str(job.get("workflow_type") or job.get("job_type") or "")),
                str(job.get("status") or ""),
                str(job.get("current_step") or job.get("step") or ""),
                str(job.get("output_path") or ""),
                str(job.get("error_message") or job.get("error") or ""),
            ]
            for col, value in enumerate(values, start=1):
                target_col = col if col < 5 else col + 1
                item = QTableWidgetItem(value)
                if target_col == 1:
                    item.setData(Qt.ItemDataRole.UserRole, job_id)
                    item.setToolTip(source)
                elif target_col in {6, 7}:
                    item.setToolTip(value)
                self.table.setItem(row, target_col, item)
            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setValue(max(0, min(100, int(job.get("progress") or 0))))
            progress.setFormat("%p%")
            self.table.setCellWidget(row, 5, progress)
            log_button = QPushButton("Mở log")
            log_button.clicked.connect(lambda _checked=False, path=str(job.get("log_path") or ""): self.open_path(path))
            self.table.setCellWidget(row, 8, log_button)
            output_button = QPushButton("Mở output")
            output_button.clicked.connect(
                lambda _checked=False, path=str(job.get("output_path") or ""): self.open_output(path)
            )
            self.table.setCellWidget(row, 9, output_button)
        self._update_total_progress(jobs)

    def selected_job_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            id_item = self.table.item(row, 1)
            if item and id_item and item.checkState() == Qt.CheckState.Checked:
                ids.append(str(id_item.data(Qt.ItemDataRole.UserRole)))
        return ids

    def all_runnable_job_ids(self) -> list[str]:
        jobs = self.database.list_jobs_by_type(
            "batch",
            statuses={"pending", "failed", "interrupted", "queued"},
            limit=1000,
        )
        return [job["job_id"] for job in jobs]

    def remove_selected(self) -> None:
        ids = self.selected_job_ids()
        self.database.delete_jobs(ids)
        self.append_log(f"Đã xóa {len(ids)} job đã chọn.")
        self.refresh()

    def clear_completed(self) -> None:
        count = self.database.clear_jobs_by_status(
            [JobStatus.SUCCESS.value, JobStatus.DONE.value], job_type_prefix="batch"
        )
        self.append_log(f"Đã xóa {count} job hoàn tất.")
        self.refresh()

    def handle_batch_event(self, event: dict) -> None:
        message = str(event.get("message") or "")
        if message:
            job_id = str(event.get("job_id") or "")
            prefix = f"{job_id}: " if job_id else ""
            self.append_log(prefix + message)
        if event.get("type") in {"job_event", "job_started", "job_finished", "job_retry", "queue_finished"}:
            self.refresh()
        if event.get("type") == "queue_finished":
            self.set_running(False, "Batch đã hoàn tất.")

    def append_log(self, message: str) -> None:
        self.live_log.appendPlainText(message)
        self.log_requested.emit(message)

    def set_running(self, running: bool, message: str = "") -> None:
        for key, button in self.buttons.items():
            if key in {"pause", "resume", "cancel", "stop"}:
                button.setEnabled(running)
            else:
                button.setEnabled(not running)
        if message:
            self.status_label.setText(message)

    def open_path(self, path: str) -> None:
        if not path:
            self.append_log("Job chưa có log path.")
            return
        target = Path(path)
        if not target.exists():
            self.append_log(f"Không tìm thấy log: {path}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def open_output(self, path: str) -> None:
        if not path:
            self.append_log("Job chưa có output.")
            return
        target = Path(path)
        if target.is_file() or target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        else:
            self.append_log(f"Không tìm thấy output: {path}")

    def _update_total_progress(self, jobs: list[dict]) -> None:
        if not jobs:
            self.total_progress.setValue(0)
            self.status_label.setText("Chưa có job batch.")
            return
        total = sum(int(job.get("progress") or 0) for job in jobs)
        self.total_progress.setValue(int(total / len(jobs)))
        running = sum(1 for job in jobs if job.get("status") == "running")
        failed = sum(1 for job in jobs if job.get("status") == "failed")
        success = sum(1 for job in jobs if job.get("status") in {"success", "done"})
        self.status_label.setText(f"Tổng job: {len(jobs)} | Running: {running} | Success: {success} | Failed: {failed}")

    def _workflow_label(self, value: str) -> str:
        if value.startswith("batch:"):
            value = value.split(":", 1)[1]
        for index in range(self.workflow.count()):
            if self.workflow.itemData(index) == value:
                return self.workflow.itemText(index)
        return value

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self.workflow.currentText(),
                f"{self.parallel.value()} job song song",
                f"Retry {self.max_retries.value()}",
                "Đã xác nhận quyền" if self.rights_confirmed.isChecked() else "Chưa xác nhận quyền",
            ]
        )


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
