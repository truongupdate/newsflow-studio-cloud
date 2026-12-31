"""Scrollable, level-filterable log panel for the social manager (R13.4/13.5)."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

_LEVELS = ("ALL", "INFO", "WARNING", "ERROR")


class SocialLogsPanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[tuple[str, str]] = []  # (level, line)

        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Mức:"))
        self.level_box = QComboBox()
        self.level_box.addItems(_LEVELS)
        self.level_box.currentTextChanged.connect(lambda _t: self._render())
        controls.addWidget(self.level_box)
        controls.addStretch(1)
        self.export_button = QPushButton("Xuất log")
        self.export_button.clicked.connect(self._export)
        controls.addWidget(self.export_button)
        self.clear_button = QPushButton("Xoá log")
        self.clear_button.clicked.connect(self.clear)
        controls.addWidget(self.clear_button)
        layout.addLayout(controls)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        layout.addWidget(self.view, 1)

    def append(self, message: str, level: str = "INFO") -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self._entries.append((level.upper(), f"{stamp} [{level.upper()}] {message}"))
        self._render()

    def clear(self) -> None:
        self._entries.clear()
        self.view.clear()

    def _render(self) -> None:
        selected = self.level_box.currentText()
        lines = [
            line
            for level, line in self._entries
            if selected == "ALL" or level == selected
        ]
        self.view.setPlainText("\n".join(lines))

    def _export(self) -> None:  # pragma: no cover - file dialog UI
        path, _ = QFileDialog.getSaveFileName(self, "Xuất log", "social_manager_log.txt", "Text (*.txt)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(line for _level, line in self._entries))
