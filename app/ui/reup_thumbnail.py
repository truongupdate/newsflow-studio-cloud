"""Pure thumbnail / overlay image helpers for the Reup UI.

Extracted from ``reup_tab.py``. Every function here is stateless: it operates on
``QImage`` / ``QPainter`` / ``QLabel`` and plain parameters, never on the
``ReupPlatformPageBase`` widget tree. The widget-bound parts (reading the
overlay form fields, choosing source frames) stay in the pane and call into
these helpers.
"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QLabel

# Preview labels never shrink below this size when scaling pixmaps.
PREVIEW_MIN_WIDTH = 320
PREVIEW_MIN_HEIGHT = 180

# YouTube thumbnail canvas / upload constraints.
THUMBNAIL_WIDTH = 1280
THUMBNAIL_HEIGHT = 720
THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024
THUMBNAIL_JPEG_QUALITIES = (92, 88, 84, 80, 76, 72, 68, 62, 56)


OVERLAY_TEMPLATE_PRESETS: dict[str, dict[str, object]] = {
    "review": {
        "font": 34,
        "sub_font": 18,
        "text": "#ffffff",
        "stroke": "#000000",
        "stroke_width": 3,
        "anchor": "bottom_left",
    },
    "recap": {
        "font": 36,
        "sub_font": 20,
        "text": "#fde68a",
        "stroke": "#111827",
        "stroke_width": 3,
        "anchor": "middle_left",
    },
    "shorts": {
        "font": 40,
        "sub_font": 18,
        "text": "#ffffff",
        "stroke": "#7f1d1d",
        "stroke_width": 4,
        "anchor": "middle_center",
    },
    "drama": {
        "font": 38,
        "sub_font": 18,
        "text": "#fca5a5",
        "stroke": "#000000",
        "stroke_width": 4,
        "anchor": "bottom_center",
    },
    "news": {
        "font": 32,
        "sub_font": 18,
        "text": "#e5e7eb",
        "stroke": "#111827",
        "stroke_width": 2,
        "anchor": "top_left",
    },
    "minimal": {
        "font": 30,
        "sub_font": 16,
        "text": "#ffffff",
        "stroke": "#1f2937",
        "stroke_width": 1,
        "anchor": "bottom_center",
    },
}


def overlay_template_preset(template_key: str) -> dict[str, object]:
    return OVERLAY_TEMPLATE_PRESETS.get(template_key, OVERLAY_TEMPLATE_PRESETS["review"])


def thumbnail_preview_path(output_dir: Path, stem: str, suffix: str) -> Path:
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", stem).strip("_") or "thumbnail"
    return output_dir / f"{safe_stem}_{suffix}.jpg"


def normalize_thumbnail_canvas(image: QImage) -> QImage:
    canvas = image.scaled(
        THUMBNAIL_WIDTH,
        THUMBNAIL_HEIGHT,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (canvas.width() - THUMBNAIL_WIDTH) // 2)
    y = max(0, (canvas.height() - THUMBNAIL_HEIGHT) // 2)
    return canvas.copy(x, y, THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT)


def save_thumbnail_image(image: QImage, output: Path) -> str:
    if image.isNull():
        raise RuntimeError("Không có dữ liệu thumbnail để lưu.")
    output.parent.mkdir(parents=True, exist_ok=True)
    canvas = normalize_thumbnail_canvas(image)
    for quality in THUMBNAIL_JPEG_QUALITIES:
        if not canvas.save(str(output), "JPG", quality):
            continue
        if output.exists() and output.stat().st_size <= THUMBNAIL_MAX_BYTES:
            return str(output)
    if not output.exists():
        raise RuntimeError(f"Không lưu được thumbnail: {output}")
    return str(output)


def render_text_with_stroke(
    painter: QPainter,
    rect: QRect,
    flags: int,
    text: str,
    *,
    text_color: QColor,
    stroke_color: QColor,
    stroke_width: int,
) -> None:
    if stroke_width > 0:
        painter.setPen(QPen(stroke_color))
        for dx in range(-stroke_width, stroke_width + 1):
            for dy in range(-stroke_width, stroke_width + 1):
                if dx == 0 and dy == 0:
                    continue
                painter.drawText(rect.translated(dx, dy), flags, text)
    painter.setPen(QPen(text_color))
    painter.drawText(rect, flags, text)


def update_preview_label(label: QLabel, image_path: str, empty_text: str) -> None:
    if not image_path or not Path(image_path).exists():
        label.clear()
        label.setText(empty_text)
        return
    pixmap = QPixmap(image_path)
    if pixmap.isNull():
        label.clear()
        label.setText(empty_text)
        return
    width = max(label.width(), PREVIEW_MIN_WIDTH)
    height = max(label.height(), PREVIEW_MIN_HEIGHT)
    label.setPixmap(
        pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    )
    label.setToolTip(image_path)


def update_preview_label_from_image(label: QLabel, image: QImage | None, empty_text: str) -> None:
    if image is None or image.isNull():
        label.clear()
        label.setText(empty_text)
        return
    pixmap = QPixmap.fromImage(image)
    width = max(label.width(), PREVIEW_MIN_WIDTH)
    height = max(label.height(), PREVIEW_MIN_HEIGHT)
    label.setPixmap(
        pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    )
