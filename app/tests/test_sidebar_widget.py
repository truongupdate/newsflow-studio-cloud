from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.ui.widgets.sidebar import SidebarWidget


def test_sidebar_sections_show_icons_without_changing_section_keys() -> None:
    app = QApplication.instance() or QApplication([])
    sidebar = SidebarWidget()

    assert SidebarWidget.__module__ == "app.ui.widgets.sidebar"

    expected = [
        ("project", "📁  Dự án"),
        ("import", "📥  Nhập video"),
        ("subtitle", "📝  Phụ đề"),
        ("translation", "🌐  Dịch"),
        ("voice", "🎙️  Giọng đọc"),
        ("audio", "🎧  Âm thanh"),
        ("effects", "✨  Hiệu ứng"),
        ("render", "🎬  Xuất video"),
        ("settings", "⚙️  Cấu hình"),
    ]

    assert sidebar.count() == len(expected)
    for row, (key, label) in enumerate(expected):
        item = sidebar.item(row)
        assert item.text() == label
        assert item.data(256) == key

    emitted: list[str] = []
    sidebar.section_changed.connect(emitted.append)
    sidebar.setCurrentRow(1)
    app.processEvents()

    assert emitted[-1] == "import"
