from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
)

from app.core.media_probe import MediaInfo
from app.core.merger import MergeAnalysis
from app.ui.base_tab import BaseTab

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


class DropVideoTable(QTableWidget):
    files_dropped = Signal(list)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths: list[str] = []
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if path:
                    paths.append(path)
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class MergerTab(BaseTab):
    files_selected = Signal(list)
    check_requested = Signal()
    normalize_requested = Signal()
    merge_requested = Signal()
    cancel_requested = Signal()
    open_output_requested = Signal()

    def __init__(self):
        super().__init__(
            "Merge Video", "Ghép nhiều clip thật bằng FFmpeg concat copy hoặc re-encode khi codec khác nhau."
        )
        self.clip_meta: dict[str, dict] = {}
        self.output_folder = ""
        self.output_path = ""
        self._build_input_panel()
        self._build_output_panel()
        self._build_action_panel()
        self.setAcceptDrops(True)
        self.update_config_summary()

    def _build_input_panel(self) -> None:
        _frame, layout = self.panel("Danh sách clip")
        row, buttons = self.button_row(
            [
                ("files", "Chọn nhiều video"),
                ("folder", "Chọn folder"),
                ("sort_name", "Sort tên"),
                ("sort_date", "Sort ngày tạo"),
                ("sort_duration", "Sort duration"),
                ("up", "Move up"),
                ("down", "Move down"),
                ("remove", "Remove item"),
                ("clear", "Clear all"),
            ]
        )
        layout.addLayout(row)
        buttons["files"].clicked.connect(self.choose_files)
        buttons["folder"].clicked.connect(self.choose_folder)
        buttons["sort_name"].clicked.connect(lambda: self.sort_clips("name"))
        buttons["sort_date"].clicked.connect(lambda: self.sort_clips("created"))
        buttons["sort_duration"].clicked.connect(lambda: self.sort_clips("duration"))
        buttons["up"].clicked.connect(lambda: self.move_selected(-1))
        buttons["down"].clicked.connect(lambda: self.move_selected(1))
        buttons["remove"].clicked.connect(self.remove_selected)
        buttons["clear"].clicked.connect(self.clear_all)

        self.table = DropVideoTable(0, 7)
        self.table.setHorizontalHeaderLabels(["Tên file", "Duration", "Resolution", "FPS", "Codec", "Audio", "Path"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.table.setDragDropOverwriteMode(False)
        self.table.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(320)
        self.table.files_dropped.connect(self._handle_dropped_paths)
        layout.addWidget(self.table)
        self.analysis_label = QLabel("Chưa kiểm tra codec.")
        self.analysis_label.setWordWrap(True)
        self.analysis_label.setObjectName("statusCard")
        layout.addWidget(self.analysis_label)

    def _build_output_panel(self) -> None:
        _frame, layout = self.panel("Tuỳ chọn output")
        self.output_label = QLabel("Output folder: chưa chọn")
        self.output_label.setWordWrap(True)
        layout.addWidget(self.output_label)
        row, buttons = self.button_row([("folder", "Chọn output folder")])
        layout.addLayout(row)
        buttons["folder"].clicked.connect(self.choose_output_folder)
        _config_frame, config_layout = self.config_panel("Output", "Tùy chọn output")
        form = QFormLayout()
        self.output_name = QLineEdit("merged_video.mp4")
        self.prefer_copy = QCheckBox("Ưu tiên concat copy nếu codec tương thích")
        self.prefer_copy.setChecked(True)
        self.ratio = QComboBox()
        self.ratio.addItem("Giữ nguyên", "source")
        self.ratio.addItem("16:9", "16:9")
        self.ratio.addItem("9:16", "9:16")
        self.ratio.addItem("1:1", "1:1")
        self.resolution = QComboBox()
        self.resolution.addItem("Giữ nguyên", "source")
        self.resolution.addItem("720p", "720p")
        self.resolution.addItem("1080p", "1080p")
        self.fps = QComboBox()
        self.fps.addItem("Giữ nguyên", 0.0)
        self.fps.addItem("24", 24.0)
        self.fps.addItem("30", 30.0)
        self.fps.addItem("60", 60.0)
        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])
        self.video_bitrate = QLineEdit()
        self.video_bitrate.setPlaceholderText("Ví dụ 6000k, để trống dùng CRF/CQ")
        self.audio_bitrate = QLineEdit("192k")
        self.ffmpeg_preset = QComboBox()
        self.ffmpeg_preset.addItems(["ultrafast", "fast", "medium", "slow"])
        self.ffmpeg_preset.setCurrentText("medium")
        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(20)
        self.transition = QComboBox()
        self.transition.addItem("Không transition", "none")
        self.transition.addItem("Fade đơn giản", "fade")
        self.fade_duration = QDoubleSpinBox()
        self.fade_duration.setRange(0.1, 3.0)
        self.fade_duration.setSingleStep(0.1)
        self.fade_duration.setValue(0.5)
        self.fade_duration.setSuffix("s")
        form.addRow("Tên file output", self.output_name)
        form.addRow("", self.prefer_copy)
        form.addRow("Ratio", self.ratio)
        form.addRow("Resolution", self.resolution)
        form.addRow("FPS", self.fps)
        form.addRow("Encoder", self.encoder)
        form.addRow("Bitrate video", self.video_bitrate)
        form.addRow("Bitrate audio", self.audio_bitrate)
        form.addRow("Preset FFmpeg", self.ffmpeg_preset)
        form.addRow("CRF / CQ", self.crf)
        form.addRow("Transition", self.transition)
        form.addRow("Fade duration", self.fade_duration)
        config_layout.addLayout(form)

    def _build_action_panel(self) -> None:
        _frame, layout = self.panel("Ghép video")
        row, buttons = self.button_row(
            [
                ("check", "Kiểm tra codec"),
                ("normalize", "Tự chuẩn hoá video"),
                ("merge", "Ghép video"),
                ("cancel", "Cancel"),
                ("open", "Mở output folder"),
            ]
        )
        layout.addLayout(row)
        buttons["check"].clicked.connect(self.check_requested.emit)
        buttons["normalize"].clicked.connect(self.normalize_requested.emit)
        buttons["merge"].clicked.connect(self.merge_requested.emit)
        buttons["cancel"].clicked.connect(self.cancel_requested.emit)
        buttons["open"].clicked.connect(self.open_output_requested.emit)
        buttons["cancel"].setEnabled(False)
        self.action_buttons = buttons
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self.status_label = QLabel("Chưa chạy merge.")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.ffmpeg_log = QPlainTextEdit()
        self.ffmpeg_log.setReadOnly(True)
        self.ffmpeg_log.setMinimumHeight(180)
        self.ffmpeg_log.setPlaceholderText("Log FFmpeg rút gọn")
        layout.addWidget(self.ffmpeg_log)

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều video", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"
        )
        if paths:
            self.files_selected.emit(paths)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn folder video", str(Path.home()))
        if not folder:
            return
        files = [str(path) for path in sorted(Path(folder).iterdir()) if path.suffix.lower() in VIDEO_EXTENSIONS]
        self.files_selected.emit(files)

    def choose_output_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn output folder", self.output_folder or str(Path.home()))
        if not folder:
            return
        self.output_folder = folder
        self.output_label.setText(f"Output folder: {folder}")

    def add_clip_infos(self, infos: list[MediaInfo]) -> None:
        current = self.clip_paths()
        for info in infos:
            path = str(Path(info.path))
            if path not in self.clip_meta:
                current.append(path)
            self.clip_meta[path] = {
                "info": info,
                "created": Path(path).stat().st_ctime if Path(path).exists() else 0.0,
            }
        self._render_table(current)
        self.append_log(f"Đã thêm {len(infos)} video thật vào danh sách merge.")

    def replace_with_paths(self, infos: list[MediaInfo]) -> None:
        self.clip_meta = {}
        paths: list[str] = []
        for info in infos:
            path = str(Path(info.path))
            paths.append(path)
            self.clip_meta[path] = {
                "info": info,
                "created": Path(path).stat().st_ctime if Path(path).exists() else 0.0,
            }
        self._render_table(paths)

    def clip_paths(self) -> list[str]:
        paths: list[str] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 6)
            if item and item.text():
                paths.append(item.text())
        return paths

    def clip_infos(self) -> list[MediaInfo]:
        return [self.clip_meta[path]["info"] for path in self.clip_paths() if path in self.clip_meta]

    def sort_clips(self, mode: str) -> None:
        paths = self.clip_paths()
        if mode == "name":
            paths.sort(key=lambda value: Path(value).name.lower())
        elif mode == "created":
            paths.sort(key=lambda value: self.clip_meta.get(value, {}).get("created", 0.0))
        elif mode == "duration":
            paths.sort(
                key=lambda value: float(getattr(self.clip_meta.get(value, {}).get("info"), "duration", 0.0) or 0.0)
            )
        self._render_table(paths)
        self.append_log(f"Đã sort danh sách theo {mode}.")

    def move_selected(self, direction: int) -> None:
        paths = self.clip_paths()
        selected = sorted({index.row() for index in self.table.selectedIndexes()})
        if not selected:
            return
        if direction < 0:
            for row in selected:
                if row <= 0:
                    continue
                paths[row - 1], paths[row] = paths[row], paths[row - 1]
            target = max(0, selected[0] - 1)
        else:
            for row in reversed(selected):
                if row >= len(paths) - 1:
                    continue
                paths[row + 1], paths[row] = paths[row], paths[row + 1]
            target = min(len(paths) - 1, selected[-1] + 1)
        self._render_table(paths)
        self.table.selectRow(target)

    def remove_selected(self) -> None:
        selected = {index.row() for index in self.table.selectedIndexes()}
        if not selected:
            return
        paths = [path for row, path in enumerate(self.clip_paths()) if row not in selected]
        self._render_table(paths)
        self.append_log(f"Đã xoá {len(selected)} item khỏi danh sách.")

    def clear_all(self) -> None:
        self.clip_meta.clear()
        self.table.setRowCount(0)
        self.analysis_label.setText("Chưa kiểm tra codec.")
        self.append_log("Đã clear toàn bộ danh sách merge.")

    def set_analysis(self, analysis: MergeAnalysis) -> None:
        mode = "concat copy" if analysis.can_copy else "re-encode"
        self.analysis_label.setText(f"Chế độ đề xuất: {mode}. {analysis.reason}")

    def options_payload(self) -> dict:
        return {
            "prefer_copy": self.prefer_copy.isChecked(),
            "ratio": self.ratio.currentData(),
            "resolution": self.resolution.currentData(),
            "fps": float(self.fps.currentData() or 0.0),
            "encoder": self.encoder.currentText(),
            "video_bitrate": self.video_bitrate.text().strip(),
            "audio_bitrate": self.audio_bitrate.text().strip() or "192k",
            "ffmpeg_preset": self.ffmpeg_preset.currentText(),
            "crf": self.crf.value(),
            "transition": self.transition.currentData(),
            "transition_duration": self.fade_duration.value(),
        }

    def resolved_output_path(self, default_output_dir: str) -> str:
        folder = Path(self.output_folder or default_output_dir) / "merged"
        folder.mkdir(parents=True, exist_ok=True)
        name = self.output_name.text().strip() or "merged_video.mp4"
        if not Path(name).suffix:
            name += ".mp4"
        return str(folder / Path(name).name)

    def set_busy(self, busy: bool, message: str = "") -> None:
        for key, button in self.action_buttons.items():
            if key == "cancel":
                button.setEnabled(busy)
            else:
                button.setEnabled(not busy)
        if message:
            self.status_label.setText(message)

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                "Concat copy" if self.prefer_copy.isChecked() else "Re-encode",
                str(self.ratio.currentData() or "source"),
                self.resolution.currentText(),
                self.ffmpeg_preset.currentText(),
                f"CRF {self.crf.value()}",
            ]
        )

    def set_progress(self, percent: int, message: str = "") -> None:
        self.progress.setValue(max(0, min(100, int(percent))))
        if message:
            self.status_label.setText(message)

    def append_log(self, message: str) -> None:
        self.ffmpeg_log.appendPlainText(message)
        self.log_requested.emit(message)

    def set_output_path(self, output_path: str) -> None:
        self.output_path = output_path
        if output_path:
            self.output_folder = str(Path(output_path).parent)
            self.output_label.setText(f"Output folder: {self.output_folder}")

    def open_output_folder(self) -> None:
        folder = self.output_folder or (str(Path(self.output_path).parent) if self.output_path else "")
        if not folder:
            self.append_log("Chưa có output folder.")
            return
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            self._handle_dropped_paths([url.toLocalFile() for url in event.mimeData().urls() if url.toLocalFile()])
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _handle_dropped_paths(self, paths: list[str]) -> None:
        files: list[str] = []
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                files.extend(str(item) for item in sorted(path.iterdir()) if item.suffix.lower() in VIDEO_EXTENSIONS)
            elif path.suffix.lower() in VIDEO_EXTENSIONS:
                files.append(str(path))
        if files:
            self.files_selected.emit(files)

    def _render_table(self, paths: list[str]) -> None:
        unique: list[str] = []
        for path in paths:
            if path in self.clip_meta and path not in unique:
                unique.append(path)
        self.table.setRowCount(len(unique))
        for row, path in enumerate(unique):
            info: MediaInfo = self.clip_meta[path]["info"]
            values = [
                Path(path).name,
                _format_seconds(info.duration),
                info.resolution,
                f"{info.fps:.3g}" if info.fps else "",
                info.video_codec,
                _audio_text(info),
                path,
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if col == 6:
                    item.setToolTip(path)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, col, item)


def _format_seconds(value: float) -> str:
    seconds = max(0, int(value or 0))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"


def _audio_text(info: MediaInfo) -> str:
    if not info.has_audio:
        return "none"
    suffix = ""
    if info.audio_sample_rate:
        suffix = f" {info.audio_sample_rate}Hz"
    if info.audio_channels:
        suffix += f" {info.audio_channels}ch"
    return f"{info.audio_codec}{suffix}".strip()
