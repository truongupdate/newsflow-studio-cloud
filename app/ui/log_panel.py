from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

# Trạng thái -> nhãn hiển thị + property "level" dùng cho stylesheet.
_STATUS_LABELS = {
    "ready": "Sẵn sàng",
    "running": "Đang chạy",
    "warning": "Cảnh báo",
    "error": "Lỗi",
    "success": "Hoàn tất",
}

# Trạng thái -> property "state" cho QProgressBar::chunk.
_LEVEL_TO_PROGRESS_STATE = {
    "ready": "idle",
    "running": "running",
    "warning": "warning",
    "error": "error",
    "success": "success",
}


class _LogResizeGrip(QFrame):
    """Thanh kéo mỏng cho phép người dùng giãn/thu chiều cao ô log."""

    def __init__(self, on_drag, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_drag = on_drag
        self._last_y: float | None = None
        self.setObjectName("logResizeGrip")
        self.setFixedHeight(7)
        self.setCursor(Qt.CursorShape.SizeVerCursor)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self._last_y = event.globalPosition().y()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._last_y is not None:
            current_y = event.globalPosition().y()
            # Kéo lên (dy < 0) => tăng chiều cao ô log.
            delta = self._last_y - current_y
            self._last_y = current_y
            self._on_drag(delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._last_y = None
        super().mouseReleaseEvent(event)


class LogPanel(QWidget):
    pause_toggled = Signal()
    stop_requested = Signal()

    _LOG_COLORS = {
        "info": "#C9D4DD",
        "debug": "#8B949E",
        "success": "#3FB950",
        "warning": "#D29922",
        "error": "#F85149",
    }

    _MIN_LOG_HEIGHT = 80
    _MAX_LOG_HEIGHT = 600
    _DEFAULT_LOG_HEIGHT = 150

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._status_level = "ready"
        self._log_height = self._DEFAULT_LOG_HEIGHT

        # --- Hàng tiêu đề: chấm trạng thái + nhãn + các nút điều khiển ---
        self.status_dot = QLabel()
        self.status_dot.setObjectName("logStatusDot")
        self.status = QLabel(_STATUS_LABELS["ready"])
        self.status.setObjectName("logStatus")

        self.pause_button = QPushButton("Tạm dừng")
        self.pause_button.setMinimumHeight(28)
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.pause_toggled.emit)

        self.stop_button = QPushButton("Dừng")
        self.stop_button.setObjectName("dangerButton")
        self.stop_button.setMinimumHeight(28)
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested.emit)

        self.clear_button = QPushButton("Xóa log")
        self.clear_button.setObjectName("logSecondary")
        self.clear_button.setMinimumHeight(28)
        self.clear_button.clicked.connect(self.clear_log)

        self.copy_button = QPushButton("Sao chép log")
        self.copy_button.setObjectName("logSecondary")
        self.copy_button.setMinimumHeight(28)
        self.copy_button.clicked.connect(self.copy_log)

        self.toggle_button = QPushButton("Ẩn log")
        self.toggle_button.setObjectName("logToggle")
        self.toggle_button.setMinimumHeight(28)
        self.toggle_button.clicked.connect(self.toggle_log)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        header.addWidget(self.status_dot)
        header.addWidget(self.status, 1)
        header.addWidget(self.pause_button)
        header.addWidget(self.stop_button)
        header.addWidget(self.clear_button)
        header.addWidget(self.copy_button)
        header.addWidget(self.toggle_button)

        # --- Progress bar ---
        self.progress = QProgressBar()
        self.progress.setObjectName("logProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")

        # --- Thanh kéo + ô log ---
        self.resize_grip = _LogResizeGrip(self._resize_log_by)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(self._MIN_LOG_HEIGHT)
        self._apply_log_height(self._log_height)

        layout.addLayout(header)
        layout.addWidget(self.progress)
        layout.addWidget(self.resize_grip)
        layout.addWidget(self.output)

        # Khởi tạo màu trạng thái ban đầu.
        self._refresh_dynamic(self.status_dot, "level", self._status_level)
        self._refresh_dynamic(self.progress, "state", _LEVEL_TO_PROGRESS_STATE["ready"])

    # ------------------------------------------------------------------ #
    # API công khai (giữ nguyên để main_window không phải sửa)
    # ------------------------------------------------------------------ #
    def append_log(self, line: str, level: str | None = None) -> None:
        lvl = level or self._detect_level(line)
        color = self._LOG_COLORS.get(lvl, self._LOG_COLORS["info"])

        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        prefix = "" if self.output.document().isEmpty() else "\n"
        cursor.insertText(prefix + line, fmt)

        # Auto-scroll xuống cuối.
        self.output.setTextCursor(cursor)
        scrollbar = self.output.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def set_status(self, text: str) -> None:
        """Cập nhật text trạng thái, giữ nguyên cấp độ màu hiện tại."""
        self.status.setText(text)

    def set_status_level(self, level: str, text: str | None = None) -> None:
        """Đặt cấp độ trạng thái (ready/running/warning/error/success) + màu chấm."""
        level = level if level in _STATUS_LABELS else "ready"
        self._status_level = level
        self.status.setText(text if text is not None else _STATUS_LABELS[level])
        self._refresh_dynamic(self.status_dot, "level", level)
        self._refresh_dynamic(self.progress, "state", _LEVEL_TO_PROGRESS_STATE[level])

    def set_progress(self, value: int, text: str = "") -> None:
        value = max(0, min(100, int(value)))
        self.progress.setValue(value)
        if text:
            # Nếu caller đã kèm '%' thì coi như đã định dạng sẵn,
            # ngược lại hiển thị "x% — mô tả bước".
            self.progress.setFormat(text if "%" in text else f"{value}% — {text}")
        else:
            self.progress.setFormat("%p%")

        # Đổi màu chunk theo tiến trình khi không ở trạng thái lỗi/cảnh báo.
        if self._status_level not in ("error", "warning"):
            state = "success" if value >= 100 else "running"
            self._refresh_dynamic(self.progress, "state", state)

    def set_task_controls_active(self, active: bool) -> None:
        self.pause_button.setEnabled(active)
        self.stop_button.setEnabled(active)
        if active:
            self.set_status_level("running")
        else:
            self.set_paused(False)
            if self._status_level == "running":
                self.set_status_level("ready")

    def set_paused(self, paused: bool) -> None:
        self.pause_button.setText("Tiếp tục" if paused else "Tạm dừng")

    # ------------------------------------------------------------------ #
    # Hành động phụ trợ
    # ------------------------------------------------------------------ #
    def clear_log(self) -> None:
        self.output.clear()

    def copy_log(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.output.toPlainText())

    def toggle_log(self) -> None:
        visible = not self.output.isHidden()
        self.output.setVisible(not visible)
        self.resize_grip.setVisible(not visible)
        self.toggle_button.setText("Hiện log" if visible else "Ẩn log")

    # ------------------------------------------------------------------ #
    # Nội bộ
    # ------------------------------------------------------------------ #
    @staticmethod
    def _detect_level(line: str) -> str:
        upper = line.upper()
        if "[ERROR]" in upper or "[ERR]" in upper or "[CRITICAL]" in upper:
            return "error"
        if "[WARN]" in upper or "[WARNING]" in upper:
            return "warning"
        if "[SUCCESS]" in upper or "[OK]" in upper or "[DONE]" in upper:
            return "success"
        if "[DEBUG]" in upper or "[TRACE]" in upper:
            return "debug"
        return "info"

    def _apply_log_height(self, height: int) -> None:
        height = max(self._MIN_LOG_HEIGHT, min(self._MAX_LOG_HEIGHT, int(height)))
        self._log_height = height
        # Đặt min == max để layout dọc tôn trọng chiều cao mong muốn,
        # nhưng vẫn cho phép kéo giãn qua thanh grip.
        self.output.setMaximumHeight(height)
        self.output.setMinimumHeight(min(self._MIN_LOG_HEIGHT, height))

    def _resize_log_by(self, delta: float) -> None:
        self._apply_log_height(self._log_height + int(delta))

    @staticmethod
    def _refresh_dynamic(widget: QWidget, prop: str, value: str) -> None:
        widget.setProperty(prop, value)
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
