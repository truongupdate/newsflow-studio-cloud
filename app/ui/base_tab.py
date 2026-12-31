from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app.ui.layout_components import ConfigSummaryBar, MainContentWidget, RightConfigDrawer


class BaseTab(QWidget):
    log_requested = Signal(str)
    save_config_requested = Signal()

    def __init__(self, title: str, subtitle: str = ""):
        super().__init__()
        self.shell = QHBoxLayout(self)
        self.shell.setContentsMargins(18, 18, 18, 18)
        self.shell.setSpacing(14)

        self.main_content = MainContentWidget()
        self.shell.addWidget(self.main_content, 1)
        self.root = self.main_content.layout

        header = QVBoxLayout()
        title_row = QHBoxLayout()
        self.title_label = QLabel(title)
        self.title_label.setObjectName("pageTitle")
        title_row.addWidget(self.title_label)

        self.config_button = QPushButton("Cấu hình")
        self.config_button.setObjectName("secondaryButton")
        self.config_button.setMinimumHeight(30)
        title_row.addWidget(self.config_button)

        self.save_config_button = QPushButton("Lưu cấu hình")
        self.save_config_button.setObjectName("secondaryButton")
        self.save_config_button.setMinimumHeight(30)
        self.save_config_button.clicked.connect(self.save_config_requested.emit)
        title_row.addWidget(self.save_config_button)
        self.save_config_button.setVisible(False)
        title_row.addStretch(1)

        header.addLayout(title_row)
        if subtitle:
            subtitle_label = QLabel(subtitle)
            subtitle_label.setObjectName("pageSubtitle")
            subtitle_label.setWordWrap(True)
            header.addWidget(subtitle_label)
        self.root.addLayout(header)

        self.config_summary_bar = ConfigSummaryBar()
        self.config_summary_bar.setVisible(False)
        self.root.addWidget(self.config_summary_bar)

        self.config_drawer = RightConfigDrawer(self)
        self.config_button.clicked.connect(self.config_drawer.open_drawer)

    def panel(self, title: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("panel")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        if title:
            label = QLabel(title)
            label.setObjectName("panelTitle")
            layout.addWidget(label)
        self.root.addWidget(frame)
        return frame, layout

    def config_panel(self, tab_title: str, title: str = "") -> tuple[QFrame, QVBoxLayout]:
        page = self._config_page(tab_title)
        frame = QFrame()
        frame.setObjectName("panel")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        if title:
            label = QLabel(title)
            label.setObjectName("panelTitle")
            layout.addWidget(label)
        if hasattr(page, "add_panel"):
            page.add_panel(frame)
        else:
            page.layout.addWidget(frame)
        return frame, layout

    def _config_page(self, tab_title: str):
        if not hasattr(self, "_config_pages"):
            self._config_pages = {}
        if tab_title not in self._config_pages:
            self._config_pages[tab_title] = self.config_drawer.add_tab(tab_title)
        return self._config_pages[tab_title]

    def set_config_summary(self, items: list[str]) -> None:
        self.config_summary_bar.set_items(items)

    def update_config_summary(self) -> None:
        """Subclasses may override with concise current config chips."""
        return

    def button_row(self, labels: list[tuple[str, str]]) -> tuple[QHBoxLayout, dict[str, QPushButton]]:
        row = QHBoxLayout()
        row.setSpacing(8)
        buttons: dict[str, QPushButton] = {}
        for key, text in labels:
            button = QPushButton(text)
            button.setMinimumHeight(34)
            row.addWidget(button)
            buttons[key] = button
        row.addStretch(1)
        return row, buttons
