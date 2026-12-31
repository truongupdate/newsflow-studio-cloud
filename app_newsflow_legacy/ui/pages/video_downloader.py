"""Multi-platform video downloader page (yt-dlp powered).

File: app_newsflow_legacy/ui/pages/video_downloader.py
Purpose: GUI surface for the "Tải video đa nền tảng" feature. Composes five
    sub-views (Tải nhanh, Kênh & Playlist, Hàng đợi, Lịch sử, Cài đặt nâng cao)
    inside a single :class:`BasePage` that the main window registers as a nav
    entry. All work is delegated to the :class:`VideoDownloaderFacade` so the
    GUI stays lean and the page never blocks while analyzing or downloading.
Author: NewsFlow AI Team
Date: 2026-06-17
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.video_downloader import (
    AUDIO_FORMATS,
    BUILTIN_PRESETS,
    COOKIE_BROWSER_CHOICES,
    OUTPUT_FORMATS,
    DependencyStatus,
    DownloadConfig,
    QueueJob,
    VideoDownloaderFacade,
    YtDlpDependencyError,
    aggregate_metrics,
    classify_error,
    deduplicate_urls,
    derive_output_dir,
    detect_platform,
    open_in_file_manager,
    parse_url_list,
)
from app_newsflow_legacy.ui.pages.base_page import BasePage

logger = get_logger(__name__)


_QUALITY_CHOICES = (
    ("best", "Tốt nhất"),
    ("4k", "4K"),
    ("2k", "2K"),
    ("1080p", "1080p"),
    ("720p", "720p"),
    ("480p", "480p"),
    ("360p", "360p"),
    ("worst", "Chất lượng thấp nhất"),
)

_FOLDER_LAYOUTS = (
    ("flat", "Tất cả trong một thư mục"),
    ("platform", "Theo nền tảng"),
    ("channel", "Theo kênh"),
    ("playlist", "Theo playlist"),
    ("date", "Theo năm/tháng/ngày đăng"),
    ("platform_channel", "Nền tảng / Kênh / Playlist"),
)


class _AnalysisWorker(QObject):
    """Run yt-dlp analysis off the UI thread.

    Owns a small ``ThreadPoolExecutor`` so the page stays responsive while a
    URL is being inspected. Results come back on the Qt event loop via the
    ``finished`` signal, which is connected with a queued connection.
    """

    finished = Signal(object, object)  # url, info_or_exception
    progress = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ytdlp-analyze")

    def submit(
        self,
        url: str,
        analyze_fn: Callable[[str], Any],
    ) -> None:
        future = self._pool.submit(analyze_fn, url)

        def _done(_f: Any) -> None:
            try:
                result = _f.result()
            except Exception as exc:  # noqa: BLE001 - emit to UI
                self.finished.emit(url, exc)
            else:
                self.finished.emit(url, result)

        future.add_done_callback(_done)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


class _StatusBadge(QLabel):
    """Small colored label used to show dependency status in the header."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusBadge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(110)

    def set_state(self, ok: bool, text: str) -> None:
        self.setText(text)
        self.setProperty("state", "ok" if ok else "warn")
        # Inline style fallback so the badge is readable even when no specific
        # QSS rule for StatusBadge[state=...] is shipped with the theme.
        bg = "#1f7a3a" if ok else "#7a4a1f"
        self.setStyleSheet(
            f"#StatusBadge {{ background:{bg}; color:#eef2f6;"
            " border-radius:8px; padding:2px 10px; font-weight:600; }}"
        )


