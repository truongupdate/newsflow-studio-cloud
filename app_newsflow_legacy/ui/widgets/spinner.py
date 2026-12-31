"""Loading spinner widget.

File: app/ui/widgets/spinner.py
Purpose: A lightweight, custom-painted indeterminate loading spinner whose color
    is sourced from the active theme palette (no hardcoded colors).
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPaintEvent, QPen, QShowEvent
from PySide6.QtWidgets import QWidget

from app_newsflow_legacy.ui.theme.controller import current_palette

# Number of discrete ticks in one full rotation. More ticks + a shorter
# interval make the rotation visually smooth rather than steppy.
_TICK_COUNT = 60
# Milliseconds between rotation ticks (~60fps).
_TICK_INTERVAL_MS = 16
# Number of fading spokes drawn in the ring.
_SPOKE_COUNT = 12


class Spinner(QWidget):
    """An indeterminate, animated loading spinner.

    The spinner draws a ring of fading line segments that rotate while running.
    It only consumes CPU while visible and running; hiding or stopping it pauses
    the animation timer.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        diameter: int = 32,
        line_width: int = 3,
    ) -> None:
        """Initialize the spinner.

        Args:
            parent: Optional parent widget.
            diameter: Outer diameter of the spinner in pixels.
            line_width: Thickness of each spoke in pixels.
        """
        super().__init__(parent)
        self._diameter = diameter
        self._line_width = line_width
        self._angle_tick = 0
        self.setFixedSize(diameter, diameter)

        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_INTERVAL_MS)
        self._timer.timeout.connect(self._advance)

    @property
    def is_spinning(self) -> bool:
        """Return whether the spinner animation is currently running."""
        return self._timer.isActive()

    def start(self) -> None:
        """Start the spinner animation."""
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        """Stop the spinner animation."""
        self._timer.stop()

    def _advance(self) -> None:
        """Advance the rotation by one tick and request a repaint."""
        self._angle_tick = (self._angle_tick + 1) % _TICK_COUNT
        self.update()

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        """Start animating when shown."""
        super().showEvent(event)
        self.start()

    def hideEvent(self, event: QHideEvent) -> None:  # type: ignore[override]
        """Pause animating when hidden to avoid wasted CPU."""
        super().hideEvent(event)
        self.stop()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the rotating ring of fading spokes.

        Args:
            event: The paint event (unused; full widget is repainted).
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        base = QColor(current_palette().primary)
        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        radius = (min(self.width(), self.height()) - self._line_width) / 2.0

        painter.translate(center_x, center_y)
        painter.rotate(self._angle_tick * (360.0 / _TICK_COUNT))

        for i in range(_SPOKE_COUNT):
            # Fade older spokes so the leading edge appears brightest.
            alpha = int(255 * (i + 1) / _SPOKE_COUNT)
            color = QColor(base)
            color.setAlpha(alpha)
            pen = QPen(color)
            pen.setWidth(self._line_width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(0, int(radius * 0.5), 0, int(radius))
            painter.rotate(360.0 / _SPOKE_COUNT)

        painter.end()
