from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
)

from app.core.batch_queue import BatchJob
from app.core.downloader import detect_platform
from app.core.media_probe import MediaProbe
from app.ui.base_tab import BaseTab

if TYPE_CHECKING:
    from app.core.batch_queue import BatchQueue


# Các chế độ workflow ứng với từng điểm dừng của pipeline
# import -> ASR -> dịch -> TTS -> render (giống run_auto_subtitle_workflow).
WORKFLOW_MODES: list[tuple[str, str]] = [
    ("Chỉ tạo phụ đề (import → ASR)", "srt_only"),
    ("Phụ đề + dịch (import → ASR → dịch)", "srt_translate"),
    ("Phụ đề + dịch + lồng tiếng (import → ASR → dịch → TTS)", "srt_translate_tts"),
    ("Vietsub + lồng tiếng + render (đầy đủ)", "vietsub_voice_render"),
]
DEFAULT_WORKFLOW_MODE = "vietsub_voice_render"

# Phần mở rộng video local được chấp nhận (file dialog / folder / kéo-thả).
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
)


class ImportTab(BaseTab):
    source_added = Signal(str)
    source_selected = Signal(str)
    workflow_requested = Signal(list)

    def __init__(self, media_probe: MediaProbe, output_dir: str, batch_queue: BatchQueue | None = None):
        super().__init__("Nhập video", "Nhập URL hoặc file local, kiểm tra metadata và đưa vào workflow.")
        self.setAcceptDrops(True)
        self.media_probe = media_probe
        self.output_dir = output_dir
        self.batch_queue = batch_queue

        _frame, layout = self.panel("Nguồn video")
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Dán URL hoặc đường dẫn file local")
        self.urls_input = QPlainTextEdit()
        self.urls_input.setPlaceholderText("Dán danh sách URL, mỗi dòng một link")
        layout.addWidget(self.url_input)
        layout.addWidget(self.urls_input)

        mode_form = QFormLayout()
        self.workflow_mode = QComboBox()
        for label, value in WORKFLOW_MODES:
            self.workflow_mode.addItem(label, value)
        self.set_workflow_mode(DEFAULT_WORKFLOW_MODE)
        mode_form.addRow("Chế độ workflow", self.workflow_mode)
        layout.addLayout(mode_form)

        row, buttons = self.button_row(
            [
                ("add", "Thêm video"),
                ("file", "Thêm file"),
                ("folder", "Thêm folder"),
                ("paste", "Dán danh sách URL"),
                ("remove", "Xóa item"),
                ("clear", "Xóa tất cả"),
                ("probe", "Kiểm tra file"),
                ("workflow", "Bắt đầu workflow"),
            ]
        )
        layout.addLayout(row)
        buttons["add"].clicked.connect(self.add_video)
        buttons["file"].clicked.connect(self.add_file_dialog)
        buttons["folder"].clicked.connect(self.add_folder_dialog)
        buttons["paste"].clicked.connect(self.add_url_list)
        buttons["remove"].clicked.connect(self.remove_selected)
        buttons["clear"].clicked.connect(self.clear_sources)
        buttons["probe"].clicked.connect(self.probe_selected)
        buttons["workflow"].clicked.connect(self.start_workflow)

        _table_frame, table_layout = self.panel("Danh sách")
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            [
                "Tên file",
                "Duration",
                "Resolution",
                "FPS",
                "Audio codec",
                "Video codec",
                "Nguồn",
                "Trạng thái",
                "Output folder",
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._emit_selected_source)
        table_layout.addWidget(self.table)

    def add_video(self) -> None:
        source = self.url_input.text().strip()
        if source:
            self.add_source(source)
            self.url_input.clear()
            return
        self.add_file_dialog()

    def _existing_sources(self) -> set[str]:
        return {self._source_for_row(row) for row in range(self.table.rowCount())}

    def add_source(self, source: str) -> bool:
        source = (source or "").strip()
        if not source:
            self.log_requested.emit("Chưa có URL hoặc file video để thêm")
            return False

        # Tránh thêm trùng nguồn (kéo-thả lại, dán lại danh sách) để không tạo
        # job batch trùng xử lý cùng một video hai lần.
        if source in self._existing_sources():
            self.log_requested.emit(f"Bỏ qua nguồn trùng đã có trong danh sách: {source}")
            self._select_source(source)
            return False

        row = self.table.rowCount()
        self.table.insertRow(row)
        platform = detect_platform(source)
        name = Path(source).name if platform == "local" else source[:80]
        values = [name, "", "", "", "", "", platform, "queued", self.output_dir]
        for col, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setData(Qt.ItemDataRole.UserRole, source)
            self.table.setItem(row, col, item)

        self.table.selectRow(row)
        self.source_added.emit(source)
        self.source_selected.emit(source)
        self.log_requested.emit(f"Đã thêm nguồn: {source}")
        return True

    def _select_source(self, source: str) -> None:
        for row in range(self.table.rowCount()):
            if self._source_for_row(row) == source:
                self.table.selectRow(row)
                return

    def add_url_list(self) -> None:
        added = 0
        skipped = 0
        for line in self.urls_input.toPlainText().splitlines():
            source = line.strip()
            if not source:
                continue
            if self.add_source(source):
                added += 1
            else:
                skipped += 1
        if added or skipped:
            message = f"Đã thêm {added} nguồn từ danh sách"
            if skipped:
                message += f" (bỏ qua {skipped} nguồn trùng/không hợp lệ)"
            self.log_requested.emit(message)

    def add_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn video",
            str(Path.home()),
            "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All (*.*)",
        )
        for path in files:
            self.add_source(path)

    def add_folder_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn folder video", str(Path.home()))
        if not folder:
            return
        count = 0
        for path in sorted(Path(folder).glob("*")):
            if path.suffix.lower() in VIDEO_EXTENSIONS and self.add_source(str(path)):
                count += 1
        self.log_requested.emit(f"Đã thêm {count} video từ folder")

    def remove_selected(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)
        if rows:
            self.log_requested.emit(f"Đã xóa {len(rows)} item khỏi danh sách import")
        self._emit_selected_source()

    def clear_sources(self) -> None:
        self.table.setRowCount(0)
        self.source_selected.emit("")
        self.log_requested.emit("Đã xóa tất cả nguồn import")

    def probe_selected(self) -> None:
        rows = [index.row() for index in self.table.selectionModel().selectedRows()]
        if not rows:
            rows = list(range(self.table.rowCount()))

        for row in rows:
            source = self._source_for_row(row)
            platform = self.table.item(row, 6).text()
            if platform != "local":
                self.table.setItem(row, 7, QTableWidgetItem("URL cần yt-dlp trước khi probe"))
                continue
            try:
                info = self.media_probe.probe(source)
                updates = [
                    Path(info.path).name,
                    f"{info.duration:.2f}s",
                    info.resolution,
                    str(info.fps or ""),
                    info.audio_codec,
                    info.video_codec,
                    "local",
                    "ok",
                    self.output_dir,
                ]
                for col, value in enumerate(updates):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, source)
                    self.table.setItem(row, col, item)
            except Exception as exc:
                self.table.setItem(row, 7, QTableWidgetItem(f"error: {exc}"))
                self.log_requested.emit(f"Lỗi kiểm tra file: {exc}")

    def set_workflow_mode(self, mode: str) -> None:
        index = self.workflow_mode.findData(mode)
        if index >= 0:
            self.workflow_mode.setCurrentIndex(index)

    def workflow_mode_value(self) -> str:
        return str(self.workflow_mode.currentData() or DEFAULT_WORKFLOW_MODE)

    def import_sources(self) -> list[tuple[str, str]]:
        """Trả về danh sách (source, input_type) cho mọi dòng đã import."""
        sources: list[tuple[str, str]] = []
        for row in range(self.table.rowCount()):
            source = self._source_for_row(row)
            if not source:
                continue
            # Khớp với WorkflowRunner._prepare_input: chỉ http(s):// mới là URL,
            # còn lại (kể cả đường dẫn ổ đĩa Windows C:\...) là video local.
            input_type = "url" if source.startswith(("http://", "https://")) else "video"
            sources.append((source, input_type))
        return sources

    def build_workflow_jobs(self, mode: str | None = None) -> list[BatchJob]:
        """Tạo BatchJob cho từng video đã import theo chế độ workflow đã chọn.

        Pipeline mỗi job: import -> ASR -> dịch -> TTS -> render (tùy chế độ),
        khớp với run_auto_subtitle_workflow trong main_window.
        """
        workflow_type = mode or self.workflow_mode_value()
        jobs: list[BatchJob] = []
        for source, input_type in self.import_sources():
            settings = {
                "workflow_type": workflow_type,
                "input_type": input_type,
                "output_dir": self.output_dir,
                "rights_confirmed": False,
                "max_retries": 1,
            }
            jobs.append(
                BatchJob(
                    input_path=source,
                    input_type=input_type,
                    workflow_type=workflow_type,
                    settings=settings,
                    job_id=f"import_{uuid.uuid4().hex[:12]}",
                    max_retries=1,
                )
            )
        return jobs

    def start_workflow(self) -> None:
        jobs = self.build_workflow_jobs()
        if not jobs:
            self.log_requested.emit("Chưa có video nào trong danh sách import để chạy workflow")
            return

        mode_label = self.workflow_mode.currentText()
        if self.batch_queue is not None:
            for job in jobs:
                self.batch_queue.add_job(job)
            self._mark_rows_status("đã đưa vào hàng đợi")
            self.log_requested.emit(f"Đã đẩy {len(jobs)} video vào Batch Queue (workflow: {mode_label})")
        else:
            self.log_requested.emit(f"Bắt đầu workflow cho {len(jobs)} video (workflow: {mode_label})")
        self.workflow_requested.emit(jobs)

    def _mark_rows_status(self, status: str) -> None:
        for row in range(self.table.rowCount()):
            source = self._source_for_row(row)
            item = QTableWidgetItem(status)
            item.setData(Qt.ItemDataRole.UserRole, source)
            self.table.setItem(row, 7, item)

    def current_source(self) -> str:
        selection = self.table.selectionModel()
        if selection is None:
            return ""
        rows = selection.selectedRows()
        if not rows:
            return ""
        return self._source_for_row(rows[0].row())

    def _source_for_row(self, row: int) -> str:
        item = self.table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or item.text()).strip()

    def _emit_selected_source(self) -> None:
        self.source_selected.emit(self.current_source())

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        added = 0
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if Path(local_path).suffix.lower() not in VIDEO_EXTENSIONS:
                self.log_requested.emit(f"Bỏ qua file không phải video: {local_path}")
                continue
            if self.add_source(local_path):
                added += 1
        if added:
            self.log_requested.emit(f"Đã kéo-thả {added} video vào danh sách")
        event.acceptProposedAction()
