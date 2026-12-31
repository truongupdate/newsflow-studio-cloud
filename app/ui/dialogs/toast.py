from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QWidget


class ToastLabel(QLabel):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.ToolTip)
        self.setStyleSheet(
            "QLabel { background: #2f3742; color: white; border: 1px solid #56616f; "
            "border-radius: 6px; padding: 10px 14px; }"
        )
        self.hide()

    def show_message(self, message: str, timeout_ms: int = 4200) -> None:
        self.setText(message)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            geo = parent.geometry()
            self.move(geo.width() - self.width() - 24, 24)
        self.show()
        QTimer.singleShot(timeout_ms, self.hide)
