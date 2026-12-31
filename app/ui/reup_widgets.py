"""Reusable presentational widgets for the Reup UI.

Extracted from ``reup_tab.py``. These classes are pure layout/composition
widgets: they build their child widgets and expose them as attributes, but
contain no business logic and never reference ``ReupTab`` or
``ReupPlatformPageBase``.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.layout_components import RightConfigDrawer
from app.ui.widgets.video_preview import VideoPreviewWidget


class ReupConfigTabs:
    METADATA = "Metadata"
    ACCOUNT = "Tài khoản / OAuth"
    VIDEO = "Xử lý video"
    QUEUE = "Upload / Queue"
    ADVANCED = "Nâng cao"


class ReupConfigDialog(RightConfigDrawer):
    def __init__(self, owner: QWidget, platform_label: str):
        super().__init__(owner, title=f"Cấu hình {platform_label}")
        self.setMinimumSize(920, 640)
        self.resize(1080, 760)


class ReupPanel(QWidget):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("panel")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(14, 14, 14, 14)
        self.layout.setSpacing(10)
        label = QLabel(title)
        label.setObjectName("panelTitle")
        self.layout.addWidget(label)


class ReupVideoInputSection(ReupPanel):
    def __init__(self):
        super().__init__("Video đầu vào")
        self.video_label = QLabel("Chưa chọn video")
        self.video_label.setWordWrap(True)
        self.layout.addWidget(self.video_label)
        self.button_row = QHBoxLayout()
        self.choose_video_button = QPushButton("Chọn file video")
        self.use_current_button = QPushButton("Lấy video đang chọn")
        self.use_review_button = QPushButton("Lấy output Review gần nhất")
        for button in (self.choose_video_button, self.use_current_button, self.use_review_button):
            button.setMinimumHeight(34)
            self.button_row.addWidget(button)
        self.button_row.addStretch(1)
        self.layout.addLayout(self.button_row)


class ReupPreviewSection(ReupPanel):
    def __init__(self):
        super().__init__("Preview video")
        self.preview = VideoPreviewWidget()
        self.preview.setMinimumHeight(280)
        self.layout.addWidget(self.preview)


class ReupMetadataSection(ReupPanel):
    def __init__(self):
        super().__init__("Metadata và tài khoản đăng")
        self.form = QFormLayout()
        self.layout.addLayout(self.form)


class ReupUploadSection(ReupPanel):
    def __init__(self):
        super().__init__("Upload")
        self.button_row = QHBoxLayout()
        self.layout.addLayout(self.button_row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.layout.addWidget(self.progress)
        self.status_label = QLabel("Chưa upload")
        self.status_label.setWordWrap(True)
        self.layout.addWidget(self.status_label)


class ReupHistorySection(ReupPanel):
    def __init__(self):
        super().__init__("Lịch sử upload")
        self.history = QTableWidget(0, 9)
        self.history.setHorizontalHeaderLabels(
            ["Chọn", "Trạng thái", "Nền tảng", "Tài khoản", "Thời gian", "Progress", "File action", "Lỗi", "Remote"]
        )
        self.history.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.history.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.history.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.history.setMinimumHeight(230)
        self.layout.addWidget(self.history)

        self.job_log = QPlainTextEdit()
        self.job_log.setReadOnly(True)
        self.job_log.setMinimumHeight(160)
        self.job_log.setPlaceholderText("Log chi tiết từng job")
        self.layout.addWidget(self.job_log)
