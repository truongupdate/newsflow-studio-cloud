"""Base page with lazy first-show loading.

File: app/ui/pages/base_page.py
Purpose: Define the :class:`BasePage` contract every navigable page inherits.
    Pages defer their (potentially expensive) data loading until the first time
    they become visible, satisfying lazy page loading (Req 15.7). Feature streams
    subclass this and implement :meth:`on_first_show`.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QVBoxLayout, QWidget

from app_newsflow_legacy.ui.widgets.log_panel import LogPanel


class BasePage(QWidget):
    """Base class for all navigable pages.

    Subclasses build their static UI in ``__init__`` (cheap) and perform their
    first data load in :meth:`on_first_show`, which runs exactly once the first
    time the page is shown. This keeps application startup fast and avoids
    loading data for pages the user never opens.

    Subclasses MUST:
        * Call ``super().__init__(parent)``.
        * Build their widgets into :attr:`content_layout` (or set their own
          layout) during construction.
        * Override :meth:`on_first_show` to kick off data loading (typically by
          starting a worker). The default implementation does nothing.

    Subclasses SHOULD:
        * Keep ``__init__`` free of blocking I/O.
        * Use the injected services/workers rather than touching repositories
          directly (Clean Architecture; see docs/CONTRACTS.md).
    """

    #: Emitted the first time the page becomes visible, after on_first_show runs.
    first_shown = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the page and its default vertical content layout.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._loaded = False
        self._content_layout = QVBoxLayout(self)
        self._content_layout.setContentsMargins(16, 16, 16, 16)
        self._content_layout.setSpacing(12)

        # Collapsible log panel at the bottom of every page.
        self._log_panel = LogPanel(parent=self)
        self._content_layout.addWidget(self._log_panel)

    @property
    def content_layout(self) -> QVBoxLayout:
        """Return the default content layout subclasses add widgets to."""
        return self._content_layout

    @property
    def is_loaded(self) -> bool:
        """Return whether the page has already performed its first-show load."""
        return self._loaded

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        """Trigger the one-time load the first time the page is shown.

        Args:
            event: The Qt show event.
        """
        super().showEvent(event)
        # Ensure log panel handler is attached (survives configure_logging resets).
        self._log_panel._attach_handler()
        if not self._loaded:
            self._loaded = True
            self.on_first_show()
            self.first_shown.emit()

    def on_first_show(self) -> None:
        """Hook called once on first display; override to load data.

        The default implementation is intentionally empty so placeholder pages
        need no extra code.
        """
        return None

    def reload(self) -> None:
        """Force the next show to re-run :meth:`on_first_show`.

        Useful when external state changes and a page should refresh the next
        time the user navigates to it.
        """
        self._loaded = False
