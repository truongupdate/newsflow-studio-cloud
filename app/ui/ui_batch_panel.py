from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

DEFAULT_INPUT_FOLDER = r"C:\Users\truon\Downloads\download-video-da-nen-tang\tiktok\filmzmoments1\video"


class BatchAutoPanel(QWidget):
    start_requested = Signal(dict)
    pause_requested = Signal()
    resume_requested = Signal()
    stop_requested = Signal()
    open_output_requested = Signal(str)
    export_report_requested = Signal(str)

    def __init__(self, default_output: str = ""):
        super().__init__()
        self._row_by_file: dict[str, int] = {}
        self._default_output = default_output
        self._build_ui()

    def options_payload(self) -> dict[str, Any]:
        return {
            "input_folder": self.input_folder.text().strip(),
            "output_folder": self.output_folder.text().strip(),
            "use_saved_workflow_config": self.use_saved_config.isChecked(),
            "evaluate_quality": self.evaluate_quality.isChecked(),
            "optimize_quality": self.optimize_quality.isChecked(),
            "evaluate_speed": self.evaluate_speed.isChecked(),
            "optimize_speed": self.optimize_speed.isChecked(),
            "max_retry": self.max_retry.value(),
            "quality_threshold": self.quality_threshold.value(),
            "speed_ratio_threshold": self.speed_threshold.value(),
            "max_parallel_videos": self.max_parallel_videos.value(),
        }

    def set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.pause_button.setEnabled(running)
        self.resume_button.setEnabled(running)
        self.stop_button.setEnabled(running)

    def update_from_event(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("type") or "")
        if event_type == "batch_started":
            self._load_rows(event.get("videos") or [])
            self.batch_progress.setValue(0)
            self.video_progress.setValue(0)
            return
        if "batch_progress" in event:
            self.batch_progress.setValue(max(0, min(100, int(event.get("batch_progress") or 0))))
        if "video_progress" in event:
            self.video_progress.setValue(max(0, min(100, int(event.get("video_progress") or 0))))
        if event_type in {"video_state", "video_update"}:
            self._update_row(event)
        if event_type == "batch_finished":
            self.batch_progress.setValue(100)
            self.video_progress.setValue(100)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        path_grid = QGridLayout()
        self.input_folder = QLineEdit(DEFAULT_INPUT_FOLDER)
        self.output_folder = QLineEdit(
            self._default_output or str(Path.home() / ".ai_video_factory_pro" / "outputs" / "batch_auto")
        )
        input_button = QPushButton("Chọn")
        output_button = QPushButton("Chọn")
        input_button.clicked.connect(self._choose_input)
        output_button.clicked.connect(self._choose_output)
        path_grid.addWidget(QLabel("Thư mục video đầu vào"), 0, 0)
        path_grid.addWidget(self.input_folder, 0, 1)
        path_grid.addWidget(input_button, 0, 2)
        path_grid.addWidget(QLabel("Thư mục xuất video"), 1, 0)
        path_grid.addWidget(self.output_folder, 1, 1)
        path_grid.addWidget(output_button, 1, 2)
        root.addLayout(path_grid)

        checks = QGridLayout()
        self.use_saved_config = QCheckBox("Dùng cấu hình workflow đã lưu")
        self.evaluate_quality = QCheckBox("Tự đánh giá video sau render")
        self.optimize_quality = QCheckBox("Tự tối ưu chất lượng nếu chưa đạt")
        self.evaluate_speed = QCheckBox("Tự đánh giá tốc độ xử lý")
        self.optimize_speed = QCheckBox("Tự tối ưu tốc độ nhưng giữ chất lượng")
        for check in [
            self.use_saved_config,
            self.evaluate_quality,
            self.optimize_quality,
            self.evaluate_speed,
            self.optimize_speed,
        ]:
            check.setChecked(True)
        for index, check in enumerate(
            [
                self.use_saved_config,
                self.evaluate_quality,
                self.optimize_quality,
                self.evaluate_speed,
                self.optimize_speed,
            ]
        ):
            checks.addWidget(check, index // 2, index % 2)
        root.addLayout(checks)

        thresholds = QHBoxLayout()
        self.max_retry = QSpinBox()
        self.max_retry.setRange(1, 10)
        self.max_retry.setValue(3)
        self.quality_threshold = QSpinBox()
        self.quality_threshold.setRange(1, 100)
        self.quality_threshold.setValue(85)
        self.quality_threshold.setSuffix("/100")
        self.speed_threshold = QDoubleSpinBox()
        self.speed_threshold.setRange(0.5, 50.0)
        self.speed_threshold.setDecimals(1)
        self.speed_threshold.setValue(5.0)
        self.speed_threshold.setSuffix("x")
        self.max_parallel_videos = QSpinBox()
        self.max_parallel_videos.setRange(1, 8)
        self.max_parallel_videos.setValue(1)
        self.max_parallel_videos.setToolTip("So video xu ly dong thoi. 1 = tuan tu; tang len neu may du CPU/GPU/RAM.")
        thresholds.addWidget(QLabel("Retry mỗi video"))
        thresholds.addWidget(self.max_retry)
        thresholds.addWidget(QLabel("Điểm đạt"))
        thresholds.addWidget(self.quality_threshold)
        thresholds.addWidget(QLabel("Ngưỡng chậm speed_ratio >"))
        thresholds.addWidget(self.speed_threshold)
        thresholds.addWidget(QLabel("Video dong thoi"))
        thresholds.addWidget(self.max_parallel_videos)
        thresholds.addStretch(1)
        root.addLayout(thresholds)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(
            [
                "STT",
                "Tên file",
                "Trạng thái",
                "Attempt",
                "Quality",
                "Speed",
                "Tổng thời gian",
                "Bước chậm nhất",
                "Output",
                "Log / Report",
            ]
        )
        self.table.setHorizontalHeaderLabels(
            [
                "STT",
                "Ten file",
                "Trang thai",
                "Attempt",
                "Quality",
                "Speed",
                "Tong thoi gian",
                "Buoc cham nhat",
                "Output",
                "Log",
                "Report",
            ]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(10, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(260)
        root.addWidget(self.table)

        self.batch_progress = QProgressBar()
        self.batch_progress.setRange(0, 100)
        self.video_progress = QProgressBar()
        self.video_progress.setRange(0, 100)
        root.addWidget(QLabel("Progress tổng batch"))
        root.addWidget(self.batch_progress)
        root.addWidget(QLabel("Progress video hiện tại"))
        root.addWidget(self.video_progress)

        row = QHBoxLayout()
        self.start_button = QPushButton("Bắt đầu batch")
        self.pause_button = QPushButton("Tạm dừng")
        self.resume_button = QPushButton("Tiếp tục")
        self.stop_button = QPushButton("Dừng")
        self.open_output_button = QPushButton("Mở thư mục output")
        self.export_report_button = QPushButton("Xuất report tổng")
        self.start_button.clicked.connect(lambda: self.start_requested.emit(self.options_payload()))
        self.pause_button.clicked.connect(self.pause_requested.emit)
        self.resume_button.clicked.connect(self.resume_requested.emit)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.open_output_button.clicked.connect(
            lambda: self.open_output_requested.emit(self.output_folder.text().strip())
        )
        self.export_report_button.clicked.connect(
            lambda: self.export_report_requested.emit(self.output_folder.text().strip())
        )
        for button in [
            self.start_button,
            self.pause_button,
            self.resume_button,
            self.stop_button,
            self.open_output_button,
            self.export_report_button,
        ]:
            row.addWidget(button)
        root.addLayout(row)
        self.set_running(False)

    def _load_rows(self, videos: list[dict[str, Any]]) -> None:
        self._row_by_file = {}
        self.table.setRowCount(len(videos))
        for row, item in enumerate(videos):
            file_name = str(item.get("file") or "")
            self._row_by_file[file_name] = row
            values = [
                str(item.get("index") or row + 1),
                file_name,
                str(item.get("state") or "WAITING"),
                str(item.get("attempt") or ""),
                "",
                "",
                "",
                "",
                "",
            ]
            for col, value in enumerate(values):
                self.table.setItem(row, col, _cell(value))
            self._set_action_buttons(row, "", "")
        self.table.resizeRowsToContents()

    def _update_row(self, event: dict[str, Any]) -> None:
        file_name = str(event.get("file") or "")
        row = self._row_by_file.get(file_name)
        if row is None:
            row = max(0, int(event.get("index") or 1) - 1)
            if row >= self.table.rowCount():
                self.table.setRowCount(row + 1)
            self._row_by_file[file_name] = row
        mapping = {
            0: str(event.get("index") or row + 1),
            1: file_name,
            2: str(event.get("state") or ""),
            3: str(event.get("attempt") or ""),
            4: str(event.get("quality_score") or ""),
            5: str(event.get("speed_score") or ""),
            6: _seconds_text(event.get("total_process_seconds")),
            7: str(event.get("slowest_step") or ""),
            8: str(event.get("output") or ""),
        }
        for col, value in mapping.items():
            self.table.setItem(row, col, _cell(value))
        self._set_action_buttons(row, str(event.get("log") or ""), str(event.get("report") or ""))
        self.table.resizeRowsToContents()

    def _set_action_buttons(self, row: int, log_path: str, report_path: str) -> None:
        log_button = QPushButton("Log")
        report_button = QPushButton("Report")
        log_button.setEnabled(bool(log_path))
        report_button.setEnabled(bool(report_path))
        log_button.clicked.connect(lambda _checked=False, path=log_path: _open_path(path))
        report_button.clicked.connect(lambda _checked=False, path=report_path: _open_path(path))
        self.table.setCellWidget(row, 9, log_button)
        self.table.setCellWidget(row, 10, report_button)

    def _choose_input(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục video đầu vào", self.input_folder.text().strip() or str(Path.home())
        )
        if path:
            self.input_folder.setText(path)

    def _choose_output(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục output", self.output_folder.text().strip() or str(Path.home())
        )
        if path:
            self.output_folder.setText(path)


def _cell(value: str) -> QTableWidgetItem:
    item = QTableWidgetItem(value)
    item.setToolTip(value)
    return item


def _seconds_text(value: Any) -> str:
    try:
        number = float(value or 0)
    except Exception:
        return ""
    return f"{number:.1f}s" if number else ""


def _open_path(path: str) -> None:
    if not path:
        return
    target = Path(path)
    if not target.exists():
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
