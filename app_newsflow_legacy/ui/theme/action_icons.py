"""Automatic themed icons for common action buttons.

This module keeps button icon assignment centralized so individual pages do not
need to know about icon paths or palette colors. It intentionally uses existing
button text/object names as hints, which lets translated labels still receive a
matching icon after ``retranslate_ui()`` runs.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QAbstractButton, QLabel, QTabWidget, QWidget

from app_newsflow_legacy.ui.theme.controller import current_palette
from app_newsflow_legacy.ui.theme.icons import make_icon

_ICON_SIZE = QSize(18, 18)
_APPLIED_PROPERTY = "newsflow_action_icon_applied"
_EXPLICIT_PROPERTY = "newsflow_action_icon"
_LABEL_PREFIX_PROPERTY = "newsflow_label_icon_prefix"
_HEADING_OBJECT_NAMES = {"PageTitle", "PanelTitle", "CardTitle", "GroupLabel"}
_FALLBACK_TAB_ICONS = ("sliders", "article", "sparkles", "video", "clock", "database")
_FALLBACK_LABEL_ICONS: dict[str, str] = {
    "PageTitle": "article",
    "PanelTitle": "settings",
    "CardTitle": "sliders",
    "GroupLabel": "sliders",
}
_SKIP_OBJECT_NAMES = {
    "ColorSwatch",
    "IconButton",
    "LanguageToggle",
    "NavButton",
    "ThemeToggle",
}

_CONTENT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dashboard", ("dashboard", "bang dieu khien", "bảng điều khiển", "tong quan", "tổng quan")),
    ("upload", ("tiktok", "publish", "dang", "đăng", "upload")),
    ("news", ("nguon tin", "nguồn tin", "news", "crawl", "source", "bai viet", "bài viết")),
    ("sparkles", ("studio noi dung", "studio nội dung", "content studio", "ai studio", "script", "rewrite", "viet lai", "viết lại", "prompt")),
    ("video", ("studio video", "video studio", "video", "render", "xuat video", "xuất video")),
    ("settings", ("settings", "cai dat", "cài đặt", "config", "api", "provider")),
    ("palette", ("theme", "giao dien", "giao diện", "palette", "color", "mau", "màu")),
    ("logs", ("logs", "log", "nhat ky", "nhật ký", "lich su", "lịch sử")),
    ("filter", ("filter", "loc", "lọc", "status", "trang thai", "trạng thái", "khoang thoi gian", "khoảng thời gian")),
    ("chart", ("chart", "bieu do", "biểu đồ", "metrics", "metric", "ty le", "tỷ lệ", "thong ke", "thống kê")),
    ("user", ("account", "tai khoan", "tài khoản", "profile", "kenh", "kênh")),
    ("calendar", ("schedule", "hen gio", "hẹn giờ", "lich", "lịch", "time", "thoi gian", "thời gian")),
    ("image", ("image", "anh", "ảnh", "thumbnail", "visual")),
    ("microphone", ("voice", "giong", "giọng", "audio", "am thanh", "âm thanh")),
    ("database", ("database", "db", "du lieu", "dữ liệu", "queue", "hang doi", "hàng đợi")),
    ("clock", ("history", "timeline", "recent", "activity")),
    ("article", ("article", "details", "subtitle", "text", "overlay", "typography", "caption")),
    ("sliders", ("setup", "general", "pipeline", "appearance", "base", "accent", "actions", "bulk tools", "auto pipeline")),
)

_ICON_COLOR_ROLES: dict[str, str] = {
    "dashboard": "info",
    "news": "info",
    "sparkles": "primary",
    "video": "success",
    "settings": "warning",
    "palette": "warning",
    "logs": "text_muted",
    "chart": "success",
    "user": "primary",
    "article": "info",
    "database": "primary",
    "sliders": "warning",
    "trash": "error",
    "x": "error",
    "upload": "success",
    "download": "info",
    "refresh": "primary",
    "folder": "warning",
    "open": "info",
    "external": "info",
    "search": "info",
    "plus": "success",
    "edit": "warning",
    "check": "success",
    "play": "success",
    "pause": "warning",
    "wand": "primary",
    "filter": "info",
    "calendar": "warning",
    "clock": "warning",
    "image": "info",
    "microphone": "warning",
    "link": "info",
    "eye": "info",
    "send": "success",
    "pin": "warning",
}

_ICON_EMOJI: dict[str, str] = {
    "dashboard": "📊",
    "news": "📰",
    "sparkles": "✨",
    "video": "🎬",
    "settings": "⚙️",
    "palette": "🎨",
    "logs": "📋",
    "chart": "📈",
    "user": "👤",
    "article": "📄",
    "database": "🗄️",
    "sliders": "🎛️",
    "upload": "📤",
    "filter": "🔎",
    "calendar": "📅",
    "image": "🖼️",
    "microphone": "🎙️",
    "clock": "🕘",
}

_ACTION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("trash", ("delete", "remove", "clear", "xoa", "xóa")),
    ("refresh", ("refresh", "reload", "lam moi", "làm mới", "tai lai", "tải lại")),
    ("save", ("save", "luu", "lưu")),
    ("upload", ("upload", "publish", "dang", "đăng", "tiktok")),
    ("download", ("export", "download", "xuat", "xuất")),
    ("copy", ("copy", "sao chep", "sao chép")),
    ("folder", ("browse", "choose", "chon", "chọn", "open output", "mo file", "mở file")),
    ("open", ("open", "mo", "mở")),
    ("plus", ("new", "add", "them", "thêm", "create", "tao", "tạo")),
    ("edit", ("edit", "update", "sua", "sửa", "cap nhat", "cập nhật")),
    ("check", ("check", "kiem tra", "kiểm tra", "apply", "ap dung", "áp dụng")),
    ("reset", ("reset", "dat lai", "đặt lại", "restore")),
    ("play", ("render", "run", "process", "xu ly", "xử lý", "ket xuat", "kết xuất")),
    ("wand", ("generate", "rewrite", "viet lai", "viết lại", "ai", "script")),
    ("pause", ("pause", "tam dung", "tạm dừng")),
    ("play", ("resume", "tiep tuc", "tiếp tục")),
    ("calendar", ("schedule", "hen gio", "hẹn giờ", "lich", "lịch")),
    ("eye", ("view", "xem")),
    ("x", ("close", "cancel", "dong", "đóng", "huy", "hủy")),
    ("send", ("send", "gui", "gửi", "queue", "hang doi", "hàng đợi")),
    ("image", ("image", "thumbnail", "anh", "ảnh", "png")),
    ("microphone", ("voice", "audio", "giong", "giọng")),
    ("pin", ("pin", "unpin", "ghim", "bo ghim", "bỏ ghim")),
)


def apply_action_icons(root: QWidget, *, include_root: bool = False) -> None:
    """Apply themed icons to common buttons under ``root``.

    Args:
        root: Widget subtree to scan.
        include_root: Also decorate ``root`` when it is a button.
    """
    children = root.findChildren(QAbstractButton)
    buttons: Iterable[QAbstractButton] = (
        (root, *children) if include_root and isinstance(root, QAbstractButton) else children
    )
    for button in buttons:
        apply_action_icon(button)
    for tabs in root.findChildren(QTabWidget):
        apply_tab_icons(tabs)
    labels: Iterable[QLabel] = root.findChildren(QLabel)
    if include_root and isinstance(root, QLabel):
        labels = (root, *labels)
    for label in labels:
        apply_label_icon(label)


def apply_action_icon(button: QAbstractButton) -> None:
    """Apply or refresh the themed icon for a single button."""
    icon_name = icon_name_for_button(button)
    if icon_name is None:
        if bool(button.property(_APPLIED_PROPERTY)):
            button.setIcon(QIcon())
            button.setProperty(_APPLIED_PROPERTY, False)
        return
    button.setIcon(make_icon(icon_name, _icon_color(button, icon_name), px=_ICON_SIZE.width()))
    button.setIconSize(_ICON_SIZE)
    button.setProperty(_APPLIED_PROPERTY, True)

def apply_tab_icons(tabs: QTabWidget) -> None:
    """Apply semantic icons to every tab in a tab widget."""
    tabs.setIconSize(_ICON_SIZE)
    for index in range(tabs.count()):
        icon_name = icon_name_for_text(tabs.tabText(index)) or _FALLBACK_TAB_ICONS[
            index % len(_FALLBACK_TAB_ICONS)
        ]
        tabs.setTabIcon(index, make_icon(icon_name, icon_color(icon_name), px=_ICON_SIZE.width()))

def apply_label_icon(label: QLabel) -> None:
    """Prefix recognizable headings and labels with one compact colored glyph."""
    raw_text = _raw_label_text(label)
    if not raw_text.strip() or raw_text.lstrip().startswith("<"):
        return
    icon_name = icon_name_for_text(raw_text) or _fallback_label_icon(label)
    if icon_name is None:
        return
    emoji = _ICON_EMOJI.get(icon_name)
    if not emoji:
        return
    prefix = f"{emoji}  "
    if label.text() != f"{prefix}{raw_text}":
        label.setText(f"{prefix}{raw_text}")
    label.setProperty(_LABEL_PREFIX_PROPERTY, prefix)


def icon_name_for_button(button: QAbstractButton) -> str | None:
    """Return the best icon name for ``button``, or None when it should stay plain."""
    object_name = button.objectName()
    if object_name in _SKIP_OBJECT_NAMES:
        return None
    explicit = button.property(_EXPLICIT_PROPERTY)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if not button.icon().isNull() and not bool(button.property(_APPLIED_PROPERTY)):
        return None
    text = _normalize(button.text())
    if not text:
        return None
    for icon_name, needles in _ACTION_RULES:
        if any(_normalize(needle) in text for needle in needles):
            return icon_name
    return icon_name_for_normalized_text(text)

def icon_name_for_text(text: str) -> str | None:
    """Return a semantic icon name for free-form UI text."""
    normalized = _normalize(text)
    if not normalized:
        return None
    return icon_name_for_normalized_text(normalized)

def icon_name_for_normalized_text(normalized_text: str) -> str | None:
    """Return the first matching icon name for already-normalized text."""
    for icon_name, needles in _CONTENT_RULES:
        if any(_normalize(needle) in normalized_text for needle in needles):
            return icon_name
    return None


def icon_color(icon_name: str) -> str:
    """Return a palette-aware color for a semantic icon name."""
    palette = current_palette()
    role = _ICON_COLOR_ROLES.get(icon_name, "text_muted")
    return str(getattr(palette, role, palette.text_muted))

def _fallback_label_icon(label: QLabel) -> str | None:
    """Return a generic icon for heading-like labels that need visual anchors."""
    object_name = label.objectName()
    if object_name not in _HEADING_OBJECT_NAMES:
        return None
    return _FALLBACK_LABEL_ICONS.get(object_name, "sliders")

def _icon_color(button: QAbstractButton, icon_name: str) -> str:
    """Return a palette-aware icon color for the button variant."""
    object_name = button.objectName()
    if object_name in {"Primary", "Danger", "Destructive"}:
        return "#ffffff"
    return icon_color(icon_name)

def _raw_label_text(label: QLabel) -> str:
    """Return label text without a previously-applied icon prefix."""
    text = label.text()
    prefix = label.property(_LABEL_PREFIX_PROPERTY)
    if isinstance(prefix, str) and prefix and text.startswith(prefix):
        return text[len(prefix) :]
    return text


def _normalize(value: str) -> str:
    """Normalize UI text for icon rule matching."""
    text = value.replace("&", " ").replace("…", " ").replace("...", " ")
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return " ".join(ascii_text.casefold().split())


__all__ = [
    "apply_action_icon",
    "apply_action_icons",
    "apply_label_icon",
    "apply_tab_icons",
    "icon_color",
    "icon_name_for_button",
    "icon_name_for_text",
]
