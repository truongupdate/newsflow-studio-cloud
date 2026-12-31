from __future__ import annotations

import copy as _copy
import csv
import uuid
from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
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
from app.core.tiktok_upload_manager import (
    AccountStatus,
    JobStatus,
    ScheduleRule,
    TikTokAccountConfig,
    TikTokUploadPlan,
    UploadJob,
    VideoItem,
    VideoStatus,
    verify_before_upload,
)
from app.ui.flow_layout import FlowLayout

MEDIA_FILTER = (
    "Media (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.jpg *.jpeg *.png *.gif *.webp);;"
    "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;"
    "Image (*.jpg *.jpeg *.png *.gif *.webp);;All files (*.*)"
)

ITEM_COLUMN_KEYS = [
    "tiktok_manager.col_select",
    "tiktok_manager.col_stt",
    "tiktok_manager.col_type",
    "tiktok_manager.col_file_message",
    "tiktok_manager.col_duration",
    "tiktok_manager.col_size",
    "tiktok_manager.col_status",
    "tiktok_manager.col_assigned_page",
    "tiktok_manager.col_message",
    "tiktok_manager.col_hashtags",
    "tiktok_manager.col_schedule",
    "tiktok_manager.col_progress",
    "tiktok_manager.col_last_error",
    "tiktok_manager.col_action",
]

