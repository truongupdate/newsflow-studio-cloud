"""Auto Video Publisher - Complete automated news-to-video pipeline."""

from __future__ import annotations

import logging
import os
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.services.auto_publish.pipeline import AutoPublishPipeline
from app.ui._auto_publish_backend import get_auto_publish_pipeline
from PySide6.QtCore import QPoint, QDateTime, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.ui.dialogs.auto_publish_settings_dialog import AutoPublishSettingsDialog
from app_newsflow_legacy.services.account_video_profile import merge_profile_into_overlay, profile_key
from app_newsflow_legacy.ui.helpers.crawl_tester import test_crawl_sync_simple
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.services.render_service import repair_text_artifacts

logger = logging.getLogger(__name__)


 


class AutoVideoPublisherPage(BasePage):
    """Main page for automated news-to-video publishing pipeline."""

    log_requested = Signal(str)
    _jobs_refresh_finished_signal = Signal(object, int)
    _jobs_refresh_failed_signal = Signal(str, int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.crawled_articles = []  # Store crawled articles for testing
        self.generated_script = None  # Store generated script
        self.db = None
        self.pipeline = None
        self._pipeline_factory: Callable[[], AutoPublishPipeline] = get_auto_publish_pipeline
        self._active_job_id: str | None = None
        self._jobs_by_row: dict[int, Any] = {}
        self._jobs_refresh_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="auto-publish-jobs-refresh",
        )
        self._jobs_refresh_in_flight = False
        self._jobs_refresh_show_errors = False
        self._jobs_refresh_generation = 0
        self._jobs_refresh_alive = True
        self._jobs_table_signature: tuple[Any, ...] | None = None
        self.is_running = False
        self._status_timer = QTimer(self)
        # Poll gently while renders are running. The backend already writes
        # progress to SQLite; refreshing the full jobs table too often can make
        # the desktop window appear unresponsive on heavy MoviePy/TTS batches.
        self._status_timer.setInterval(5000)
        self._status_timer.timeout.connect(self._poll_pipeline)
        self._jobs_refresh_finished_signal.connect(self._on_jobs_refresh_finished)
        self._jobs_refresh_failed_signal.connect(self._on_jobs_refresh_failed)
        
        self._build_ui()

    def _build_ui(self):
        """Build the main UI with tabs like other managers."""
        # Main layout
        layout = self.content_layout
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header with title and action button
        header = self._build_header()
        layout.addWidget(header)

        # Create tab widget
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        
        # Build all tabs
        self.tabs.addTab(self._build_overview_tab(), "Tổng quan")
        self.tabs.addTab(self._build_jobs_tab(), "Danh sách Jobs")
        # Settings tabs moved to dedicated Settings dialog
        
        layout.addWidget(self.tabs)

    def _build_header(self) -> QWidget:
        """Build header section."""
        header_widget = QWidget()
        header_widget.setObjectName("pageHeader")
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(24, 20, 24, 20)

        # Title section
        title_widget = QWidget()
        title_layout = QVBoxLayout(title_widget)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(4)
        
        title_label = QLabel("Đăng Video Tự Động")
        title_label.setObjectName("pageTitle")
        title_layout.addWidget(title_label)
        
        subtitle_label = QLabel(
            "Pipeline tự động: Crawl tin → Tạo kịch bản → Render video → Đăng bài"
        )
        subtitle_label.setObjectName("pageSubtitle")
        subtitle_label.setWordWrap(True)
        title_layout.addWidget(subtitle_label)
        
        header_layout.addWidget(title_widget, 1)
        
        # Action button
        self.pipeline_btn = QPushButton("Khởi động Pipeline")
        self.pipeline_btn.setObjectName("primaryButton")
        self.pipeline_btn.setMinimumHeight(44)
        self.pipeline_btn.setMinimumWidth(180)
        self.pipeline_btn.clicked.connect(self._toggle_pipeline)
        
        # Action buttons layout
        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(12)
        
        self.settings_btn = QPushButton("⚙️ Cài đặt")
        self.settings_btn.setObjectName("secondaryButton")
        self.settings_btn.setMinimumHeight(44)
        self.settings_btn.setMinimumWidth(140)
        self.settings_btn.clicked.connect(self._open_settings)
        buttons_layout.addWidget(self.settings_btn)
        
        buttons_layout.addWidget(self.pipeline_btn)
        header_layout.addLayout(buttons_layout)
        
        return header_widget

    def _build_overview_tab(self) -> QWidget:
        """Build overview tab with pipeline status."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(20)

        # Pipeline status overview
        status_group = QGroupBox("Tổng quan Pipeline")
        status_layout = QHBoxLayout()
        status_layout.setSpacing(16)
        
        # Stats cards
        self.stats_crawled = self._create_stat_card("Đã crawl", "0", "#8B4513")
        self.stats_scripted = self._create_stat_card("Đã tạo kịch bản", "0", "#556B2F")
        self.stats_rendered = self._create_stat_card("Đã render", "0", "#8B0000")
        self.stats_published = self._create_stat_card("Đã đăng", "0", "#006400")
        
        status_layout.addWidget(self.stats_crawled)
        status_layout.addWidget(self.stats_scripted)
        status_layout.addWidget(self.stats_rendered)
        status_layout.addWidget(self.stats_published)
        
        status_group.setLayout(status_layout)
        layout.addWidget(status_group)

        # Control buttons
        control_group = QGroupBox("Điều khiển Pipeline")
        control_layout = QHBoxLayout()
        control_layout.setSpacing(12)
        
        self.stop_btn = QPushButton("Tạm dừng Pipeline")
        self.stop_btn.clicked.connect(self._stop_pipeline)
        self.stop_btn.setMinimumHeight(40)
        self.stop_btn.setEnabled(False)
        
        self.refresh_btn = QPushButton("Làm mới")
        self.refresh_btn.clicked.connect(self._refresh_stats)
        self.refresh_btn.setMinimumHeight(40)
        
        control_layout.addWidget(self.stop_btn)
        control_layout.addWidget(self.refresh_btn)
        control_layout.addStretch()
        
        control_group.setLayout(control_layout)
        layout.addWidget(control_group)

        # Recent activity log
        log_group = QGroupBox("📋 Nhật ký hoạt động gần đây")
        log_layout = QVBoxLayout()
        
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumHeight(200)
        self.log_text.setPlaceholderText("Nhật ký hoạt động sẽ hiển thị ở đây...")
        
        log_layout.addWidget(self.log_text)
        log_group.setLayout(log_layout)
        layout.addWidget(log_group)

        layout.addStretch()
        return tab

    def _build_jobs_tab(self) -> QWidget:
        """Build jobs list tab.

        Layout: a toolbar row (Show Logs / Clear Logs / Open output folder)
        sits above a 10-column jobs table that surfaces every state the user
        cares about per job: which platform+account it targets, where each
        pipeline stage is at, and the current status. The two extra columns
        ("Nền tảng / Tài khoản", "Tiến trình") were added so the user can tell
        why one job is rendering while another is already posting.
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        # Control buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)

        show_logs_btn = QPushButton("📄 Show Logs")
        show_logs_btn.setMinimumHeight(36)
        show_logs_btn.clicked.connect(self._show_logs)
        btn_layout.addWidget(show_logs_btn)

        clear_logs_btn = QPushButton("🧹 Dọn dẹp logs")
        clear_logs_btn.setMinimumHeight(36)
        clear_logs_btn.setToolTip(
            "Xoá nhật ký ở khung Tổng quan và xoá các job đã kết thúc khỏi danh sách."
        )
        clear_logs_btn.clicked.connect(self._clear_logs)
        btn_layout.addWidget(clear_logs_btn)

        open_output_btn = QPushButton("📁 Mở thư mục video")
        open_output_btn.setMinimumHeight(36)
        open_output_btn.setToolTip("Mở thư mục chứa video đã render trong Explorer.")
        open_output_btn.clicked.connect(self._open_output_folder)
        btn_layout.addWidget(open_output_btn)

        choose_output_btn = QPushButton("📂 Chọn thư mục lưu")
        choose_output_btn.setMinimumHeight(36)
        choose_output_btn.setToolTip(
            "Đổi thư mục Auto Publish lưu video render — áp dụng cho mọi job sau."
        )
        choose_output_btn.clicked.connect(self._choose_output_folder)
        btn_layout.addWidget(choose_output_btn)

        delete_rendered_btn = QPushButton("🗑️ Xóa media đã render")
        delete_rendered_btn.setMinimumHeight(36)
        delete_rendered_btn.setToolTip(
            "Xóa video, file âm thanh và ảnh bìa/ảnh render trong thư mục lưu hiện tại. Không xóa file khác."
        )
        delete_rendered_btn.clicked.connect(self._delete_rendered_videos)
        btn_layout.addWidget(delete_rendered_btn)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        # Jobs table — ID, article metadata, platform/account, 4 pipeline
        # stage badges, current stage label, schedule/status, action.
        self.jobs_table = QTableWidget()
        self.jobs_table.setColumnCount(13)
        self.jobs_table.setHorizontalHeaderLabels([
            "ID",
            "Tiêu đề bài viết",
            "Nguồn tin",
            "Thể loại",
            "Nền tảng / Tài khoản",
            "Crawl",
            "Kịch bản",
            "Render",
            "Đăng bài",
            "Tiến trình",
            "Hẹn/đăng lúc",
            "Trạng thái",
            "Thao tác",
        ])
        header = self.jobs_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(10, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(11, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(12, QHeaderView.ResizeMode.ResizeToContents)

        for col, width in ((5, 70), (6, 80), (7, 70), (8, 80)):
            self.jobs_table.setColumnWidth(col, width)

        self.jobs_table.setAlternatingRowColors(True)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.jobs_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.jobs_table.customContextMenuRequested.connect(self._show_jobs_context_menu)
        self.jobs_table.verticalHeader().setVisible(False)

        layout.addWidget(self.jobs_table)

        return tab

    # ===================================================================
    # DEPRECATED: These tab methods have been moved to AutoPublishSettingsDialog
    # Keeping them here temporarily for reference
    # ===================================================================

    def _build_news_source_tab(self) -> QWidget:
        """Build news source configuration tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        form_group = QGroupBox("Cấu hình nguồn tin")
        form = QFormLayout()
        form.setSpacing(12)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        self.news_source = QComboBox()
        self.news_source.addItems([
            "VnExpress", "Dân Trí", "Thanh Niên", "Tuổi Trẻ", "Vietnamnet",
            "Kênh 14", "Znews", "Soha", "Người Đưa Tin", "Tiền Phong",
            "Người Lao Động", "Reuters", "BBC", "AP News"
        ])
        form.addRow("Nguồn tin:", self.news_source)

        self.news_category = QComboBox()
        self.news_category.addItems(["Thời sự", "Kinh doanh", "Công nghệ", "Giải trí", "Thể thao"])
        form.addRow("Danh mục:", self.news_category)

        self.news_count = QSpinBox()
        self.news_count.setRange(1, 50)
        self.news_count.setValue(5)
        form.addRow("Số lượng tin:", self.news_count)

        self.news_keywords = QLineEdit()
        self.news_keywords.setPlaceholderText("Từ khóa tìm kiếm (phân cách bằng dấu phẩy)")
        form.addRow("Từ khóa:", self.news_keywords)

        form_group.setLayout(form)
        layout.addWidget(form_group)
        
        
        # Test button
        test_button = QPushButton("🧪 Test kết nối nguồn tin")
        test_button.setMinimumHeight(40)
        test_button.clicked.connect(self._test_news_source)
        layout.addWidget(test_button)
        
        layout.addStretch()

        return tab

    def _build_script_tab(self) -> QWidget:
        """Build script generation configuration tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        form_group = QGroupBox("Cấu hình tạo kịch bản")
        form = QFormLayout()
        form.setSpacing(12)

        self.script_style = QComboBox()
        self.script_style.addItems(["Tin tức nghiêm túc", "Tin tức giải trí", "Phân tích chuyên sâu"])
        form.addRow("Phong cách:", self.script_style)

        self.script_length = QComboBox()
        self.script_length.addItems(["Ngắn (30s-1p)", "Trung bình (1-3p)", "Dài (3-5p)"])
        form.addRow("Độ dài:", self.script_length)

        self.script_tone = QComboBox()
        self.script_tone.addItems(["Chuyên nghiệp", "Thân thiện", "Hài hước"])
        form.addRow("Giọng điệu:", self.script_tone)

        self.use_ai_enhancement = QCheckBox("Tối ưu nội dung bằng AI")
        self.use_ai_enhancement.setChecked(True)
        form.addRow("", self.use_ai_enhancement)

        form_group.setLayout(form)
        layout.addWidget(form_group)
        
        
        # Test button
        test_button = QPushButton("🧪 Test tạo kịch bản mẫu")
        test_button.setMinimumHeight(40)
        test_button.clicked.connect(self._test_script_generation)
        layout.addWidget(test_button)
        
        layout.addStretch()

        return tab

    def _build_render_tab(self) -> QWidget:
        """Build video render configuration tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        form_group = QGroupBox("Cấu hình Render Video")
        form = QFormLayout()
        form.setSpacing(12)

        self.video_resolution = QComboBox()
        self.video_resolution.addItems(
            ["720x1280 (Vertical HD)", "1080x1920 (Shorts/TikTok)", "1280x720 (HD)"]
        )
        form.addRow("Độ phân giải:", self.video_resolution)

        self.video_fps = QComboBox()
        self.video_fps.addItems(["24 FPS", "30 FPS", "60 FPS"])
        self.video_fps.setCurrentIndex(1)
        form.addRow("FPS:", self.video_fps)

        self.video_quality = QComboBox()
        self.video_quality.addItems(["Thấp", "Trung bình", "Cao", "Rất cao"])
        self.video_quality.setCurrentIndex(2)
        form.addRow("Chất lượng:", self.video_quality)

        self.add_subtitles = QCheckBox("Thêm phụ đề tự động")
        self.add_subtitles.setChecked(True)
        form.addRow("", self.add_subtitles)

        self.add_background_music = QCheckBox("Thêm nhạc nền")
        self.add_background_music.setChecked(True)
        form.addRow("", self.add_background_music)

        form_group.setLayout(form)
        layout.addWidget(form_group)
        
        
        # Test button
        test_button = QPushButton("🧪 Test render video")
        test_button.setMinimumHeight(40)
        test_button.clicked.connect(self._test_render)
        layout.addWidget(test_button)
        
        layout.addStretch()

        return tab

    def _build_publish_tab(self) -> QWidget:
        """Build publish configuration tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        # === Video Selection ===
        video_group = QGroupBox("Chọn Video")
        video_form = QFormLayout()
        video_form.setSpacing(12)
        
        # Video folder
        folder_layout = QHBoxLayout()
        self.video_folder = QLineEdit()
        self.video_folder.setPlaceholderText("Chọn thư mục chứa video...")
        folder_layout.addWidget(self.video_folder)
        
        browse_folder_btn = QPushButton("Duyệt...")
        browse_folder_btn.clicked.connect(self._browse_video_folder)
        folder_layout.addWidget(browse_folder_btn)
        
        video_form.addRow("Thư mục video:", folder_layout)
        
        # Video file
        video_layout = QHBoxLayout()
        self.video_file = QComboBox()
        self.video_file.addItem("-- Chọn video --")
        video_layout.addWidget(self.video_file)
        
        refresh_btn = QPushButton("Làm mới")
        refresh_btn.clicked.connect(self._refresh_video_list)
        video_layout.addWidget(refresh_btn)
        
        video_form.addRow("Chọn video:", video_layout)
        
        video_group.setLayout(video_form)
        layout.addWidget(video_group)

        # === Account Selection ===
        account_group = QGroupBox("Chọn Tài khoản Đăng")
        account_form = QFormLayout()
        account_form.setSpacing(12)
        
        # Platform checkboxes
        self.publish_youtube = QCheckBox("YouTube")
        self.publish_youtube.setChecked(True)
        self.publish_youtube.stateChanged.connect(self._update_account_list)
        account_form.addRow("Nền tảng:", self.publish_youtube)
        
        self.publish_facebook = QCheckBox("Facebook")
        self.publish_facebook.stateChanged.connect(self._update_account_list)
        account_form.addRow("", self.publish_facebook)
        
        self.publish_tiktok = QCheckBox("TikTok")
        self.publish_tiktok.stateChanged.connect(self._update_account_list)
        account_form.addRow("", self.publish_tiktok)
        
        # Account selector
        self.account_selector = QComboBox()
        self.account_selector.addItem("-- Chọn tài khoản --")
        account_form.addRow("Tài khoản:", self.account_selector)
        
        # Account group selector
        self.account_group = QComboBox()
        self.account_group.addItem("-- Không dùng nhóm --")
        self.account_group.addItem("Nhóm 1: Kênh chính")
        self.account_group.addItem("Nhóm 2: Kênh phụ")
        self.account_group.setToolTip("Đăng lên nhiều kênh cùng lúc")
        account_form.addRow("Nhóm tài khoản:", self.account_group)
        
        account_group.setLayout(account_form)
        layout.addWidget(account_group)

        # === Auto-generate Options ===
        form_group = QGroupBox("Tùy chọn Tự động")
        form = QFormLayout()
        form.setSpacing(12)

        self.auto_title = QCheckBox("Tự động tạo tiêu đề")
        self.auto_title.setChecked(True)
        form.addRow("", self.auto_title)

        self.auto_description = QCheckBox("Tự động tạo mô tả")
        self.auto_description.setChecked(True)
        form.addRow("", self.auto_description)

        self.auto_tags = QCheckBox("Tự động thêm tags")
        self.auto_tags.setChecked(True)
        form.addRow("", self.auto_tags)

        form_group.setLayout(form)
        layout.addWidget(form_group)
        
        # Test button
        test_button = QPushButton("🧪 Test đăng bài")
        test_button.setMinimumHeight(40)
        test_button.clicked.connect(self._test_publish)
        layout.addWidget(test_button)
        
        layout.addStretch()

        return tab


    def _build_schedule_tab(self) -> QWidget:
        """Build schedule configuration tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        form_group = QGroupBox("Cấu hình Lịch tự động")
        form = QFormLayout()
        form.setSpacing(12)

        self.enable_schedule = QCheckBox("Kích hoạt lịch tự động")
        form.addRow("", self.enable_schedule)

        self.schedule_frequency = QComboBox()
        self.schedule_frequency.addItems([
            "Mỗi giờ",
            "Mỗi 2 giờ",
            "Mỗi 4 giờ",
            "Mỗi 6 giờ",
            "Mỗi 12 giờ",
            "Mỗi ngày"
        ])
        form.addRow("Tần suất:", self.schedule_frequency)

        self.schedule_start = QDateTimeEdit()
        self.schedule_start.setDateTime(QDateTime.currentDateTime())
        self.schedule_start.setCalendarPopup(True)
        form.addRow("Bắt đầu từ:", self.schedule_start)

        form_group.setLayout(form)
        layout.addWidget(form_group)
        layout.addStretch()

        return tab

    def _create_stat_card(self, title: str, value: str, color: str) -> QWidget:
        """Create a stat card widget."""
        card = QWidget()
        card.setObjectName("statCard")
        card.setStyleSheet(f"""
            QWidget#statCard {{
                background-color: {color};
                border: none;
                border-radius: 8px;
                padding: 16px;
                min-height: 80px;
            }}
            QLabel#statTitle {{
                color: white;
                font-size: 13px;
                font-weight: 500;
            }}
            QLabel#statValue {{
                color: white;
                font-size: 32px;
                font-weight: bold;
            }}
        """)
        
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        
        title_label = QLabel(title)
        title_label.setObjectName("statTitle")
        layout.addWidget(title_label)
        
        value_label = QLabel(value)
        value_label.setObjectName("statValue")
        layout.addWidget(value_label)
        
        # Store reference for updates
        card.value_label = value_label
        
        return card
    @Slot()
    def _test_news_source(self):
        """Test news source connection - actually crawls articles."""
        source = self.news_source.currentText()
        count = self.news_count.value()
        
        try:
            # Crawl articles (no DB needed)
            articles = test_crawl_sync_simple(source, count)
            
            if not articles:
                QMessageBox.information(
                    self, "Ket Qua",
                    f"Khong tim thay bai bao tu {source}."
                )
                return
            
            # Store for script generation
            self.crawled_articles = articles
            
            # Show results
            result = f"Crawl thanh cong {len(articles)} bai tu {source}:\n\n"
            for i, art in enumerate(articles[:10], 1):
                title = art["title"][:70] + "..." if len(art["title"]) > 70 else art["title"]
                result += f"{i}. {title}\n"
                url_short = art['url'][:65] + "..." if len(art['url']) > 65 else art['url']
                result += f"   {url_short}\n\n"
            
            if len(articles) > 10:
                result += f"...va {len(articles) - 10} bai khac\n"
            
            result += "\nBan co the test tao kich ban tu cac bai nay."
            
            QMessageBox.information(self, "Ket Qua Crawl", result)
            logger.info(f"Crawled {len(articles)} articles from {source}")
            
        except Exception as e:
            logger.exception("Error testing crawl")
            QMessageBox.critical(
                self, "Loi Crawl",
                f"Khong the crawl: {str(e)}"
            )

    @Slot()
    def _test_script_generation(self):
        """Test script generation from crawled articles."""
        if not self.crawled_articles:
            QMessageBox.warning(
                self,
                "Chua Co Bai Bao",
                "Vui long test crawl nguon tin truoc de lay bai bao.\n\n"
                "Nhan nut [Test ket noi nguon tin] truoc."
            )
            return
        
        style = self.script_style.currentText()
        length = self.script_length.currentText()
        
        # Use first article for demo
        article = self.crawled_articles[0]
        
        # Show what we're generating from
        result = f"Dang tao kich ban tu bai:\n\n"
        result += f"Tieu de: {article['title']}\n"
        result += f"URL: {article['url'][:60]}...\n\n"
        result += f"Cau hinh:\n"
        result += f"- Phong cach: {style}\n"
        result += f"- Do dai: {length}\n\n"
        result += f"Kich ban mau:\n"
        result += f"---\n"
        result += f"Xin chao, day la mot kich ban mau ve:\n"
        result += f"{article['title'][:100]}...\n\n"
        result += f"(Trong thuc te se tao kich ban day du tu noi dung bai bao)"
        
        QMessageBox.information(
            self,
            "Ket Qua Test Kich Ban",
            result
        )
        logger.info(f"Tested script generation from: {article['title']}")

    @Slot()
    def _test_render(self):
        """Test video rendering - requires script first."""
        # Check if we have script
        if not self.generated_script:
            QMessageBox.warning(
                self,
                "Chua Co Kich Ban",
                "Khong the render video vi chua co kich ban.\n\n"
                "Workflow dung:\n"
                "1. Test crawl nguon tin → co bai bao\n"
                "2. Tao kich ban tu bai bao → co script\n"
                "3. Tim media (hinh/video) → co media files\n"
                "4. Generate voice → co audio\n"
                "5. Render video → ghep tat ca\n\n"
                "Hien tai: Ban dang o buoc 1 hoac 2.\n"
                "Vui long tao kich ban thuc (chua implement) truoc."
            )
            return
        
        quality = self.render_quality.currentText()
        resolution = self.render_resolution.currentText()
        
        QMessageBox.information(
            self,
            "Test Render Video",
            f"Se render video tu kich ban:\n\n"
            f"Tieu de: {self.generated_script.get('title', 'N/A')}\n"
            f"So segments: {len(self.generated_script.get('segments', []))}\n\n"
            f"Cau hinh:\n"
            f"• Chat luong: {quality}\n"
            f"• Do phan giai: {resolution}\n\n"
            f"TODO: Implement video rendering engine\n"
            f"- Generate voice tu script\n"
            f"- Tim/download media cho segments\n"
            f"- Ghep video voi MoviePy/FFmpeg"
        )
        logger.info(f"Testing render: {quality} - {resolution}")


    @Slot()
    def _browse_video_folder(self):
        """Browse for video folder."""
        from PySide6.QtWidgets import QFileDialog
        
        folder = QFileDialog.getExistingDirectory(
            self,
            "Chon Thu Muc Video",
            "",
            QFileDialog.Option.ShowDirsOnly
        )
        
        if folder:
            self.video_folder.setText(folder)
            self._refresh_video_list()
            logger.info(f"Selected video folder: {folder}")
    
    @Slot()
    def _refresh_video_list(self):
        """Refresh video file list from selected folder."""
        import os
        
        folder = self.video_folder.text()
        if not folder or not os.path.exists(folder):
            return
        
        self.video_file.clear()
        self.video_file.addItem("-- Chon video --")
        
        # Scan for video files
        video_extensions = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv"}
        videos = []
        
        try:
            for file in os.listdir(folder):
                if os.path.splitext(file)[1].lower() in video_extensions:
                    videos.append(file)
        except Exception as e:
            logger.error(f"Error scanning folder: {e}")
            return
        
        # Sort and add
        videos.sort()
        for video in videos:
            self.video_file.addItem(video)
        
        logger.info(f"Found {len(videos)} videos in {folder}")
    
    @Slot()
    def _update_account_list(self):
        """Update account list based on selected platforms."""
        self.account_selector.clear()
        self.account_selector.addItem("-- Chon tai khoan --")
        
        # Mock accounts for now
        if self.publish_youtube.isChecked():
            self.account_selector.addItem("YouTube: Kenh Tin Tuc AI")
            self.account_selector.addItem("YouTube: Kenh Cong Nghe")
        
        if self.publish_facebook.isChecked():
            self.account_selector.addItem("Facebook: Page AI News")
            self.account_selector.addItem("Facebook: Page Tech Daily")
        
        if self.publish_tiktok.isChecked():
            self.account_selector.addItem("TikTok: @ainews_vn")
            self.account_selector.addItem("TikTok: @tech_shorts")
        
        logger.info("Updated account list")


    @Slot()
    def _browse_video_folder(self):
        """Browse for video folder."""
        from PySide6.QtWidgets import QFileDialog
        
        folder = QFileDialog.getExistingDirectory(
            self,
            "Chọn Thư Mục Video",
            "",
            QFileDialog.Option.ShowDirsOnly
        )
        
        if folder:
            self.video_folder.setText(folder)
            self._refresh_video_list()
            logger.info(f"Selected video folder: {folder}")
    
    @Slot()
    def _refresh_video_list(self):
        """Refresh video file list from selected folder."""
        import os
        
        folder = self.video_folder.text()
        if not folder or not os.path.exists(folder):
            return
        
        self.video_file.clear()
        self.video_file.addItem("-- Chọn video --")
        
        # Scan for video files
        video_extensions = {".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv"}
        videos = []
        
        try:
            for file in os.listdir(folder):
                if os.path.splitext(file)[1].lower() in video_extensions:
                    videos.append(file)
        except Exception as e:
            logger.error(f"Error scanning folder: {e}")
            return
        
        # Sort and add
        videos.sort()
        for video in videos:
            self.video_file.addItem(video)
        
        logger.info(f"Found {len(videos)} videos in {folder}")
    
    @Slot()
    def _update_account_list(self):
        """Update account list based on selected platforms."""
        self.account_selector.clear()
        self.account_selector.addItem("-- Chọn tài khoản --")
        
        # Mock accounts for now
        if self.publish_youtube.isChecked():
            self.account_selector.addItem("YouTube: Kênh Tin Tức AI")
            self.account_selector.addItem("YouTube: Kênh Công Nghệ")
        
        if self.publish_facebook.isChecked():
            self.account_selector.addItem("Facebook: Page AI News")
            self.account_selector.addItem("Facebook: Page Tech Daily")
        
        if self.publish_tiktok.isChecked():
            self.account_selector.addItem("TikTok: @ainews_vn")
            self.account_selector.addItem("TikTok: @tech_shorts")
        
        logger.info("Updated account list")

    @Slot()
    @Slot()
    def _test_publish(self):
        """Test publishing."""
        from PySide6.QtWidgets import QMessageBox
        
        # Validate inputs
        errors = []
        
        video_folder = self.video_folder.text()
        if not video_folder:
            errors.append("• Chưa chọn thư mục video")
        
        video_file = self.video_file.currentText()
        if video_file == "-- Chọn video --":
            errors.append("• Chưa chọn file video")
        
        account = self.account_selector.currentText()
        if account == "-- Chọn tài khoản --":
            errors.append("• Chưa chọn tài khoản đăng")
        
        platforms = []
        if self.publish_youtube.isChecked():
            platforms.append("YouTube")
        if self.publish_facebook.isChecked():
            platforms.append("Facebook")
        if self.publish_tiktok.isChecked():
            platforms.append("TikTok")
        
        if not platforms:
            errors.append("• Chưa chọn nền tảng đăng")
        
        # Show errors or success
        if errors:
            QMessageBox.warning(
                self,
                "Thiếu Thông Tin",
                "Vui lòng bổ sung các thông tin sau:\n\n" + "\n".join(errors)
            )
            return
        
        # Show success
        account_group = self.account_group.currentText()
        group_info = "" if account_group == "-- Không dùng nhóm --" else f"\n• Nhóm: {account_group}"
        
        QMessageBox.information(
            self,
            "Test Đăng Bài",
            f"Thông tin đăng bài:\n\n"
            f"• Video: {video_file}\n"
            f"• Thư mục: {video_folder}\n"
            f"• Nền tảng: {', '.join(platforms)}\n"
            f"• Tài khoản: {account}{group_info}\n\n"
            f"Sẽ bắt đầu đăng bài..."
        )
        logger.info(f"Testing publish: {video_file} to {platforms} via {account}")



    def _open_settings(self):
        """Open unified settings dialog."""
        dialog = AutoPublishSettingsDialog(self)
        if dialog.exec():
            settings = dialog.get_settings()
            logger.info(f"Settings updated: {settings}")
            # The pipeline reads the persisted dialog settings when each job starts.
            QMessageBox.information(
                self,
                "Cài đặt đã lưu",
                "Các cài đặt pipeline đã được cập nhật thành công!"
            )

    def _toggle_pipeline(self):
        """Toggle pipeline start/stop."""
        if not self.is_running:
            self._start_pipeline()
        else:
            self._stop_pipeline()

    def _start_pipeline(self):
        """Create one Auto Publish job per selected account and queue them.

        New semantic (one-job-per-account):
        - Mỗi tài khoản đã tick trong dialog → 1 job riêng, pin sẵn account đó
          vào ``job.config["target_account"]`` để publisher load đúng token.
        - Mỗi job có ``entry_offset`` riêng (0..N-1) nên N tài khoản pull N bài
          RSS khác nhau, không trùng story.
        - ``concurrent_jobs`` trong dialog không còn nghĩa là "spawn bao nhiêu
          thread" mà là cap song song thực sự — ``AutoPublishPipeline`` ôm
          semaphore, các job vượt cap nằm chờ trong PENDING tới khi có slot.

        Thứ tự fan-out: lần lượt YouTube → Facebook → TikTok, trong mỗi platform
        đi theo thứ tự dialog đã lưu, để N>1 luồng ưu tiên trải đều platform
        thay vì chạy hết YT rồi mới qua FB.
        """
        try:
            pipeline = self._get_pipeline()
            settings = self._load_pipeline_settings(pipeline)
            schedule = settings.get("schedule", {}) if isinstance(settings.get("schedule"), dict) else {}
            base_config = self._build_job_config(settings)

            accounts = self._build_account_targets(schedule)
            if not accounts:
                raise RuntimeError(
                    "Chưa chọn tài khoản nào. Vào Cài đặt → Lịch đăng / Tài "
                    "khoản và tick ít nhất một tài khoản trước khi khởi động."
                )

            try:
                concurrent_jobs = max(1, int(schedule.get("concurrent_jobs") or 1))
            except (TypeError, ValueError):
                concurrent_jobs = 1

            # Push the latest "Số luồng song song" value into the pipeline gate
            # so this batch respects whatever the user just saved.
            apply_limit = getattr(pipeline, "apply_concurrency_limit", None)
            if callable(apply_limit):
                try:
                    concurrent_jobs = max(1, int(apply_limit() or concurrent_jobs))
                except Exception:
                    logger.exception("apply_concurrency_limit failed")

            try:
                videos_per_account = max(
                    0,
                    int(schedule.get("videos_per_account", 1)),
                )
            except (TypeError, ValueError):
                videos_per_account = 1
            unlimited_videos = videos_per_account == 0
            max_jobs = 0 if unlimited_videos else len(accounts) * videos_per_account

            batch_id = uuid.uuid4().hex[:8]
            slot_order = [] if unlimited_videos else list(range(max_jobs))
            initial_jobs = len(accounts) if unlimited_videos else min(len(accounts), max_jobs)
            publish_mode = str(base_config.get("publish_mode") or schedule.get("publish_mode") or "auto").lower()
            should_plan_schedule = publish_mode == "schedule"
            try:
                next_entry_offset_seed = getattr(pipeline, "next_entry_offset_seed", lambda: 0)
                entry_offset_seed = max(0, int(next_entry_offset_seed() or 0))
            except Exception:
                logger.exception("Failed to read next entry offset seed; using 0")
                entry_offset_seed = 0
            created_ids: list[str] = []
            for entry_offset, account in enumerate(accounts):
                if len(created_ids) >= initial_jobs:
                    break
                job_config = dict(base_config)
                job_config["entry_offset"] = entry_offset_seed + entry_offset
                job_config["lazy_schedule_index"] = entry_offset
                job_config["account_video_index"] = 0
                job_config["lazy_batch_id"] = batch_id
                job_config["lazy_videos_per_account"] = videos_per_account
                job_config["lazy_max_jobs"] = max_jobs
                job_config["lazy_slot_order"] = list(slot_order)
                job_config["lazy_schedule_total"] = max_jobs
                job_config["lazy_daily_quota_repeat"] = bool(schedule.get("daily_quota_repeat"))
                if should_plan_schedule and not unlimited_videos:
                    planned_slot = AutoPublishPipeline.planned_batch_publish_slot_for_config(
                        job_config,
                        schedule,
                    )
                    if planned_slot is not None:
                        job_config["planned_schedule_time"] = planned_slot.isoformat()
                # Pin the exact account this job must publish to so pipeline
                # publish step doesn't fall back to "first match per platform".
                job_config["target_account"] = dict(account)
                
                profile_dict = {}
                account_profiles = schedule.get("account_profiles")
                if isinstance(account_profiles, dict):
                    found_profile = account_profiles.get(
                        profile_key(account.get("platform"), account.get("account_id") or account.get("public_id"))
                    )
                    if isinstance(found_profile, dict):
                        profile_dict = dict(found_profile)
                
                # Inject display_name as channel_name if not already set
                display_name = str(account.get("display_name") or account.get("name") or "").strip()
                if display_name and not profile_dict.get("channel_name"):
                    profile_dict["channel_name"] = display_name
                    # Make sure it's enabled so the renderer applies the channel name
                    if "enabled" not in profile_dict:
                        profile_dict["enabled"] = True
                
                if profile_dict:
                    job_config["account_video_profile"] = profile_dict
                    
                # Keep the legacy "accounts" list trimmed to just this target
                # so cooldown / collision checks see one (platform, account_id)
                # instead of every account the user has across platforms.
                job_config["accounts"] = [dict(account)]

                platform_value = self._normalize_platform_value(account.get("platform"))
                if not platform_value:
                    continue
                job = pipeline.create_job(config=job_config, platforms=[platform_value])
                pipeline.start_job(job.id, background=True)
                created_ids.append(job.id)
            if not created_ids:
                raise RuntimeError("Không có tài khoản hợp lệ để tạo job")

            # Track the first job id for the legacy single-job UI surface
            # (status timer, stop button). The other jobs run independently in
            # the pipeline store and show up in the jobs table on refresh.
            self._active_job_id = created_ids[0]
            self.is_running = True
            self.pipeline_btn.setText("Dừng Pipeline")
            self.stop_btn.setEnabled(True)
            self._status_timer.start()

            platform_summary = ", ".join(
                sorted({self._normalize_platform_value(a.get("platform")) or "?" for a in accounts})
            )
            self._log(
                f"Pipeline created {len(created_ids)} job(s) "
                f"({'unlimited' if unlimited_videos else videos_per_account} video/account, "
                f"total {'unlimited' if unlimited_videos else max_jobs} video) "
                f"on {platform_summary}; max {concurrent_jobs} concurrent job(s), "
                f"the rest wait for slots."
            )
            self._refresh_pipeline_view(log=False)
        except Exception as e:
            logger.error(f"Error starting pipeline: {e}")
            self.is_running = False
            self.pipeline_btn.setText("Khởi động Pipeline")
            self.stop_btn.setEnabled(False)
            QMessageBox.critical(self, "Error", f"Không thể khởi động pipeline: {e}")

    def _stop_pipeline(self):
        """Stop the pipeline — cancel every still-running job, not just one.

        The previous implementation only cancelled ``self._active_job_id`` which
        is a single id the UI happens to be tracking. Because Step 5/6 now spawn
        N parallel jobs (one per platform × concurrent_jobs slot), only one of
        them was actually being stopped — the rest kept running and finished
        long after the user clicked "Dừng Pipeline". We delegate to
        :py:meth:`AutoPublishPipeline.cancel_all_active_jobs` so every PENDING
        / SCRAPING / ANALYZING / WRITING_SCRIPT / RENDERING / POSTING job is
        flipped to CANCELLED at once.
        """
        cancelled = 0
        try:
            pipeline = self._get_pipeline()
        except Exception as e:
            logger.error("Cannot resolve pipeline for stop: %s", e)
            pipeline = None
        if pipeline is not None:
            cancel_all = getattr(pipeline, "cancel_all_active_jobs", None)
            if callable(cancel_all):
                try:
                    cancelled = int(cancel_all() or 0)
                except Exception as e:
                    logger.error("cancel_all_active_jobs failed: %s", e)
                    QMessageBox.warning(self, "Warning", f"Không thể dừng job: {e}")
            elif self._active_job_id:
                cancel_job = getattr(pipeline, "cancel_job", None)
                if callable(cancel_job):
                    try:
                        cancel_job(self._active_job_id)
                        cancelled = 1
                    except Exception as e:
                        logger.error("cancel_job failed: %s", e)
        self.is_running = False
        self._active_job_id = None
        self._status_timer.stop()
        self.pipeline_btn.setText("Khởi động Pipeline")
        self.stop_btn.setEnabled(False)
        if cancelled:
            self._log(f"Pipeline đã dừng — {cancelled} job chuyển sang CANCELLED")
        else:
            self._log("Pipeline đã dừng (không có job nào đang chạy)")
        # Refresh so the table immediately shows "cancelled" instead of the
        # stale running status.
        self._refresh_pipeline_view(log=False)

    def _clear_logs(self):
        """Empty the activity log textbox AND drop terminal jobs from the table.

        Two things share the "logs" mental model: the in-memory text in the
        Tổng quan tab and the row history in Danh sách Jobs. The button clears
        both so the user gets a clean slate. Active jobs are kept by
        :py:meth:`AutoPublishPipeline.clear_finished_jobs` so this never wipes
        in-flight work.
        """
        if hasattr(self, "log_text"):
            self.log_text.clear()
        removed = 0
        try:
            pipeline = self._get_pipeline()
            cleaner = getattr(pipeline, "clear_finished_jobs", None)
            if callable(cleaner):
                removed = int(cleaner() or 0)
        except Exception as e:
            logger.error("clear_finished_jobs failed: %s", e)
            QMessageBox.warning(self, "Warning", f"Không thể dọn dẹp jobs: {e}")
        if removed:
            self._log(f"Đã dọn dẹp {removed} job đã kết thúc")
        else:
            self._log("Đã dọn dẹp logs")
        self._refresh_pipeline_view(log=False)

    def _resolve_output_folder(self):
        """Return the configured Auto Publish output folder, or the shared default."""
        from pathlib import Path

        folder: Path | None = None
        try:
            pipeline = self._get_pipeline()
            settings = pipeline._load_settings()  # type: ignore[attr-defined]
            saved = str((getattr(settings, "video", {}) or {}).get("output_dir") or "").strip()
            if saved:
                folder = Path(saved)
        except Exception:
            folder = None
        if folder is None:
            from app.services.auto_publish.shared_render_service import (
                get_video_studio_output_dir,
            )

            folder = get_video_studio_output_dir()
        return folder

    def _delete_rendered_videos(self):
        """Delete all rendered video files in the configured output folder."""
        try:
            folder = self._resolve_output_folder()
        except Exception as e:
            logger.error("Cannot resolve output dir: %s", e)
            QMessageBox.warning(self, "Warning", f"Không xác định được thư mục: {e}")
            return

        reply = QMessageBox.question(
            self,
            "Xóa media đã render",
            f"Xóa tất cả video, âm thanh và ảnh đã render trong thư mục này?\n\n{folder}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            deleted = AutoPublishPipeline.delete_rendered_videos(folder)
        except Exception as e:
            logger.error("Delete rendered videos failed: %s", e)
            QMessageBox.warning(self, "Warning", f"Không xóa được media đã render: {e}")
            return
        self._log(f"Đã xóa {deleted} file media đã render trong: {folder}")
        self._refresh_pipeline_view(log=False)
    def _open_output_folder(self):
        """Open the Auto Publish output folder in the OS file explorer.

        Resolution order: the user's saved ``video.output_dir`` (set via
        ``Chọn thư mục lưu``) wins, otherwise we fall back to the shared
        Studio output dir so jobs without a custom pick still open the right
        folder. On Windows this calls ``os.startfile``; the Qt fallback
        (``QDesktopServices.openUrl``) covers other platforms.
        """
        from pathlib import Path
        folder: Path | None = None
        try:
            pipeline = self._get_pipeline()
            settings = pipeline._load_settings()  # type: ignore[attr-defined]
            saved = str((getattr(settings, "video", {}) or {}).get("output_dir") or "").strip()
            if saved:
                folder = Path(saved)
        except Exception:
            folder = None
        if folder is None:
            try:
                from app.services.auto_publish.shared_render_service import (
                    get_video_studio_output_dir,
                )
                folder = get_video_studio_output_dir()
            except Exception as e:
                logger.error("Cannot resolve output dir: %s", e)
                QMessageBox.warning(self, "Warning", f"Không xác định được thư mục: {e}")
                return
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning("Could not create output dir %s: %s", folder, e)
        self._open_local_path(folder)
        self._log(f"Đã mở thư mục: {folder}")

    def _open_local_path(self, path: Path) -> None:
        """Open a local file or folder with the user's default OS handler."""
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _choose_output_folder(self):
        """Let the user pick a different output folder for future renders.

        We persist the choice on the AutoPublishSettings ``video.output_dir``
        key so the next render uses it. Existing renders aren't moved — that
        would be surprising. We only redirect *future* output.
        """
        from PySide6.QtWidgets import QFileDialog
        try:
            from app.services.auto_publish.shared_render_service import (
                get_video_studio_output_dir,
            )
            current = str(get_video_studio_output_dir())
        except Exception:
            current = ""
        chosen = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục lưu video", current
        )
        if not chosen:
            return
        try:
            pipeline = self._get_pipeline()
            store = getattr(pipeline, "_settings_store", None)
            if store is None:
                raise RuntimeError("settings store unavailable")
            settings = store.load()
            video_cfg = dict(getattr(settings, "video", {}) or {})
            video_cfg["output_dir"] = chosen
            settings.video = video_cfg
            store.save(settings)
        except Exception as e:
            logger.error("Save output_dir failed: %s", e)
            QMessageBox.warning(self, "Warning", f"Không lưu được thư mục: {e}")
            return
        self._log(f"Thư mục lưu video mới: {chosen}")

    def _refresh_stats(self):
        """Refresh pipeline statistics."""
        self._refresh_pipeline_view(log=True)

    def _poll_pipeline(self):
        """Refresh status from the background pipeline without spamming the log."""
        self._refresh_pipeline_view(log=False)

    def _refresh_pipeline_view(self, *, log: bool = False):
        """Refresh statistics and jobs table from the backend pipeline."""
        if log:
            self._log("Đang làm mới thống kê...")

        try:
            pipeline = self._get_pipeline()
        except Exception as e:
            logger.error("Error refreshing auto-publish jobs: %s", e)
            if log:
                QMessageBox.warning(self, "Warning", f"Không thể làm mới jobs: {e}")
            return

        if getattr(self, "_jobs_refresh_in_flight", False):
            self._jobs_refresh_show_errors = self._jobs_refresh_show_errors or log
            logger.debug("Auto Publish jobs refresh skipped: previous refresh still running")
            return
        legacy_thread = getattr(self, "_jobs_refresh_thread", None)
        if legacy_thread is not None and legacy_thread.isRunning():
            self._jobs_refresh_show_errors = self._jobs_refresh_show_errors or log
            logger.debug("Auto Publish jobs refresh skipped: legacy refresh still running")
            return

        self._start_jobs_refresh_worker(pipeline, show_errors=log)

    def _start_jobs_refresh_worker(
        self,
        pipeline: AutoPublishPipeline,
        *,
        show_errors: bool = False,
    ) -> None:
        """Read jobs without blocking clicks or owning short-lived Qt threads."""
        self._jobs_refresh_show_errors = show_errors
        self._jobs_refresh_in_flight = True
        self._jobs_refresh_generation += 1
        generation = self._jobs_refresh_generation
        future = self._jobs_refresh_executor.submit(pipeline.list_jobs, 100)
        future.add_done_callback(
            lambda done: self._handle_jobs_refresh_future(done, generation)
        )

    def _handle_jobs_refresh_future(
        self,
        future: Future[list[Any]],
        generation: int,
    ) -> None:
        """Bridge executor completion back to Qt's UI thread via signals."""
        if not getattr(self, "_jobs_refresh_alive", False):
            return
        try:
            jobs = future.result()
        except Exception as exc:  # noqa: BLE001 - surface backend failures to the page.
            if getattr(self, "_jobs_refresh_alive", False):
                self._jobs_refresh_failed_signal.emit(str(exc), generation)
            return
        if getattr(self, "_jobs_refresh_alive", False):
            self._jobs_refresh_finished_signal.emit(jobs, generation)

    @Slot(object, int)
    def _on_jobs_refresh_finished(self, jobs: object, generation: int = 0) -> None:
        """Apply a jobs refresh result on the UI thread."""
        if generation and generation != self._jobs_refresh_generation:
            return
        try:
            if not isinstance(jobs, list):
                jobs = []
            self._update_stat_cards(jobs)
            self._populate_jobs_table(jobs)
            self._sync_active_job_state(jobs)
        finally:
            self._jobs_refresh_in_flight = False
            self._jobs_refresh_show_errors = False

    @Slot(str, int)
    def _on_jobs_refresh_failed(self, message: str, generation: int = 0) -> None:
        if generation and generation != self._jobs_refresh_generation:
            return
        logger.error("Error refreshing auto-publish jobs: %s", message)
        if self._jobs_refresh_show_errors:
            QMessageBox.warning(self, "Warning", f"KhÃ´ng thá»ƒ lÃ m má»›i jobs: {message}")
        self._jobs_refresh_in_flight = False
        self._jobs_refresh_show_errors = False

    @Slot()
    def _clear_jobs_refresh_worker(self) -> None:
        self._jobs_refresh_in_flight = False

    def _get_pipeline(self) -> AutoPublishPipeline:
        """Return the backend pipeline, creating it lazily."""
        if self.pipeline is None:
            self.pipeline = self._pipeline_factory()
        return self.pipeline

    def set_pipeline_factory(self, factory: Callable[[], AutoPublishPipeline]):
        """Inject a pipeline factory for tests or alternate bootstraps."""
        self._pipeline_factory = factory
        self.pipeline = None

    @staticmethod
    def _load_pipeline_settings(pipeline: AutoPublishPipeline) -> dict[str, Any]:
        """Load persisted Auto Publish settings through the pipeline store."""
        loader = getattr(pipeline, "_load_settings", None)
        if not callable(loader):
            return {}
        settings = loader()
        to_dict = getattr(settings, "to_dict", None)
        if callable(to_dict):
            return to_dict()
        return settings if isinstance(settings, dict) else {}

    @staticmethod
    def _build_job_config(settings: dict[str, Any]) -> dict[str, Any]:
        """Build the sparse per-job config and let pipeline settings fill the rest."""
        schedule = settings.get("schedule") if isinstance(settings.get("schedule"), dict) else {}
        script = settings.get("script") if isinstance(settings.get("script"), dict) else {}
        config: dict[str, Any] = {
            "auto_publish": True,
            "publish_mode": str(schedule.get("publish_mode") or "auto"),
            "dry_run": bool(schedule.get("dry_run", False)),
        }
        if script.get("target_seconds"):
            try:
                config["duration"] = int(script["target_seconds"])
            except (TypeError, ValueError):
                pass
        accounts = schedule.get("accounts")
        if isinstance(accounts, list) and accounts:
            config["accounts"] = accounts
        return config

    @classmethod
    def _selected_platforms(cls, schedule: dict[str, Any]) -> list[str]:
        """Resolve platforms from saved account selections; default to all three."""
        selected: set[str] = set()
        accounts = schedule.get("accounts")
        if isinstance(accounts, list):
            for account in accounts:
                if isinstance(account, dict):
                    cls._add_platform(selected, account.get("platform"))

        for key, platform in (
            ("yt_accounts", "youtube"),
            ("fb_accounts", "facebook"),
            ("tt_accounts", "tiktok"),
        ):
            value = schedule.get(key)
            if isinstance(value, dict) and any(bool(v) for v in value.values()):
                selected.add(platform)

        order = ["youtube", "facebook", "tiktok"]
        if not selected:
            return order
        return [platform for platform in order if platform in selected]

    @staticmethod
    def _add_platform(selected: set[str], platform: Any) -> None:
        text = str(platform or "").strip().lower()
        if text == "facebook-reels":
            text = "facebook"
        if text in {"youtube", "facebook", "tiktok"}:
            selected.add(text)

    @staticmethod
    def _normalize_platform_value(platform: Any) -> str:
        """Map dialog platform tags ('facebook-reels') to publisher values ('facebook')."""
        text = str(platform or "").strip().lower()
        if text == "facebook-reels":
            return "facebook"
        if text in {"youtube", "facebook", "tiktok"}:
            return text
        return ""

    @classmethod
    def _build_account_targets(cls, schedule: dict[str, Any]) -> list[dict[str, Any]]:
        """Flatten the dialog's per-platform tick lists into one account list.

        The dialog persists every tick under ``schedule["accounts"]`` as a list
        of ``{id, platform, display_name, public_id, group}`` dicts. We trust
        that list when present, deduplicate by ``(platform, account_id)`` to
        guard against the rare double-save, and sort the platforms in the
        canonical YouTube → Facebook → TikTok order so the fan-out order in
        ``_start_pipeline`` matches what the user sees in the dialog.
        """
        raw = schedule.get("accounts") if isinstance(schedule, dict) else None
        if not isinstance(raw, list):
            return []

        order = {"youtube": 0, "facebook": 1, "tiktok": 2}
        targets: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            platform = cls._normalize_platform_value(entry.get("platform"))
            if not platform:
                continue
            account_id = str(
                entry.get("account_id")
                or entry.get("public_id")
                or entry.get("id")
                or ""
            ).strip()
            if not account_id:
                continue
            internal_id = str(entry.get("id") or account_id).strip() or account_id
            key = (platform, account_id)
            if key in seen:
                continue
            seen.add(key)
            targets.append(
                {
                    "platform": platform,
                    "account_id": account_id,
                    "id": internal_id,
                    "display_name": entry.get("display_name") or "",
                    "public_id": entry.get("public_id") or "",
                    "group": entry.get("group") or "",
                }
            )
        targets.sort(
            key=lambda a: (order.get(a["platform"], 99), a.get("display_name") or a["account_id"])
        )
        return targets

    @staticmethod
    def _status_value(job: Any) -> str:
        status = getattr(job, "status", "")
        return str(getattr(status, "value", status))

    @staticmethod
    def _is_at_or_past(status: str, threshold: str) -> bool:
        order = [
            "pending",
            "scraping",
            "analyzing",
            "writing_script",
            "rendering",
            "ready",
            "scheduled",
            "posting",
            "posted",
        ]
        if status in {"failed", "skipped", "cancelled"}:
            return False
        try:
            return order.index(status) >= order.index(threshold)
        except ValueError:
            return False

    @classmethod
    def _stage_text(
        cls,
        status: str,
        threshold: str,
        *,
        failed_stage: str | None = None,
        completed: bool = False,
    ) -> str:
        """Per-stage badge for the Crawl/Kịch bản/Render/Đăng bài columns."""
        if status == "failed":
            order = {
                "scraping": 0,
                "writing_script": 1,
                "render": 2,
                "publish": 3,
            }
            if failed_stage == threshold:
                return "ERR"
            if failed_stage in order and threshold in order:
                return "OK" if order[threshold] < order[failed_stage] else "-"
            return "OK" if completed else "ERR"
        if status in {"skipped", "cancelled"}:
            return "-"
        if threshold == "render":
            return "OK" if completed else "-"
        if threshold == "publish":
            return "OK" if status == "posted" else "-"
        return "OK" if cls._is_at_or_past(status, threshold) else "-"

    @staticmethod
    def _failed_stage(job: Any) -> str | None:
        error_log = str(getattr(job, "error_log", "") or "").strip().lower()
        prefix = error_log.split(":", 1)[0].strip()
        if prefix in {"collect", "analyze"}:
            return "scraping"
        if prefix == "script":
            return "writing_script"
        if prefix == "render":
            return "render"
        if prefix == "publish":
            return "publish"
        if getattr(job, "output_path", None):
            return "publish"
        return None

    def _update_stat_cards(self, jobs: list[Any]) -> None:
        crawled = scripted = rendered = published = 0
        for job in jobs:
            status = self._status_value(job)
            if self._is_at_or_past(status, "scraping"):
                crawled += 1
            if self._is_at_or_past(status, "writing_script"):
                scripted += 1
            if getattr(job, "output_path", None) or self._is_at_or_past(status, "ready"):
                rendered += 1
            if status == "posted":
                published += 1

        for card, value in (
            (self.stats_crawled, crawled),
            (self.stats_scripted, scripted),
            (self.stats_rendered, rendered),
            (self.stats_published, published),
        ):
            label = getattr(card, "value_label", None)
            if label is not None:
                label.setText(str(value))

    @staticmethod
    def _format_job_time(value: Any) -> str:
        if not value:
            return ""
        if hasattr(value, "strftime"):
            return value.strftime("%Y-%m-%d %H:%M")
        text = str(value).strip()
        if not text:
            return ""
        try:
            return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return text[:16].replace("T", " ")

    def _backfill_planned_schedule_time(self, job: Any, schedule: dict[str, Any] | None = None) -> None:
        """Populate planned_schedule_time for older lazy jobs that predate UI display."""
        config = getattr(job, "config", None)
        if not isinstance(config, dict):
            return
        if str(config.get("publish_mode") or "").lower() == "auto":
            return
        if getattr(job, "scheduled_time", None):
            return
        if "entry_offset" not in config or not (
            config.get("lazy_schedule_total") or config.get("lazy_max_jobs")
        ):
            return
        try:
            if schedule is None:
                pipeline = self._get_pipeline()
                settings = self._load_pipeline_settings(pipeline)
                schedule = settings.get("schedule", {}) if isinstance(settings.get("schedule"), dict) else {}
            existing_planned = AutoPublishPipeline._planned_schedule_time_from_config(config)
            if existing_planned is not None and AutoPublishPipeline._future_schedule_time(existing_planned) is not None:
                if not AutoPublishPipeline._has_legacy_shuffled_slot_order(config, schedule):
                    return
            planned = AutoPublishPipeline.planned_batch_publish_slot_for_config(
                config,
                schedule,
            )
        except Exception:
            logger.exception("Auto Publish: failed to backfill planned schedule time")
            return
        if planned is not None:
            config["planned_schedule_time"] = planned.isoformat()
    @classmethod
    def _format_schedule_or_publish_time(cls, job: Any, status: str) -> str:
        scheduled = cls._format_job_time(getattr(job, "scheduled_time", None))
        if scheduled:
            return f"Hẹn: {scheduled}"
        if status == "posted":
            posted = cls._format_job_time(getattr(job, "updated_at", None))
            if posted:
                return f"Đăng: {posted}"
        config = getattr(job, "config", {}) or {}
        if isinstance(config, dict) and str(config.get("publish_mode") or "").lower() == "auto":
            return "-"
        planned_raw = config.get("planned_schedule_time") if isinstance(config, dict) else None
        planned = cls._format_job_time(planned_raw)
        if planned:
            return f"Dự kiến: {planned}"
        return "-"

    def _show_jobs_context_menu(self, pos: QPoint) -> None:
        """Show actions for the job row under the cursor."""
        row = self.jobs_table.rowAt(pos.y())
        if row < 0:
            return
        self.jobs_table.selectRow(row)
        job = self._job_for_table_row(row)
        menu = QMenu(self)
        open_action = menu.addAction("Mở video")
        video_path = self._job_video_path(job)
        open_action.setEnabled(video_path is not None and video_path.is_file())
        open_action.triggered.connect(lambda _checked=False: self._open_selected_job_video())
        menu.exec(self.jobs_table.viewport().mapToGlobal(pos))

    def _job_for_table_row(self, row: int) -> Any | None:
        return self._jobs_by_row.get(row)

    def _selected_jobs_table_row(self) -> int:
        selection = self.jobs_table.selectionModel()
        if selection is not None:
            selected_rows = selection.selectedRows()
            if selected_rows:
                return selected_rows[0].row()
        return self.jobs_table.currentRow()

    def _open_selected_job_video(self) -> bool:
        row = self._selected_jobs_table_row()
        job = self._job_for_table_row(row)
        if job is None:
            QMessageBox.warning(self, "Warning", "Chưa chọn job để mở video.")
            return False
        video_path = self._job_video_path(job)
        if video_path is None or not video_path.is_file():
            QMessageBox.warning(self, "Warning", "Job này chưa có file video đã render.")
            return False
        self._open_local_path(video_path)
        self._log(f"Đã mở video: {video_path}")
        return True

    @staticmethod
    def _job_video_path(job: Any | None) -> Path | None:
        if job is None:
            return None
        config = getattr(job, "config", {}) or {}
        raw = getattr(job, "output_path", None) or getattr(job, "video_path", None)
        if not raw and isinstance(config, dict):
            for key in ("output_path", "video_path", "rendered_video", "final_video"):
                raw = config.get(key)
                if raw:
                    break
        return Path(str(raw)) if raw else None

    @classmethod
    def _format_job_source_name(cls, job: Any) -> str:
        config = getattr(job, "config", {}) or {}
        article = config.get("article") if isinstance(config, dict) and isinstance(config.get("article"), dict) else {}
        if not isinstance(config, dict):
            config = {}
        for value in (
            config.get("source_name"),
            article.get("source_name"),
            article.get("source"),
        ):
            text = cls._clean_table_text(value)
            if text:
                return text
        return "-"

    @classmethod
    def _format_job_category_label(cls, job: Any) -> str:
        config = getattr(job, "config", {}) or {}
        article = config.get("article") if isinstance(config, dict) and isinstance(config.get("article"), dict) else {}
        if not isinstance(config, dict):
            config = {}
        for value in (
            article.get("category_label"),
            config.get("source_category"),
            article.get("category"),
            config.get("category_label"),
            config.get("category"),
        ):
            text = cls._clean_table_text(value)
            if text:
                return text
        return "-"

    @staticmethod
    def _clean_table_text(value: Any) -> str:
        text = " ".join(str(value or "").split()).strip()
        return repair_text_artifacts(text)

    @classmethod
    def _jobs_snapshot_signature(cls, jobs: list[Any]) -> tuple[Any, ...]:
        """Compact table signature so polling can skip no-op redraws."""
        rows: list[tuple[Any, ...]] = []
        for job in jobs:
            config = getattr(job, "config", {}) or {}
            article = config.get("article") if isinstance(config, dict) else {}
            if not isinstance(article, dict):
                article = {}
            rows.append(
                (
                    getattr(job, "id", ""),
                    cls._status_value(job),
                    getattr(job, "progress", None),
                    getattr(job, "output_path", None),
                    getattr(job, "scheduled_time", None),
                    getattr(job, "updated_at", None),
                    getattr(job, "error_log", None),
                    config.get("planned_schedule_time") if isinstance(config, dict) else None,
                    config.get("title") if isinstance(config, dict) else None,
                    article.get("title"),
                    config.get("source_name") if isinstance(config, dict) else None,
                    article.get("source_name"),
                    article.get("source"),
                    config.get("source_category") if isinstance(config, dict) else None,
                    article.get("category_label"),
                    article.get("category"),
                )
            )
        return tuple(rows)

    def _backfill_planned_schedule_times(self, jobs: list[Any]) -> None:
        """Backfill planned schedule once per refresh, not once per table row."""
        schedule: dict[str, Any] | None = None
        schedule_loaded = False
        for job in jobs:
            if not self._job_may_need_planned_backfill(job):
                continue
            if not schedule_loaded:
                schedule_loaded = True
                try:
                    pipeline = self._get_pipeline()
                    settings = self._load_pipeline_settings(pipeline)
                    schedule = settings.get("schedule", {}) if isinstance(settings.get("schedule"), dict) else {}
                except Exception:
                    logger.exception("Auto Publish: failed to load schedule settings for table backfill")
                    schedule = {}
            self._backfill_planned_schedule_time(job, schedule=schedule or {})

    @staticmethod
    def _job_may_need_planned_backfill(job: Any) -> bool:
        config = getattr(job, "config", None)
        if not isinstance(config, dict):
            return False
        if str(config.get("publish_mode") or "").lower() == "auto":
            return False
        if getattr(job, "scheduled_time", None):
            return False
        return "entry_offset" in config and bool(config.get("lazy_schedule_total") or config.get("lazy_max_jobs"))

    def _populate_jobs_table(self, jobs: list[Any]) -> None:
        """Render every job as a row in the 13-column table.

        Columns mirror the header order built in :meth:`_build_jobs_tab`. The
        Nền tảng / Tài khoản and Tiến trình columns are derived from
        :meth:`_format_platform_account` and :meth:`_format_progress` so the
        user can see *which* account a job is targeting and *where* in the
        pipeline it currently sits.
        """
        self._backfill_planned_schedule_times(jobs)
        signature = self._jobs_snapshot_signature(jobs)
        if signature == self._jobs_table_signature:
            self._jobs_by_row = {row: job for row, job in enumerate(jobs)}
            return
        self._jobs_table_signature = signature
        self.jobs_table.setUpdatesEnabled(False)
        self.jobs_table.setRowCount(len(jobs))
        self._jobs_by_row = {}
        try:
            for row, job in enumerate(jobs):
                self._jobs_by_row[row] = job
                config = getattr(job, "config", {}) or {}
                article = config.get("article") if isinstance(config.get("article"), dict) else {}
                title = (
                    config.get("title")
                    or article.get("title")
                    or config.get("topic")
                    or getattr(job, "id", "")
                )
                status = self._status_value(job)
                failed_stage = self._failed_stage(job) if status == "failed" else None
                render_done = bool(
                    getattr(job, "output_path", None) or self._is_at_or_past(status, "ready")
                )
                stages = [
                    self._stage_text(status, "scraping", failed_stage=failed_stage),
                    self._stage_text(status, "writing_script", failed_stage=failed_stage),
                    self._stage_text(
                        status,
                        "render",
                        failed_stage=failed_stage,
                        completed=render_done,
                    ),
                    self._stage_text(status, "publish", failed_stage=failed_stage),
                ]
                values = [
                    getattr(job, "id", ""),
                    str(title),
                    self._format_job_source_name(job),
                    self._format_job_category_label(job),
                    self._format_platform_account(job),
                    *stages,
                    self._format_progress(job, status),
                    self._format_schedule_or_publish_time(job, status),
                    self._localize_status(status),
                    "",
                ]
                for col, value in enumerate(values):
                    text_val = self._clean_table_text(value)
                    item = self.jobs_table.item(row, col)
                    if item is None:
                        self.jobs_table.setItem(row, col, QTableWidgetItem(text_val))
                    else:
                        item.setText(text_val)
        finally:
            self.jobs_table.setUpdatesEnabled(True)

    @staticmethod
    def _format_platform_account(job: Any) -> str:
        """Return ``"YOUTUBE: @kênh / TIKTOK: @user"`` for the job's platforms.

        Reads ``job.config['accounts']`` (saved per-platform account picks from
        the dialog) and joins each platform with its account label. When no
        explicit account was selected we fall back to just the platform list so
        the column never goes blank.
        """
        platforms = [
            str(getattr(p, "value", p)).upper() for p in getattr(job, "platforms", []) or []
        ]
        config = getattr(job, "config", {}) or {}
        accounts = config.get("accounts") if isinstance(config.get("accounts"), list) else []
        labels: list[str] = []
        for plat in platforms:
            picked = ""
            for entry in accounts:
                if not isinstance(entry, dict):
                    continue
                entry_platform = str(entry.get("platform") or "").upper()
                if entry_platform == "FACEBOOK-REELS":
                    entry_platform = "FACEBOOK"
                if entry_platform != plat:
                    continue
                picked = str(
                    entry.get("display_name")
                    or entry.get("username")
                    or entry.get("account_id")
                    or entry.get("id")
                    or ""
                )
                if picked:
                    break
            labels.append(f"{plat}: {picked}" if picked else plat)
        return " / ".join(labels) if labels else "—"

    @staticmethod
    def _format_progress(job: Any, status: str) -> str:
        """Map the job's current JobStatus to a Vietnamese stage label.

        Used by the Tiến trình column so the user can see "Đang render" or
        "Đang viết kịch bản" at a glance instead of decoding the raw enum.
        """
        labels = {
            "pending": "Chờ chạy",
            "scraping": "Đang crawl",
            "analyzing": "Đang phân tích ảnh",
            "writing_script": "Đang viết kịch bản",
            "rendering": "Đang render",
            "ready": "Đã render xong",
            "scheduled": "Chờ lên lịch",
            "posting": "Đang đăng",
            "posted": "Hoàn tất",
            "failed": "Lỗi",
            "skipped": "Đã lọc bỏ",
            "cancelled": "Đã dừng",
        }
        progress = getattr(job, "progress", None)
        label = labels.get(status, status)
        if isinstance(progress, (int, float)) and 0 < progress < 100 and status not in {
            "posted",
            "failed",
            "skipped",
            "cancelled",
        }:
            return f"{label} ({int(progress)}%)"
        return label

    @staticmethod
    def _localize_status(status: str) -> str:
        """Show the raw status enum lowercase — kept tiny so it's still sortable."""
        return status

    def _sync_active_job_state(self, jobs: list[Any]) -> None:
        """Stop polling only when EVERY job in the batch has truly finished.

        SCHEDULED jobs are still alive — the scheduler thread is waiting for
        their publish slot — so they must NOT trigger "Pipeline kết thúc".
        Same for any chained follow-up jobs that auto-continue spawned after
        the original "active" job posted: those have to keep the timer running
        too. We treat the pipeline as finished only when no job is in an
        in-flight state (pending/scraping/.../rendering/posting) AND no job is
        SCHEDULED waiting to post.
        """
        if not self._active_job_id:
            return

        active_states = {
            "pending",
            "scraping",
            "analyzing",
            "writing_script",
            "rendering",
            "scheduled",
            "posting",
        }
        still_alive = [
            job for job in jobs if self._status_value(job) in active_states
        ]
        if still_alive:
            return

        last_status = "posted"
        active = next(
            (job for job in jobs if getattr(job, "id", None) == self._active_job_id),
            None,
        )
        if active is not None:
            last_status = self._status_value(active)

        self.is_running = False
        self._active_job_id = None
        self._status_timer.stop()
        self.pipeline_btn.setText("Khởi động Pipeline")
        self.stop_btn.setEnabled(False)
        self._log(f"Pipeline kết thúc với trạng thái: {last_status}")

    def _show_logs(self):
        """Show detailed logs."""
        self.log_requested.emit("auto_video_publisher")

    def _log(self, message: str):
        """Add message to activity log."""
        timestamp = QDateTime.currentDateTime().toString("hh:mm:ss")
        self.log_text.append(f"[{timestamp}] {message}")

    def set_database(self, db):
        """Set database connection."""
        self.db = db
        logger.info("Database connection set for Auto Video Publisher")

    def set_context(self, context):
        """Receive the legacy app context when bootstrapped from NewsFlow."""
        self.context = context
        db = getattr(context, "database", None) or getattr(context, "db", None)
        if db is not None:
            self.set_database(db)

    def cleanup(self):
        """Cleanup resources."""
        self._status_timer.stop()
        self._jobs_refresh_alive = False
        self._jobs_refresh_generation += 1
        self._jobs_refresh_in_flight = False
        try:
            self._jobs_refresh_executor.shutdown(wait=False, cancel_futures=True)
        except Exception as e:
            logger.debug("Auto Publish jobs refresh executor shutdown failed: %s", e)
        if self.pipeline and self._active_job_id:
            cancel_job = getattr(self.pipeline, "cancel_job", None)
            if callable(cancel_job):
                try:
                    cancel_job(self._active_job_id)
                except Exception as e:
                    logger.error(f"Error stopping pipeline during cleanup: {e}")


