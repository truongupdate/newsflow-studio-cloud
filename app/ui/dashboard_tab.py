from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.database import AppDatabase
from app.ui.base_tab import BaseTab

# Mỗi stat card có một accent màu theo ngữ nghĩa trạng thái.
STAT_DEFS = [
    ("total", "Tổng job", "Tất cả job đã ghi nhận", "total"),
    ("running", "Đang chạy", "Workflow/render chưa xong", "running"),
    ("done", "Thành công", "Job hoàn tất", "done"),
    ("failed", "Lỗi", "Job cần kiểm tra lại", "failed"),
]


class DashboardTab(BaseTab):
    run_all_requested = Signal()
    stop_all_requested = Signal()

    def __init__(self, database: AppDatabase):
        super().__init__("Dashboard", "Tổng quan nhanh workflow, render và job đang chạy.")
        self.database = database
        self.stats_labels: dict[str, QLabel] = {}
        self.stat_cards: dict[str, QFrame] = {}
        self._build_stats()
        self._build_recent_jobs()
        self.refresh()

    def _build_stats(self) -> None:
        _frame, layout = self.panel("Tổng quan")
        grid = QGridLayout()
        grid.setSpacing(12)
        for index, (key, title, hint, accent) in enumerate(STAT_DEFS):
            card, value = _stat_card(title, hint, accent)
            self.stats_labels[key] = value
            self.stat_cards[key] = card
            grid.addWidget(card, 0, index)
            grid.setColumnStretch(index, 1)
        layout.addLayout(grid)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.run_button = QPushButton("Chạy toàn bộ workflow")
        self.run_button.setObjectName("primaryButton")
        self.stop_button = QPushButton("Dừng khẩn cấp")
        self.stop_button.setObjectName("dangerButton")
        self.refresh_button = QPushButton("Làm mới")
        self.update_label = QLabel("")
        self.update_label.setObjectName("updateTime")
        self.run_button.clicked.connect(self._on_run_clicked)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        self.refresh_button.clicked.connect(self.refresh)
        # Primary (Chạy) nổi bật bên trái; nhóm Dừng + thời điểm cập nhật + Làm mới gom phải.
        actions.addWidget(self.run_button)
        actions.addStretch(1)
        actions.addWidget(self.update_label)
        actions.addSpacing(6)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.refresh_button)
        layout.addLayout(actions)
        self.set_running(False)

    def _on_run_clicked(self) -> None:
        self.log_requested.emit("Yêu cầu chạy toàn bộ workflow")
        self.run_all_requested.emit()

    def _on_stop_clicked(self) -> None:
        self.log_requested.emit("Yêu cầu dừng khẩn cấp")
        self.stop_all_requested.emit()

    def set_running(self, running: bool) -> None:
        """Cập nhật trạng thái nút khi workflow đang chạy/đã dừng."""
        self.run_button.setEnabled(not running)
        self.stop_button.setEnabled(running)

    def _build_recent_jobs(self) -> None:
        _recent, recent_layout = self.panel("Job gần nhất")
        self.empty_label = QLabel("Chưa có job nào. Hãy chọn video và chạy workflow để bắt đầu.")
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setWordWrap(True)
        recent_layout.addWidget(self.empty_label)

        self.table = QTableWidget(0, 6)
        self.table.setObjectName("recentTable")
        self.table.setHorizontalHeaderLabels(["Job", "Nguồn", "Loại", "Trạng thái", "Bước", "Cập nhật"])
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(240)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        recent_layout.addWidget(self.table)

    def refresh(self) -> None:
        stats = self.database.dashboard_stats()
        for key, value in stats.items():
            if key in self.stats_labels:
                self.stats_labels[key].setText(str(value))

        # Nổi bật thẻ Lỗi khi có job thất bại để người dùng chú ý.
        failed_count = int(stats.get("failed", 0) or 0)
        failed_card = self.stat_cards.get("failed")
        if failed_card is not None:
            failed_card.setProperty("alert", failed_count > 0)
            _repolish(failed_card)

        dashboard_jobs = getattr(self.database, "list_dashboard_jobs", None)
        jobs = dashboard_jobs(20) if callable(dashboard_jobs) else self.database.list_jobs(20)
        # Chỉ hiện bảng khi có dữ liệu; ngược lại hiện emptyState.
        has_jobs = bool(jobs)
        self.empty_label.setVisible(not has_jobs)
        self.table.setVisible(has_jobs)
        self.table.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            text_values = [
                str(job.get("job_id", "")),
                str(job.get("source", "")),
                str(job.get("job_type", "")),
                None,  # cột Trạng thái dùng chip màu (setCellWidget)
                str(job.get("step", "")),
                _format_time(job.get("updated_at")),
            ]
            for col, value in enumerate(text_values):
                if col == 3:
                    status = str(job.get("status_group") or job.get("status") or "")
                    self.table.setCellWidget(row, col, _status_chip(status))
                else:
                    self.table.setItem(row, col, QTableWidgetItem(value))
        self.table.resizeRowsToContents()

        self.update_label.setText(f"Cập nhật lúc {datetime.now().strftime('%H:%M')}")


def _repolish(widget: QWidget) -> None:
    """Áp dụng lại stylesheet sau khi đổi dynamic property."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def _stat_card(title: str, hint: str, accent: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setObjectName("statCard")
    card.setProperty("accent", accent)
    outer = QHBoxLayout(card)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    strip = QFrame()
    strip.setObjectName("statAccent")
    strip.setProperty("accent", accent)
    strip.setFixedWidth(4)
    outer.addWidget(strip)

    body = QVBoxLayout()
    body.setContentsMargins(16, 14, 16, 14)
    body.setSpacing(6)
    title_label = QLabel(title)
    title_label.setObjectName("statTitle")
    value_label = QLabel("0")
    value_label.setObjectName("statBigValue")
    hint_label = QLabel(hint)
    hint_label.setObjectName("statHint")
    hint_label.setWordWrap(True)
    body.addWidget(title_label)
    body.addWidget(value_label)
    body.addWidget(hint_label)
    outer.addLayout(body, 1)
    return card, value_label


def _status_chip(status: str) -> QWidget:
    """Trả về chip màu cho cột Trạng thái thay cho text trơn."""
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(0)
    chip = QLabel(_status_label(status))
    chip.setObjectName("statusChip")
    chip.setProperty("status", status)
    chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(chip)
    layout.addStretch(1)
    return container


def _status_label(status: str) -> str:
    mapping = {
        "running": "Đang chạy",
        "done": "Thành công",
        "failed": "Lỗi",
        "queued": "Đang chờ",
        "created": "Đã tạo",
    }
    return mapping.get(status, status)


def _format_time(value) -> str:
    try:
        return datetime.fromtimestamp(float(value)).strftime("%H:%M %d/%m")
    except Exception:
        return ""