ACCOUNT_COLUMN_KEYS = [
    "tiktok_manager.acc_col_select",
    "tiktok_manager.acc_col_account_name",
    "tiktok_manager.acc_col_page_name",
    "tiktok_manager.acc_col_page_id",
    "tiktok_manager.acc_col_proxy",
    "tiktok_manager.acc_col_token_status",
    "tiktok_manager.acc_col_daily_limit",
    "tiktok_manager.acc_col_posted_today",
    "tiktok_manager.acc_col_last_post",
    "tiktok_manager.acc_col_status",
    "tiktok_manager.acc_col_action",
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


class TikTokUploadManagerWidget(QWidget):
    """Unified TikTok post manager: post/video/reel rows, page mapping, schedule, queue.

    Mirrors the TikTok Manager layout (queue, accounts, schedule, logs, settings)
    but targets TikTok Pages and supports three publish kinds: text/link posts,
    feed videos, and Reels. All assignment/schedule/queue state lives inside
    ``TikTokUploadPlan``; table cells are a projection of that plan so upload
    verification can trust the core mapping.
    """

    def __init__(
        self,
        accounts: Iterable[TikTokAccountConfig] | None = None,
        *,
        owner: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.owner = owner
        self.plan = TikTokUploadPlan(accounts=list(accounts or []))
        self.current_folder = ""
        self._last_selected_item_id = ""
        self._publish_session = None
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("TikTokUploadManagerTabs")
        root.addWidget(self.tabs, 1)

        # Trang dat len dau tien theo yeu cau (truoc Hang doi bai).
        self._build_accounts_tab()
        self._build_post_queue_tab()
        self._build_schedule_tab()
        self._build_logs_tab()
        self._build_settings_tab()
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update every visible label to the active language."""
        tab_keys = [
            "tiktok_manager.tab_pages",
            "tiktok_manager.tab_post_queue",
            "tiktok_manager.tab_logs",
            "tiktok_manager.tab_settings",
        ]
        for index, key in enumerate(tab_keys):
            if index < self.tabs.count():
                self.tabs.setTabText(index, tr(key))

        toolbar_map = {
            "choose_folder_button": "tiktok_manager.choose_folder",
            "add_media_button": "tiktok_manager.add_files",
            "import_excel_button": "tiktok_manager.import_excel",
            "add_post_button": "tiktok_manager.add_post",
            "reload_folder_button": "tiktok_manager.reload_folder",
            "add_account_button": "tiktok_manager.add_page",
            "set_account_button": "tiktok_manager.set_page",
            "set_kind_button": "tiktok_manager.set_type",
            "set_schedule_button": "tiktok_manager.set_schedule",
            "export_log_button": "tiktok_manager.export_log",
        }
        for attr, key in toolbar_map.items():
            button = getattr(self, attr, None)
            if button is not None:
                button.setText(tr(key))

        # Filter row.
        self.search_input.setPlaceholderText(tr("tiktok_manager.search_placeholder"))
        self.status_filter.setItemText(0, tr("tiktok_manager.all_status"))
        self.kind_filter.setItemText(0, tr("tiktok_manager.all_types"))
        self.select_all_checkbox.setText(tr("tiktok_manager.select_all"))

        # Table headers.
        self.item_table.setHorizontalHeaderLabels([tr(k) for k in ITEM_COLUMN_KEYS])
        self.account_table.setHorizontalHeaderLabels([tr(k) for k in ACCOUNT_COLUMN_KEYS])

        # Pages tab buttons.
        self._reload_pages_button.setText(tr("tiktok_manager.reload_pages"))
        self._connect_pages_button.setText(tr("tiktok_manager.connect_real_page"))
        self._manual_token_button.setText(tr("tiktok_manager.add_manual_token"))
        self._sync_schedule_button.setText(tr("tiktok_manager.sync_tiktok_schedule"))
        self._guide_button.setText(tr("tiktok_manager.show_guide"))

        # Schedule tab.
        self.schedule_mode_combo.setItemText(0, tr("tiktok_manager.schedule_mode_now"))
        self.schedule_mode_combo.setItemText(1, tr("tiktok_manager.schedule_mode_fixed_gap"))
        self.schedule_mode_combo.setItemText(2, tr("tiktok_manager.schedule_mode_random_range"))
        self._set_form_labels(
            self._schedule_form,
            [
                "tiktok_manager.schedule_field_mode",
                "tiktok_manager.schedule_field_start",
                "tiktok_manager.schedule_field_end",
                "tiktok_manager.schedule_field_gap",
                "tiktok_manager.schedule_field_min_gap",
                "tiktok_manager.schedule_field_seed",
            ],
        )
        self._schedule_apply_button.setText(tr("tiktok_manager.schedule_apply"))

        # Settings tab.
        self._set_form_labels(
            self._settings_form,
            [
                "tiktok_manager.settings_message_template",
                "tiktok_manager.settings_hashtag_template",
                "tiktok_manager.settings_default_type",
                "tiktok_manager.settings_max_retry",
                "tiktok_manager.settings_telegram_enabled",
                "tiktok_manager.settings_telegram_bot_token",
                "tiktok_manager.settings_telegram_chat_id",
            ],
        )
        self._settings_bulk_button.setText(tr("tiktok_manager.settings_apply_bulk"))

        # Detail panel.
        self._detail_panel_title.setText(tr("tiktok_manager.detail_title"))
        self._set_form_labels(
            self._detail_form,
            [
                "tiktok_manager.field_type",
                "tiktok_manager.field_page",
                "tiktok_manager.field_message",
                "tiktok_manager.field_hashtags",
                "tiktok_manager.field_link",
                "tiktok_manager.field_schedule",
            ],
        )
        self.detail_link_input.setPlaceholderText(tr("tiktok_manager.link_placeholder"))
        self._save_detail_button.setText(tr("tiktok_manager.save_row_metadata"))
        self._row_log_label.setText(tr("tiktok_manager.row_log"))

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

    def _build_post_queue_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        toolbar = FlowLayout(hspacing=6, vspacing=6)
        # Spacing set via FlowLayout constructor
        self.choose_folder_button = self._toolbar_button("choose_folder_button", tr("tiktok_manager.choose_folder"))
        self.add_media_button = self._toolbar_button("add_media_button", tr("tiktok_manager.add_files"))
        self.import_excel_button = self._toolbar_button("import_excel_button", tr("tiktok_manager.import_excel"))
        self.add_post_button = self._toolbar_button("add_post_button", tr("tiktok_manager.add_post"))
        self.reload_folder_button = self._toolbar_button("reload_folder_button", tr("tiktok_manager.reload_folder"))
        self.add_account_button = self._toolbar_button("add_account_button", tr("tiktok_manager.add_page"))
        self.set_account_button = self._toolbar_button("set_account_button", tr("tiktok_manager.set_page"))
        self.set_kind_button = self._toolbar_button("set_kind_button", tr("tiktok_manager.set_type"))
        self.set_schedule_button = self._toolbar_button("set_schedule_button", tr("tiktok_manager.set_schedule"))
        self.export_log_button = self._toolbar_button("export_log_button", tr("tiktok_manager.export_log"))
        for button in [
            self.choose_folder_button,
            self.add_media_button,
            self.import_excel_button,
            self.add_post_button,
            self.reload_folder_button,
            self.add_account_button,
            self.set_account_button,
            self.set_kind_button,
            self.set_schedule_button,
            self.export_log_button,
        ]:
            toolbar.addWidget(button)
        layout.addLayout(toolbar)

        self.choose_folder_button.clicked.connect(self.choose_media_folder)
        self.add_media_button.clicked.connect(self.choose_media_files)
        self.import_excel_button.clicked.connect(self.import_scheduler_excel_file)
        self.add_post_button.clicked.connect(self.add_blank_post)
        self.reload_folder_button.clicked.connect(self.reload_folder)
        self.add_account_button.clicked.connect(self.open_account_manager)
        self.set_account_button.clicked.connect(self.assign_selected_to_current_account)
        self.set_kind_button.clicked.connect(self.apply_kind_from_controls)
        self.set_schedule_button.clicked.connect(self.apply_schedule_from_controls)
        self.export_log_button.clicked.connect(lambda: self.export_log_csv())

        summary = QGridLayout()
        summary.setHorizontalSpacing(14)
        self.current_folder_label = QLabel(tr("tiktok_manager.summary_folder", folder="-"))
        self.total_items_label = QLabel(tr("tiktok_manager.summary_total", count=0))
        self.assigned_count_label = QLabel(tr("tiktok_manager.summary_assigned", assigned=0, total=0))
        self.scheduled_count_label = QLabel(tr("tiktok_manager.summary_scheduled", count=0, scheduled=0, total=0))
        self.posted_count_label = QLabel(tr("tiktok_manager.summary_posted", count=0))
        self.error_count_label = QLabel(tr("tiktok_manager.summary_error", count=0))
        for index, label in enumerate(
            [
                self.current_folder_label,
                self.total_items_label,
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
        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setObjectName("item_search_input")
        self.search_input.setPlaceholderText(tr("tiktok_manager.search_placeholder"))
        self.status_filter = QComboBox()
        self.status_filter.setObjectName("item_status_filter")
        self.status_filter.addItem(tr("tiktok_manager.all_status"), "")
        for status in VideoStatus:
            self.status_filter.addItem(status.value, status.value)
        self.kind_filter = QComboBox()
        self.kind_filter.setObjectName("item_kind_filter")
        self.kind_filter.addItem(tr("tiktok_manager.all_types"), "")
        for kind in VideoStatus:
            self.kind_filter.addItem(kind.value, kind.value)
        self.select_all_checkbox = QCheckBox(tr("tiktok_manager.select_all"))
        self.select_all_checkbox.setObjectName("select_all_items_checkbox")
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.status_filter)
        filter_row.addWidget(self.kind_filter)
        filter_row.addWidget(self.select_all_checkbox)
        left.addLayout(filter_row)

        self.search_input.textChanged.connect(self.apply_table_filters)
        self.status_filter.currentIndexChanged.connect(self.apply_table_filters)
        self.kind_filter.currentIndexChanged.connect(self.apply_table_filters)
        self.select_all_checkbox.toggled.connect(self.check_all_items)

        self.item_table = QTableWidget(0, len(ITEM_COLUMN_KEYS))
        self.item_table.setObjectName("post_queue_table")
        self.item_table.setHorizontalHeaderLabels([tr(k) for k in ITEM_COLUMN_KEYS])
        self.item_table.setAlternatingRowColors(True)
        self.item_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.item_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.item_table.setSortingEnabled(True)
        self.item_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.item_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.item_table.horizontalHeader().setSectionResizeMode(12, QHeaderView.ResizeMode.Stretch)
        self.item_table.verticalHeader().setVisible(False)
        self.item_table.itemSelectionChanged.connect(self.refresh_detail_panel)
        self.item_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.item_table.customContextMenuRequested.connect(self.open_item_context_menu)
        left.addWidget(self.item_table, 1)

        self.inline_log_view = QPlainTextEdit()
        self.inline_log_view.setObjectName("realtime_log_view")
        self.inline_log_view.setReadOnly(True)
        self.inline_log_view.setMinimumHeight(90)
        left.addWidget(self.inline_log_view)

        body.addLayout(left, 4)
        body.addWidget(self._detail_panel(), 2)
        layout.addLayout(body, 1)
        self.tabs.addTab(page, tr("tiktok_manager.tab_post_queue"))

    def _build_accounts_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        controls = QHBoxLayout()
        self._reload_pages_button = QPushButton(tr("tiktok_manager.reload_pages"))
        self._reload_pages_button.clicked.connect(self.refresh_accounts_from_owner)
        self._connect_pages_button = QPushButton(tr("tiktok_manager.connect_real_page"))
        self._connect_pages_button.clicked.connect(self.open_account_manager)
        self._manual_token_button = QPushButton(tr("tiktok_manager.add_manual_token"))
        self._manual_token_button.clicked.connect(self.open_manual_page_token_dialog)
        self._sync_schedule_button = QPushButton(tr("tiktok_manager.sync_tiktok_schedule"))
        self._sync_schedule_button.clicked.connect(self.sync_last_scheduled_posts)
        self._guide_button = QPushButton(tr("tiktok_manager.show_guide"))
        self._guide_button.clicked.connect(self.show_account_guide)
        controls.addWidget(self._reload_pages_button)
        controls.addWidget(self._connect_pages_button)
        controls.addWidget(self._manual_token_button)
        controls.addWidget(self._sync_schedule_button)
        controls.addStretch(1)
        controls.addWidget(self._guide_button)
        layout.addLayout(controls)

        self.account_table = QTableWidget(0, len(ACCOUNT_COLUMN_KEYS))
        self.account_table.setObjectName("account_table")
        self.account_table.setHorizontalHeaderLabels([tr(k) for k in ACCOUNT_COLUMN_KEYS])
        self.account_table.setAlternatingRowColors(True)
        self.account_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        
        # Configure column widths for better Vietnamese text display
        header = self.account_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)  # Select checkbox
        header.resizeSection(0, 50)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Account name
        header.setMinimumSectionSize(150)  # Ensure minimum width for stretched columns
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # Page name
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)  # Page ID
        header.resizeSection(3, 120)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)  # Proxy
        header.resizeSection(4, 100)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)  # Token status
        header.resizeSection(5, 120)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)  # Daily limit
        header.resizeSection(6, 120)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)  # Posted today
        header.resizeSection(7, 140)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)  # Last post time
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Fixed)  # Status
        header.resizeSection(9, 100)
        header.setSectionResizeMode(10, QHeaderView.ResizeMode.Fixed)  # Action
        header.resizeSection(10, 100)

        layout.addWidget(self.account_table, 1)
        self.tabs.addTab(page, tr("tiktok_manager.tab_pages"))

    def _build_schedule_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._schedule_form = QFormLayout()
        form = self._schedule_form
        self.schedule_mode_combo = QComboBox()
        self.schedule_mode_combo.setObjectName("schedule_mode_combo")
        self.schedule_mode_combo.addItem(tr("tiktok_manager.schedule_mode_now"), "now")
        self.schedule_mode_combo.addItem(tr("tiktok_manager.schedule_mode_fixed_gap"), "fixed_gap")
        self.schedule_mode_combo.addItem(tr("tiktok_manager.schedule_mode_random_range"), "random_range")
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
        form.addRow(tr("tiktok_manager.schedule_field_mode"), self.schedule_mode_combo)
        form.addRow(tr("tiktok_manager.schedule_field_start"), self.schedule_start_edit)
        form.addRow(tr("tiktok_manager.schedule_field_end"), self.schedule_end_edit)
        form.addRow(tr("tiktok_manager.schedule_field_gap"), self.schedule_gap_spin)
        form.addRow(tr("tiktok_manager.schedule_field_min_gap"), self.schedule_min_gap_spin)
        form.addRow(tr("tiktok_manager.schedule_field_seed"), self.schedule_seed_spin)
        layout.addLayout(form)
        self._schedule_apply_button = QPushButton(tr("tiktok_manager.schedule_apply"))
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
        self.tabs.addTab(page, tr("tiktok_manager.tab_logs"))

    def _build_settings_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._settings_form = QFormLayout()
        form = self._settings_form
        self.message_template_input = QLineEdit("{filename}")
        self.message_template_input.setObjectName("message_template_input")
        self.hashtag_template_input = QLineEdit("#TikTok")
        self.hashtag_template_input.setObjectName("hashtag_template_input")
        self.default_kind_combo = QComboBox()
        self.default_kind_combo.setObjectName("default_kind_combo")
        for kind in VideoStatus:
            self.default_kind_combo.addItem(kind.value, kind.value)
        self.max_retry_spin = QSpinBox()
        self.max_retry_spin.setObjectName("max_retry_spin")
        self.max_retry_spin.setRange(0, 10)
        self.max_retry_spin.setValue(3)
        self.telegram_enabled_checkbox = QCheckBox()
        self.telegram_enabled_checkbox.setObjectName("telegram_enabled_checkbox")
        self.telegram_bot_token_input = QLineEdit()
        self.telegram_bot_token_input.setObjectName("telegram_bot_token_input")
        self.telegram_bot_token_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.telegram_chat_id_input = QLineEdit()
        self.telegram_chat_id_input.setObjectName("telegram_chat_id_input")
        form.addRow(tr("tiktok_manager.settings_message_template"), self.message_template_input)
        form.addRow(tr("tiktok_manager.settings_hashtag_template"), self.hashtag_template_input)
        form.addRow(tr("tiktok_manager.settings_default_type"), self.default_kind_combo)
        form.addRow(tr("tiktok_manager.settings_max_retry"), self.max_retry_spin)
        form.addRow(tr("tiktok_manager.settings_telegram_enabled"), self.telegram_enabled_checkbox)
        form.addRow(tr("tiktok_manager.settings_telegram_bot_token"), self.telegram_bot_token_input)
        form.addRow(tr("tiktok_manager.settings_telegram_chat_id"), self.telegram_chat_id_input)
        layout.addLayout(form)
        self._settings_bulk_button = QPushButton(tr("tiktok_manager.settings_apply_bulk"))
        self._settings_bulk_button.clicked.connect(self.apply_templates_to_selected)
        layout.addWidget(self._settings_bulk_button)
        layout.addStretch(1)
        self.tabs.addTab(page, tr("tiktok_manager.tab_settings"))

    def _detail_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("TikTokDetailPanel")
        panel.setMinimumWidth(360)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self._detail_panel_title = QLabel(tr("tiktok_manager.detail_title"))
        self._detail_panel_title.setObjectName("panelTitle")
        title = self._detail_panel_title

        scroll_area = QScrollArea()
        scroll_area.setObjectName("tiktok_detail_scroll_area")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.preview_label = QLabel(tr("tiktok_manager.preview"))
        self.preview_label.setObjectName("media_preview_label")
        self.preview_label.setMinimumHeight(120)
        self.preview_label.setMaximumHeight(150)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_file_label = QLabel(tr("tiktok_manager.detail_file_empty"))
        self.detail_file_label.setWordWrap(True)
        self.detail_kind_combo = QComboBox()
        self.detail_kind_combo.setObjectName("detail_kind_combo")
        for kind in VideoStatus:
            self.detail_kind_combo.addItem(kind.value, kind.value)
        self.detail_account_combo = QComboBox()
        self.detail_account_combo.setObjectName("detail_account_combo")
        self.detail_message_edit = QPlainTextEdit()
        self.detail_message_edit.setObjectName("detail_message_edit")
        self.detail_message_edit.setMinimumHeight(96)
        self.detail_message_edit.setMaximumHeight(150)
        self.detail_message_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.detail_hashtag_input = QLineEdit()
        self.detail_hashtag_input.setObjectName("detail_hashtag_input")
        self.detail_link_input = QLineEdit()
        self.detail_link_input.setObjectName("detail_link_input")
        self.detail_link_input.setPlaceholderText(tr("tiktok_manager.link_placeholder"))
        self.detail_schedule_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.detail_schedule_edit.setObjectName("detail_schedule_edit")
        self.detail_schedule_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.detail_status_label = QLabel(tr("tiktok_manager.detail_status_empty"))
        self.detail_item_log = QPlainTextEdit()
        self.detail_item_log.setObjectName("detail_item_log")
        self.detail_item_log.setReadOnly(True)
        self.detail_item_log.setMinimumHeight(96)
        self.detail_item_log.setMaximumHeight(160)
        self.detail_item_log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._save_detail_button = QPushButton(tr("tiktok_manager.save_row_metadata"))
        save_detail = self._save_detail_button
        save_detail.setObjectName("save_detail_button")
        save_detail.clicked.connect(self.save_detail_to_selected_item)

        self._detail_form = QFormLayout()
        form = self._detail_form
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.addRow(tr("tiktok_manager.field_type"), self.detail_kind_combo)
        form.addRow(tr("tiktok_manager.field_page"), self.detail_account_combo)
        form.addRow(tr("tiktok_manager.field_message"), self.detail_message_edit)
        form.addRow(tr("tiktok_manager.field_hashtags"), self.detail_hashtag_input)
        form.addRow(tr("tiktok_manager.field_link"), self.detail_link_input)
        form.addRow(tr("tiktok_manager.field_schedule"), self.detail_schedule_edit)
        layout.addWidget(title)
        content_layout.addWidget(self.preview_label)
        content_layout.addWidget(self.detail_file_label)
        content_layout.addLayout(form)
        content_layout.addWidget(save_detail)
        content_layout.addWidget(self.detail_status_label)
        self._row_log_label = QLabel(tr("tiktok_manager.row_log"))
        content_layout.addWidget(self._row_log_label)
        content_layout.addWidget(self.detail_item_log)
        content_layout.addStretch(1)
        scroll_area.setWidget(content)
        layout.addWidget(scroll_area, 1)
        return panel

    def _toolbar_button(self, object_name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.setMinimumHeight(32)
        return button

    # ----- import / scan -------------------------------------------------

    def _default_kind(self) -> VideoStatus:
        if hasattr(self, "default_kind_combo"):
            return VideoStatus(str(self.default_kind_combo.currentData() or VideoStatus.POST.value))
        return VideoStatus.POST

    def add_media_paths(
        self, paths: Iterable[str | Path], *, kind: VideoStatus | None = None
    ) -> list[VideoItem]:
        existing_paths = {str(Path(item.file_path)) for item in self.plan.items if item.file_path}
        unique_paths = [path for path in paths if str(Path(path)) not in existing_paths]
        added = self.plan.add_items_from_paths(unique_paths, kind=kind)
        start_index = len(self.plan.items) - len(added) + 1
        for index, item in enumerate(added, start=start_index):
            item.status = VideoStatus.PENDING
            item.message = self._render_message_template(item, index)
        if added:
            self.append_log(f"Added {len(added)} media item(s) to TikTok queue.")
        self.refresh_items()
        return added

    def add_blank_post(self) -> VideoItem:
        item = self.plan.add_text_post("")
        item.status = VideoStatus.PENDING
        item.message = self._render_message_template(item, len(self.plan.items))
        self.append_log("Added a blank text/link post.")
        self.refresh_items()
        return item

    def scan_folder(
        self, folder: str | Path, *, recursive: bool = False, kind: VideoStatus | None = None
    ) -> list[VideoItem]:
        self.current_folder = str(Path(folder))
        existing = {str(Path(item.file_path)) for item in self.plan.items if item.file_path}
        scanned = [
            item
            for item in TikTokUploadPlan().scan_folder(folder, recursive=recursive, kind=kind)
            if str(Path(item.file_path)) not in existing
        ]
        self.plan.items.extend(scanned)
        for item in scanned:
            item.status = VideoStatus.PENDING
            item.message = self._render_message_template(item, len(self.plan.items))
        self.append_log(f"Scanned folder: {self.current_folder} ({len(scanned)} new item(s)).")
        self.refresh_items()
        return scanned

    def choose_media_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Chon folder media", self.current_folder or str(Path.home())
        )
        if folder:
            self.scan_folder(folder, kind=self._default_kind())

    def choose_media_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Them media", self.current_folder or str(Path.home()), MEDIA_FILTER
        )
        if paths:
            self.current_folder = str(Path(paths[0]).parent)
            self.add_media_paths(paths)

    def import_scheduler_excel_file(self, path: str | Path | None = None) -> list[VideoItem]:
        if path is None:
            selected, _filter = QFileDialog.getOpenFileName(
                self,
                tr("tiktok_manager.import_excel_dialog_title"),
                self.current_folder or str(Path.home()),
                "Excel (*.xlsx)",
            )
            if not selected:
                return []
            path = selected
        from app.core.tiktok_scheduler_importer import (
            TikTokSchedulerImportError,
            import_scheduler_workbook,
        )

        try:
            result = import_scheduler_workbook(path)
        except TikTokSchedulerImportError as exc:
            self.append_error(str(exc))
            return []
        existing_accounts = {account.account_id for account in self.plan.accounts}
        for account in result.accounts:
            if account.account_id not in existing_accounts:
                self.plan.accounts.append(account)
                existing_accounts.add(account.account_id)
        existing_items = {item.item_id for item in self.plan.items}
        added = [item for item in result.items if item.item_id not in existing_items]
        self.plan.items.extend(added)
        if added:
            self.current_folder = str(Path(path).parent)
        self.append_log(
            "Imported TikTok scheduler workbook: "
            f"{len(added)} post(s), {result.project_count} project(s), {result.skipped_count} skipped."
        )
        self.refresh_accounts()
        self.refresh_items()
        return added

    def reload_folder(self) -> None:
        if not self.current_folder:
            self.append_log("No current folder to reload.")
            return
        self.scan_folder(self.current_folder, kind=self._default_kind())

    # ----- accounts ------------------------------------------------------

    def set_accounts(self, accounts: Iterable[Any]) -> None:
        self.plan.accounts = [_coerce_account(account) for account in accounts]
        self.refresh_accounts()
        self.refresh_items()

    def refresh_accounts_from_owner(self) -> None:
        if self.owner is None:
            self.refresh_accounts()
            return
        accounts: list[TikTokAccountConfig] = []
        seen: set[str] = set()
        if hasattr(self.owner, "cached_social_accounts"):
            for account in self.owner.cached_social_accounts("TikTok"):
                config = _coerce_account(account)
                self._merge_owner_secret(config, raw_account=account)
                accounts.append(config)
                seen.add(config.account_id)
        if hasattr(self.owner, "cached_vault_accounts"):
            for account_id in self.owner.cached_vault_accounts("TikTok"):
                if account_id not in seen:
                    payload = self._owner_tiktok_secret(account_id)
                    config = _coerce_account({"id": account_id, **payload})
                    if not config.account_id:
                        config.account_id = account_id
                    if not config.page_name:
                        config.page_name = account_id
                    config.status = AccountStatus.READY if config.access_token else AccountStatus.NEED_LOGIN
                    accounts.append(config)
                    seen.add(account_id)
        for account in self.plan.accounts:
            if account.account_id not in seen:
                accounts.append(account)
        self.set_accounts(accounts)


    def show_account_guide(self) -> None:
        """Show detailed guide for adding TikTok accounts in Vietnamese."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Hướng dẫn thêm tài khoản TikTok Page")
        dialog.setMinimumSize(800, 600)
        
        layout = QVBoxLayout(dialog)
        
        # Title
        title = QLabel("<h2>Hướng dẫn chi tiết thêm TikTok Page</h2>")
        title.setWordWrap(True)
        layout.addWidget(title)
        
        # Scrollable content
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setSpacing(15)
        
        guide_html = """
<h3>Phương pháp 1: Kết nối trực tiếp (Khuyến nghị)</h3>
<ol>
<li><b>Nhấn nút "Kết nối Page thật"</b> ở tab Pages</li>
<li>Đăng nhập tài khoản TikTok của bạn</li>
<li>Chọn Page mà bạn muốn kết nối</li>
<li>Cấp quyền cho ứng dụng</li>
<li>Page sẽ tự động được thêm vào danh sách</li>
</ol>

<h3>Phương pháp 2: Thêm Page Token thủ công</h3>
<p><b>Bước 1: Tạo TikTok App</b></p>
<ol>
<li>Truy cập: <code>https://developers.TikTok.com/apps</code></li>
<li>Nhấn <b>"Tạo ứng dụng"</b></li>
<li>Chọn loại: <b>"Doanh nghiệp"</b> hoặc <b>"Người tiêu dùng"</b></li>
<li>Đặt tên ứng dụng và email liên hệ</li>
<li>Sau khi tạo xong, vào <b>Cài đặt > Cơ bản</b> để lấy <b>App ID</b></li>
</ol>

<p><b>Bước 2: Lấy Page Access Token</b></p>
<ol>
<li>Vào trang Graph API Explorer: <code>https://developers.TikTok.com/tools/explorer</code></li>
<li>Chọn ứng dụng vừa tạo ở dropdown</li>
<li>Nhấn <b>"Tạo mã truy cập"</b> (Generate Access Token)</li>
<li>Chọn Page bạn muốn quản lý</li>
<li>Cấp các quyền sau:
<ul>
<li><code>pages_manage_posts</code> - Đăng bài lên Page</li>
<li><code>pages_read_engagement</code> - Đọc tương tác</li>
<li><code>pages_show_list</code> - Xem danh sách Page</li>
<li><code>publish_video</code> - Đăng video (nếu cần)</li>
</ul>
</li>
<li>Sau khi cấp quyền, sao chép <b>Access Token</b> hiển thị</li>
</ol>

<p><b>Bước 3: Lấy Page ID</b></p>
<ol>
<li>Truy cập Page TikTok của bạn</li>
<li>Nhấn vào <b>"Giới thiệu"</b> (About)</li>
<li>Cuộn xuống phần <b>"Thông tin liên hệ và thông tin cơ bản"</b></li>
<li>Tìm <b>"Page ID"</b> và sao chép (dãy số dài)</li>
<li><i>Hoặc: nhấn chuột phải vào ảnh đại diện Page > Sao chép địa chỉ liên kết, ID nằm trong URL</i></li>
</ol>

<p><b>Bước 4: Thêm vào ứng dụng</b></p>
<ol>
<li>Nhấn nút <b>"Thêm Page token thủ công"</b> ở tab Pages</li>
<li>Điền <b>Page ID</b> vừa lấy được</li>
<li>Điền <b>Page Access Token</b> vừa tạo</li>
<li>Điền tên hiển thị (tùy chọn)</li>
<li>Nhấn <b>"Lưu"</b></li>
</ol>

<h3>Lưu ý quan trọng</h3>
<ul>
<li>Access Token mặc định có hiệu lực <b>1-2 giờ</b></li>
<li>Để có token <b>không hết hạn</b>, dùng công cụ Graph API Explorer:
<ol style="margin-top:5px;">
<li>Chọn token vừa tạo</li>
<li>Nhấn biểu tượng <b>ℹ️ (info)</b> bên cạnh token</li>
<li>Nhấn <b>"Mở rộng mã truy cập"</b> (Extend Access Token)</li>
<li>Token mới sẽ có hiệu lực <b>60 ngày</b> hoặc <b>không giới hạn</b></li>
</ol>
</li>
<li>Giữ token bảo mật, không chia sẻ công khai</li>
<li>Bạn phải là <b>Admin hoặc Editor</b> của Page để lấy token</li>
</ul>

<h3>Kiểm tra kết nối</h3>
<p>Sau khi thêm Page, nhấn nút <b>"Làm mới Pages"</b> để kiểm tra trạng thái kết nối.</p>
<p>Nếu thấy biểu tượng ✅ màu xanh, Page đã sẵn sàng để đăng bài.</p>
"""
        
        guide_label = QLabel(guide_html)
        guide_label.setWordWrap(True)
        guide_label.setTextFormat(Qt.TextFormat.RichText)
        guide_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        guide_label.setOpenExternalLinks(False)
        content_layout.addWidget(guide_label)
        content_layout.addStretch()
        
        scroll.setWidget(content_widget)
        layout.addWidget(scroll)
        
        # Close button
        close_button = QPushButton("Đóng")
        close_button.clicked.connect(dialog.accept)
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        button_layout.addWidget(close_button)
        layout.addLayout(button_layout)
        
        dialog.exec()

    def open_account_manager(self) -> None:
        if self.owner is not None and hasattr(self.owner, "open_account_manager"):
            self.owner.open_account_manager("TikTok-reels")
            self.refresh_accounts_from_owner()
            return
        try:
            from app.core.accounts.account_manager import AccountManager
            from app.ui.social_accounts_dialog import PlatformAccountDialog
        except Exception as exc:
            self.append_error(f"Cannot open TikTok account manager: {exc}")
            return
        manager = getattr(self.owner, "account_manager", None) or AccountManager()
        dialog = PlatformAccountDialog(manager, "TikTok-reels", parent=self)
        dialog.account_changed.connect(self.refresh_accounts_from_owner)
        dialog.exec()
        self.refresh_accounts_from_owner()

    def open_manual_page_token_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Add TikTok Page token")
        dialog.setMinimumWidth(520)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        page_id_input = QLineEdit()
        page_id_input.setPlaceholderText("TikTok Page ID")
        page_name_input = QLineEdit()
        page_name_input.setPlaceholderText("Optional display name")
        token_input = QLineEdit()
        token_input.setEchoMode(QLineEdit.EchoMode.Password)
        token_input.setPlaceholderText("Page access token")
        graph_version_input = QLineEdit("v20.0")
        form.addRow("Page ID", page_id_input)
        form.addRow("Page name", page_name_input)
        form.addRow("Page token", token_input)
        form.addRow("Graph version", graph_version_input)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        page_id = page_id_input.text().strip()
        token = token_input.text().strip()
        if not page_id or not token:
            QMessageBox.warning(self, "TikTok Page token", "Page ID and Page access token are required.")
            return
        try:
            from app.core.accounts.account_manager import AccountManager

            manager = getattr(self.owner, "account_manager", None) or AccountManager()
            provider = manager.provider("TikTok-reels")
            save = getattr(provider, "save_manual_page_token")
            account = save(
                page_id=page_id,
                page_access_token=token,
                page_name=page_name_input.text().strip(),
                graph_version=graph_version_input.text().strip() or "v20.0",
            )
        except Exception as exc:
            self.append_error(f"TikTok Page token check failed: {exc}")
            QMessageBox.warning(self, "TikTok Page token", str(exc))
            return
        self.append_log(f"Connected TikTok Page: {getattr(account, 'display_name', page_id)}")
        self.refresh_accounts_from_owner()

    def sync_last_scheduled_posts(self) -> int:
        from app.core.tiktok_publisher import TikTokPublishError, fetch_last_scheduled_post_time

        changed = 0
        for account in self.plan.accounts:
            if not account.access_token or not account.page_id:
                continue
            try:
                latest = fetch_last_scheduled_post_time(
                    account,
                    session=self._publish_session,
                    on_log=self.append_log,
                )
            except TikTokPublishError as exc:
                self.append_error(f"Cannot sync TikTok schedule for {account.page_name}: {exc}")
                continue
            if latest is not None:
                account.last_post_at = latest
                changed += 1
        self.append_log(f"Synced TikTok scheduled post anchor for {changed} page(s).")
        self.refresh_accounts()
        return changed

    def _merge_owner_secret(self, config: TikTokAccountConfig, *, raw_account: Any | None = None) -> None:
        payload = self._owner_tiktok_secret(config.account_id)
        if not payload and raw_account is not None and bool(getattr(raw_account, "is_default", False)):
            payload = self._owner_tiktok_secret("default")
        if not payload:
            return
        token = str(
            payload.get("page_access_token")
            or payload.get("access_token")
            or payload.get("token")
            or ""
        )
        if token and not config.access_token:
            config.access_token = token
        if payload.get("page_id") and not config.page_id:
            config.page_id = str(payload.get("page_id") or "")
        if payload.get("display_name") and not config.page_name:
            config.page_name = str(payload.get("display_name") or "")
        if payload.get("graph_version"):
            config.graph_version = str(payload.get("graph_version") or config.graph_version)
        if config.access_token and config.page_id and config.status is AccountStatus.NEED_LOGIN:
            config.status = AccountStatus.READY

    def _owner_tiktok_secret(self, account_id: str) -> dict[str, Any]:
        owner = getattr(self, "owner", None)
        loader = getattr(owner, "load_tiktok_account_secret", None)
        if callable(loader):
            payload = loader(account_id)
            return payload if isinstance(payload, dict) else {}
        vault = getattr(owner, "vault", None) or getattr(owner, "legacy_vault", None)
        load_account = getattr(vault, "load_account", None)
        if callable(load_account):
            try:
                payload = load_account("TikTok-reels", account_id)
            except Exception:
                return {}
            return payload if isinstance(payload, dict) else {}
        return {}

    def add_placeholder_account(self) -> None:
        next_index = len(self.plan.accounts) + 1
        account = TikTokAccountConfig(
            account_id=f"page_{next_index:02d}",
            page_name=f"Page {next_index:02d}",
            page_id=f"{next_index:012d}",
            status=AccountStatus.READY,
            daily_post_limit=5,
            min_gap_minutes=15,
        )
        self.plan.accounts.append(account)
        self.append_log(f"Added page {account.account_id}.")
        self.refresh_accounts()

    # ----- selection helpers ---------------------------------------------

    def selected_item_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.item_table.rowCount()):
            check_item = self.item_table.item(row, 0)
            id_item = self.item_table.item(row, 3)
            if not id_item:
                continue
            checked = check_item is not None and check_item.checkState() == Qt.CheckState.Checked
            selected = self.item_table.selectionModel().isRowSelected(row, self.item_table.rootIndex())
            if checked or selected:
                ids.append(str(id_item.data(Qt.ItemDataRole.UserRole) or ""))
        return [item_id for item_id in ids if item_id]

    def check_all_items(self, checked: bool) -> None:
        for row in range(self.item_table.rowCount()):
            item = self.item_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def assign_selected_to_current_account(self) -> int:
        selected_accounts = self._selected_account_ids_for_fanout()
        if len(selected_accounts) > 1:
            ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
            changed = self.plan.fanout_videos_to_accounts(ids, selected_accounts)
            self.append_log(
                f"Fan-out {changed} TikTok mapping(s) for {len(selected_accounts)} account(s)."
            )
            self.refresh_items()
            return changed
        account_id = str(self.detail_account_combo.currentData() or "")
        if not account_id and self.plan.accounts:
            ready = [account for account in self.plan.accounts if account.is_ready]
            account_id = ready[0].account_id if ready else ""
        if not account_id:
            self.append_error("No Ready page selected.")
            return 0
        return self.assign_selected_to_account(account_id)

    def assign_selected_to_account(self, account_id: str) -> int:
        ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
        changed = self.plan.assign_account(ids, account_id)
        self.append_log(f"Assigned {changed} post(s) to {account_id}.")
        self.refresh_items()
        return changed

    def bulk_assign_selected(self, mode: str, account_ids: Iterable[str]) -> int:
        ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
        changed = self.plan.assign_accounts(ids, list(account_ids), mode=mode, seed=42)
        self.append_log(f"Bulk assignment {mode}: {changed} post(s).")
        self.refresh_items()
        return changed

    def apply_kind_from_controls(self) -> int:
        return self.apply_kind_to_selected(self._default_kind())

    def apply_kind_to_selected(self, kind: VideoStatus) -> int:
        ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
        changed = self.plan.set_kind(ids, kind)
        self.append_log(f"Set type {kind.value} for {changed} post(s).")
        self.refresh_items()
        return changed

    # ----- schedule ------------------------------------------------------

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
        ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
        changed = self.plan.apply_schedule(ids, rule)
        self.append_log(f"Scheduled {changed} post(s) with mode {rule.mode}.")
        self.refresh_items()
        return changed

    def apply_templates_to_selected(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        changed = 0
        hashtag_template = self.hashtag_template_input.text().strip()
        for index, item in enumerate(self.plan.items, start=1):
            if item.item_id not in ids:
                continue
            item.message = self._render_message_template(item, index)
            item.hashtags = _split_hashtags(hashtag_template)
            changed += 1
        self.append_log(f"Applied templates to {changed} post(s).")
        self.refresh_items()
        return changed

    def save_detail_to_selected_item(self) -> None:
        item = self._current_item()
        if item is None:
            return
        account_id = str(self.detail_account_combo.currentData() or "")
        if account_id:
            item.assigned_account_id = account_id
        item.kind = VideoStatus(str(self.detail_kind_combo.currentData() or VideoStatus.POST.value))
        item.message = self.detail_message_edit.toPlainText().strip()
        item.hashtags = _split_hashtags(self.detail_hashtag_input.text())
        item.link = self.detail_link_input.text().strip()
        item.schedule_time = _qt_datetime(self.detail_schedule_edit)
        if item.assigned_account_id and item.schedule_time:
            item.status = VideoStatus.SCHEDULED
        elif item.assigned_account_id:
            item.status = VideoStatus.ASSIGNED
        else:
            item.status = VideoStatus.PENDING
        item.log.append(f"Metadata saved at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    # ----- queue control -------------------------------------------------

    def build_queue(self) -> list[UploadJob]:
        account_ids = self._selected_account_ids_for_fanout()
        if len(account_ids) > 1:
            item_ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
            changed = self.plan.fanout_videos_to_accounts(item_ids, account_ids)
            if changed:
                self.append_log(
                    f"Fan-out {len(item_ids)} item(s) to {len(account_ids)} TikTok account(s)."
                )
        jobs = self.plan.build_queue()
        for job in jobs:
            job.max_retry = self.max_retry_spin.value()
        self.append_log(f"Built queue with {len(jobs)} job(s).")
        self.refresh_items()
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

    def start_queue(self, *, publish: bool | None = None) -> Any:
        if len(self._selected_account_ids_for_fanout()) > 1 or not self.plan.jobs:
            self.build_queue()
        result = self.plan.dry_run()
        if not result.ok:
            self.append_error("Start blocked by preflight errors.")
            QMessageBox.warning(self, tr("tiktok_manager.preflight"), result.summary or tr("tiktok_manager.queue_has_errors"))
            return result

        items = self.plan.item_by_id
        accounts = self.plan.account_by_id
        for job in self.plan.jobs:
            item_key = str(getattr(job, "video_id", "") or getattr(job, "item_id", ""))
            item = items.get(item_key)
            account = accounts.get(job.account_id)
            if item is None or account is None:
                continue
            verify = verify_before_upload(job, item, account)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                item.status = VideoStatus.FAILED
                item.last_error = verify.message
                continue
            should_publish = publish if publish is not None else bool(account.access_token)
            if should_publish:
                self._publish_job(job, item, account)
                continue
            job.status = JobStatus.WAITING
            item.status = VideoStatus.WAITING
            item.log.append("Verified mapping and ready for upload worker.")
        if any(job.status is JobStatus.WAITING for job in self.plan.jobs):
            self.append_log("Queue started: runnable jobs verified and waiting for upload worker.")
        else:
            self.append_log("Queue finished processing.")
        self.refresh_items()
        return result

    def _publish_job(self, job: UploadJob, item: VideoItem, account: TikTokAccountConfig) -> None:
        from app.core.tiktok_publisher import TikTokPublishError, publish_job

        job.status = JobStatus.UPLOADING
        item.status = VideoStatus.UPLOADING
        item.progress = 10
        self.refresh_items()
        max_attempts = max(1, int(job.max_retry or 0) + 1)
        last_error = ""
        try:
            self._notify_telegram(f"TikTok upload started: {item.title or item.file_name or item.item_id}")
            for attempt in range(1, max_attempts + 1):
                job.attempt = attempt
                try:
                    outcome = publish_job(
                        job,
                        item,
                        account,
                        session=self._publish_session,
                        on_log=self.append_log,
                        on_progress=lambda value: self._set_item_progress(item, value),
                    )
                    break
                except TikTokPublishError as exc:
                    last_error = str(exc)
                    if attempt >= max_attempts:
                        raise
                    self.append_log(
                        f"TikTok publish retry {attempt + 1}/{max_attempts} for "
                        f"{item.file_name or item.item_id}: {exc}"
                    )
            else:  # pragma: no cover - loop always breaks or raises.
                raise TikTokPublishError(last_error or "TikTok publish failed.")
        except TikTokPublishError as exc:
            job.status = JobStatus.FAILED
            job.last_error = str(exc)
            item.status = VideoStatus.FAILED
            item.last_error = str(exc)
            item.log.append(f"Publish failed: {exc}")
            self.append_error(f"Publish failed for {item.file_name or item.item_id}: {exc}")
            self._notify_telegram(f"TikTok upload failed: {item.file_name or item.item_id}\n{exc}")
            return
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.last_error = str(exc)
            item.status = VideoStatus.FAILED
            item.last_error = str(exc)
            item.log.append(f"Publish error: {exc}")
            self.append_error(f"Publish error for {item.file_name or item.item_id}: {exc}")
            self._notify_telegram(f"TikTok upload error: {item.file_name or item.item_id}\n{exc}")
            return
        job.status = JobStatus.POSTED
        job.post_url = outcome.post_url
        job.posted_at = datetime.now()
        item.status = VideoStatus.POSTED
        item.progress = 100
        item.last_error = ""
        account.posted_today += 1
        account.last_post_at = job.posted_at
        item.log.append(f"Posted to {account.page_name}: {outcome.post_url or outcome.post_id}")
        self._update_imported_excel_row(item, outcome.post_id, job.schedule_time or job.posted_at)
        self.append_log(f"Posted {item.file_name or item.item_id} -> {outcome.post_url or outcome.post_id}")
        self._notify_telegram(
            f"TikTok upload posted: {item.title or item.file_name or item.item_id}\n"
            f"{outcome.post_url or outcome.post_id}"
        )

    def _set_item_progress(self, item: VideoItem, value: int) -> None:
        item.progress = max(0, min(100, int(value)))

    def _update_imported_excel_row(self, item: VideoItem, tiktok_id: str, scheduled_at: datetime | None) -> None:
        if not item.metadata.get("tiktok_excel_path"):
            return
        try:
            from app.core.tiktok_scheduler_importer import update_scheduler_workbook_row
        except Exception:
            return
        if update_scheduler_workbook_row(item, tiktok_id=tiktok_id, scheduled_at=scheduled_at):
            item.log.append("Updated source TikTok scheduler workbook row.")
            self.append_log(f"Updated Excel source row for {item.file_name or item.item_id}.")

    def _notify_telegram(self, message: str) -> None:
        if not getattr(self, "telegram_enabled_checkbox", None) or not self.telegram_enabled_checkbox.isChecked():
            return
        bot_token = self.telegram_bot_token_input.text().strip()
        chat_id = self.telegram_chat_id_input.text().strip()
        if not bot_token or not chat_id:
            return
        try:
            import requests

            response = requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                data={"chat_id": chat_id, "text": str(message or "")[:3900]},
                timeout=15,
            )
            if response.status_code >= 400:
                self.append_log(f"Telegram notification failed with HTTP {response.status_code}.")
        except Exception as exc:
            self.append_log(f"Telegram notification failed: {exc.__class__.__name__}")

    def pause_queue(self) -> None:
        self.append_log("Queue paused.")

    def stop_queue(self) -> None:
        for job in self.plan.jobs:
            if job.status not in {JobStatus.POSTED, JobStatus.FAILED}:
                job.status = JobStatus.CANCELLED
        for item in self.plan.items:
            if item.status not in {VideoStatus.POSTED, VideoStatus.FAILED}:
                item.status = VideoStatus.CANCELLED
        self.append_log("Queue stopped; pending rows marked Cancelled.")
        self.refresh_items()

    def preview_selected_item(self) -> None:
        item = self._current_item()
        if item is None:
            return
        self.preview_label.setText(item.file_name or tr("tiktok_manager.preview_text_post"))
        self.append_log(f"Preview requested: {item.file_path or item.message[:40]}")

    def open_item_context_menu(self, position) -> None:
        menu = self.build_item_context_menu()
        menu.exec(self.item_table.viewport().mapToGlobal(position))

    def build_item_context_menu(self) -> QMenu:
        """Construct the post-queue context menu (without executing it)."""
        menu = QMenu(self)
        has_selection = bool(self.selected_item_ids()) or bool(
            self.item_table.selectionModel().selectedRows()
        )
        assign_menu = menu.addMenu(tr("tiktok_manager.ctx_assign_page"))
        for account in self.plan.accounts:
            action = assign_menu.addAction(f"{account.account_id} - {account.status.value}")
            action.setEnabled(account.is_ready)
            action.triggered.connect(
                lambda _checked=False, account_id=account.account_id: self.assign_selected_to_account(account_id)
            )
        kind_menu = menu.addMenu(tr("tiktok_manager.ctx_set_type"))
        for kind in VideoStatus:
            kind_menu.addAction(
                kind.value, lambda kind=kind: self.apply_kind_to_selected(kind)
            )
        menu.addAction(tr("tiktok_manager.ctx_set_template"), self.apply_templates_to_selected)
        menu.addAction(tr("tiktok_manager.ctx_set_schedule"), self.apply_schedule_from_controls)
        menu.addAction(tr("tiktok_manager.ctx_post_now"), lambda: self.apply_schedule_to_selected(ScheduleRule.now()))
        duplicate_action = menu.addAction(
            tr("tiktok_manager.ctx_duplicate"),
            self.duplicate_selected_items,
        )
        duplicate_action.setEnabled(has_selection)
        menu.addAction(tr("tiktok_manager.ctx_preview"), self.preview_selected_item)
        menu.addAction(tr("tiktok_manager.ctx_reset_status"), self.reset_selected_status)
        return menu

    def duplicate_selected_items(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items[-1:]])
        if not ids:
            return 0
        new_items: list[VideoItem] = []
        for item in list(self.plan.items):
            if item.item_id not in ids:
                continue
            clone = _copy.deepcopy(item)
            clone.item_id = f"tt_{uuid.uuid4().hex[:12]}"
            clone.assigned_account_id = ""
            clone.status = VideoStatus.PENDING
            clone.progress = 0
            clone.last_error = ""
            clone.schedule_time = None
            clone.log = []
            clone.metadata = dict(item.metadata)
            new_items.append(clone)
        if not new_items:
            return 0
        self.plan.items.extend(new_items)
        self.append_log(f"Duplicated {len(new_items)} TikTok row(s).")
        self.refresh_items()
        return len(new_items)

    def reset_selected_status(self) -> None:
        ids = set(self.selected_item_ids())
        for item in self.plan.items:
            if item.item_id in ids:
                item.status = VideoStatus.PENDING
                item.progress = 0
                item.last_error = ""
        self.refresh_items()

    # ----- refresh -------------------------------------------------------

    def refresh_all(self) -> None:
        self.refresh_accounts()
        self.refresh_items()

    def refresh_accounts(self) -> None:
        self.detail_account_combo.blockSignals(True)
        self.detail_account_combo.clear()
        for account in self.plan.accounts:
            label = f"{account.account_id} - {account.status.value}"
            self.detail_account_combo.addItem(label, account.account_id)
        self.detail_account_combo.blockSignals(False)

        # Preserve checked + highlighted accounts across the rebuild.
        # Without this, refresh wipes the selection model so the next
        # context-menu action sees nothing selected and silently bails.
        prior_checked, prior_selected = self._snapshot_account_selection()

        self.account_table.setSortingEnabled(False)
        self.account_table.setRowCount(len(self.plan.accounts))
        rows_to_reselect: list[int] = []
        for row, account in enumerate(self.plan.accounts):
            aid = account.account_id
            self.account_table.setItem(row, 0, _check_item(aid in prior_checked))
            self.account_table.setItem(row, 1, _item(account.account_id))
            self.account_table.setItem(row, 2, _item(account.page_name))
            self.account_table.setItem(row, 3, _item(account.page_id))
            self.account_table.setItem(row, 4, _item(account.proxy))
            self.account_table.setItem(row, 5, _item("OK" if account.access_token else "Need token"))
            self.account_table.setItem(row, 6, _item(str(account.daily_post_limit or "Unlimited")))
            self.account_table.setItem(row, 7, _item(str(account.posted_today)))
            last_post = (
                account.last_post_at.isoformat(sep=" ", timespec="minutes") if account.last_post_at else "-"
            )
            self.account_table.setItem(row, 8, _item(last_post))
            self.account_table.setItem(row, 9, _item(account.status.value))
            self.account_table.setItem(row, 10, _item("..."))
            if aid in prior_selected:
                rows_to_reselect.append(row)
        self.account_table.setSortingEnabled(True)
        for row in rows_to_reselect:
            self.account_table.selectRow(row)

    def _snapshot_account_selection(self) -> tuple[set[str], set[str]]:
        """Return (checked_ids, highlighted_ids) for the account table."""
        checked: set[str] = set()
        highlighted: set[str] = set()
        for row in range(self.account_table.rowCount()):
            id_cell = self.account_table.item(row, 1)
            aid = id_cell.text() if id_cell is not None else ""
            if not aid:
                continue
            check_cell = self.account_table.item(row, 0)
            if check_cell is not None and check_cell.checkState() == Qt.CheckState.Checked:
                checked.add(aid)
        selection = self.account_table.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                cell = self.account_table.item(index.row(), 1)
                if cell is not None and cell.text():
                    highlighted.add(cell.text())
        return checked, highlighted

    def _selected_account_ids_for_fanout(self) -> list[str]:
        """Return checked/highlighted TikTok account ids in table order."""
        selected, highlighted = self._snapshot_account_selection()
        wanted = selected | highlighted
        if not wanted:
            return []
        ordered: list[str] = []
        seen: set[str] = set()
        for account in self.plan.accounts:
            if account.account_id in wanted and account.account_id not in seen:
                ordered.append(account.account_id)
                seen.add(account.account_id)
        return ordered

    def _snapshot_item_selection(self) -> tuple[set[str], set[str]]:
        """Return (checked_ids, highlighted_ids) for the item table."""
        checked: set[str] = set()
        highlighted: set[str] = set()
        for row in range(self.item_table.rowCount()):
            name_cell = self.item_table.item(row, 3)
            iid = str(name_cell.data(Qt.ItemDataRole.UserRole) or "") if name_cell else ""
            if not iid:
                continue
            check_cell = self.item_table.item(row, 0)
            if check_cell is not None and check_cell.checkState() == Qt.CheckState.Checked:
                checked.add(iid)
        selection = self.item_table.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                name_cell = self.item_table.item(index.row(), 3)
                if name_cell is not None:
                    iid = str(name_cell.data(Qt.ItemDataRole.UserRole) or "")
                    if iid:
                        highlighted.add(iid)
        return checked, highlighted

    def refresh_items(self) -> None:
        prior_checked, prior_selected = self._snapshot_item_selection()

        self.item_table.setSortingEnabled(False)
        self.item_table.setRowCount(len(self.plan.items))
        rows_to_reselect: list[int] = []
        for row, item in enumerate(self.plan.items):
            iid = item.item_id
            self.item_table.setItem(row, 0, _check_item(iid in prior_checked))
            self.item_table.setItem(row, 1, _item(str(row + 1)))
            self.item_table.setItem(row, 2, _item(item.kind.value))
            label = item.file_name or (item.message[:40] or "(empty post)")
            name_item = _item(label)
            name_item.setData(Qt.ItemDataRole.UserRole, item.item_id)
            name_item.setData(Qt.ItemDataRole.UserRole + 1, item.file_path)
            self.item_table.setItem(row, 3, name_item)
            self.item_table.setItem(row, 4, _item(_format_duration(item.duration)))
            self.item_table.setItem(row, 5, _item(_format_size(item.size_mb)))
            self.item_table.setItem(row, 6, _status_item(item.status))
            self.item_table.setItem(row, 7, _item(item.assigned_account_id or "-"))
            self.item_table.setItem(row, 8, _item(item.message))
            self.item_table.setItem(row, 9, _item(" ".join(f"#{tag}" for tag in item.hashtags)))
            schedule = (
                item.schedule_time.isoformat(sep=" ", timespec="minutes") if item.schedule_time else "-"
            )
            self.item_table.setItem(row, 10, _item(schedule))
            self.item_table.setItem(row, 11, _item(f"{item.progress}%"))
            self.item_table.setItem(row, 12, _item(item.last_error or "-"))
            self.item_table.setItem(row, 13, _item("..."))
            if iid in prior_selected:
                rows_to_reselect.append(row)
        self.item_table.setSortingEnabled(True)
        for row in rows_to_reselect:
            self.item_table.selectRow(row)
        self.apply_table_filters()
        self.refresh_summary()
        self.refresh_detail_panel()

    def apply_table_filters(self) -> None:
        query = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
        status = str(self.status_filter.currentData() or "") if hasattr(self, "status_filter") else ""
        kind = str(self.kind_filter.currentData() or "") if hasattr(self, "kind_filter") else ""
        for row in range(self.item_table.rowCount()):
            label_item = self.item_table.item(row, 3)
            status_item = self.item_table.item(row, 6)
            kind_item = self.item_table.item(row, 2)
            label = label_item.text().lower() if label_item else ""
            row_status = status_item.text() if status_item else ""
            row_kind = kind_item.text() if kind_item else ""
            visible = (
                (not query or query in label)
                and (not status or status == row_status)
                and (not kind or kind == row_kind)
            )
            self.item_table.setRowHidden(row, not visible)

    def refresh_summary(self) -> None:
        total = len(self.plan.items)
        assigned = sum(1 for item in self.plan.items if item.assigned_account_id)
        scheduled = sum(1 for item in self.plan.items if item.schedule_time)
        posted = sum(1 for item in self.plan.items if item.status is VideoStatus.POSTED)
        failed = sum(1 for item in self.plan.items if item.status is VideoStatus.FAILED or item.last_error)
        folder = self.current_folder or "-"
        self.current_folder_label.setText(tr("tiktok_manager.summary_folder", folder=folder))
        self.total_items_label.setText(tr("tiktok_manager.summary_total", count=total))
        self.assigned_count_label.setText(tr("tiktok_manager.summary_assigned", assigned=assigned, total=total))
        self.scheduled_count_label.setText(
            tr("tiktok_manager.summary_scheduled", count=scheduled, scheduled=scheduled, total=total)
        )
        self.posted_count_label.setText(tr("tiktok_manager.summary_posted", count=posted))
        self.error_count_label.setText(tr("tiktok_manager.summary_error", count=failed))

    def refresh_detail_panel(self) -> None:
        item = self._current_item()
        if item is None:
            self.detail_file_label.setText(tr("tiktok_manager.detail_file_empty"))
            self.detail_message_edit.setPlainText("")
            self.detail_hashtag_input.setText("")
            self.detail_link_input.setText("")
            self.detail_status_label.setText(tr("tiktok_manager.detail_status_empty"))
            self.detail_item_log.setPlainText("")
            return
        self._last_selected_item_id = item.item_id
        self.detail_file_label.setText(tr("tiktok_manager.detail_file", name=item.file_name or tr("tiktok_manager.preview_text_post")))
        self.detail_message_edit.setPlainText(item.message)
        self.detail_hashtag_input.setText(" ".join(f"#{tag}" for tag in item.hashtags))
        self.detail_link_input.setText(item.link)
        if item.schedule_time:
            self.detail_schedule_edit.setDateTime(QDateTime(item.schedule_time))
        kind_index = self.detail_kind_combo.findData(item.kind.value)
        if kind_index >= 0:
            self.detail_kind_combo.setCurrentIndex(kind_index)
        account_index = self.detail_account_combo.findData(item.assigned_account_id)
        if account_index >= 0:
            self.detail_account_combo.setCurrentIndex(account_index)
        self.detail_status_label.setText(tr("tiktok_manager.detail_status", status=item.status.value))
        self.detail_item_log.setPlainText("\n".join(item.log[-20:]))

    def export_log_csv(self, path: str | Path | None = None) -> str:
        if path is None:
            selected, _filter = QFileDialog.getSaveFileName(
                self, tr("tiktok_manager.export_dialog_title"), "tiktok_upload_log.csv", "CSV (*.csv)"
            )
            if not selected:
                return ""
            path = selected
        output = Path(path)
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                ["item_id", "kind", "file_name", "account_id", "schedule_time", "status", "progress", "last_error"]
            )
            for item in self.plan.items:
                writer.writerow(
                    [
                        item.item_id,
                        item.kind.value,
                        item.file_name,
                        item.assigned_account_id,
                        item.schedule_time.isoformat() if item.schedule_time else "",
                        item.status.value,
                        item.progress,
                        item.last_error,
                    ]
                )
        self.append_log(f"Exported log: {output}")
        return str(output)

    def to_project_dict(self) -> dict[str, Any]:
        return {
            "project_name": "tiktok_upload_manager",
            "folder_path": self.current_folder,
            "accounts": [_serialize_account(account) for account in self.plan.accounts],
            "items": [_serialize_item(item) for item in self.plan.items],
            "queue": [_serialize_job(job) for job in self.plan.jobs],
            "settings": {
                "message_template": self.message_template_input.text(),
                "hashtag_template": self.hashtag_template_input.text(),
                "default_kind": str(self.default_kind_combo.currentData() or VideoStatus.POST.value),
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

    def _current_item(self) -> VideoItem | None:
        selected_rows = sorted({index.row() for index in self.item_table.selectionModel().selectedRows()})
        row = selected_rows[0] if selected_rows else 0 if self.item_table.rowCount() else -1
        if row < 0:
            return None
        id_item = self.item_table.item(row, 3)
        item_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "") if id_item else self._last_selected_item_id
        return self.plan.item_by_id.get(item_id)

    def _render_message_template(self, item: VideoItem, index: int) -> str:
        template = self.message_template_input.text() if hasattr(self, "message_template_input") else "{filename}"
        account = self.plan.account_by_id.get(item.assigned_account_id)
        stem = Path(item.file_name).stem if item.file_name else item.message
        return (
            template.replace("{filename}", stem)
            .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
            .replace("{page_name}", account.page_name if account else "")
            .replace("{index}", str(index))
        )


def _item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _check_item(checked: bool) -> QTableWidgetItem:
    item = QTableWidgetItem("")
    item.setFlags(
        item.flags()
        | Qt.ItemFlag.ItemIsUserCheckable
        | Qt.ItemFlag.ItemIsEnabled
        | Qt.ItemFlag.ItemIsSelectable
    )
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


def _split_hashtags(text: str) -> list[str]:
    values: list[str] = []
    for raw in str(text or "").replace(",", " ").split():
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


def _coerce_status(value: Any) -> AccountStatus:
    text = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    if text in {"ready", "connected", "ok"}:
        return AccountStatus.READY
    if text in {"disabled", "disable"}:
        return AccountStatus.DISABLED
    if text in {"cooling down", "cooldown"}:
        return AccountStatus.COOLING_DOWN
    if text in {"limited", "limit"}:
        return AccountStatus.LIMITED
    if text in {"error", "api error"}:
        return AccountStatus.ERROR
    return AccountStatus.NEED_LOGIN


def _coerce_account(raw: Any) -> TikTokAccountConfig:
    if isinstance(raw, TikTokAccountConfig):
        return raw
    if isinstance(raw, dict):
        status = _coerce_status(raw.get("status"))
        metadata = raw.get("metadata") or {}
        account_id = str(
            raw.get("id") or raw.get("account_id") or raw.get("page_id") or raw.get("page_name") or ""
        )
        return TikTokAccountConfig(
            account_id=account_id,
            page_name=str(raw.get("display_name") or raw.get("page_name") or raw.get("account_id") or account_id),
            page_id=str(metadata.get("page_id") or raw.get("page_id") or ""),
            access_token=str(metadata.get("page_access_token") or raw.get("access_token") or ""),
            graph_version=str(metadata.get("graph_version") or raw.get("graph_version") or "v20.0"),
            proxy=str(metadata.get("proxy") or raw.get("proxy") or ""),
            status=status,
            daily_post_limit=int(metadata.get("daily_post_limit") or raw.get("daily_post_limit") or 5),
            min_gap_minutes=int(metadata.get("min_gap_minutes") or raw.get("min_gap_minutes") or 15),
            posted_today=int(metadata.get("posted_today") or raw.get("posted_today") or 0),
        )
    metadata = getattr(raw, "metadata", {}) or {}
    public_id = getattr(raw, "public_id", "") or getattr(raw, "account_id", "") or getattr(raw, "page_id", "")
    account_id = str(getattr(raw, "id", "") or public_id)
    return TikTokAccountConfig(
        account_id=account_id,
        page_name=str(getattr(raw, "display_name", "") or public_id or account_id),
        page_id=str(metadata.get("page_id") or getattr(raw, "page_id", "") or getattr(raw, "account_id", "") or ""),
        access_token=str(metadata.get("page_access_token") or metadata.get("access_token") or ""),
        graph_version=str(metadata.get("graph_version") or "v20.0"),
        proxy=str(metadata.get("proxy") or ""),
        status=_coerce_status(getattr(raw, "status", "")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 5),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 15),
        posted_today=int(metadata.get("posted_today") or 0),
    )


def _serialize_account(account: TikTokAccountConfig) -> dict[str, Any]:
    payload = asdict(account)
    payload["status"] = account.status.value
    payload["last_post_at"] = account.last_post_at.isoformat() if account.last_post_at else None
    payload["access_token"] = ""
    return payload


def _serialize_item(item: VideoItem) -> dict[str, Any]:
    payload = asdict(item)
    payload["kind"] = item.kind.value
    payload["status"] = item.status.value
    payload["schedule_time"] = item.schedule_time.isoformat() if item.schedule_time else None
    return payload


def _serialize_job(job: UploadJob) -> dict[str, Any]:
    payload = asdict(job)
    payload["kind"] = job.kind.value
    payload["status"] = job.status.value
    payload["schedule_time"] = job.schedule_time.isoformat() if job.schedule_time else None
    payload["posted_at"] = job.posted_at.isoformat() if job.posted_at else None
    return payload


