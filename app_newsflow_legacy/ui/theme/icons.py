"""Tabler-style outline icon set rendered to themed QIcons.

File: app/ui/theme/icons.py
Purpose: Provide crisp, scalable vector icons (Tabler-inspired outline style) for
    the sidebar navigation and toolbar actions without bundling an icon font or
    binary assets. Each icon is a small SVG ``path`` string drawn with a 24x24
    viewBox, ``currentColor`` stroke, and the rounded-cap / round-join look of
    `Tabler Icons <https://tabler.io/icons>`_. The stroke color is injected at
    render time so icons match the active theme (e.g. muted by default, accent
    when a nav item is active).

Why SVG strings instead of files:
    Keeping the path data inline means there are no resource paths to resolve at
    runtime (important once the app is packaged with PyInstaller) and icons can
    be recolored per-state cheaply.

Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# Default rendered size (device-independent pixels) for a single-resolution icon.
_DEFAULT_PX = 20

# Tabler-style outline path bodies (24x24 viewBox). Values are the inner SVG
# markup (paths/shapes) only; the surrounding <svg> with stroke styling is added
# by :func:`_svg_document` so the color can vary per render.
_ICON_BODIES: dict[str, str] = {
    # --- Navigation -------------------------------------------------------
    "dashboard": (
        '<path d="M4 13h6a1 1 0 0 0 1 -1v-6a1 1 0 0 0 -1 -1h-6a1 1 0 0 0 -1 1v6'
        'a1 1 0 0 0 1 1z"/>'
        '<path d="M14 9h6a1 1 0 0 0 1 -1v-2a1 1 0 0 0 -1 -1h-6a1 1 0 0 0 -1 1v2'
        'a1 1 0 0 0 1 1z"/>'
        '<path d="M14 20h6a1 1 0 0 0 1 -1v-6a1 1 0 0 0 -1 -1h-6a1 1 0 0 0 -1 1v6'
        'a1 1 0 0 0 1 1z"/>'
        '<path d="M4 20h6a1 1 0 0 0 1 -1v-2a1 1 0 0 0 -1 -1h-6a1 1 0 0 0 -1 1v2'
        'a1 1 0 0 0 1 1z"/>'
    ),
    "news": (
        '<path d="M16 6h3a1 1 0 0 1 1 1v11a2 2 0 0 1 -4 0v-13a1 1 0 0 0 -1 -1h-10'
        'a1 1 0 0 0 -1 1v12a3 3 0 0 0 3 3h11"/>'
        '<path d="M8 8l4 0"/><path d="M8 12l4 0"/><path d="M8 16l4 0"/>'
    ),
    "video": (
        '<path d="M15 10l4.553 -2.276a1 1 0 0 1 1.447 .894v6.764a1 1 0 0 1 -1.447 '
        '.894l-4.553 -2.276v-4z"/>'
        '<path d="M3 6m0 2a2 2 0 0 1 2 -2h8a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-8'
        'a2 2 0 0 1 -2 -2v-8z"/>'
    ),
    "renderer": (
        '<path d="M7 4v16l13 -8z"/>'
    ),
    "settings": (
        '<path d="M10.325 4.317c.426 -1.756 2.924 -1.756 3.35 0a1.724 1.724 0 0 0 '
        '2.573 1.066c1.543 -.94 3.31 .826 2.37 2.37a1.724 1.724 0 0 0 1.065 2.572'
        'c1.756 .426 1.756 2.924 0 3.35a1.724 1.724 0 0 0 -1.066 2.573c.94 1.543 '
        '-.826 3.31 -2.37 2.37a1.724 1.724 0 0 0 -2.572 1.065c-.426 1.756 -2.924 '
        '1.756 -3.35 0a1.724 1.724 0 0 0 -2.573 -1.066c-1.543 .94 -3.31 -.826 '
        '-2.37 -2.37a1.724 1.724 0 0 0 -1.065 -2.572c-1.756 -.426 -1.756 -2.924 0 '
        '-3.35a1.724 1.724 0 0 0 1.066 -2.573c-.94 -1.543 .826 -3.31 2.37 -2.37'
        'c1 .608 2.296 .07 2.572 -1.065z"/>'
        '<path d="M9 12a3 3 0 1 0 6 0a3 3 0 0 0 -6 0"/>'
    ),
    "logs": (
        '<path d="M4 6l16 0"/><path d="M4 12l16 0"/><path d="M4 18l12 0"/>'
    ),
    "sparkles": (
        '<path d="M16 18a2 2 0 0 1 2 2a2 2 0 0 1 2 -2a2 2 0 0 1 -2 -2a2 2 0 0 1 '
        '-2 2zm0 -12a2 2 0 0 1 2 2a2 2 0 0 1 2 -2a2 2 0 0 1 -2 -2a2 2 0 0 1 -2 '
        '2zm-7 12a6 6 0 0 1 6 -6a6 6 0 0 1 -6 -6a6 6 0 0 1 -6 6a6 6 0 0 1 6 6z"/>'
    ),
    "palette": (
        '<path d="M12 21a9 9 0 0 1 0 -18a9 8 0 0 1 9 8a4.5 4 0 0 1 -4.5 4h-2.5'
        'a2 2 0 0 0 -1 3.75a1.3 1.3 0 0 1 -1 2.25"/>'
        '<path d="M7.5 10.5m-1 0a1 1 0 1 0 2 0a1 1 0 1 0 -2 0"/>'
        '<path d="M12 7.5m-1 0a1 1 0 1 0 2 0a1 1 0 1 0 -2 0"/>'
        '<path d="M16.5 10.5m-1 0a1 1 0 1 0 2 0a1 1 0 1 0 -2 0"/>'
    ),
    "chart": (
        '<path d="M4 19l16 0"/><path d="M4 15l4 -5l4 3l6 -8"/>'
        '<path d="M18 5l0 6l-6 0"/>'
    ),
    "user": (
        '<path d="M8 7a4 4 0 1 0 8 0a4 4 0 0 0 -8 0"/>'
        '<path d="M6 21v-2a4 4 0 0 1 4 -4h4a4 4 0 0 1 4 4v2"/>'
    ),
    "article": (
        '<path d="M14 3v4a1 1 0 0 0 1 1h4"/>'
        '<path d="M17 21h-10a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2h7l5 5v11a2 2 0 0 1 -2 2z"/>'
        '<path d="M9 9l1 0"/><path d="M9 13l6 0"/><path d="M9 17l6 0"/>'
    ),
    "database": (
        '<path d="M4 6a8 3 0 1 0 16 0a8 3 0 0 0 -16 0"/>'
        '<path d="M4 6v6a8 3 0 1 0 16 0v-6"/>'
        '<path d="M4 12v6a8 3 0 1 0 16 0v-6"/>'
    ),
    "sliders": (
        '<path d="M4 21v-7"/><path d="M4 10v-7"/><path d="M12 21v-9"/>'
        '<path d="M12 8v-5"/><path d="M20 21v-5"/><path d="M20 12v-9"/>'
        '<path d="M2 14h4"/><path d="M10 8h4"/><path d="M18 16h4"/>'
    ),
    # --- Toolbar actions --------------------------------------------------
    "refresh": (
        '<path d="M20 11a8.1 8.1 0 0 0 -15.5 -2m-.5 -4v4h4"/>'
        '<path d="M4 13a8.1 8.1 0 0 0 15.5 2m.5 4v-4h-4"/>'
    ),
    "open": (
        '<path d="M12 9h-9"/>'
        '<path d="M3 5m0 2a2 2 0 0 1 2 -2h14a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-14'
        'a2 2 0 0 1 -2 -2v-10z"/>'
        '<path d="M15 12l3 0"/>'
    ),
    "external": (
        '<path d="M12 6h-6a2 2 0 0 0 -2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2 -2v-6"/>'
        '<path d="M11 13l9 -9"/><path d="M15 4h5v5"/>'
    ),
    "search": (
        '<path d="M10 10m-7 0a7 7 0 1 0 14 0a7 7 0 1 0 -14 0"/>'
        '<path d="M21 21l-6 -6"/>'
    ),
    "menu": (
        '<path d="M4 6l16 0"/><path d="M4 12l16 0"/><path d="M4 18l16 0"/>'
    ),
    "video_off": (
        '<path d="M15 10l4.553 -2.276a1 1 0 0 1 1.447 .894v6.764a1 1 0 0 1 -1.447 '
        '.894l-4.553 -2.276v-4z"/>'
        '<path d="M3 6m0 2a2 2 0 0 1 2 -2h8a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-8'
        'a2 2 0 0 1 -2 -2v-8z"/>'
        '<path d="M3 3l18 18"/>'
    ),
    "bolt": (
        '<path d="M13 3l0 7l6 0l-8 11l0 -7l-6 0l8 -11"/>'
    ),
    "plus": (
        '<path d="M12 5l0 14"/><path d="M5 12l14 0"/>'
    ),
    "trash": (
        '<path d="M4 7l16 0"/><path d="M10 11l0 6"/><path d="M14 11l0 6"/>'
        '<path d="M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2 -2l1 -12"/>'
        '<path d="M9 7v-3a1 1 0 0 1 1 -1h4a1 1 0 0 1 1 1v3"/>'
    ),
    "save": (
        '<path d="M6 4h11l3 3v13a1 1 0 0 1 -1 1h-14a1 1 0 0 1 -1 -1v-15'
        'a1 1 0 0 1 1 -1"/>'
        '<path d="M9 4l0 6h6l0 -6"/><path d="M8 17a2 2 0 1 0 4 0a2 2 0 0 0 -4 0"/>'
    ),
    "check": (
        '<path d="M5 12l5 5l10 -10"/>'
    ),
    "x": (
        '<path d="M18 6l-12 12"/><path d="M6 6l12 12"/>'
    ),
    "upload": (
        '<path d="M12 16l0 -12"/><path d="M7 9l5 -5l5 5"/>'
        '<path d="M5 20h14"/>'
    ),
    "download": (
        '<path d="M12 4l0 12"/><path d="M7 11l5 5l5 -5"/>'
        '<path d="M5 20h14"/>'
    ),
    "copy": (
        '<path d="M8 8m0 2a2 2 0 0 1 2 -2h8a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-8'
        'a2 2 0 0 1 -2 -2z"/>'
        '<path d="M16 8v-2a2 2 0 0 0 -2 -2h-8a2 2 0 0 0 -2 2v8a2 2 0 0 0 2 2h2"/>'
    ),
    "calendar": (
        '<path d="M4 7a2 2 0 0 1 2 -2h12a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-12'
        'a2 2 0 0 1 -2 -2z"/>'
        '<path d="M16 3l0 4"/><path d="M8 3l0 4"/><path d="M4 11l16 0"/>'
    ),
    "clock": (
        '<path d="M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0 -18 0"/>'
        '<path d="M12 7l0 5l3 3"/>'
    ),
    "play": (
        '<path d="M7 4v16l13 -8z"/>'
    ),
    "pause": (
        '<path d="M9 5l0 14"/><path d="M15 5l0 14"/>'
    ),
    "wand": (
        '<path d="M6 21l15 -15l-3 -3l-15 15l3 3"/>'
        '<path d="M15 6l3 3"/><path d="M9 3l0 2"/><path d="M19 13l2 0"/>'
        '<path d="M5 9l-2 0"/><path d="M13 21l0 -2"/>'
    ),
    "filter": (
        '<path d="M4 4h16l-6 7v5l-4 4v-9z"/>'
    ),
    "reset": (
        '<path d="M20 11a8.1 8.1 0 0 0 -15.5 -2m-.5 -4v4h4"/>'
        '<path d="M4 13a8.1 8.1 0 0 0 8 7"/>'
    ),
    "folder": (
        '<path d="M5 5h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14'
        'a2 2 0 0 1 -2 -2v-10a2 2 0 0 1 2 -2"/>'
    ),
    "image": (
        '<path d="M15 8h.01"/><path d="M4 6a2 2 0 0 1 2 -2h12a2 2 0 0 1 2 2v12'
        'a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2z"/>'
        '<path d="M4 15l4 -4a3 5 0 0 1 4 0l5 5"/>'
    ),
    "microphone": (
        '<path d="M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1 -6 0z"/>'
        '<path d="M5 10a7 7 0 0 0 14 0"/><path d="M8 21h8"/><path d="M12 17l0 4"/>'
    ),
    "link": (
        '<path d="M9 15l6 -6"/>'
        '<path d="M11 6l.463 -.536a5 5 0 0 1 7.071 7.072l-.534 .464"/>'
        '<path d="M13 18l-.397 .534a5.068 5.068 0 0 1 -7.127 0a4.972 4.972 0 0 1 0 '
        '-7.071l.524 -.463"/>'
    ),
    "eye": (
        '<path d="M10 12a2 2 0 1 0 4 0a2 2 0 0 0 -4 0"/>'
        '<path d="M21 12c-2.4 4 -5.4 6 -9 6s-6.6 -2 -9 -6c2.4 -4 5.4 -6 9 -6'
        's6.6 2 9 6"/>'
    ),
    "edit": (
        '<path d="M4 20h4l10.5 -10.5a2.828 2.828 0 1 0 -4 -4l-10.5 10.5v4"/>'
        '<path d="M13.5 6.5l4 4"/>'
    ),
    "send": (
        '<path d="M10 14l11 -11"/><path d="M21 3l-6.5 18a.55 .55 0 0 1 -1 0l-3.5 -7l-7 -3.5'
        'a.55 .55 0 0 1 0 -1z"/>'
    ),
    "pin": (
        '<path d="M15 4.5l4.5 4.5"/><path d="M14 5l-7 7l-3 1l1 -3l7 -7"/>'
        '<path d="M9 15l-4 4"/>'
    ),
    # --- Social platforms -------------------------------------------------
    "tiktok": (
        '<path d="M13 4v12.5a3.5 3.5 0 1 1 -3.5 -3.5"/>'
        '<path d="M13 4c.4 2.6 2.4 4.6 5 4.9"/>'
    ),
    "youtube": (
        '<path d="M3 8a3 3 0 0 1 3 -3h12a3 3 0 0 1 3 3v8a3 3 0 0 1 -3 3h-12'
        'a3 3 0 0 1 -3 -3z"/>'
        '<path d="M10 9l5 3l-5 3z"/>'
    ),
    "facebook": (
        '<path d="M4 6a2 2 0 0 1 2 -2h12a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-12'
        'a2 2 0 0 1 -2 -2z"/>'
        '<path d="M14.5 8h-1.5a1.5 1.5 0 0 0 -1.5 1.5v8.5"/>'
        '<path d="M9.5 12h4"/>'
    ),
}


def available_icons() -> tuple[str, ...]:
    """Return the names of all bundled icons."""
    return tuple(_ICON_BODIES)


def _svg_document(name: str, color: str, stroke_width: float) -> bytes:
    """Wrap an icon body in a full SVG document with the given stroke color.

    Args:
        name: Icon key from :data:`_ICON_BODIES`.
        color: Stroke color (any SVG/CSS color string).
        stroke_width: Stroke width in viewBox units.

    Returns:
        UTF-8 encoded SVG document bytes.
    """
    body = _ICON_BODIES.get(name, "")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="{stroke_width}" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    ).encode()


@lru_cache(maxsize=256)
def _render_pixmap(name: str, color: str, px: int, stroke_width: float) -> QPixmap:
    """Render an icon to a transparent, high-DPI pixmap (memoized).

    Args:
        name: Icon key.
        color: Stroke color string.
        px: Logical size in pixels (square).
        stroke_width: Stroke width in viewBox units.

    Returns:
        A rendered :class:`QPixmap` with an alpha channel.
    """
    renderer = QSvgRenderer(QByteArray(_svg_document(name, color, stroke_width)))
    # Render at 2x for crispness on high-DPI displays.
    scale = 2
    pixmap = QPixmap(px * scale, px * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, px * scale, px * scale))
    painter.end()
    pixmap.setDevicePixelRatio(float(scale))
    return pixmap


def make_icon(
    name: str,
    color: str,
    *,
    px: int = _DEFAULT_PX,
    stroke_width: float = 1.75,
) -> QIcon:
    """Build a themed :class:`QIcon` for a named outline icon.

    Args:
        name: Icon key (see :func:`available_icons`). Unknown names yield an
            empty icon rather than raising, so callers stay robust.
        color: Stroke color string (hex or rgb/rgba), typically from the active
            palette.
        px: Logical icon size in pixels.
        stroke_width: Outline stroke width in viewBox units.

    Returns:
        A ready-to-use :class:`QIcon`.
    """
    return QIcon(_render_pixmap(name, color, px, stroke_width))


def make_pixmap(
    name: str,
    color: str,
    *,
    px: int = _DEFAULT_PX,
    stroke_width: float = 1.75,
) -> QPixmap:
    """Build a themed :class:`QPixmap` for a named outline icon.

    Args:
        name: Icon key.
        color: Stroke color string.
        px: Logical icon size in pixels.
        stroke_width: Outline stroke width in viewBox units.

    Returns:
        A rendered :class:`QPixmap`.
    """
    return _render_pixmap(name, color, px, stroke_width)


__all__ = ["available_icons", "make_icon", "make_pixmap"]
