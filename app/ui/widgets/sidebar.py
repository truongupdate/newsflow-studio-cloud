from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QListWidget, QListWidgetItem

from app_newsflow_legacy.ui.widgets.sidebar import COLLAPSED_WIDTH, EXPANDED_WIDTH, Sidebar

SECTIONS = [
    ("project", "Dự án", "📁"),
    ("import", "Nhập video", "📥"),
    ("subtitle", "Phụ đề", "📝"),
    ("translation", "Dịch", "🌐"),
    ("voice", "Giọng đọc", "🎙️"),
    ("audio", "Âm thanh", "🎧"),
    ("effects", "Hiệu ứng", "✨"),
    ("render", "Xuất video", "🎬"),
    ("settings", "Cấu hình", "⚙️"),
]


class SidebarWidget(QListWidget):
    section_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setFixedWidth(170)
        self.setSpacing(4)
        for key, label, icon in SECTIONS:
            item = QListWidgetItem(f"{icon}  {label}")
            item.setData(256, key)
            self.addItem(item)
        self.currentRowChanged.connect(self._emit_section)
        self.setCurrentRow(0)

    def _emit_section(self, row: int) -> None:
        item = self.item(row)
        if item:
            self.section_changed.emit(item.data(256))


__all__ = ["COLLAPSED_WIDTH", "EXPANDED_WIDTH", "SECTIONS", "Sidebar", "SidebarWidget"]
