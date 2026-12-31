"""Color swatch button (Theme Editor).

File: app/ui/widgets/color_swatch.py
Purpose: A small, clickable button that displays a current color and opens a
    :class:`QColorDialog` to pick a new one. Used by the Theme Editor to edit a
    single palette color. Supports an optional alpha channel for translucent
    accents (e.g. the selected-row tint) and emits the chosen color as a CSS
    string (``#rrggbb`` or ``rgba(r, g, b, a)``) so it round-trips cleanly
    through the palette/QSS layer.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QPushButton, QWidget

__all__ = ["ColorSwatch", "color_to_css", "parse_css_color"]


def parse_css_color(value: str) -> QColor:
    """Parse a CSS color string into a :class:`QColor`.

    Accepts ``#rgb``/``#rrggbb`` hex (via Qt) and ``rgb(...)`` / ``rgba(...)``
    functional notation (with the alpha given as a 0..1 float, CSS-style).

    Args:
        value: The CSS color string.

    Returns:
        A :class:`QColor`; invalid input yields an invalid QColor.
    """
    text = value.strip()
    lowered = text.lower()
    if lowered.startswith(("rgba(", "rgb(")):
        inner = text[text.index("(") + 1 : text.rindex(")")]
        parts = [p.strip() for p in inner.split(",")]
        try:
            r = int(float(parts[0]))
            g = int(float(parts[1]))
            b = int(float(parts[2]))
            alpha = float(parts[3]) if len(parts) > 3 else 1.0
        except (ValueError, IndexError):
            return QColor()
        color = QColor(r, g, b)
        color.setAlphaF(max(0.0, min(1.0, alpha)))
        return color
    return QColor(text)


def color_to_css(color: QColor, *, supports_alpha: bool) -> str:
    """Render a :class:`QColor` as a CSS color string.

    Args:
        color: The color to render.
        supports_alpha: When True and the color is translucent, render as
            ``rgba(r, g, b, a)`` with a CSS 0..1 alpha; otherwise ``#rrggbb``.

    Returns:
        A CSS color string suitable for the palette/QSS layer.
    """
    if supports_alpha and color.alpha() < 255:
        alpha = round(color.alphaF(), 3)
        return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"
    return color.name(QColor.NameFormat.HexRgb)


class ColorSwatch(QPushButton):
    """A clickable swatch showing a color and opening a picker on click.

    Emits :attr:`color_changed` with the new CSS color string whenever the user
    selects a different color through the dialog.
    """

    #: Emitted with the new CSS color string when the user picks a color.
    color_changed = Signal(str)

    def __init__(
        self,
        value: str,
        *,
        supports_alpha: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the swatch with a starting color.

        Args:
            value: The initial CSS color string.
            supports_alpha: Whether the picker should offer an alpha channel.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._supports_alpha = supports_alpha
        self._value = value
        self.setObjectName("ColorSwatch")
        self.setFixedSize(64, 26)
        self.setCursor(self.cursor())
        self.clicked.connect(self._open_picker)
        self._apply_value(value)

    @property
    def value(self) -> str:
        """Return the current CSS color string."""
        return self._value

    def set_value(self, value: str) -> None:
        """Set the swatch color without emitting :attr:`color_changed`.

        Args:
            value: The new CSS color string.
        """
        self._apply_value(value)

    def _apply_value(self, value: str) -> None:
        """Store ``value`` and repaint the swatch background to match."""
        self._value = value
        color = parse_css_color(value)
        if not color.isValid():
            return
        # Paint the swatch in its own color with a contrasting border so it
        # reads as a color chip regardless of the active theme.
        text_color = "#000000" if color.lightnessF() > 0.6 else "#ffffff"
        self.setStyleSheet(
            f"QPushButton#ColorSwatch {{ background-color: {value};"
            f" color: {text_color}; border: 1px solid rgba(128,128,128,0.6);"
            f" border-radius: 6px; }}"
        )
        self.setText(color.name(QColor.NameFormat.HexRgb).upper())

    def _open_picker(self) -> None:
        """Open a color dialog seeded with the current color."""
        current = parse_css_color(self._value)
        options = (
            QColorDialog.ColorDialogOption.ShowAlphaChannel
            if self._supports_alpha
            else QColorDialog.ColorDialogOption(0)
        )
        chosen = QColorDialog.getColor(
            current if current.isValid() else QColor("#000000"),
            self,
            "Select color",
            options,
        )
        if not chosen.isValid():
            return
        css = color_to_css(chosen, supports_alpha=self._supports_alpha)
        if css != self._value:
            self._apply_value(css)
            self.color_changed.emit(css)
