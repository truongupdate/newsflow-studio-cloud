from __future__ import annotations

import csv
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.i18n import tr
from app.core.reup.models import ReupJob
from app.core.youtube_upload_manager import (
    ChannelStatus,
    JobStatus,
    ScheduleRule,
    UploadJob,
    VideoItem,
    VideoStatus,
    YouTubeChannelConfig,
    YouTubeUploadPlan,
    normalize_privacy,
    verify_before_upload,
)

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"

YOUTUBE_ACCOUNT_SETUP_GUIDE = """HUONG DAN THEM TAI KHOAN YOUTUBE DE DANG VIDEO THAT

Muc tieu
1. Tao OAuth Client trong Google Cloud.
2. Cap quyen YouTube Data API v3 cho app.
3. Ket noi kenh YouTube vao phan mem bang nut Ket noi kenh YouTube.
4. Kiem tra kenh truoc khi tao hang doi dang video.

Ban can chuan bi
- Mot tai khoan Google co kenh YouTube.
- Trinh duyet da dang nhap dung email Google do.
- Neu app Google Cloud dang o che do Testing, email nay phai nam trong Test users.

BUOC 1 - Tao hoac chon Google Cloud Project
1. Mo https://console.cloud.google.com/
2. Dang nhap bang tai khoan Google cua ban.
3. O thanh tren cung, bam vao ten project.
4. Chon project dang dung, hoac bam New Project de tao project moi.
5. Dat ten de de nho, vi du: youtube-upload-tool.
6. Ghi nho project nay, vi OAuth Client va YouTube Data API v3 phai nam trong cung project.

BUOC 2 - Bat YouTube Data API v3
1. Trong Google Cloud Console, vao APIs & Services.
2. Chon Library.
3. Tim YouTube Data API v3.
4. Bam Enable.
5. Neu chua bat API nay, dang nhap OAuth co the thanh cong nhung upload/check kenh se loi.

BUOC 3 - Cau hinh OAuth consent screen
1. Vao APIs & Services -> OAuth consent screen, hoac Google Auth Platform.
2. Chon User type la External neu day la tool ca nhan/thu nghiem.
3. Dien App name, User support email, Developer contact email.
4. Vao phan Data Access / Scopes.
5. Them 2 scope nay:
   - https://www.googleapis.com/auth/youtube.upload
   - https://www.googleapis.com/auth/youtube.readonly
6. Luu cau hinh.

BUOC 4 - Them Test users neu app dang Testing
Neu Google bao loi:
Access blocked
Error 403: access_denied
hoac ung dung chua duoc verification, hay them email dang nhap vao Test users:

1. Vao Google Auth Platform / OAuth consent screen.
2. Mo phan Audience.
3. Tim Test users.
4. Bam Add users.
5. Nhap dung email Google co kenh YouTube.
6. Bam Save.
7. Dong tab OAuth loi cu, quay lai phan mem va bam ket noi lai.

BUOC 5 - Tao OAuth Client ID
Cach de nhat: tao OAuth Client loai Desktop app.

1. Vao APIs & Services -> Credentials.
2. Bam Create credentials.
3. Chon OAuth client ID.
4. Application type: Desktop app.
5. Dat ten, vi du: NewsFlow YouTube Desktop.
6. Bam Create.
7. Copy Client ID va Client secret.

Neu Google Cloud khong cho dung Desktop app va ban dung Web application:
1. Tao OAuth Client type Web application.
2. Trong Authorized redirect URIs, them chinh xac:
   http://127.0.0.1:8765/callback
3. Bam Save.
4. Neu sau nay doi SOCIAL_OAUTH_PORT, redirect URI trong Google Cloud cung phai doi theo.

BUOC 6 - Nhap Client ID va Client Secret vao phan mem
Co 2 cach:

Cach A - Nhap trong popup cua app
1. Mo tab Quan ly YouTube.
2. Bam Ket noi kenh YouTube.
3. Trong popup tai khoan, tab YouTube, nhap:
   YOUTUBE_CLIENT_ID = Client ID vua copy
   YOUTUBE_CLIENT_SECRET = Client secret vua copy
4. Bam Luu cau hinh OAuth.
5. Bam Dang nhap / Ket noi.

Cach B - Nhap trong file .env
1. Mo file .env o thu muc project.
2. Dien:
   YOUTUBE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   YOUTUBE_CLIENT_SECRET=your-client-secret
   SOCIAL_OAUTH_PORT=8765
   SOCIAL_OAUTH_TIMEOUT=600
3. Luu file, mo lai app neu can.

BUOC 7 - Dang nhap OAuth tren trinh duyet
1. Sau khi bam Dang nhap / Ket noi, trinh duyet se mo trang Google.
2. Chon dung email co kenh YouTube.
3. Neu Google can xac nhan app chua verify, bam Continue neu ban tin day la app cua minh.
4. Dong y cac quyen YouTube.
5. Trinh duyet se quay ve dia chi localhost dang co dang:
   http://127.0.0.1:8765/callback
6. Quay lai app. Kenh YouTube se duoc luu vao danh sach.

BUOC 8 - Kiem tra tai khoan truoc khi dang
1. Trong popup tai khoan, bam Kiem tra tai khoan.
2. Ket qua dung phai co:
   - Ten kenh YouTube that.
   - Channel ID.
   - Trang thai da ket noi.
   - Quyen dang bai OK.
3. Neu bi thieu youtube.upload hoac youtube.readonly, quay lai OAuth consent screen them scope va dang nhap lai.

BUOC 9 - Dang video
1. Quay lai tab Quan ly YouTube.
2. Bam Tai lai kenh neu chua thay kenh.
3. Chon video can dang.
4. Gan video vao kenh YouTube that.
5. Dien tieu de, mo ta, the, category, privacy.
6. Bam Tao hang doi hoac Start.
7. Upload that se di qua YouTube Data API v3, khong dung cookie, khong dung mat khau YouTube.

Loi thuong gap
- redirect_uri_mismatch:
  Kiem tra Google Cloud -> OAuth Client -> Authorized redirect URIs.
  Phai co http://127.0.0.1:8765/callback neu dung Web application.

- Access blocked / access_denied:
  Them email vao Test users hoac publish/verify app tren Google Cloud.

- Khong nhan duoc OAuth code:
  Dong tab callback cu, quay lai app va bam Dang nhap / Ket noi lai.
  Kiem tra port 8765 co bi ung dung khac chiem khong.

- Thieu quyen youtube.upload:
  Them scope https://www.googleapis.com/auth/youtube.upload vao OAuth consent screen,
  sau do dang nhap lai de cap quyen moi.

- Token het han:
  Bam Lam moi token. Neu van loi, xoa tai khoan trong app va ket noi lai.

- Upload loi quota:
  YouTube Data API co gioi han quota moi ngay. Hay doi sang project Google Cloud khac,
  xin tang quota, hoac cho quota reset.

Bao mat
- Khong nhap mat khau YouTube vao app.
- Khong copy cookie trinh duyet.
- Khong commit .env, token, client secret len Git.
- Chi dang video ban so huu hoac co quyen su dung.
"""

VIDEO_COLUMN_KEYS = [
    "youtube_manager.col_select",
    "youtube_manager.col_stt",
    "youtube_manager.col_thumbnail",
    "youtube_manager.col_file_name",
    "youtube_manager.col_duration",
    "youtube_manager.col_size",
    "youtube_manager.col_status",
    "youtube_manager.col_assigned_channel",
    "youtube_manager.col_title",
    "youtube_manager.col_tags",
    "youtube_manager.col_schedule",
    "youtube_manager.col_privacy",
    "youtube_manager.col_progress",
    "youtube_manager.col_last_error",
    "youtube_manager.col_action",
]

CHANNEL_COLUMN_KEYS = [
    "youtube_manager.chan_col_select",
    "youtube_manager.chan_col_name",
    "youtube_manager.chan_col_id",
    "youtube_manager.chan_col_custom_url",
    "youtube_manager.chan_col_login",
    "youtube_manager.chan_col_daily_limit",
    "youtube_manager.chan_col_posted_today",
    "youtube_manager.chan_col_last_post",
    "youtube_manager.chan_col_status",
    "youtube_manager.chan_col_action",
]

YOUTUBE_CATEGORIES = [
    ("1", "Film & Animation"),
    ("2", "Autos & Vehicles"),
    ("10", "Music"),
    ("15", "Pets & Animals"),
    ("17", "Sports"),
    ("19", "Travel & Events"),
    ("20", "Gaming"),
    ("22", "People & Blogs"),
    ("23", "Comedy"),
    ("24", "Entertainment"),
    ("25", "News & Politics"),
    ("26", "Howto & Style"),
    ("27", "Education"),
    ("28", "Science & Technology"),
]

STATUS_COLORS = {
    VideoStatus.IMPORTED: QColor("#e5e7eb"),
    VideoStatus.PENDING: QColor("#fef3c7"),
    VideoStatus.ASSIGNED: QColor("#d1fae5"),
    VideoStatus.SCHEDULED: QColor("#dbeafe"),
    VideoStatus.WAITING: QColor("#e0f2fe"),
    VideoStatus.UPLOADING: QColor("#fed7aa"),
    VideoStatus.PROCESSING: QColor("#fde68a"),
    VideoStatus.POSTED: QColor("#bbf7d0"),
    VideoStatus.FAILED: QColor("#fecaca"),
    VideoStatus.SKIPPED: QColor("#ede9fe"),
    VideoStatus.CANCELLED: QColor("#d1d5db"),
}


