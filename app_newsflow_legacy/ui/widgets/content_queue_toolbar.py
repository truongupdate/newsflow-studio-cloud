"""Compact Content Queue toolbar for Content Studio."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSpinBox, QWidget

from app_newsflow_legacy.core.i18n import tr


class ContentQueueToolbar(QWidget):
    """Toolbar exposing only actions wired in Content Studio."""

    refresh_requested = Signal()
    run_selected_requested = Signal()
    run_all_waiting_requested = Signal()
    pause_selected_requested = Signal()
    delete_selected_requested = Signal()
    send_completed_selected_requested = Signal()
    send_completed_all_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self) -> None:
        """Build the compact toolbar layout."""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(8)

        self.refresh_btn = QPushButton(tr("content_studio.refresh"))
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        layout.addWidget(self.refresh_btn)

        self.concurrency_label = QLabel(tr("content_queue.concurrency"))
        layout.addWidget(self.concurrency_label)
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 16)
        self.concurrency_spin.setValue(2)
        self.concurrency_spin.setMaximumWidth(64)
        layout.addWidget(self.concurrency_spin)

        self.run_selected_btn = QPushButton(tr("content_queue.run_selected"))
        self.run_selected_btn.clicked.connect(self.run_selected_requested.emit)
        layout.addWidget(self.run_selected_btn)

        self.run_all_waiting_btn = QPushButton(tr("content_queue.run_waiting"))
        self.run_all_waiting_btn.clicked.connect(self.run_all_waiting_requested.emit)
        layout.addWidget(self.run_all_waiting_btn)

        self.pause_selected_btn = QPushButton(tr("content_queue.pause_selected"))
        self.pause_selected_btn.clicked.connect(self.pause_selected_requested.emit)
        layout.addWidget(self.pause_selected_btn)

        self.delete_selected_btn = QPushButton(tr("content_queue.delete_selected"))
        self.delete_selected_btn.clicked.connect(self.delete_selected_requested.emit)
        layout.addWidget(self.delete_selected_btn)

        self.send_completed_selected_btn = QPushButton(tr("content_queue.send_completed_selected"))
        self.send_completed_selected_btn.clicked.connect(
            self.send_completed_selected_requested.emit
        )
        layout.addWidget(self.send_completed_selected_btn)

        self.send_completed_all_btn = QPushButton(tr("content_queue.send_completed_all"))
        self.send_completed_all_btn.clicked.connect(self.send_completed_all_requested.emit)
        layout.addWidget(self.send_completed_all_btn)

        layout.addStretch(1)

    def retranslate_ui(self) -> None:
        """Update toolbar labels in the active language."""
        self.refresh_btn.setText(tr("content_studio.refresh"))
        self.concurrency_label.setText(tr("content_queue.concurrency"))
        self.run_selected_btn.setText(tr("content_queue.run_selected"))
        self.run_all_waiting_btn.setText(tr("content_queue.run_waiting"))
        self.pause_selected_btn.setText(tr("content_queue.pause_selected"))
        self.delete_selected_btn.setText(tr("content_queue.delete_selected"))
        self.send_completed_selected_btn.setText(tr("content_queue.send_completed_selected"))
        self.send_completed_all_btn.setText(tr("content_queue.send_completed_all"))
