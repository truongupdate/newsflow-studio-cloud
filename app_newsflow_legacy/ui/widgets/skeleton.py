"""Skeleton loading placeholder widget.

File: app/ui/widgets/skeleton.py
Purpose: Provide an animated "skeleton" placeholder shown while a page loads its
    data, giving perceived responsiveness. Colors derive from the theme palette.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import QWidget

from app_newsflow_legacy.ui.theme.controller import current_palette

# Height of each placeholder bar in pixels.
_BAR_HEIGHT = 16
# Vertical gap between bars.
_BAR_GAP = 14
# Corner radius for the rounded placeholder bars.
_BAR_RADIUS = 4
# Shimmer animation tick interval.
_SHIMMER_INTERVAL_MS = 40
# Shimmer movement per tick as a fraction of width.
_SHIMMER_STEP = 0.04


class SkeletonLoader(QWidget):
    """An animated placeholder showing several shimmering bars.

    Used as a per-page loading state (Req 3.5) while real content is fetched on a
    background worker. The shimmer animation runs only while the widget is
    visible.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        line_count: int = 5,
    ) -> None:
        """Initialize the skeleton loader.

        Args:
            parent: Optional parent widget.
            line_count: Number of placeholder bars to draw.
        """
        super().__init__(parent)
        self._line_count = max(1, line_count)
        self._shimmer_pos = 0.0

        min_height = self._line_count * (_BAR_HEIGHT + _BAR_GAP)
        self.setMinimumHeight(min_height)

        self._timer = QTimer(self)
        self._timer.setInterval(_SHIMMER_INTERVAL_MS)
        self._timer.timeout.connect(self._advance)

    @property
    def line_count(self) -> int:
        """Return the number of placeholder bars."""
        return self._line_count

    @property
    def is_animating(self) -> bool:
        """Return whether the shimmer animation is running."""
        return self._timer.isActive()

    def start(self) -> None:
        """Start the shimmer animation."""
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        """Stop the shimmer animation."""
        self._timer.stop()

    def _advance(self) -> None:
        """Advance the shimmer position and request a repaint."""
        self._shimmer_pos += _SHIMMER_STEP
        if self._shimmer_pos > 1.0:
            self._shimmer_pos = 0.0
        self.update()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        """Start animating when shown."""
        super().showEvent(event)
        self.start()

    def hideEvent(self, event: QHideEvent) -> None:  # type: ignore[override]
        """Pause animating when hidden."""
        super().hideEvent(event)
        self.stop()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the shimmering placeholder bars.

        Args:
            event: The paint event (unused; the whole widget repaints).
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        palette = current_palette()
        base = QColor(palette.surface_alt)
        highlight = QColor(palette.border)

        width = self.width()
        y = 0.0
        for index in range(self._line_count):
            # Last bar is shorter to mimic a paragraph's trailing line.
            bar_width = width * (0.6 if index == self._line_count - 1 else 1.0)
            rect = QRectF(0.0, y, bar_width, float(_BAR_HEIGHT))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(base)
            painter.drawRoundedRect(rect, _BAR_RADIUS, _BAR_RADIUS)

            # Draw a moving highlight band for the shimmer effect.
            band_width = bar_width * 0.25
            band_x = (bar_width + band_width) * self._shimmer_pos - band_width
            band_rect = rect.intersected(
                QRectF(band_x, y, band_width, float(_BAR_HEIGHT))
            )
            if not band_rect.isEmpty():
                painter.setBrush(highlight)
                painter.drawRoundedRect(band_rect, _BAR_RADIUS, _BAR_RADIUS)

            y += _BAR_HEIGHT + _BAR_GAP

        painter.end()