class YouTubeUploadManagerWidget(QWidget):
    """Unified YouTube post manager: video rows, channel mapping, schedule, queue.

    Mirrors :class:`~app.ui.tiktok_upload_manager.TikTokUploadManagerWidget` but
    targets YouTube semantics: title/description/tags/category, privacy
    (public/unlisted/private), made-for-kids, and scheduled publish via
    ``status.publishAt`` (which forces private until the scheduled time).
    All assignment/schedule/queue state lives inside :class:`YouTubeUploadPlan`;
    table cells are a projection of that plan, not a second source of truth.
    """

    def __init__(
        self,
        channels: Iterable[YouTubeChannelConfig] | None = None,
        *,
        owner: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.owner = owner
        self.plan = YouTubeUploadPlan(channels=list(channels or []))
        self.current_folder = ""
        self._last_selected_video_id = ""
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("youtubeUploadManagerTabs")
        root.addWidget(self.tabs, 1)

        # Kenh dat len dau tien theo yeu cau (truoc Hang doi video).
        self._build_channels_tab()
        self._build_video_queue_tab()
        # self._build_schedule_tab()  # Đã xóa tab Hàng đợi
        self._build_logs_tab()
        self._build_settings_tab()
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update every visible label to the active language."""
        # Tab titles.
        tab_keys = [
            "youtube_manager.tab_channels",
            "youtube_manager.tab_video_queue",
            "youtube_manager.tab_logs",
            "youtube_manager.tab_settings",
        ]
        for index, key in enumerate(tab_keys):
            if index < self.tabs.count():
                self.tabs.setTabText(index, tr(key))

        # Channel form labels
        if hasattr(self, "_channel_id_label"):
            self._channel_id_label.setText(tr("youtube_manager.channel_id"))
            self._channel_name_label.setText(tr("youtube_manager.channel_name"))
            self._group_label.setText(tr("youtube_manager.group"))
            self._oauth_label.setText(tr("youtube_manager.oauth_tokens"))
            self._daily_limit_label.setText(tr("youtube_manager.daily_limit"))
        if hasattr(self, "add_channel_button"):
            self.add_channel_button.setText(tr("youtube_manager.add_channel"))
            self.save_channel_button.setText(tr("youtube_manager.save_channel"))
            self.clear_form_button.setText(tr("youtube_manager.clear_form"))
            self.add_group_button.setText(tr("youtube_manager.add_group"))
            self.browse_oauth_button.setText(tr("youtube_manager.browse"))

        # Toolbar buttons.
        toolbar_map = {
            "choose_folder_button": "youtube_manager.choose_folder",
            "add_videos_button": "youtube_manager.add_files",
            "reload_folder_button": "youtube_manager.reload_folder",
            "add_channel_button": "youtube_manager.add_channel",
            "set_channel_button": "youtube_manager.set_channel",
            "set_schedule_button": "youtube_manager.set_schedule",
            # "build_queue_button": "youtube_manager.build_queue",  # Đã xóa
            "dry_run_button": "youtube_manager.dry_run",
            "start_button": "youtube_manager.start",
            "pause_button": "youtube_manager.pause",
            "stop_button": "youtube_manager.stop",
            "export_log_button": "youtube_manager.export_log",
        }
        for attr, key in toolbar_map.items():
            button = getattr(self, attr, None)
            if button is not None:
                button.setText(tr(key))

        # Filter row.
        self.search_input.setPlaceholderText(tr("youtube_manager.search_placeholder"))
        self.status_filter.setItemText(0, tr("youtube_manager.all_status"))
        self.select_all_checkbox.setText(tr("youtube_manager.select_all"))

        # Table headers.
        self.video_table.setHorizontalHeaderLabels([tr(k) for k in VIDEO_COLUMN_KEYS])
        self.channel_table.setHorizontalHeaderLabels([tr(k) for k in CHANNEL_COLUMN_KEYS])

        # Channels tab buttons.
        self._reload_channels_button.setText(tr("youtube_manager.reload_channels"))
        self._add_sample_channel_button.setText(tr("youtube_manager.add_sample_channel"))
        self._account_guide_button.setText(tr("youtube_manager.account_guide"))

        # Schedule tab.
        # self.schedule_mode_combo.setItemText(0, tr("youtube_manager.schedule_mode_now"))
        # self.schedule_mode_combo.setItemText(1, tr("youtube_manager.schedule_mode_fixed_gap"))
        # self.schedule_mode_combo.setItemText(2, tr("youtube_manager.schedule_mode_random_range"))
        # self._set_form_labels(
        # self._schedule_form,
        # [
        # "youtube_manager.schedule_field_mode",
        # "youtube_manager.schedule_field_start",
        # "youtube_manager.schedule_field_end",
        # "youtube_manager.schedule_field_gap",
        # "youtube_manager.schedule_field_min_gap",
        # "youtube_manager.schedule_field_seed",
        # ],
        # )
        # self._schedule_note.setText(tr("youtube_manager.schedule_note"))
        # self._schedule_apply_button.setText(tr("youtube_manager.schedule_apply"))

        # Settings tab.
        self._set_form_labels(
            self._settings_form,
            [
                "youtube_manager.settings_title_template",
                "youtube_manager.settings_tags_template",
                "youtube_manager.settings_default_category",
                "youtube_manager.settings_default_privacy",
                None,
                "youtube_manager.settings_max_retry",
            ],
        )
        self.default_made_for_kids_check.setText(tr("youtube_manager.settings_default_made_for_kids"))
        self._settings_bulk_button.setText(tr("youtube_manager.settings_apply_bulk"))

        # Detail panel.
        self._detail_panel_title.setText(tr("youtube_manager.detail_title"))
        self._set_form_labels(
            self._detail_form,
            [
                "youtube_manager.field_channel",
                "youtube_manager.field_title",
                "youtube_manager.field_description",
                "youtube_manager.field_tags",
                "youtube_manager.field_category",
                "youtube_manager.field_schedule",
                "youtube_manager.field_privacy",
            ],
        )
        self.made_for_kids_check.setText(tr("youtube_manager.made_for_kids"))
        self._save_detail_button.setText(tr("youtube_manager.save_row_metadata"))
        self._row_log_label.setText(tr("youtube_manager.row_log"))

        # Dynamic summary + detail values reflect the active language too.
        self.refresh_summary()
        self.refresh_detail_panel()

    @staticmethod
    def _set_form_labels(form: QFormLayout, keys: list[str | None]) -> None:
        """Set the label text for each row in a form layout from translation keys."""
        for row, key in enumerate(keys):
            if key is None or row >= form.rowCount():
                continue
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            label = item.widget() if item is not None else None
            if isinstance(label, QLabel):
                label.setText(tr(key))

    def _build_video_queue_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.choose_folder_button = self._toolbar_button("choose_folder_button", tr("youtube_manager.choose_folder"))
        self.add_videos_button = self._toolbar_button("add_videos_button", tr("youtube_manager.add_files"))
        self.reload_folder_button = self._toolbar_button("reload_folder_button", tr("youtube_manager.reload_folder"))
        self.add_channel_button = self._toolbar_button("add_channel_button", tr("youtube_manager.add_channel"))
        self.set_channel_button = self._toolbar_button("set_channel_button", tr("youtube_manager.set_channel"))
        self.set_schedule_button = self._toolbar_button("set_schedule_button", tr("youtube_manager.set_schedule"))
        self.dry_run_button = self._toolbar_button("dry_run_button", tr("youtube_manager.dry_run"))
        self.start_button = self._toolbar_button("start_button", tr("youtube_manager.start"))
        self.pause_button = self._toolbar_button("pause_button", tr("youtube_manager.pause"))
        self.stop_button = self._toolbar_button("stop_button", tr("youtube_manager.stop"))
        self.export_log_button = self._toolbar_button("export_log_button", tr("youtube_manager.export_log"))
        
        # Góp tất cả các nút vào 1 hàng
        for button in [
            self.choose_folder_button, self.add_videos_button, self.reload_folder_button,
            self.add_channel_button, self.set_channel_button, self.set_schedule_button,
            self.dry_run_button, self.start_button, self.pause_button, 
            self.stop_button, self.export_log_button
        ]:
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            toolbar.addWidget(button)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self.choose_folder_button.clicked.connect(self.choose_video_folder)
        self.add_videos_button.clicked.connect(self.choose_video_files)
        self.reload_folder_button.clicked.connect(self.reload_folder)
        self.add_channel_button.clicked.connect(self.add_channel)
        self.set_channel_button.clicked.connect(self.assign_selected_to_current_channel)
        self.set_schedule_button.clicked.connect(self.apply_schedule_from_controls)
        # self.build_queue_button.clicked.connect(self.build_queue)  # Đã xóa
        self.dry_run_button.clicked.connect(self.dry_run)
        self.start_button.clicked.connect(self.start_queue)
        self.pause_button.clicked.connect(self.pause_queue)
        self.stop_button.clicked.connect(self.stop_queue)
        self.export_log_button.clicked.connect(lambda: self.export_log_csv())

        summary = QGridLayout()
        summary.setHorizontalSpacing(14)
        self.current_folder_label = QLabel(tr("youtube_manager.summary_folder", folder="-"))
        self.total_videos_label = QLabel(tr("youtube_manager.summary_total", count=0))
        self.assigned_count_label = QLabel(tr("youtube_manager.summary_assigned", assigned=0, total=0))
        self.scheduled_count_label = QLabel(tr("youtube_manager.summary_scheduled", scheduled=0, total=0))
        self.posted_count_label = QLabel(tr("youtube_manager.summary_posted", count=0))
        self.error_count_label = QLabel(tr("youtube_manager.summary_error", count=0))
        for index, label in enumerate(
            [
                self.current_folder_label,
                self.total_videos_label,
                self.assigned_count_label,
                self.scheduled_count_label,
                self.posted_count_label,
                self.error_count_label,
            ]
        ):
            label.setObjectName("summaryLabel")
            summary.addWidget(label, index // 3, index % 3)
        layout.addLayout(summary)

        body = QHBoxLayout()
        body.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(8)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setObjectName("search_input")
        self.search_input.setPlaceholderText(tr("youtube_manager.search_placeholder"))
        self.status_filter = QComboBox()
        self.status_filter.setObjectName("status_filter")
        self.status_filter.addItem(tr("youtube_manager.all_status"), "")
        for status in VideoStatus:
            self.status_filter.addItem(status.value, status.value)
        self.select_all_checkbox = QCheckBox(tr("youtube_manager.select_all"))
        self.select_all_checkbox.setObjectName("select_all_videos_checkbox")
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.status_filter)
        filter_row.addWidget(self.select_all_checkbox)
        left.addLayout(filter_row)

        self.search_input.textChanged.connect(self.apply_table_filters)
        self.status_filter.currentIndexChanged.connect(self.apply_table_filters)
        self.select_all_checkbox.toggled.connect(self.check_all_videos)

        self.video_table = QTableWidget(0, len(VIDEO_COLUMN_KEYS))
        self.video_table.setObjectName("video_queue_table")
        self.video_table.setHorizontalHeaderLabels([tr(k) for k in VIDEO_COLUMN_KEYS])
        self.video_table.setAlternatingRowColors(True)
        self.video_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.video_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.video_table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.video_table.setSortingEnabled(True)
        self.video_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.video_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.video_table.horizontalHeader().setSectionResizeMode(13, QHeaderView.ResizeMode.Stretch)
        self.video_table.verticalHeader().setVisible(False)
        self.video_table.itemSelectionChanged.connect(self.refresh_detail_panel)
        self.video_table.itemDoubleClicked.connect(lambda _item: self.preview_selected_video())
        self.video_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.video_table.customContextMenuRequested.connect(self.open_video_context_menu)
        left.addWidget(self.video_table, 1)

        self.inline_log_view = QPlainTextEdit()
        self.inline_log_view.setObjectName("realtime_log_view")
        self.inline_log_view.setReadOnly(True)
        self.inline_log_view.setMinimumHeight(90)
        left.addWidget(self.inline_log_view)

        body.addLayout(left, 4)
        body.addWidget(self._detail_panel(), 2)
        layout.addLayout(body, 1)
        self.tabs.addTab(page, tr("youtube_manager.tab_video_queue"))

    def _build_channels_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)

        # ==== Channel Input Form Section ====
        input_card = QFrame()
        input_card.setObjectName("Card")
        form = QFormLayout(input_card)
        
        # Channel ID input
        self.channel_id_edit = QLineEdit()
        self.channel_id_edit.setPlaceholderText("UCxxxxxxxxxxxxxxxxxx or @handle")
        self._channel_id_label = QLabel()
        
        # Channel name input
        self.channel_name_edit = QLineEdit()
        self.channel_name_edit.setPlaceholderText("My YouTube Channel")
        self._channel_name_label = QLabel()
        
        # Group selection
        self.channel_group_combo = QComboBox()
        self.channel_group_combo.setEditable(True)
        group_row = QHBoxLayout()
        group_row.addWidget(self.channel_group_combo, 1)
        self.add_group_button = QPushButton()
        self.add_group_button.clicked.connect(self.add_channel_group)
        group_row.addWidget(self.add_group_button)
        self._group_label = QLabel()
        
        # OAuth tokens file
        self.oauth_tokens_path_edit = QLineEdit()
        self.oauth_tokens_path_edit.setPlaceholderText("client_secrets.json")
        oauth_row = QHBoxLayout()
        oauth_row.addWidget(self.oauth_tokens_path_edit, 1)
        self.browse_oauth_button = QPushButton()
        self.browse_oauth_button.clicked.connect(self._browse_oauth_tokens)
        oauth_row.addWidget(self.browse_oauth_button)
        self._oauth_label = QLabel()
        
        # Daily limit
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 100)
        self.daily_limit_spin.setValue(10)
        self._daily_limit_label = QLabel()
        
        # Add rows to form
        form.addRow(self._channel_id_label, self.channel_id_edit)
        form.addRow(self._channel_name_label, self.channel_name_edit)
        form.addRow(self._group_label, group_row)
        form.addRow(self._oauth_label, oauth_row)
        form.addRow(self._daily_limit_label, self.daily_limit_spin)
        
        # Action buttons
        button_row = QHBoxLayout()
        self.add_channel_button = QPushButton()
        self.add_channel_button.clicked.connect(self._add_channel_from_form)
        self.save_channel_button = QPushButton()
        self.save_channel_button.clicked.connect(self._save_channel_from_form)
        self.save_channel_button.setEnabled(False)
        self.clear_form_button = QPushButton()
        self.clear_form_button.clicked.connect(self._clear_channel_form)
        button_row.addWidget(self.add_channel_button)
        button_row.addWidget(self.save_channel_button)
        button_row.addWidget(self.clear_form_button)
        button_row.addStretch(1)
        form.addRow("", button_row)
        
        layout.addWidget(input_card)
        
        # ==== Action Bar ====

        # ==== Channel Input Form Section ====
        input_card = QFrame()
        input_card.setObjectName("Card")
        form = QFormLayout(input_card)
        
        # Channel ID input
        self.channel_id_edit = QLineEdit()
        self.channel_id_edit.setPlaceholderText("UCxxxxxxxxxxxxxxxxxx or @handle")
        self._channel_id_label = QLabel()
        
        # Channel name input
        self.channel_name_edit = QLineEdit()
        self.channel_name_edit.setPlaceholderText("My YouTube Channel")
        self._channel_name_label = QLabel()
        
        # Group selection
        self.channel_group_combo = QComboBox()
        self.channel_group_combo.setEditable(True)
        group_row = QHBoxLayout()
        group_row.addWidget(self.channel_group_combo, 1)
        self.add_group_button = QPushButton()
        self.add_group_button.clicked.connect(self.add_channel_group)
        group_row.addWidget(self.add_group_button)
        self._group_label = QLabel()
        
        # OAuth tokens file
        self.oauth_tokens_path_edit = QLineEdit()
        self.oauth_tokens_path_edit.setPlaceholderText("client_secrets.json")
        oauth_row = QHBoxLayout()
        oauth_row.addWidget(self.oauth_tokens_path_edit, 1)
        self.browse_oauth_button = QPushButton()
        self.browse_oauth_button.clicked.connect(self._browse_oauth_tokens)
        oauth_row.addWidget(self.browse_oauth_button)
        self._oauth_label = QLabel()
        
        # Daily limit
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 100)
        self.daily_limit_spin.setValue(10)
        self._daily_limit_label = QLabel()
        
        # Add rows to form
        form.addRow(self._channel_id_label, self.channel_id_edit)
        form.addRow(self._channel_name_label, self.channel_name_edit)
        form.addRow(self._group_label, group_row)
        form.addRow(self._oauth_label, oauth_row)
        form.addRow(self._daily_limit_label, self.daily_limit_spin)
        
        # Action buttons
        button_row = QHBoxLayout()
        self.add_channel_button = QPushButton()
        self.add_channel_button.clicked.connect(self._add_channel_from_form)
        self.save_channel_button = QPushButton()
        self.save_channel_button.clicked.connect(self._save_channel_from_form)
        self.save_channel_button.setEnabled(False)
        self.clear_form_button = QPushButton()
        self.clear_form_button.clicked.connect(self._clear_channel_form)
        button_row.addWidget(self.add_channel_button)
        button_row.addWidget(self.save_channel_button)
        button_row.addWidget(self.clear_form_button)
        button_row.addStretch(1)
        form.addRow("", button_row)
        
        layout.addWidget(input_card)
        
        # ==== Action Bar ====
        controls = QHBoxLayout()
        self._reload_channels_button = QPushButton(tr("youtube_manager.reload_channels"))
        self._reload_channels_button.clicked.connect(self.refresh_channels_from_owner)
# REMOVED:         self._add_sample_channel_button = QPushButton(tr("youtube_manager.add_sample_channel"))
# REMOVED:         self._add_sample_channel_button.clicked.connect(self.add_channel)
        self._account_guide_button = QPushButton(tr("youtube_manager.account_guide"))
        self._account_guide_button.setObjectName("youtube_account_guide_button")
        self._account_guide_button.clicked.connect(self.show_youtube_account_guide)
        self._manage_groups_button = QPushButton(tr("youtube_manager.manage_groups"))
        self._manage_groups_button.clicked.connect(self._open_group_manager)
        controls.addWidget(self._reload_channels_button)
        controls.addWidget(self._add_sample_channel_button)
        controls.addWidget(self._account_guide_button)
        controls.addWidget(self._manage_groups_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.channel_table = QTableWidget(0, len(CHANNEL_COLUMN_KEYS))
        self.channel_table.setObjectName("channel_table")
        self.channel_table.setHorizontalHeaderLabels([tr(k) for k in CHANNEL_COLUMN_KEYS])
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.channel_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.channel_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.channel_table, 1)
        
        # Connect table selection to form
        self.channel_table.itemSelectionChanged.connect(self._on_channel_selection_changed)
        
        self.tabs.addTab(page, tr("youtube_manager.tab_channels"))

    def _build_schedule_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._schedule_form = QFormLayout()
        form = self._schedule_form
        self.schedule_mode_combo = QComboBox()
        self.schedule_mode_combo.setObjectName("schedule_mode_combo")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_now"), "now")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_fixed_gap"), "fixed_gap")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_random_range"), "random_range")
        self.schedule_start_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.schedule_start_edit.setObjectName("schedule_start_edit")
        self.schedule_start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.schedule_end_edit = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.schedule_end_edit.setObjectName("schedule_end_edit")
        self.schedule_end_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.schedule_gap_spin = QSpinBox()
        self.schedule_gap_spin.setObjectName("schedule_gap_spin")
        self.schedule_gap_spin.setRange(0, 1440)
        self.schedule_gap_spin.setValue(10)
        self.schedule_min_gap_spin = QSpinBox()
        self.schedule_min_gap_spin.setObjectName("schedule_min_gap_spin")
        self.schedule_min_gap_spin.setRange(1, 1440)
        self.schedule_min_gap_spin.setValue(15)
        self.schedule_seed_spin = QSpinBox()
        self.schedule_seed_spin.setObjectName("schedule_seed_spin")
        self.schedule_seed_spin.setRange(0, 999999)
        self.schedule_seed_spin.setValue(0)
        form.addRow(tr("youtube_manager.schedule_field_mode"), self.schedule_mode_combo)
        form.addRow(tr("youtube_manager.schedule_field_start"), self.schedule_start_edit)
        form.addRow(tr("youtube_manager.schedule_field_end"), self.schedule_end_edit)
        form.addRow(tr("youtube_manager.schedule_field_gap"), self.schedule_gap_spin)
        form.addRow(tr("youtube_manager.schedule_field_min_gap"), self.schedule_min_gap_spin)
        form.addRow(tr("youtube_manager.schedule_field_seed"), self.schedule_seed_spin)
        layout.addLayout(form)
        self._schedule_note = QLabel(tr("youtube_manager.schedule_note"))
        self._schedule_note.setWordWrap(True)
        layout.addWidget(self._schedule_note)
        self._schedule_apply_button = QPushButton(tr("youtube_manager.schedule_apply"))
        self._schedule_apply_button.clicked.connect(self.apply_schedule_from_controls)
        layout.addWidget(self._schedule_apply_button)
        layout.addStretch(1)
        # Schedule controls remain available to the "Set schedule" toolbar
        # button and the row context menu, but the dedicated tab is hidden.
        self._schedule_page = page

    def _build_logs_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self.full_log_view = QPlainTextEdit()
        self.full_log_view.setObjectName("full_log_view")
        self.full_log_view.setReadOnly(True)
        layout.addWidget(self.full_log_view, 1)
        self.tabs.addTab(page, tr("youtube_manager.tab_logs"))

    def _build_settings_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._settings_form = QFormLayout()
        form = self._settings_form
        self.title_template_input = QLineEdit("{filename}")
        self.title_template_input.setObjectName("title_template_input")
        self.tags_template_input = QLineEdit("shorts,news")
        self.tags_template_input.setObjectName("tags_template_input")
        self.default_category_combo = QComboBox()
        self.default_category_combo.setObjectName("default_category_combo")
        for value, label in YOUTUBE_CATEGORIES:
            self.default_category_combo.addItem(f"{label} ({value})", value)
        self.default_category_combo.setCurrentIndex(self.default_category_combo.findData("22"))
        self.default_privacy_combo = QComboBox()
        self.default_privacy_combo.setObjectName("default_privacy_combo")
        for value in ("public", "unlisted", "private"):
            self.default_privacy_combo.addItem(value.title(), value)
        self.default_privacy_combo.setCurrentIndex(self.default_privacy_combo.findData("private"))
        self.default_made_for_kids_check = QCheckBox(tr("youtube_manager.settings_default_made_for_kids"))
        self.default_made_for_kids_check.setObjectName("default_made_for_kids_check")
        self.max_retry_spin = QSpinBox()
        self.max_retry_spin.setObjectName("max_retry_spin")
        self.max_retry_spin.setRange(0, 10)
        self.max_retry_spin.setValue(3)
        form.addRow(tr("youtube_manager.settings_title_template"), self.title_template_input)
        form.addRow(tr("youtube_manager.settings_tags_template"), self.tags_template_input)
        form.addRow(tr("youtube_manager.settings_default_category"), self.default_category_combo)
        form.addRow(tr("youtube_manager.settings_default_privacy"), self.default_privacy_combo)
        form.addRow("", self.default_made_for_kids_check)
        form.addRow(tr("youtube_manager.settings_max_retry"), self.max_retry_spin)
        layout.addLayout(form)
        self._settings_bulk_button = QPushButton(tr("youtube_manager.settings_apply_bulk"))
        self._settings_bulk_button.clicked.connect(self.apply_templates_to_selected)
        layout.addWidget(self._settings_bulk_button)
        layout.addStretch(1)
        self.tabs.addTab(page, tr("youtube_manager.tab_settings"))

    def _detail_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("youtubeDetailPanel")
        panel.setMinimumWidth(360)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self._detail_panel_title = QLabel(tr("youtube_manager.detail_title"))
        self._detail_panel_title.setObjectName("panelTitle")
        title = self._detail_panel_title

        scroll_area = QScrollArea()
        scroll_area.setObjectName("youtube_detail_scroll_area")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.preview_label = QLabel(tr("youtube_manager.preview_video"))
        self.preview_label.setObjectName("video_preview_label")
        self.preview_label.setMinimumHeight(120)
        self.preview_label.setMaximumHeight(150)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_file_label = QLabel(tr("youtube_manager.detail_file_empty"))
        self.detail_file_label.setWordWrap(True)
        self.detail_channel_combo = QComboBox()
        self.detail_channel_combo.setObjectName("detail_channel_combo")
        self.detail_title_edit = QLineEdit()
        self.detail_title_edit.setObjectName("detail_title_edit")
        self.detail_title_edit.setMaxLength(100)
        self.detail_description_edit = QPlainTextEdit()
        self.detail_description_edit.setObjectName("detail_description_edit")
        self.detail_description_edit.setMinimumHeight(96)
        self.detail_description_edit.setMaximumHeight(160)
        self.detail_description_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.detail_tags_input = QLineEdit()
        self.detail_tags_input.setObjectName("detail_tags_input")
        self.detail_category_combo = QComboBox()
        self.detail_category_combo.setObjectName("detail_category_combo")
        for value, label in YOUTUBE_CATEGORIES:
            self.detail_category_combo.addItem(f"{label} ({value})", value)
        self.detail_schedule_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.detail_schedule_edit.setObjectName("detail_schedule_edit")
        self.detail_schedule_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.detail_privacy_combo = QComboBox()
        self.detail_privacy_combo.setObjectName("detail_privacy_combo")
        for value in ("public", "unlisted", "private"):
            self.detail_privacy_combo.addItem(value.title(), value)
        self.made_for_kids_check = QCheckBox(tr("youtube_manager.made_for_kids"))
        self.made_for_kids_check.setObjectName("made_for_kids_check")
        self.detail_status_label = QLabel(tr("youtube_manager.detail_status_empty"))
        self.detail_video_log = QPlainTextEdit()
        self.detail_video_log.setObjectName("detail_video_log")
        self.detail_video_log.setReadOnly(True)
        self.detail_video_log.setMinimumHeight(96)
        self.detail_video_log.setMaximumHeight(160)
        self.detail_video_log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._save_detail_button = QPushButton(tr("youtube_manager.save_row_metadata"))
        save_detail = self._save_detail_button
        save_detail.setObjectName("save_detail_button")
        save_detail.clicked.connect(self.save_detail_to_selected_video)

        self._detail_form = QFormLayout()
        form = self._detail_form
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.addRow(tr("youtube_manager.field_channel"), self.detail_channel_combo)
        form.addRow(tr("youtube_manager.field_title"), self.detail_title_edit)
        form.addRow(tr("youtube_manager.field_description"), self.detail_description_edit)
        form.addRow(tr("youtube_manager.field_tags"), self.detail_tags_input)
        form.addRow(tr("youtube_manager.field_category"), self.detail_category_combo)
        form.addRow(tr("youtube_manager.field_schedule"), self.detail_schedule_edit)
        form.addRow(tr("youtube_manager.field_privacy"), self.detail_privacy_combo)
        form.addRow(self.made_for_kids_check)
        layout.addWidget(title)
        content_layout.addWidget(self.preview_label)
        content_layout.addWidget(self.detail_file_label)
        content_layout.addLayout(form)
        content_layout.addWidget(save_detail)
        content_layout.addWidget(self.detail_status_label)
        self._row_log_label = QLabel(tr("youtube_manager.row_log"))
        content_layout.addWidget(self._row_log_label)
        content_layout.addWidget(self.detail_video_log)
        content_layout.addStretch(1)
        scroll_area.setWidget(content)
        layout.addWidget(scroll_area, 1)
        return panel

    def _toolbar_button(self, object_name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.setMinimumHeight(32)
        return button

    # -- video import ------------------------------------------------------ #

    def add_video_paths(self, paths: Iterable[str | Path]) -> list[VideoItem]:
        existing_paths = {str(Path(video.file_path)) for video in self.plan.videos}
        unique_paths = [path for path in paths if str(Path(path)) not in existing_paths]
        added = self.plan.add_videos_from_paths(unique_paths)
        start_index = len(self.plan.videos) - len(added) + 1
        for index, video in enumerate(added, start=start_index):
            video.status = VideoStatus.PENDING
            self._apply_defaults_to_video(video, index)
        if added:
            self.append_log(f"Added {len(added)} video(s) to YouTube queue.")
        self.refresh_videos()
        return added

    def scan_folder(self, folder: str | Path, *, recursive: bool = False) -> list[VideoItem]:
        self.current_folder = str(Path(folder))
        existing = {str(Path(video.file_path)) for video in self.plan.videos}
        scanned = [
            video
            for video in YouTubeUploadPlan().scan_folder(folder, recursive=recursive)
            if str(Path(video.file_path)) not in existing
        ]
        self.plan.videos.extend(scanned)
        for video in scanned:
            video.status = VideoStatus.PENDING
            self._apply_defaults_to_video(video, len(self.plan.videos))
        self.append_log(f"Scanned folder: {self.current_folder} ({len(scanned)} new video(s)).")
        self.refresh_videos()
        return scanned

    def choose_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục video", self.current_folder or str(Path.home()))
        if folder:
            self.scan_folder(folder)

    def choose_video_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(self, "Them video", self.current_folder or str(Path.home()), VIDEO_FILTER)
        if paths:
            self.current_folder = str(Path(paths[0]).parent)
            self.add_video_paths(paths)

    def reload_folder(self) -> None:
        if not self.current_folder:
            self.append_log("No current folder to reload.")
            return
        self.scan_folder(self.current_folder)

    # -- channels ---------------------------------------------------------- #

    def set_channels(self, channels: Iterable[Any]) -> None:
        self.plan.channels = [_coerce_channel(channel) for channel in channels]
        self.refresh_channels()
        self.refresh_videos()

    def refresh_channels_from_owner(self) -> None:
        if self.owner is None and not hasattr(self, "_standalone_account_manager"):
            self.refresh_channels()
            return
        channels: list[YouTubeChannelConfig] = []
        seen: set[str] = set()
        if hasattr(self.owner, "cached_social_accounts"):
            for account in self.owner.cached_social_accounts("youtube"):
                config = _coerce_social_account_channel(account)
                channels.append(config)
                seen.add(config.channel_id)
        if hasattr(self.owner, "cached_vault_accounts"):
            for account_id in self.owner.cached_vault_accounts("youtube"):
                if account_id not in seen:
                    channels.append(YouTubeChannelConfig(channel_id=account_id, title=account_id, status=ChannelStatus.READY))
                    seen.add(account_id)
        standalone_manager = getattr(self, "_standalone_account_manager", None)
        if standalone_manager is not None:
            for account in standalone_manager.list_accounts("youtube"):
                config = _coerce_social_account_channel(account)
                if config.channel_id not in seen:
                    channels.append(config)
                    seen.add(config.channel_id)
        standalone_vault = getattr(self, "_standalone_vault", None)
        if standalone_vault is not None:
            for account_id in standalone_vault.list_accounts("youtube"):
                if account_id not in seen:
                    channels.append(YouTubeChannelConfig(channel_id=account_id, title=account_id, status=ChannelStatus.READY))
                    seen.add(account_id)
        for channel in self.plan.channels:
            if channel.channel_id not in seen:
                channels.append(channel)
        self.set_channels(channels)

    def show_youtube_account_guide(self) -> None:
        dialog = self.create_youtube_account_guide_dialog()
        dialog.exec()

    def create_youtube_account_guide_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("youtube_manager.account_guide_title"))
        dialog.setMinimumSize(760, 620)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        title = QLabel(tr("youtube_manager.account_guide_title"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        guide_text = QPlainTextEdit()
        guide_text.setObjectName("youtube_account_guide_text")
        guide_text.setReadOnly(True)
        guide_text.setPlainText(YOUTUBE_ACCOUNT_SETUP_GUIDE)
        guide_text.setMinimumHeight(480)
        layout.addWidget(guide_text, 1)

        actions = QHBoxLayout()
        copy_button = QPushButton(tr("youtube_manager.copy_guide"))
        copy_button.setObjectName("youtube_account_guide_copy_button")
        copy_button.clicked.connect(lambda: self.copy_youtube_account_guide(guide_text.toPlainText()))
        close_button = QPushButton(tr("youtube_manager.close_guide"))
        close_button.clicked.connect(dialog.accept)
        actions.addStretch(1)
        actions.addWidget(copy_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        return dialog

    def copy_youtube_account_guide(self, text: str | None = None) -> None:
        payload = text if text is not None else YOUTUBE_ACCOUNT_SETUP_GUIDE
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(payload)
        self.append_log("Copied YouTube account setup guide to clipboard.")

    def add_channel(self) -> None:
        if self.open_youtube_account_manager():
            self.refresh_channels_from_owner()
            return
        self.add_placeholder_channel()

    def open_youtube_account_manager(self) -> bool:
        opener = getattr(self.owner, "open_account_manager", None)
        if callable(opener):
            opener("youtube")
            return True
        try:
            from app.core.accounts.account_manager import AccountManager
            from app.core.database import AppDatabase
            from app.core.reup.token_store import TokenVault
            from app.ui.social_accounts_dialog import PlatformAccountDialog
        except Exception as exc:
            self.append_error(f"Cannot open YouTube account manager: {exc}")
            return False
        if not hasattr(self, "_standalone_database"):
            self._standalone_database = AppDatabase()
            self._standalone_vault = TokenVault()
            self._standalone_account_manager = AccountManager(
                self._standalone_database,
                legacy_vault=self._standalone_vault,
            )
        dialog = PlatformAccountDialog(self._standalone_account_manager, "youtube", parent=self)
        dialog.account_changed.connect(self.refresh_channels_from_owner)
        dialog.exec()
        return True

    def add_placeholder_channel(self) -> None:
        next_index = len(self.plan.channels) + 1
        channel = YouTubeChannelConfig(
            channel_id=f"ch_{next_index:02d}",
            title=f"Channel {next_index:02d}",
            custom_url=f"@channel{next_index:02d}",
            status=ChannelStatus.READY,
            daily_post_limit=5,
            min_gap_minutes=15,
        )
        self.plan.channels.append(channel)
        self.append_log(f"Added channel {channel.channel_id}.")
        self.refresh_channels()

    # -- selection & assignment ------------------------------------------- #

    def selected_video_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.video_table.rowCount()):
            check_item = self.video_table.item(row, 0)
            id_item = self.video_table.item(row, 3)
            if not id_item:
                continue
            checked = check_item is not None and check_item.checkState() == Qt.CheckState.Checked
            selected = self.video_table.selectionModel().isRowSelected(row, self.video_table.rootIndex())
            if checked or selected:
                ids.append(str(id_item.data(Qt.ItemDataRole.UserRole) or ""))
        return [video_id for video_id in ids if video_id]

    def check_all_videos(self, checked: bool) -> None:
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def assign_selected_to_current_channel(self) -> int:
        channel_id = str(self.detail_channel_combo.currentData() or "")
        if not channel_id and self.plan.channels:
            ready = [channel for channel in self.plan.channels if channel.is_ready]
            channel_id = ready[0].channel_id if ready else ""
        if not channel_id:
            self.append_error("No Ready channel selected.")
            return 0
        return self.assign_selected_to_channel(channel_id)

    def assign_selected_to_channel(self, channel_id: str) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.assign_channel(ids, channel_id)
        self.append_log(f"Assigned {changed} video(s) to {channel_id}.")
        self.refresh_videos()
        return changed

    def bulk_assign_selected(self, mode: str, channel_ids: Iterable[str]) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.assign_channels(ids, list(channel_ids), mode=mode, seed=42)
        self.append_log(f"Bulk assignment {mode}: {changed} video(s).")
        self.refresh_videos()
        return changed

    # -- schedule ---------------------------------------------------------- #

    def apply_schedule_from_controls(self) -> int:
        mode = str(self.schedule_mode_combo.currentData() or "now")
        start = _qt_datetime(self.schedule_start_edit)
        end = _qt_datetime(self.schedule_end_edit)
        if mode == "fixed_gap":
            rule = ScheduleRule.fixed_gap(start, gap_minutes=self.schedule_gap_spin.value())
        elif mode == "random_range":
            seed_value = self.schedule_seed_spin.value()
            rule = ScheduleRule.random_range(
                start,
                end,
                min_gap_minutes=self.schedule_min_gap_spin.value(),
                seed=seed_value if seed_value else None,
            )
        else:
            rule = ScheduleRule.now()
        return self.apply_schedule_to_selected(rule)

    def apply_fixed_gap_schedule_to_selected(self, start: str | datetime, gap_minutes: int) -> int:
        start_dt = _parse_datetime(start)
        return self.apply_schedule_to_selected(ScheduleRule.fixed_gap(start_dt, gap_minutes=gap_minutes))

    def apply_schedule_to_selected(self, rule: ScheduleRule) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.apply_schedule(ids, rule)
        self.append_log(f"Scheduled {changed} video(s) with mode {rule.mode}.")
        self.refresh_videos()
        return changed

    # -- templates --------------------------------------------------------- #

    def apply_templates_to_selected(self) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        tags_template = self.tags_template_input.text().strip()
        for index, video in enumerate(self.plan.videos, start=1):
            if video.video_id not in ids:
                continue
            video.title = self._render_title_template(video, index)
            video.tags = _split_tags(tags_template)
            video.category_id = str(self.default_category_combo.currentData() or "22")
            changed += 1
        self.append_log(f"Applied templates to {changed} video(s).")
        self.refresh_videos()
        return changed

    def save_detail_to_selected_video(self) -> None:
        video = self._current_video()
        if video is None:
            return
        channel_id = str(self.detail_channel_combo.currentData() or "")
        if channel_id:
            video.assigned_channel_id = channel_id
        video.title = self.detail_title_edit.text().strip()
        video.description = self.detail_description_edit.toPlainText().strip()
        video.tags = _split_tags(self.detail_tags_input.text())
        video.category_id = str(self.detail_category_combo.currentData() or "22")
        video.schedule_time = _qt_datetime(self.detail_schedule_edit)
        video.privacy = "private" if video.schedule_time else normalize_privacy(
            str(self.detail_privacy_combo.currentData() or "private")
        )
        video.made_for_kids = self.made_for_kids_check.isChecked()
        if video.assigned_channel_id and video.schedule_time:
            video.status = VideoStatus.SCHEDULED
        elif video.assigned_channel_id:
            video.status = VideoStatus.ASSIGNED
        else:
            video.status = VideoStatus.PENDING
        video.log.append(f"Metadata saved at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_videos()

    # -- queue ------------------------------------------------------------- #

    def build_queue(self) -> list[UploadJob]:
        jobs = self.plan.build_queue()
        for job in jobs:
            job.max_retry = self.max_retry_spin.value()
        self.append_log(f"Built queue with {len(jobs)} job(s).")
        self.refresh_videos()
        return jobs

    def dry_run(self) -> Any:
        if not self.plan.jobs:
            self.build_queue()
        result = self.plan.dry_run()
        header = "Dry Run OK" if result.ok else "Dry Run found blocking issues"
        self.append_log(header)
        if result.summary:
            self.append_log(result.summary)
        return result

    def start_queue(self) -> Any:
        if not self.plan.jobs:
            self.build_queue()
        result = self.plan.dry_run()
        if not result.ok:
            self.append_error("Start blocked by preflight errors.")
            QMessageBox.warning(self, tr("youtube_manager.preflight"), result.summary or tr("youtube_manager.queue_has_errors"))
            return result
        if self._can_enqueue_real_reup_jobs():
            return self._enqueue_real_reup_jobs(result)
        videos = self.plan.video_by_id
        channels = self.plan.channel_by_id
        for job in self.plan.jobs:
            video = videos.get(job.video_id)
            channel = channels.get(job.channel_id)
            if video is None or channel is None:
                continue
            verify = verify_before_upload(job, video, channel)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                video.status = VideoStatus.FAILED
                video.last_error = verify.message
                continue
            job.status = JobStatus.WAITING
            video.status = VideoStatus.WAITING
            video.log.append("Verified mapping and ready for upload worker.")
        self.append_log("Queue started: all runnable jobs are verified and waiting for upload worker.")
        self.refresh_videos()
        return result

    def _can_enqueue_real_reup_jobs(self) -> bool:
        owner = self.owner
        queue = getattr(owner, "queue", None)
        return callable(getattr(queue, "add_job", None)) and callable(getattr(owner, "run_jobs", None))

    def _enqueue_real_reup_jobs(self, result: Any) -> Any:
        owner = self.owner
        queue = getattr(owner, "queue")
        run_jobs = getattr(owner, "run_jobs")
        videos = self.plan.video_by_id
        channels = self.plan.channel_by_id
        created_ids: list[str] = []
        for job in self.plan.jobs:
            video = videos.get(job.video_id)
            channel = channels.get(job.channel_id)
            if video is None or channel is None:
                continue
            verify = verify_before_upload(job, video, channel)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                video.status = VideoStatus.FAILED
                video.last_error = verify.message
                continue
            reup_job = self._reup_job_from_upload_job(job, video)
            try:
                job_id = queue.add_job(reup_job)
            except Exception as exc:
                message = str(exc)
                job.status = JobStatus.FAILED
                job.last_error = message
                video.status = VideoStatus.FAILED
                video.last_error = message
                self.append_error(f"Cannot enqueue YouTube upload: {message}")
                continue
            created_ids.append(job_id)
            job.status = JobStatus.WAITING
            video.status = VideoStatus.WAITING
            video.log.append(f"Queued real YouTube upload job: {job_id}")
        self.refresh_videos()
        if not created_ids:
            self.append_error("No YouTube jobs were queued.")
            return result
        self.append_log(f"Queued {len(created_ids)} real YouTube upload job(s).")
        run_jobs(created_ids)
        return result

    @staticmethod
    def _reup_job_from_upload_job(job: UploadJob, video: VideoItem) -> ReupJob:
        return ReupJob(
            platform="youtube",
            account_id=job.channel_id,
            video_path=video.file_path,
            title=job.title or video.title or Path(video.file_path).stem,
            description=job.description,
            tags=list(job.tags),
            thumbnail_path=video.thumbnail_path,
            privacy=job.privacy,
            schedule_time=job.schedule_time.isoformat(timespec="minutes") if job.schedule_time else "",
            options={
                "rights_confirmed": True,
                "category_id": job.category_id,
                "made_for_kids": job.made_for_kids,
            },
            max_retries=job.max_retry,
        )

    def pause_queue(self) -> None:
        self.append_log("Queue paused.")

    def stop_queue(self) -> None:
        for job in self.plan.jobs:
            if job.status not in {JobStatus.POSTED, JobStatus.FAILED}:
                job.status = JobStatus.CANCELLED
        for video in self.plan.videos:
            if video.status not in {VideoStatus.POSTED, VideoStatus.FAILED}:
                video.status = VideoStatus.CANCELLED
        self.append_log("Queue stopped; pending rows marked Cancelled.")
        self.refresh_videos()

    def preview_selected_video(self) -> None:
        video = self._current_video()
        if video is None:
            return
        self.preview_label.setText(video.file_name)
        self.append_log(f"Preview requested: {video.file_path}")

    def open_video_context_menu(self, position) -> None:
        menu = QMenu(self)
        assign_menu = menu.addMenu(tr("youtube_manager.set_channel"))
        for channel in self.plan.channels:
            action = assign_menu.addAction(f"{channel.channel_id} - {channel.status.value}")
            action.setEnabled(channel.is_ready)
            action.triggered.connect(
                lambda _checked=False, channel_id=channel.channel_id: self.assign_selected_to_channel(channel_id)
            )
        menu.addAction(tr("youtube_manager.settings_apply_bulk"), self.apply_templates_to_selected)
        menu.addAction(tr("youtube_manager.set_schedule"), self.apply_schedule_from_controls)
        menu.addAction(tr("youtube_manager.schedule_mode_now"), lambda: self.apply_schedule_to_selected(ScheduleRule.now()))
        menu.addAction(tr("youtube_manager.preview_video"), self.preview_selected_video)
        menu.addAction(tr("youtube_manager.col_status"), self.reset_selected_status)
        menu.exec(self.video_table.viewport().mapToGlobal(position))

    def reset_selected_status(self) -> None:
        ids = set(self.selected_video_ids())
        for video in self.plan.videos:
            if video.video_id in ids:
                video.status = VideoStatus.PENDING
                video.progress = 0
                video.last_error = ""
        self.refresh_videos()

    # -- refresh ----------------------------------------------------------- #

    def refresh_all(self) -> None:
        self.refresh_channels()
        self.refresh_videos()

    def refresh_channels(self) -> None:
        self.detail_channel_combo.blockSignals(True)
        self.detail_channel_combo.clear()
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id} - {channel.status.value}"
            self.detail_channel_combo.addItem(label, channel.channel_id)
        self.detail_channel_combo.blockSignals(False)

        self.channel_table.setSortingEnabled(False)
        self.channel_table.setRowCount(len(self.plan.channels))
        for row, channel in enumerate(self.plan.channels):
            self.channel_table.setItem(row, 0, _check_item(False))
            self.channel_table.setItem(row, 1, _item(channel.title or channel.channel_id))
            self.channel_table.setItem(row, 2, _item(channel.channel_id))
            self.channel_table.setItem(row, 3, _item(channel.custom_url))
            self.channel_table.setItem(row, 4, _item("OK" if channel.is_ready else "Need check"))
            self.channel_table.setItem(row, 5, _item(str(channel.daily_post_limit or "Unlimited")))
            self.channel_table.setItem(row, 6, _item(str(channel.posted_today)))
            last_post = channel.last_post_at.isoformat(sep=" ", timespec="minutes") if channel.last_post_at else "-"
            self.channel_table.setItem(row, 7, _item(last_post))
            self.channel_table.setItem(row, 8, _item(channel.status.value))
            self.channel_table.setItem(row, 9, _item("..."))
        self.channel_table.setSortingEnabled(True)

    def refresh_videos(self) -> None:
        self.video_table.setSortingEnabled(False)
        self.video_table.setRowCount(len(self.plan.videos))
        for row, video in enumerate(self.plan.videos):
            self.video_table.setItem(row, 0, _check_item(False))
            self.video_table.setItem(row, 1, _item(str(row + 1)))
            self.video_table.setItem(row, 2, _item("thumb" if video.thumbnail_path else "-"))
            name_item = _item(video.file_name)
            name_item.setData(Qt.ItemDataRole.UserRole, video.video_id)
            name_item.setData(Qt.ItemDataRole.UserRole + 1, video.file_path)
            self.video_table.setItem(row, 3, name_item)
            self.video_table.setItem(row, 4, _item(_format_duration(video.duration)))
            self.video_table.setItem(row, 5, _item(_format_size(video.size_mb)))
            self.video_table.setItem(row, 6, _status_item(video.status))
            self.video_table.setItem(row, 7, _item(video.assigned_channel_id or "-"))
            self.video_table.setItem(row, 8, _item(video.title))
            self.video_table.setItem(row, 9, _item(", ".join(video.tags)))
            schedule = video.schedule_time.isoformat(sep=" ", timespec="minutes") if video.schedule_time else "-"
            self.video_table.setItem(row, 10, _item(schedule))
            self.video_table.setItem(row, 11, _item(video.privacy.title()))
            self.video_table.setItem(row, 12, _item(f"{video.progress}%"))
            self.video_table.setItem(row, 13, _item(video.last_error or "-"))
            self.video_table.setItem(row, 14, _item("..."))
        self.video_table.setSortingEnabled(True)
        self.apply_table_filters()
        self.refresh_summary()
        self.refresh_detail_panel()

    def apply_table_filters(self) -> None:
        query = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
        status = str(self.status_filter.currentData() or "") if hasattr(self, "status_filter") else ""
        for row in range(self.video_table.rowCount()):
            file_item = self.video_table.item(row, 3)
            status_item = self.video_table.item(row, 6)
            file_name = file_item.text().lower() if file_item else ""
            row_status = status_item.text() if status_item else ""
            visible = (not query or query in file_name) and (not status or status == row_status)
            self.video_table.setRowHidden(row, not visible)

    def refresh_summary(self) -> None:
        total = len(self.plan.videos)
        assigned = sum(1 for video in self.plan.videos if video.assigned_channel_id)
        scheduled = sum(1 for video in self.plan.videos if video.schedule_time)
        posted = sum(1 for video in self.plan.videos if video.status is VideoStatus.POSTED)
        failed = sum(1 for video in self.plan.videos if video.status is VideoStatus.FAILED or video.last_error)
        folder = self.current_folder or "-"
        self.current_folder_label.setText(tr("youtube_manager.summary_folder", folder=folder))
        self.total_videos_label.setText(tr("youtube_manager.summary_total", count=total))
        self.assigned_count_label.setText(tr("youtube_manager.summary_assigned", assigned=assigned, total=total))
        self.scheduled_count_label.setText(tr("youtube_manager.summary_scheduled", scheduled=scheduled, total=total))
        self.posted_count_label.setText(tr("youtube_manager.summary_posted", count=posted))
        self.error_count_label.setText(tr("youtube_manager.summary_error", count=failed))

    def refresh_detail_panel(self) -> None:
        video = self._current_video()
        if video is None:
            self.detail_file_label.setText(tr("youtube_manager.detail_file_empty"))
            self.detail_title_edit.setText("")
            self.detail_description_edit.setPlainText("")
            self.detail_tags_input.setText("")
            self.detail_status_label.setText(tr("youtube_manager.detail_status_empty"))
            self.detail_video_log.setPlainText("")
            return
        self._last_selected_video_id = video.video_id
        self.detail_file_label.setText(tr("youtube_manager.detail_file", name=video.file_name))
        self.detail_title_edit.setText(video.title)
        self.detail_description_edit.setPlainText(video.description)
        self.detail_tags_input.setText(", ".join(video.tags))
        if video.schedule_time:
            self.detail_schedule_edit.setDateTime(QDateTime(video.schedule_time))
        channel_index = self.detail_channel_combo.findData(video.assigned_channel_id)
        if channel_index >= 0:
            self.detail_channel_combo.setCurrentIndex(channel_index)
        category_index = self.detail_category_combo.findData(video.category_id)
        if category_index >= 0:
            self.detail_category_combo.setCurrentIndex(category_index)
        privacy_index = self.detail_privacy_combo.findData(video.privacy)
        if privacy_index >= 0:
            self.detail_privacy_combo.setCurrentIndex(privacy_index)
        self.made_for_kids_check.setChecked(video.made_for_kids)
        self.detail_status_label.setText(tr("youtube_manager.detail_status", status=video.status.value))
        self.detail_video_log.setPlainText("\n".join(video.log[-20:]))

    def export_log_csv(self, path: str | Path | None = None) -> str:
        if path is None:
            selected, _filter = QFileDialog.getSaveFileName(self, tr("youtube_manager.export_dialog_title"), "youtube_upload_log.csv", "CSV (*.csv)")
            if not selected:
                return ""
            path = selected
        output = Path(path)
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["video_id", "file_name", "channel_id", "schedule_time", "privacy", "status", "progress", "last_error"])
            for video in self.plan.videos:
                writer.writerow(
                    [
                        video.video_id,
                        video.file_name,
                        video.assigned_channel_id,
                        video.schedule_time.isoformat() if video.schedule_time else "",
                        video.privacy,
                        video.status.value,
                        video.progress,
                        video.last_error,
                    ]
                )
        self.append_log(f"Exported log: {output}")
        return str(output)

    def to_project_dict(self) -> dict[str, Any]:
        return {
            "project_name": "youtube_upload_manager",
            "folder_path": self.current_folder,
            "channels": [_serialize_channel(channel) for channel in self.plan.channels],
            "videos": [_serialize_video(video) for video in self.plan.videos],
            "queue": [_serialize_job(job) for job in self.plan.jobs],
            "settings": {
                "title_template": self.title_template_input.text(),
                "tags_template": self.tags_template_input.text(),
                "default_category": str(self.default_category_combo.currentData() or "22"),
                "default_privacy": str(self.default_privacy_combo.currentData() or "private"),
                "default_made_for_kids": self.default_made_for_kids_check.isChecked(),
                "max_retry": self.max_retry_spin.value(),
            },
        }

    def append_log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}"
        if hasattr(self, "inline_log_view"):
            self.inline_log_view.appendPlainText(line)
        if hasattr(self, "full_log_view"):
            self.full_log_view.appendPlainText(line)
        self._emit_owner_status(text)


    def append_error(self, message: str) -> None:
        """Log a message and surface it as a top-right error toast."""
        text = str(message or "").strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}"
        if hasattr(self, "inline_log_view"):
            self.inline_log_view.appendPlainText(line)
        if hasattr(self, "full_log_view"):
            self.full_log_view.appendPlainText(line)
        self._emit_owner_signal("error_message", text)

    def _emit_owner_status(self, message: str) -> None:
        """Surface a status message as a top-right toast via the owner page."""
        self._emit_owner_signal("status_message", message)

    def _emit_owner_signal(self, signal_name: str, message: str) -> None:
        """Emit a named owner-page signal (status_message/error_message) if present."""
        owner = getattr(self, "owner", None)
        signal = getattr(owner, signal_name, None)
        emit = getattr(signal, "emit", None)
        if callable(emit):
            emit(message)

    def _current_video(self) -> VideoItem | None:
        selected_rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        row = selected_rows[0] if selected_rows else 0 if self.video_table.rowCount() else -1
        if row < 0:
            return None
        id_item = self.video_table.item(row, 3)
        video_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "") if id_item else self._last_selected_video_id
        return self.plan.video_by_id.get(video_id)

    def _apply_defaults_to_video(self, video: VideoItem, index: int) -> None:
        video.title = self._render_title_template(video, index)
        if hasattr(self, "tags_template_input") and not video.tags:
            video.tags = _split_tags(self.tags_template_input.text())
        if hasattr(self, "default_category_combo"):
            video.category_id = str(self.default_category_combo.currentData() or video.category_id)
        if hasattr(self, "default_privacy_combo"):
            video.privacy = normalize_privacy(str(self.default_privacy_combo.currentData() or video.privacy))
        if hasattr(self, "default_made_for_kids_check"):
            video.made_for_kids = self.default_made_for_kids_check.isChecked()

    def _render_title_template(self, video: VideoItem, index: int) -> str:
        template = self.title_template_input.text() if hasattr(self, "title_template_input") else "{filename}"
        channel = self.plan.channel_by_id.get(video.assigned_channel_id)
        return (
            template.replace("{filename}", Path(video.file_name).stem)
            .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
            .replace("{channel_name}", channel.title if channel else "")
            .replace("{index}", str(index))
        )[:100]


def _item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _check_item(checked: bool) -> QTableWidgetItem:
    item = QTableWidgetItem("")
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    return item


def _status_item(status: VideoStatus) -> QTableWidgetItem:
    item = _item(status.value)
    item.setBackground(STATUS_COLORS.get(status, QColor("#ffffff")))
    return item


def _format_duration(value: float) -> str:
    seconds = max(0, int(value or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _format_size(value: float) -> str:
    return f"{float(value or 0):.1f} MB"


def _split_tags(text: str) -> list[str]:
    values: list[str] = []
    for raw in str(text or "").replace("\n", ",").split(","):
        value = raw.strip().strip("#")
        if value and value not in values:
            values.append(value)
    return values


def _parse_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return datetime.fromisoformat(text)


def _qt_datetime(edit: QDateTimeEdit) -> datetime:
    return edit.dateTime().toPython()


def _coerce_channel(raw: Any) -> YouTubeChannelConfig:
    if isinstance(raw, YouTubeChannelConfig):
        return raw
    if isinstance(raw, dict):
        status = _coerce_status(raw.get("status"))
        metadata = raw.get("metadata") or {}
        channel_id = str(
            raw.get("channel_id")
            or raw.get("id")
            or raw.get("account_id")
            or metadata.get("channel_id")
            or raw.get("custom_url")
            or ""
        )
        return YouTubeChannelConfig(
            channel_id=channel_id,
            title=str(raw.get("display_name") or raw.get("title") or channel_id),
            custom_url=str(metadata.get("custom_url") or raw.get("custom_url") or ""),
            avatar_url=str(metadata.get("avatar_url") or raw.get("avatar_url") or ""),
            status=status,
            daily_post_limit=int(metadata.get("daily_post_limit") or raw.get("daily_post_limit") or 0),
            min_gap_minutes=int(metadata.get("min_gap_minutes") or raw.get("min_gap_minutes") or 0),
            posted_today=int(metadata.get("posted_today") or raw.get("posted_today") or 0),
            can_custom_thumbnail=bool(metadata.get("can_post", True)),
        )
    metadata = getattr(raw, "metadata", {}) or {}
    channel_id = str(getattr(raw, "channel_id", "") or getattr(raw, "account_id", "") or getattr(raw, "id", ""))
    status_value = getattr(raw, "status", "")
    return YouTubeChannelConfig(
        channel_id=channel_id,
        title=str(getattr(raw, "display_name", "") or channel_id),
        custom_url=str(metadata.get("custom_url") or getattr(raw, "custom_url", "") or ""),
        avatar_url=str(getattr(raw, "avatar_url", "") or metadata.get("avatar_url") or ""),
        status=_coerce_status(status_value, missing_scopes=metadata.get("missing_scopes")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 0),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 0),
        posted_today=int(metadata.get("posted_today") or 0),
        can_custom_thumbnail=bool(metadata.get("can_post", True)),
    )


def _coerce_social_account_channel(raw: Any) -> YouTubeChannelConfig:
    metadata = getattr(raw, "metadata", {}) or {}
    account_id = str(getattr(raw, "id", "") or getattr(raw, "account_id", "") or getattr(raw, "channel_id", ""))
    public_channel_id = str(getattr(raw, "channel_id", "") or getattr(raw, "account_id", "") or account_id)
    title = str(getattr(raw, "display_name", "") or public_channel_id or account_id)
    return YouTubeChannelConfig(
        channel_id=account_id,
        title=title,
        custom_url=str(metadata.get("custom_url") or public_channel_id),
        avatar_url=str(getattr(raw, "avatar_url", "") or metadata.get("avatar_url") or ""),
        status=_coerce_status(getattr(raw, "status", ""), missing_scopes=metadata.get("missing_scopes")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 0),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 0),
        posted_today=int(metadata.get("posted_today") or 0),
        can_custom_thumbnail=bool(metadata.get("can_post", True)),
    )

def _coerce_status(value: Any, *, missing_scopes: Any = None) -> ChannelStatus:
    if missing_scopes:
        return ChannelStatus.NEED_LOGIN
    text = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    if text in {"ready", "connected", "ok"}:
        return ChannelStatus.READY
    if text in {"disabled", "disable"}:
        return ChannelStatus.DISABLED
    if text in {"cooling down", "cooldown"}:
        return ChannelStatus.COOLING_DOWN
    if text in {"limited", "limit"}:
        return ChannelStatus.LIMITED
    if text in {"error", "api error"}:
        return ChannelStatus.ERROR
    if text in {"missing permission", "missing scope", "need login", "needlogin"}:
        return ChannelStatus.NEED_LOGIN
    return ChannelStatus.NEED_LOGIN


def _serialize_channel(channel: YouTubeChannelConfig) -> dict[str, Any]:
    payload = asdict(channel)
    payload["status"] = channel.status.value
    payload["last_post_at"] = channel.last_post_at.isoformat() if channel.last_post_at else None
    return payload


def _serialize_video(video: VideoItem) -> dict[str, Any]:
    payload = asdict(video)
    payload["status"] = video.status.value
    payload["schedule_time"] = video.schedule_time.isoformat() if video.schedule_time else None
    return payload


def _serialize_job(job: UploadJob) -> dict[str, Any]:
    payload = asdict(job)
    payload["status"] = job.status.value
    payload["schedule_time"] = job.schedule_time.isoformat() if job.schedule_time else None
    payload["posted_at"] = job.posted_at.isoformat() if job.posted_at else None
    return payload

    def _browse_oauth_tokens(self) -> None:
        """Open file browser for OAuth tokens JSON file."""
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("youtube_manager.select_oauth_file"),
            "",
            "JSON files (*.json);;All files (*.*)"
        )
        if path:
            self.oauth_tokens_path_edit.setText(path)
    
    def add_channel_group(self) -> None:
        """Add a new channel group to the dropdown."""
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self,
            tr("youtube_manager.add_group_title"),
            tr("youtube_manager.add_group_prompt")
        )
        if ok and text.strip():
            if self.channel_group_combo.findText(text.strip()) == -1:
                self.channel_group_combo.addItem(text.strip())
                self.channel_group_combo.setCurrentText(text.strip())
    
    def _add_channel_from_form(self) -> None:
        """Add a new channel from the input form."""
        from PySide6.QtWidgets import QMessageBox
        channel_id = self.channel_id_edit.text().strip()
        channel_name = self.channel_name_edit.text().strip()
        
        if not channel_id:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.channel_id_required")
            )
            return
        
        # Create channel config (use existing data structure)
        from app.models.youtube_channel import YouTubeChannelConfig
        new_channel = YouTubeChannelConfig(
            channel_id=channel_id,
            channel_name=channel_name or channel_id,
            group=self.channel_group_combo.currentText().strip(),
            oauth_tokens_path=self.oauth_tokens_path_edit.text().strip() or None,
            daily_limit=self.daily_limit_spin.value()
        )
        
        # Add to plan
        self.plan.channels.append(new_channel)
        self.refresh_channels_table()
        self._clear_channel_form()
        
        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            tr("youtube_manager.channel_added", name=channel_name or channel_id)
        )
    
    def _save_channel_from_form(self) -> None:
        """Save changes to the selected channel from the form."""
        selected = self.channel_table.selectedItems()
        if not selected:
            return
        
        row = selected[0].row()
        if row >= len(self.plan.channels):
            return
        
        channel = self.plan.channels[row]
        channel.channel_id = self.channel_id_edit.text().strip()
        channel.channel_name = self.channel_name_edit.text().strip()
        channel.group = self.channel_group_combo.currentText().strip()
        channel.oauth_tokens_path = self.oauth_tokens_path_edit.text().strip() or None
        channel.daily_limit = self.daily_limit_spin.value()
        
        self.refresh_channels_table()
        self._clear_channel_form()
        self.save_channel_button.setEnabled(False)
    
    def _clear_channel_form(self) -> None:
        """Clear all channel input fields."""
        self.channel_id_edit.clear()
        self.channel_name_edit.clear()
        self.channel_group_combo.setCurrentIndex(-1)
        self.oauth_tokens_path_edit.clear()
        self.daily_limit_spin.setValue(10)
        self.save_channel_button.setEnabled(False)
    
    def _on_channel_selection_changed(self) -> None:
        """Load selected channel into the form for editing."""
        selected = self.channel_table.selectedItems()
        if not selected:
            self._clear_channel_form()
            return
        
        row = selected[0].row()
        if row >= len(self.plan.channels):
            return
        
        channel = self.plan.channels[row]
        self.channel_id_edit.setText(channel.channel_id)
        self.channel_name_edit.setText(channel.channel_name or "")
        self.channel_group_combo.setCurrentText(channel.group or "")
        self.oauth_tokens_path_edit.setText(getattr(channel, "oauth_tokens_path", "") or "")
        self.daily_limit_spin.setValue(getattr(channel, "daily_limit", 10))
        self.save_channel_button.setEnabled(True)
    
    def _open_group_manager(self) -> None:
        """Open dialog to manage channel groups."""
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(
            self,
            tr("youtube_manager.info"),
            tr("youtube_manager.group_feature_coming_soon")
        )