class VideoDownloaderPage(BasePage):
    """The main page mounted in the sidebar.

    Composes five sub-tabs and exposes the ``status_message`` /
    ``error_message`` signals expected by the main window's logging hooks.
    """

    status_message = Signal(str)
    error_message = Signal(str)
    setting_changed = Signal(str, object)

    QUEUE_HEADERS: tuple[str, ...] = (
        "Tiêu đề / URL",
        "Nền tảng",
        "Chất lượng",
        "Trạng thái",
        "Tiến trình",
        "Tốc độ",
        "ETA",
        "Thư mục",
        "Thao tác",
    )

    HISTORY_HEADERS: tuple[str, ...] = (
        "Tiêu đề",
        "Nền tảng",
        "Kênh",
        "Trạng thái",
        "Dung lượng",
        "Bắt đầu",
        "Hoàn thành",
        "Đường dẫn",
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._facade: VideoDownloaderFacade | None = None
        self._config = DownloadConfig(output_dir=str(Path.home() / "Downloads" / "NewsFlowAI"))
        self._analysis_worker = _AnalysisWorker(self)
        self._analysis_worker.finished.connect(self._on_analysis_finished)
        self._sources: list[dict[str, Any]] = []
        self._jobs_by_id: dict[int, QueueJob] = {}
        self._row_by_job_id: dict[int, int] = {}
        self._dependency_status: DependencyStatus | None = None

        self._build_ui()
        self._refresh_metrics_timer = QTimer(self)
        self._refresh_metrics_timer.setInterval(750)
        self._refresh_metrics_timer.timeout.connect(self._refresh_metrics)
        self._refresh_metrics_timer.start()

    # --- DI hook --------------------------------------------------------------

    def set_facade(self, facade: VideoDownloaderFacade) -> None:
        """Attach the live downloader services and start listening for events."""
        self._facade = facade
        if str(facade.default_output_dir):
            self._config.output_dir = str(facade.default_output_dir)
            self._output_dir_input.setText(self._config.output_dir)
        facade.queue.job_added.connect(self._on_job_added)
        facade.queue.job_updated.connect(self._on_job_updated)
        facade.queue.job_finished.connect(self._on_job_finished)
        self._refresh_dependency_card()

    # --- UI construction ------------------------------------------------------

    def _build_ui(self) -> None:
        header = self._build_header()
        self.content_layout.insertWidget(0, header)

        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        self._tabs.addTab(self._build_quick_tab(), "Tải nhanh")
        self._tabs.addTab(self._build_channels_tab(), "Kênh & Playlist")
        self._tabs.addTab(self._build_queue_tab(), "Hàng đợi")
        self._tabs.addTab(self._build_history_tab(), "Lịch sử tải")
        self._tabs.addTab(self._build_settings_tab(), "Cài đặt nâng cao")
        self.content_layout.insertWidget(1, self._tabs, 1)

    def _build_header(self) -> QWidget:
        wrapper = QFrame(self)
        wrapper.setObjectName("Surface")
        wrapper.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        title_row = QHBoxLayout()
        title = QLabel("Tải video đa nền tảng")
        title.setObjectName("PageTitle")
        f = title.font()
        f.setPointSize(f.pointSize() + 4)
        f.setBold(True)
        title.setFont(f)
        subtitle = QLabel(
            "Sử dụng yt-dlp để tải video, playlist và kênh từ nhiều nền tảng."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        title_row.addWidget(title)
        title_row.addStretch(1)

        self._badge_ytdlp = _StatusBadge()
        self._badge_ffmpeg = _StatusBadge()
        self._badge_ffprobe = _StatusBadge()
        self._badge_js = _StatusBadge()
        for badge in (
            self._badge_ytdlp,
            self._badge_ffmpeg,
            self._badge_ffprobe,
            self._badge_js,
        ):
            title_row.addWidget(badge)

        recheck_btn = QPushButton("Kiểm tra lại")
        recheck_btn.setObjectName("SecondaryButton")
        recheck_btn.clicked.connect(self._refresh_dependency_card)
        title_row.addWidget(recheck_btn)

        layout.addLayout(title_row)
        layout.addWidget(subtitle)
        return wrapper

    # --- Tab: Tải nhanh -------------------------------------------------------

    def _build_quick_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self._url_input = QPlainTextEdit(page)
        self._url_input.setPlaceholderText(
            "Dán một hoặc nhiều liên kết video, mỗi liên kết một dòng…"
        )
        self._url_input.setMinimumHeight(140)
        layout.addWidget(self._url_input)

        controls = QHBoxLayout()
        self._paste_btn = QPushButton("Dán từ clipboard")
        self._paste_btn.clicked.connect(self._on_paste_clipboard)
        self._analyze_btn = QPushButton("Phân tích")
        self._analyze_btn.clicked.connect(self._on_analyze_clicked)
        self._enqueue_btn = QPushButton("Thêm vào hàng đợi")
        self._enqueue_btn.setObjectName("PrimaryButton")
        self._enqueue_btn.clicked.connect(self._on_enqueue_clicked)
        self._download_now_btn = QPushButton("Tải ngay")
        self._download_now_btn.clicked.connect(self._on_download_now)
        self._clear_btn = QPushButton("Xóa danh sách")
        self._clear_btn.clicked.connect(lambda: self._url_input.setPlainText(""))
        self._import_btn = QPushButton("Nhập từ TXT/CSV")
        self._import_btn.clicked.connect(self._on_import_urls)
        for btn in (
            self._paste_btn,
            self._analyze_btn,
            self._enqueue_btn,
            self._download_now_btn,
            self._clear_btn,
            self._import_btn,
        ):
            controls.addWidget(btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        # Live preview of the analysis results.
        preview = QFrame(page)
        preview.setObjectName("Surface")
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(8)
        preview_layout.addWidget(QLabel("Xem nhanh kết quả phân tích"))
        self._preview_table = QTableWidget(0, 5, preview)
        self._preview_table.setHorizontalHeaderLabels(
            ["URL", "Loại", "Tiêu đề / Tác giả", "Số video", "Trạng thái"]
        )
        self._preview_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self._preview_table.verticalHeader().setVisible(False)
        self._preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._preview_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        preview_layout.addWidget(self._preview_table)
        layout.addWidget(preview, 1)

        # Quick presets
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset:"))
        for key, label in (
            ("high_quality_video", "Chất lượng cao"),
            ("video_1080p", "1080p"),
            ("small_size_video", "Nhỏ gọn"),
            ("audio_mp3", "Chỉ MP3"),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _checked=False, k=key: self._apply_preset(k))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        return page

    # --- Tab: Kênh & Playlist --------------------------------------------------

    def _build_channels_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        intro = QLabel(
            "Quản lý nhiều kênh, playlist hoặc trang người dùng. Mỗi nguồn có"
            " cấu hình tải riêng (số lượng, ngày, loại video)."
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        controls = QHBoxLayout()
        add_btn = QPushButton("Thêm nguồn")
        add_btn.clicked.connect(self._on_add_source)
        bulk_import = QPushButton("Nhập TXT/CSV")
        bulk_import.clicked.connect(self._on_import_sources)
        analyze_all = QPushButton("Phân tích tất cả")
        analyze_all.clicked.connect(self._on_analyze_sources)
        enqueue_all = QPushButton("Đưa vào hàng đợi")
        enqueue_all.setObjectName("PrimaryButton")
        enqueue_all.clicked.connect(self._on_enqueue_sources)
        for btn in (add_btn, bulk_import, analyze_all, enqueue_all):
            controls.addWidget(btn)
        controls.addStretch(1)
        controls.addWidget(QLabel("Số video/kênh mặc định:"))
        self._default_source_limit_spin = QSpinBox(page)
        self._default_source_limit_spin.setRange(0, 1000)
        self._default_source_limit_spin.setValue(50)
        self._default_source_limit_spin.setSpecialValueText("Tất cả")
        self._default_source_limit_spin.setToolTip(
            "Số video mặc định khi thêm kênh/playlist mới. Chọn 0 để tải tất cả."
        )
        controls.addWidget(self._default_source_limit_spin)
        layout.addLayout(controls)

        self._sources_table = QTableWidget(0, 8, page)
        self._sources_table.setHorizontalHeaderLabels(
            [
                "Bật",
                "URL nguồn",
                "Tên",
                "Số video",
                "Bắt đầu từ",
                "Thứ tự",
                "Bỏ qua đã tải",
                "Thao tác",
            ]
        )
        self._sources_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self._sources_table.verticalHeader().setVisible(False)
        self._sources_table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        layout.addWidget(self._sources_table, 1)

        return page

    # --- Tab: Hàng đợi --------------------------------------------------------

    def _build_queue_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Aggregate metrics row
        metrics_row = QHBoxLayout()
        self._metric_total = QLabel("0 mục")
        self._metric_running = QLabel("0 đang tải")
        self._metric_done = QLabel("0 hoàn thành")
        self._metric_failed = QLabel("0 lỗi")
        self._metric_speed = QLabel("Tốc độ: 0 KB/s")
        for lbl in (
            self._metric_total,
            self._metric_running,
            self._metric_done,
            self._metric_failed,
            self._metric_speed,
        ):
            lbl.setObjectName("Muted")
            metrics_row.addWidget(lbl)
        metrics_row.addStretch(1)
        layout.addLayout(metrics_row)

        # Bulk control buttons
        controls = QHBoxLayout()
        self._start_all_btn = QPushButton("Bắt đầu tất cả")
        self._start_all_btn.clicked.connect(self._on_start_all)
        self._cancel_all_btn = QPushButton("Hủy tất cả")
        self._cancel_all_btn.clicked.connect(self._on_cancel_all)
        self._retry_failed_btn = QPushButton("Thử lại lỗi")
        self._retry_failed_btn.clicked.connect(self._on_retry_failed)
        self._clear_done_btn = QPushButton("Xóa hoàn thành")
        self._clear_done_btn.clicked.connect(self._on_clear_done)
        for btn in (
            self._start_all_btn,
            self._cancel_all_btn,
            self._retry_failed_btn,
            self._clear_done_btn,
        ):
            controls.addWidget(btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        # Queue table
        self._queue_table = QTableWidget(0, len(self.QUEUE_HEADERS), page)
        self._queue_table.setHorizontalHeaderLabels(list(self.QUEUE_HEADERS))
        self._queue_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            len(self.QUEUE_HEADERS) - 1, QHeaderView.ResizeMode.ResizeToContents
        )
        self._queue_table.verticalHeader().setVisible(False)
        self._queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._queue_table.setAlternatingRowColors(True)
        layout.addWidget(self._queue_table, 1)

        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        bar = QHBoxLayout()
        self._history_search = QLineEdit(page)
        self._history_search.setPlaceholderText("Tìm kiếm theo tiêu đề, URL hoặc kênh…")
        self._history_search.textChanged.connect(self._refresh_history)
        bar.addWidget(self._history_search, 1)

        refresh_btn = QPushButton("Làm mới")
        refresh_btn.clicked.connect(self._refresh_history)
        export_btn = QPushButton("Xuất CSV")
        export_btn.clicked.connect(self._on_export_history)
        bar.addWidget(refresh_btn)
        bar.addWidget(export_btn)
        layout.addLayout(bar)

        self._history_table = QTableWidget(0, len(self.HISTORY_HEADERS), page)
        self._history_table.setHorizontalHeaderLabels(list(self.HISTORY_HEADERS))
        self._history_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self._history_table.verticalHeader().setVisible(False)
        self._history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self._history_table, 1)

        return page

    # --- Tab: Cài đặt nâng cao -----------------------------------------------

    def _build_settings_tab(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setObjectName("VideoDownloaderSettingsScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        page = QWidget(scroll)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(16)

        general = QFrame(page)
        general.setObjectName("Surface")
        general.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        gen_layout = QFormLayout(general)
        gen_layout.setContentsMargins(14, 12, 14, 12)
        gen_layout.setSpacing(10)

        # Output directory row
        path_row = QHBoxLayout()
        self._output_dir_input = QLineEdit(self._config.output_dir)
        choose_dir_btn = QPushButton("Chọn thư mục")
        choose_dir_btn.clicked.connect(self._on_choose_output_dir)
        open_dir_btn = QPushButton("Mở thư mục")
        open_dir_btn.clicked.connect(self._on_open_output_dir)
        reset_btn = QPushButton("Mặc định")
        reset_btn.clicked.connect(self._on_reset_output_dir)
        path_row.addWidget(self._output_dir_input, 1)
        path_row.addWidget(choose_dir_btn)
        path_row.addWidget(open_dir_btn)
        path_row.addWidget(reset_btn)
        gen_layout.addRow("Thư mục lưu:", _wrap_in_widget(path_row))

        self._template_input = QLineEdit(self._config.output_template)
        gen_layout.addRow("Mẫu tên file:", self._template_input)

        self._folder_layout_combo = QComboBox()
        for value, label in _FOLDER_LAYOUTS:
            self._folder_layout_combo.addItem(label, value)
        gen_layout.addRow("Cấu trúc thư mục:", self._folder_layout_combo)

        self._quality_combo = QComboBox()
        for value, label in _QUALITY_CHOICES:
            self._quality_combo.addItem(label, value)
        gen_layout.addRow("Chất lượng:", self._quality_combo)

        self._format_combo = QComboBox()
        for value in OUTPUT_FORMATS:
            self._format_combo.addItem(value)
        gen_layout.addRow("Định dạng đầu ra:", self._format_combo)

        self._audio_only = QCheckBox("Chỉ tải âm thanh")
        gen_layout.addRow("", self._audio_only)
        self._audio_format_combo = QComboBox()
        for value in AUDIO_FORMATS:
            self._audio_format_combo.addItem(value)
        gen_layout.addRow("Định dạng âm thanh:", self._audio_format_combo)

        self._concurrency_spin = QSpinBox()
        self._concurrency_spin.setRange(1, 10)
        self._concurrency_spin.setValue(3)
        gen_layout.addRow("Số tác vụ song song:", self._concurrency_spin)

        self._concurrent_fragments_spin = QSpinBox()
        self._concurrent_fragments_spin.setRange(1, 16)
        self._concurrent_fragments_spin.setValue(4)
        gen_layout.addRow("Số fragment song song:", self._concurrent_fragments_spin)

        self._retries_spin = QSpinBox()
        self._retries_spin.setRange(0, 50)
        self._retries_spin.setValue(10)
        gen_layout.addRow("Số lần retry:", self._retries_spin)

        self._rate_limit_spin = QSpinBox()
        self._rate_limit_spin.setRange(0, 200_000)
        self._rate_limit_spin.setSpecialValueText("Không giới hạn")
        self._rate_limit_spin.setSuffix(" KiB/s")
        gen_layout.addRow("Giới hạn băng thông:", self._rate_limit_spin)

        outer.addWidget(general)

        # Auth & network section
        net = QFrame(page)
        net.setObjectName("Surface")
        net.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        net_layout = QFormLayout(net)
        net_layout.setContentsMargins(14, 12, 14, 12)
        net_layout.setSpacing(10)

        self._cookie_strategy_combo = QComboBox()
        for value, label in (
            ("none", "Không dùng cookie"),
            ("browser", "Đọc từ trình duyệt"),
            ("file", "Tệp cookies.txt"),
        ):
            self._cookie_strategy_combo.addItem(label, value)
        net_layout.addRow("Cookie:", self._cookie_strategy_combo)

        self._cookie_browser_combo = QComboBox()
        for browser in COOKIE_BROWSER_CHOICES:
            self._cookie_browser_combo.addItem(browser)
        net_layout.addRow("Trình duyệt:", self._cookie_browser_combo)

        cookie_file_row = QHBoxLayout()
        self._cookie_file_input = QLineEdit()
        choose_cookie_btn = QPushButton("Chọn tệp")
        choose_cookie_btn.clicked.connect(self._on_choose_cookie_file)
        cookie_file_row.addWidget(self._cookie_file_input, 1)
        cookie_file_row.addWidget(choose_cookie_btn)
        net_layout.addRow("Tệp cookies.txt:", _wrap_in_widget(cookie_file_row))

        self._proxy_input = QLineEdit()
        self._proxy_input.setPlaceholderText("http://host:port hoặc socks5://host:port")
        net_layout.addRow("Proxy:", self._proxy_input)

        self._user_agent_input = QLineEdit()
        self._user_agent_input.setPlaceholderText("Để trống nếu không cần thay đổi")
        net_layout.addRow("User-Agent:", self._user_agent_input)

        outer.addWidget(net)

        # Subtitles & metadata
        meta = QFrame(page)
        meta.setObjectName("Surface")
        meta.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        meta_layout = QFormLayout(meta)
        meta_layout.setContentsMargins(14, 12, 14, 12)
        meta_layout.setSpacing(10)

        self._embed_metadata = QCheckBox("Nhúng metadata")
        self._embed_metadata.setChecked(True)
        self._embed_thumbnail = QCheckBox("Nhúng thumbnail")
        self._write_thumbnail = QCheckBox("Lưu thumbnail riêng")
        self._write_metadata_json = QCheckBox("Lưu metadata JSON")
        self._embed_chapters = QCheckBox("Nhúng chapter")
        self._write_subtitles = QCheckBox("Tải phụ đề")
        self._auto_subtitles = QCheckBox("Tải phụ đề tự động")
        self._embed_subtitles = QCheckBox("Nhúng phụ đề")
        self._convert_srt = QCheckBox("Chuyển sang SRT")
        self._convert_srt.setChecked(True)
        for w in (
            self._embed_metadata,
            self._embed_thumbnail,
            self._write_thumbnail,
            self._write_metadata_json,
            self._embed_chapters,
            self._write_subtitles,
            self._auto_subtitles,
            self._embed_subtitles,
            self._convert_srt,
        ):
            meta_layout.addRow("", w)

        self._sub_langs_input = QLineEdit("vi,en")
        meta_layout.addRow("Ngôn ngữ phụ đề:", self._sub_langs_input)

        outer.addWidget(meta)

        save_btn = QPushButton("Áp dụng cài đặt")
        save_btn.setObjectName("PrimaryButton")
        save_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        save_btn.clicked.connect(self._apply_settings_form)
        outer.addWidget(save_btn)
        outer.addStretch(1)

        page.setMinimumHeight(page.sizeHint().height())
        scroll.setWidget(page)
        return scroll

    # --- Dependency status ----------------------------------------------------

    def _refresh_dependency_card(self) -> None:
        if self._facade is None:
            for badge in (
                self._badge_ytdlp,
                self._badge_ffmpeg,
                self._badge_ffprobe,
                self._badge_js,
            ):
                badge.set_state(False, "—")
            return
        status = self._facade.service.check_dependencies()
        self._dependency_status = status
        self._badge_ytdlp.set_state(
            status.ytdlp_available,
            f"yt-dlp {status.ytdlp_version or 'thiếu'}",
        )
        self._badge_ffmpeg.set_state(
            status.ffmpeg_available,
            "FFmpeg sẵn sàng" if status.ffmpeg_available else "Thiếu FFmpeg",
        )
        self._badge_ffprobe.set_state(
            status.ffprobe_available,
            "ffprobe sẵn sàng" if status.ffprobe_available else "Thiếu ffprobe",
        )
        self._badge_js.set_state(
            status.js_runtime_available,
            "JS runtime sẵn sàng" if status.js_runtime_available else "Không có JS runtime",
        )

    # --- Quick tab handlers ---------------------------------------------------

    def _on_paste_clipboard(self) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        clipboard = getattr(app, "clipboard", None)
        if clipboard is None:
            return
        text = clipboard().text() if callable(clipboard) else ""
        if text:
            existing = self._url_input.toPlainText().strip()
            self._url_input.setPlainText(f"{existing}\n{text}".strip())

    def _on_import_urls(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn tệp URL", "", "Văn bản (*.txt *.csv);;Tất cả (*.*)"
        )
        if not path:
            return
        try:
            data = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            self.error_message.emit(f"Không đọc được tệp: {exc}")
            return
        existing = self._url_input.toPlainText().strip()
        self._url_input.setPlainText(f"{existing}\n{data}".strip())

    def _on_analyze_clicked(self) -> None:
        urls = self._collect_urls()
        if not urls:
            self.status_message.emit("Vui lòng nhập ít nhất một URL.")
            return
        if self._facade is None:
            self.error_message.emit("Dịch vụ tải chưa sẵn sàng.")
            return
        if len(urls) > 50:
            QMessageBox.information(
                self,
                "Cảnh báo",
                "Bạn đang phân tích nhiều URL — quá trình có thể mất chút thời gian.",
            )
        self._preview_table.setRowCount(0)
        for url in urls:
            row = self._preview_table.rowCount()
            self._preview_table.insertRow(row)
            self._preview_table.setItem(row, 0, QTableWidgetItem(url))
            self._preview_table.setItem(row, 1, QTableWidgetItem("…"))
            self._preview_table.setItem(row, 2, QTableWidgetItem(""))
            self._preview_table.setItem(row, 3, QTableWidgetItem(""))
            self._preview_table.setItem(row, 4, QTableWidgetItem("Đang phân tích…"))
            self._analysis_worker.submit(
                url,
                lambda u, f=self._facade: f.service.analyze_url(u, max_entries=5),
            )

    def _on_analysis_finished(self, url: str, result: Any) -> None:
        for row in range(self._preview_table.rowCount()):
            item = self._preview_table.item(row, 0)
            if item and item.text() == url:
                if isinstance(result, Exception):
                    classified = classify_error(result)
                    self._preview_table.setItem(row, 4, QTableWidgetItem(classified.title))
                else:
                    info = result if isinstance(result, dict) else {}
                    kind = info.get("_type") or "video"
                    title = info.get("title") or info.get("uploader") or url
                    entries = info.get("entries") or []
                    self._preview_table.setItem(row, 1, QTableWidgetItem(detect_platform(url)))
                    self._preview_table.setItem(row, 2, QTableWidgetItem(str(title)))
                    self._preview_table.setItem(
                        row, 3, QTableWidgetItem(str(len(entries) if entries else 1))
                    )
                    self._preview_table.setItem(row, 4, QTableWidgetItem("Sẵn sàng"))
                    self._preview_table.setItem(row, 0, QTableWidgetItem(url))
                    note = QTableWidgetItem(str(kind))
                    self._preview_table.setItem(row, 1, note)
                break

    def _on_enqueue_clicked(self) -> None:
        urls = self._collect_urls()
        if not urls:
            self.status_message.emit("Không có URL nào để thêm vào hàng đợi.")
            return
        if self._facade is None:
            self.error_message.emit("Dịch vụ tải chưa sẵn sàng.")
            return
        self._apply_settings_form()
        added = 0
        for url in urls:
            self._facade.queue.add_job(url, self._config)
            added += 1
        self.status_message.emit(f"Đã thêm {added} URL vào hàng đợi.")
        self._tabs.setCurrentIndex(2)

    def _on_download_now(self) -> None:
        # Same as enqueue but auto-switch to queue tab; queue starts immediately.
        self._on_enqueue_clicked()

    # --- Channel handlers -----------------------------------------------------

    def _on_add_source(self) -> None:
        url, ok = _ask_text(self, "Thêm nguồn", "Nhập URL kênh / playlist:")
        if not ok or not url.strip():
            return
        source = {
            "url": url.strip(),
            "name": "",
            "limit_count": self._default_source_limit(),
            "start_index": 1,
            "order": "newest",
            "skip_existing": True,
            "enabled": True,
        }
        self._sources.append(source)
        self._refresh_sources_table()

    def _on_import_sources(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Nhập danh sách kênh", "", "Văn bản (*.txt *.csv);;Tất cả (*.*)"
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            self.error_message.emit(f"Không đọc được tệp: {exc}")
            return
        for url in parse_url_list(content):
            self._sources.append(
                {
                    "url": url,
                    "name": "",
                    "limit_count": self._default_source_limit(),
                    "start_index": 1,
                    "order": "newest",
                    "skip_existing": True,
                    "enabled": True,
                }
            )
        self._refresh_sources_table()

    def _on_analyze_sources(self) -> None:
        if self._facade is None:
            return
        for source in self._sources:
            if not source.get("enabled", True):
                continue
            limit = self._source_limit_count(source)
            self._analysis_worker.submit(
                source["url"],
                lambda u, f=self._facade, max_entries=limit: f.service.analyze_url(
                    u, max_entries=max_entries or None
                ),
            )
        self.status_message.emit("Đã yêu cầu phân tích các nguồn.")

    def _on_enqueue_sources(self) -> None:
        if self._facade is None:
            return
        self._apply_settings_form()
        total = 0
        for source in self._sources:
            if not source.get("enabled", True):
                continue
            url = source["url"]
            limit = self._source_limit_count(source)
            try:
                info = self._facade.service.analyze_url(url, max_entries=limit or None)
            except YtDlpDependencyError:
                self.error_message.emit("Cần cài yt-dlp trước khi tải nguồn.")
                return
            except Exception as exc:  # noqa: BLE001 - user feedback only
                classified = classify_error(exc)
                self.error_message.emit(f"{classified.title} ({url})")
                continue
            entries = info.get("entries") or []
            if not entries:
                self._facade.queue.add_job(url, self._config)
                total += 1
                continue
            for entry in entries[: limit or len(entries)]:
                if not isinstance(entry, dict):
                    continue
                entry_url = entry.get("url") or entry.get("webpage_url") or url
                self._facade.queue.add_job(entry_url, self._config, title=entry.get("title"))
                total += 1
        self.status_message.emit(f"Đã thêm {total} video vào hàng đợi.")
        self._tabs.setCurrentIndex(2)

    def _refresh_sources_table(self) -> None:
        self._sources_table.setRowCount(0)
        for source in self._sources:
            row = self._sources_table.rowCount()
            self._sources_table.insertRow(row)
            self._sources_table.setItem(row, 0, QTableWidgetItem("Bật" if source.get("enabled") else "Tắt"))
            self._sources_table.setItem(row, 1, QTableWidgetItem(source.get("url", "")))
            self._sources_table.setItem(row, 2, QTableWidgetItem(source.get("name", "")))
            limit_spin = QSpinBox(self._sources_table)
            limit_spin.setRange(0, 1000)
            limit_spin.setSpecialValueText("Tất cả")
            limit_spin.setValue(self._source_limit_count(source))
            limit_spin.valueChanged.connect(
                lambda value, s=source: self._set_source_limit(s, value)
            )
            self._sources_table.setCellWidget(row, 3, limit_spin)
            self._sources_table.setItem(row, 4, QTableWidgetItem(str(source.get("start_index", 1))))
            self._sources_table.setItem(row, 5, QTableWidgetItem(source.get("order", "newest")))
            self._sources_table.setItem(
                row, 6, QTableWidgetItem("Bỏ qua" if source.get("skip_existing") else "Tải lại")
            )
            del_btn = QPushButton("Xóa")
            del_btn.clicked.connect(lambda _checked=False, idx=row: self._remove_source(idx))
            self._sources_table.setCellWidget(row, 7, del_btn)

    def _remove_source(self, idx: int) -> None:
        if 0 <= idx < len(self._sources):
            self._sources.pop(idx)
            self._refresh_sources_table()

    def _default_source_limit(self) -> int:
        spin = getattr(self, "_default_source_limit_spin", None)
        if spin is None:
            return 50
        return int(spin.value())

    def _source_limit_count(self, source: dict[str, Any]) -> int:
        try:
            return max(0, int(source.get("limit_count", self._default_source_limit())))
        except (TypeError, ValueError):
            return self._default_source_limit()

    def _set_source_limit(self, source: dict[str, Any], value: int) -> None:
        source["limit_count"] = max(0, int(value))

    # --- Queue handlers -------------------------------------------------------

    def _on_start_all(self) -> None:
        # Re-queues every paused/cancelled job so the executor picks them up.
        if self._facade is None:
            return
        for job in self._facade.queue.list_jobs():
            if job.status in ("paused", "cancelled", "failed", "queued"):
                self._facade.queue.retry(job.id)

    def _on_cancel_all(self) -> None:
        if self._facade is None:
            return
        if QMessageBox.question(
            self,
            "Xác nhận",
            "Hủy toàn bộ tác vụ trong hàng đợi?",
        ) != QMessageBox.StandardButton.Yes:
            return
        n = self._facade.queue.cancel_all()
        self.status_message.emit(f"Đã hủy {n} tác vụ.")

    def _on_retry_failed(self) -> None:
        if self._facade is None:
            return
        for job in self._facade.queue.list_jobs():
            if job.status in ("failed", "cancelled"):
                self._facade.queue.retry(job.id)

    def _on_clear_done(self) -> None:
        if self._facade is None:
            return
        for job in list(self._facade.queue.list_jobs()):
            if job.status in ("completed", "skipped", "failed", "cancelled"):
                self._facade.queue.remove(job.id)
        self._rebuild_queue_table()

    def _on_job_added(self, job: QueueJob) -> None:
        self._jobs_by_id[job.id] = job
        self._append_queue_row(job)

    def _on_job_updated(self, job: QueueJob) -> None:
        self._jobs_by_id[job.id] = job
        row = self._row_by_job_id.get(job.id)
        if row is None:
            self._append_queue_row(job)
            return
        self._fill_queue_row(row, job)

    def _on_job_finished(self, job: QueueJob) -> None:
        self._on_job_updated(job)
        if job.status == "completed":
            self.status_message.emit(f"Hoàn thành: {job.title or job.url}")
        elif job.status == "failed":
            self.error_message.emit(
                f"Lỗi: {(job.error_message or '')[:80]}".strip()
            )

    def _append_queue_row(self, job: QueueJob) -> None:
        row = self._queue_table.rowCount()
        self._queue_table.insertRow(row)
        self._row_by_job_id[job.id] = row
        self._fill_queue_row(row, job)

    def _fill_queue_row(self, row: int, job: QueueJob) -> None:
        self._queue_table.setItem(row, 0, QTableWidgetItem(job.title or job.url))
        self._queue_table.setItem(row, 1, QTableWidgetItem(job.platform or "?"))
        self._queue_table.setItem(row, 2, QTableWidgetItem(job.config.quality))
        self._queue_table.setItem(row, 3, QTableWidgetItem(_status_label(job.status)))
        self._queue_table.setItem(
            row, 4, QTableWidgetItem(f"{job.progress:.1f}%")
        )
        self._queue_table.setItem(
            row, 5, QTableWidgetItem(_format_speed(job.speed))
        )
        self._queue_table.setItem(
            row, 6, QTableWidgetItem(_format_eta(job.eta))
        )
        self._queue_table.setItem(
            row, 7, QTableWidgetItem(job.output_dir or job.config.output_dir)
        )
        actions = self._queue_table.cellWidget(row, 8)
        if actions is None:
            actions_widget = QWidget()
            box = QHBoxLayout(actions_widget)
            box.setContentsMargins(2, 2, 2, 2)
            box.setSpacing(4)
            cancel_btn = QToolButton()
            cancel_btn.setText("Hủy")
            cancel_btn.clicked.connect(lambda _c=False, jid=job.id: self._cancel_job(jid))
            retry_btn = QToolButton()
            retry_btn.setText("Thử lại")
            retry_btn.clicked.connect(lambda _c=False, jid=job.id: self._retry_job(jid))
            open_btn = QToolButton()
            open_btn.setText("Mở")
            open_btn.clicked.connect(lambda _c=False, jid=job.id: self._open_job_path(jid))
            box.addWidget(cancel_btn)
            box.addWidget(retry_btn)
            box.addWidget(open_btn)
            self._queue_table.setCellWidget(row, 8, actions_widget)

    def _cancel_job(self, job_id: int) -> None:
        if self._facade is None:
            return
        self._facade.queue.cancel(job_id)

    def _retry_job(self, job_id: int) -> None:
        if self._facade is None:
            return
        self._facade.queue.retry(job_id)

    def _open_job_path(self, job_id: int) -> None:
        job = self._jobs_by_id.get(job_id)
        if job is None:
            return
        target = job.final_path or job.output_dir or job.config.output_dir
        if target:
            open_in_file_manager(target)

    def _rebuild_queue_table(self) -> None:
        self._queue_table.setRowCount(0)
        self._row_by_job_id.clear()
        if self._facade is None:
            return
        for job in self._facade.queue.list_jobs():
            self._append_queue_row(job)

    def _refresh_metrics(self) -> None:
        if self._facade is None:
            return
        jobs = self._facade.queue.list_jobs()
        metrics = aggregate_metrics(jobs)
        c = metrics["counts"]
        self._metric_total.setText(f"Tổng: {metrics['total_jobs']}")
        self._metric_running.setText(f"Đang tải: {c['running']}")
        self._metric_done.setText(f"Hoàn thành: {c['completed']}")
        self._metric_failed.setText(f"Lỗi: {c['failed']}")
        self._metric_speed.setText(
            f"Tốc độ: {_format_speed(metrics['total_speed_bps'])}"
        )

    # --- History handlers -----------------------------------------------------

    def _refresh_history(self) -> None:
        if self._facade is None:
            return
        try:
            import asyncio

            rows = asyncio.run(self._facade.history_repository.list_recent())
        except Exception as exc:  # noqa: BLE001 - read-only path
            logger.warning("Failed to load history: %s", exc)
            return
        needle = self._history_search.text().strip().lower()
        self._history_table.setRowCount(0)
        for record in rows:
            if needle and needle not in (
                (record.title or "").lower()
                + (record.url or "").lower()
                + (record.uploader or "").lower()
            ):
                continue
            row = self._history_table.rowCount()
            self._history_table.insertRow(row)
            self._history_table.setItem(row, 0, QTableWidgetItem(record.title or record.url))
            self._history_table.setItem(row, 1, QTableWidgetItem(record.extractor or ""))
            self._history_table.setItem(row, 2, QTableWidgetItem(record.uploader or ""))
            self._history_table.setItem(row, 3, QTableWidgetItem(_status_label(record.status)))
            self._history_table.setItem(row, 4, QTableWidgetItem(_format_size(record.file_size)))
            self._history_table.setItem(
                row, 5, QTableWidgetItem(_format_dt(record.started_at))
            )
            self._history_table.setItem(
                row, 6, QTableWidgetItem(_format_dt(record.completed_at))
            )
            self._history_table.setItem(
                row, 7, QTableWidgetItem(record.output_path or "")
            )

    def _on_export_history(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Xuất lịch sử",
            "history.csv",
            "CSV (*.csv)",
        )
        if not path:
            return
        rows: list[str] = ["title,url,extractor,uploader,status,size,path"]
        for r in range(self._history_table.rowCount()):
            cells = []
            for c in range(self._history_table.columnCount()):
                item = self._history_table.item(r, c)
                cells.append('"' + (item.text() if item else "").replace('"', "'") + '"')
            rows.append(",".join(cells))
        try:
            Path(path).write_text("\n".join(rows), encoding="utf-8")
            self.status_message.emit(f"Đã xuất {self._history_table.rowCount()} dòng.")
        except OSError as exc:
            self.error_message.emit(f"Không thể xuất CSV: {exc}")

    # --- Settings handlers ----------------------------------------------------

    def _on_choose_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu", self._output_dir_input.text() or "")
        if path:
            self._output_dir_input.setText(path)

    def _on_open_output_dir(self) -> None:
        path = self._output_dir_input.text().strip()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _on_reset_output_dir(self) -> None:
        default = str(Path.home() / "Downloads" / "NewsFlowAI")
        self._output_dir_input.setText(default)

    def _on_choose_cookie_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn cookies.txt", "", "Cookies (*.txt);;Tất cả (*.*)"
        )
        if path:
            self._cookie_file_input.setText(path)

    def _apply_settings_form(self) -> None:
        try:
            self._config = DownloadConfig(
                quality=self._quality_combo.currentData() or "best",
                output_format=self._format_combo.currentText(),
                audio_only=self._audio_only.isChecked(),
                audio_format=self._audio_format_combo.currentText(),
                concurrent_fragments=self._concurrent_fragments_spin.value(),
                retries=self._retries_spin.value(),
                rate_limit_kib=self._rate_limit_spin.value() or None,
                output_dir=self._output_dir_input.text().strip()
                or self._config.output_dir,
                output_template=self._template_input.text().strip()
                or self._config.output_template,
                embed_metadata=self._embed_metadata.isChecked(),
                embed_thumbnail=self._embed_thumbnail.isChecked(),
                write_thumbnail=self._write_thumbnail.isChecked(),
                write_metadata_json=self._write_metadata_json.isChecked(),
                embed_chapters=self._embed_chapters.isChecked(),
                write_subtitles=self._write_subtitles.isChecked(),
                auto_subtitles=self._auto_subtitles.isChecked(),
                embed_subtitles=self._embed_subtitles.isChecked(),
                convert_subtitles_to_srt=self._convert_srt.isChecked(),
                subtitle_languages=[
                    lang.strip()
                    for lang in self._sub_langs_input.text().split(",")
                    if lang.strip()
                ],
                cookie_strategy=self._cookie_strategy_combo.currentData() or "none",
                cookie_browser=self._cookie_browser_combo.currentText() or None,
                cookies_file=self._cookie_file_input.text().strip() or None,
                proxy=self._proxy_input.text().strip() or None,
                user_agent=self._user_agent_input.text().strip() or None,
            )
            if self._facade is not None:
                self._facade.queue.set_concurrency(self._concurrency_spin.value())
            self.status_message.emit("Đã áp dụng cài đặt mới.")
        except Exception as exc:  # noqa: BLE001 - guard against bad form values
            self.error_message.emit(f"Cài đặt không hợp lệ: {exc}")

    def _apply_preset(self, preset_name: str) -> None:
        from app_newsflow_legacy.services.video_downloader.options_builder import apply_preset

        self._config = apply_preset(self._config, preset_name)
        self._update_form_from_config()
        self.status_message.emit("Đã áp dụng preset.")

    def _update_form_from_config(self) -> None:
        self._quality_combo.setCurrentIndex(
            max(0, self._quality_combo.findData(self._config.quality))
        )
        self._format_combo.setCurrentText(self._config.output_format)
        self._audio_only.setChecked(self._config.audio_only)
        self._audio_format_combo.setCurrentText(self._config.audio_format)
        self._embed_metadata.setChecked(self._config.embed_metadata)
        self._embed_thumbnail.setChecked(self._config.embed_thumbnail)
        self._write_thumbnail.setChecked(self._config.write_thumbnail)

    # --- Helpers --------------------------------------------------------------

    def _collect_urls(self) -> list[str]:
        text = self._url_input.toPlainText()
        urls = parse_url_list(text)
        unique, _dups = deduplicate_urls(urls)
        return unique

    def closeEvent(self, event: Any) -> None:  # type: ignore[override]
        self._refresh_metrics_timer.stop()
        self._analysis_worker.shutdown()
        super().closeEvent(event)


def _wrap_in_widget(layout: QHBoxLayout) -> QWidget:
    """Pack a layout into a QWidget for use with QFormLayout rows."""
    holder = QWidget()
    holder.setLayout(layout)
    return holder


def _ask_text(parent: QWidget, title: str, prompt: str) -> tuple[str, bool]:
    """Tiny wrapper around QInputDialog.getText (kept here to avoid extra import)."""
    from PySide6.QtWidgets import QInputDialog

    text, ok = QInputDialog.getText(parent, title, prompt)
    return text, ok


def _status_label(status: str) -> str:
    return {
        "queued": "Đang chờ",
        "downloading": "Đang tải",
        "merging": "Đang ghép",
        "postprocessing": "Đang hậu xử lý",
        "paused": "Tạm dừng",
        "completed": "Hoàn thành",
        "failed": "Thất bại",
        "cancelled": "Đã hủy",
        "skipped": "Bỏ qua",
        "analyzing": "Đang phân tích",
    }.get(status, status)


def _format_speed(speed: float | None) -> str:
    if not speed:
        return "—"
    if speed > 1024 * 1024:
        return f"{speed / (1024 * 1024):.1f} MB/s"
    if speed > 1024:
        return f"{speed / 1024:.0f} KB/s"
    return f"{int(speed)} B/s"


def _format_eta(eta: int | None) -> str:
    if not eta:
        return "—"
    if eta > 3600:
        return f"{eta // 3600}h{(eta % 3600) // 60:02d}m"
    if eta > 60:
        return f"{eta // 60}m{eta % 60:02d}s"
    return f"{eta}s"


def _format_size(size: int | None) -> str:
    if not size:
        return "—"
    if size > 1024 * 1024 * 1024:
        return f"{size / (1024 ** 3):.2f} GB"
    if size > 1024 * 1024:
        return f"{size / (1024 ** 2):.1f} MB"
    if size > 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def _format_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone().strftime("%Y-%m-%d %H:%M")


__all__ = ["VideoDownloaderPage"]
