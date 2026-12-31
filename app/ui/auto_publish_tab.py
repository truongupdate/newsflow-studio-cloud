"""Wrapper for AutoVideoPublisherPage from legacy app."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from app_newsflow_legacy.ui.pages.auto_video_publisher import AutoVideoPublisherPage


class AutoPublishTab(AutoVideoPublisherPage):
    """Compatibility wrapper used by main_window.py."""

    def __init__(self, database=None, parent: QWidget | None = None):
        if isinstance(database, QWidget) and parent is None:
            parent = database
            database = None
        super().__init__(parent)
        if database is not None:
            self.set_database(database)
