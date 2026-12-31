"""Compact Content Queue table widget for Content Studio."""

from __future__ import annotations

from enum import IntEnum
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import ContentJobStatus
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_or_selected_table_rows,
    install_table_checkboxes,
    make_checkable_item,
)


class QueueColumn(IntEnum):
    """Column indices for the compact Content Queue table."""

    ID = 0
    TITLE = 1
    SOURCE = 2
    CATEGORY = 3
    STATUS = 4
    PROGRESS = 5
    CREATED = 6


_COLUMN_KEYS = (
    "content_queue.col_id",
    "content_queue.col_title",
    "content_queue.col_source",
    "content_queue.col_category",
    "content_queue.col_status",
    "content_queue.col_progress",
    "content_queue.col_created",
)

def content_job_status_label(status: ContentJobStatus) -> str:
    """Return a translated Content Job status label."""
    return tr(f"content_job_status.{status.value}")

def _content_job_step_label(step: str) -> str:
    """Return a translated queue-step label, falling back to a readable title."""
    normalized = step.strip().lower()
    if not normalized:
        return ""
    key = f"content_job_step.{normalized}"
    label = tr(key)
    return normalized.replace("_", " ").title() if label == key else label


class ContentQueueTable(QWidget):
    """Read-only queue table used for selecting completed jobs."""

    start_requested = Signal(int)
    pause_requested = Signal(int)
    retry_requested = Signal(int)
    delete_requested = Signal(int)
    view_result_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._job_ids: list[int] = []
        self._items: list[Any] = []
        self._build_ui()

    def _build_ui(self) -> None:
        """Build the table widget."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget()
        self.table.setColumnCount(len(QueueColumn))
        self.table.setHorizontalHeaderLabels([tr(key) for key in _COLUMN_KEYS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        install_table_checkboxes(self.table)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(
            int(QueueColumn.TITLE), QHeaderView.ResizeMode.Stretch
        )

        layout.addWidget(self.table)

    def retranslate_ui(self) -> None:
        """Update headers and row labels for the active language."""
        self.table.setHorizontalHeaderLabels([tr(key) for key in _COLUMN_KEYS])
        if self._items:
            self.set_items(self._items)

    def set_items(self, items: list[Any]) -> None:
        """Populate the table with Content Job items."""
        self._items = list(items)
        self.table.setRowCount(len(items))
        self._job_ids = []

        for row, item in enumerate(items):
            job_id = int(getattr(item, "id", 0) or 0)
            self._job_ids.append(job_id)

            self.table.setItem(row, int(QueueColumn.ID), make_checkable_item(job_id, data=job_id))
            self.table.setItem(
                row, int(QueueColumn.TITLE), QTableWidgetItem(str(getattr(item, "title", "") or ""))
            )
            self.table.setItem(
                row,
                int(QueueColumn.SOURCE),
                QTableWidgetItem(str(getattr(item, "source_name", "") or "")),
            )
            self.table.setItem(
                row,
                int(QueueColumn.CATEGORY),
                QTableWidgetItem(str(getattr(item, "category", "") or "")),
            )

            status = getattr(item, "status", None)
            if isinstance(status, ContentJobStatus):
                status_text = content_job_status_label(status)
            else:
                status_text = str(status or "")
            self.table.setItem(row, int(QueueColumn.STATUS), QTableWidgetItem(status_text))

            progress_widget = QWidget()
            progress_layout = QVBoxLayout(progress_widget)
            progress_layout.setContentsMargins(2, 2, 2, 2)
            progress_layout.setSpacing(1)
            bar = QProgressBar()
            bar.setMaximum(100)
            bar.setValue(int(float(getattr(item, "progress", 0.0) or 0.0) * 100))
            bar.setTextVisible(False)
            bar.setMaximumHeight(12)
            progress_layout.addWidget(bar)
            step = str(getattr(item, "current_step", "") or "")
            step_label = QLabel(_content_job_step_label(step))
            step_label.setObjectName("Muted")
            step_label.setMaximumHeight(14)
            progress_layout.addWidget(step_label)
            self.table.setCellWidget(row, int(QueueColumn.PROGRESS), progress_widget)

            created = str(getattr(item, "created_at", "") or "")
            self.table.setItem(row, int(QueueColumn.CREATED), QTableWidgetItem(created[:19]))

        self.table.resizeRowsToContents()

    def selected_job_ids(self) -> list[int]:
        """Return the job IDs of the currently selected rows."""
        rows = set(checked_or_selected_table_rows(self.table))
        return [self._job_ids[r] for r in sorted(rows) if r < len(self._job_ids)]

    def row_count(self) -> int:
        """Return the number of rows in the table."""
        return self.table.rowCount()
