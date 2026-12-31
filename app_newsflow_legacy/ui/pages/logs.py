"""Logs page.

File: app/ui/pages/logs.py
Purpose: Display recent application log records (WARNING and above) persisted in
    the ``logs`` table for in-app troubleshooting. Supports filtering by level
    and manual refresh. Records load lazily on first show and are fetched on a
    background worker so the UI never blocks.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.ui.pages.base_page import BasePage

logger = get_logger(__name__)

# Number of log rows fetched for the table.
LOG_LIMIT = 200

# Table column order.
_COLUMN_KEYS = ("logs.col_time", "logs.col_level", "logs.col_module", "logs.col_message")
_COLUMNS = _COLUMN_KEYS  # count only; labels resolved via tr() at render time

# Selectable level filters (None entry means "all").
_LEVELS = ("ALL", "WARNING", "ERROR", "CRITICAL", "INFO", "DEBUG")


class LogStore(Protocol):
    """Read port for listing log records (satisfied by ``LogRepository``)."""

    async def recent(self, *, limit: int = ...) -> list[Any]:
        """Return the most recent log entries, newest first."""
        ...

    async def list_by_level(self, level: str, *, limit: int = ...) -> list[Any]:
        """Return recent log entries with the given level, newest first."""
        ...


def _format_time(value: object) -> str:
    """Render a log record's created timestamp for the table.

    Args:
        value: A ``datetime`` (or anything else) read from the row.

    Returns:
        A ``YYYY-MM-DD HH:MM:SS`` string, or the stringified value.
    """
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return "" if value is None else str(value)


class LogsPage(BasePage):
    """Page listing recent persisted log records with a level filter.

    Constructed with an optional log store. When absent the page still renders
    (placeholder-friendly for early bring-up and tests) but the refresh action
    is disabled. Records load lazily on first show.
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)

    def __init__(
        self,
        *,
        log_store: LogStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the Logs page.

        Args:
            log_store: Read port for listing recent log records; optional.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._logs = log_store
        self._workers: list[Any] = []
        self._build_ui()

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        self._heading = QLabel(tr("logs.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 4)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        self.content_layout.addWidget(self._heading)

        controls = QHBoxLayout()
        self.level_filter = QComboBox()
        for level in _LEVELS:
            self.level_filter.addItem(level, None if level == "ALL" else level)
        self.refresh_button = QPushButton(tr("logs.refresh"))
        self._lbl_level = QLabel(tr("logs.level"))
        controls.addWidget(self._lbl_level)
        controls.addWidget(self.level_filter)
        controls.addWidget(self.refresh_button)
        controls.addStretch(1)
        self.content_layout.addLayout(controls)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(k) for k in _COLUMN_KEYS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(len(_COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        self.content_layout.addWidget(self.table, 1)

        self.refresh_button.clicked.connect(self.refresh)
        self.level_filter.currentIndexChanged.connect(self.refresh)
        self._set_actions_enabled(self._logs is not None)

    def _set_actions_enabled(self, enabled: bool) -> None:
        """Enable or disable the refresh action.

        Args:
            enabled: Whether a log store is attached.
        """
        self.refresh_button.setEnabled(enabled)

    def retranslate_ui(self) -> None:
        """Update logs labels and table headers in the active language."""
        self._heading.setText(tr("logs.title"))
        self._lbl_level.setText(tr("logs.level"))
        self.refresh_button.setText(tr("logs.refresh"))
        self.table.setHorizontalHeaderLabels([tr(k) for k in _COLUMN_KEYS])

    def set_store(self, log_store: LogStore) -> None:
        """Attach the log store after construction.

        Args:
            log_store: Read port for listing recent log records.
        """
        self._logs = log_store
        self._set_actions_enabled(True)
        if self.is_loaded:
            self.refresh()

    def on_first_show(self) -> None:
        """Lazily load log records on first display (Req 15.7)."""
        self.refresh()

    def refresh(self) -> None:
        """Reload recent log records from the store into the table."""
        if self._logs is None:
            return
        level = self.level_filter.currentData()
        logger.info("Logs: refreshing (level=%s).", level or "ALL")
        worker = self._spawn(lambda: self._load_logs(level))
        worker.finished_ok.connect(self._apply_logs)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _load_logs(self, level: str | None) -> list[Any]:
        """Fetch recent log records, optionally filtered by level.

        Args:
            level: A level name to filter by, or None for all levels.

        Returns:
            Up to :data:`LOG_LIMIT` log records, newest first.
        """
        assert self._logs is not None
        if level is None:
            return await self._logs.recent(limit=LOG_LIMIT)
        return await self._logs.list_by_level(level, limit=LOG_LIMIT)

    def _apply_logs(self, records: object) -> None:
        """Populate the table from a list of log records.

        Args:
            records: The log rows returned by the store.
        """
        if not isinstance(records, list):
            return
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            values = (
                _format_time(getattr(record, "created_at", None)),
                str(getattr(record, "level", "")),
                str(getattr(record, "module", "")),
                str(getattr(record, "message", "")),
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)
        self.status_message.emit(f"Loaded {len(records)} log records.")

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status signal.

        Args:
            message: The error description.
        """
        self.status_message.emit(f"Error: {message}")

    def _spawn(self, coro_factory: Any) -> Any:
        """Create and track a CallableWorker for an ad-hoc coroutine.

        Args:
            coro_factory: Zero-arg callable returning a coroutine.

        Returns:
            The tracked worker (not yet started).
        """
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        """Keep a reference to a worker and drop it when finished.

        Args:
            worker: The QThread worker to track.
        """
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)


__all__ = ["LOG_LIMIT", "LogStore", "LogsPage"]
