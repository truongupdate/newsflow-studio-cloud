"""Unified Content Studio page.

File: app/ui/pages/studio.py
Purpose: Keep the canonical ``studio`` navigation key while presenting a single
    Content Studio workspace. The former inner AI Rewrite tab has been removed;
    Rewrite actions from News Feed now load the article directly into this page.
Author: NewsFlow AI Team - Content Generation stream
Date: 2026-06-02
"""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from app_newsflow_legacy.ui.pages.content_studio import ContentStudioPage

__all__ = ["StudioPage"]


class StudioPage(ContentStudioPage):
    """Single Content Studio workspace mounted at the ``studio`` nav item."""

    def __init__(self, *, parent: QWidget | None = None) -> None:
        """Build the Content Studio page.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent=parent)
        self.content_page = self

    def show_content_tab(self) -> None:
        """Compatibility no-op; Content Studio is the only visible workspace."""

    def show_ai_tab(self) -> None:
        """Compatibility no-op; Rewrite now loads into Content Studio directly."""
