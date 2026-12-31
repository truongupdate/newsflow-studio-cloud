"""TikTok-only account, upload, schedule, queue, and history page."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDate, QDateTime, QPoint, Qt, QTime, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import TikTokUploadStatus
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.tiktok_auth import TikTokAuthService, TikTokSession
from app_newsflow_legacy.services.tiktok_service import (
    DEFAULT_GPM_API_URL,
    TIKTOK_BROWSER_MODE_CHROME,
    TIKTOK_BROWSER_MODE_GPM,
    TikTokUploaderClient,
)
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_or_selected_table_rows,
    install_table_checkboxes,
    set_table_checkboxes,
)

logger = get_logger("app.ui.pages.tiktok_manager")

_GROUP_FILTER_ALL = "__all__"
_GROUP_FILTER_UNGROUPED = "__ungrouped__"


class _SortAwareTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts numeric cells by value instead of text."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        left = self.data(Qt.ItemDataRole.UserRole)
        right = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(left, int) and isinstance(right, int):
            return left < right
        return self.text().casefold() < other.text().casefold()


class TikTokManagerPage(BasePage):
    """TikTok-only management page backed by the app TikTok services."""

    status_message = Signal(str)
    error_message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._account_repo: Any | None = None
        self._scheduled_repo: Any | None = None
        self._queue_repo: Any | None = None
        self._history_repo: Any | None = None
        self._auth_service: TikTokAuthService | None = None
        self._queue_service: Any | None = None
        self._scheduler_service: Any | None = None
        self._video_repo: Any | None = None
        self._runner: Any | None = None
        self._account_rows: list[Any] = []
        self._video_rows: list[Any] = []
        self._upload_video_paths: list[str] = []
        self._catalog_video_metadata: dict[str, dict[str, Any]] = {}
        self._upload_manager_video_metadata: dict[str, dict[str, str]] = {}
        self._upload_manager_checked_paths: set[str] = set()
        self._upload_manager_last_undo: dict[str, Any] | None = None
        self._upload_manager_clipboard: dict[str, Any] = {}
        self._upload_manager_presets: dict[str, dict[str, str]] = {}
        self._upload_manager_video_logs: dict[str, list[str]] = {}
        self._upload_manager_detail_loading = False
        self._upload_manager_detail_dirty = False
        self._upload_manager_detail_path = ""
        self._upload_manager_detail_reselecting = False
        self._scheduled_rows: list[Any] = []
        self._queue_rows: list[Any] = []
        self._history_rows: list[Any] = []
        self._manual_account_groups: set[str] = set()
        self._workers: list[Any] = []
        self._actions_enabled = False
        self._queue_paused = False
        self._scheduled_page = 0
        self._queue_page = 0
        self._history_page = 0
        self._gpm_connection_test_running = False
        self._build_ui()

    def _build_ui(self) -> None:
        self._heading = QLabel("TikTok Manager")
        font = self._heading.font()
        font.setPointSize(font.pointSize() + 4)
        font.setBold(True)
        self._heading.setFont(font)
        self.content_layout.insertWidget(0, self._heading)

        self.tabs = QTabWidget()
        self.content_layout.insertWidget(1, self.tabs, 1)
        self._build_accounts_tab()
        self._build_upload_manager_tab()
        self._build_history_tab()
        self._set_actions_enabled(False)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update visible labels for the active language."""
        self._heading.setText(tr("tiktok_manager.title"))
        self.username_edit.setPlaceholderText(tr("tiktok_manager.username_placeholder"))
        self.sessionid_edit.setPlaceholderText(tr("tiktok_manager.sessionid_placeholder"))
        self.proxy_edit.setPlaceholderText(tr("tiktok_manager.proxy_placeholder"))
        self.cookies_path_edit.setPlaceholderText(tr("tiktok_manager.cookies_placeholder"))
        self.video_path_edit.setPlaceholderText(tr("tiktok_manager.video_placeholder"))
        self.hashtags_edit.setPlaceholderText(tr("tiktok_manager.hashtags_placeholder"))
        self.mentions_edit.setPlaceholderText(tr("tiktok_manager.mentions_placeholder"))
        self.scheduled_search_edit.setPlaceholderText(tr("tiktok_manager.search_scheduled"))
        self.queue_search_edit.setPlaceholderText(tr("tiktok_manager.search_queue"))
        self.history_search_edit.setPlaceholderText(tr("tiktok_manager.search_history"))

        self.browse_cookies_button.setText(tr("tiktok_manager.browse"))
        self.browse_video_button.setText(tr("tiktok_manager.browse"))
        self.select_all_accounts_button.setText(tr("tiktok_manager.select_all"))
        self.clear_accounts_button.setText(tr("tiktok_manager.clear_selection"))
        self.select_all_saved_accounts_button.setText(tr("tiktok_manager.select_all"))
        self.clear_saved_accounts_button.setText(tr("tiktok_manager.clear_selection"))
        self.select_videos_button.setText(tr("tiktok_manager.select_videos"))
        self.select_video_folder_button.setText(tr("tiktok_manager.select_folder"))
        self.select_all_upload_videos_button.setText(tr("tiktok_manager.select_all"))
        self.clear_upload_videos_selection_button.setText(tr("tiktok_manager.clear_selection"))
        self.remove_video_button.setText(tr("tiktok_manager.remove_selected"))
        self.clear_videos_button.setText(tr("tiktok_manager.clear_selection"))
        self.import_catalog_files_button.setText(tr("tiktok_manager.import_files"))
        self.import_catalog_folder_button.setText(tr("tiktok_manager.import_folder"))
        self.add_catalog_to_upload_button.setText(tr("tiktok_manager.add_to_upload"))
        self.select_all_catalog_videos_button.setText(tr("tiktok_manager.select_all"))
        self.clear_catalog_videos_selection_button.setText(tr("tiktok_manager.clear_selection"))
        self.remove_catalog_videos_button.setText(tr("tiktok_manager.remove_selected"))
        self.bulk_video_metadata_button.setText(tr("tiktok_manager.apply_metadata"))
        self.video_caption_edit.setPlaceholderText(tr("tiktok_manager.caption"))
        self.video_hashtags_edit.setPlaceholderText(tr("tiktok_manager.hashtags"))
        self.video_mentions_edit.setPlaceholderText(tr("tiktok_manager.mentions"))
        self.video_groups_edit.setPlaceholderText(tr("tiktok_manager.assigned_groups"))
        self.add_group_button.setText(tr("tiktok_manager.add_group"))
        self.add_group_filter_button.setText(tr("tiktok_manager.add_group"))
        self.new_account_button.setText(tr("tiktok_manager.new_account"))
        self.import_accounts_button.setText(tr("tiktok_manager.import_accounts"))
        self.save_account_button.setText(tr("tiktok_manager.save_account"))
        self.update_account_button.setText(tr("tiktok_manager.update_selected"))
        self.delete_account_button.setText(tr("tiktok_manager.delete_selected"))
        self.check_account_button.setText(tr("tiktok_manager.check_session"))
        self.toggle_account_button.setText(tr("tiktok_manager.toggle_enabled"))
        self.open_profile_button.setText(tr("tiktok_manager.open_profile"))
        self.refresh_accounts_button.setText(tr("common.refresh"))
        self.comments_enabled.setText(tr("tiktok_manager.allow_comments"))
        self.duet_enabled.setText(tr("tiktok_manager.allow_duet"))
        self.stitch_enabled.setText(tr("tiktok_manager.allow_stitch"))
        self.delete_after_success.setText(tr("tiktok_manager.delete_after_success"))
        self.prevent_duplicates.setText(tr("tiktok_manager.prevent_duplicates"))
        self.dry_run_checkbox.setText(tr("tiktok_manager.dry_run"))
        self.enqueue_button.setText(tr("tiktok_manager.add_to_queue"))
        self.upload_now_button.setText(tr("tiktok_manager.upload_now"))
        self.schedule_button.setText(tr("tiktok_manager.schedule"))
        self.cancel_schedule_button.setText(tr("tiktok_manager.cancel_selected"))
        self.select_all_scheduled_button.setText(tr("tiktok_manager.select_all"))
        self.clear_scheduled_selection_button.setText(tr("tiktok_manager.clear_selection"))
        self.refresh_scheduled_button.setText(tr("common.refresh"))
        self.process_due_button.setText(tr("tiktok_manager.enqueue_due"))
        self.process_next_button.setText(tr("tiktok_manager.process_next"))
        self.process_all_button.setText(tr("tiktok_manager.process_all"))
        self.pause_queue_button.setText(tr("tiktok_manager.pause_queue"))
        self.resume_queue_button.setText(tr("tiktok_manager.resume_queue"))
        self.retry_queue_button.setText(tr("tiktok_manager.retry_selected"))
        self.cancel_queue_button.setText(tr("tiktok_manager.cancel_selected"))
        self.select_all_queue_button.setText(tr("tiktok_manager.select_all"))
        self.clear_queue_selection_button.setText(tr("tiktok_manager.clear_selection"))
        self.refresh_queue_button.setText(tr("common.refresh"))
        self.refresh_history_button.setText(tr("common.refresh"))
        for kind in ("scheduled", "queue", "history"):
            getattr(self, f"{kind}_prev_button").setText(tr("tiktok_manager.prev_page"))
            getattr(self, f"{kind}_next_button").setText(tr("tiktok_manager.next_page"))
        self._populate_upload_status_filter(self.queue_status_filter)
        self._populate_upload_status_filter(self.history_status_filter)
        self._username_label.setText(tr("tiktok_manager.username"))
        self._display_name_label.setText(tr("tiktok_manager.display_name"))
        self._group_label.setText(tr("tiktok_manager.group"))
        self._profile_key_label.setText(tr("tiktok_manager.profile"))
        self._daily_limit_label.setText(tr("tiktok_manager.daily_limit"))
        self.profile_key_edit.setPlaceholderText(tr("tiktok_manager.profile_placeholder"))
        self._group_filter_label.setText(tr("tiktok_manager.group_filter"))
        self._proxy_label.setText(tr("tiktok_manager.proxy"))
        self._sessionid_label.setText(tr("tiktok_manager.session_id"))
        self._cookies_label.setText(tr("tiktok_manager.cookies"))
        self._account_label.setText(tr("tiktok_manager.account"))
        self._video_label.setText(tr("tiktok_manager.video"))
        self._caption_label.setText(tr("tiktok_manager.caption"))
        self._hashtags_label.setText(tr("tiktok_manager.hashtags"))
        self._mentions_label.setText(tr("tiktok_manager.mentions"))
        self._options_label.setText(tr("tiktok_manager.options"))
        self._time_label.setText(tr("tiktok_manager.time"))
        self._upload_group_label.setText(tr("tiktok_manager.group_filter"))
        self._distribution_label.setText(tr("tiktok_manager.distribution_mode"))
        self._max_retries_label.setText(tr("tiktok_manager.max_retries"))
        self._schedule_delay_label.setText(tr("tiktok_manager.schedule_delay"))
        self._schedule_min_account_delay_label.setText(tr("tiktok_manager.min_account_delay"))

        for index, key in enumerate(("tab_accounts", "tab_upload_manager", "tab_history")):
            self.tabs.setTabText(index, tr(f"tiktok_manager.{key}"))
        for key, label in getattr(self, "_upload_manager_section_labels", {}).items():
            label.setText(tr(f"tiktok_manager.{key}"))
        self._retranslate_upload_manager_overview()
        self._retranslate_upload_manager_table_panel()
        self._retranslate_upload_manager_detail_panel()

        self.accounts_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_use"),
                tr("tiktok_manager.col_id"),
                tr("tiktok_manager.col_username"),
                tr("tiktok_manager.col_name"),
                tr("tiktok_manager.col_group"),
                tr("tiktok_manager.col_login"),
                tr("tiktok_manager.col_session"),
                tr("tiktok_manager.col_last_post"),
                tr("tiktok_manager.col_total_posts"),
                tr("tiktok_manager.col_posts_today"),
                tr("tiktok_manager.col_daily_limit"),
                tr("tiktok_manager.col_active"),
                tr("tiktok_manager.col_profile"),
                tr("tiktok_manager.col_proxy"),
                tr("tiktok_manager.col_last_error"),
            ]
        )
        if hasattr(self, "videos_table"):
            self.videos_table.setHorizontalHeaderLabels(
                [
                    tr("tiktok_manager.col_use"),
                    tr("tiktok_manager.col_id"),
                    tr("tiktok_manager.col_file"),
                    tr("tiktok_manager.col_path"),
                    tr("tiktok_manager.col_status"),
                    tr("tiktok_manager.col_group"),
                    tr("tiktok_manager.col_caption"),
                    tr("tiktok_manager.col_hashtags"),
                    tr("tiktok_manager.col_hash"),
                    tr("tiktok_manager.col_size"),
                    tr("tiktok_manager.col_last_error"),
                ]
            )
        self.upload_accounts_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_use"),
                tr("tiktok_manager.col_id"),
                tr("tiktok_manager.col_username"),
                tr("tiktok_manager.col_group"),
                tr("tiktok_manager.col_active"),
            ]
        )
        self.selected_videos_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_use"),
                tr("tiktok_manager.col_file"),
                tr("tiktok_manager.col_path"),
                tr("tiktok_manager.col_size"),
                tr("tiktok_manager.col_account_ids"),
                tr("tiktok_manager.col_caption"),
                tr("tiktok_manager.col_hashtags"),
                tr("tiktok_manager.col_mentions"),
            ]
        )
        self.scheduled_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_id"),
                tr("tiktok_manager.col_account"),
                tr("tiktok_manager.col_video"),
                tr("tiktok_manager.col_caption"),
                tr("tiktok_manager.col_time"),
                tr("tiktok_manager.col_status"),
                tr("tiktok_manager.col_group"),
                tr("tiktok_manager.col_hash"),
                tr("tiktok_manager.col_delete"),
                tr("tiktok_manager.max_retries"),
                tr("tiktok_manager.col_error"),
            ]
        )
        self.queue_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_id"),
                tr("tiktok_manager.col_account"),
                tr("tiktok_manager.col_video"),
                tr("tiktok_manager.col_caption"),
                tr("tiktok_manager.col_status"),
                tr("tiktok_manager.col_retries"),
                tr("tiktok_manager.col_scheduled"),
                tr("tiktok_manager.col_batch"),
                tr("tiktok_manager.col_group"),
                tr("tiktok_manager.col_hash"),
                tr("tiktok_manager.col_post_action"),
                tr("tiktok_manager.col_started"),
                tr("tiktok_manager.col_finished"),
                tr("tiktok_manager.col_post_url"),
                tr("tiktok_manager.col_error"),
            ]
        )
        self.history_table.setHorizontalHeaderLabels(
            [
                tr("tiktok_manager.col_time"),
                tr("tiktok_manager.col_account"),
                tr("tiktok_manager.col_video"),
                tr("tiktok_manager.col_caption"),
                tr("tiktok_manager.col_status"),
                tr("tiktok_manager.col_post_url"),
                tr("tiktok_manager.col_group"),
                tr("tiktok_manager.col_hash"),
            ]
        )
        self._sync_account_group_controls()

    @staticmethod
    def _configure_table(table: QTableWidget) -> None:
        """Make TikTok tables fill their container with evenly sized columns."""
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)

    @staticmethod
    def _configure_upload_manager_table(table: QTableWidget) -> None:
        """Tune the dense upload queue table so headers stay readable."""
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setWordWrap(False)
        widths = {
            0: 52,
            1: 64,
            2: 220,
            3: 88,
            4: 92,
            5: 112,
            6: 142,
            7: 136,
            8: 180,
            9: 136,
            10: 112,
            11: 82,
            12: 70,
            13: 156,
            14: 82,
            15: 80,
        }
        for column, width in widths.items():
            table.setColumnWidth(column, width)

    def _build_upload_pagination_controls(self, kind: str) -> QHBoxLayout:
        row = QHBoxLayout()
        prev_button = QPushButton("Prev")
        next_button = QPushButton("Next")
        page_label = QLabel("Page 1/1")
        page_size_spin = QSpinBox()
        page_size_spin.setRange(5, 200)
        page_size_spin.setSingleStep(5)
        page_size_spin.setValue(25)
        prev_button.clicked.connect(
            lambda _checked=False, name=kind: self._change_upload_page(name, -1)
        )
        next_button.clicked.connect(
            lambda _checked=False, name=kind: self._change_upload_page(name, 1)
        )
        page_size_spin.valueChanged.connect(lambda _value, name=kind: self._reset_upload_page(name))
        setattr(self, f"{kind}_prev_button", prev_button)
        setattr(self, f"{kind}_next_button", next_button)
        setattr(self, f"{kind}_page_label", page_label)
        setattr(self, f"{kind}_page_size_spin", page_size_spin)
        row.addStretch(1)
        row.addWidget(page_label)
        row.addWidget(page_size_spin)
        row.addWidget(prev_button)
        row.addWidget(next_button)
        return row

    @staticmethod
    def _populate_upload_status_filter(combo: QComboBox) -> None:
        current = combo.currentData()
        blocked = combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("tiktok_manager.all_statuses"), "")
        for status in TikTokUploadStatus:
            combo.addItem(status.label, status.value)
        for index, status in enumerate(TikTokUploadStatus, start=1):
            combo.setItemText(index, tr(f'tiktok_manager.status_{status.value}'))
        if current is not None:
            for index in range(combo.count()):
                if combo.itemData(index) == current:
                    combo.setCurrentIndex(index)
                    break
        combo.blockSignals(blocked)

    def _build_accounts_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        card = QFrame()
        card.setObjectName("Card")
        form = QFormLayout(card)
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("@username")
        self.display_name_edit = QLineEdit()
        self.account_group_combo = QComboBox()
        self.account_group_combo.setEditable(True)
        self.sessionid_edit = QLineEdit()
        self.sessionid_edit.setPlaceholderText("optional fallback sessionid")
        self.sessionid_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("http://host:port or socks5://host:port")
        self.profile_key_edit = QLineEdit()
        self.profile_key_edit.setPlaceholderText("Chrome/Firefox/GoLogin profile")
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 500)
        self.daily_limit_spin.setValue(0)
        self.cookies_path_edit = QLineEdit()
        self.cookies_path_edit.setPlaceholderText("cookies.json or cookies.txt")
        cookies_row = QHBoxLayout()
        cookies_row.addWidget(self.cookies_path_edit, 1)
        self.browse_cookies_button = QPushButton("Browse")
        self.browse_cookies_button.clicked.connect(self._browse_cookies)
        cookies_row.addWidget(self.browse_cookies_button)
        group_row = QHBoxLayout()
        group_row.addWidget(self.account_group_combo, 1)
        self.add_group_button = QPushButton("Add Group")
        self.add_group_button.clicked.connect(self.add_account_group)
        group_row.addWidget(self.add_group_button)
        self._username_label = QLabel()
        self._display_name_label = QLabel()
        self._group_label = QLabel()
        self._profile_key_label = QLabel("Profile")
        self._daily_limit_label = QLabel("Daily limit")
        self._proxy_label = QLabel()
        self._sessionid_label = QLabel()
        self._cookies_label = QLabel()
        form.addRow(self._username_label, self.username_edit)
        form.addRow(self._display_name_label, self.display_name_edit)
        form.addRow(self._group_label, group_row)
        form.addRow(self._profile_key_label, self.profile_key_edit)
        form.addRow(self._daily_limit_label, self.daily_limit_spin)
        form.addRow(self._proxy_label, self.proxy_edit)
        form.addRow(self._sessionid_label, self.sessionid_edit)
        form.addRow(self._cookies_label, cookies_row)
        layout.addWidget(card)

        row_primary = QHBoxLayout()
        self.new_account_button = QPushButton("New Account")
        self.new_account_button.clicked.connect(self.new_account)
        self.import_accounts_button = QPushButton("Import Accounts")
        self.import_accounts_button.clicked.connect(self.import_accounts)
        self.save_account_button = QPushButton("Save TikTok Account")
        self.save_account_button.setObjectName("Primary")
        self.save_account_button.clicked.connect(self.save_account)
        self.update_account_button = QPushButton("Update Selected")
        self.update_account_button.clicked.connect(self.update_selected_account)
        self.delete_account_button = QPushButton("Delete Selected")
        self.delete_account_button.clicked.connect(self.delete_selected_account)
        self.check_account_button = QPushButton("Check Session")
        self.check_account_button.clicked.connect(self.check_selected_account)
        self.toggle_account_button = QPushButton("Enable/Disable")
        self.toggle_account_button.clicked.connect(self.toggle_selected_accounts)
        self.open_profile_button = QPushButton("Open Profile")
        self.open_profile_button.clicked.connect(self.open_selected_profile)
        self.refresh_accounts_button = QPushButton("Refresh")
        self.refresh_accounts_button.clicked.connect(self.refresh_accounts)
        self.cookie_guide_button = QPushButton("Hướng dẫn lấy cookie TikTok")
        self.cookie_guide_button.clicked.connect(self.show_cookie_guide)
        row_primary.addWidget(self.new_account_button)
        row_primary.addWidget(self.import_accounts_button)
        row_primary.addWidget(self.save_account_button)
        row_primary.addWidget(self.update_account_button)
        row_primary.addStretch(1)

        row_secondary = QHBoxLayout()
        row_secondary.addWidget(self.delete_account_button)
        row_secondary.addWidget(self.check_account_button)
        row_secondary.addWidget(self.toggle_account_button)
        row_secondary.addWidget(self.open_profile_button)
        row_secondary.addWidget(self.refresh_accounts_button)
        row_secondary.addWidget(self.cookie_guide_button)
        row_secondary.addStretch(1)

        layout.addLayout(row_primary)
        layout.addLayout(row_secondary)

        filter_row = QHBoxLayout()
        self._group_filter_label = QLabel("Group")
        self.account_group_filter = QComboBox()
        self.account_group_filter.currentIndexChanged.connect(
            lambda _index: self._render_account_rows()
        )
        self.add_group_filter_button = QPushButton("Add Group")
        self.add_group_filter_button.clicked.connect(self.add_account_group)
        self.rename_group_button = QPushButton("Rename Group")
        self.rename_group_button.clicked.connect(self.rename_current_group)
        self.delete_group_button = QPushButton("Delete Group")
        self.delete_group_button.clicked.connect(self.delete_current_group)
        self.select_all_saved_accounts_button = QPushButton("Select All")
        self.select_all_saved_accounts_button.clicked.connect(
            lambda: self._set_saved_accounts_checked(True)
        )
        self.clear_saved_accounts_button = QPushButton("Clear")
        self.clear_saved_accounts_button.clicked.connect(
            lambda: self._set_saved_accounts_checked(False)
        )
        filter_row.addWidget(self._group_filter_label)
        filter_row.addWidget(self.account_group_filter, 1)
        filter_row.addWidget(self.add_group_filter_button)
        filter_row.addWidget(self.rename_group_button)
        filter_row.addWidget(self.delete_group_button)
        filter_row.addWidget(self.select_all_saved_accounts_button)
        filter_row.addWidget(self.clear_saved_accounts_button)
        filter_row.addStretch(4)
        layout.addLayout(filter_row)

        self.accounts_table = QTableWidget(0, 15)
        self.accounts_table.setHorizontalHeaderLabels(
            [
                "Use",
                "ID",
                "Username",
                "Name",
                "Group",
                "Login",
                "Session",
                "Last Post",
                "Total Posts",
                "Posts Today",
                "Daily Limit",
                "Active",
                "Profile",
                "Proxy",
                "Last Error",
            ]
        )
        self._configure_table(self.accounts_table)
        self.accounts_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.accounts_table.customContextMenuRequested.connect(self._show_account_context_menu)
        self.accounts_table.itemSelectionChanged.connect(self._load_selected_account_into_form)
        layout.addWidget(self.accounts_table, 1)
        self.tabs.addTab(tab, "Accounts")

    def _build_upload_manager_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)

        self._upload_manager_section_labels: dict[str, QLabel] = {}
        self._upload_manager_sections: dict[str, QWidget] = {}
        for key, builder in (
            ("tab_upload", self._build_upload_tab),
            ("tab_videos", self._build_videos_tab),
            ("tab_schedule", self._build_schedule_tab),
            ("tab_queue", self._build_queue_tab),
        ):
            self._build_upload_manager_section(key, builder)

        body = QHBoxLayout()
        body.setSpacing(10)
        left_column = QVBoxLayout()
        left_column.setContentsMargins(0, 0, 0, 0)
        left_column.setSpacing(10)
        left_column.addWidget(self._build_upload_manager_overview())
        left_column.addWidget(self._build_upload_manager_table_panel(), 1)
        body.addLayout(left_column, 3)
        body.addWidget(self._build_upload_manager_detail_panel(), 2)
        layout.addLayout(body, 1)

        self.upload_manager_log_tabs = QTabWidget()
        self.upload_manager_log_tabs.setObjectName("uploadManagerLogTabs")
        self.upload_manager_log_tabs.setFixedHeight(120)
        self.upload_manager_log = self._build_upload_manager_log_view("uploadManagerSystemLog")
        self.upload_manager_job_log = self._build_upload_manager_log_view("uploadManagerJobLog")
        self.upload_manager_account_log = self._build_upload_manager_log_view("uploadManagerAccountLog")
        self.upload_manager_log_tabs.addTab(self.upload_manager_log, tr("tiktok_manager.log_system"))
        self.upload_manager_log_tabs.addTab(self.upload_manager_job_log, tr("tiktok_manager.log_job"))
        self.upload_manager_log_tabs.addTab(self.upload_manager_account_log, tr("tiktok_manager.log_account"))
        layout.addWidget(self.upload_manager_log_tabs)
        self._refresh_upload_manager_table()
        self.tabs.addTab(tab, "Upload Manager")

    def _build_upload_manager_log_view(self, object_name: str) -> QTextEdit:
        log = QTextEdit()
        log.setObjectName(object_name)
        log.setReadOnly(True)
        return log

    def _build_upload_manager_overview(self) -> QFrame:
        card = QFrame()
        card.setObjectName("TikTokUploadManagerOverview")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.upload_manager_title_label = QLabel(tr("tiktok_manager.tab_upload_manager"))
        self.upload_manager_title_label.setObjectName("SectionTitle")
        layout.addWidget(self.upload_manager_title_label)

        self.upload_manager_toolbar_rows = QVBoxLayout()
        self.upload_manager_toolbar_rows.setSpacing(8)
        action_row_import_bulk = QHBoxLayout()
        action_row_import_bulk.setSpacing(8)
        self._upload_manager_toolbar_group_labels: list[QLabel] = []
        self.upload_manager_select_videos_button = QPushButton()
        self.upload_manager_select_videos_button.clicked.connect(self._browse_videos)
        self.upload_manager_select_folder_button = QPushButton()
        self.upload_manager_select_folder_button.clicked.connect(self._browse_video_folder)
        self.upload_manager_reload_button = QPushButton()
        self.upload_manager_reload_button.clicked.connect(self.refresh_all)
        self.upload_manager_add_account_button = QPushButton()
        self.upload_manager_add_account_button.clicked.connect(self.new_account)
        self.upload_manager_set_account_button = QPushButton()
        self.upload_manager_set_account_button.clicked.connect(self._bulk_set_upload_manager_account)
        self.upload_manager_set_caption_button = QPushButton()
        self.upload_manager_set_caption_button.clicked.connect(self._bulk_set_upload_manager_caption)
        self.upload_manager_set_hashtags_button = QPushButton()
        self.upload_manager_set_hashtags_button.clicked.connect(self._bulk_set_upload_manager_hashtags)
        self.upload_manager_set_privacy_button = QPushButton()
        self.upload_manager_set_privacy_button.clicked.connect(self._bulk_set_upload_manager_privacy)
        self.upload_manager_import_files_button = QPushButton()
        self.upload_manager_import_files_button.clicked.connect(self._browse_catalog_videos)
        self.upload_manager_import_folder_button = QPushButton()
        self.upload_manager_import_folder_button.clicked.connect(self._browse_catalog_video_folder)
        # "Số luồng" spinner: caps how many TikTok upload jobs run in parallel
        # so picking 9 videos doesn't fan out 9 browsers at once. Stays editable
        # mid-run so the user can throttle on the fly.
        self.upload_manager_concurrency_label = QLabel()
        self.upload_manager_concurrency_label.setObjectName("ToolbarFieldLabel")
        self.upload_manager_concurrency_spin = QSpinBox()
        self.upload_manager_concurrency_spin.setObjectName("upload_manager_concurrency_spin")
        self.upload_manager_concurrency_spin.setRange(1, 20)
        self.upload_manager_concurrency_spin.setValue(2)
        self.upload_manager_concurrency_spin.setToolTip(
            "Số luồng đăng chạy song song. Job xong sẽ tự kéo job kế tiếp vào pool."
        )
        self.upload_manager_concurrency_spin.setMinimumWidth(64)
        self.upload_manager_start_button = QPushButton()
        self.upload_manager_start_button.clicked.connect(self.start_upload_one_click)
        self.upload_manager_pause_button = QPushButton()
        self.upload_manager_pause_button.clicked.connect(self.pause_queue)
        self.upload_manager_stop_button = QPushButton()
        self.upload_manager_stop_button.clicked.connect(self.stop_upload_run)
        # Track whether the bounded-pool driver is currently consuming the queue.
        self._upload_run_active: bool = False
        self._upload_run_stop_requested: bool = False
        self.upload_manager_export_log_button = QPushButton()
        self.upload_manager_export_log_button.clicked.connect(self.export_history_csv)
        self.upload_manager_refresh_button = QPushButton()
        self.upload_manager_refresh_button.clicked.connect(self.refresh_all)
        self._add_upload_manager_toolbar_group(
            action_row_import_bulk,
            "toolbar_group_import",
            (
                self.upload_manager_select_videos_button,
                self.upload_manager_select_folder_button,
                self.upload_manager_reload_button,
            ),
        )
        self._add_upload_manager_toolbar_group(
            action_row_import_bulk,
            "toolbar_group_bulk",
            (
                self.upload_manager_set_account_button,
                self.upload_manager_set_caption_button,
                self.upload_manager_set_hashtags_button,
                self.upload_manager_set_privacy_button,
            ),
        )
        self.upload_manager_bulk_toolbar_group = action_row_import_bulk.itemAt(
            action_row_import_bulk.count() - 1
        ).widget()
        if self.upload_manager_bulk_toolbar_group is not None:
            self.upload_manager_bulk_toolbar_group.hide()
        self._add_upload_manager_toolbar_group(
            action_row_import_bulk,
            "toolbar_group_run",
            (
                self.upload_manager_concurrency_label,
                self.upload_manager_concurrency_spin,
                self.upload_manager_start_button,
                self.upload_manager_pause_button,
                self.upload_manager_stop_button,
            ),
        )
        self._add_upload_manager_toolbar_group(
            action_row_import_bulk,
            "toolbar_group_export",
            (self.upload_manager_export_log_button,),
        )
        action_row_import_bulk.addStretch(1)
        self.upload_manager_toolbar_rows.addLayout(action_row_import_bulk)
        layout.addLayout(self.upload_manager_toolbar_rows)

        browser_row = QHBoxLayout()
        browser_row.setSpacing(8)
        self.upload_browser_mode_label = QLabel()
        self.upload_browser_mode_combo = QComboBox()
        self.upload_browser_mode_combo.addItem("Chrome", "chrome")
        self.upload_browser_mode_combo.addItem("CloakBrowser", "cloak")
        self.upload_browser_mode_combo.addItem("GPM", "gpm")
        
        # Default to CloakBrowser to match what the user likely wants if they have it
        idx = self.upload_browser_mode_combo.findData("cloak")
        if idx >= 0:
            self.upload_browser_mode_combo.setCurrentIndex(idx)
            
        self.upload_browser_mode_combo.currentIndexChanged.connect(self._apply_upload_browser_mode)
        self.test_gpm_connection_button = QPushButton()
        self.test_gpm_connection_button.setEnabled(False)
        self.test_gpm_connection_button.clicked.connect(self.test_gpm_connection)
        browser_row.addWidget(self.upload_browser_mode_label)
        browser_row.addWidget(self.upload_browser_mode_combo)
        browser_row.addWidget(self.test_gpm_connection_button)
        browser_row.addStretch(1)
        layout.addLayout(browser_row)

        stats = QHBoxLayout()
        stats.setSpacing(8)
        metadata_stats = QHBoxLayout()
        metadata_stats.setSpacing(8)
        self._upload_manager_summary_labels: dict[str, QLabel] = {}
        for key in ("accounts", "selected", "videos", "scheduled", "queue"):
            label = QLabel("")
            label.setObjectName("SummaryPill")
            self._upload_manager_summary_labels[key] = label
            stats.addWidget(label)
        stats.addStretch(1)
        for key in ('checked', 'metadata'):
            label = QLabel('')
            label.setObjectName('SummaryPill')
            label.setWordWrap(key == 'metadata')
            if key == 'metadata':
                label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._upload_manager_summary_labels[key] = label
            metadata_stats.addWidget(label, 1 if key == 'metadata' else 0)
        metadata_stats.addStretch(1)
        layout.addLayout(stats)
        layout.addLayout(metadata_stats)
        self._refresh_upload_manager_summary()
        return card

    def _add_upload_manager_toolbar_group(
        self,
        parent: QHBoxLayout,
        title_key: str,
        buttons: tuple[QWidget, ...],
    ) -> None:
        group = QFrame()
        group.setObjectName("UploadManagerToolbarGroup")
        group.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)
        label = QLabel(tr(f"tiktok_manager.{title_key}"))
        label.setObjectName("ToolbarGroupLabel")
        self._upload_manager_toolbar_group_labels.append(label)
        button_row = QHBoxLayout()
        button_row.setSpacing(4)
        for button in buttons:
            # Buttons get a generous min-width so the toolbar doesn't squash them;
            # other widgets (spin/label) keep their natural size.
            if isinstance(button, QPushButton):
                button.setMinimumWidth(max(button.minimumWidth(), 112))
                button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            button_row.addWidget(button)
        layout.addWidget(label)
        layout.addLayout(button_row)
        parent.addWidget(group)

    def _retranslate_upload_manager_overview(self) -> None:
        if not hasattr(self, "upload_manager_refresh_button"):
            return
        self.upload_manager_title_label.setText(tr("tiktok_manager.tab_upload_manager"))
        self.upload_manager_select_videos_button.setText(tr("tiktok_manager.select_videos"))
        self.upload_manager_select_folder_button.setText(tr("tiktok_manager.select_folder"))
        self.upload_manager_reload_button.setText(tr("common.reload"))
        self.upload_manager_add_account_button.setText(tr("tiktok_manager.new_account"))
        self.upload_manager_set_account_button.setText(tr("tiktok_manager.set_account"))
        self.upload_manager_set_caption_button.setText(tr("tiktok_manager.set_caption"))
        self.upload_manager_set_hashtags_button.setText(tr("tiktok_manager.set_hashtags"))
        self.upload_manager_set_privacy_button.setText(tr("tiktok_manager.set_privacy"))
        self.upload_manager_set_privacy_button.setMinimumWidth(136)
        self.upload_manager_import_files_button.setText(tr("tiktok_manager.import_files"))
        self.upload_manager_import_folder_button.setText(tr("tiktok_manager.import_folder"))
        self.upload_manager_start_button.setText(tr("tiktok_manager.start_upload_manager"))
        self.upload_manager_pause_button.setText(tr("tiktok_manager.pause_upload_manager"))
        self.upload_manager_stop_button.setText(tr("tiktok_manager.stop_upload_manager"))
        self.upload_manager_concurrency_label.setText("Số luồng:")
        self.upload_manager_export_log_button.setText(tr("tiktok_manager.export_log"))
        self.upload_manager_refresh_button.setText(tr("common.refresh"))
        self.upload_browser_mode_label.setText(tr("tiktok_manager.browser_mode"))
        self.upload_browser_mode_combo.setItemText(0, tr("tiktok_manager.browser_mode_chrome"))
        self.upload_browser_mode_combo.setItemText(1, "CloakBrowser (Anti-detect)")
        self.upload_browser_mode_combo.setItemText(2, tr("tiktok_manager.browser_mode_gpm"))
        self.test_gpm_connection_button.setText(tr('tiktok_manager.test_gpm_connection'))
        for key, label in zip(
            (
                "toolbar_group_import",
                "toolbar_group_bulk",
                "toolbar_group_run",
                "toolbar_group_export",
            ),
            self._upload_manager_toolbar_group_labels,
            strict=False,
        ):
            label.setText(tr(f"tiktok_manager.{key}"))
        if hasattr(self, "upload_manager_log_tabs"):
            self.upload_manager_log_tabs.setTabText(0, tr("tiktok_manager.log_system"))
            self.upload_manager_log_tabs.setTabText(1, tr("tiktok_manager.log_job"))
            self.upload_manager_log_tabs.setTabText(2, tr("tiktok_manager.log_account"))
        self._refresh_upload_manager_summary()

    def _current_upload_browser_mode(self) -> str:
        if not hasattr(self, 'upload_browser_mode_combo'):
            return TIKTOK_BROWSER_MODE_CHROME
        mode = str(self.upload_browser_mode_combo.currentData() or TIKTOK_BROWSER_MODE_CHROME)
        mode = mode.strip().lower()
        if mode == TIKTOK_BROWSER_MODE_GPM:
            return TIKTOK_BROWSER_MODE_GPM
        elif mode == "cloak":
            return "cloak"
        return TIKTOK_BROWSER_MODE_CHROME

    def _sync_gpm_connection_button(self) -> None:
        button = getattr(self, 'test_gpm_connection_button', None)
        if button is None:
            return
        button.setEnabled(
            self._actions_enabled
            and self._current_upload_browser_mode() == TIKTOK_BROWSER_MODE_GPM
            and not self._gpm_connection_test_running
        )

    def _apply_upload_browser_mode(self, *_args: Any) -> None:
        if not hasattr(self, "upload_browser_mode_combo"):
            return
        mode = self._current_upload_browser_mode()
        self._sync_gpm_connection_button()
        if self._queue_service is None:
            return
        setter = getattr(self._queue_service, "set_upload_browser_mode", None)
        if callable(setter):
            setter(mode, gpm_api_url=DEFAULT_GPM_API_URL)

    def test_gpm_connection(self) -> None:
        if self._current_upload_browser_mode() != TIKTOK_BROWSER_MODE_GPM:
            self._log_error(tr('tiktok_manager.gpm_connection_requires_gpm_mode'))
            return
        account = self._selected_gpm_test_account()
        if account is None:
            message = tr('tiktok_manager.gpm_connection_select_account')
            self._log_error(message)
            QMessageBox.warning(self, tr('tiktok_manager.test_gpm_connection'), message)
            return
        profile_id = str(getattr(account, 'profile_key', '') or '').strip()
        account_label = self._account_log_label(account)
        if not profile_id:
            message = tr('tiktok_manager.gpm_connection_missing_profile', account=account_label)
            self._log_error(message)
            QMessageBox.warning(self, tr('tiktok_manager.test_gpm_connection'), message)
            return

        self._gpm_connection_test_running = True
        self._sync_gpm_connection_button()
        self._log_info(
            tr(
                'tiktok_manager.gpm_connection_testing',
                account=account_label,
                profile=profile_id,
            )
        )

        async def run() -> dict[str, str]:
            address = TikTokUploaderClient._start_gpm_profile(DEFAULT_GPM_API_URL, profile_id)
            return {
                'account': account_label,
                'profile': profile_id,
                'address': address,
            }

        worker = self._spawn(run)

        def finish() -> None:
            self._gpm_connection_test_running = False
            self._sync_gpm_connection_button()

        def on_success(result: Any) -> None:
            address = str(result.get('address', '') if isinstance(result, dict) else result)
            message = tr(
                'tiktok_manager.gpm_connection_success',
                account=account_label,
                address=address,
            )
            self._log_info(message)
            QMessageBox.information(self, tr('tiktok_manager.test_gpm_connection'), message)

        def on_error(message: str) -> None:
            full_message = tr('tiktok_manager.gpm_connection_failed', message=message)
            self._log_error(full_message)
            QMessageBox.warning(self, tr('tiktok_manager.test_gpm_connection'), full_message)

        worker.finished_ok.connect(on_success)
        worker.error.connect(on_error)
        worker.finished.connect(finish)
        worker.start()

    def _selected_gpm_test_account(self) -> Any | None:
        if hasattr(self, 'upload_accounts_table'):
            account_ids = self._selected_upload_account_ids()
            if account_ids:
                return self._account_by_id(account_ids[0])
            row = self.upload_accounts_table.currentRow()
            if row >= 0:
                item = self.upload_accounts_table.item(row, 0)
                if item is not None:
                    try:
                        account = self._account_by_id(int(item.data(Qt.ItemDataRole.UserRole)))
                    except (TypeError, ValueError):
                        account = None
                    if account is not None:
                        return account
        return self._selected_account_row()

    def _dry_run_upload_manager(self) -> None:
        self.dry_run_checkbox.setChecked(True)
        self.process_next()

    def _refresh_upload_manager_summary(self) -> None:
        labels = getattr(self, "_upload_manager_summary_labels", None)
        if not labels:
            return
        accounts = len(self._account_rows)
        enabled_accounts = sum(1 for account in self._account_rows if bool(getattr(account, "is_enabled", True)))
        selected_accounts = len(self._selected_upload_account_ids()) if hasattr(self, "upload_accounts_table") else 0
        selected_videos = len(self._selected_upload_video_paths()) if hasattr(self, "selected_videos_table") else 0
        catalog_videos = len(self._video_rows)
        scheduled = len(self._scheduled_rows)
        queue = len(self._queue_rows)
        manager_rows = self._upload_manager_rows()
        checked_paths = [
            str(row.get('path') or '')
            for row in manager_rows
            if str(row.get('path') or '') in self._upload_manager_checked_paths
        ]
        table = getattr(self, 'upload_manager_table', None)
        visible_rows = table.rowCount() if table is not None else len(manager_rows)
        with_account = sum(
            1 for row in manager_rows if str(row.get('account') or '').strip() not in ('', '-')
        )
        with_caption = sum(1 for row in manager_rows if str(row.get('caption') or '').strip())
        with_hashtags = sum(1 for row in manager_rows if str(row.get('hashtags') or '').strip())
        with_schedule = sum(
            1 for row in manager_rows if str(row.get('schedule') or '').strip() not in ('', '-')
        )
        use_label = tr('tiktok_manager.col_use')
        account_label = tr('tiktok_manager.account')
        caption_label = tr('tiktok_manager.caption')
        hashtag_label = tr('tiktok_manager.hashtags')
        time_label = tr('tiktok_manager.time')
        if 'checked' in labels:
            labels['checked'].setText(f'{use_label}: {len(checked_paths)}/{visible_rows}')
        if 'metadata' in labels:
            labels['metadata'].setText(
                f'{account_label}: {with_account} | {caption_label}: {with_caption}\n'
                f'{hashtag_label}: {with_hashtags} | {time_label}: {with_schedule}'
            )
        labels["accounts"].setText(
            tr("tiktok_manager.summary_accounts", enabled=enabled_accounts, total=accounts)
        )
        labels["selected"].setText(
            tr(
                "tiktok_manager.summary_selected",
                accounts=selected_accounts,
                videos=selected_videos,
            )
        )
        labels["videos"].setText(tr("tiktok_manager.summary_videos", count=catalog_videos))
        labels["scheduled"].setText(tr("tiktok_manager.summary_scheduled", count=scheduled))
        labels["queue"].setText(tr("tiktok_manager.summary_queue", count=queue))

    def _build_upload_manager_table_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("TikTokUploadManagerTablePanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        filter_rows = QVBoxLayout()
        filter_rows.setSpacing(6)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        filter_actions_row = QHBoxLayout()
        filter_actions_row.setSpacing(6)
        self.upload_manager_search_edit = QLineEdit()
        self.upload_manager_search_edit.textChanged.connect(lambda _text: self._refresh_upload_manager_table())
        self.upload_manager_status_filter = QComboBox()
        self.upload_manager_status_filter.currentIndexChanged.connect(lambda _index: self._refresh_upload_manager_table())
        self.select_all_upload_manager_button = QPushButton("Select All")
        self.select_all_upload_manager_button.clicked.connect(
            lambda: self._set_upload_manager_rows_checked(True)
        )
        self.clear_upload_manager_selection_button = QPushButton("Clear")
        self.clear_upload_manager_selection_button.clicked.connect(
            lambda: self._set_upload_manager_rows_checked(False)
        )
        self.select_highlighted_upload_manager_button = QPushButton()
        self.select_highlighted_upload_manager_button.clicked.connect(
            lambda: self._set_highlighted_upload_manager_rows_checked(True)
        )
        self.clear_highlighted_upload_manager_button = QPushButton()
        self.clear_highlighted_upload_manager_button.clicked.connect(
            lambda: self._set_highlighted_upload_manager_rows_checked(False)
        )
        self.select_by_upload_manager_button = QPushButton()
        self.select_by_upload_manager_button.setMenu(self._build_upload_manager_select_by_menu())
        filter_row.addWidget(self.upload_manager_search_edit, 1)
        filter_row.addWidget(self.upload_manager_status_filter)
        filter_actions_row.addWidget(self.select_all_upload_manager_button)
        filter_actions_row.addWidget(self.clear_upload_manager_selection_button)
        filter_actions_row.addWidget(self.select_highlighted_upload_manager_button)
        filter_actions_row.addWidget(self.clear_highlighted_upload_manager_button)
        filter_actions_row.addWidget(self.select_by_upload_manager_button)
        filter_actions_row.addStretch(1)
        filter_rows.addLayout(filter_row)
        filter_rows.addLayout(filter_actions_row)
        layout.addLayout(filter_rows)

        self.upload_manager_table = QTableWidget(0, 16)
        self.upload_manager_table.setObjectName("uploadManagerTable")
        self._configure_table(self.upload_manager_table)
        self._configure_upload_manager_table(self.upload_manager_table)
        self.upload_manager_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.upload_manager_table.customContextMenuRequested.connect(
            self._show_upload_manager_context_menu
        )
        self.upload_manager_table.itemSelectionChanged.connect(self._on_upload_manager_row_selected)
        self.upload_manager_table.itemChanged.connect(self._on_upload_manager_item_changed)
        self._retranslate_upload_manager_table_panel()
        layout.addWidget(self.upload_manager_table, 1)
        return panel

    def _upload_manager_table_headers(self) -> list[str]:
        return [
            tr("tiktok_manager.col_use"),
            tr("tiktok_manager.col_thumbnail"),
            tr("tiktok_manager.col_file"),
            tr("tiktok_manager.col_duration"),
            tr("tiktok_manager.col_size"),
            tr("tiktok_manager.col_account"),
            tr("tiktok_manager.col_schedule_time"),
            tr("tiktok_manager.col_hashtags"),
            tr("tiktok_manager.col_caption"),
            tr("tiktok_manager.col_privacy"),
            tr("tiktok_manager.col_status"),
            tr("tiktok_manager.col_progress"),
            tr("tiktok_manager.col_attempt"),
            tr("tiktok_manager.col_last_error"),
            tr("tiktok_manager.col_action"),
            tr("tiktok_manager.col_path"),
        ]

    def _retranslate_upload_manager_table_panel(self) -> None:
        if not hasattr(self, "upload_manager_table"):
            return
        self.upload_manager_search_edit.setPlaceholderText(tr("tiktok_manager.search_video_job"))
        self.select_all_upload_manager_button.setText(tr("tiktok_manager.select_all"))
        self.clear_upload_manager_selection_button.setText(
            tr("tiktok_manager.clear_selection")
        )
        current_status = str(self.upload_manager_status_filter.currentData() or "")
        if hasattr(self, 'select_highlighted_upload_manager_button'):
            self.select_highlighted_upload_manager_button.setText(
                tr('content_studio.ctx_select_highlighted')
            )
            self.clear_highlighted_upload_manager_button.setText(
                tr('content_studio.ctx_unselect_highlighted')
            )
            self.select_by_upload_manager_button.setText(tr('content_studio.ctx_select_by'))
            self.select_by_upload_manager_button.setMenu(self._build_upload_manager_select_by_menu())
        self.upload_manager_status_filter.blockSignals(True)
        self.upload_manager_status_filter.clear()
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.all_statuses"), "")
        for status in TikTokUploadStatus:
            self.upload_manager_status_filter.addItem(
                self._upload_manager_status_label(status), status.value
            )
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_missing_account"), "__missing_account")
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_missing_caption"), "__missing_caption")
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_missing_hashtags"), "__missing_hashtags")
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_missing_schedule"), "__missing_schedule")
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_file_error"), "__file_error")
        self.upload_manager_status_filter.addItem(tr("tiktok_manager.filter_ready"), "__ready")
        special_count = 6
        special_keys = (
            'filter_missing_account',
            'filter_missing_caption',
            'filter_missing_hashtags',
            'filter_missing_schedule',
            'filter_file_error',
            'filter_ready',
        )
        first_special_index = self.upload_manager_status_filter.count() - special_count
        for offset, key in enumerate(special_keys):
            self.upload_manager_status_filter.setItemText(
                first_special_index + offset,
                tr(f'tiktok_manager.{key}'),
            )
        index = self.upload_manager_status_filter.findData(current_status)
        self.upload_manager_status_filter.setCurrentIndex(index if index >= 0 else 0)
        self.upload_manager_status_filter.blockSignals(False)
        self.upload_manager_table.setHorizontalHeaderLabels(self._upload_manager_table_headers())
        self._configure_upload_manager_table(self.upload_manager_table)
        self._refresh_upload_manager_table()

    def _build_upload_manager_detail_panel(self) -> QFrame:
        self.upload_manager_detail_panel = QFrame()
        self.upload_manager_detail_panel.setObjectName("uploadManagerDetailPanel")
        self.upload_manager_detail_panel.setMinimumWidth(440)
        self.upload_manager_detail_panel.setMaximumWidth(520)
        self.upload_manager_detail_panel.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        outer_layout = QVBoxLayout(self.upload_manager_detail_panel)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self.upload_manager_detail_scroll = QScrollArea()
        self.upload_manager_detail_scroll.setObjectName("uploadManagerDetailScroll")
        self.upload_manager_detail_scroll.setWidgetResizable(True)
        self.upload_manager_detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.upload_manager_detail_scroll.setMinimumHeight(240)
        self.upload_manager_detail_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.upload_manager_detail_content = QWidget()
        self.upload_manager_detail_content.setObjectName("uploadManagerDetailContent")
        layout = QVBoxLayout(self.upload_manager_detail_content)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(6)
        self.upload_manager_detail_title_label = QLabel()
        self.upload_manager_detail_title_label.setWordWrap(True)
        self.upload_manager_detail_title_label.setObjectName("SectionTitle")
        self.upload_manager_preview_label = QLabel()
        self.upload_manager_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.upload_manager_preview_label.setMinimumSize(104, 112)
        self.upload_manager_preview_label.setMaximumHeight(120)
        self.upload_manager_preview_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.upload_manager_preview_label.setFrameShape(QFrame.Shape.StyledPanel)
        self.upload_manager_file_label = QLabel()
        self.upload_manager_file_label.setWordWrap(True)
        self.upload_manager_detail_account = QComboBox()
        self.upload_manager_detail_account.setMinimumHeight(32)
        self.upload_manager_detail_caption = QTextEdit()
        self.upload_manager_detail_caption.setMinimumHeight(64)
        self.upload_manager_detail_caption.setMaximumHeight(76)
        self.upload_manager_detail_caption.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.upload_manager_detail_hashtags = QLineEdit()
        self.upload_manager_detail_hashtags.setMinimumHeight(32)
        self.upload_manager_detail_schedule = QDateTimeEdit()
        self.upload_manager_detail_schedule.setMinimumHeight(32)
        self.upload_manager_detail_schedule.setCalendarPopup(True)
        self.upload_manager_detail_schedule.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        self.upload_manager_detail_privacy = QComboBox()
        self.upload_manager_detail_privacy.setMinimumHeight(32)
        self.upload_manager_detail_comments = QCheckBox()
        self.upload_manager_detail_duet = QCheckBox()
        self.upload_manager_detail_stitch = QCheckBox()
        self.upload_manager_detail_status = QLabel()
        self.upload_manager_detail_status.setWordWrap(True)
        self.upload_manager_detail_log = QTextEdit()
        self.upload_manager_detail_log.setReadOnly(True)
        self.upload_manager_detail_log.setFixedHeight(60)
        self.upload_manager_detail_log.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.upload_manager_detail_save_button = QPushButton(tr("tiktok_manager.save_changes"))
        self.upload_manager_detail_save_button.clicked.connect(
            lambda _checked=False: self._save_upload_manager_detail_changes()
        )
        self.upload_manager_detail_save_status = QLabel(tr("tiktok_manager.saved"))
        self.upload_manager_detail_save_button.setMinimumHeight(32)
        self.upload_manager_detail_save_status.setWordWrap(True)
        self.upload_manager_detail_account.currentIndexChanged.connect(
            lambda _index: self._mark_upload_manager_detail_dirty()
        )
        self.upload_manager_detail_caption.textChanged.connect(self._mark_upload_manager_detail_dirty)
        self.upload_manager_detail_hashtags.textChanged.connect(self._mark_upload_manager_detail_dirty)
        self.upload_manager_detail_schedule.dateTimeChanged.connect(
            lambda _value: self._mark_upload_manager_detail_dirty()
        )
        self.upload_manager_detail_privacy.currentIndexChanged.connect(
            lambda _index: self._mark_upload_manager_detail_dirty()
        )

        form = QVBoxLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)
        self._upload_manager_detail_form = form
        self._upload_manager_detail_form_labels: dict[str, QLabel] = {}
        for key, widget in (
            ("account", self.upload_manager_detail_account),
            ("caption", self.upload_manager_detail_caption),
            ("hashtags", self.upload_manager_detail_hashtags),
            ("time", self.upload_manager_detail_schedule),
            ("privacy", self.upload_manager_detail_privacy),
        ):
            widget.setMinimumWidth(260)
            row = QWidget()
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(3)
            label = QLabel()
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            self._upload_manager_detail_form_labels[key] = label
            row_layout.addWidget(label)
            row_layout.addWidget(widget)
            form.addWidget(row)
        check_row = QVBoxLayout()
        check_row.setContentsMargins(0, 0, 0, 0)
        check_row.setSpacing(2)
        check_line_one = QHBoxLayout()
        check_line_one.setContentsMargins(0, 0, 0, 0)
        check_line_one.setSpacing(12)
        check_line_two = QHBoxLayout()
        check_line_two.setContentsMargins(0, 0, 0, 0)
        check_line_two.setSpacing(12)
        for checkbox, row in (
            (self.upload_manager_detail_comments, check_line_one),
            (self.upload_manager_detail_duet, check_line_one),
            (self.upload_manager_detail_stitch, check_line_two),
        ):
            checkbox.setMinimumHeight(26)
            row.addWidget(checkbox)
        check_line_one.addStretch(1)
        check_line_two.addStretch(1)
        check_row.addLayout(check_line_one)
        check_row.addLayout(check_line_two)
        self._upload_manager_detail_check_row = check_row
        layout.addWidget(self.upload_manager_detail_title_label)
        layout.addWidget(self.upload_manager_preview_label)
        layout.addWidget(self.upload_manager_file_label)
        layout.addLayout(form)
        layout.addLayout(check_row)
        save_row = QHBoxLayout()
        save_row.addWidget(self.upload_manager_detail_save_button)
        save_row.addWidget(self.upload_manager_detail_save_status)
        save_row.addStretch(1)
        layout.addLayout(save_row)
        layout.addWidget(self.upload_manager_detail_status)
        layout.addWidget(self.upload_manager_detail_log)
        layout.addStretch(1)
        self.upload_manager_detail_scroll.setWidget(self.upload_manager_detail_content)
        outer_layout.addWidget(self.upload_manager_detail_scroll)
        self._retranslate_upload_manager_detail_panel()
        return self.upload_manager_detail_panel

    def _retranslate_upload_manager_detail_panel(self) -> None:
        if not hasattr(self, "upload_manager_detail_title_label"):
            return
        self.upload_manager_detail_title_label.setText(tr("tiktok_manager.detail_panel"))
        for key, label in self._upload_manager_detail_form_labels.items():
            label.setText(tr(f"tiktok_manager.{key}"))
        self.upload_manager_detail_comments.setText(tr("tiktok_manager.allow_comments"))
        self.upload_manager_detail_duet.setText(tr("tiktok_manager.allow_duet"))
        self.upload_manager_detail_stitch.setText(tr("tiktok_manager.allow_stitch"))
        self._retranslate_upload_manager_privacy_choices()
        self.upload_manager_detail_save_button.setText(tr('tiktok_manager.save_changes'))
        if not self._upload_manager_detail_dirty:
            self.upload_manager_detail_save_status.setText(tr('tiktok_manager.saved'))
        if self._selected_upload_manager_row() is None:
            self.upload_manager_preview_label.setText(tr("tiktok_manager.preview"))
            self.upload_manager_file_label.setText(f"{tr('tiktok_manager.col_file')}: -")
            self.upload_manager_detail_status.setText(f"{tr('tiktok_manager.col_status')}: -")
            self._set_upload_manager_detail_locked(False)
        else:
            self._on_upload_manager_row_selected()

    def _retranslate_upload_manager_privacy_choices(self) -> None:
        if not hasattr(self, "upload_manager_detail_privacy"):
            return
        current_privacy = str(
            self.upload_manager_detail_privacy.currentData()
            or self.upload_manager_detail_privacy.currentText()
            or "public"
        )
        self.upload_manager_detail_privacy.blockSignals(True)
        self.upload_manager_detail_privacy.clear()
        for value in ("public", "friends", "private"):
            self.upload_manager_detail_privacy.addItem(
                self._upload_manager_privacy_label(value), value
            )
        index = self.upload_manager_detail_privacy.findData(current_privacy)
        self.upload_manager_detail_privacy.setCurrentIndex(index if index >= 0 else 0)
        self.upload_manager_detail_privacy.blockSignals(False)

    def _build_upload_manager_section(self, title_key: str, builder: Any) -> QWidget:
        before = self.tabs.count()
        builder()
        section = self.tabs.widget(before)
        if section is None:
            raise RuntimeError(f"TikTok manager section builder did not add a tab: {title_key}")
        self.tabs.removeTab(before)
        section.setParent(self)
        section.hide()
        self._upload_manager_sections[title_key] = section
        return section

    def _refresh_upload_manager_table(self) -> None:
        table = getattr(self, "upload_manager_table", None)
        if table is None:
            return
        rows = self._upload_manager_rows()
        query = self.upload_manager_search_edit.text().strip().casefold() if hasattr(self, "upload_manager_search_edit") else ""
        status_filter = str(self.upload_manager_status_filter.currentData() or "") if hasattr(self, "upload_manager_status_filter") else ""
        if query:
            rows = [row for row in rows if query in f"{row['file']} {row['path']} {row['caption']} {row['hashtags']}".casefold()]
        if status_filter.startswith("__"):
            rows = [row for row in rows if self._upload_manager_row_matches_special_filter(row, status_filter)]
        elif status_filter:
            rows = [row for row in rows if str(row.get("status_value") or "") == status_filter]
        table.setSortingEnabled(False)
        table.blockSignals(True)
        table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            display_status, display_status_value = self._upload_manager_display_status(row)
            values = [
                "",
                row["thumbnail"],
                row["file"],
                row["duration"],
                row["size"],
                self._missing_badge(row["account"], "account"),
                self._missing_badge(row["schedule"], "schedule"),
                self._missing_badge(row["hashtags"], "hashtag"),
                self._missing_badge(row["caption"], "caption"),
                self._upload_manager_privacy_label(row["privacy"]),
                display_status,
                row["progress"],
                row["attempt"],
                row["error"],
                "...",
                row["path"],
            ]
            for col, value in enumerate(values):
                checked = row["path"] in self._upload_manager_checked_paths
                item = self._check_item(checked, row["path"]) if col == 0 else QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, row)
                self._apply_upload_manager_status_color(item, display_status_value)
                table.setItem(row_index, col, item)
        table.blockSignals(False)
        table.setSortingEnabled(True)
        self._refresh_upload_manager_summary()

    def _upload_manager_rows(self) -> list[dict[str, str]]:
        rows_by_path: dict[str, dict[str, str]] = {}

        def ensure(path: str) -> dict[str, str]:
            path = str(path or "")
            row = rows_by_path.get(path)
            if row is None:
                row = {
                    "path": path,
                    "file": Path(path).name if path else "-",
                    "thumbnail": self._upload_manager_thumbnail_label(path),
                    "duration": "-",
                    "size": self._format_file_size(Path(path)) if path else "-",
                    "account": "-",
                    "schedule": "-",
                    "caption": "",
                    "hashtags": "",
                    "privacy": "public",
                    "status": self._upload_manager_status_label("draft"),
                    "status_value": "draft",
                    "progress": "0%",
                    "attempt": "0",
                    "error": "",
                }
                rows_by_path[path] = row
            self._apply_upload_manager_metadata_to_row(path, row)
            return row

        for path in self._upload_video_paths:
            ensure(path)
        for video in self._video_rows:
            path = str(getattr(video, "file_path", "") or "")
            row = ensure(path)
            row["file"] = str(getattr(video, "file_name", "") or row["file"])
            row["duration"] = self._upload_manager_duration_label(video, row["duration"])
            row["size"] = self._upload_manager_size_label(video, row["size"])
            row["caption"] = str(getattr(video, "caption", "") or row["caption"])
            row["hashtags"] = str(getattr(video, "hashtags", "") or row["hashtags"])
            status = self._upload_manager_status_label(getattr(video, "status", None))
            row["status"] = str(status or row["status"])
            row["error"] = str(getattr(video, "last_error", "") or row["error"])
        for item in self._scheduled_rows:
            path = str(getattr(item, "video_path", "") or "")
            row = ensure(path)
            row["account"] = str(getattr(item, "account_id", "") or row["account"])
            row["schedule"] = str(getattr(item, "scheduled_time", "") or row["schedule"])
            row["caption"] = str(getattr(item, "caption", "") or row["caption"])
            row["hashtags"] = str(getattr(item, "hashtags", "") or row["hashtags"])
            status = self._upload_manager_status_label(getattr(item, "status", None))
            row["status"] = str(status or self._upload_manager_status_label(TikTokUploadStatus.SCHEDULED))
            row["status_value"] = self._upload_manager_status_value(getattr(item, "status", None))
            row["error"] = str(getattr(item, "error_message", "") or row["error"])
        for item in self._queue_rows:
            path = str(getattr(item, "video_path", "") or "")
            row = ensure(path)
            row["account"] = str(getattr(item, "account_id", "") or row["account"])
            row["schedule"] = str(getattr(item, "scheduled_time", "") or row["schedule"])
            row["caption"] = str(getattr(item, "caption", "") or row["caption"])
            row["hashtags"] = str(getattr(item, "hashtags", "") or row["hashtags"])
            status = self._upload_manager_status_label(getattr(item, "status", None))
            row["status"] = str(status or row["status"])
            row["status_value"] = self._upload_manager_status_value(getattr(item, "status", None))
            row["attempt"] = str(getattr(item, "retry_count", 0) or 0)
            row["error"] = str(getattr(item, "error_message", "") or row["error"])
        return list(rows_by_path.values())

    def _apply_upload_manager_metadata_to_row(self, path: str, row: dict[str, str]) -> None:
        metadata = self._upload_manager_video_metadata.get(path, {})
        if metadata.get("account_ids"):
            row["account"] = str(metadata["account_ids"])
        if metadata.get("caption"):
            row["caption"] = str(metadata["caption"])
        if metadata.get("hashtags"):
            row["hashtags"] = str(metadata["hashtags"])
        if metadata.get("privacy"):
            row["privacy"] = str(metadata["privacy"])
        if metadata.get("schedule"):
            row["schedule"] = str(metadata["schedule"])
            if row.get("status_value") == "draft":
                row["status"] = self._upload_manager_status_label("scheduled")
                row["status_value"] = "scheduled"

    def _upload_manager_thumbnail_label(self, path: str) -> str:
        return "9:16" if path else "-"

    def _upload_manager_duration_label(self, video: object, fallback: str = "-") -> str:
        for attr in ("duration", "duration_sec", "duration_seconds"):
            value = getattr(video, attr, None)
            if value not in (None, ""):
                try:
                    seconds = float(value)
                except (TypeError, ValueError):
                    return str(value)
                return self._format_duration(seconds)
        return fallback

    def _upload_manager_size_label(self, video: object, fallback: str = "-") -> str:
        for attr in ("file_size", "size_bytes"):
            value = getattr(video, attr, None)
            if value not in (None, ""):
                try:
                    size = int(value)
                except (TypeError, ValueError):
                    return str(value)
                return self._format_bytes(size)
        return fallback

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(0, int(round(seconds)))
        minutes, sec = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{sec:02d}"
        return f"{minutes:02d}:{sec:02d}"

    @staticmethod
    def _format_bytes(size: int) -> str:
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size} B"

    def _upload_manager_status_label(self, status: object) -> str:
        if status is None:
            return ""
        value = self._upload_manager_status_value(status)
        if not value:
            return ""
        text = tr(f"tiktok_manager.status_{value}")
        if text != f"tiktok_manager.status_{value}":
            return text
        label = str(getattr(status, "label", "") or "")
        return label or value.replace("_", " ").title()

    @staticmethod
    def _upload_manager_status_value(status: object) -> str:
        value = str(getattr(status, "value", status) or "").strip().lower()
        if value == "success":
            return "posted"
        if value == "retrying":
            return "retry"
        if value == "pending":
            return "waiting"
        return value

    def _apply_upload_manager_status_color(self, item: QTableWidgetItem, status_value: object) -> None:
        color = {
            "draft": "#eef2f7",
            "scheduled": "#dbeafe",
            "waiting": "#fef3c7",
            "uploading": "#ffedd5",
            "processing": "#e0f2fe",
            "posted": "#dcfce7",
            "failed": "#fee2e2",
            "retry": "#ede9fe",
            "blocked": "#fee2e2",
            "cancelled": "#e5e7eb",
            "ready": "#dcfce7",
            "not_ready": "#fef3c7",
            "file_error": "#fee2e2",
            "account_error": "#ffedd5",
        }.get(str(status_value or ""), "")
        if color:
            item.setBackground(QColor(color))

    @staticmethod
    def _upload_manager_row_locked(row: dict[str, object] | None) -> bool:
        if row is None:
            return False
        return str(row.get("status_value") or "").lower() in {
            "waiting",
            "uploading",
            "processing",
            "posted",
        }

    def _upload_manager_privacy_label(self, privacy: object) -> str:
        value = str(privacy or "public").strip().lower()
        text = tr(f"tiktok_manager.privacy_{value}")
        if text != f"tiktok_manager.privacy_{value}":
            return text
        return value.replace("_", " ").title()

    @staticmethod
    def _upload_manager_row_missing_flags(row: dict[str, str]) -> set[str]:
        flags: set[str] = set()
        path = str(row.get("path") or "")
        if path and not Path(path).is_file():
            flags.add("file_error")
        if str(row.get("account") or "").strip() in ("", "-"):
            flags.add("missing_account")
        if not str(row.get("caption") or "").strip():
            flags.add("missing_caption")
        if not str(row.get("hashtags") or "").strip():
            flags.add("missing_hashtags")
        if str(row.get("schedule") or "").strip() in ("", "-"):
            flags.add("missing_schedule")
        return flags

    def _upload_manager_display_status(self, row: dict[str, str]) -> tuple[str, str]:
        flags = self._upload_manager_row_missing_flags(row)
        if 'file_error' in flags:
            return tr('tiktok_manager.display_file_error'), 'file_error'
        if 'missing_account' in flags:
            return tr('tiktok_manager.display_not_ready_missing_account'), 'account_error'
        if flags:
            return tr('tiktok_manager.display_not_ready_missing_data'), 'not_ready'
        current_status_value = str(row.get('status_value') or 'draft')
        if current_status_value in {'draft', 'scheduled'}:
            return tr('tiktok_manager.display_ready_to_post'), 'ready'
        return str(row.get("status") or "-"), current_status_value

    def _upload_manager_row_matches_special_filter(self, row: dict[str, str], value: str) -> bool:
        flags = self._upload_manager_row_missing_flags(row)
        if value == "__missing_account":
            return "missing_account" in flags
        if value == "__missing_caption":
            return "missing_caption" in flags
        if value == "__missing_hashtags":
            return "missing_hashtags" in flags
        if value == "__missing_schedule":
            return "missing_schedule" in flags
        if value == "__file_error":
            return "file_error" in flags
        if value == "__ready":
            return not flags
        return True

    @staticmethod
    def _missing_badge(value: str, label: str) -> str:
        if str(value or '').strip() in ('', '-'):
            return ''
        return value if str(value or "").strip() not in ("", "-") else f"! {label}"

    def _build_upload_manager_select_by_menu(self) -> QMenu:
        menu = QMenu(self)
        fields = (
            ('account', tr('tiktok_manager.account')),
            ('caption', tr('tiktok_manager.caption')),
            ('hashtags', tr('tiktok_manager.hashtags')),
            ('file', tr('tiktok_manager.col_file')),
            ('status', tr('tiktok_manager.col_status')),
            ('schedule', tr('tiktok_manager.col_schedule_time')),
        )
        for field, label in fields:
            action = menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, key=field: self._open_upload_manager_select_by_dialog(key)
            )
        menu.addSeparator()
        for field, label in fields[:3] + (fields[-1],):
            action = menu.addAction(f'{label}: -')
            action.triggered.connect(
                lambda _checked=False, key=field: self._select_upload_manager_missing(key)
            )
        return menu

    def _open_upload_manager_select_by_dialog(self, field: str) -> None:
        labels = {
            'account': tr('tiktok_manager.account'),
            'caption': tr('tiktok_manager.caption'),
            'hashtags': tr('tiktok_manager.hashtags'),
            'file': tr('tiktok_manager.col_file'),
            'status': tr('tiktok_manager.col_status'),
            'schedule': tr('tiktok_manager.col_schedule_time'),
        }
        rows = self._visible_upload_manager_rows() or self._upload_manager_rows()
        values = sorted(
            {
                str(row.get(field) or '').strip()
                for row in rows
                if str(row.get(field) or '').strip() not in ('', '-')
            },
            key=str.casefold,
        )
        title = tr('content_studio.ctx_select_by')
        label = labels.get(field, field)
        if values:
            value, ok = QInputDialog.getItem(self, title, label, values, 0, True)
        else:
            value, ok = QInputDialog.getText(self, title, label)
        if not ok or not str(value).strip():
            return
        self._select_upload_manager_by_field(field, str(value).strip())

    def _select_upload_manager_by_field(self, field: str, value: str) -> None:
        needle = str(value or '').strip().casefold()
        if not needle:
            return
        rows = self._visible_upload_manager_rows() or self._upload_manager_rows()
        paths = [
            str(row.get('path') or '')
            for row in rows
            if needle in str(row.get(field) or '').casefold() and str(row.get('path') or '')
        ]
        if not paths:
            self._log_error(f'No video/job matched {field}: {value}.')
            return
        count = self._set_upload_manager_paths_checked(paths, True)
        self._log_info(f'Selected {count} video/job(s) by {field}: {value}.')

    def _select_upload_manager_missing(self, field: str) -> None:
        rows = self._visible_upload_manager_rows() or self._upload_manager_rows()
        paths = [
            str(row.get('path') or '')
            for row in rows
            if str(row.get('path') or '')
            and str(row.get(field) or '').strip() in ('', '-')
        ]
        if not paths:
            self._log_error(f'No video/job is missing {field}.')
            return
        count = self._set_upload_manager_paths_checked(paths, True)
        self._log_info(f'Selected {count} video/job(s) missing {field}.')

    def _on_upload_manager_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.data(Qt.ItemDataRole.UserRole)
        path = ""
        if isinstance(row, dict):
            path = str(row.get("path") or "")
        else:
            path = str(row or "")
        if not path:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._upload_manager_checked_paths.add(path)
        else:
            self._upload_manager_checked_paths.discard(path)
        self._sync_selected_upload_video_checks(self._upload_manager_checked_paths)
        self._refresh_upload_manager_summary()

    def _sync_selected_upload_video_checks(self, checked_paths: set[str]) -> None:
        if not hasattr(self, "selected_videos_table"):
            return
        self.selected_videos_table.blockSignals(True)
        for row in range(self.selected_videos_table.rowCount()):
            item = self.selected_videos_table.item(row, 0)
            if item is None:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            item.setCheckState(
                Qt.CheckState.Checked if path in checked_paths else Qt.CheckState.Unchecked
            )
        self.selected_videos_table.blockSignals(False)

    def _visible_upload_manager_rows(self) -> list[dict[str, str]]:
        table = getattr(self, 'upload_manager_table', None)
        if table is None:
            return []
        rows: list[dict[str, str]] = []
        for row_index in range(table.rowCount()):
            item = table.item(row_index, 2)
            row = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def _ordered_upload_manager_checked_paths(self) -> list[str]:
        rows = self._upload_manager_rows()
        return [
            str(row.get('path') or '')
            for row in rows
            if str(row.get('path') or '') in self._upload_manager_checked_paths
        ]

    def _selected_upload_manager_paths(self) -> list[str]:
        checked = self._ordered_upload_manager_checked_paths()
        if checked:
            return checked
        selected: list[str] = []
        table = getattr(self, "upload_manager_table", None)
        if table is not None:
            for index in table.selectionModel().selectedRows():
                item = table.item(index.row(), 2)
                row = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
                if isinstance(row, dict):
                    path = str(row.get("path") or "")
                    if path:
                        selected.append(path)
        return selected or self._selected_upload_video_paths()

    def _upload_manager_paths_from_selected_rows(self) -> list[str]:
        table = getattr(self, "upload_manager_table", None)
        if table is None:
            return []
        paths: list[str] = []
        for index in table.selectionModel().selectedRows():
            item = table.item(index.row(), 2)
            row = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(row, dict):
                path = str(row.get("path") or "")
                if path:
                    paths.append(path)
        return list(dict.fromkeys(paths))

    def _upload_manager_context_paths(self, pos: QPoint) -> list[str]:
        table = self.upload_manager_table
        checked_paths = self._ordered_upload_manager_checked_paths()
        if checked_paths:
            return checked_paths
        clicked_row = table.rowAt(pos.y())
        selected_rows = {index.row() for index in table.selectionModel().selectedRows()}
        if clicked_row >= 0 and clicked_row not in selected_rows:
            table.selectRow(clicked_row)
        paths = self._upload_manager_paths_from_selected_rows()
        if paths:
            return paths
        return self._selected_upload_manager_paths()

    def _show_upload_manager_context_menu(self, pos: QPoint) -> None:
        paths = self._upload_manager_context_paths(pos)
        if not paths:
            return
        menu = self._build_upload_manager_context_menu(paths)
        menu.exec(self.upload_manager_table.viewport().mapToGlobal(pos))

    def _build_upload_manager_context_menu(self, paths: list[str]) -> QMenu:
        menu = QMenu(self)
        account_menu = QMenu(tr("tiktok_manager.context_assign_account"), menu)
        menu.addMenu(account_menu)
        menu._upload_manager_account_menu = account_menu  # type: ignore[attr-defined]
        for account in self._ready_upload_manager_accounts():
            account_id = int(getattr(account, "id", 0) or 0)
            action = account_menu.addAction(
                f"{self._account_username_label(account)} - {self._account_status_label(account)}"
            )
            action.triggered.connect(
                lambda _checked=False, aid=account_id, selected=list(paths): (
                    self._assign_upload_manager_account_to_paths(selected, aid)
                )
            )
        account_menu.setEnabled(bool(account_menu.actions()))

        bulk_action = menu.addAction(tr("tiktok_manager.context_bulk_account"))
        bulk_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_bulk_account_dialog(selected)
        )
        schedule_action = menu.addAction(tr("tiktok_manager.context_set_schedule"))
        schedule_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_bulk_schedule_dialog(selected)
        )
        caption_action = menu.addAction(tr("tiktok_manager.context_set_caption"))
        caption_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_caption_dialog(selected)
        )
        hashtag_action = menu.addAction(tr("tiktok_manager.context_set_hashtag"))
        hashtag_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_hashtag_dialog(selected)
        )
        privacy_action = menu.addAction(tr("tiktok_manager.context_set_privacy"))
        privacy_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_privacy_dialog(selected)
        )
        menu.addSeparator()
        copy_caption_action = menu.addAction(tr("tiktok_manager.context_copy_caption"))
        copy_caption_action.setText(tr('tiktok_manager.context_copy_caption'))
        copy_caption_action.triggered.connect(
            lambda _checked=False, source=paths[0]: self._copy_upload_manager_posting_info(source, ["caption"])
        )
        paste_caption_action = menu.addAction(tr("tiktok_manager.context_paste_caption"))
        paste_caption_action.setText(tr('tiktok_manager.context_paste_caption'))
        paste_caption_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._paste_upload_manager_posting_info(selected)
        )
        copy_hashtag_action = menu.addAction(tr("tiktok_manager.context_copy_hashtag"))
        copy_hashtag_action.setText(tr('tiktok_manager.context_copy_hashtag'))
        copy_hashtag_action.triggered.connect(
            lambda _checked=False, source=paths[0]: self._copy_upload_manager_posting_info(source, ["hashtags"])
        )
        paste_hashtag_action = menu.addAction(tr("tiktok_manager.context_paste_hashtag"))
        paste_hashtag_action.setText(tr('tiktok_manager.context_paste_hashtag'))
        paste_hashtag_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._paste_upload_manager_posting_info(selected)
        )
        copy_all_action = menu.addAction(tr("tiktok_manager.context_copy_all_posting_info"))
        copy_all_action.setText(tr('tiktok_manager.context_copy_all_posting_info'))
        copy_all_action.triggered.connect(
            lambda _checked=False, source=paths[0]: self._copy_upload_manager_posting_info(
                source,
                ["account_ids", "caption", "hashtags", "privacy", "schedule"],
            )
        )
        paste_all_action = menu.addAction(tr("tiktok_manager.context_paste_all_posting_info"))
        paste_all_action.setText(tr('tiktok_manager.context_paste_all_posting_info'))
        paste_all_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._paste_upload_manager_posting_info(selected)
        )
        save_preset_action = menu.addAction(tr("tiktok_manager.context_save_posting_preset"))
        save_preset_action.setText(tr('tiktok_manager.context_save_posting_preset'))
        save_preset_action.triggered.connect(
            lambda _checked=False, source=paths[0]: self._save_upload_manager_preset_from_path(source)
        )
        apply_preset_action = menu.addAction(tr("tiktok_manager.context_apply_posting_preset"))
        apply_preset_action.setText(tr('tiktok_manager.context_apply_posting_preset'))
        apply_preset_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._apply_upload_manager_preset_to_paths(selected)
        )
        undo_action = menu.addAction(tr("tiktok_manager.context_undo_upload_manager_action"))
        undo_action.setText(tr('tiktok_manager.context_undo_upload_manager_action'))
        undo_action.setEnabled(self._upload_manager_last_undo is not None)
        undo_action.triggered.connect(lambda _checked=False: self._undo_last_upload_manager_action())
        menu.addSeparator()
        preview_action = menu.addAction(tr("tiktok_manager.context_preview_video"))
        preview_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._preview_upload_manager_path(selected[0])
        )
        open_folder_action = menu.addAction(tr("tiktok_manager.context_open_folder"))
        open_folder_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._open_upload_manager_path_folder(selected[0])
        )
        remove_action = menu.addAction(tr("tiktok_manager.context_remove_from_list"))
        remove_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._remove_upload_manager_paths(selected)
        )
        reset_action = menu.addAction(tr("tiktok_manager.context_reset_status"))
        reset_action.triggered.connect(
            lambda _checked=False, selected=list(paths): self._reset_upload_manager_paths(selected)
        )
        return menu

    def _ready_upload_manager_accounts(self) -> list[Any]:
        return [
            account
            for account in self._account_rows
            if bool(getattr(account, "is_enabled", True))
            and self._account_status_label(account).casefold()
            not in {"disabled", "need login", "expired", "invalid", "error"}
        ]

    @staticmethod
    def _account_username_label(account: object) -> str:
        username = str(getattr(account, "username", "") or "").strip().lstrip("@")
        return username or f"acc_{int(getattr(account, 'id', 0) or 0)}"

    @staticmethod
    def _account_status_label(account: object) -> str:
        status = getattr(account, "status", "")
        label = str(getattr(status, "label", status) or "").strip()
        if not label or label.casefold() == "ready":
            return tr("tiktok_manager.account_status_ready")
        return label or "Ready"

    def _assign_upload_manager_account_to_paths(self, paths: list[str], account_id: int) -> None:
        self._apply_upload_manager_bulk_account_assignment(paths, [account_id], "one_account")

    def _apply_upload_manager_bulk_account_assignment(
        self,
        paths: list[str],
        account_ids: list[int],
        mode: str,
    ) -> None:
        clean_paths = [path for path in paths if str(path).strip()]
        clean_accounts = [int(account_id) for account_id in account_ids if int(account_id)]
        if not clean_paths or not clean_accounts:
            self._log_error(tr('tiktok_manager.log_select_at_least_one_video_and_one_account_first'))
            return
        before = self._snapshot_upload_manager_metadata(clean_paths)
        if mode == "round_robin":
            for index, path in enumerate(clean_paths):
                self._metadata_for_upload_path(path)["account_ids"] = str(
                    clean_accounts[index % len(clean_accounts)]
                )
        else:
            account_id = clean_accounts[0]
            for path in clean_paths:
                self._metadata_for_upload_path(path)["account_ids"] = str(account_id)
        self._render_upload_video_rows()
        self._record_upload_manager_undo("assign account", clean_paths, before)
        self._log_info(
            tr(
                'tiktok_manager.log_assigned_accounts_to_selected_videos',
                accounts=len(clean_accounts),
                videos=len(clean_paths),
            )
        )

    def _open_upload_manager_bulk_account_dialog(self, paths: list[str]) -> None:
        result = self._get_upload_manager_bulk_account_assignment()
        if result is None:
            return
        account_ids, mode = result
        self._apply_upload_manager_bulk_account_assignment(paths, account_ids, mode)

    def _get_upload_manager_bulk_account_assignment(self) -> tuple[list[int], str] | None:
        accounts = self._ready_upload_manager_accounts()
        if not accounts:
            self._log_error("No ready TikTok account is available.")
            return None
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("tiktok_manager.bulk_account_dialog_title"))
        layout = QVBoxLayout(dialog)
        account_label = QLabel(tr("tiktok_manager.bulk_account_dialog_accounts"))
        account_list = QListWidget()
        for account in accounts:
            item = QListWidgetItem(
                f"{self._account_username_label(account)} - {self._account_status_label(account)}"
            )
            item.setData(Qt.ItemDataRole.UserRole, int(getattr(account, "id", 0) or 0))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            account_list.addItem(item)
        one_account = QRadioButton(tr("tiktok_manager.bulk_account_mode_one"))
        round_robin = QRadioButton(tr("tiktok_manager.bulk_account_mode_round_robin"))
        one_account.setChecked(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(account_label)
        layout.addWidget(account_list)
        layout.addWidget(one_account)
        layout.addWidget(round_robin)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        account_ids = [
            int(account_list.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(account_list.count())
            if account_list.item(index).checkState() == Qt.CheckState.Checked
        ]
        mode = "round_robin" if round_robin.isChecked() else "one_account"
        return (account_ids, mode) if account_ids else None

    def _clean_upload_manager_action_paths(self, paths: list[str]) -> list[str]:
        clean_paths = list(dict.fromkeys(str(path).strip() for path in paths if str(path).strip()))
        if not clean_paths:
            self._log_error(tr('tiktok_manager.log_select_at_least_one_video_first'))
        return clean_paths

    def _confirm_upload_manager_danger(self, message: str, *, title: str = "Confirm") -> bool:
        result = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return result == QMessageBox.StandardButton.Yes

    def _snapshot_upload_manager_metadata(self, paths: list[str]) -> dict[str, dict[str, str] | None]:
        snapshot: dict[str, dict[str, str] | None] = {}
        for path in self._clean_upload_manager_action_paths(paths):
            metadata = self._upload_manager_video_metadata.get(path)
            snapshot[path] = dict(metadata) if metadata is not None else None
        return snapshot

    def _record_upload_manager_undo(
        self,
        label: str,
        paths: list[str],
        before: dict[str, dict[str, str] | None],
    ) -> None:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        if not clean_paths:
            return
        self._upload_manager_last_undo = {
            "label": label,
            "paths": clean_paths,
            "before": before,
        }
        self._log_info(tr('tiktok_manager.log_undo_available', label=label, count=len(clean_paths)))

    def _undo_last_upload_manager_action(self) -> None:
        undo = self._upload_manager_last_undo
        if not undo:
            self._log_error(tr('tiktok_manager.log_no_upload_manager_action_to_undo'))
            return
        before = undo.get("before", {})
        if not isinstance(before, dict):
            self._log_error(tr('tiktok_manager.log_undo_data_invalid'))
            return
        paths = [str(path) for path in undo.get("paths", []) if str(path).strip()]
        for path in paths:
            metadata = before.get(path)
            if metadata is None:
                self._upload_manager_video_metadata.pop(path, None)
            else:
                self._upload_manager_video_metadata[path] = dict(metadata)
            self._append_upload_manager_video_log(path, "undo", tr('tiktok_manager.log_restored_previous_metadata', label=undo.get('label', 'action')))
        self._upload_manager_last_undo = None
        self._render_upload_video_rows()
        self._log_info(tr('tiktok_manager.log_undid_last_upload_manager_action', count=len(paths)))

    def _append_upload_manager_video_log(
        self,
        path: str,
        action: str,
        message: str,
        *,
        account: str = "",
    ) -> None:
        if not path:
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        account_text = f" | account={account}" if account else ""
        line = f"[{stamp}] {action}: {message}{account_text} | file={path}"
        self._upload_manager_video_logs.setdefault(path, []).append(line)

    def _common_upload_manager_value(self, paths: list[str], key: str) -> str:
        rows_by_path = {str(row.get("path") or ""): row for row in self._upload_manager_rows()}
        values = []
        for path in paths:
            metadata = self._upload_manager_video_metadata.get(path, {})
            row = rows_by_path.get(path, {})
            values.append(str(metadata.get(key, row.get(key, "")) or ""))
        if values and all(value == values[0] for value in values):
            return values[0]
        return ""

    def _upload_manager_posting_info_for_path(self, path: str) -> dict[str, str]:
        rows_by_path = {str(row.get("path") or ""): row for row in self._upload_manager_rows()}
        row = rows_by_path.get(path, {})
        metadata = self._upload_manager_video_metadata.get(path, {})
        return {
            "account_ids": str(metadata.get("account_ids", row.get("account", "")) or ""),
            "caption": str(metadata.get("caption", row.get("caption", "")) or ""),
            "hashtags": str(metadata.get("hashtags", row.get("hashtags", "")) or ""),
            "privacy": str(metadata.get("privacy", row.get("privacy", "public")) or "public"),
            "schedule": str(metadata.get("schedule", row.get("schedule", "")) or ""),
        }

    def _copy_upload_manager_posting_info(self, path: str, fields: list[str]) -> None:
        info = self._upload_manager_posting_info_for_path(path)
        data = {field: info.get(field, "") for field in fields if field in info}
        self._upload_manager_clipboard = {"source": path, "data": data}
        self._log_info(tr('tiktok_manager.log_copied_metadata', fields=', '.join(data) or 'metadata', name=Path(path).name or path))

    def _paste_upload_manager_posting_info(self, paths: list[str]) -> None:
        data = self._upload_manager_clipboard.get("data", {})
        if not isinstance(data, dict) or not data:
            self._log_error(tr('tiktok_manager.log_no_upload_metadata_copied_yet'))
            return
        updates = {str(key): str(value) for key, value in data.items()}
        self._bulk_update_upload_paths(updates, paths=paths)
        self._log_info(tr('tiktok_manager.log_pasted_copied_upload_metadata', count=len(paths)))

    def _save_upload_manager_preset_from_path(self, path: str) -> None:
        name, ok = QInputDialog.getText(self, tr('tiktok_manager.save_upload_preset_title'), tr('tiktok_manager.save_upload_preset_prompt'))
        name = str(name or "").strip()
        if not ok or not name:
            return
        info = self._upload_manager_posting_info_for_path(path)
        self._upload_manager_presets[name] = {
            key: value
            for key, value in info.items()
            if key in {"account_ids", "caption", "hashtags", "privacy", "schedule"}
        }
        self._log_info(tr('tiktok_manager.saved_upload_preset', name=name))

    def _apply_upload_manager_preset_to_paths(self, paths: list[str]) -> None:
        if not self._upload_manager_presets:
            self._log_error(tr('tiktok_manager.no_upload_preset_saved'))
            return
        names = sorted(self._upload_manager_presets, key=str.casefold)
        name, ok = QInputDialog.getItem(self, tr('tiktok_manager.apply_upload_preset_title'), tr('tiktok_manager.apply_upload_preset_prompt'), names, 0, False)
        if not ok or not name:
            return
        self._bulk_update_upload_paths(dict(self._upload_manager_presets[str(name)]), paths=paths)
        self._log_info(tr('tiktok_manager.applied_upload_preset', name=name, count=len(paths)))

    def _validate_upload_manager_selection(
        self,
        paths: list[str],
        account_ids: list[int],
    ) -> dict[str, object]:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        issues: list[dict[str, str]] = []
        allowed_privacy = {"public", "friends", "private"}
        allowed_suffixes = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}
        schedule_pairs: list[tuple[str, datetime, str]] = []
        for path in clean_paths:
            info = self._upload_manager_posting_info_for_path(path)
            file_path = Path(path)
            account_text = info.get("account_ids", "") or ",".join(str(value) for value in account_ids)
            if not file_path.is_file():
                issues.append({"level": "error", "path": path, "reason": "File video không tồn tại."})
            else:
                try:
                    size = file_path.stat().st_size
                except OSError as exc:
                    issues.append({"level": "error", "path": path, "reason": f"File video không đọc được: {exc}."})
                    size = 0
                if size <= 0:
                    issues.append({"level": "error", "path": path, "reason": "File video rỗng hoặc lỗi."})
                if file_path.suffix.lower() not in allowed_suffixes:
                    issues.append({"level": "warning", "path": path, "reason": "Định dạng video có thể chưa được hỗ trợ."})
            parsed_account_ids = self._parse_account_ids(account_text)
            if not parsed_account_ids:
                issues.append({"level": "error", "path": path, "reason": "Chưa gán account."})
            for account_id in parsed_account_ids:
                account = self._account_by_id(account_id)
                if account is not None and account not in self._ready_upload_manager_accounts():
                    issues.append({"level": "error", "path": path, "reason": f"Account #{account_id} chưa sẵn sàng đăng."})
            if not str(info.get("caption") or self.caption_edit.toPlainText()).strip():
                issues.append({"level": "warning", "path": path, "reason": "Chưa có caption."})
            if not str(info.get("hashtags") or self.hashtags_edit.text()).strip():
                issues.append({"level": "warning", "path": path, "reason": "Chưa có hashtag."})
            privacy = str(info.get("privacy") or "public").strip().lower()
            if privacy not in allowed_privacy:
                issues.append({"level": "error", "path": path, "reason": f"Privacy không hợp lệ: {privacy}."})
            schedule = str(info.get("schedule") or "").strip()
            if schedule and schedule != "-":
                try:
                    when = datetime.strptime(schedule, "%Y-%m-%d %H:%M")
                    if when < datetime.now() - timedelta(minutes=1):
                        issues.append({"level": "warning", "path": path, "reason": "Lịch đăng đã ở quá khứ."})
                    schedule_pairs.append((path, when, account_text))
                except ValueError:
                    issues.append({"level": "error", "path": path, "reason": "Lịch đăng không hợp lệ."})
            else:
                issues.append({"level": "warning", "path": path, "reason": "Chưa có lịch đăng."})
        sorted_pairs = sorted(schedule_pairs, key=lambda item: (item[2], item[1]))
        for previous, current in zip(sorted_pairs, sorted_pairs[1:], strict=False):
            if previous[2] == current[2] and (current[1] - previous[1]).total_seconds() < 5 * 60:
                issues.append({
                    "level": "warning",
                    "path": current[0],
                    "reason": "Thời gian đăng quá sát video khác cùng account.",
                })
        return {
            "paths": clean_paths,
            "issues": issues,
            "errors": [issue for issue in issues if issue.get("level") == "error"],
            "warnings": [issue for issue in issues if issue.get("level") == "warning"],
        }

    def _format_upload_manager_issues(self, issues: list[dict[str, str]], *, limit: int = 12) -> str:
        lines = []
        for issue in issues[:limit]:
            lines.append(f"- {Path(issue.get('path', '')).name}: {issue.get('reason', '')}")
        if len(issues) > limit:
            lines.append(f"... and {len(issues) - limit} more issue(s).")
        return "\n".join(lines) if lines else "No issues."

    def _confirm_upload_manager_publish_preview(
        self,
        paths: list[str],
        account_ids: list[int],
        *,
        action: str,
    ) -> bool:
        result = self._validate_upload_manager_selection(paths, account_ids)
        errors = result.get("errors", [])
        warnings = result.get("warnings", [])
        if errors:
            message = "Không thể chạy vì dữ liệu chưa hợp lệ:\n" + self._format_upload_manager_issues(errors)  # type: ignore[arg-type]
            self._log_error(message)
            QMessageBox.warning(self, action, message)
            for issue in errors:  # type: ignore[assignment]
                self._append_upload_manager_video_log(str(issue.get("path", "")), action, str(issue.get("reason", "")))
            return False
        account_text = ", ".join(str(value) for value in account_ids) or "metadata account"
        message = (
            f"Tổng số video sẽ xử lý: {len(paths)}\n"
            f"Tài khoản sẽ đăng: {account_text}\n"
            f"Cảnh báo:\n{self._format_upload_manager_issues(warnings)}\n\n"
            "Bạn có muốn tiếp tục không?"
        )
        return self._confirm_upload_manager_danger(message, title=action)

    def _open_upload_manager_caption_dialog(self, paths: list[str]) -> None:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        if not clean_paths:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("tiktok_manager.context_set_caption"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"{len(clean_paths)} video/job(s) selected."))
        caption_edit = QTextEdit()
        caption_edit.setPlainText(self._common_upload_manager_value(clean_paths, "caption"))
        caption_edit.setMinimumHeight(120)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(caption_edit)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._bulk_update_upload_paths({"caption": caption_edit.toPlainText().strip()}, paths=clean_paths)

    def _open_upload_manager_hashtag_dialog(self, paths: list[str]) -> None:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        if not clean_paths:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("tiktok_manager.context_set_hashtag"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"{len(clean_paths)} video/job(s) selected."))
        hashtag_edit = QLineEdit()
        hashtag_edit.setText(self._common_upload_manager_value(clean_paths, "hashtags"))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(hashtag_edit)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._bulk_update_upload_paths({"hashtags": hashtag_edit.text().strip()}, paths=clean_paths)

    def _open_upload_manager_privacy_dialog(self, paths: list[str]) -> None:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        if not clean_paths:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("tiktok_manager.context_set_privacy"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"{len(clean_paths)} video/job(s) selected."))
        privacy_combo = QComboBox()
        for value in ("public", "friends", "private"):
            privacy_combo.addItem(self._upload_manager_privacy_label(value), value)
        current = self._common_upload_manager_value(clean_paths, "privacy") or "public"
        index = privacy_combo.findData(current)
        privacy_combo.setCurrentIndex(index if index >= 0 else 0)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(privacy_combo)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._bulk_update_upload_paths(
            {"privacy": str(privacy_combo.currentData() or "public")},
            paths=clean_paths,
        )

    def _set_upload_manager_schedule_for_paths(self, paths: list[str]) -> None:
        schedule_text = self.schedule_time.dateTime().toString("yyyy-MM-dd HH:mm")
        self._bulk_update_upload_paths({"schedule": schedule_text}, paths=paths)
        self._log_info(f"Applied schedule to {len(paths)} selected video/job(s).")

    def _open_upload_manager_bulk_schedule_dialog(self, paths: list[str]) -> None:
        clean_paths = [path for path in paths if str(path).strip()]
        if not clean_paths:
            self._log_error(tr('tiktok_manager.log_select_at_least_one_video_first'))
            return
        config = self._get_upload_manager_bulk_schedule_config(clean_paths)
        if config is None:
            return
        self._apply_upload_manager_bulk_schedule(clean_paths, config)

    def _get_upload_manager_bulk_schedule_config(self, paths: list[str]) -> dict[str, object] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("tiktok_manager.bulk_schedule_dialog_title"))
        layout = QVBoxLayout(dialog)
        selected_label = QLabel(tr("tiktok_manager.bulk_schedule_selected_jobs"))
        selected_list = QListWidget()
        selected_list.setMaximumHeight(120)
        for path in paths:
            selected_list.addItem(Path(path).name or path)

        now = self.schedule_time.dateTime().toPython()
        if not isinstance(now, datetime):
            now = datetime.now()
        start_date = QDateEdit()
        start_date.setCalendarPopup(True)
        start_date.setDate(QDate(now.year, now.month, now.day))
        start_time = QTimeEdit()
        start_time.setTime(QTime(now.hour, now.minute))
        end_dt = now.replace(hour=23, minute=0, second=0, microsecond=0)
        if end_dt <= now:
            end_dt = now + timedelta(hours=1)
        end_date = QDateEdit()
        end_date.setCalendarPopup(True)
        end_date.setDate(QDate(end_dt.year, end_dt.month, end_dt.day))
        end_time = QTimeEdit()
        end_time.setTime(QTime(end_dt.hour, end_dt.minute))
        count_spin = QSpinBox()
        count_spin.setRange(1, max(1, len(paths)))
        count_spin.setValue(len(paths))
        same_time_mode = QRadioButton("Same time for all")
        even_mode = QRadioButton(tr("tiktok_manager.bulk_schedule_mode_even"))
        random_mode = QRadioButton(tr("tiktok_manager.bulk_schedule_mode_random"))
        random_gap_mode = QRadioButton(tr("tiktok_manager.bulk_schedule_mode_random_gap"))
        even_mode.setChecked(True)
        min_gap_spin = QSpinBox()
        min_gap_spin.setRange(0, 24 * 60)
        min_gap_spin.setValue(20)
        max_gap_spin = QSpinBox()
        max_gap_spin.setRange(0, 24 * 60)
        max_gap_spin.setValue(90)
        daily_limit_spin = QSpinBox()
        daily_limit_spin.setRange(0, 1000)
        daily_limit_spin.setValue(0)
        preview_table = QTableWidget(0, 2)
        preview_table.setHorizontalHeaderLabels(
            [tr("tiktok_manager.col_video"), tr("tiktok_manager.col_schedule_time")]
        )
        preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        preview_table.setMinimumHeight(180)

        form = QFormLayout()
        form.addRow(tr("tiktok_manager.bulk_schedule_start_date"), start_date)
        form.addRow(tr("tiktok_manager.bulk_schedule_start_time"), start_time)
        form.addRow(tr("tiktok_manager.bulk_schedule_end_date"), end_date)
        form.addRow(tr("tiktok_manager.bulk_schedule_end_time"), end_time)
        form.addRow(tr("tiktok_manager.bulk_schedule_count"), count_spin)
        form.addRow(tr("tiktok_manager.bulk_schedule_mode"), same_time_mode)
        form.addRow("", even_mode)
        form.addRow("", random_mode)
        form.addRow("", random_gap_mode)
        form.addRow(tr("tiktok_manager.bulk_schedule_min_gap"), min_gap_spin)
        form.addRow(tr("tiktok_manager.bulk_schedule_max_gap"), max_gap_spin)
        form.addRow(tr("tiktok_manager.bulk_schedule_daily_limit"), daily_limit_spin)

        def collect_config() -> dict[str, object]:
            start = datetime.combine(
                start_date.date().toPython(),
                start_time.time().toPython(),
            )
            end = datetime.combine(
                end_date.date().toPython(),
                end_time.time().toPython(),
            )
            if same_time_mode.isChecked():
                mode = "same_time"
            elif random_gap_mode.isChecked():
                mode = "random_min_gap"
            elif random_mode.isChecked():
                mode = "random"
            else:
                mode = "even"
            return {
                "start": start,
                "end": end,
                "count": int(count_spin.value()),
                "mode": mode,
                "min_gap_minutes": int(min_gap_spin.value()),
                "max_gap_minutes": int(max_gap_spin.value()),
                "daily_limit_per_account": int(daily_limit_spin.value()),
            }

        def update_preview() -> None:
            config = collect_config()
            slots = self._generate_bulk_schedule_slots(config)
            preview_paths = paths[: len(slots)]
            preview_table.setRowCount(len(slots))
            for row, (path, slot) in enumerate(zip(preview_paths, slots, strict=False)):
                preview_table.setItem(row, 0, QTableWidgetItem(Path(path).name or path))
                preview_table.setItem(row, 1, QTableWidgetItem(self._format_schedule_time(slot)))

        preview_button = QPushButton(tr("tiktok_manager.bulk_schedule_preview"))
        preview_button.clicked.connect(update_preview)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        apply_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if apply_button is not None:
            apply_button.setText(tr("tiktok_manager.bulk_schedule_apply"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        layout.addWidget(selected_label)
        layout.addWidget(selected_list)
        layout.addLayout(form)
        layout.addWidget(preview_button)
        layout.addWidget(preview_table)
        layout.addWidget(buttons)
        update_preview()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return collect_config()

    def _apply_upload_manager_bulk_schedule(
        self,
        paths: list[str],
        config: dict[str, object],
    ) -> None:
        slots = self._generate_bulk_schedule_slots(config)
        pairs = list(zip(paths, slots, strict=False))
        daily_limit = int(config.get("daily_limit_per_account", 0) or 0)
        if daily_limit > 0:
            pairs = self._filter_schedule_pairs_by_daily_limit(pairs, daily_limit)
        before = self._snapshot_upload_manager_metadata([path for path, _slot in pairs])
        for path, slot in pairs:
            self._metadata_for_upload_path(path)["schedule"] = self._format_schedule_time(slot)
        self._refresh_upload_manager_table()
        self._record_upload_manager_undo("set schedule", [path for path, _slot in pairs], before)
        self._log_info(f"Applied bulk schedule to {len(pairs)} selected video/job(s).")

    def _generate_bulk_schedule_slots(self, config: dict[str, object]) -> list[datetime]:
        start = config.get("start")
        end = config.get("end")
        if not isinstance(start, datetime) or not isinstance(end, datetime):
            return []
        count = max(1, int(config.get("count", 1) or 1))
        if end < start:
            end = start
        mode = str(config.get("mode") or "even")
        if mode == "same_time":
            return [start for _index in range(count)]
        if mode == "random":
            return self._generate_random_schedule(start, end, count)
        if mode == "random_min_gap":
            return self._generate_random_gap_schedule(
                start,
                end,
                count,
                int(config.get("min_gap_minutes", 0) or 0),
                int(config.get("max_gap_minutes", 0) or 0),
            )
        return self._generate_even_schedule(start, end, count)

    @staticmethod
    def _generate_even_schedule(start_time: datetime, end_time: datetime, count: int) -> list[datetime]:
        if count <= 1:
            return [start_time]
        total_seconds = (end_time - start_time).total_seconds()
        gap = total_seconds / (count - 1)
        return [start_time + timedelta(seconds=round(index * gap)) for index in range(count)]

    @staticmethod
    def _generate_random_schedule(start_time: datetime, end_time: datetime, count: int) -> list[datetime]:
        if count <= 1 or end_time <= start_time:
            return [start_time]
        total_seconds = max(0, int((end_time - start_time).total_seconds()))
        offsets = sorted(random.randint(0, total_seconds) for _ in range(count))
        return [start_time + timedelta(seconds=offset) for offset in offsets]

    @staticmethod
    def _generate_random_gap_schedule(
        start_time: datetime,
        end_time: datetime,
        count: int,
        min_gap_minutes: int,
        max_gap_minutes: int,
    ) -> list[datetime]:
        if count <= 1 or end_time <= start_time:
            return [start_time]
        min_gap = max(0, int(min_gap_minutes))
        max_gap = max(min_gap, int(max_gap_minutes))
        slots = [start_time]
        current = start_time
        for _index in range(1, count):
            gap = random.randint(min_gap, max_gap) if max_gap > 0 else 0
            current = current + timedelta(minutes=gap)
            if current > end_time:
                break
            slots.append(current)
        return slots

    def _filter_schedule_pairs_by_daily_limit(
        self,
        pairs: list[tuple[str, datetime]],
        daily_limit: int,
    ) -> list[tuple[str, datetime]]:
        counts: dict[tuple[str, object], int] = {}
        filtered: list[tuple[str, datetime]] = []
        for path, slot in pairs:
            account_id = self._upload_manager_video_metadata.get(path, {}).get("account_ids", "") or "-"
            key = (str(account_id).split(",")[0].strip() or "-", slot.date())
            if counts.get(key, 0) >= daily_limit:
                continue
            counts[key] = counts.get(key, 0) + 1
            filtered.append((path, slot))
        return filtered

    @staticmethod
    def _format_schedule_time(value: datetime) -> str:
        return value.strftime("%Y-%m-%d %H:%M")

    def _preview_upload_manager_path(self, path: str) -> None:
        for row in range(self.upload_manager_table.rowCount()):
            item = self.upload_manager_table.item(row, 2)
            row_data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(row_data, dict) and str(row_data.get("path") or "") == path:
                self.upload_manager_table.selectRow(row)
                break
        video_path = Path(path)
        if not video_path.is_file():
            message = f"Video file not found: {video_path}"
            self._log_error(message)
            QMessageBox.warning(self, tr("tiktok_manager.context_preview_video"), message)
            return
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(video_path))):
            self.upload_manager_preview_label.setText(video_path.name or tr("tiktok_manager.preview"))
            self._log_info(f"Opened video preview: {video_path}")
            return
        message = f"Could not open video preview: {video_path}"
        self._log_error(message)
        QMessageBox.warning(self, tr("tiktok_manager.context_preview_video"), message)

    def _open_upload_manager_path_folder(self, path: str) -> None:
        folder = Path(path).parent
        if not folder.is_dir():
            self._log_error(f"Video folder not found: {folder}")
            return
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self._log_info(f"Opened video folder: {folder}")
            return
        self._log_error(f"Could not open video folder: {folder}")

    def _remove_upload_manager_paths(self, paths: list[str]) -> None:
        remove_set = set(self._clean_upload_manager_action_paths(paths))
        if not remove_set:
            return
        if not self._confirm_upload_manager_danger(
            f"Bạn có chắc muốn xóa {len(remove_set)} video khỏi danh sách không?",
            title=tr("tiktok_manager.context_remove_from_list"),
        ):
            self._log_info(f"Remove from list cancelled for {len(remove_set)} video/job(s).")
            return
        self._upload_video_paths = [path for path in self._upload_video_paths if path not in remove_set]
        self._upload_manager_checked_paths.difference_update(remove_set)
        for path in remove_set:
            self._upload_manager_video_metadata.pop(path, None)
        self._render_upload_video_rows()
        self._log_info(f"Removed {len(remove_set)} selected video/job(s) from the list.")

    def _reset_upload_manager_paths(self, paths: list[str]) -> None:
        clean_paths = self._clean_upload_manager_action_paths(paths)
        if not clean_paths:
            return
        if not self._confirm_upload_manager_danger(
            f"Bạn có chắc muốn reset trạng thái / xóa lịch đăng của {len(clean_paths)} video không?",
            title=tr("tiktok_manager.context_reset_status"),
        ):
            self._log_info(f"Reset cancelled for {len(clean_paths)} video/job(s).")
            return
        before = self._snapshot_upload_manager_metadata(clean_paths)
        for path in clean_paths:
            metadata = self._upload_manager_video_metadata.get(path)
            if metadata is not None:
                metadata.pop("schedule", None)
        self._refresh_upload_manager_table()
        self._record_upload_manager_undo("reset status", clean_paths, before)
        self._log_info(f"Reset status for {len(clean_paths)} selected video/job(s).")

    def _metadata_for_upload_path(self, path: str) -> dict[str, str]:
        return self._upload_manager_video_metadata.setdefault(path, {})

    def _bulk_update_upload_paths(
        self,
        updates: dict[str, str],
        *,
        paths: list[str] | None = None,
    ) -> None:
        paths = paths if paths is not None else self._selected_upload_manager_paths()
        paths = list(dict.fromkeys(str(path).strip() for path in paths if str(path).strip()))
        if not paths:
            self._log_error(tr('tiktok_manager.log_select_at_least_one_video_first'))
            return
        before = self._snapshot_upload_manager_metadata(paths)
        for path in paths:
            self._metadata_for_upload_path(path).update(updates)
        self._render_upload_video_rows()
        if self._selected_upload_manager_row() is not None:
            self._on_upload_manager_row_selected()
        fields = ", ".join(sorted(updates))
        self._record_upload_manager_undo(fields, paths, before)
        self._log_info(tr('tiktok_manager.log_updated_selected_videos', count=len(paths), fields=fields))

    def _bulk_set_upload_manager_account(self) -> None:
        account_ids = self._selected_upload_account_ids()
        if not account_ids:
            data = self.upload_manager_detail_account.currentData()
            if data is not None:
                account_ids = [int(data)]
        if not account_ids:
            self._log_error("Select a TikTok account first.")
            return
        self._bulk_update_upload_paths({"account_ids": ",".join(str(value) for value in account_ids)})
        self._log_info(tr('tiktok_manager.log_assigned_accounts_to_selected_videos', accounts=len(account_ids), videos=len(self._selected_upload_manager_paths())))

    def _bulk_set_upload_manager_caption(self) -> None:
        self._open_upload_manager_caption_dialog(self._selected_upload_manager_paths())

    def _bulk_set_upload_manager_hashtags(self) -> None:
        self._open_upload_manager_hashtag_dialog(self._selected_upload_manager_paths())

    def _bulk_set_upload_manager_privacy(self) -> None:
        self._open_upload_manager_privacy_dialog(self._selected_upload_manager_paths())

    def _store_upload_manager_schedule_for_selected(self) -> None:
        schedule_text = self.schedule_time.dateTime().toString("yyyy-MM-dd HH:mm")
        for path in self._selected_upload_manager_paths():
            self._metadata_for_upload_path(path)["schedule"] = schedule_text

    def _schedule_upload_manager(self) -> None:
        self._open_upload_manager_bulk_schedule_dialog(self._selected_upload_manager_paths())

    def _mark_upload_manager_detail_dirty(self) -> None:
        if self._upload_manager_detail_loading:
            return
        self._upload_manager_detail_dirty = True
        if hasattr(self, 'upload_manager_detail_save_status'):
            self.upload_manager_detail_save_status.setText(tr('tiktok_manager.unsaved'))

    def _set_upload_manager_detail_saved(self) -> None:
        self._upload_manager_detail_dirty = False
        if hasattr(self, 'upload_manager_detail_save_status'):
            self.upload_manager_detail_save_status.setText(tr('tiktok_manager.saved'))

    def _upload_manager_detail_updates(self) -> dict[str, str]:
        updates = {
            "caption": self.upload_manager_detail_caption.toPlainText().strip(),
            "hashtags": self.upload_manager_detail_hashtags.text().strip(),
            "privacy": str(self.upload_manager_detail_privacy.currentData() or "public"),
            "schedule": self.upload_manager_detail_schedule.dateTime().toString("yyyy-MM-dd HH:mm"),
        }
        account_id = self.upload_manager_detail_account.currentData()
        if account_id is not None:
            updates["account_ids"] = str(account_id)
        return updates

    def _save_upload_manager_detail_changes(self, path: str | None = None) -> bool:
        target = path or self._upload_manager_detail_path
        if not target:
            self._log_error(tr('tiktok_manager.select_video_before_save_detail'))
            return False
        self._bulk_update_upload_paths(self._upload_manager_detail_updates(), paths=[target])
        self._append_upload_manager_video_log(target, tr('tiktok_manager.save_detail_action'), tr('tiktok_manager.saved_detail_panel_changes'))
        self._set_upload_manager_detail_saved()
        return True

    def _ask_upload_manager_detail_save_before_switch(self) -> str:
        box = QMessageBox(self)
        box.setWindowTitle(tr('tiktok_manager.unsaved_changes_title'))
        box.setText(tr('tiktok_manager.confirm_save_detail_message'))
        save_button = box.addButton(tr('tiktok_manager.confirm_save_detail_save'), QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton(tr('tiktok_manager.confirm_save_detail_discard'), QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton(tr('tiktok_manager.confirm_save_detail_cancel'), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked == save_button:
            return "save"
        if clicked == discard_button:
            return "discard"
        if clicked == cancel_button:
            return "cancel"
        return "cancel"

    def _select_upload_manager_path(self, path: str) -> None:
        table = getattr(self, "upload_manager_table", None)
        if table is None or not path:
            return
        for row in range(table.rowCount()):
            item = table.item(row, 2)
            row_data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(row_data, dict) and str(row_data.get("path") or "") == path:
                self._upload_manager_detail_reselecting = True
                table.selectRow(row)
                self._upload_manager_detail_reselecting = False
                return

    def _selected_upload_manager_row(self) -> dict[str, str] | None:
        table = getattr(self, "upload_manager_table", None)
        if table is None:
            return None
        selected = table.selectionModel().selectedRows()
        if not selected:
            return None
        item = table.item(selected[0].row(), 2)
        row = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return row if isinstance(row, dict) else None

    def _on_upload_manager_row_selected(self) -> None:
        table = getattr(self, "upload_manager_table", None)
        if table is None:
            return
        row = self._selected_upload_manager_row()
        if row is None:
            return
        path = str(row.get("path") or "")
        if (
            self._upload_manager_detail_dirty
            and not self._upload_manager_detail_reselecting
            and self._upload_manager_detail_path
            and self._upload_manager_detail_path != path
        ):
            decision = self._ask_upload_manager_detail_save_before_switch()
            if decision == "save":
                self._save_upload_manager_detail_changes(self._upload_manager_detail_path)
            elif decision == "discard":
                self._set_upload_manager_detail_saved()
            else:
                self._select_upload_manager_path(self._upload_manager_detail_path)
                return
        self._upload_manager_detail_loading = True
        self.upload_manager_file_label.setText(f"{tr('tiktok_manager.col_file')}: {row.get('file') or '-'}")
        self.upload_manager_preview_label.setText(row.get("file") or tr("tiktok_manager.preview"))
        self.upload_manager_detail_caption.setPlainText(str(row.get("caption") or ""))
        self.upload_manager_detail_hashtags.setText(str(row.get("hashtags") or ""))
        account_text = str(row.get("account") or "")
        try:
            account_id = int(account_text.split(",")[0].strip())
        except ValueError:
            account_id = None
        if account_id is not None:
            account_index = self.upload_manager_detail_account.findData(account_id)
            if account_index >= 0:
                self.upload_manager_detail_account.setCurrentIndex(account_index)
        privacy_index = self.upload_manager_detail_privacy.findData(row.get("privacy") or "public")
        self.upload_manager_detail_privacy.setCurrentIndex(privacy_index if privacy_index >= 0 else 0)
        self.upload_manager_detail_status.setText(f"{tr('tiktok_manager.col_status')}: {row.get('status') or '-'}")
        self.upload_manager_detail_log.setPlainText(
            f"{tr('tiktok_manager.col_path')}: {path}\n"
            f"{tr('tiktok_manager.col_last_error')}: {row.get('error') or '-'}\n"
            + "\n".join(self._upload_manager_video_logs.get(path, [])[-8:])
        )
        self._set_upload_manager_detail_locked(self._upload_manager_row_locked(row))
        self._upload_manager_detail_path = path
        display_status, display_status_value = self._upload_manager_display_status(row)
        self.upload_manager_detail_status.setText(f"{tr('tiktok_manager.col_status')}: {display_status}")
        status_color = {
            "ready": "#166534",
            "not_ready": "#92400e",
            "file_error": "#991b1b",
            "account_error": "#9a3412",
        }.get(display_status_value, "")
        self.upload_manager_detail_status.setStyleSheet(f"color: {status_color};" if status_color else "")
        self._upload_manager_detail_loading = False
        self._set_upload_manager_detail_saved()

    def _set_upload_manager_detail_locked(self, locked: bool) -> None:
        self.upload_manager_detail_account.setEnabled(not locked)
        self.upload_manager_detail_schedule.setEnabled(not locked)

    def _build_upload_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        form_card = QFrame()
        form_card.setObjectName("Card")
        form = QFormLayout(form_card)
        self.account_combo = QComboBox()

        account_card = QFrame()
        account_card.setObjectName("Card")
        account_layout = QVBoxLayout(account_card)
        account_filter_row = QHBoxLayout()
        self._upload_group_label = QLabel("Group")
        self.upload_group_filter = QComboBox()
        self.upload_group_filter.currentIndexChanged.connect(
            lambda _index: self._render_upload_account_rows()
        )
        self.select_all_accounts_button = QPushButton("Select All")
        self.select_all_accounts_button.clicked.connect(
            lambda: self._set_upload_accounts_checked(True)
        )
        self.clear_accounts_button = QPushButton("Clear")
        self.clear_accounts_button.clicked.connect(lambda: self._set_upload_accounts_checked(False))
        self.selected_accounts_count = QLabel("0 selected")
        account_filter_row.addWidget(self._upload_group_label)
        account_filter_row.addWidget(self.upload_group_filter, 1)
        account_filter_row.addWidget(self.select_all_accounts_button)
        account_filter_row.addWidget(self.clear_accounts_button)
        account_filter_row.addWidget(self.selected_accounts_count)
        self.upload_accounts_table = QTableWidget(0, 5)
        self.upload_accounts_table.setObjectName("uploadAccountsTable")
        self._configure_table(self.upload_accounts_table)
        self.upload_accounts_table.itemChanged.connect(
            lambda _item: self._update_upload_account_count()
        )
        account_layout.addLayout(account_filter_row)
        account_layout.addWidget(self.upload_accounts_table)
        layout.addWidget(account_card)

        video_card = QFrame()
        video_card.setObjectName("Card")
        video_layout = QVBoxLayout(video_card)
        video_actions = QHBoxLayout()
        self.select_videos_button = QPushButton("Select Videos")
        self.select_videos_button.clicked.connect(self._browse_videos)
        self.select_video_folder_button = QPushButton("Select Folder")
        self.select_video_folder_button.clicked.connect(self._browse_video_folder)
        self.select_all_upload_videos_button = QPushButton("Select All")
        self.select_all_upload_videos_button.clicked.connect(
            lambda: self._set_upload_videos_checked(True)
        )
        self.clear_upload_videos_selection_button = QPushButton("Clear")
        self.clear_upload_videos_selection_button.clicked.connect(
            lambda: self._set_upload_videos_checked(False)
        )
        self.remove_video_button = QPushButton("Remove")
        self.remove_video_button.clicked.connect(self._remove_selected_upload_videos)
        self.clear_videos_button = QPushButton("Clear")
        self.clear_videos_button.clicked.connect(self._clear_upload_videos)
        self.selected_videos_count = QLabel("0 selected")
        video_actions.addWidget(self.select_videos_button)
        video_actions.addWidget(self.select_video_folder_button)
        video_actions.addWidget(self.select_all_upload_videos_button)
        video_actions.addWidget(self.clear_upload_videos_selection_button)
        video_actions.addWidget(self.remove_video_button)
        video_actions.addWidget(self.clear_videos_button)
        video_actions.addStretch(1)
        video_actions.addWidget(self.selected_videos_count)
        self.selected_videos_table = QTableWidget(0, 8)
        self.selected_videos_table.setObjectName("selectedUploadVideosTable")
        self._configure_table(self.selected_videos_table)
        self.selected_videos_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.selected_videos_table.itemChanged.connect(
            lambda _item: self._update_upload_video_count()
        )
        video_layout.addLayout(video_actions)
        video_layout.addWidget(self.selected_videos_table)
        layout.addWidget(video_card)

        self.video_path_edit = QLineEdit()
        video_row = QHBoxLayout()
        video_row.addWidget(self.video_path_edit, 1)
        self.browse_video_button = QPushButton("Browse")
        self.browse_video_button.clicked.connect(self._browse_video)
        video_row.addWidget(self.browse_video_button)
        self.caption_edit = QTextEdit()
        self.caption_edit.setFixedHeight(96)
        self.hashtags_edit = QLineEdit()
        self.hashtags_edit.setPlaceholderText("news, ai, vietnam")
        self.mentions_edit = QLineEdit()
        self.mentions_edit.setPlaceholderText("creator, page")
        self.comments_enabled = QCheckBox("Allow comments")
        self.comments_enabled.setChecked(True)
        self.duet_enabled = QCheckBox("Allow duet")
        self.duet_enabled.setChecked(True)
        self.stitch_enabled = QCheckBox("Allow stitch")
        self.stitch_enabled.setChecked(True)
        self.delete_after_success = QCheckBox("Delete after success")
        self.prevent_duplicates = QCheckBox("Prevent duplicates")
        self.dry_run_checkbox = QCheckBox("Dry run")
        self.max_retries_spin = QSpinBox()
        self.max_retries_spin.setRange(0, 10)
        self.max_retries_spin.setValue(3)
        self.distribution_mode_combo = QComboBox()
        self.distribution_mode_combo.addItem("All accounts", "all_accounts")
        self.distribution_mode_combo.addItem("Round robin", "round_robin")
        self.distribution_mode_combo.addItem(
            "One video / one account",
            "one_video_one_account",
        )
        self.distribution_mode_combo.addItem("Folder per account", "folder_per_account")
        self.distribution_mode_combo.addItem("Random", "random")
        self.distribution_mode_combo.addItem("Custom mapping", "custom")
        self.move_to_uploaded = QCheckBox("Move to Uploaded")
        self.uploaded_dir_edit = QLineEdit()
        self.uploaded_dir_edit.setPlaceholderText("Uploaded folder")
        self.delay_min_spin = QSpinBox()
        self.delay_min_spin.setRange(0, 24 * 60 * 60)
        self.delay_max_spin = QSpinBox()
        self.delay_max_spin.setRange(0, 24 * 60 * 60)
        switches = QHBoxLayout()
        switches.addWidget(self.comments_enabled)
        switches.addWidget(self.duet_enabled)
        switches.addWidget(self.stitch_enabled)
        switches.addWidget(self.delete_after_success)
        switches.addWidget(self.move_to_uploaded)
        switches.addWidget(self.prevent_duplicates)
        switches.addWidget(self.dry_run_checkbox)
        switches.addStretch(1)

        bulk_options = QHBoxLayout()
        self._distribution_label = QLabel("Distribution")
        self._max_retries_label = QLabel("Max retries")
        bulk_options.addWidget(self._distribution_label)
        bulk_options.addWidget(self.distribution_mode_combo, 1)
        bulk_options.addWidget(self._max_retries_label)
        bulk_options.addWidget(self.max_retries_spin)
        bulk_options.addWidget(QLabel("Delay min"))
        bulk_options.addWidget(self.delay_min_spin)
        bulk_options.addWidget(QLabel("Delay max"))
        bulk_options.addWidget(self.delay_max_spin)
        bulk_options.addWidget(self.uploaded_dir_edit, 1)

        self._account_label = QLabel()
        self._video_label = QLabel()
        self._caption_label = QLabel()
        self._hashtags_label = QLabel()
        self._mentions_label = QLabel()
        self._options_label = QLabel()
        form.addRow(self._account_label, self.account_combo)
        form.addRow(self._video_label, video_row)
        form.addRow(self._caption_label, self.caption_edit)
        form.addRow(self._hashtags_label, self.hashtags_edit)
        form.addRow(self._mentions_label, self.mentions_edit)
        form.addRow(self._options_label, switches)
        form.addRow("", bulk_options)
        layout.addWidget(form_card)

        upload_row = QHBoxLayout()
        self.enqueue_button = QPushButton("Add to Queue")
        self.enqueue_button.clicked.connect(self.enqueue_upload)
        self.upload_now_button = QPushButton("Upload Now")
        self.upload_now_button.setObjectName("Primary")
        self.upload_now_button.clicked.connect(self.upload_now)
        upload_row.addWidget(self.enqueue_button)
        upload_row.addWidget(self.upload_now_button)
        upload_row.addStretch(1)
        layout.addLayout(upload_row)

        schedule_card = QFrame()
        schedule_card.setObjectName("Card")
        schedule_form = QFormLayout(schedule_card)
        self.schedule_time = QDateTimeEdit()
        self.schedule_time.setCalendarPopup(True)
        self.schedule_time.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        self.schedule_delay_spin = QSpinBox()
        self.schedule_delay_spin.setRange(0, 24 * 60)
        self.schedule_delay_spin.setValue(15)
        self.schedule_min_account_delay_spin = QSpinBox()
        self.schedule_min_account_delay_spin.setRange(0, 24 * 60)
        self.schedule_min_account_delay_spin.setValue(10)
        self.schedule_button = QPushButton("Schedule")
        self.schedule_button.clicked.connect(self.schedule_upload)
        self._time_label = QLabel()
        self._schedule_delay_label = QLabel("Delay")
        self._schedule_min_account_delay_label = QLabel("Per account")
        schedule_form.addRow(self._time_label, self.schedule_time)
        schedule_form.addRow(self._schedule_delay_label, self.schedule_delay_spin)
        schedule_form.addRow(
            self._schedule_min_account_delay_label,
            self.schedule_min_account_delay_spin,
        )
        schedule_form.addRow("", self.schedule_button)
        layout.addWidget(schedule_card)
        layout.addStretch(1)
        self.tabs.addTab(tab, "Upload")

    def _build_videos_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        actions = QHBoxLayout()
        self.refresh_videos_button = QPushButton("Refresh")
        self.refresh_videos_button.clicked.connect(self.refresh_videos)
        self.import_catalog_files_button = QPushButton("Import Files")
        self.import_catalog_files_button.clicked.connect(self._browse_catalog_videos)
        self.import_catalog_folder_button = QPushButton("Import Folder")
        self.import_catalog_folder_button.clicked.connect(self._browse_catalog_video_folder)
        self.add_catalog_to_upload_button = QPushButton("Add to Upload")
        self.add_catalog_to_upload_button.clicked.connect(
            self.add_selected_catalog_videos_to_upload
        )
        self.select_all_catalog_videos_button = QPushButton("Select All")
        self.select_all_catalog_videos_button.clicked.connect(
            lambda: self._set_catalog_videos_checked(True)
        )
        self.clear_catalog_videos_selection_button = QPushButton("Clear")
        self.clear_catalog_videos_selection_button.clicked.connect(
            lambda: self._set_catalog_videos_checked(False)
        )
        self.remove_catalog_videos_button = QPushButton("Remove")
        self.remove_catalog_videos_button.clicked.connect(self.remove_selected_catalog_videos)
        self.bulk_video_metadata_button = QPushButton("Bulk Metadata")
        self.bulk_video_metadata_button.clicked.connect(self.bulk_edit_videos)
        actions.addWidget(self.refresh_videos_button)
        actions.addWidget(self.import_catalog_files_button)
        actions.addWidget(self.import_catalog_folder_button)
        actions.addWidget(self.add_catalog_to_upload_button)
        actions.addWidget(self.select_all_catalog_videos_button)
        actions.addWidget(self.clear_catalog_videos_selection_button)
        actions.addWidget(self.remove_catalog_videos_button)
        actions.addWidget(self.bulk_video_metadata_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        metadata_row = QHBoxLayout()
        self.video_caption_edit = QLineEdit()
        self.video_caption_edit.setPlaceholderText("Caption")
        self.video_hashtags_edit = QLineEdit()
        self.video_hashtags_edit.setPlaceholderText("Hashtags")
        self.video_mentions_edit = QLineEdit()
        self.video_mentions_edit.setPlaceholderText("Mentions")
        self.video_groups_edit = QLineEdit()
        self.video_groups_edit.setPlaceholderText("Assigned groups")
        metadata_row.addWidget(self.video_caption_edit, 2)
        metadata_row.addWidget(self.video_hashtags_edit, 1)
        metadata_row.addWidget(self.video_mentions_edit, 1)
        metadata_row.addWidget(self.video_groups_edit, 1)
        layout.addLayout(metadata_row)

        self.videos_table = QTableWidget(0, 11)
        self.videos_table.setObjectName("catalogVideosTable")
        self.videos_table.setHorizontalHeaderLabels(
            [
                "Use",
                "ID",
                "File",
                "Path",
                "Status",
                "Groups",
                "Caption",
                "Hashtags",
                "Hash",
                "Size",
                "Last Error",
            ]
        )
        self._configure_table(self.videos_table)
        layout.addWidget(self.videos_table, 1)
        self.tabs.addTab(tab, "Videos")

    def _build_schedule_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        row = QHBoxLayout()
        self.cancel_schedule_button = QPushButton("Cancel Selected")
        self.cancel_schedule_button.clicked.connect(self.cancel_selected_schedule)
        self.select_all_scheduled_button = QPushButton("Select All")
        self.select_all_scheduled_button.clicked.connect(
            lambda: self._set_scheduled_rows_checked(True)
        )
        self.clear_scheduled_selection_button = QPushButton("Clear")
        self.clear_scheduled_selection_button.clicked.connect(
            lambda: self._set_scheduled_rows_checked(False)
        )
        self.refresh_scheduled_button = QPushButton("Refresh")
        self.refresh_scheduled_button.clicked.connect(self.refresh_scheduled)
        self.scheduled_search_edit = QLineEdit()
        self.scheduled_search_edit.setPlaceholderText("Search scheduled jobs")
        self.scheduled_search_edit.textChanged.connect(
            lambda _text: self._reset_upload_page("scheduled")
        )
        row.addWidget(self.cancel_schedule_button)
        row.addWidget(self.select_all_scheduled_button)
        row.addWidget(self.clear_scheduled_selection_button)
        row.addWidget(self.refresh_scheduled_button)
        row.addWidget(self.scheduled_search_edit, 1)
        row.addStretch(1)
        layout.addLayout(row)

        self.scheduled_table = QTableWidget(0, 11)
        self.scheduled_table.setObjectName("scheduledUploadsTable")
        self.scheduled_table.setHorizontalHeaderLabels(
            [
                "ID",
                "Account",
                "Video",
                "Caption",
                "Time",
                "Status",
                "Group",
                "Hash",
                "Delete",
                "Max Retries",
                "Error",
            ]
        )
        self._configure_table(self.scheduled_table)
        install_table_checkboxes(self.scheduled_table)
        layout.addWidget(self.scheduled_table, 1)
        layout.addLayout(self._build_upload_pagination_controls("scheduled"))
        self.tabs.addTab(tab, "Schedule")

    def _build_queue_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        row = QHBoxLayout()
        self.process_due_button = QPushButton("Enqueue Due Scheduled")
        self.process_due_button.clicked.connect(self.enqueue_due)
        self.process_next_button = QPushButton("Process Next")
        self.process_next_button.setObjectName("Primary")
        self.process_next_button.clicked.connect(self.process_next)
        self.process_all_button = QPushButton("Process All")
        self.process_all_button.clicked.connect(self.process_all)
        self.run_parallel_button = QPushButton("Run Parallel")
        self.run_parallel_button.clicked.connect(self.run_parallel)
        self.parallel_count_spin = QSpinBox()
        self.parallel_count_spin.setRange(1, 20)
        self.parallel_count_spin.setValue(2)
        self.pause_queue_button = QPushButton("Pause")
        self.pause_queue_button.clicked.connect(self.pause_queue)
        self.resume_queue_button = QPushButton("Resume")
        self.resume_queue_button.clicked.connect(self.resume_queue)
        self.retry_queue_button = QPushButton("Retry Selected")
        self.retry_queue_button.clicked.connect(self.retry_selected_queue_item)
        self.cancel_queue_button = QPushButton("Cancel Selected")
        self.cancel_queue_button.clicked.connect(self.cancel_selected_queue_item)
        self.select_all_queue_button = QPushButton("Select All")
        self.select_all_queue_button.clicked.connect(
            lambda: self._set_queue_rows_checked(True)
        )
        self.clear_queue_selection_button = QPushButton("Clear")
        self.clear_queue_selection_button.clicked.connect(
            lambda: self._set_queue_rows_checked(False)
        )
        self.refresh_queue_button = QPushButton("Refresh")
        self.refresh_queue_button.clicked.connect(self.refresh_queue)
        self.queue_search_edit = QLineEdit()
        self.queue_search_edit.setPlaceholderText("Search queue")
        self.queue_search_edit.textChanged.connect(lambda _text: self._reset_upload_page("queue"))
        self.queue_status_filter = QComboBox()
        self.queue_status_filter.currentIndexChanged.connect(
            lambda _index: self._reset_upload_page("queue")
        )
        self._populate_upload_status_filter(self.queue_status_filter)
        row.addWidget(self.process_due_button)
        row.addWidget(self.process_next_button)
        row.addWidget(self.process_all_button)
        row.addWidget(self.run_parallel_button)
        row.addWidget(self.parallel_count_spin)
        row.addWidget(self.pause_queue_button)
        row.addWidget(self.resume_queue_button)
        row.addWidget(self.retry_queue_button)
        row.addWidget(self.cancel_queue_button)
        row.addWidget(self.select_all_queue_button)
        row.addWidget(self.clear_queue_selection_button)
        row.addWidget(self.refresh_queue_button)
        row.addWidget(self.queue_search_edit, 1)
        row.addWidget(self.queue_status_filter)
        row.addStretch(1)
        layout.addLayout(row)
        self.queue_table = QTableWidget(0, 15)
        self.queue_table.setObjectName("uploadQueueTable")
        self.queue_table.setHorizontalHeaderLabels(
            [
                "ID",
                "Account",
                "Video",
                "Caption",
                "Status",
                "Retries",
                "Scheduled",
                "Batch",
                "Group",
                "Hash",
                "Post action",
                "Started",
                "Finished",
                "Post URL",
                "Error",
            ]
        )
        self._configure_table(self.queue_table)
        install_table_checkboxes(self.queue_table)
        layout.addWidget(self.queue_table, 1)
        layout.addLayout(self._build_upload_pagination_controls("queue"))
        self.tabs.addTab(tab, "Queue")

    def _build_history_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        row = QHBoxLayout()
        self.refresh_history_button = QPushButton("Refresh")
        self.refresh_history_button.clicked.connect(self.refresh_history)
        self.export_history_button = QPushButton("Export CSV")
        self.export_history_button.clicked.connect(self.export_history_csv)
        self.report_summary_label = QLabel("0 success / 0 failed")
        self.history_search_edit = QLineEdit()
        self.history_search_edit.setPlaceholderText("Search history")
        self.history_search_edit.textChanged.connect(
            lambda _text: self._reset_upload_page("history")
        )
        self.history_status_filter = QComboBox()
        self.history_status_filter.currentIndexChanged.connect(
            lambda _index: self._reset_upload_page("history")
        )
        self._populate_upload_status_filter(self.history_status_filter)
        row.addWidget(self.refresh_history_button)
        row.addWidget(self.export_history_button)
        row.addWidget(self.history_search_edit, 1)
        row.addWidget(self.history_status_filter)
        row.addWidget(self.report_summary_label)
        layout.addLayout(row)
        self.history_table = QTableWidget(0, 8)
        self.history_table.setHorizontalHeaderLabels(
            ["Time", "Account", "Video", "Caption", "Status", "Post URL", "Group", "Hash"]
        )
        self._configure_table(self.history_table)
        layout.addWidget(self.history_table, 1)
        layout.addLayout(self._build_upload_pagination_controls("history"))
        self.tabs.addTab(tab, "History")

    def set_services(
        self,
        *,
        account_repo: Any,
        scheduled_repo: Any,
        queue_repo: Any,
        history_repo: Any,
        auth_service: TikTokAuthService,
        queue_service: Any,
        scheduler_service: Any,
        video_repo: Any | None = None,
        runner: Any | None = None,
    ) -> None:
        self._account_repo = account_repo
        self._scheduled_repo = scheduled_repo
        self._queue_repo = queue_repo
        self._history_repo = history_repo
        self._auth_service = auth_service
        self._queue_service = queue_service
        self._scheduler_service = scheduler_service
        self._video_repo = video_repo
        self._runner = runner
        self._set_actions_enabled(True)
        self._apply_upload_browser_mode()
        if self.is_loaded:
            self.refresh_all()

    def _set_actions_enabled(self, enabled: bool) -> None:
        self._actions_enabled = enabled
        for button in (
            self.new_account_button,
            self.import_accounts_button,
            self.add_group_button,
            self.add_group_filter_button,
            self.save_account_button,
            self.update_account_button,
            self.delete_account_button,
            self.check_account_button,
            self.toggle_account_button,
            self.open_profile_button,
            self.refresh_accounts_button,
            self.select_all_saved_accounts_button,
            self.clear_saved_accounts_button,
            self.browse_cookies_button,
            self.browse_video_button,
            self.select_all_accounts_button,
            self.clear_accounts_button,
            self.select_videos_button,
            self.select_video_folder_button,
            self.select_all_upload_videos_button,
            self.clear_upload_videos_selection_button,
            self.remove_video_button,
            self.clear_videos_button,
            self.refresh_videos_button,
            self.import_catalog_files_button,
            self.import_catalog_folder_button,
            self.add_catalog_to_upload_button,
            self.select_all_catalog_videos_button,
            self.clear_catalog_videos_selection_button,
            self.remove_catalog_videos_button,
            self.bulk_video_metadata_button,
            self.enqueue_button,
            self.upload_now_button,
            self.schedule_button,
            self.cancel_schedule_button,
            self.select_all_scheduled_button,
            self.clear_scheduled_selection_button,
            self.refresh_scheduled_button,
            self.process_due_button,
            self.process_next_button,
            self.process_all_button,
            self.run_parallel_button,
            self.pause_queue_button,
            self.resume_queue_button,
            self.retry_queue_button,
            self.cancel_queue_button,
            self.select_all_queue_button,
            self.clear_queue_selection_button,
            self.refresh_queue_button,
            self.refresh_history_button,
            self.export_history_button,
            self.dry_run_checkbox,
        ):
            button.setEnabled(enabled)
        for button_name in (
            "upload_manager_select_videos_button",
            "upload_manager_select_folder_button",
            "upload_manager_reload_button",
            "upload_manager_add_account_button",
            "upload_manager_set_account_button",
            "upload_manager_set_caption_button",
            "upload_manager_set_hashtags_button",
            "upload_manager_set_privacy_button",
            "upload_manager_import_files_button",
            "upload_manager_import_folder_button",
            "upload_manager_start_button",
            "upload_manager_pause_button",
            "upload_manager_stop_button",
            "upload_manager_export_log_button",
            "upload_manager_refresh_button",
            "select_all_upload_manager_button",
            "clear_upload_manager_selection_button",
        ):
            button = getattr(self, button_name, None)
            if button is not None:
                button.setEnabled(enabled)
        self._sync_gpm_connection_button()
        self._sync_queue_pause_controls()

    def _sync_queue_pause_controls(self) -> None:
        enabled = self._actions_enabled and self._queue_service is not None
        self.process_next_button.setEnabled(enabled and not self._queue_paused)
        self.process_all_button.setEnabled(enabled and not self._queue_paused)
        self.run_parallel_button.setEnabled(
            enabled and not self._queue_paused and self._runner is not None
        )
        self.pause_queue_button.setEnabled(enabled and not self._queue_paused)
        self.resume_queue_button.setEnabled(enabled and self._queue_paused)
        if hasattr(self, "upload_manager_start_button"):
            self.upload_manager_start_button.setEnabled(enabled and not self._queue_paused)
            self.upload_manager_pause_button.setEnabled(enabled and not self._queue_paused)

    def on_first_show(self) -> None:
        self.refresh_all()

    def refresh_all(self) -> None:
        if self._account_repo is None:
            self._log_error("Refresh TikTok data failed: account service is not configured.")
            return
        self._log_info("Refreshing all TikTok tabs.")
        self.refresh_accounts()
        self.refresh_videos()
        self.refresh_scheduled()
        self.refresh_queue()
        self.refresh_history()

    def _log_info(self, message: str) -> None:
        """Write a user-facing info message to both logs and page status."""
        logger.info(message)
        self._append_upload_manager_log(message)
        self.status_message.emit(message)

    def _log_error(self, message: str) -> None:
        """Write a user-facing error message to both logs and page errors."""
        logger.error(message)
        self._append_upload_manager_log(message, is_error=True)
        self.error_message.emit(message)

    def _append_upload_manager_log(self, message: str, *, is_error: bool = False) -> None:
        if not hasattr(self, "upload_manager_log"):
            return
        prefix = "ERROR" if is_error else "INFO"
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {prefix}: {message}"
        self.upload_manager_log.append(line)
        lowered = message.casefold()
        if any(token in lowered for token in ("queue", "upload", "video", "schedule", "job")):
            self.upload_manager_job_log.append(line)
        if any(token in lowered for token in ("account", "@", "cookie", "session")):
            self.upload_manager_account_log.append(line)

    def _run_logged(
        self,
        coro_factory: Any,
        *,
        start: str,
        error_prefix: str,
        on_success: Any,
    ) -> None:
        """Start a worker with clear action start and failure logs."""
        self._log_info(start)
        worker = self._spawn(coro_factory)
        worker.finished_ok.connect(on_success)
        worker.error.connect(
            lambda message, prefix=error_prefix: self._log_error(f"{prefix}: {message}")
        )
        worker.start()

    @staticmethod
    def _account_log_label(account: Any | None) -> str:
        """Return a compact label for account action logs."""
        if account is None:
            return "selected account"
        username = str(getattr(account, "username", "") or "").strip().lstrip("@")
        if username:
            return f"@{username}"
        account_id = getattr(account, "id", None)
        return f"account {account_id}" if account_id is not None else "selected account"

    def _browse_cookies(self) -> None:
        self._log_info("Opening TikTok cookies file picker.")
        path, _ = QFileDialog.getOpenFileName(
            self, "Select TikTok cookies", "", "Cookies (*.json *.txt);;All Files (*)"
        )
        if path:
            self.cookies_path_edit.setText(path)
            self._log_info(f"Selected TikTok cookies file: {path}")
        else:
            self._log_info("TikTok cookies file picker cancelled.")

    def show_cookie_guide(self) -> None:
        dialog = TikTokCookieGuideDialog(self)
        dialog.exec()

    def _browse_video(self) -> None:
        self._log_info("Opening TikTok video file picker.")
        path, _ = QFileDialog.getOpenFileName(
            self, "Select video", "", "Video Files (*.mp4 *.mov *.mkv);;All Files (*)"
        )
        if path:
            self.video_path_edit.setText(path)
            self._add_upload_video_paths([path])
            self._log_info(f"Selected TikTok video file: {path}")
        else:
            self._log_info("TikTok video file picker cancelled.")

    def _browse_videos(self) -> None:
        self._log_info("Opening TikTok multi-video file picker.")
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select videos",
            "",
            "Video Files (*.mp4 *.mov *.mkv);;All Files (*)",
        )
        if paths:
            self._add_upload_video_paths(list(paths))
            self._log_info(f"Selected {len(paths)} TikTok video file(s).")
        else:
            self._log_info("TikTok multi-video file picker cancelled.")

    def _browse_catalog_videos(self) -> None:
        self._log_info("Opening TikTok catalog video file picker.")
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import videos",
            "",
            "Video Files (*.mp4 *.mov *.mkv *.webm *.avi);;All Files (*)",
        )
        if paths:
            self._import_catalog_video_paths(list(paths))
        else:
            self._log_info("TikTok catalog video picker cancelled.")

    def _browse_video_folder(self) -> None:
        self._log_info("Opening TikTok video folder picker.")
        folder = QFileDialog.getExistingDirectory(self, "Select video folder", "")
        if not folder:
            self._log_info("TikTok video folder picker cancelled.")
            return
        extensions = {".mp4", ".mov", ".mkv"}
        paths = [
            str(path)
            for path in sorted(Path(folder).iterdir())
            if path.is_file() and path.suffix.lower() in extensions
        ]
        self._add_upload_video_paths(paths)
        self._log_info(f"Selected {len(paths)} TikTok video(s) from folder: {folder}")

    def _browse_catalog_video_folder(self) -> None:
        self._log_info("Opening TikTok catalog video folder picker.")
        folder = QFileDialog.getExistingDirectory(self, "Import video folder", "")
        if not folder:
            self._log_info("TikTok catalog folder picker cancelled.")
            return
        extensions = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
        paths = [
            str(path)
            for path in sorted(Path(folder).iterdir(), key=lambda item: item.name.lower())
            if path.is_file() and path.suffix.lower() in extensions
        ]
        self._import_catalog_video_paths(paths)

    def prepare_upload_video(self, video_path: str) -> None:
        """Switch to Upload and preselect one rendered video path."""
        path = str(video_path or "").strip()
        if not path:
            self._log_error("Prepare TikTok upload failed: video path is empty.")
            return
        self.tabs.setCurrentIndex(1)
        self.video_path_edit.setText(path)
        self._add_upload_video_paths([path])
        for row in range(self.selected_videos_table.rowCount()):
            item = self.selected_videos_table.item(row, 0)
            if item is None:
                continue
            if str(item.data(Qt.ItemDataRole.UserRole) or "") == path:
                item.setCheckState(Qt.CheckState.Checked)
                self.selected_videos_table.selectRow(row)
                break
        self._update_upload_video_count()
        self._log_info(tr("tiktok_manager.video_preselected", path=path))

    def new_account(self) -> None:
        """Clear account selection and form fields for adding a new account."""
        self.accounts_table.clearSelection()
        selection = self.accounts_table.selectionModel()
        if selection is not None:
            selection.clearCurrentIndex()
        self.username_edit.clear()
        self.display_name_edit.clear()
        self.proxy_edit.clear()
        self.account_group_combo.setEditText("")
        self.sessionid_edit.clear()
        self.cookies_path_edit.clear()
        self._log_info("Cleared TikTok account form for a new account.")

    def add_account_group(self) -> None:
        """Add a group option and select it in the account form."""
        text, ok = QInputDialog.getText(
            self,
            tr("tiktok_manager.add_group"),
            tr("tiktok_manager.group_name"),
        )
        if not ok:
            return
        group = self._normalize_group_name(text)
        if not group:
            return
        self._manual_account_groups.add(group)
        self._sync_account_group_controls()
        self.account_group_combo.setEditText(group)
        self._log_info(f"Added TikTok account group: {group}.")

    def _current_filter_group_name(self) -> str:
        """Return the group name in the filter combo, '' if All/Ungrouped."""
        data = self.account_group_filter.currentData()
        if data in {_GROUP_FILTER_ALL, _GROUP_FILTER_UNGROUPED, None}:
            return ""
        return self._normalize_group_name(data)

    def rename_current_group(self) -> None:
        """Rename the group currently selected in the filter combo."""
        if self._account_repo is None:
            self._log_error("Rename TikTok group failed: account service is not configured.")
            return
        old = self._current_filter_group_name()
        if not old:
            QMessageBox.information(
                self,
                tr("tiktok_manager.rename_group") if hasattr(tr, "__call__") else "Rename group",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả' hay 'Chưa có nhóm').",
            )
            return
        text, ok = QInputDialog.getText(
            self, "Sửa nhóm", "Tên nhóm mới:", QLineEdit.EchoMode.Normal, old
        )
        if not ok:
            return
        new_name = self._normalize_group_name(text)
        if not new_name or new_name == old:
            return
        target_ids = [
            getattr(account, "id", None)
            for account in self._account_rows
            if self._account_group(account) == old
        ]
        target_ids = [aid for aid in target_ids if aid is not None]

        async def _run() -> int:
            for account_id in target_ids:
                await self._account_repo.update(account_id, group_name=new_name)
            return len(target_ids)

        def _after(count: int) -> None:
            self._manual_account_groups.discard(old)
            self._manual_account_groups.add(new_name)
            self.refresh_accounts()
            self._log_info(f"Renamed TikTok group '{old}' to '{new_name}' ({count} account).")

        self._run_logged(
            _run,
            start=f"Renaming TikTok group '{old}' to '{new_name}'.",
            error_prefix="Rename TikTok group failed",
            on_success=_after,
        )

    def delete_current_group(self) -> None:
        """Delete the group currently selected in the filter combo (move accounts to Ungrouped)."""
        if self._account_repo is None:
            self._log_error("Delete TikTok group failed: account service is not configured.")
            return
        old = self._current_filter_group_name()
        if not old:
            QMessageBox.information(
                self,
                "Xoá nhóm",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả' hay 'Chưa có nhóm').",
            )
            return
        target_ids = [
            getattr(account, "id", None)
            for account in self._account_rows
            if self._account_group(account) == old
        ]
        target_ids = [aid for aid in target_ids if aid is not None]
        confirm = QMessageBox.question(
            self,
            "Xoá nhóm",
            f"Xoá nhóm '{old}'? {len(target_ids)} tài khoản sẽ chuyển về 'Chưa có nhóm'.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        async def _run() -> int:
            for account_id in target_ids:
                await self._account_repo.update(account_id, group_name=None)
            return len(target_ids)

        def _after(count: int) -> None:
            self._manual_account_groups.discard(old)
            self.refresh_accounts()
            self._log_info(f"Deleted TikTok group '{old}' ({count} account).")

        self._run_logged(
            _run,
            start=f"Deleting TikTok group '{old}'.",
            error_prefix="Delete TikTok group failed",
            on_success=_after,
        )

    def edit_selected_account(self) -> None:
        """Load the selected account into the form and focus editable fields."""
        if self._selected_account_row() is None:
            self._log_error("Select a TikTok account first.")
            return
        self._load_selected_account_into_form()
        self._log_info("Loaded selected TikTok account into the form.")
        self.display_name_edit.setFocus()

    def import_accounts(self) -> None:
        """Import multiple TikTok accounts from JSON, CSV, or TXT."""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import TikTok accounts",
            "",
            "Account Files (*.json *.csv *.txt);;All Files (*)",
        )
        if path:
            self._import_accounts_from_file(path)

    def _import_accounts_from_file(self, path: str) -> None:
        if self._account_repo is None or self._auth_service is None:
            self._log_error("Import TikTok accounts failed: account service is not configured.")
            return
        records = self._parse_account_import_file(Path(path))
        if not records:
            self._log_error("Import TikTok accounts failed: no valid accounts found.")
            return

        async def _run() -> list[Any]:
            rows: list[Any] = []
            for record in records:
                session = self._session_from_inputs(
                    cookies_path=record.get("cookies_path") or "",
                    sessionid=record.get("sessionid") or "",
                    existing_session_data=None,
                    require_session=False,
                )
                row = await self._account_repo.create(
                    username=str(record["username"]),
                    display_name=record.get("display_name"),
                    group_name=record.get("group_name"),
                    proxy=record.get("proxy"),
                    cookies_path=record.get("cookies_path"),
                    storage_state_path=session.storage_state_path,
                    session_data=session.to_json(),
                    status=self._auth_service.status_for_session(session),
                )
                rows.append(row)
            return rows

        self._run_logged(
            _run,
            start=f"Importing TikTok accounts from {path}.",
            error_prefix="Import TikTok accounts failed",
            on_success=lambda rows: self._after_accounts_imported(len(rows or [])),
        )

    def _after_accounts_imported(self, count: int) -> None:
        self._log_info(f"Imported {count} TikTok account(s).")
        self.refresh_accounts()

    def _parse_account_import_file(self, path: Path) -> list[dict[str, str | None]]:
        suffix = path.suffix.lower()
        if suffix == ".json":
            raw = json.loads(path.read_text(encoding="utf-8"))
            rows = raw.get("accounts", []) if isinstance(raw, dict) else raw
        elif suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        else:
            rows = self._parse_text_account_rows(path)
        return [record for row in rows if (record := self._normalize_import_record(row))]

    def _parse_text_account_rows(self, path: Path) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            parts = [part.strip() for part in text.replace("|", ",").split(",")]
            username = parts[0] if parts else ""
            auth_value = parts[1] if len(parts) > 1 else ""
            record = {
                "username": username,
                "group_name": parts[2] if len(parts) > 2 else "",
                "proxy": parts[3] if len(parts) > 3 else "",
            }
            if auth_value.lower().endswith((".json", ".txt")) or Path(auth_value).exists():
                record["cookies_path"] = auth_value
            else:
                record["sessionid"] = auth_value
            rows.append(record)
        return rows

    def _normalize_import_record(self, row: object) -> dict[str, str | None] | None:
        if not isinstance(row, dict):
            return None
        username = str(row.get("username") or row.get("account") or "").strip().lstrip("@")
        if not username:
            return None
        group_name = self._normalize_group_name(row.get("group_name") or row.get("group"))
        return {
            "username": username,
            "display_name": self._none_if_empty(row.get("display_name") or row.get("name")),
            "group_name": group_name or None,
            "proxy": self._none_if_empty(row.get("proxy")),
            "cookies_path": self._none_if_empty(row.get("cookies_path") or row.get("cookies")),
            "sessionid": self._none_if_empty(row.get("sessionid") or row.get("session_id")),
        }

    @staticmethod
    def _none_if_empty(value: object) -> str | None:
        text = str(value or "").strip()
        return text or None

    def _show_account_context_menu(self, pos: QPoint) -> None:
        """Show add/edit/delete account actions for the right-clicked row."""
        has_account = self._select_account_row_for_context(pos)
        menu = self._build_account_context_menu(has_account=has_account)
        menu.exec(self.accounts_table.viewport().mapToGlobal(pos))

    def _select_account_row_for_context(self, pos: QPoint) -> bool:
        """Select the account row under a context-menu click, if any.

        Right-clicking in the empty space below/between rows used to return
        False here, which disabled every action in the menu — even when the
        user had rows ticked. That looked exactly like "the menu randomly
        stops working". Now we also report True if anything is already
        checked/highlighted so the menu stays usable.
        """
        row = self.accounts_table.rowAt(pos.y())
        if row >= 0:
            # Don't overwrite existing checkbox-based selection — checked rows
            # are the source of truth for the action handlers.
            from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
                checked_table_rows,
            )

            if not checked_table_rows(self.accounts_table):
                self.accounts_table.selectRow(row)
            return True
        return self.accounts_table.rowCount() > 0 and bool(
            self._checked_or_selected_accounts()
            if hasattr(self, "_checked_or_selected_accounts")
            else self.accounts_table.selectionModel().selectedRows()
        )

    def _build_account_context_menu(self, *, has_account: bool) -> QMenu:
        """Build the Accounts table context menu."""
        menu = QMenu(self)
        new_action = menu.addAction(tr("tiktok_manager.new_account"))
        new_action.triggered.connect(self.new_account)
        menu.addSeparator()

        select_all_action = menu.addAction(tr("tiktok_manager.select_all"))
        select_all_action.setEnabled(self.accounts_table.rowCount() > 0)
        select_all_action.triggered.connect(lambda: self._set_saved_accounts_checked(True))
        clear_selection_action = menu.addAction(tr("tiktok_manager.clear_selection"))
        clear_selection_action.setEnabled(self.accounts_table.rowCount() > 0)
        clear_selection_action.triggered.connect(lambda: self._set_saved_accounts_checked(False))
        menu.addSeparator()

        update_action = menu.addAction(tr("tiktok_manager.update_selected"))
        update_action.triggered.connect(self.update_selected_account)
        delete_action = menu.addAction(tr("tiktok_manager.delete_selected"))
        delete_action.triggered.connect(self.delete_selected_account)
        check_action = menu.addAction(tr("tiktok_manager.check_session"))
        check_action.triggered.connect(self.check_selected_account)
        toggle_action = menu.addAction(tr("tiktok_manager.toggle_enabled"))
        toggle_action.triggered.connect(self.toggle_selected_accounts)
        open_profile_action = menu.addAction(tr("tiktok_manager.open_profile"))
        open_profile_action.triggered.connect(self.open_selected_profile)

        move_menu = menu.addMenu(tr("tiktok_manager.move_group"))
        ungrouped_action = move_menu.addAction(tr("tiktok_manager.ungrouped"))
        ungrouped_action.triggered.connect(
            lambda _checked=False: self._move_selected_account_to_group(None)
        )
        for group in self._known_account_groups():
            group_action = move_menu.addAction(group)
            group_action.triggered.connect(
                lambda _checked=False, name=group: self._move_selected_account_to_group(name)
            )
        move_menu.addSeparator()
        new_group_action = move_menu.addAction(tr("tiktok_manager.new_group"))
        new_group_action.triggered.connect(self._move_selected_account_to_new_group)

        for action in (
            update_action,
            delete_action,
            check_action,
            toggle_action,
            open_profile_action,
        ):
            action.setEnabled(has_account)
        move_menu.setEnabled(has_account)
        return menu

    def _move_selected_account_to_new_group(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            tr("tiktok_manager.move_group"),
            tr("tiktok_manager.group_name"),
        )
        if not ok:
            return
        group = self._normalize_group_name(text)
        if group:
            self._move_selected_account_to_group(group)

    def _move_selected_account_to_group(self, group_name: str | None) -> None:
        """Move the selected account into a group."""
        if self._account_repo is None:
            self._log_error("Move TikTok account group failed: account service is not configured.")
            return
        account_id = self._selected_table_account_id()
        if account_id is None:
            self._log_error("Select a TikTok account first.")
            return
        group = self._normalize_group_name(group_name)
        label = self._account_log_label(self._selected_account_row())

        async def _run() -> Any:
            return await self._account_repo.update(account_id, group_name=group or None)

        self._run_logged(
            _run,
            start=f"Moving TikTok account {label} to group {group or 'Ungrouped'}.",
            error_prefix=f"Move TikTok account {label} group failed",
            on_success=lambda _row, account_label=label, target=group: (
                self._after_account_group_changed(account_label, target)
            ),
        )

    def _after_account_group_changed(self, account_label: str, group_name: str) -> None:
        target = group_name or tr("tiktok_manager.ungrouped")
        self._log_info(f"Moved TikTok account {account_label} to group {target}.")
        self.refresh_accounts()

    def save_account(self) -> None:
        if self._account_repo is None or self._auth_service is None:
            self._log_error("Save TikTok account failed: account service is not configured.")
            return
        username = self.username_edit.text().strip().lstrip("@")
        if not username:
            self._log_error("TikTok username is required.")
            return
        cookies_path = self.cookies_path_edit.text().strip()
        sessionid = self.sessionid_edit.text().strip()
        display_name = self.display_name_edit.text().strip() or None
        group_name = self._normalize_group_name(self.account_group_combo.currentText()) or None
        profile_key = self.profile_key_edit.text().strip() or None
        daily_post_limit = int(self.daily_limit_spin.value())
        proxy = self.proxy_edit.text().strip() or None

        async def _save() -> Any:
            session = self._session_from_inputs(
                cookies_path=cookies_path,
                sessionid=sessionid,
                existing_session_data=None,
                require_session=True,
            )
            return await self._account_repo.create(
                username=username,
                display_name=display_name,
                group_name=group_name,
                profile_key=profile_key,
                daily_post_limit=daily_post_limit,
                proxy=proxy,
                cookies_path=cookies_path or None,
                storage_state_path=session.storage_state_path,
                session_data=session.to_json(),
                status=self._auth_service.status_for_session(session),
            )

        def _on_save_success(row: Any) -> None:
            self._after_account_saved(username)
            if row:
                self.open_selected_profile(False, account=row)

        self._run_logged(
            _save,
            start=f"Saving TikTok account @{username}.",
            error_prefix=f"Save TikTok account @{username} failed",
            on_success=_on_save_success,
        )

    def _after_account_saved(self, username: str = "") -> None:
        suffix = f" @{username}" if username else ""
        self._log_info(f"TikTok account saved{suffix}.")
        self.sessionid_edit.clear()
        self.refresh_accounts()

    def refresh_accounts(self) -> None:
        if self._account_repo is None:
            self._log_error("Load TikTok accounts failed: account service is not configured.")
            return
        self._run_logged(
            self._load_accounts_with_stats,
            start="Loading TikTok accounts.",
            error_prefix="Load TikTok accounts failed",
            on_success=self._after_accounts_loaded,
        )

    async def _load_accounts_with_stats(self) -> list[Any]:
        """Load accounts and attach today's successful post count when available."""
        assert self._account_repo is not None
        list_with_today_counts = getattr(self._account_repo, "list_with_today_counts", None)
        if callable(list_with_today_counts):
            now = datetime.now().astimezone()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            rows = await list_with_today_counts(start, start + timedelta(days=1))
            accounts: list[Any] = []
            for account, posts_today in rows:
                account.posts_today = int(posts_today or 0)
                accounts.append(account)
            return accounts
        return await self._account_repo.list(order_by="created_at", descending=True)

    def _after_accounts_loaded(self, rows: object) -> None:
        self._apply_accounts(rows)
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Loaded {count} TikTok account(s).")

    def refresh_videos(self) -> None:
        if self._video_repo is None:
            self._apply_videos([])
            return
        self._run_logged(
            lambda: self._video_repo.list(order_by="created_at", descending=True),
            start="Loading imported TikTok videos.",
            error_prefix="Load imported TikTok videos failed",
            on_success=self._after_videos_loaded,
        )

    def _after_videos_loaded(self, rows: object) -> None:
        self._apply_videos(rows)
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Loaded {count} imported TikTok video(s).")

    def _import_catalog_video_paths(self, paths: list[str]) -> None:
        """Persist selected local files into the imported-video catalog."""
        if self._video_repo is None:
            self._log_error("Import TikTok videos failed: video catalog service is not configured.")
            return
        unique_paths = list(dict.fromkeys(str(path).strip() for path in paths if str(path).strip()))
        if not unique_paths:
            self._log_error("Select at least one TikTok video to import.")
            return

        async def _run() -> list[Any]:
            rows: list[Any] = []
            for path in unique_paths:
                file_path = Path(path)
                rows.append(
                    await self._video_repo.upsert_imported(
                        file_path=str(file_path),
                        video_hash=self._safe_file_hash(file_path),
                        file_size=file_path.stat().st_size if file_path.is_file() else 0,
                    )
                )
            return rows

        self._run_logged(
            _run,
            start=f"Importing {len(unique_paths)} TikTok video(s).",
            error_prefix="Import TikTok videos failed",
            on_success=lambda rows: self._after_catalog_videos_imported(len(rows or [])),
        )

    def _after_catalog_videos_imported(self, count: int) -> None:
        self._log_info(f"Imported {count} TikTok video(s).")
        self.refresh_videos()

    def _apply_videos(self, rows: object) -> None:
        videos = rows if isinstance(rows, list) else []
        self._video_rows = list(videos)
        for video in self._video_rows:
            self._remember_catalog_video_metadata(video)
        if not hasattr(self, "videos_table"):
            return
        self.videos_table.setRowCount(len(self._video_rows))
        for row_index, video in enumerate(self._video_rows):
            video_id = int(getattr(video, "id", 0) or 0)
            status = getattr(
                getattr(video, "status", None),
                "label",
                getattr(video, "status", ""),
            )
            values = (
                "",
                video_id,
                getattr(video, "file_name", "") or Path(str(getattr(video, "file_path", ""))).name,
                getattr(video, "file_path", "") or "",
                str(status),
                self._groups_label(getattr(video, "assigned_groups", [])),
                getattr(video, "caption", "") or "",
                getattr(video, "hashtags", "") or "",
                getattr(video, "video_hash", "") or "",
                getattr(video, "file_size", "") or "",
                getattr(video, "last_error", "") or "",
            )
            for col, value in enumerate(values):
                if col == 0:
                    self.videos_table.setItem(row_index, col, self._check_item(False, video_id))
                else:
                    self.videos_table.setItem(row_index, col, QTableWidgetItem(str(value)))
        self._refresh_upload_manager_table()
        self._refresh_upload_manager_summary()

    def _selected_catalog_videos(self) -> list[Any]:
        """Return checked imported-video rows from the catalog table."""
        checked_ids = set(self._selected_catalog_video_ids())
        if checked_ids:
            return [
                video
                for video in self._video_rows
                if int(getattr(video, "id", 0) or 0) in checked_ids
            ]
        selected_rows = {
            index.row() for index in self.videos_table.selectionModel().selectedRows()
        }
        return [
            video
            for row, video in enumerate(self._video_rows)
            if row in selected_rows
        ]

    def _selected_catalog_video_ids(self) -> list[int]:
        """Return checked imported-video ids from the catalog table."""
        video_ids: list[int] = []
        for row in range(self.videos_table.rowCount()):
            item = self.videos_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            try:
                video_id = int(item.data(Qt.ItemDataRole.UserRole))
            except (TypeError, ValueError):
                continue
            if video_id:
                video_ids.append(video_id)
        if video_ids:
            return video_ids
        for index in self.videos_table.selectionModel().selectedRows():
            item = self.videos_table.item(index.row(), 0)
            if item is None:
                continue
            try:
                video_id = int(item.data(Qt.ItemDataRole.UserRole))
            except (TypeError, ValueError):
                continue
            if video_id:
                video_ids.append(video_id)
        return video_ids

    def _remember_catalog_video_metadata(self, video: object) -> None:
        path = str(getattr(video, "file_path", "") or "").strip()
        if not path:
            return
        self._catalog_video_metadata[path] = {
            "video_id": int(getattr(video, "id", 0) or 0) or None,
            "caption": str(getattr(video, "caption", "") or ""),
            "hashtags": str(getattr(video, "hashtags", "") or ""),
            "mentions": str(getattr(video, "mentions", "") or ""),
            "assigned_groups": self._parse_group_list(
                getattr(video, "assigned_groups", [])
            ),
        }

    @staticmethod
    def _safe_file_hash(path: Path) -> str | None:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as file_obj:
            for chủnk in iter(lambda: file_obj.read(1024 * 1024), b""):
                digest.update(chủnk)
        return digest.hexdigest()

    @staticmethod
    def _parse_group_list(value: object) -> list[str]:
        if isinstance(value, list):
            raw_values = value
        else:
            raw_values = str(value or "").replace(";", ",").split(",")
        groups: list[str] = []
        seen: set[str] = set()
        for raw in raw_values:
            group = " ".join(str(raw or "").split())
            key = group.casefold()
            if not group or key in seen:
                continue
            seen.add(key)
            groups.append(group)
        return groups

    def add_selected_catalog_videos_to_upload(self) -> None:
        """Add checked imported catalog videos to the upload selection."""
        videos = self._selected_catalog_videos()
        if not videos:
            self._log_error("Select at least one imported TikTok video first.")
            return
        paths: list[str] = []
        for video in videos:
            self._remember_catalog_video_metadata(video)
            path = str(getattr(video, "file_path", "") or "").strip()
            if path:
                paths.append(path)
        self._add_upload_video_paths(paths)
        self.tabs.setCurrentIndex(1)
        self._log_info(f"Added {len(paths)} imported TikTok video(s) to Upload.")

    def bulk_edit_videos(self) -> None:
        """Apply bulk caption, hashtag, mention, and group metadata to checked videos."""
        if self._video_repo is None:
            self._log_error(
                "Update TikTok video metadata failed: video catalog service is not configured."
            )
            return
        video_ids = self._selected_catalog_video_ids()
        if not video_ids:
            self._log_error("Select at least one imported TikTok video first.")
            return
        fields: dict[str, object] = {}
        caption = self.video_caption_edit.text().strip()
        hashtags = self.video_hashtags_edit.text().strip()
        mentions = self.video_mentions_edit.text().strip()
        groups = self._parse_group_list(self.video_groups_edit.text())
        if caption:
            fields["caption"] = caption
        if hashtags:
            fields["hashtags"] = hashtags
        if mentions:
            fields["mentions"] = mentions
        if groups:
            fields["assigned_groups"] = groups
        if not fields:
            self._log_error("Enter caption, hashtags, mentions, or groups to apply.")
            return

        async def _run() -> int:
            return int(await self._video_repo.bulk_update_metadata(video_ids, **fields))

        self._run_logged(
            _run,
            start=f"Updating metadata for {len(video_ids)} TikTok video(s).",
            error_prefix="Update TikTok video metadata failed",
            on_success=lambda count: self._after_catalog_video_metadata_updated(int(count or 0)),
        )

    def _after_catalog_video_metadata_updated(self, count: int) -> None:
        self._log_info(f"Updated metadata for {count} TikTok video(s).")
        self.refresh_videos()

    def remove_selected_catalog_videos(self) -> None:
        """Remove checked imported videos from the persistent catalog."""
        if self._video_repo is None:
            self._log_error("Remove TikTok videos failed: video catalog service is not configured.")
            return
        video_ids = self._selected_catalog_video_ids()
        if not video_ids:
            self._log_error("Select at least one imported TikTok video first.")
            return
        delete = getattr(self._video_repo, "delete", None)
        if delete is None:
            self._log_error("Remove TikTok videos failed: video catalog cannot delete rows.")
            return

        async def _run() -> int:
            removed = 0
            for video_id in video_ids:
                if await delete(video_id):
                    removed += 1
            return removed

        self._run_logged(
            _run,
            start=f"Removing {len(video_ids)} imported TikTok video(s).",
            error_prefix="Remove TikTok videos failed",
            on_success=lambda count: self._after_catalog_videos_removed(int(count or 0)),
        )

    def _after_catalog_videos_removed(self, count: int) -> None:
        self._log_info(f"Removed {count} imported TikTok video(s).")
        self.refresh_videos()

    def _apply_accounts(self, rows: object) -> None:
        accounts = rows if isinstance(rows, list) else []
        self._account_rows = list(accounts)
        self._sync_account_group_controls()
        self._render_account_rows()
        self._refresh_upload_manager_table()
        self._refresh_upload_manager_summary()

    def _render_account_rows(self) -> None:
        accounts = self._filtered_account_rows()
        self.accounts_table.setRowCount(len(accounts))
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in self._account_rows:
            account_id = int(getattr(account, "id", 0) or 0)
            username = str(getattr(account, "username", "") or "")
            group = self._account_group(account)
            label = f"{group} / @{username}" if group else f"@{username}"
            self.account_combo.addItem(label, account_id)
        self.account_combo.blockSignals(False)
        self._render_upload_account_rows()

        for row_index, account in enumerate(accounts):
            account_id = int(getattr(account, "id", 0) or 0)
            username = str(getattr(account, "username", "") or "")
            display = str(getattr(account, "display_name", "") or "")
            group = self._account_group(account)
            login_status = getattr(
                getattr(account, "status", None),
                "label",
                getattr(account, "status", ""),
            )
            proxy = str(getattr(account, "proxy", "") or "")
            profile_key = str(getattr(account, "profile_key", "") or "")
            values = (
                "",
                account_id,
                username,
                display,
                group,
                str(login_status),
                self._account_session_label(account),
                getattr(account, "last_post_at", "") or "",
                getattr(account, "total_posts", 0) or 0,
                getattr(account, "posts_today", 0) or 0,
                getattr(account, "daily_post_limit", 0) or 0,
                self._bool_label(getattr(account, "is_enabled", True)),
                profile_key,
                proxy,
                getattr(account, "last_error", "") or "",
            )
            for col, value in enumerate(values):
                if col == 0:
                    self.accounts_table.setItem(
                        row_index,
                        col,
                        self._check_item(False, account_id),
                    )
                else:
                    self.accounts_table.setItem(row_index, col, QTableWidgetItem(str(value)))
        self._refresh_upload_manager_account_choices()

    def _refresh_upload_manager_account_choices(self) -> None:
        combo = getattr(self, "upload_manager_detail_account", None)
        if combo is None:
            return
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for account in self._account_rows:
            account_id = int(getattr(account, "id", 0) or 0)
            username = str(getattr(account, "username", "") or "")
            group = self._account_group(account)
            label = f"{group} / @{username}" if group else f"@{username}"
            combo.addItem(label, account_id)
        if current is not None:
            for index in range(combo.count()):
                if combo.itemData(index) == current:
                    combo.setCurrentIndex(index)
                    break
        combo.blockSignals(False)

    def _account_session_label(self, account: object) -> str:
        if getattr(account, "cookies_path", None):
            return "cookie"
        if getattr(account, "storage_state_path", None):
            return "storage"
        session = TikTokSession.from_json(getattr(account, "session_data", None))
        if session.sessionid:
            return "sessionid"
        if session.cookies:
            return "cookies"
        return "-"

    def _filtered_account_rows(self) -> list[Any]:
        selected = self.account_group_filter.currentData()
        if selected == _GROUP_FILTER_UNGROUPED:
            return [account for account in self._account_rows if not self._account_group(account)]
        if selected and selected != _GROUP_FILTER_ALL:
            return [
                account
                for account in self._account_rows
                if self._account_group(account) == str(selected)
            ]
        return list(self._account_rows)

    def _filtered_upload_account_rows(self) -> list[Any]:
        selected = self.upload_group_filter.currentData()
        if selected == _GROUP_FILTER_UNGROUPED:
            return [account for account in self._account_rows if not self._account_group(account)]
        if selected and selected != _GROUP_FILTER_ALL:
            return [
                account
                for account in self._account_rows
                if self._account_group(account) == str(selected)
            ]
        return list(self._account_rows)

    def _render_upload_account_rows(self) -> None:
        if not hasattr(self, "upload_accounts_table"):
            return
        selected_ids = set(self._selected_upload_account_ids())
        accounts = self._filtered_upload_account_rows()
        self.upload_accounts_table.blockSignals(True)
        self.upload_accounts_table.setRowCount(len(accounts))
        for row_index, account in enumerate(accounts):
            account_id = int(getattr(account, "id", 0) or 0)
            username = str(getattr(account, "username", "") or "")
            group = self._account_group(account)
            is_enabled = bool(getattr(account, "is_enabled", True))
            check_item = self._check_item(account_id in selected_ids, account_id)
            self.upload_accounts_table.setItem(row_index, 0, check_item)
            self.upload_accounts_table.setItem(
                row_index,
                1,
                QTableWidgetItem(str(account_id)),
            )
            self.upload_accounts_table.setItem(
                row_index,
                2,
                QTableWidgetItem(f"@{username}"),
            )
            self.upload_accounts_table.setItem(row_index, 3, QTableWidgetItem(group))
            self.upload_accounts_table.setItem(
                row_index,
                4,
                QTableWidgetItem(self._bool_label(is_enabled)),
            )
        self.upload_accounts_table.blockSignals(False)
        self._update_upload_account_count()
        self._refresh_upload_manager_summary()

    def _set_saved_accounts_checked(self, checked: bool) -> None:
        set_table_checkboxes(self.accounts_table, checked)

    def _set_upload_accounts_checked(self, checked: bool) -> None:
        self.upload_accounts_table.blockSignals(True)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.upload_accounts_table.rowCount()):
            item = self.upload_accounts_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self.upload_accounts_table.blockSignals(False)
        self._update_upload_account_count()

    def _set_catalog_videos_checked(self, checked: bool) -> None:
        set_table_checkboxes(self.videos_table, checked)

    def _set_scheduled_rows_checked(self, checked: bool) -> None:
        set_table_checkboxes(self.scheduled_table, checked)

    def _set_queue_rows_checked(self, checked: bool) -> None:
        set_table_checkboxes(self.queue_table, checked)

    def _set_upload_videos_checked(self, checked: bool) -> None:
        set_table_checkboxes(self.selected_videos_table, checked)
        paths = self._paths_from_checkable_table(self.selected_videos_table)
        if checked:
            self._upload_manager_checked_paths.update(paths)
        else:
            self._upload_manager_checked_paths.difference_update(paths)
        self._refresh_upload_manager_table()
        self._update_upload_video_count()

    def _set_upload_manager_paths_checked(self, paths: list[str], checked: bool) -> int:
        clean_paths = {str(path).strip() for path in paths if str(path).strip()}
        if not clean_paths:
            return 0
        if checked:
            self._upload_manager_checked_paths.update(clean_paths)
        else:
            self._upload_manager_checked_paths.difference_update(clean_paths)
        table = getattr(self, 'upload_manager_table', None)
        if table is not None:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            table.blockSignals(True)
            try:
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is None:
                        continue
                    row_data = item.data(Qt.ItemDataRole.UserRole)
                    path = str(row_data.get('path') or '') if isinstance(row_data, dict) else str(row_data or '')
                    if path in clean_paths:
                        item.setCheckState(state)
            finally:
                table.blockSignals(False)
        self._sync_selected_upload_video_checks(self._upload_manager_checked_paths)
        self._update_upload_video_count()
        self._refresh_upload_manager_summary()
        return len(clean_paths)

    def _set_upload_manager_rows_checked(self, checked: bool) -> None:
        table = getattr(self, "upload_manager_table", None)
        if table is None:
            return
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        paths: set[str] = set()
        table.blockSignals(True)
        try:
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is None or item.data(Qt.ItemDataRole.CheckStateRole) is None:
                    continue
                row_data = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(row_data, dict):
                    path = str(row_data.get("path") or "")
                else:
                    path = str(row_data or "")
                if path:
                    paths.add(path)
                item.setCheckState(state)
        finally:
            table.blockSignals(False)
        if checked:
            self._upload_manager_checked_paths.update(paths)
        else:
            self._upload_manager_checked_paths.difference_update(paths)
        self._sync_selected_upload_video_checks(self._upload_manager_checked_paths)
        self._update_upload_video_count()
        self._refresh_upload_manager_summary()
        action = tr('tiktok_manager.log_selected_action') if checked else tr('tiktok_manager.log_cleared_action')
        self._log_info(f'{action} {len(paths)} visible video/job(s).')

    def _set_highlighted_upload_manager_rows_checked(self, checked: bool) -> None:
        paths = self._upload_manager_paths_from_selected_rows()
        if not paths:
            self._log_error(tr('tiktok_manager.log_select_highlighted_first'))
            return
        count = self._set_upload_manager_paths_checked(paths, checked)
        action = tr('tiktok_manager.log_selected_action') if checked else tr('tiktok_manager.log_cleared_action')
        self._log_info(f'{action} {count} highlighted video/job(s).')

    @staticmethod
    def _paths_from_checkable_table(table: QTableWidget) -> set[str]:
        paths: set[str] = set()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None or item.data(Qt.ItemDataRole.CheckStateRole) is None:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if path:
                paths.add(path)
        return paths

    def _selected_upload_account_ids(self) -> list[int]:
        account_ids: list[int] = []
        for row in range(self.upload_accounts_table.rowCount()):
            item = self.upload_accounts_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            try:
                account_id = int(item.data(Qt.ItemDataRole.UserRole))
            except (TypeError, ValueError):
                continue
            account = self._account_by_id(account_id)
            if account is not None and not bool(getattr(account, "is_enabled", True)):
                continue
            account_ids.append(account_id)
        return account_ids

    def _selected_upload_account_ids_from_metadata(self, video_paths: list[str]) -> list[int]:
        seen: set[int] = set()
        account_ids: list[int] = []
        for path in video_paths:
            raw = self._upload_manager_video_metadata.get(path, {}).get("account_ids", "")
            for account_id in self._parse_account_ids(raw):
                if account_id in seen:
                    continue
                account = self._account_by_id(account_id)
                if account is not None and not bool(getattr(account, "is_enabled", True)):
                    continue
                seen.add(account_id)
                account_ids.append(account_id)
        return account_ids

    def _update_upload_account_count(self) -> None:
        count = len(self._selected_upload_account_ids())
        self.selected_accounts_count.setText(tr("tiktok_manager.selected_count", count=count))
        self._refresh_upload_manager_summary()

    def _add_upload_video_paths(self, paths: list[str]) -> None:
        existing = set(self._upload_video_paths)
        for raw_path in paths:
            path = str(raw_path).strip()
            if not path or path in existing:
                continue
            self._check_upload_video_file_on_add(path)
            self._upload_video_paths.append(path)
            self._upload_manager_checked_paths.add(path)
            existing.add(path)
        if self._upload_video_paths and not self.video_path_edit.text().strip():
            self.video_path_edit.setText(self._upload_video_paths[0])
        self._render_upload_video_rows()

    def _check_upload_video_file_on_add(self, path: str) -> None:
        file_path = Path(path)
        allowed_suffixes = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}
        if not file_path.is_file():
            self._append_upload_manager_video_log(path, "file check", "File video không tồn tại.")
            self._log_error(f"Video file not found: {path}")
            return
        try:
            size = file_path.stat().st_size
        except OSError as exc:
            self._append_upload_manager_video_log(path, "file check", f"File video không đọc được: {exc}.")
            self._log_error(f"Video file is not readable: {path}: {exc}")
            return
        if size <= 0:
            self._append_upload_manager_video_log(path, "file check", "File video rỗng hoặc lỗi.")
            self._log_error(f"Video file is empty: {path}")
        if file_path.suffix.lower() not in allowed_suffixes:
            self._append_upload_manager_video_log(path, "file check", "Định dạng video có thể chưa được hỗ trợ.")
            self._log_error(f"Unsupported video extension: {path}")

    def _render_upload_video_rows(self) -> None:
        selected_paths = set(self._selected_upload_video_paths())
        row_data = self._upload_video_row_data(selected_only=False)
        self.selected_videos_table.blockSignals(True)
        self.selected_videos_table.setRowCount(len(self._upload_video_paths))
        for row_index, video_path in enumerate(self._upload_video_paths):
            path = Path(video_path)
            checked = not selected_paths or video_path in selected_paths
            metadata = row_data.get(video_path, {})
            self.selected_videos_table.setItem(
                row_index,
                0,
                self._check_item(checked, video_path),
            )
            self.selected_videos_table.setItem(row_index, 1, self._readonly_item(path.name))
            self.selected_videos_table.setItem(row_index, 2, self._readonly_item(video_path))
            self.selected_videos_table.setItem(
                row_index,
                3,
                self._readonly_item(self._format_file_size(path)),
            )
            self.selected_videos_table.setItem(
                row_index,
                4,
                self._editable_item(metadata.get("account_ids", "")),
            )
            self.selected_videos_table.setItem(
                row_index,
                5,
                self._editable_item(metadata.get("caption", "")),
            )
            self.selected_videos_table.setItem(
                row_index,
                6,
                self._editable_item(metadata.get("hashtags", "")),
            )
            self.selected_videos_table.setItem(
                row_index,
                7,
                self._editable_item(metadata.get("mentions", "")),
            )
        self.selected_videos_table.blockSignals(False)
        self._update_upload_video_count()
        self._refresh_upload_manager_table()
        self._refresh_upload_manager_summary()

    def _selected_upload_video_paths(self) -> list[str]:
        paths: list[str] = []
        for row in range(self.selected_videos_table.rowCount()):
            item = self.selected_videos_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if path:
                paths.append(path)
        return paths

    def _upload_video_row_data(self, *, selected_only: bool) -> dict[str, dict[str, str]]:
        data: dict[str, dict[str, str]] = {}
        if not selected_only:
            for video_path in self._upload_video_paths:
                metadata = self._catalog_video_metadata.get(video_path, {})
                manager_metadata = self._upload_manager_video_metadata.get(video_path, {})
                data[video_path] = {
                    "account_ids": str(manager_metadata.get("account_ids", "") or ""),
                    "caption": str(manager_metadata.get("caption", metadata.get("caption", "")) or ""),
                    "hashtags": str(manager_metadata.get("hashtags", metadata.get("hashtags", "")) or ""),
                    "mentions": str(metadata.get("mentions", "") or ""),
                    "privacy": str(manager_metadata.get("privacy", "public") or "public"),
                    "schedule": str(manager_metadata.get("schedule", "") or ""),
                }
        for row in range(self.selected_videos_table.rowCount()):
            check_item = self.selected_videos_table.item(row, 0)
            if check_item is None:
                continue
            if selected_only and check_item.checkState() != Qt.CheckState.Checked:
                continue
            path = str(check_item.data(Qt.ItemDataRole.UserRole) or "")
            if not path:
                path_item = self.selected_videos_table.item(row, 2)
                path = path_item.text().strip() if path_item is not None else ""
            if not path:
                continue
            existing = data.get(path, {})
            manager_metadata = self._upload_manager_video_metadata.get(path, {})
            account_ids = self._table_text(self.selected_videos_table, row, 4) or str(
                manager_metadata.get("account_ids", existing.get("account_ids", "")) or ""
            )
            caption = self._table_text(self.selected_videos_table, row, 5) or str(
                manager_metadata.get("caption", existing.get("caption", "")) or ""
            )
            hashtags = self._table_text(self.selected_videos_table, row, 6) or str(
                manager_metadata.get("hashtags", existing.get("hashtags", "")) or ""
            )
            data[path] = {
                "account_ids": account_ids,
                "caption": caption,
                "hashtags": hashtags,
                "mentions": self._table_text(self.selected_videos_table, row, 7),
                "privacy": str(manager_metadata.get("privacy", existing.get("privacy", "public")) or "public"),
                "schedule": str(manager_metadata.get("schedule", existing.get("schedule", "")) or ""),
            }
        return data

    def _selected_upload_video_ids_by_path(self) -> dict[str, int]:
        mapping: dict[str, int] = {}
        for path in self._selected_upload_video_paths():
            video_id = self._catalog_video_metadata.get(path, {}).get("video_id")
            if video_id:
                mapping[path] = int(video_id)
        return mapping

    def _selected_upload_assigned_groups_by_path(self) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        for path in self._selected_upload_video_paths():
            groups = self._catalog_video_metadata.get(path, {}).get("assigned_groups")
            clean_groups = self._parse_group_list(groups)
            if clean_groups:
                mapping[path] = clean_groups
        return mapping

    def _selected_account_groups_by_id(self, account_ids: list[int]) -> dict[int, str | None]:
        selected = set(account_ids)
        return {
            int(getattr(account, "id", 0) or 0): self._account_group(account) or None
            for account in self._account_rows
            if int(getattr(account, "id", 0) or 0) in selected
        }

    def _selected_upload_video_overrides(
        self,
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        captions_by_path: dict[str, str] = {}
        hashtags_by_path: dict[str, str] = {}
        mentions_by_path: dict[str, str] = {}
        for path, metadata in self._upload_video_row_data(selected_only=True).items():
            caption = metadata.get("caption", "").strip()
            hashtags = metadata.get("hashtags", "").strip()
            mentions = metadata.get("mentions", "").strip()
            if caption:
                captions_by_path[path] = caption
            if hashtags:
                hashtags_by_path[path] = hashtags
            if mentions:
                mentions_by_path[path] = mentions
        return captions_by_path, hashtags_by_path, mentions_by_path

    def _selected_upload_custom_assignments(
        self,
        account_ids: list[int],
    ) -> dict[str, list[int]]:
        if self.distribution_mode_combo.currentData() != "custom":
            return {}
        selected_account_ids = set(account_ids)
        assignments: dict[str, list[int]] = {}
        for path, metadata in self._upload_video_row_data(selected_only=True).items():
            explicit_ids = self._parse_account_ids(metadata.get("account_ids", ""))
            if explicit_ids:
                valid_ids = [
                    account_id for account_id in explicit_ids if account_id in selected_account_ids
                ]
            else:
                valid_ids = list(account_ids)
            if valid_ids:
                assignments[path] = valid_ids
        return assignments

    def _remove_selected_upload_videos(self) -> None:
        selected_rows = {
            index.row() for index in self.selected_videos_table.selectionModel().selectedRows()
        }
        if not selected_rows:
            return
        self._upload_video_paths = [
            path for row, path in enumerate(self._upload_video_paths) if row not in selected_rows
        ]
        self._render_upload_video_rows()

    def _clear_upload_videos(self) -> None:
        self._upload_video_paths.clear()
        self._render_upload_video_rows()

    def _update_upload_video_count(self) -> None:
        count = len(self._selected_upload_video_paths())
        self.selected_videos_count.setText(tr("tiktok_manager.selected_count", count=count))
        self._refresh_upload_manager_summary()

    @staticmethod
    def _check_item(checked: bool, data: object) -> QTableWidgetItem:
        item = QTableWidgetItem("")
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, data)
        return item

    @staticmethod
    def _readonly_item(value: object) -> QTableWidgetItem:
        item = QTableWidgetItem(str(value))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        return item

    @staticmethod
    def _editable_item(value: object = "") -> QTableWidgetItem:
        item = QTableWidgetItem(str(value or ""))
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
        )
        return item

    @staticmethod
    def _table_text(table: QTableWidget, row: int, column: int) -> str:
        item = table.item(row, column)
        return item.text().strip() if item is not None else ""

    @staticmethod
    def _parse_account_ids(value: str) -> list[int]:
        account_ids: list[int] = []
        for part in value.replace(",", " ").split():
            try:
                account_ids.append(int(part.strip()))
            except ValueError:
                continue
        return account_ids

    @staticmethod
    def _format_file_size(path: Path) -> str:
        if not path.is_file():
            return "-"
        size = path.stat().st_size
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    def _sync_account_group_controls(self) -> None:
        current_filter = self.account_group_filter.currentData()
        current_group = self.account_group_combo.currentText()
        groups = self._known_account_groups()

        self.account_group_filter.blockSignals(True)
        self.account_group_filter.clear()
        self.account_group_filter.addItem(tr("tiktok_manager.all_groups"), _GROUP_FILTER_ALL)
        self.account_group_filter.addItem(tr("tiktok_manager.ungrouped"), _GROUP_FILTER_UNGROUPED)
        for group in groups:
            self.account_group_filter.addItem(group, group)
        restore_filter = (
            current_filter
            if current_filter in {*groups, _GROUP_FILTER_ALL, _GROUP_FILTER_UNGROUPED}
            else _GROUP_FILTER_ALL
        )
        for index in range(self.account_group_filter.count()):
            if self.account_group_filter.itemData(index) == restore_filter:
                self.account_group_filter.setCurrentIndex(index)
                break
        self.account_group_filter.blockSignals(False)

        current_upload_filter = self.upload_group_filter.currentData()
        self.upload_group_filter.blockSignals(True)
        self.upload_group_filter.clear()
        self.upload_group_filter.addItem(
            tr("tiktok_manager.all_groups"),
            _GROUP_FILTER_ALL,
        )
        self.upload_group_filter.addItem(
            tr("tiktok_manager.ungrouped"),
            _GROUP_FILTER_UNGROUPED,
        )
        for group in groups:
            self.upload_group_filter.addItem(group, group)
        restore_upload_filter = (
            current_upload_filter
            if current_upload_filter in {*groups, _GROUP_FILTER_ALL, _GROUP_FILTER_UNGROUPED}
            else _GROUP_FILTER_ALL
        )
        for index in range(self.upload_group_filter.count()):
            if self.upload_group_filter.itemData(index) == restore_upload_filter:
                self.upload_group_filter.setCurrentIndex(index)
                break
        self.upload_group_filter.blockSignals(False)

        self.account_group_combo.blockSignals(True)
        self.account_group_combo.clear()
        self.account_group_combo.addItem("")
        for group in groups:
            self.account_group_combo.addItem(group)
        if current_group:
            self.account_group_combo.setEditText(current_group)
        self.account_group_combo.blockSignals(False)

    def _known_account_groups(self) -> list[str]:
        return sorted(
            {group for account in self._account_rows if (group := self._account_group(account))}
            | set(self._manual_account_groups),
            key=str.casefold,
        )

    @staticmethod
    def _normalize_group_name(value: object) -> str:
        return " ".join(str(value or "").split())

    def _account_group(self, account: object) -> str:
        return self._normalize_group_name(getattr(account, "group_name", ""))

    def update_selected_account(self) -> None:
        if self._account_repo is None or self._auth_service is None:
            self._log_error("Update TikTok account failed: account service is not configured.")
            return
        account_id = self._selected_table_account_id()
        if account_id is None:
            self._log_error("Select a TikTok account first.")
            return
        account = self._selected_account_row()
        label = self._account_log_label(account)
        username = self.username_edit.text().strip().lstrip("@")
        if not username:
            self._log_error("TikTok username is required.")
            return
        cookies_path = self.cookies_path_edit.text().strip()
        sessionid = self.sessionid_edit.text().strip()
        display_name = self.display_name_edit.text().strip() or None
        group_name = self._normalize_group_name(self.account_group_combo.currentText()) or None
        profile_key = self.profile_key_edit.text().strip() or None
        daily_post_limit = int(self.daily_limit_spin.value())
        proxy = self.proxy_edit.text().strip() or None
        existing_session_data = getattr(account, "session_data", None)

        async def _run() -> Any:
            session = self._session_from_inputs(
                cookies_path=cookies_path,
                sessionid=sessionid,
                existing_session_data=existing_session_data,
                require_session=False,
            )
            return await self._account_repo.update(
                account_id,
                username=username,
                display_name=display_name,
                group_name=group_name,
                profile_key=profile_key,
                daily_post_limit=daily_post_limit,
                proxy=proxy,
                cookies_path=cookies_path or None,
                storage_state_path=session.storage_state_path,
                session_data=session.to_json(),
                status=self._auth_service.status_for_session(session),
            )

        self._run_logged(
            _run,
            start=f"Updating TikTok account {label}.",
            error_prefix=f"Update TikTok account {label} failed",
            on_success=lambda _row, account_label=label: self._after_account_updated(account_label),
        )

    def delete_selected_account(self) -> None:
        if self._account_repo is None:
            self._log_error("Delete TikTok account failed: account service is not configured.")
            return
            
        checked_ids = self._checked_table_account_ids()
        selected_id = self._selected_table_account_id()
        account_ids = checked_ids or ([selected_id] if selected_id is not None else [])
        
        if not account_ids:
            self._log_error("Select a TikTok account first.")
            return
            
        accounts = [acc for aid in account_ids if (acc := self._account_by_id(aid))]
        if not accounts:
            return
            
        label = (
            self._account_log_label(accounts[0])
            if len(accounts) == 1
            else f"{len(accounts)} accounts"
        )

        async def _run() -> list[Any]:
            results = []
            for aid in account_ids:
                results.append(await self._account_repo.delete(aid))
            return results

        self._run_logged(
            _run,
            start=f"Deleting TikTok account(s) {label}.",
            error_prefix=f"Delete TikTok account(s) {label} failed",
            on_success=lambda _ok, account_label=label: self._after_account_deleted(account_label),
        )

    def check_selected_account(self) -> None:
        if self._account_repo is None or self._auth_service is None:
            self._log_error("Check TikTok session failed: account service is not configured.")
            return
        checked_accounts = [
            account
            for account_id in self._checked_table_account_ids()
            if (account := self._account_by_id(account_id)) is not None
        ]
        selected_account = self._selected_account_row()
        accounts = checked_accounts or ([selected_account] if selected_account else [])
        if not accounts:
            self._log_error("Select a TikTok account first.")
            return
        label = (
            self._account_log_label(accounts[0])
            if len(accounts) == 1
            else f"{len(accounts)} accounts"
        )

        async def _run() -> list[Any]:
            rows: list[Any] = []
            for account in accounts:
                is_single = len(accounts) == 1
                cookies_path = (self.cookies_path_edit.text().strip() if is_single else "") or str(
                    getattr(account, "cookies_path", "") or ""
                ).strip()
                sessionid = self.sessionid_edit.text().strip() if is_single else ""
                session = self._session_from_inputs(
                    cookies_path=cookies_path,
                    sessionid=sessionid,
                    existing_session_data=getattr(account, "session_data", None),
                    require_session=False,
                )
                row = await self._account_repo.update(
                    int(getattr(account, "id", 0) or 0),
                    cookies_path=cookies_path or None,
                    storage_state_path=session.storage_state_path,
                    session_data=session.to_json(),
                    status=self._auth_service.status_for_session(session),
                )
                rows.append(row)
            return rows

        self._run_logged(
            _run,
            start=f"Checking TikTok session for {label}.",
            error_prefix=f"Check TikTok session for {label} failed",
            on_success=lambda _rows, account_label=label: self._after_account_checked(
                account_label
            ),
        )

    def open_selected_profile(self, _=False, account=None) -> None:
        """Open a real browser window that already contains the account.

        Uses the configured upload browser mode: GPM triggers the GPM profile
        start API, while Chrome launches a persistent Chromium window with the
        account cookies applied. The browser is launched on a background worker
        so the UI stays responsive while it stays open.
        """
        if self._account_repo is None or self._auth_service is None:
            self._log_error("Open TikTok profile failed: account service is not configured.")
            return
            
        if account is None:
            account = self._selected_account_row()
            if account is None:
                checked_ids = self._checked_table_account_ids()
                if checked_ids:
                    account = self._account_by_id(checked_ids[0])
                    
            if account is None:
                self._log_error("Select a TikTok account first.")
                return
        label = self._account_log_label(account)
        mode = self._current_upload_browser_mode()
        profile_id = str(getattr(account, "profile_key", "") or "").strip()
        proxy = str(getattr(account, "proxy", "") or "").strip() or None

        if mode == TIKTOK_BROWSER_MODE_GPM and not profile_id:
            message = tr("tiktok_manager.gpm_connection_missing_profile", account=label)
            self._log_error(message)
            QMessageBox.warning(self, tr("tiktok_manager.open_profile"), message)
            return

        cookies_path = str(getattr(account, "cookies_path", "") or "").strip()
        session = self._session_from_inputs(
            cookies_path=cookies_path,
            sessionid="",
            existing_session_data=getattr(account, "session_data", None),
            require_session=False,
        )
        if mode != TIKTOK_BROWSER_MODE_GPM and not (
            session.sessionid or session.cookies or session.storage_state_path
        ):
            message = tr("tiktok_manager.open_profile_no_session", account=label)
            self._log_error(message)
            QMessageBox.warning(self, tr("tiktok_manager.open_profile"), message)
            return

        user_data_dir: str | None = None
        if mode != TIKTOK_BROWSER_MODE_GPM:
            base = Path(profile_id) if profile_id else Path("data") / "tiktok_profiles" / str(
                getattr(account, "id", "account")
            )
            user_data_dir = str(base)

        async def _run() -> Any:
            result = await asyncio.to_thread(
                TikTokUploaderClient.open_profile,
                browser_mode=mode,
                session=session,
                proxy=proxy,
                profile_id=profile_id or None,
                gpm_api_url=DEFAULT_GPM_API_URL,
                user_data_dir=user_data_dir,
            )
            if isinstance(result, dict) and result.get("cookies"):
                session.cookies = result["cookies"]
                if self._auth_service:
                    session.status = self._auth_service.status_for_session(session)
                if self._account_repo:
                    await self._account_repo.update(
                        int(getattr(account, "id", 0) or 0),
                        session_data=session.to_json(),
                        status=session.status,
                    )
            return result

        self._run_logged(
            _run,
            start=tr("tiktok_manager.open_profile_start", account=label),
            error_prefix=tr("tiktok_manager.open_profile_error"),
            on_success=lambda _result, account_label=label: self._after_account_checked(account_label),
        )

    def toggle_selected_accounts(self) -> None:
        if self._account_repo is None:
            self._log_error("Toggle TikTok accounts failed: account service is not configured.")
            return
        account_ids = self._checked_table_account_ids()
        if not account_ids:
            selected_id = self._selected_table_account_id()
            account_ids = [selected_id] if selected_id is not None else []
        accounts = [
            account for account_id in account_ids if (account := self._account_by_id(account_id))
        ]
        if not accounts:
            self._log_error("Select a TikTok account first.")
            return
        enable = any(not bool(getattr(account, "is_enabled", True)) for account in accounts)

        async def _run() -> list[Any]:
            rows: list[Any] = []
            for account in accounts:
                rows.append(
                    await self._account_repo.update(
                        int(getattr(account, "id", 0) or 0),
                        is_enabled=enable,
                    )
                )
            return rows

        action = "Enabling" if enable else "Disabling"
        self._run_logged(
            _run,
            start=f"{action} {len(accounts)} TikTok account(s).",
            error_prefix=f"{action} TikTok account(s) failed",
            on_success=lambda rows, enabled=enable: self._after_accounts_toggled(
                len(rows or []),
                enabled,
            ),
        )

    def _after_account_updated(self, label: str = "selected account") -> None:
        self._log_info(f"TikTok account updated for {label}.")
        self.refresh_accounts()

    def _after_account_deleted(self, label: str = "selected account") -> None:
        self._log_info(f"TikTok account deleted for {label}.")
        self.refresh_accounts()

    def _after_account_checked(self, label: str = "selected account") -> None:
        self._log_info(f"TikTok account session checked for {label}.")
        self.refresh_accounts()

    def _after_accounts_toggled(self, count: int, enabled: bool) -> None:
        state = "enabled" if enabled else "disabled"
        self._log_info(f"{count} TikTok account(s) {state}.")
        self.refresh_accounts()

    def _load_selected_account_into_form(self) -> None:
        account = self._selected_account_row()
        if account is None:
            return
        self.username_edit.setText(str(getattr(account, "username", "") or ""))
        self.display_name_edit.setText(str(getattr(account, "display_name", "") or ""))
        self.account_group_combo.setEditText(self._account_group(account))
        self.profile_key_edit.setText(str(getattr(account, "profile_key", "") or ""))
        self.daily_limit_spin.setValue(int(getattr(account, "daily_post_limit", 0) or 0))
        self.proxy_edit.setText(str(getattr(account, "proxy", "") or ""))
        cookies_path = str(getattr(account, "cookies_path", "") or "")
        self.cookies_path_edit.setText(cookies_path)
        self.sessionid_edit.clear()

    def _session_from_inputs(
        self,
        *,
        cookies_path: str,
        sessionid: str,
        existing_session_data: object,
        require_session: bool,
    ) -> TikTokSession:
        if self._auth_service is None:
            return TikTokSession()
        if cookies_path:
            return self._auth_service.import_cookies(cookies_path)
        if sessionid:
            return self._auth_service.from_sessionid(sessionid)
        session = TikTokSession.from_json(
            str(existing_session_data) if existing_session_data else None
        )
        if require_session and not (
            session.sessionid or session.cookies or session.storage_state_path
        ):
            raise ValueError("Add a cookies file or fallback sessionid for this TikTok account.")
        return session

    def enqueue_upload(self) -> None:
        self._enqueue(priority=100, process=False)

    def upload_now(self) -> None:
        self._enqueue(priority=0, process=True)

    def _enqueue(self, *, priority: int, process: bool) -> None:
        if self._queue_service is None:
            self._log_error("Queue TikTok upload failed: queue service is not configured.")
            return
        account_ids = self._selected_upload_account_ids()
        video_paths = self._selected_upload_video_paths()
        fallback_video_path = self.video_path_edit.text().strip()
        if not video_paths and fallback_video_path:
            video_paths = [fallback_video_path]
        if not account_ids:
            account_ids = self._selected_upload_account_ids_from_metadata(video_paths)
        if not account_ids:
            account_id = self._selected_account_id()
            account_ids = [account_id] if account_id is not None else []
        if not account_ids or not video_paths:
            self._log_error("Select an account and video first.")
            return
        action_title = "Start upload" if process else "Create upload queue"
        if not self._confirm_upload_manager_publish_preview(
            video_paths,
            account_ids,
            action=action_title,
        ):
            self._log_info(f"{action_title} cancelled before running.")
            return

        async def _run() -> Any:
            common = {
                "caption": self.caption_edit.toPlainText().strip(),
                "hashtags": self.hashtags_edit.text().strip() or None,
                "mentions": self.mentions_edit.text().strip() or None,
                "priority": priority,
                "comments_enabled": self.comments_enabled.isChecked(),
                "duet_enabled": self.duet_enabled.isChecked(),
                "stitch_enabled": self.stitch_enabled.isChecked(),
                "group_name": self._selected_upload_group_name(),
                "delete_after_success": self.delete_after_success.isChecked(),
                "prevent_duplicates": self.prevent_duplicates.isChecked(),
                "max_retries": self.max_retries_spin.value(),
            }
            if self.move_to_uploaded.isChecked():
                common["move_to_uploaded"] = True
                common["uploaded_dir"] = self.uploaded_dir_edit.text().strip() or None
            captions_by_path, hashtags_by_path, mentions_by_path = (
                self._selected_upload_video_overrides()
            )
            custom_assignments = self._selected_upload_custom_assignments(account_ids)
            video_ids_by_path = self._selected_upload_video_ids_by_path()
            assigned_groups_by_path = self._selected_upload_assigned_groups_by_path()
            account_groups_by_id = self._selected_account_groups_by_id(account_ids)
            if len(account_ids) > 1 or len(video_paths) > 1:
                bulk_fields: dict[str, object] = {}
                if captions_by_path:
                    bulk_fields["captions_by_path"] = captions_by_path
                if hashtags_by_path:
                    bulk_fields["hashtags_by_path"] = hashtags_by_path
                if mentions_by_path:
                    bulk_fields["mentions_by_path"] = mentions_by_path
                if custom_assignments:
                    bulk_fields["custom_assignments"] = custom_assignments
                if video_ids_by_path:
                    bulk_fields["video_ids_by_path"] = video_ids_by_path
                if assigned_groups_by_path:
                    bulk_fields["assigned_groups_by_path"] = assigned_groups_by_path
                    bulk_fields["account_groups_by_id"] = account_groups_by_id
                row = await self._queue_service.enqueue_bulk(
                    account_ids=account_ids,
                    video_paths=video_paths,
                    distribution_mode=self.distribution_mode_combo.currentData(),
                    **common,
                    **bulk_fields,
                )
            else:
                video_path = video_paths[0]
                common["caption"] = captions_by_path.get(
                    video_path,
                    str(common["caption"]),
                )
                common["hashtags"] = hashtags_by_path.get(
                    video_path,
                    common["hashtags"],
                )
                common["mentions"] = mentions_by_path.get(
                    video_path,
                    common["mentions"],
                )
                if video_path in video_ids_by_path:
                    common["video_id"] = video_ids_by_path[video_path]
                row = await self._queue_service.enqueue(
                    account_id=account_ids[0],
                    video_path=video_path,
                    **common,
                )
            if process:
                return await self._queue_service.process_next(
                    dry_run=self.dry_run_checkbox.isChecked()
                )
            return row

        action = "Uploading next TikTok video now" if process else "Adding TikTok upload to queue"
        target = f"{len(video_paths)} video(s) / {len(account_ids)} account(s)"
        self._run_logged(
            _run,
            start=f"{action}: {target}",
            error_prefix=f"{action} failed",
            on_success=lambda row, processed=process: self._after_queue_changed(
                processed,
                row,
            ),
        )

    def _after_queue_changed(self, processed: bool, row: object | None = None) -> None:
        if not processed:
            if isinstance(row, list):
                self._log_info(f"Queued {len(row)} TikTok upload job(s).")
            else:
                self._log_info("TikTok upload queued.")
        elif row is None:
            self._log_info("No pending TikTok upload to process.")
        elif self._status_value(row) == TikTokUploadStatus.SUCCESS.value:
            self._log_info("TikTok upload completed successfully.")
        elif self._status_value(row) == TikTokUploadStatus.FAILED.value:
            error = str(getattr(row, "error_message", "") or "unknown error")
            self._log_error(f"TikTok upload failed: {error}")
        elif self._status_value(row) == TikTokUploadStatus.BLOCKED.value:
            error = str(getattr(row, "error_message", "") or "unknown block")
            self._log_error(f"TikTok upload blocked: {error}")
        elif self._status_value(row) == TikTokUploadStatus.RETRYING.value:
            error = str(getattr(row, "error_message", "") or "will retry")
            self._log_error(f"TikTok upload failed; retry scheduled: {error}")
        elif self._status_value(row) == TikTokUploadStatus.DRY_RUN.value:
            self._log_info("TikTok dry run completed.")
        else:
            self._log_info("TikTok upload processed.")
        self.refresh_queue()
        self.refresh_history()

    @staticmethod
    def _status_value(row: object) -> str:
        """Return a stable status value from enum-like or raw row status."""
        status = getattr(row, "status", "")
        return str(getattr(status, "value", status) or "")

    def schedule_upload(self) -> None:
        if self._scheduler_service is None:
            self._log_error("Schedule TikTok upload failed: scheduler service is not configured.")
            return
        account_ids = self._selected_upload_account_ids()
        video_paths = self._selected_upload_video_paths()
        fallback_video_path = self.video_path_edit.text().strip()
        if not video_paths and fallback_video_path:
            video_paths = [fallback_video_path]
        if not account_ids:
            account_ids = self._selected_upload_account_ids_from_metadata(video_paths)
        if not account_ids:
            account_id = self._selected_account_id()
            account_ids = [account_id] if account_id is not None else []
        if not account_ids or not video_paths:
            self._log_error("Select an account and video first.")
            return
        for video_path in video_paths:
            if not Path(video_path).is_file():
                self._log_error(f"Video file not found: {video_path}")
                return
        scheduled_time = self.schedule_time.dateTime().toPython()
        if not isinstance(scheduled_time, datetime):
            scheduled_time = datetime.now(UTC) + timedelta(hours=1)

        async def _run() -> Any:
            common = {
                "caption": self.caption_edit.toPlainText().strip(),
                "hashtags": self.hashtags_edit.text().strip() or None,
                "mentions": self.mentions_edit.text().strip() or None,
                "group_name": self._selected_upload_group_name(),
                "comments_enabled": self.comments_enabled.isChecked(),
                "duet_enabled": self.duet_enabled.isChecked(),
                "stitch_enabled": self.stitch_enabled.isChecked(),
                "delete_after_success": self.delete_after_success.isChecked(),
                "max_retries": self.max_retries_spin.value(),
            }
            if self.move_to_uploaded.isChecked():
                common["move_to_uploaded"] = True
                common["uploaded_dir"] = self.uploaded_dir_edit.text().strip() or None
            captions_by_path, hashtags_by_path, mentions_by_path = (
                self._selected_upload_video_overrides()
            )
            custom_assignments = self._selected_upload_custom_assignments(account_ids)
            video_ids_by_path = self._selected_upload_video_ids_by_path()
            if len(account_ids) > 1 or len(video_paths) > 1:
                bulk_fields: dict[str, object] = {}
                if captions_by_path:
                    bulk_fields["captions_by_path"] = captions_by_path
                if hashtags_by_path:
                    bulk_fields["hashtags_by_path"] = hashtags_by_path
                if mentions_by_path:
                    bulk_fields["mentions_by_path"] = mentions_by_path
                if custom_assignments:
                    bulk_fields["custom_assignments"] = custom_assignments
                if video_ids_by_path:
                    bulk_fields["video_ids_by_path"] = video_ids_by_path
                return await self._scheduler_service.schedule_bulk(
                    account_ids=account_ids,
                    video_paths=video_paths,
                    start_time=scheduled_time,
                    delay_minutes=self.schedule_delay_spin.value(),
                    min_delay_per_account_minutes=(self.schedule_min_account_delay_spin.value()),
                    distribution_mode=self.distribution_mode_combo.currentData(),
                    **common,
                    **bulk_fields,
                )
            video_path = video_paths[0]
            common["caption"] = captions_by_path.get(
                video_path,
                str(common["caption"]),
            )
            common["hashtags"] = hashtags_by_path.get(
                video_path,
                common["hashtags"],
            )
            common["mentions"] = mentions_by_path.get(
                video_path,
                common["mentions"],
            )
            if video_path in video_ids_by_path:
                common["video_id"] = video_ids_by_path[video_path]
            return await self._scheduler_service.schedule(
                account_id=account_ids[0],
                video_path=video_path,
                scheduled_time=scheduled_time,
                **common,
            )

        target = f"{len(video_paths)} video(s) / {len(account_ids)} account(s)"
        self._run_logged(
            _run,
            start=f"Scheduling TikTok upload: {target}",
            error_prefix="Schedule TikTok upload failed",
            on_success=lambda _row: self._after_scheduled_changed(),
        )

    def _after_scheduled_changed(self) -> None:
        self._log_info("TikTok upload scheduled.")
        self.refresh_scheduled()

    def enqueue_due(self) -> None:
        if self._scheduler_service is None:
            self._log_error(
                "Check due scheduled TikTok uploads failed: scheduler service is not configured."
            )
            return
        self._run_logged(
            self._scheduler_service.enqueue_due,
            start="Checking due scheduled TikTok uploads.",
            error_prefix="Check due scheduled TikTok uploads failed",
            on_success=lambda count: self._after_due_enqueued(int(count or 0)),
        )

    def _after_due_enqueued(self, count: int) -> None:
        self._log_info(f"Enqueued {count} scheduled TikTok upload(s).")
        self.refresh_scheduled()
        self.refresh_queue()

    def cancel_selected_schedule(self) -> None:
        if self._scheduler_service is None:
            self._log_error(
                "Cancel scheduled TikTok upload failed: scheduler service is not configured."
            )
            return
        scheduled_id = self._selected_scheduled_id()
        if scheduled_id is None:
            self._log_error("Select a scheduled TikTok upload first.")
            return
        if not self._confirm_upload_manager_danger(
            "Bạn có chắc muốn xóa 1 lịch đăng đã chọn không?",
            title="Cancel schedule",
        ):
            self._log_info("Cancel scheduled upload cancelled by user.")
            return
        self._run_logged(
            lambda: self._scheduler_service.cancel(scheduled_id),
            start=f"Cancelling scheduled TikTok upload #{scheduled_id}.",
            error_prefix=f"Cancel scheduled TikTok upload #{scheduled_id} failed",
            on_success=lambda _row: self._after_schedule_cancelled(),
        )

    def _after_schedule_cancelled(self) -> None:
        self._log_info("Scheduled TikTok upload cancelled.")
        self.refresh_scheduled()

    def process_next(self) -> None:
        if self._queue_service is None:
            self._log_error("Process next TikTok upload failed: queue service is not configured.")
            return
        if self._queue_paused:
            self._log_error("TikTok queue is paused. Resume the queue before processing.")
            return
        if not self._confirm_upload_manager_danger(
            "Bạn có chắc muốn bắt đầu đăng 1 video tiếp theo trong hàng đợi không?",
            title="Start upload",
        ):
            self._log_info("Process next queue item cancelled.")
            return
        self._run_logged(
            lambda: self._queue_service.process_next(
                dry_run=self.dry_run_checkbox.isChecked()
            ),
            start="Processing next TikTok upload in queue.",
            error_prefix="Process next TikTok upload failed",
            on_success=lambda row: self._after_queue_changed(True, row),
        )

    def process_all(self) -> None:
        if self._queue_service is None:
            self._log_error("Process all TikTok uploads failed: queue service is not configured.")
            return
        if self._queue_paused:
            self._log_error("TikTok queue is paused. Resume the queue before processing.")
            return
        queue_count = len(self._queue_rows) if isinstance(self._queue_rows, list) else 0
        if not self._confirm_upload_manager_danger(
            f"Bạn có chắc muốn bắt đầu đăng {queue_count} video trong hàng đợi không?",
            title="Start upload manager",
        ):
            self._log_info(f"Process all queue items cancelled for {queue_count} video/job(s).")
            return
        self._run_logged(
            lambda: self._queue_service.process_all(
                dry_run=self.dry_run_checkbox.isChecked()
            ),
            start="Processing all pending TikTok uploads in queue.",
            error_prefix="Process all TikTok uploads failed",
            on_success=self._after_queue_all_processed,
        )

    def start_upload_one_click(self) -> None:
        """One-click upload: auto-enqueue selected videos+accounts, then process all.

        Flow:
        1. If user has tick(s) on video + account → enqueue them first.
        2. Then run process_all on the whole queue (including pre-existing items).
        Falls back to plain process_all when nothing is freshly selected so
        existing queue items still get uploaded.
        """
        if self._queue_service is None:
            self._log_error("TikTok upload failed: queue service is not configured.")
            return
        if self._queue_paused:
            self._log_error("TikTok queue is paused. Resume the queue before processing.")
            return

        account_ids = self._selected_upload_account_ids()
        video_paths = self._selected_upload_video_paths()
        fallback_video_path = self.video_path_edit.text().strip()
        if not video_paths and fallback_video_path:
            video_paths = [fallback_video_path]
        if not account_ids:
            account_ids = self._selected_upload_account_ids_from_metadata(video_paths)
        if not account_ids:
            account_id = self._selected_account_id()
            account_ids = [account_id] if account_id is not None else []

        has_fresh_selection = bool(account_ids and video_paths)
        queue_count = len(self._queue_rows) if isinstance(self._queue_rows, list) else 0

        if not has_fresh_selection and queue_count == 0:
            self._log_error("Hãy tick ít nhất 1 video và 1 tài khoản trước khi đăng.")
            return

        if has_fresh_selection:
            preview_msg = (
                f"Đăng {len(video_paths)} video lên {len(account_ids)} tài khoản"
                + (f" (+ {queue_count} mục trong hàng đợi)" if queue_count else "")
                + "?"
            )
        else:
            preview_msg = f"Bắt đầu đăng {queue_count} video trong hàng đợi?"

        if not self._confirm_upload_manager_danger(preview_msg, title="Đăng TikTok"):
            self._log_info("Cancelled by user.")
            return

        async def _run() -> Any:
            if has_fresh_selection:
                common: dict[str, Any] = {
                    "caption": self.caption_edit.toPlainText().strip(),
                    "hashtags": self.hashtags_edit.text().strip() or None,
                    "mentions": self.mentions_edit.text().strip() or None,
                    "priority": 0,
                    "comments_enabled": self.comments_enabled.isChecked(),
                    "duet_enabled": self.duet_enabled.isChecked(),
                    "stitch_enabled": self.stitch_enabled.isChecked(),
                    "group_name": self._selected_upload_group_name(),
                    "delete_after_success": self.delete_after_success.isChecked(),
                    "prevent_duplicates": self.prevent_duplicates.isChecked(),
                    "max_retries": self.max_retries_spin.value(),
                }
                if self.move_to_uploaded.isChecked():
                    common["move_to_uploaded"] = True
                    common["uploaded_dir"] = self.uploaded_dir_edit.text().strip() or None

                captions_by_path, hashtags_by_path, mentions_by_path = (
                    self._selected_upload_video_overrides()
                )
                custom_assignments = self._selected_upload_custom_assignments(account_ids)
                video_ids_by_path = self._selected_upload_video_ids_by_path()
                assigned_groups_by_path = self._selected_upload_assigned_groups_by_path()
                account_groups_by_id = self._selected_account_groups_by_id(account_ids)

                if len(account_ids) > 1 or len(video_paths) > 1:
                    bulk_fields: dict[str, object] = {}
                    if captions_by_path:
                        bulk_fields["captions_by_path"] = captions_by_path
                    if hashtags_by_path:
                        bulk_fields["hashtags_by_path"] = hashtags_by_path
                    if mentions_by_path:
                        bulk_fields["mentions_by_path"] = mentions_by_path
                    if custom_assignments:
                        bulk_fields["custom_assignments"] = custom_assignments
                    if video_ids_by_path:
                        bulk_fields["video_ids_by_path"] = video_ids_by_path
                    if assigned_groups_by_path:
                        bulk_fields["assigned_groups_by_path"] = assigned_groups_by_path
                        bulk_fields["account_groups_by_id"] = account_groups_by_id
                    await self._queue_service.enqueue_bulk(
                        account_ids=account_ids,
                        video_paths=video_paths,
                        distribution_mode=self.distribution_mode_combo.currentData(),
                        **common,
                        **bulk_fields,
                    )
                else:
                    video_path = video_paths[0]
                    common["caption"] = captions_by_path.get(
                        video_path,
                        str(common["caption"]),
                    )
                    common["hashtags"] = hashtags_by_path.get(
                        video_path,
                        common["hashtags"],
                    )
                    common["mentions"] = mentions_by_path.get(
                        video_path,
                        common["mentions"],
                    )
                    if video_path in video_ids_by_path:
                        common["video_id"] = video_ids_by_path[video_path]
                    await self._queue_service.enqueue(
                        account_id=account_ids[0],
                        video_path=video_path,
                        **common,
                    )

            # Drive a bounded pool driven by the toolbar spinbox: each pass
            # acquires up to `max_concurrent` slots, finished slots auto-pull
            # the next item until either the queue is exhausted, the user hits
            # Stop, or runner says "0 ran" (nothing else runnable). Keeps tab
            # open all the time but never spawns more browsers than the user
            # asked for, even if 9 videos got enqueued at once.
            total_processed = 0
            empty_streak = 0
            while True:
                if self._upload_run_stop_requested:
                    self._log_info("Đăng TikTok: dừng theo yêu cầu.")
                    break
                if self._queue_paused:
                    await asyncio.sleep(0.5)
                    continue
                slots = max(1, int(self.upload_manager_concurrency_spin.value()))
                if self._runner is not None:
                    ran = await self._runner.run_available(
                        max_concurrent=slots,
                        delay_min_seconds=getattr(self, "delay_min_spin", None).value()
                        if hasattr(self, "delay_min_spin")
                        else 0,
                        delay_max_seconds=getattr(self, "delay_max_spin", None).value()
                        if hasattr(self, "delay_max_spin")
                        else 0,
                        dry_run=self.dry_run_checkbox.isChecked(),
                    )
                else:
                    # Fallback when no runner is wired: hand the whole queue to
                    # the queue service. It still respects locks but ignores
                    # the spinbox cap.
                    rows = await self._queue_service.process_all(
                        dry_run=self.dry_run_checkbox.isChecked()
                    )
                    return rows
                ran = int(ran or 0)
                total_processed += ran
                if ran == 0:
                    # Either queue is empty or every runnable item is locked
                    # waiting on its account/profile. Bail after a short retry
                    # so we don't busy-spin forever.
                    empty_streak += 1
                    if empty_streak >= 2:
                        break
                    await asyncio.sleep(1.0)
                else:
                    empty_streak = 0
            return total_processed

        # The queue is now actively running — flip controls into "run" state
        # so the user can't double-click Đăng or change the assignment under
        # a job that's already mid-upload.
        self._set_upload_run_active(True)

        def _after(result: object) -> None:
            self._set_upload_run_active(False)
            self._after_queue_all_processed(result)

        def _on_error(prefix: str, message: str) -> None:
            self._set_upload_run_active(False)
            self._log_error(f"{prefix}: {message}")

        self._log_info(
            f"Đăng TikTok: pool driver, {self.upload_manager_concurrency_spin.value()} luồng tối đa."
        )
        worker = self._spawn(_run)
        worker.finished_ok.connect(_after)
        worker.error.connect(lambda message: _on_error("Đăng TikTok thất bại", message))
        worker.start()

    def run_parallel(self) -> None:
        if self._runner is None:
            self._log_error("Run TikTok queue failed: runner service is not configured.")
            return
        if self._queue_paused:
            self._log_error("TikTok queue is paused. Resume the queue before processing.")
            return

        async def _run() -> int:
            return await self._runner.run_available(
                max_concurrent=self.parallel_count_spin.value(),
                delay_min_seconds=self.delay_min_spin.value(),
                delay_max_seconds=self.delay_max_spin.value(),
                dry_run=self.dry_run_checkbox.isChecked(),
            )

        self._run_logged(
            _run,
            start="Processing TikTok queue in parallel.",
            error_prefix="Run TikTok queue failed",
            on_success=self._after_parallel_processed,
        )

    def _after_parallel_processed(self, count: object) -> None:
        self._log_info(f"Processed {int(count or 0)} TikTok upload queue item(s).")
        self.refresh_queue()
        self.refresh_history()

    def pause_queue(self) -> None:
        self._queue_paused = True
        self._sync_queue_pause_controls()
        self._log_info("TikTok queue paused.")

    def resume_queue(self) -> None:
        self._queue_paused = False
        self._sync_queue_pause_controls()
        self._log_info("TikTok queue resumed.")

    def stop_upload_run(self) -> None:
        """Ask the bounded-pool driver to stop after current jobs finish.

        Sets a stop flag the driver loop checks each iteration; in-flight
        browser sessions still run to completion (we don't kill them mid-upload),
        but no new jobs will be pulled into the pool.
        """
        if not getattr(self, "_upload_run_active", False):
            self._log_info("Không có lượt đăng nào đang chạy.")
            return
        self._upload_run_stop_requested = True
        self._log_info("Đăng TikTok: đã yêu cầu dừng — chờ job hiện tại xong.")

    def _set_upload_run_active(self, active: bool) -> None:
        """Lock or unlock the controls that must not change mid-run.

        While a run is active we keep editable: the concurrency spinbox (so the
        user can throttle live), Pause/Resume, and Stop. Everything else that
        would let them re-trigger Đăng or shuffle the queue is disabled until
        the driver returns.
        """
        self._upload_run_active = bool(active)
        if not active:
            self._upload_run_stop_requested = False

        # Buttons whose behavior would conflict with an in-flight run.
        lock_attrs = (
            "upload_manager_start_button",
            "upload_manager_select_videos_button",
            "upload_manager_select_folder_button",
            "upload_manager_reload_button",
            "upload_manager_set_account_button",
            "upload_manager_set_caption_button",
            "upload_manager_set_hashtags_button",
            "upload_manager_set_privacy_button",
            "upload_manager_import_files_button",
            "upload_manager_import_folder_button",
            "upload_manager_refresh_button",
            "upload_browser_mode_combo",
            "test_gpm_connection_button",
        )
        for attr in lock_attrs:
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setEnabled(not active)

        # Stop button only meaningful while running.
        stop_btn = getattr(self, "upload_manager_stop_button", None)
        if stop_btn is not None:
            stop_btn.setEnabled(active)

        # Refresh start-button label so the user gets visual feedback.
        start_btn = getattr(self, "upload_manager_start_button", None)
        if start_btn is not None:
            start_btn.setText(
                tr("tiktok_manager.start_upload_manager_running")
                if active
                else tr("tiktok_manager.start_upload_manager")
            )

    def _after_queue_all_processed(self, rows: object) -> None:
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Processed {count} TikTok upload queue item(s).")
        self.refresh_queue()
        self.refresh_history()

    def retry_selected_queue_item(self) -> None:
        if self._queue_service is None:
            self._log_error("Retry TikTok queue item failed: queue service is not configured.")
            return
        queue_id = self._selected_queue_id()
        if queue_id is None:
            self._log_error("Select a TikTok queue item first.")
            return
        self._run_logged(
            lambda: self._queue_service.retry_failed(queue_id),
            start=f"Retrying TikTok queue item #{queue_id}.",
            error_prefix=f"Retry TikTok queue item #{queue_id} failed",
            on_success=lambda _row: self._after_queue_action("TikTok upload queued for retry."),
        )

    def cancel_selected_queue_item(self) -> None:
        if self._queue_service is None:
            self._log_error("Cancel TikTok queue item failed: queue service is not configured.")
            return
        queue_id = self._selected_queue_id()
        if queue_id is None:
            self._log_error("Select a TikTok queue item first.")
            return
        if not self._confirm_upload_manager_danger(
            "Bạn có chắc muốn dừng / huỷ 1 video trong hàng đợi không?",
            title="Stop queue item",
        ):
            self._log_info("Cancel queue item cancelled by user.")
            return
        self._run_logged(
            lambda: self._queue_service.cancel(queue_id),
            start=f"Cancelling TikTok queue item #{queue_id}.",
            error_prefix=f"Cancel TikTok queue item #{queue_id} failed",
            on_success=lambda _row: self._after_queue_action("TikTok upload cancelled."),
        )

    def _after_queue_action(self, message: str) -> None:
        self._log_info(message)
        self.refresh_queue()

    def refresh_queue(self) -> None:
        if self._queue_repo is None:
            self._log_error("Load TikTok upload queue failed: queue service is not configured.")
            return
        self._run_logged(
            self._queue_repo.list_open,
            start="Loading TikTok upload queue.",
            error_prefix="Load TikTok upload queue failed",
            on_success=self._after_queue_loaded,
        )

    def refresh_scheduled(self) -> None:
        if self._scheduled_repo is None:
            self._log_error(
                "Load scheduled TikTok uploads failed: scheduler service is not configured."
            )
            return
        self._run_logged(
            lambda: self._scheduled_repo.list(
                order_by="scheduled_time",
                descending=False,
                limit=100,
            ),
            start="Loading scheduled TikTok uploads.",
            error_prefix="Load scheduled TikTok uploads failed",
            on_success=self._after_scheduled_loaded,
        )

    def _after_scheduled_loaded(self, rows: object) -> None:
        self._apply_scheduled(rows)
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Loaded {count} scheduled TikTok upload(s).")

    def _apply_scheduled(self, rows: object) -> None:
        items = rows if isinstance(rows, list) else []
        if rows is not self._scheduled_rows:
            self._scheduled_rows = list(items)
        items = self._filter_upload_rows(
            items,
            query=self.scheduled_search_edit.text(),
            status_value=None,
        )
        items = self._paginate_upload_rows("scheduled", items)
        self.scheduled_table.setSortingEnabled(False)
        self.scheduled_table.setRowCount(len(items))
        for row_index, item in enumerate(items):
            status = getattr(
                getattr(item, "status", None),
                "label",
                getattr(item, "status", ""),
            )
            values = (
                getattr(item, "id", ""),
                getattr(item, "account_id", ""),
                getattr(item, "video_path", ""),
                getattr(item, "caption", ""),
                getattr(item, "scheduled_time", ""),
                status,
                getattr(item, "group_name", "") or "",
                getattr(item, "video_hash", "") or "",
                self._bool_label(getattr(item, "delete_after_success", False)),
                getattr(item, "max_retries", 3),
                getattr(item, "error_message", "") or "",
            )
            for col, value in enumerate(values):
                item_widget = (
                    self._checkable_value_item(value)
                    if col == 0
                    else self._value_item(value)
                )
                self.scheduled_table.setItem(row_index, col, item_widget)
        self.scheduled_table.setSortingEnabled(True)
        self._refresh_upload_manager_table()
        self._refresh_upload_manager_summary()

    def _apply_queue(self, rows: object) -> None:
        items = rows if isinstance(rows, list) else []
        if rows is not self._queue_rows:
            self._queue_rows = list(items)
        items = self._filter_upload_rows(
            items,
            query=self.queue_search_edit.text(),
            status_value=str(self.queue_status_filter.currentData() or ""),
        )
        items = self._paginate_upload_rows("queue", items)
        self.queue_table.setSortingEnabled(False)
        self.queue_table.setRowCount(len(items))
        for row_index, item in enumerate(items):
            status = getattr(getattr(item, "status", None), "label", getattr(item, "status", ""))
            values = (
                getattr(item, "id", ""),
                getattr(item, "account_id", ""),
                getattr(item, "video_path", ""),
                getattr(item, "caption", ""),
                status,
                getattr(item, "retry_count", 0),
                getattr(item, "scheduled_time", "") or "",
                getattr(item, "batch_id", "") or "",
                getattr(item, "group_name", "") or "",
                getattr(item, "video_hash", "") or "",
                self._post_action_label(item),
                getattr(item, "started_at", "") or "",
                getattr(item, "finished_at", "") or "",
                getattr(item, "post_url", "") or "",
                getattr(item, "error_message", "") or "",
            )
            for col, value in enumerate(values):
                item_widget = (
                    self._checkable_value_item(value)
                    if col == 0
                    else self._value_item(value)
                )
                self.queue_table.setItem(row_index, col, item_widget)
        self.queue_table.setSortingEnabled(True)
        self._refresh_upload_manager_table()
        self._refresh_upload_manager_summary()

    def _after_queue_loaded(self, rows: object) -> None:
        self._apply_queue(rows)
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Loaded {count} TikTok queue item(s).")

    def refresh_history(self) -> None:
        if self._history_repo is None:
            self._log_error("Load TikTok upload history failed: history service is not configured.")
            return
        self._run_logged(
            lambda: self._history_repo.list(
                order_by="upload_time",
                descending=True,
                limit=100,
            ),
            start="Loading TikTok upload history.",
            error_prefix="Load TikTok upload history failed",
            on_success=self._after_history_loaded,
        )

    def _after_history_loaded(self, rows: object) -> None:
        self._apply_history(rows)
        count = len(rows) if isinstance(rows, list) else 0
        self._log_info(f"Loaded {count} TikTok history item(s).")

    def export_history_csv(self) -> None:
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export TikTok history",
            "tiktok_history.csv",
            "CSV Files (*.csv)",
        )
        if not path:
            return
        headers = [
            "upload_time",
            "account_id",
            "group",
            "video_path",
            "video_name",
            "caption",
            "status",
            "retry_count",
            "post_url",
            "error",
            "batch_id",
            "distribution_mode",
            "video_hash",
        ]
        with Path(path).open("w", encoding="utf-8-sig", newline="") as file_obj:
            writer = csv.DictWriter(file_obj, fieldnames=headers)
            writer.writeheader()
            for row in self._history_rows:
                writer.writerow(
                    {
                        "upload_time": getattr(row, "upload_time", "") or "",
                        "account_id": getattr(row, "account_id", "") or "",
                        "group": getattr(row, "group_name", "") or "",
                        "video_path": getattr(row, "video_path", "") or "",
                        "video_name": Path(str(getattr(row, "video_path", "") or "")).name,
                        "caption": getattr(row, "caption", "") or "",
                        "status": self._status_value(row),
                        "retry_count": getattr(row, "retry_count", "") or "",
                        "post_url": getattr(row, "post_url", "") or "",
                        "error": getattr(row, "error_message", "") or "",
                        "batch_id": getattr(row, "batch_id", "") or "",
                        "distribution_mode": getattr(row, "distribution_mode", "") or "",
                        "video_hash": getattr(row, "video_hash", "") or "",
                    }
                )
        self._log_info(f"Exported TikTok history to {path}.")

    def _apply_history(self, rows: object) -> None:
        items = rows if isinstance(rows, list) else []
        if rows is not self._history_rows:
            self._history_rows = list(items)
        self._update_history_summary()
        items = self._filter_upload_rows(
            items,
            query=self.history_search_edit.text(),
            status_value=str(self.history_status_filter.currentData() or ""),
        )
        items = self._paginate_upload_rows("history", items)
        self.history_table.setSortingEnabled(False)
        self.history_table.setRowCount(len(items))
        for row_index, item in enumerate(items):
            status = getattr(
                getattr(item, "status", None),
                "label",
                getattr(item, "status", ""),
            )
            values = (
                getattr(item, "upload_time", ""),
                getattr(item, "account_id", ""),
                getattr(item, "video_path", ""),
                getattr(item, "caption", ""),
                status,
                getattr(item, "post_url", "") or "",
                getattr(item, "group_name", "") or "",
                getattr(item, "video_hash", "") or "",
            )
            for col, value in enumerate(values):
                self.history_table.setItem(row_index, col, self._value_item(value))
        self.history_table.setSortingEnabled(True)

    def _update_history_summary(self) -> None:
        if not hasattr(self, "report_summary_label"):
            return
        success = sum(
            1
            for row in self._history_rows
            if self._status_value(row) == TikTokUploadStatus.SUCCESS.value
        )
        failed = sum(
            1
            for row in self._history_rows
            if self._status_value(row) == TikTokUploadStatus.FAILED.value
        )
        blocked = sum(
            1
            for row in self._history_rows
            if self._status_value(row) == TikTokUploadStatus.BLOCKED.value
        )
        accounts = {
            int(row.account_id)
            for row in self._history_rows
            if getattr(row, "account_id", None) is not None
        }
        successful_accounts = {
            int(row.account_id)
            for row in self._history_rows
            if getattr(row, "account_id", None) is not None
            and self._status_value(row) == TikTokUploadStatus.SUCCESS.value
        }
        error_accounts = {
            int(row.account_id)
            for row in self._history_rows
            if getattr(row, "account_id", None) is not None
            and (
                self._status_value(row) == TikTokUploadStatus.FAILED.value
                or self._status_value(row) == TikTokUploadStatus.BLOCKED.value
                or bool(getattr(row, "error_message", ""))
            )
        }
        checkpoint_accounts = {
            int(row.account_id)
            for row in self._history_rows
            if getattr(row, "account_id", None) is not None
            and "checkpoint" in str(getattr(row, "error_message", "") or "").casefold()
        }
        self.report_summary_label.setText(
            f"{success} success / {failed} failed / {blocked} blocked / "
            f"{len(successful_accounts)} "
            f"successful account(s) / {len(error_accounts)} error account(s) / "
            f"{len(checkpoint_accounts)} checkpoint account(s) / {len(accounts)} total account(s)"
        )

    def _reset_upload_page(self, kind: str) -> None:
        setattr(self, f"_{kind}_page", 0)
        self._apply_upload_page(kind)

    def _change_upload_page(self, kind: str, delta: int) -> None:
        current = int(getattr(self, f"_{kind}_page", 0) or 0)
        setattr(self, f"_{kind}_page", max(0, current + delta))
        self._apply_upload_page(kind)

    def _apply_upload_page(self, kind: str) -> None:
        if kind == "scheduled":
            self._apply_scheduled(self._scheduled_rows)
        elif kind == "queue":
            self._apply_queue(self._queue_rows)
        elif kind == "history":
            self._apply_history(self._history_rows)

    def _paginate_upload_rows(self, kind: str, rows: list[Any]) -> list[Any]:
        page_size_spin = getattr(self, f"{kind}_page_size_spin")
        page_size = max(1, int(page_size_spin.value()))
        total = len(rows)
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(max(0, int(getattr(self, f"_{kind}_page", 0) or 0)), total_pages - 1)
        setattr(self, f"_{kind}_page", page)
        prev_button = getattr(self, f"{kind}_prev_button")
        next_button = getattr(self, f"{kind}_next_button")
        page_label = getattr(self, f"{kind}_page_label")
        prev_button.setEnabled(page > 0)
        next_button.setEnabled(page < total_pages - 1)
        page_label.setText(
            tr(
                "tiktok_manager.page_summary",
                page=page + 1,
                pages=total_pages,
                count=total,
            )
        )
        start = page * page_size
        return rows[start : start + page_size]

    @staticmethod
    def _value_item(value: object) -> QTableWidgetItem:
        item = _SortAwareTableItem()
        if isinstance(value, int):
            item.setData(Qt.ItemDataRole.DisplayRole, value)
            item.setData(Qt.ItemDataRole.UserRole, value)
        else:
            item.setText(str(value))
        return item

    @staticmethod
    def _checkable_value_item(value: object) -> QTableWidgetItem:
        item = TikTokManagerPage._value_item(value)
        item.setFlags(
            item.flags()
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        item.setCheckState(Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, value)
        return item

    def _filter_upload_rows(
        self,
        rows: list[Any],
        *,
        query: str,
        status_value: str | None,
    ) -> list[Any]:
        needle = query.strip().casefold()
        filtered: list[Any] = []
        for row in rows:
            if status_value and self._status_value(row) != status_value:
                continue
            haystack = " ".join(
                str(value or "")
                for value in (
                    getattr(row, "id", ""),
                    getattr(row, "account_id", ""),
                    getattr(row, "video_path", ""),
                    getattr(row, "caption", ""),
                    getattr(row, "group_name", ""),
                    getattr(row, "video_hash", ""),
                    self._status_value(row),
                    getattr(row, "post_url", ""),
                )
            ).casefold()
            if not needle or needle in haystack:
                filtered.append(row)
        return filtered

    @staticmethod
    def _bool_label(value: object) -> str:
        key = "yes" if bool(value) else "no"
        return tr(f"tiktok_manager.{key}")

    def _post_action_label(self, item: object) -> str:
        if bool(getattr(item, "delete_after_success", False)):
            return tr("tiktok_manager.col_delete")
        if bool(getattr(item, "move_to_uploaded", False)):
            return "Move"
        return ""

    @staticmethod
    def _groups_label(value: object) -> str:
        if isinstance(value, list):
            return ", ".join(str(item).strip() for item in value if str(item).strip())
        return str(value or "")

    def _selected_account_id(self) -> int | None:
        value = self.account_combo.currentData()
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _selected_upload_group_name(self) -> str | None:
        value = self.upload_group_filter.currentData()
        if value in (None, _GROUP_FILTER_ALL, _GROUP_FILTER_UNGROUPED):
            return None
        return self._normalize_group_name(value) or None

    def _selected_table_account_id(self) -> int | None:
        row = self.accounts_table.currentRow()
        if row < 0:
            return None
        item = self.accounts_table.item(row, 1)
        if item is None:
            return None
        try:
            return int(item.text())
        except (TypeError, ValueError):
            return None

    def _checked_table_account_ids(self) -> list[int]:
        account_ids: list[int] = []
        for row in range(self.accounts_table.rowCount()):
            item = self.accounts_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            try:
                account_ids.append(int(item.data(Qt.ItemDataRole.UserRole)))
            except (TypeError, ValueError):
                continue
        return account_ids

    def _account_by_id(self, account_id: int) -> Any | None:
        for account in self._account_rows:
            if int(getattr(account, "id", 0) or 0) == account_id:
                return account
        return None

    def _selected_queue_id(self) -> int | None:
        rows = checked_or_selected_table_rows(self.queue_table)
        row = rows[0] if rows else self.queue_table.currentRow()
        if row < 0:
            return None
        item = self.queue_table.item(row, 0)
        if item is None:
            return None
        try:
            return int(item.text())
        except (TypeError, ValueError):
            return None

    def _selected_scheduled_id(self) -> int | None:
        rows = checked_or_selected_table_rows(self.scheduled_table)
        row = rows[0] if rows else self.scheduled_table.currentRow()
        if row < 0:
            return None
        item = self.scheduled_table.item(row, 0)
        if item is None:
            return None
        try:
            return int(item.text())
        except (TypeError, ValueError):
            return None

    def _selected_account_row(self) -> Any | None:
        account_id = self._selected_table_account_id()
        if account_id is None:
            return None
        for account in self._account_rows:
            if int(getattr(account, "id", 0) or 0) == account_id:
                return account
        return None

    def _spawn(self, coro_factory: Any) -> Any:
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._workers.append(worker)
        worker.finished.connect(
            lambda: self._workers.remove(worker) if worker in self._workers else None
        )
        return worker


# --- TikTok cookie guide dialog ---------------------------------------------


class _TikTokCopyRow(QFrame):
    """Một dòng hiển thị value + nút copy ở bên phải."""

    def __init__(self, value: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "QFrame{background:#0f172a;border:1px solid #1f2937;border-radius:6px;}"
            "QLineEdit{background:transparent;border:none;color:#e5e7eb;font-family:Consolas,'Courier New',monospace;font-size:12px;}"
            "QPushButton{background:#1d4ed8;color:#ffffff;border:none;border-radius:4px;padding:4px 10px;font-weight:600;}"
            "QPushButton:hover{background:#2563eb;}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)

        self._value = value
        self._field = QLineEdit(value)
        self._field.setReadOnly(True)
        self._field.setCursorPosition(0)
        layout.addWidget(self._field, 1)

        self._copy_btn = QPushButton("Sao chép")
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_value)
        layout.addWidget(self._copy_btn)

    def _copy_value(self) -> None:
        QApplication.clipboard().setText(self._value)
        original = self._copy_btn.text()
        self._copy_btn.setText("Đã sao chép ✓")
        self._copy_btn.setStyleSheet(
            "QPushButton{background:#16a34a;color:#ffffff;border:none;border-radius:4px;padding:4px 10px;font-weight:600;}"
        )

        def _restore() -> None:
            self._copy_btn.setText(original)
            self._copy_btn.setStyleSheet("")

        from PySide6.QtCore import QTimer

        QTimer.singleShot(1200, _restore)


class TikTokCookieGuideDialog(QDialog):
    """Hướng dẫn chi tiết cách lấy cookie TikTok để dùng cho phần mềm.

    Thiết kế: chia thành các bước rõ ràng, mỗi bước có:
      - Tiêu đề + mô tả ngắn
      - Link bấm được mở trình duyệt
      - Khối "copy" cho URL/extension … để người dùng dán nhanh.
    """

    VIDEO_TUTORIAL_URL = "https://www.youtube.com/watch?v=CxpVe-j3iyI"
    TIKTOK_URL = "https://www.tiktok.com/"
    CHROME_EXT_URL = (
        "https://chromewebstore.google.com/detail/get-cookiestxt-locally/"
        "cclelndahbckbenkjhflpdbgdldlbecc"
    )
    EDITTHISCOOKIE_URL = (
        "https://chromewebstore.google.com/detail/editthiscookie/"
        "fngmhnnpilhplaeedifhccceomclgfbg"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Hướng dẫn lấy cookie TikTok")
        self.setMinimumSize(820, 640)
        self.setStyleSheet(
            "QDialog{background:#0b1220;}"
            "QLabel{color:#e5e7eb;font-size:13px;}"
            "QLabel#H1{font-size:18px;font-weight:700;color:#f9fafb;}"
            "QLabel#H2{font-size:14px;font-weight:700;color:#93c5fd;}"
            "QLabel#Note{color:#fbbf24;font-size:12px;}"
            "QLabel a{color:#60a5fa;text-decoration:underline;}"
            "QFrame#Card{background:#111827;border:1px solid #1f2937;border-radius:10px;}"
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 12)
        outer.setSpacing(10)

        title = QLabel("Hướng dẫn chi tiết — Lấy cookie TikTok")
        title.setObjectName("H1")
        outer.addWidget(title)

        # --- video tutorial banner ----------------------------------------------
        video_banner = QFrame()
        video_banner.setStyleSheet(
            "QFrame{background:#7f1d1d;border:1px solid #b91c1c;border-radius:8px;}"
            "QLabel{color:#ffffff;}"
            "QLabel#VideoTitle{font-size:14px;font-weight:700;}"
            "QLabel a{color:#fde68a;font-weight:700;text-decoration:underline;}"
        )
        video_layout = QHBoxLayout(video_banner)
        video_layout.setContentsMargins(14, 10, 14, 10)
        video_layout.setSpacing(10)

        play_icon = QLabel("▶")
        play_icon.setStyleSheet("font-size:22px;color:#ffffff;")
        video_layout.addWidget(play_icon)

        video_text = QLabel(
            '<span id="VideoTitle"><b>Video hướng dẫn trên YouTube</b></span><br/>'
            f'<a href="{self.VIDEO_TUTORIAL_URL}">{self.VIDEO_TUTORIAL_URL}</a>'
            ' &nbsp;— bấm để xem từng bước trực quan trong trình duyệt.'
        )
        video_text.setWordWrap(True)
        video_text.setOpenExternalLinks(True)
        video_text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        video_layout.addWidget(video_text, 1)

        open_video_btn = QPushButton("Mở video")
        open_video_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_video_btn.setStyleSheet(
            "QPushButton{background:#dc2626;color:#ffffff;border:none;"
            "border-radius:6px;padding:6px 14px;font-weight:700;}"
            "QPushButton:hover{background:#ef4444;}"
        )
        open_video_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.VIDEO_TUTORIAL_URL))
        )
        video_layout.addWidget(open_video_btn)

        outer.addWidget(video_banner)

        outer.addWidget(_TikTokCopyRow(self.VIDEO_TUTORIAL_URL))

        intro = QLabel(
            "Có 2 cách. <b>Cách A</b> dùng tiện ích trình duyệt "
            "<i>Get cookies.txt LOCALLY</i> để xuất file <code>cookies.txt</code> "
            "(khuyến nghị, nhanh nhất). <b>Cách B</b> dùng <i>EditThisCookie</i> "
            "để xuất file <code>cookies.json</code>. Sau khi có file, dán vào ô "
            "<b>Cookie</b> trong form Tài khoản TikTok."
        )
        intro.setWordWrap(True)
        intro.setOpenExternalLinks(True)
        outer.addWidget(intro)

        # --- scroll container ----------------------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 8, 0)
        body_layout.setSpacing(14)
        scroll.setWidget(body)

        # ===== Cách A: Get cookies.txt LOCALLY ===================================
        body_layout.addWidget(self._section_header("CÁCH A — Get cookies.txt LOCALLY (khuyến nghị)"))

        body_layout.addWidget(
            self._step_card(
                "Bước A1. Cài tiện ích Get cookies.txt LOCALLY",
                [
                    "Mở Chrome Web Store và bấm <b>Add to Chrome</b> để cài tiện ích "
                    "<b>Get cookies.txt LOCALLY</b>:",
                ],
                link_label="Mở trang cài đặt tiện ích",
                link_url=self.CHROME_EXT_URL,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A2. Đăng nhập TikTok",
                [
                    "Mở trang TikTok và đăng nhập tài khoản bạn muốn dùng để đăng video:",
                ],
                link_label="Mở tiktok.com",
                link_url=self.TIKTOK_URL,
                extra_lines=[
                    "Chú ý: phải đăng nhập đến mức thấy avatar/feed cá nhân, "
                    "không chỉ xem trang chủ ẩn danh.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A3. Xuất cookies.txt",
                [
                    "Khi đang ở trang TikTok đã đăng nhập:",
                    "• Bấm icon tiện ích (puzzle) trên thanh công cụ Chrome.",
                    "• Chọn <b>Get cookies.txt LOCALLY</b>.",
                    "• Bấm <b>Export</b> (hoặc <b>Export As</b> để chọn thư mục).",
                    "Trình duyệt sẽ tải về file <code>tiktok.com_cookies.txt</code>.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A4. Dán vào NewsFlow",
                [
                    "Quay lại form <b>Quản lý TikTok → Tài khoản</b>:",
                    "• Bấm nút <b>Chọn</b> ở dòng <b>Cookie</b>.",
                    "• Trỏ tới file <code>tiktok.com_cookies.txt</code> vừa tải.",
                    "• Điền <b>Tên đăng nhập</b> (vd: <code>@username</code>).",
                    "• Bấm <b>Lưu tài khoản TikTok</b>.",
                    "Phần mềm sẽ kiểm tra phiên — nếu cookie hết hạn, đăng nhập "
                    "lại trên trình duyệt và xuất lại cookie mới.",
                ],
            )
        )

        # ===== Cách B: EditThisCookie ============================================
        body_layout.addWidget(self._section_header("CÁCH B — EditThisCookie (xuất JSON)"))

        body_layout.addWidget(
            self._step_card(
                "Bước B1. Cài tiện ích EditThisCookie",
                [
                    "Mở Chrome Web Store và cài <b>EditThisCookie</b>:",
                ],
                link_label="Mở trang cài đặt tiện ích",
                link_url=self.EDITTHISCOOKIE_URL,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước B2. Đăng nhập TikTok và xuất cookie",
                [
                    "Mở tiktok.com → đăng nhập → bấm icon EditThisCookie "
                    "(hình bánh quy 🍪) → bấm nút <b>Export</b> (mũi tên đi ra).",
                    "Tiện ích sẽ copy chuỗi JSON vào clipboard. Mở Notepad "
                    "(hoặc bất kỳ editor nào), dán vào và lưu thành file "
                    "<code>cookies.json</code>.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước B3. Dán vào NewsFlow",
                [
                    "Quay lại form <b>Quản lý TikTok → Tài khoản</b>:",
                    "• Bấm nút <b>Chọn</b> ở dòng <b>Cookie</b>.",
                    "• Trỏ tới file <code>cookies.json</code> vừa lưu.",
                    "• Điền <b>Tên đăng nhập</b> rồi <b>Lưu tài khoản TikTok</b>.",
                ],
            )
        )

        # ===== Khắc phục sự cố ==================================================
        body_layout.addWidget(self._section_header("KHẮC PHỤC SỰ CỐ THƯỜNG GẶP"))

        body_layout.addWidget(
            self._step_card(
                "Cookie hết hạn / không đăng được",
                [
                    "TikTok thường xoay session sau vài ngày, đặc biệt khi đổi "
                    "thiết bị/IP. Nếu phần mềm báo phiên không hợp lệ:",
                    "• Mở lại trình duyệt, đăng nhập lại tiktok.com.",
                    "• Xuất cookie mới (Bước A3 hoặc B2).",
                    "• Bấm <b>Cập nhật mục chọn</b> trong tab Tài khoản để thay "
                    "cookie mới cho account đã lưu.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Đăng nhập 2FA / OTP",
                [
                    "Nếu tài khoản bật 2FA, cookie xuất ra <b>vẫn hợp lệ</b> "
                    "vì lần đăng nhập đầu đã qua bước OTP. Chỉ cần xuất sau khi "
                    "đã đăng nhập thành công.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Cảnh báo bảo mật",
                [
                    "<b>Không chia sẻ file cookie cho người khác.</b> Cookie "
                    "tương đương với việc đưa quyền đăng nhập tài khoản TikTok "
                    "của bạn cho họ. Lưu file cookie ở thư mục riêng và không "
                    "đưa lên cloud công khai.",
                ],
            )
        )

        # ===== Footer ===========================================================
        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        button_box.rejected.connect(self.reject)
        button_box.accepted.connect(self.accept)
        outer.addWidget(button_box)

    # --- builders ----------------------------------------------------------------

    @staticmethod
    def _section_header(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("H2")
        return label

    def _step_card(
        self,
        title: str,
        paragraphs: list[str],
        *,
        link_label: str | None = None,
        link_url: str | None = None,
        copy_value: str | None = None,
        extra_lines: list[str] | None = None,
        code_block: str | None = None,
    ) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        title_label = QLabel(f"<b>{title}</b>")
        title_label.setStyleSheet("color:#f9fafb;font-size:13px;")
        title_label.setWordWrap(True)
        layout.addWidget(title_label)

        for para in paragraphs:
            lbl = QLabel(para)
            lbl.setWordWrap(True)
            lbl.setOpenExternalLinks(True)
            lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextBrowserInteraction
            )
            layout.addWidget(lbl)

        if link_label and link_url:
            link = QLabel(f'<a href="{link_url}">{link_label} ↗</a>')
            link.setOpenExternalLinks(True)
            link.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextBrowserInteraction
            )
            layout.addWidget(link)

        if copy_value:
            layout.addWidget(_TikTokCopyRow(copy_value))

        if extra_lines:
            for line in extra_lines:
                lbl = QLabel(line)
                lbl.setWordWrap(True)
                lbl.setOpenExternalLinks(True)
                lbl.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextBrowserInteraction
                )
                layout.addWidget(lbl)

        if code_block:
            code_field = QLabel(f"<pre style='margin:0'>{code_block}</pre>")
            code_field.setStyleSheet(
                "background:#0f172a;border:1px solid #1f2937;border-radius:6px;"
                "padding:8px;color:#e5e7eb;font-family:Consolas,'Courier New',monospace;font-size:12px;"
            )
            code_field.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            layout.addWidget(code_field)

        return card


__all__ = ["TikTokManagerPage"]
