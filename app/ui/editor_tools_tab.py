from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget

from app.ui.layout_components import LeftAnchoredScrollArea

# Glyph hiển thị trước mỗi tab con để người dùng quét nhanh theo luồng nhập -> xử lý -> xuất.
# Khóa theo đúng nhãn truyền từ main_window.py; nhãn lạ sẽ bỏ qua icon một cách an toàn.
_TAB_ICON_GLYPHS: dict[str, str] = {
    "Nhập video": "📥",
    "Làm tự động": "⚡",
    "Vietsub / SRT": "📝",
    "Dịch / Viết lại": "🌐",
    "Lồng tiếng": "🎙",
    "NGHI-TTS": "🔊",
    "NGHI-TTS / Offline": "🔊",
    "Đè phụ đề": "🎬",
}


class EditorToolsTab(QWidget):
    log_requested = Signal(str)
    save_current_config_requested = Signal()

    def __init__(self, tabs: list[tuple[str, QWidget]]):
        super().__init__()
        self.setObjectName("editorTools")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        title_row = QHBoxLayout()
        title = QLabel("Công cụ chỉnh sửa")
        title.setObjectName("pageTitle")
        title_row.addWidget(title)
        self.save_config_button = QPushButton("Lưu cấu hình tab đang mở")
        self.save_config_button.setObjectName("secondaryButton")
        self.save_config_button.setMinimumHeight(30)
        self.save_config_button.clicked.connect(self.save_current_config_requested.emit)
        title_row.addWidget(self.save_config_button)
        self.save_config_button.setVisible(False)
        title_row.addStretch(1)
        subtitle = QLabel("Workflow tự động, vietsub, dịch/viết lại, lồng tiếng và đè phụ đề trong cùng một workspace.")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)
        root.addLayout(title_row)
        root.addWidget(subtitle)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("editorSubTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.setMovable(False)
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.tabs.setIconSize(QSize(16, 16))
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)

        for label, tab in tabs:
            if hasattr(tab, "log_requested"):
                tab.log_requested.connect(self.log_requested.emit)
            glyph = _TAB_ICON_GLYPHS.get(label)
            if glyph:
                index = self.tabs.addTab(_scrollable_child(tab), _make_glyph_icon(glyph), label)
            else:
                index = self.tabs.addTab(_scrollable_child(tab), label)
            self.tabs.setTabToolTip(index, label)

        root.addWidget(self.tabs, 1)


def _make_glyph_icon(glyph: str, size: int = 18) -> QIcon:
    """Vẽ glyph emoji vào QPixmap để dùng làm icon tab, giữ nguyên tabText."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    font = QFont()
    font.setPixelSize(int(size * 0.82))
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    painter.end()
    return QIcon(pixmap)


def _scrollable_child(tab: QWidget) -> QScrollArea:
    scroll = LeftAnchoredScrollArea()
    scroll.setObjectName("nestedTabScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setWidget(tab)
    return scroll
