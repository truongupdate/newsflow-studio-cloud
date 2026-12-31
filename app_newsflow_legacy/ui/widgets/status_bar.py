"""Application status bar.

File: app/ui/widgets/status_bar.py
Purpose: Show database status, last crawl time, and queue count (Req 3.7). All
    fields update through slots so background workers can drive them via signals.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import QLabel, QStatusBar, QWidget

from app_newsflow_legacy.core.i18n import tr


class StatusBar(QStatusBar):
    """A status bar showing DB status, last crawl time, and queue count.

    Each value is exposed through a typed setter slot so other layers (e.g. a
    crawl worker) can connect their signals directly to keep the bar live.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the status bar with its three permanent fields.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._db_label = QLabel()
        self._crawl_label = QLabel()
        self._queue_label = QLabel()

        for label in (self._db_label, self._crawl_label, self._queue_label):
            label.setObjectName("Muted")

        self.addWidget(self._db_label, 1)
        self.addPermanentWidget(self._crawl_label)
        self.addPermanentWidget(self._queue_label)

        # Cached state so retranslate_ui() can re-render after a language change.
        self._connected = False
        self._last_crawl: datetime | None = None
        self._queue_count = 0

        self.set_db_status(False)
        self.set_last_crawl(None)
        self.set_queue_count(0)

    def set_db_status(self, connected: bool) -> None:
        """Update the database connection indicator.

        Args:
            connected: True if the database is reachable.
        """
        self._connected = connected
        key = "status_bar.db_connected" if connected else "status_bar.db_disconnected"
        self._db_label.setText(tr(key))

    def set_last_crawl(self, when: datetime | None) -> None:
        """Update the last-crawl timestamp.

        Args:
            when: When the last crawl finished, or None if it never ran.
        """
        self._last_crawl = when
        text = (
            when.strftime("%Y-%m-%d %H:%M")
            if when is not None
            else tr("common.never")
        )
        self._crawl_label.setText(tr("status_bar.last_crawl", time=text))

    def set_queue_count(self, count: int) -> None:
        """Update the queued-jobs counter.

        Args:
            count: Number of items currently queued for processing.
        """
        self._queue_count = count
        self._queue_label.setText(tr("status_bar.queue", count=count))

    def retranslate_ui(self) -> None:
        """Re-render all status fields in the active language."""
        self.set_db_status(self._connected)
        self.set_last_crawl(self._last_crawl)
        self.set_queue_count(self._queue_count)
