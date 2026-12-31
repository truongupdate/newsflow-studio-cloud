"""Settings dialog for Auto Publish pipeline."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import AppConfig
from app.services.auto_publish.affiliate import (
    DEFAULT_AFFILIATE_COMMENT_TEMPLATE,
    DEFAULT_AFFILIATE_COMMENT_TEMPLATES,
    DEFAULT_AFFILIATE_METADATA_TEMPLATE,
    DEFAULT_DONATE_COMMENT_TEMPLATES,
    DEFAULT_DONATE_METADATA_TEMPLATE,
    donate_templates_from_text,
    parse_shopee_affiliate_text,
)
from app.services.auto_publish.proxy_client import ProxyVnClient
from app.services.auto_publish.settings_store import (
    AutoPublishSettings,
    AutoPublishSettingsStore,
)
from PySide6.QtCore import QDate, QObject, Qt, QThread, QTime, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QApplication,
)

from app_newsflow_legacy.services.feed_catalog import FEED_CATALOG
from app_newsflow_legacy.services.account_video_profile import profile_key
from app_newsflow_legacy.ui.dialogs.account_video_profile_dialog import AccountVideoProfileDialog

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

AUTO_PUBLISH_SETTINGS_KEY = "auto_publish"
MAX_VIDEOS_PER_ACCOUNT = 500
MAX_AUTO_PUBLISH_CONCURRENT_JOBS = 10


def _as_dict(value: Any) -> dict[str, Any]:
    """Coerce JSON-loaded values to a dict so legacy callers don't crash."""
    return dict(value) if isinstance(value, dict) else {}

def _split_proxy_api_keys(raw: str) -> list[str]:
    """Split comma/newline separated proxy API keys while preserving order."""
    keys: list[str] = []
    seen: set[str] = set()
    for value in re.split(r"[,;\r\n]+", str(raw or "")):
        key = value.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return keys

def _mask_proxy_api_key(key: str) -> str:
    """Mask a secret key for display in the settings dialog."""
    text = str(key or "").strip()
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}...{text[-4:]}"


class AutoPublishSettingsDialog(QDialog):
    """Unified settings dialog for the Auto Publish pipeline."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        config: AppConfig | None = None,
        store: AutoPublishSettingsStore | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Cài đặt Pipeline Tự Động")
        # Lower bound only — actual size is clamped to the screen in _build_ui
        # so the Save button is always reachable on shorter laptop screens.
        self.setMinimumSize(900, 520)
        self.setModal(True)

        self._store = store or AutoPublishSettingsStore(config)
        # Settings data — mirror of the persisted state, refreshed on save.
        self.settings: dict[str, Any] = {}

        # Shared state across tabs (Source / Script / Video share the same fetched articles)
        self._shared_articles: list[dict] = []
        self._article_list_widgets: list[QListWidget] = []
        self._test_crawl_thread: QThread | None = None
        self._test_script_thread: QThread | None = None
        self._image_reply: QNetworkReply | None = None
        self._image_loader: QNetworkAccessManager | None = None
        self._video_image_reply: QNetworkReply | None = None
        self._video_image_loader: QNetworkAccessManager | None = None

        self._build_ui()
        self._load_settings()

    def _build_ui(self):
        """Build the main dialog UI.

        Layout invariants worth keeping:
        - Tabs take stretch=1 so the button row stays anchored to the bottom
          even when the screen is shorter than the dialog's intrinsic size.
        - Initial size is clamped to 90% of the available screen so the Save
          button is reachable on 1080p / scaled-DPI laptops without scrolling
          the OS chrome off-screen.
        """
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Title
        title = QLabel("Cài đặt Pipeline Tự Động")
        title.setStyleSheet("font-size: 18px; font-weight: bold; padding: 10px;")
        layout.addWidget(title)

        # Tab widget
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        # Build 4 tabs
        self.tabs.addTab(self._build_news_source_tab(), "📰 Nguồn tin & Chủ đề")
        self.article_filter_tab = self._build_article_filter_tab()
        self.tabs.addTab(self.article_filter_tab, "\u004c\u1ecdc b\u00e0i b\u00e1o")
        self.tabs.addTab(self._build_script_tab(), "📝 Tạo kịch bản")
        self.tabs.addTab(self._build_video_tab(), "🎬 Tạo video")
        self.tabs.addTab(self._build_schedule_tab(), "📅 Lịch đăng & Tài khoản")
        self.tabs.addTab(self._build_proxy_tab(), "Proxy")
        self.tabs.addTab(self._build_affiliate_tab(), "Tiếp thị liên kết")
        self.tabs.addTab(self._build_donate_tab(), "Donate / Ủng hộ")

        layout.addWidget(self.tabs, 1)

        # Button box — pinned to the bottom, never grows
        button_box = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        button_box.button(QDialogButtonBox.Save).setText("Lưu")
        button_box.button(QDialogButtonBox.Cancel).setText("Hủy")
        button_box.accepted.connect(self._save_settings)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box, 0)

        # Open at the full available height so every tab's content is visible
        # without scrolling. Use a wider working area so the three account
        # columns remain readable without adding horizontal scrolling.
        # NOTE: move() positions the FRAME (title bar + borders), so the client
        # rect would otherwise extend past the work area by the title bar
        # height — pushing the Save button under the taskbar. Reserve a
        # conservative 80px for frame chrome so the bottom row stays visible.
        try:
            screen = self.screen() if hasattr(self, "screen") else None
            geo = screen.availableGeometry() if screen else None
            if geo is not None:
                frame_reserve = 80
                h = max(520, geo.height() - frame_reserve)
                w = min(1600, max(900, int(geo.width() * 0.85)))
                self.setMaximumHeight(h)
                self.resize(w, h)
                # Anchor to the top of the work area so the dialog uses
                # nearly the full vertical span without clipping.
                self.move(geo.x() + (geo.width() - w) // 2, geo.y())
        except Exception:
            pass

    def _build_news_source_tab(self) -> QWidget:
        """Tab 1: News sources, topics, and the per-crawl filter rules.

        The filter group below is what the pipeline actually applies after the
        feed catalog returns articles — keywords, language, dedupe, recency,
        sort order. They live next to the source selectors so users see the
        full crawl contract in one place.

        Like the Video tab, this tab supports two modes:

        * **Inherit from News Feed** (default for new settings) — the pipeline
          uses whatever sources/categories the user picked in the News Feed
          page. Source selectors here go read-only; the filter knobs stay
          editable since News Feed doesn't expose them.
        * **Tùy chỉnh riêng cho Auto Publish** — full per-AP override.
        """
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        intro = QLabel(
            "Chọn nguồn + chủ đề và lọc bài trước khi đẩy vào pipeline. "
            "Các bộ lọc bên phải áp dụng SAU khi tải RSS."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        # ---- Source toggle: ké từ News Feed hay tùy chỉnh riêng ------------
        from PySide6.QtWidgets import QButtonGroup, QRadioButton

        source_group = QGroupBox("Nguồn cấu hình nguồn tin")
        source_layout = QVBoxLayout(source_group)
        self.inherit_news_feed_radio = QRadioButton(
            "Dùng cài đặt từ trang Nguồn tin (khuyến nghị — chung 1 chỗ chỉnh)"
        )
        self.custom_news_feed_radio = QRadioButton(
            "Tùy chỉnh riêng cho Auto Publish"
        )
        self._news_source_group = QButtonGroup(self)
        self._news_source_group.addButton(self.inherit_news_feed_radio, 1)
        self._news_source_group.addButton(self.custom_news_feed_radio, 0)
        self.inherit_news_feed_radio.setChecked(True)
        source_layout.addWidget(self.inherit_news_feed_radio)
        source_layout.addWidget(self.custom_news_feed_radio)

        self.news_feed_summary_label = QLabel()
        self.news_feed_summary_label.setWordWrap(True)
        self.news_feed_summary_label.setStyleSheet(
            "QLabel { background: rgba(255,255,255,0.04); padding: 8px; "
            "border: 1px solid rgba(255,255,255,0.08); border-radius: 4px; }"
        )
        source_layout.addWidget(self.news_feed_summary_label)
        self.refresh_news_feed_summary_button = QPushButton("Làm mới News Feed summary")
        self.refresh_news_feed_summary_button.clicked.connect(
            self._refresh_news_feed_summary
        )
        source_layout.addWidget(self.refresh_news_feed_summary_button)
        outer.addWidget(source_group)
        self.inherit_news_feed_radio.toggled.connect(self._on_inherit_news_feed_toggle)

        # ---- Crawl filter rules ------------------------------------------
        # Hai cột grid: numeric/combo bên trái + bên phải, checkbox xếp dọc
        # phía dưới. Single-column QFormLayout với 12 hàng quá cao nên khi
        # splitter bên dưới chiếm space, các hàng bị crush và checkbox đè
        # label hàng kế.
        filter_group = QGroupBox("Bộ lọc nội dung (áp dụng cho mọi nguồn đã bật)")
        filter_grid = QGridLayout()
        filter_grid.setHorizontalSpacing(16)
        filter_grid.setVerticalSpacing(6)
        filter_grid.setColumnStretch(1, 1)
        filter_grid.setColumnStretch(3, 1)

        def _add_field(row: int, col: int, label: str, widget: QWidget) -> None:
            filter_grid.addWidget(QLabel(label), row, col * 2)
            filter_grid.addWidget(widget, row, col * 2 + 1)

        self.crawl_must_keywords_edit = QLineEdit()
        self.crawl_must_keywords_edit.setPlaceholderText(
            "Phân cách bằng dấu phẩy. Bài phải chứa ít nhất 1 từ."
        )
        _add_field(0, 0, "Phải chứa từ khóa:", self.crawl_must_keywords_edit)

        self.crawl_avoid_keywords_edit = QLineEdit()
        self.crawl_avoid_keywords_edit.setPlaceholderText("Loại bài có chứa các từ này.")
        _add_field(0, 1, "Loại bỏ nếu chứa:", self.crawl_avoid_keywords_edit)

        self.crawl_recency_hours_spin = QSpinBox()
        self.crawl_recency_hours_spin.setRange(0, 24 * 30)
        self.crawl_recency_hours_spin.setValue(24)
        self.crawl_recency_hours_spin.setSpecialValueText("Tắt — không giới hạn theo thời gian")
        self.crawl_recency_hours_spin.setSuffix(" giờ trước")
        self.crawl_recency_hours_spin.setToolTip(
            "Chỉ lấy bài có timestamp trong khoảng N giờ gần đây. 0 = không lọc."
        )
        _add_field(1, 0, "Chỉ lấy bài đăng trong:", self.crawl_recency_hours_spin)

        self.crawl_language_combo = QComboBox()
        self.crawl_language_combo.addItem("Tất cả", "")
        self.crawl_language_combo.addItem("Tiếng Việt", "vi")
        self.crawl_language_combo.addItem("English", "en")
        self.crawl_language_combo.addItem("中文", "zh")
        _add_field(1, 1, "Ngôn ngữ bài báo:", self.crawl_language_combo)

        self.crawl_sort_combo = QComboBox()
        self.crawl_sort_combo.addItem("Mới nhất trước", "newest")
        self.crawl_sort_combo.addItem("Cũ nhất trước", "oldest")
        self.crawl_sort_combo.addItem("Theo thứ tự RSS", "feed")
        self.crawl_sort_combo.addItem("Ngẫu nhiên (giảm pattern)", "random")
        _add_field(2, 0, "Sắp xếp:", self.crawl_sort_combo)

        # Checkboxes chiếm 1 hàng riêng, span cả 4 cột
        self.crawl_require_image_check = QCheckBox(
            "Bỏ bài không có ảnh (tránh slideshow rỗng)"
        )
        self.crawl_require_image_check.setChecked(True)
        filter_grid.addWidget(self.crawl_require_image_check, 3, 0, 1, 4)

        self.crawl_dedupe_check = QCheckBox(
            "Khử trùng lặp theo URL/tiêu đề (giữa các lần crawl)"
        )
        self.crawl_dedupe_check.setToolTip(
            "Bỏ qua URL/tiêu đề đã gặp trong các job gần đây."
        )
        self.crawl_dedupe_check.setChecked(True)
        filter_grid.addWidget(self.crawl_dedupe_check, 4, 0, 1, 4)

        self.crawl_skip_published_check = QCheckBox(
            "Bỏ bài đã render trước đó (kiểm tra database)"
        )
        self.crawl_skip_published_check.setToolTip(
            "Tắt để cho phép thử lại bài đã có trong lịch sử Auto Publish."
        )
        self.crawl_skip_published_check.setChecked(True)
        filter_grid.addWidget(self.crawl_skip_published_check, 5, 0, 1, 4)

        self.crawl_viral_scoring_check = QCheckBox(
            "Chấm điểm độ phù hợp/viral trước khi tạo video"
        )
        self.crawl_viral_scoring_check.setChecked(True)
        filter_grid.addWidget(self.crawl_viral_scoring_check, 6, 0, 1, 2)

        self.crawl_auto_skip_weak_check = QCheckBox(
            "Tự động bỏ bài điểm thấp"
        )
        self.crawl_auto_skip_weak_check.setChecked(True)
        filter_grid.addWidget(self.crawl_auto_skip_weak_check, 6, 2, 1, 2)

        self.crawl_viral_threshold_spin = QSpinBox()
        self.crawl_viral_threshold_spin.setRange(0, 100)
        self.crawl_viral_threshold_spin.setValue(65)
        self.crawl_viral_threshold_spin.setSuffix(" / 100")
        _add_field(7, 0, "Ngưỡng điểm tối thiểu:", self.crawl_viral_threshold_spin)

        self.crawl_viral_ai_check = QCheckBox(
            "Dùng AI xem xét bài ở vùng điểm giáp ranh (Facebook; cần provider AI)"
        )
        self.crawl_viral_ai_check.setToolTip(
            "Chỉ có hiệu lực khi bài nằm gần ngưỡng điểm và pipeline có AI provider."
        )
        filter_grid.addWidget(self.crawl_viral_ai_check, 8, 0, 1, 4)

        filter_group.setLayout(filter_grid)
        self._article_filter_group = filter_group

        splitter = QSplitter(Qt.Orientation.Horizontal)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(10)

        self.news_source_blocks: dict[str, dict] = {}
        for catalog_source in FEED_CATALOG:
            block = self._build_source_block(catalog_source)
            host_layout.addWidget(block["group"])
            self.news_source_blocks[catalog_source.key] = block
        host_layout.addStretch(1)
        scroll.setWidget(host)
        # Keep handle so the inherit toggle can disable the source selector area.
        self._news_source_scroll = scroll
        splitter.addWidget(scroll)

        splitter.setStretchFactor(0, 1)
        outer.addWidget(splitter, 1)

        # Apply initial state now that sub-widgets exist.
        self._refresh_news_feed_summary()
        self._on_inherit_news_feed_toggle(self.inherit_news_feed_radio.isChecked())

        return tab

    def _build_article_filter_tab(self) -> QWidget:
        """Dedicated tab for the article filters applied by Auto Publish."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        intro = QLabel(
            "\u0054\u0068\u1ee9 \u0074\u1ef1 \u006c\u1ecdc: \u0073\u1eafp \u0078\u1ebfp RSS \u2192 \u0062\u1ecf \u0074r\u00f9ng URL/ti\u00eau \u0111\u1ec1 \u2192 "
            "l\u1ecdc \u0074\u1eeb kh\u00f3a, \u0111\u1ed9 d\u00e0i t\u00f3m t\u1eaft, ng\u00f4n ng\u1eef, th\u1eddi gian v\u00e0 \u1ea3nh \u2192 "
            "ch\u1ea5m \u0111i\u1ec3m viral tr\u01b0\u1edbc khi render."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        group = getattr(self, "_article_filter_group", None)
        if group is not None:
            layout.addWidget(group)
        layout.addWidget(self._build_test_crawl_panel(), 1)
        return tab

    def _on_inherit_news_feed_toggle(self, inherit: bool) -> None:
        """Disable the AP source selector when inherit-from-News-Feed is on.

        The crawl filters (right column) stay editable in both modes — News
        Feed doesn't expose them, so they're always AP-only knobs.
        """
        scroll = getattr(self, "_news_source_scroll", None)
        if scroll is not None:
            scroll.setEnabled(not inherit)
        summary = getattr(self, "news_feed_summary_label", None)
        refresh = getattr(self, "refresh_news_feed_summary_button", None)
        if summary is not None:
            summary.setVisible(inherit)
        if refresh is not None:
            refresh.setVisible(inherit)

    def _refresh_news_feed_summary(self) -> None:
        """Reload News Feed settings into the read-only summary."""
        if not hasattr(self, "news_feed_summary_label"):
            return
        try:
            from app.services.auto_publish.news_feed_reader import (
                load_news_feed_settings,
                news_feed_summary_lines,
            )

            settings = load_news_feed_settings()
        except Exception:  # noqa: BLE001
            logger.exception("Auto Publish: failed to load News Feed settings")
            settings = None

        if settings is None:
            self.news_feed_summary_label.setText(
                "Chưa tìm thấy cài đặt Nguồn tin. Mở trang Nguồn tin, "
                "chỉnh và bấm 'Save' rồi quay lại đây bấm 'Làm mới'."
            )
            return
        lines = news_feed_summary_lines(settings)
        body = "<br>".join(
            f"<b>{label}:</b> {value.replace(chr(10), '<br>&nbsp;&nbsp;')}"
            for label, value in lines
        )
        self.news_feed_summary_label.setText(
            "Pipeline sẽ crawl theo cài đặt Nguồn tin sau:<br>" + body
        )

    def _build_source_block(self, source) -> dict:
        """Build one outlet's group box: enable toggle + per-category checkboxes."""
        group = QGroupBox(source.name)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        enable_box = QCheckBox("Bật")
        enable_box.setChecked(True)
        header.addWidget(enable_box)
        header.addStretch(1)
        all_btn = QPushButton("Tất cả")
        none_btn = QPushButton("Bỏ chọn")
        header.addWidget(all_btn)
        header.addWidget(none_btn)
        layout.addLayout(header)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        category_boxes: dict[str, QCheckBox] = {}
        columns = 3
        for index, category in enumerate(source.categories):
            box = QCheckBox(category.label)
            grid.addWidget(box, index // columns, index % columns)
            category_boxes[category.slug] = box
        layout.addLayout(grid)

        def set_all(checked: bool) -> None:
            for cb in category_boxes.values():
                cb.setChecked(checked)

        def on_toggle(enabled: bool) -> None:
            for cb in category_boxes.values():
                cb.setEnabled(enabled)
            all_btn.setEnabled(enabled)
            none_btn.setEnabled(enabled)

        all_btn.clicked.connect(lambda: set_all(True))
        none_btn.clicked.connect(lambda: set_all(False))
        enable_box.toggled.connect(on_toggle)

        return {
            "group": group,
            "source": source,
            "enable": enable_box,
            "categories": category_boxes,
        }

    def _register_article_list(self, widget: QListWidget) -> None:
        """Register a QListWidget that mirrors the shared article list."""
        self._article_list_widgets.append(widget)

    def _set_shared_articles(self, results: list[dict]) -> None:
        """Replace the shared article list and refresh every registered widget."""
        self._shared_articles = list(results)
        for lst in self._article_list_widgets:
            lst.blockSignals(True)
            lst.clear()
            if not self._shared_articles:
                lst.addItem("(không có bài nào — bấm 'Chạy test')")
            else:
                for index, item in enumerate(self._shared_articles, start=1):
                    title = item.get("title") or item.get("url") or "(không tiêu đề)"
                    lst.addItem(QListWidgetItem(f"{index}. {title}"))
            lst.blockSignals(False)

    def _selected_article(self, widget: QListWidget) -> dict | None:
        row = widget.currentRow()
        if row < 0 or row >= len(self._shared_articles):
            return None
        return self._shared_articles[row]

    def _build_test_crawl_panel(self) -> QWidget:
        """Right-hand pane in the Source tab: fetch RSS sample + preview."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        title = QLabel("Test lấy nội dung")
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        layout.addWidget(title)

        controls = QHBoxLayout()
        self.test_source_combo = QComboBox()
        for s in FEED_CATALOG:
            self.test_source_combo.addItem(s.name, userData=s.key)
        controls.addWidget(self.test_source_combo, 1)
        self.test_count_spin = QSpinBox()
        self.test_count_spin.setRange(1, 20)
        self.test_count_spin.setValue(5)
        controls.addWidget(self.test_count_spin)
        self.test_run_button = QPushButton("Chạy test")
        self.test_run_button.clicked.connect(self._run_test_crawl)
        controls.addWidget(self.test_run_button)
        layout.addLayout(controls)

        self.test_results_list = QListWidget()
        self.test_results_list.itemSelectionChanged.connect(
            self._on_source_result_selection
        )
        self._register_article_list(self.test_results_list)
        layout.addWidget(self.test_results_list, 1)

        self.test_preview_image = QLabel("Ảnh xem trước sẽ hiển thị ở đây")
        self.test_preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.test_preview_image.setMinimumHeight(140)
        self.test_preview_image.setStyleSheet(
            "QLabel { border: 1px dashed rgba(255,255,255,0.2); padding: 8px; }"
        )
        layout.addWidget(self.test_preview_image)

        self.test_preview_text = QTextEdit()
        self.test_preview_text.setReadOnly(True)
        self.test_preview_text.setPlaceholderText(
            "Tiêu đề / mô tả của bài đã chọn sẽ hiển thị ở đây."
        )
        self.test_preview_text.setMaximumHeight(140)
        layout.addWidget(self.test_preview_text)

        self._image_loader = QNetworkAccessManager(panel)
        return panel

    def _run_test_crawl(self) -> None:
        """Crawl one feed (RSS) and show the article list + preview."""
        from app_newsflow_legacy.services.feed_catalog import catalog_source

        source_key = self.test_source_combo.currentData()
        source = catalog_source(source_key) if source_key else None
        if source is None:
            QMessageBox.warning(self, "Lỗi", "Không tìm thấy nguồn.")
            return

        block = self.news_source_blocks.get(source_key)
        chosen_slugs: list[str] = []
        if block:
            chosen_slugs = [
                slug for slug, cb in block["categories"].items() if cb.isChecked()
            ]
        if chosen_slugs:
            chosen = next(
                (c for c in source.categories if c.slug == chosen_slugs[0]),
                source.categories[0] if source.categories else None,
            )
        else:
            chosen = source.categories[0] if source.categories else None
        if chosen is None:
            QMessageBox.warning(self, "Lỗi", "Nguồn này không có chuyên mục nào.")
            return

        self.test_run_button.setEnabled(False)
        self.test_run_button.setText("Đang lấy...")
        self.test_preview_text.clear()
        self.test_preview_image.setText("Đang tải...")
        self._set_shared_articles([])

        worker = _TestCrawlWorker(chosen.rss_url, self.test_count_spin.value())
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_test_crawl_finished)
        worker.failed.connect(self._on_test_crawl_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._test_crawl_thread = thread
        thread.start()

    def _on_test_crawl_finished(self, results: list[dict]) -> None:
        self._set_shared_articles(results)
        self.test_preview_image.setText(
            "Chọn một bài để xem ảnh" if results else "(không có bài nào)"
        )
        self.test_run_button.setEnabled(True)
        self.test_run_button.setText("Chạy test")

    def _on_test_crawl_failed(self, message: str) -> None:
        self.test_run_button.setEnabled(True)
        self.test_run_button.setText("Chạy test")
        self.test_preview_image.setText("Lỗi")
        QMessageBox.warning(self, "Lỗi", f"Không lấy được nội dung:\n{message}")

    def _on_source_result_selection(self) -> None:
        item = self._selected_article(self.test_results_list)
        if item is None:
            return
        title = item.get("title") or "(không tiêu đề)"
        url = item.get("url") or ""
        published = item.get("published_at") or ""
        summary = item.get("summary") or ""
        body = f"{title}\n\n{published}\n{url}"
        if summary:
            body += f"\n\n{summary}"
        self.test_preview_text.setPlainText(body)
        image_url = item.get("image_url") or ""
        if image_url:
            self._load_preview_image(image_url, self.test_preview_image, "_image_reply")
        else:
            self.test_preview_image.setPixmap(QPixmap())
            self.test_preview_image.setText("(không có ảnh)")

    def _load_preview_image(
        self,
        url: str,
        target_label: QLabel,
        reply_attr: str = "_image_reply",
    ) -> None:
        if self._image_reply is not None:
            self._image_reply.abort()
            self._image_reply.deleteLater()
            self._image_reply = None
        self.test_preview_image.setText("Đang tải ảnh...")
        request = QNetworkRequest(url)
        request.setRawHeader(b"User-Agent", b"Mozilla/5.0 NewsFlow/1.0")
        self._image_reply = self._image_loader.get(request)
        self._image_reply.finished.connect(self._on_image_ready)

    def _on_image_ready(self) -> None:
        reply = self._image_reply
        if reply is None:
            return
        self._image_reply = None
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self.test_preview_image.setText("Không tải được ảnh")
            reply.deleteLater()
            return
        data = reply.readAll()
        reply.deleteLater()
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            self.test_preview_image.setText("Ảnh không hợp lệ")
            return
        scaled = pixmap.scaledToWidth(
            max(160, self.test_preview_image.width()),
            Qt.TransformationMode.SmoothTransformation,
        )
        self.test_preview_image.setPixmap(scaled)

    def _build_script_tab(self) -> QWidget:
        """Tab 2: Script settings + sample script generation.

        AI provider/model read from the global Settings tab — this dialog
        cannot override the credentials, only how scripts are written.

        Like the other tabs, supports two modes:
        * Inherit from Content Studio (default for new settings) — pipeline
          uses the same script knobs Studio's settings panel saved (tone /
          length / temperature / language / etc., reused via shared keys).
        * Tùy chỉnh riêng cho Auto Publish.
        """
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        intro = QLabel(
            "Cấu hình kịch bản. Provider AI và API key dùng chung với Cài đặt → AI provider."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        # ---- Source toggle: ké từ Studio script hay tùy chỉnh riêng -------
        from PySide6.QtWidgets import QButtonGroup, QRadioButton

        source_group = QGroupBox("Nguồn cấu hình kịch bản")
        source_layout = QVBoxLayout(source_group)
        self.inherit_studio_script_radio = QRadioButton(
            "Dùng cài đặt Script từ Content / Video Studio"
        )
        self.custom_studio_script_radio = QRadioButton(
            "Tùy chỉnh riêng cho Auto Publish"
        )
        self._script_source_group = QButtonGroup(self)
        self._script_source_group.addButton(self.inherit_studio_script_radio, 1)
        self._script_source_group.addButton(self.custom_studio_script_radio, 0)
        self.inherit_studio_script_radio.setChecked(True)
        source_layout.addWidget(self.inherit_studio_script_radio)
        source_layout.addWidget(self.custom_studio_script_radio)

        self.studio_script_summary_label = QLabel()
        self.studio_script_summary_label.setWordWrap(True)
        self.studio_script_summary_label.setStyleSheet(
            "QLabel { background: rgba(255,255,255,0.04); padding: 8px; "
            "border: 1px solid rgba(255,255,255,0.08); border-radius: 4px; }"
        )
        source_layout.addWidget(self.studio_script_summary_label)
        self.refresh_studio_script_summary_button = QPushButton(
            "Làm mới Studio Script summary"
        )
        self.refresh_studio_script_summary_button.clicked.connect(
            self._refresh_studio_script_summary
        )
        source_layout.addWidget(self.refresh_studio_script_summary_button)
        outer.addWidget(source_group)
        self.inherit_studio_script_radio.toggled.connect(
            self._on_inherit_studio_script_toggle
        )

        splitter = QSplitter(Qt.Orientation.Horizontal)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # ---- 1. AI provider (read-only mirror of Settings) ----------------
        ai_group = QGroupBox("AI provider (lấy từ Cài đặt chung)")
        ai_form = QFormLayout()
        self.script_ai_provider_label = QLabel(self._system_ai_provider_label())
        self.script_ai_provider_label.setWordWrap(True)
        ai_form.addRow("Provider:", self.script_ai_provider_label)
        self.script_ai_model_label = QLabel(self._system_ai_model_label())
        self.script_ai_model_label.setWordWrap(True)
        ai_form.addRow("Model:", self.script_ai_model_label)
        self.script_ai_refresh_button = QPushButton("Làm mới")
        self.script_ai_refresh_button.clicked.connect(self._refresh_script_ai_labels)
        ai_form.addRow("", self.script_ai_refresh_button)
        ai_group.setLayout(ai_form)
        layout.addWidget(ai_group)

        # ---- 2. Style ------------------------------------------------------
        style_group = QGroupBox("Phong cách kịch bản")
        style_layout = QFormLayout()
        self.script_tone_combo = QComboBox()
        self.script_tone_combo.addItems([
            "Chính thống",
            "Phóng viên",
            "Bình luận viên",
            "Giải trí",
            "Hài hước",
            "Cảm xúc / Drama",
            "Educational",
        ])
        style_layout.addRow("Giọng điệu:", self.script_tone_combo)

        self.script_language_combo = QComboBox()
        self.script_language_combo.addItem("Tiếng Việt", "vi")
        self.script_language_combo.addItem("English", "en")
        self.script_language_combo.addItem("中文", "zh")
        style_layout.addRow("Ngôn ngữ:", self.script_language_combo)

        self.script_length_combo = QComboBox()
        self.script_length_combo.addItems([
            "Ngắn (30-60s)", "Trung bình (60-90s)", "Dài (90-120s)", "Tùy chỉnh"
        ])
        style_layout.addRow("Độ dài:", self.script_length_combo)

        self.script_target_seconds_spin = QSpinBox()
        self.script_target_seconds_spin.setRange(15, 600)
        self.script_target_seconds_spin.setValue(75)
        self.script_target_seconds_spin.setSuffix(" s mục tiêu")
        style_layout.addRow("Thời lượng mục tiêu:", self.script_target_seconds_spin)
        # Auto-derive from preset; user can still override when "Tùy chỉnh".
        self.script_length_combo.currentTextChanged.connect(self._sync_script_target_seconds)

        self.script_max_words_spin = QSpinBox()
        self.script_max_words_spin.setRange(20, 600)
        self.script_max_words_spin.setValue(200)
        self.script_max_words_spin.setToolTip(
            "Trần số từ AI có thể trả về (giúp giữ video dưới thời lượng)."
        )
        style_layout.addRow("Số từ tối đa:", self.script_max_words_spin)

        self.script_temperature_spin = QDoubleSpinBox()
        self.script_temperature_spin.setRange(0.0, 1.5)
        self.script_temperature_spin.setSingleStep(0.05)
        self.script_temperature_spin.setValue(0.7)
        self.script_temperature_spin.setToolTip(
            "Tính sáng tạo của AI: 0 = bám sát bài, 1 = sáng tạo nhiều."
        )
        style_layout.addRow("Temperature:", self.script_temperature_spin)

        self.script_audience_combo = QComboBox()
        self.script_audience_combo.addItems([
            "Phổ thông",
            "Gen Z (TikTok/Shorts)",
            "Doanh nghiệp",
            "Học sinh - Sinh viên",
            "Người trung niên",
        ])
        style_layout.addRow("Đối tượng:", self.script_audience_combo)
        style_group.setLayout(style_layout)
        layout.addWidget(style_group)

        # ---- 3. Section toggles -------------------------------------------
        content_group = QGroupBox("Cấu trúc")
        content_layout = QVBoxLayout()
        self.include_intro = QCheckBox("Thêm phần giới thiệu mở đầu")
        self.include_intro.setChecked(True)
        content_layout.addWidget(self.include_intro)
        self.include_hook = QCheckBox("Tạo hook (câu mở đầu hấp dẫn 2-3s đầu)")
        self.include_hook.setChecked(True)
        content_layout.addWidget(self.include_hook)
        self.include_conclusion = QCheckBox("Thêm phần kết luận / takeaway")
        self.include_conclusion.setChecked(True)
        content_layout.addWidget(self.include_conclusion)
        self.include_cta = QCheckBox("Thêm Call-to-Action ở cuối")
        self.include_cta.setChecked(True)
        content_layout.addWidget(self.include_cta)
        self.include_emoji = QCheckBox("Cho phép emoji trong tiêu đề")
        content_layout.addWidget(self.include_emoji)
        self.include_hashtags = QCheckBox("Sinh hashtag kèm kịch bản")
        self.include_hashtags.setChecked(True)
        content_layout.addWidget(self.include_hashtags)
        content_group.setLayout(content_layout)
        layout.addWidget(content_group)

        # ---- 4. Lexicon (include / exclude / banned) ----------------------
        lexicon_group = QGroupBox("Từ khóa & ràng buộc")
        lexicon_layout = QFormLayout()
        self.script_must_keywords_edit = QLineEdit()
        self.script_must_keywords_edit.setPlaceholderText(
            "Phân cách bằng dấu phẩy. Ví dụ: AI, công nghệ, NewsFlow"
        )
        lexicon_layout.addRow("Phải có:", self.script_must_keywords_edit)
        self.script_avoid_keywords_edit = QLineEdit()
        self.script_avoid_keywords_edit.setPlaceholderText(
            "Tránh nhắc tới (vd: tên đối thủ, từ nhạy cảm)"
        )
        lexicon_layout.addRow("Tránh:", self.script_avoid_keywords_edit)
        self.script_banned_words_edit = QLineEdit()
        self.script_banned_words_edit.setPlaceholderText(
            "Cấm tuyệt đối (kiểm duyệt trước khi đăng)"
        )
        lexicon_layout.addRow("Cấm:", self.script_banned_words_edit)
        lexicon_group.setLayout(lexicon_layout)
        layout.addWidget(lexicon_group)

        # ---- 5. Custom instructions ---------------------------------------
        instructions_group = QGroupBox("Hướng dẫn tùy chỉnh")
        instructions_layout = QVBoxLayout()
        self.custom_instructions = QTextEdit()
        self.custom_instructions.setPlaceholderText(
            "Nhập các hướng dẫn tùy chỉnh cho AI khi tạo kịch bản...\n"
            "Ví dụ: Luôn bắt đầu bằng câu hỏi, sử dụng ngôn ngữ đơn giản..."
        )
        self.custom_instructions.setMaximumHeight(110)
        instructions_layout.addWidget(self.custom_instructions)
        instructions_group.setLayout(instructions_layout)
        layout.addWidget(instructions_group)
        layout.addStretch(1)

        scroll.setWidget(left)
        # Reference for the inherit toggle to disable the whole edit pane.
        self._script_custom_scroll = scroll
        splitter.addWidget(scroll)
        self._script_test_pane = self._build_script_test_panel()
        splitter.addWidget(self._script_test_pane)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)

        # Apply initial inherit/custom state now that all controls exist.
        self._refresh_studio_script_summary()
        self._on_inherit_studio_script_toggle(
            self.inherit_studio_script_radio.isChecked()
        )
        return tab

    def _on_inherit_studio_script_toggle(self, inherit: bool) -> None:
        """Disable the AP script controls when inheriting from Studio."""
        scroll = getattr(self, "_script_custom_scroll", None)
        if scroll is not None:
            scroll.setEnabled(not inherit)
        pane = getattr(self, "_script_test_pane", None)
        if pane is not None:
            pane.setEnabled(not inherit)
        summary = getattr(self, "studio_script_summary_label", None)
        refresh = getattr(self, "refresh_studio_script_summary_button", None)
        if summary is not None:
            summary.setVisible(inherit)
        if refresh is not None:
            refresh.setVisible(inherit)

    def _refresh_studio_script_summary(self) -> None:
        """Reload Studio script settings into the read-only summary."""
        if not hasattr(self, "studio_script_summary_label"):
            return
        try:
            from app.services.auto_publish.studio_settings_reader import (
                load_studio_settings,
            )

            studio = load_studio_settings()
        except Exception:  # noqa: BLE001
            logger.exception("Auto Publish: failed to load Studio script settings")
            studio = {}

        if not studio:
            self.studio_script_summary_label.setText(
                "Chưa tìm thấy cài đặt Studio. Mở Studio → Settings → Script, "
                "chỉnh và bấm Save rồi quay lại đây bấm 'Làm mới'."
            )
            return

        # Surface only the script-relevant studio.* keys so the summary stays
        # focused on what this tab inherits.
        rows: list[tuple[str, str]] = [
            ("Tone", str(studio.get("studio.script.tone") or "—")),
            ("Length / target", str(studio.get("studio.script.length") or "—")),
            (
                "Temperature",
                str(studio.get("studio.script.temperature") or "—"),
            ),
            (
                "Voice emotion",
                f"{studio.get('studio.script.voice_emotion_profile', '—')}"
                f" (ai={studio.get('studio.script.voice_emotion_ai', True)})",
            ),
            ("Prompt", str(studio.get("studio.script.prompt") or "(trống)")[:160]),
        ]
        body = "<br>".join(f"<b>{label}:</b> {value}" for label, value in rows)
        self.studio_script_summary_label.setText(
            "Pipeline sẽ dùng cài đặt script Studio sau:<br>" + body
        )

    # ----- helpers shared by Script tab -------------------------------------

    def _system_ai_provider_label(self) -> str:
        try:
            cfg = AppConfig.load()
            return f"{cfg.ai_provider}"
        except Exception:
            return "(không xác định)"

    def _system_ai_model_label(self) -> str:
        try:
            cfg = AppConfig.load()
            provider = (cfg.ai_provider or "local").strip().lower()
            if provider == "ai_9router":
                return cfg.ninerouter_model or "(mặc định)"
            if provider == "openai":
                return "OpenAI mặc định"
            if provider == "gemini":
                return "Gemini mặc định"
            if provider == "custom":
                return f"{cfg.custom_ai_endpoint or '(thiếu endpoint)'}"
            return "Local Mock"
        except Exception:
            return "(không xác định)"

    def _refresh_script_ai_labels(self) -> None:
        if hasattr(self, "script_ai_provider_label"):
            self.script_ai_provider_label.setText(self._system_ai_provider_label())
        if hasattr(self, "script_ai_model_label"):
            self.script_ai_model_label.setText(self._system_ai_model_label())

    def _sync_script_target_seconds(self, length_text: str) -> None:
        """Map preset length labels to target seconds; do nothing on 'Tùy chỉnh'."""
        if not hasattr(self, "script_target_seconds_spin"):
            return
        text = (length_text or "").lower()
        if "30-60" in text:
            self.script_target_seconds_spin.setValue(45)
        elif "60-90" in text:
            self.script_target_seconds_spin.setValue(75)
        elif "90-120" in text:
            self.script_target_seconds_spin.setValue(105)
        # "Tùy chỉnh" — leave the user value alone.

    def _build_script_test_panel(self) -> QWidget:
        """Right pane in Script tab: shows fetched articles + test script output."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        title = QLabel("Test tạo kịch bản từ bài đã lấy")
        f = title.font(); f.setBold(True); title.setFont(f)
        layout.addWidget(title)

        self.script_results_list = QListWidget()
        self.script_results_list.setMaximumHeight(160)
        self._register_article_list(self.script_results_list)
        self.script_results_list.itemSelectionChanged.connect(
            self._on_script_article_selection
        )
        layout.addWidget(self.script_results_list)

        self.script_article_summary = QTextEdit()
        self.script_article_summary.setReadOnly(True)
        self.script_article_summary.setPlaceholderText(
            "Chọn một bài để xem tiêu đề + tóm tắt sẽ làm input cho AI."
        )
        self.script_article_summary.setMaximumHeight(110)
        layout.addWidget(self.script_article_summary)

        self.test_script_button = QPushButton("Tạo kịch bản thử")
        self.test_script_button.clicked.connect(self._run_test_script)
        layout.addWidget(self.test_script_button)

        self.script_output_text = QTextEdit()
        self.script_output_text.setReadOnly(True)
        self.script_output_text.setPlaceholderText(
            "Kịch bản thử sẽ hiển thị ở đây sau khi bấm 'Tạo kịch bản thử'."
        )
        layout.addWidget(self.script_output_text, 1)

        # Initialize the list with current shared state.
        self._set_shared_articles(self._shared_articles)
        return panel

    def _on_script_article_selection(self) -> None:
        item = self._selected_article(self.script_results_list)
        if item is None:
            self.script_article_summary.clear()
            return
        title = item.get("title") or "(không tiêu đề)"
        summary = item.get("summary") or "(không có tóm tắt)"
        self.script_article_summary.setPlainText(f"{title}\n\n{summary}")

    def _run_test_script(self) -> None:
        """Generate a sample script from the selected article using the local AI."""
        item = self._selected_article(self.script_results_list)
        if item is None:
            QMessageBox.information(
                self, "Thông tin",
                "Hãy chọn một bài (và chạy test ở tab Nguồn tin nếu chưa có)."
            )
            return
        if self._test_script_thread is not None:
            QMessageBox.information(self, "Thông tin", "Đang tạo, vui lòng đợi.")
            return

        self.test_script_button.setEnabled(False)
        self.test_script_button.setText("Đang tạo...")
        self.script_output_text.setPlainText("Đang gọi AI...")

        worker = _TestScriptWorker(
            article=item,
            tone=self.script_tone_combo.currentText(),
            length=self.script_length_combo.currentText(),
            target_seconds=int(self.script_target_seconds_spin.value()),
            max_words=int(self.script_max_words_spin.value()),
            temperature=float(self.script_temperature_spin.value()),
            language=str(self.script_language_combo.currentData() or "vi"),
            audience=self.script_audience_combo.currentText(),
            include_intro=self.include_intro.isChecked(),
            include_hook=self.include_hook.isChecked(),
            include_conclusion=self.include_conclusion.isChecked(),
            include_cta=self.include_cta.isChecked(),
            include_emoji=self.include_emoji.isChecked(),
            include_hashtags=self.include_hashtags.isChecked(),
            must_keywords=self.script_must_keywords_edit.text(),
            avoid_keywords=self.script_avoid_keywords_edit.text(),
            banned_words=self.script_banned_words_edit.text(),
            extra=self.custom_instructions.toPlainText(),
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_test_script_finished)
        worker.failed.connect(self._on_test_script_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_script_thread)
        self._test_script_thread = thread
        thread.start()

    def _on_test_script_finished(self, payload: dict) -> None:
        title = payload.get("title", "")
        hook = payload.get("hook", "")
        body = payload.get("script", "")
        out = ""
        if title:
            out += f"TIÊU ĐỀ: {title}\n\n"
        if hook:
            out += f"HOOK: {hook}\n\n"
        out += body or "(AI không trả về kịch bản)"
        self.script_output_text.setPlainText(out.strip())
        self.test_script_button.setEnabled(True)
        self.test_script_button.setText("Tạo kịch bản thử")

    def _on_test_script_failed(self, message: str) -> None:
        self.script_output_text.setPlainText(f"Lỗi: {message}")
        self.test_script_button.setEnabled(True)
        self.test_script_button.setText("Tạo kịch bản thử")

    def _clear_script_thread(self) -> None:
        self._test_script_thread = None

    def _build_video_tab(self) -> QWidget:
        """Tab 3: Video settings + preview content/image from a fetched article.

        The tab supports two modes via the source toggle at the top:

        * **Inherit from Video Studio** (default for new settings) — render uses
          the same configuration the user already tuned in Video Studio. The
          per-Auto-Publish controls are disabled and a read-only summary of the
          inherited values shows what will be used.
        * **Custom for Auto Publish** — every control on this tab is editable
          and the saved values drive the render directly.
        """
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        intro = QLabel(
            "Cấu hình video chi tiết (định dạng, codec, hiệu ứng ảnh, phụ đề, "
            "intro/outro, watermark, âm thanh, template). FFmpeg và TTS provider "
            "lấy từ Cài đặt chung."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        # ---- Source toggle: ké từ Studio hay tùy chỉnh riêng ----------------
        source_group = QGroupBox("Nguồn cấu hình render")
        source_layout = QVBoxLayout(source_group)
        from PySide6.QtWidgets import QButtonGroup, QRadioButton

        self.inherit_studio_radio = QRadioButton(
            "Dùng cài đặt từ Video Studio (khuyến nghị — chung 1 chỗ tinh chỉnh)"
        )
        self.custom_video_radio = QRadioButton(
            "Tùy chỉnh riêng cho Auto Publish"
        )
        self._video_source_group = QButtonGroup(self)
        self._video_source_group.addButton(self.inherit_studio_radio, 1)
        self._video_source_group.addButton(self.custom_video_radio, 0)
        self.inherit_studio_radio.setChecked(True)
        source_layout.addWidget(self.inherit_studio_radio)
        source_layout.addWidget(self.custom_video_radio)

        # Read-only Studio summary, visible when inherit is on.
        self.studio_summary_label = QLabel()
        self.studio_summary_label.setWordWrap(True)
        self.studio_summary_label.setStyleSheet(
            "QLabel { background: rgba(255,255,255,0.04); padding: 8px; "
            "border: 1px solid rgba(255,255,255,0.08); border-radius: 4px; }"
        )
        source_layout.addWidget(self.studio_summary_label)
        self.refresh_studio_summary_button = QPushButton("Làm mới Studio summary")
        self.refresh_studio_summary_button.clicked.connect(self._refresh_studio_summary)
        source_layout.addWidget(self.refresh_studio_summary_button)

        outer.addWidget(source_group)

        self.inherit_studio_radio.toggled.connect(self._on_inherit_toggle)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Scroll the whole left column — there are a lot of controls.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # ---- 1. Format -----------------------------------------------------
        format_group = QGroupBox("Định dạng video")
        format_layout = QFormLayout()
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems([
            "720x1280 (Vertical HD)",
            "1080x1920 (TikTok/Shorts)",
            "1280x720 (HD)",
            "1920x1080 (Full HD)",
            "Tùy chỉnh",
        ])
        format_layout.addRow("Độ phân giải:", self.resolution_combo)
        custom_res_row = QHBoxLayout()
        self.resolution_width_spin = QSpinBox()
        self.resolution_width_spin.setRange(120, 7680)
        self.resolution_width_spin.setValue(720)
        self.resolution_width_spin.setSuffix(" px")
        self.resolution_height_spin = QSpinBox()
        self.resolution_height_spin.setRange(120, 7680)
        self.resolution_height_spin.setValue(1280)
        self.resolution_height_spin.setSuffix(" px")
        custom_res_row.addWidget(self.resolution_width_spin)
        custom_res_row.addWidget(QLabel("×"))
        custom_res_row.addWidget(self.resolution_height_spin)
        format_layout.addRow("Kích thước tùy chỉnh:", custom_res_row)
        # Auto-enable the spin row only when "Tùy chỉnh" is picked.
        self.resolution_combo.currentTextChanged.connect(
            lambda txt: (
                self.resolution_width_spin.setEnabled(txt == "Tùy chỉnh"),
                self.resolution_height_spin.setEnabled(txt == "Tùy chỉnh"),
            )
        )
        self.resolution_width_spin.setEnabled(False)
        self.resolution_height_spin.setEnabled(False)

        self.fps_spin = QSpinBox()
        self.fps_spin.setRange(15, 120)
        self.fps_spin.setValue(30)
        self.fps_spin.setSuffix(" fps")
        format_layout.addRow("Frame rate:", self.fps_spin)
        # Backwards-compat shim: legacy code reads ``fps_combo.currentText()``.
        self.fps_combo = QComboBox()
        self.fps_combo.addItems(["24 fps", "30 fps", "60 fps"])
        self.fps_combo.setVisible(False)

        self.container_combo = QComboBox()
        self.container_combo.addItems(["mp4", "mov", "mkv"])
        format_layout.addRow("Container:", self.container_combo)

        self.codec_combo = QComboBox()
        self.codec_combo.addItems(["libx264 (H.264)", "libx265 (H.265)", "h264_nvenc (NVENC)"])
        format_layout.addRow("Codec:", self.codec_combo)

        self.crf_spin = QSpinBox()
        self.crf_spin.setRange(0, 51)
        self.crf_spin.setValue(23)
        self.crf_spin.setToolTip("Constant Rate Factor: thấp = chất lượng cao hơn (file lớn hơn).")
        format_layout.addRow("CRF / chất lượng:", self.crf_spin)

        self.preset_combo = QComboBox()
        self.preset_combo.addItems([
            "ultrafast", "superfast", "veryfast", "faster", "fast",
            "medium", "slow", "slower", "veryslow",
        ])
        self.preset_combo.setCurrentText("medium")
        format_layout.addRow("Preset tốc độ encode:", self.preset_combo)

        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(0, 50000)
        self.bitrate_spin.setValue(0)
        self.bitrate_spin.setSpecialValueText("Tự động (theo CRF)")
        self.bitrate_spin.setSuffix(" kbps")
        format_layout.addRow("Bitrate đích:", self.bitrate_spin)

        format_group.setLayout(format_layout)
        layout.addWidget(format_group)

        # ---- 2. Image source + effects ------------------------------------
        visual_group = QGroupBox("Hình ảnh & hiệu ứng")
        visual_layout = QFormLayout()
        self.use_images = QCheckBox("Sử dụng hình ảnh từ bài báo")
        self.use_images.setChecked(True)
        visual_layout.addRow(self.use_images)
        self.use_stock_images = QCheckBox("Tự tìm thêm ảnh web liên quan khi thiếu ảnh bài báo")
        self.use_stock_images.setChecked(True)
        visual_layout.addRow(self.use_stock_images)
        self.use_ai_images = QCheckBox("Tạo ảnh bằng AI khi thiếu")
        visual_layout.addRow(self.use_ai_images)

        self.target_visual_count_spin = QSpinBox()
        self.target_visual_count_spin.setRange(1, 30)
        self.target_visual_count_spin.setValue(10)
        visual_layout.addRow("Số ảnh/visual mục tiêu:", self.target_visual_count_spin)

        self.max_web_images_spin = QSpinBox()
        self.max_web_images_spin.setRange(0, 20)
        self.max_web_images_spin.setValue(8)
        self.max_web_images_spin.setToolTip(
            "Số ảnh web tối đa được tải thêm khi ảnh trong bài chưa đủ. "
            "Ảnh không khớp tiêu đề/nội dung sẽ bị bỏ."
        )
        visual_layout.addRow("Tối đa ảnh web lấy thêm:", self.max_web_images_spin)

        self.image_fit_combo = QComboBox()
        self.image_fit_combo.addItems(["cover (cắt vừa khung)", "contain (giữ tỉ lệ + nền mờ)", "stretch (kéo giãn)"])
        visual_layout.addRow("Cách lấp khung:", self.image_fit_combo)

        self.transition_combo = QComboBox()
        self.transition_combo.addItems(["none", "fade", "fadeblack", "slideleft", "slideright", "wipeleft", "circleopen"])
        self.transition_combo.setCurrentText("fade")
        visual_layout.addRow("Transition:", self.transition_combo)

        self.transition_duration_spin = QDoubleSpinBox()
        self.transition_duration_spin.setRange(0.0, 3.0)
        self.transition_duration_spin.setSingleStep(0.1)
        self.transition_duration_spin.setValue(0.5)
        self.transition_duration_spin.setSuffix(" s")
        visual_layout.addRow("Thời lượng transition:", self.transition_duration_spin)

        self.ken_burns_check = QCheckBox("Bật Ken Burns (zoom/pan ảnh tĩnh)")
        self.ken_burns_check.setChecked(True)
        visual_layout.addRow(self.ken_burns_check)

        self.image_per_segment_spin = QDoubleSpinBox()
        self.image_per_segment_spin.setRange(1.0, 30.0)
        self.image_per_segment_spin.setSingleStep(0.5)
        self.image_per_segment_spin.setValue(4.0)
        self.image_per_segment_spin.setSuffix(" s/ảnh")
        visual_layout.addRow("Hiển thị mỗi ảnh:", self.image_per_segment_spin)

        visual_group.setLayout(visual_layout)
        layout.addWidget(visual_group)

        # ---- 3. Subtitles --------------------------------------------------
        subtitle_group = QGroupBox("Phụ đề")
        subtitle_layout = QFormLayout()
        self.subtitle_enabled = QCheckBox("Hiển thị phụ đề trên video")
        self.subtitle_enabled.setChecked(True)
        subtitle_layout.addRow(self.subtitle_enabled)

        self.subtitle_font_edit = QLineEdit("Arial")
        subtitle_layout.addRow("Font:", self.subtitle_font_edit)

        self.subtitle_size_spin = QSpinBox()
        self.subtitle_size_spin.setRange(12, 200)
        self.subtitle_size_spin.setValue(56)
        self.subtitle_size_spin.setSuffix(" px")
        subtitle_layout.addRow("Cỡ chữ:", self.subtitle_size_spin)

        self.subtitle_color_edit = QLineEdit("#FFFFFF")
        subtitle_layout.addRow("Màu chữ (#hex):", self.subtitle_color_edit)
        self.subtitle_outline_color_edit = QLineEdit("#000000")
        subtitle_layout.addRow("Màu viền:", self.subtitle_outline_color_edit)
        self.subtitle_outline_spin = QSpinBox()
        self.subtitle_outline_spin.setRange(0, 12)
        self.subtitle_outline_spin.setValue(3)
        self.subtitle_outline_spin.setSuffix(" px")
        subtitle_layout.addRow("Độ dày viền:", self.subtitle_outline_spin)

        self.subtitle_position_combo = QComboBox()
        self.subtitle_position_combo.addItems(["top", "middle", "bottom"])
        self.subtitle_position_combo.setCurrentText("bottom")
        subtitle_layout.addRow("Vị trí:", self.subtitle_position_combo)

        self.subtitle_margin_spin = QSpinBox()
        self.subtitle_margin_spin.setRange(0, 600)
        self.subtitle_margin_spin.setValue(120)
        self.subtitle_margin_spin.setSuffix(" px")
        subtitle_layout.addRow("Lề (cách mép):", self.subtitle_margin_spin)

        self.subtitle_max_chars_spin = QSpinBox()
        self.subtitle_max_chars_spin.setRange(10, 120)
        self.subtitle_max_chars_spin.setValue(40)
        subtitle_layout.addRow("Ký tự / dòng:", self.subtitle_max_chars_spin)

        subtitle_group.setLayout(subtitle_layout)
        layout.addWidget(subtitle_group)

        # ---- 4. Intro / Outro ---------------------------------------------
        intro_group = QGroupBox("Intro / Outro")
        intro_layout = QFormLayout()
        intro_row, self.intro_path_edit, self.intro_browse_button = self._make_file_row(
            "Chọn intro (mp4)", "Video (*.mp4 *.mov *.mkv)"
        )
        intro_layout.addRow("Intro:", intro_row)
        self.intro_duration_spin = QDoubleSpinBox()
        self.intro_duration_spin.setRange(0.0, 30.0)
        self.intro_duration_spin.setSingleStep(0.5)
        self.intro_duration_spin.setValue(0.0)
        self.intro_duration_spin.setSuffix(" s (0 = giữ nguyên)")
        intro_layout.addRow("Cắt intro tới:", self.intro_duration_spin)

        outro_row, self.outro_path_edit, self.outro_browse_button = self._make_file_row(
            "Chọn outro (mp4)", "Video (*.mp4 *.mov *.mkv)"
        )
        intro_layout.addRow("Outro:", outro_row)
        self.outro_duration_spin = QDoubleSpinBox()
        self.outro_duration_spin.setRange(0.0, 30.0)
        self.outro_duration_spin.setSingleStep(0.5)
        self.outro_duration_spin.setValue(0.0)
        self.outro_duration_spin.setSuffix(" s (0 = giữ nguyên)")
        intro_layout.addRow("Cắt outro tới:", self.outro_duration_spin)
        intro_group.setLayout(intro_layout)
        layout.addWidget(intro_group)

        # ---- 5. Watermark / branding --------------------------------------
        watermark_group = QGroupBox("Watermark / Logo")
        watermark_layout = QFormLayout()
        self.watermark_enabled = QCheckBox("Bật watermark")
        watermark_layout.addRow(self.watermark_enabled)
        wm_row, self.watermark_path_edit, self.watermark_browse_button = self._make_file_row(
            "Chọn ảnh logo (png/jpg)", "Ảnh (*.png *.jpg *.jpeg)"
        )
        watermark_layout.addRow("File logo:", wm_row)
        self.watermark_position_combo = QComboBox()
        self.watermark_position_combo.addItems([
            "top-left", "top-right", "bottom-left", "bottom-right", "center",
        ])
        self.watermark_position_combo.setCurrentText("top-right")
        watermark_layout.addRow("Vị trí:", self.watermark_position_combo)
        self.watermark_scale_spin = QDoubleSpinBox()
        self.watermark_scale_spin.setRange(1.0, 60.0)
        self.watermark_scale_spin.setSingleStep(0.5)
        self.watermark_scale_spin.setValue(10.0)
        self.watermark_scale_spin.setSuffix(" % bề rộng video")
        watermark_layout.addRow("Kích thước:", self.watermark_scale_spin)
        self.watermark_opacity_spin = QDoubleSpinBox()
        self.watermark_opacity_spin.setRange(0.05, 1.0)
        self.watermark_opacity_spin.setSingleStep(0.05)
        self.watermark_opacity_spin.setValue(0.85)
        watermark_layout.addRow("Độ mờ (alpha):", self.watermark_opacity_spin)
        watermark_group.setLayout(watermark_layout)
        layout.addWidget(watermark_group)

        # ---- 6. Audio mix --------------------------------------------------
        audio_group = QGroupBox("Âm thanh")
        audio_layout = QFormLayout()

        tts_hint = QLabel(
            f"TTS provider lấy từ Cài đặt chung: <b>{self._system_tts_provider()}</b>"
        )
        tts_hint.setWordWrap(True)
        tts_hint.setStyleSheet("color: #6b7280; font-style: italic;")
        audio_layout.addRow(tts_hint)

        self.voice_combo = QComboBox()
        for label, value in self._available_voices():
            self.voice_combo.addItem(label, value)
        audio_layout.addRow("Giọng đọc:", self.voice_combo)

        self.voice_speed_spin = QSpinBox()
        self.voice_speed_spin.setRange(50, 200)
        self.voice_speed_spin.setValue(100)
        self.voice_speed_spin.setSuffix(" %")
        audio_layout.addRow("Tốc độ đọc:", self.voice_speed_spin)

        self.voice_pitch_spin = QSpinBox()
        self.voice_pitch_spin.setRange(-12, 12)
        self.voice_pitch_spin.setValue(0)
        self.voice_pitch_spin.setSuffix(" semitones")
        audio_layout.addRow("Pitch:", self.voice_pitch_spin)

        self.sentence_pause_spin = QDoubleSpinBox()
        self.sentence_pause_spin.setRange(0.0, 3.0)
        self.sentence_pause_spin.setSingleStep(0.05)
        self.sentence_pause_spin.setValue(0.35)
        self.sentence_pause_spin.setSuffix(" s")
        audio_layout.addRow("Dừng giữa câu:", self.sentence_pause_spin)

        self.voice_volume_spin = QDoubleSpinBox()
        self.voice_volume_spin.setRange(0.0, 2.0)
        self.voice_volume_spin.setSingleStep(0.05)
        self.voice_volume_spin.setValue(1.0)
        audio_layout.addRow("Volume giọng đọc:", self.voice_volume_spin)

        self.use_background_music = QCheckBox("Bật nhạc nền")
        self.use_background_music.setChecked(True)
        audio_layout.addRow(self.use_background_music)
        bgm_row, self.bgm_path_edit, self.bgm_browse_button = self._make_file_row(
            "Chọn nhạc nền (mp3/wav) hoặc thư mục",
            "Audio (*.mp3 *.wav *.m4a *.aac)",
            allow_directory=True,
        )
        audio_layout.addRow("Nhạc nền:", bgm_row)

        self.bgm_volume_spin = QDoubleSpinBox()
        self.bgm_volume_spin.setRange(0.0, 1.0)
        self.bgm_volume_spin.setSingleStep(0.05)
        self.bgm_volume_spin.setValue(0.18)
        audio_layout.addRow("Volume nhạc nền:", self.bgm_volume_spin)

        self.bgm_fade_spin = QDoubleSpinBox()
        self.bgm_fade_spin.setRange(0.0, 5.0)
        self.bgm_fade_spin.setSingleStep(0.1)
        self.bgm_fade_spin.setValue(1.0)
        self.bgm_fade_spin.setSuffix(" s")
        audio_layout.addRow("Fade in/out nhạc nền:", self.bgm_fade_spin)

        self.duck_music_check = QCheckBox("Tự động giảm nhạc nền khi có giọng đọc (sidechain)")
        self.duck_music_check.setChecked(True)
        audio_layout.addRow(self.duck_music_check)

        audio_group.setLayout(audio_layout)
        layout.addWidget(audio_group)

        # ---- 7. Template ---------------------------------------------------
        template_group = QGroupBox("Template")
        template_layout = QFormLayout()
        self.template_combo = QComboBox()
        for label, value in self._available_templates():
            self.template_combo.addItem(label, value)
        template_layout.addRow("Template:", self.template_combo)
        template_group.setLayout(template_layout)
        layout.addWidget(template_group)

        layout.addStretch(1)

        scroll.setWidget(left)
        # Keep references so the inherit toggle can disable the whole edit
        # surface in one go (controls + preview/render pane).
        self._video_custom_scroll = scroll
        splitter.addWidget(scroll)
        self._video_preview_pane = self._build_video_preview_panel()
        splitter.addWidget(self._video_preview_pane)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)

        # Apply the initial inherit/custom state now that all controls exist.
        self._refresh_studio_summary()
        self._on_inherit_toggle(self.inherit_studio_radio.isChecked())
        return tab

    def _on_inherit_toggle(self, inherit: bool) -> None:
        """Enable/disable the whole video edit surface based on inherit mode.

        When inherit is on we still let the user see what's there but keep the
        controls disabled so changes can't sneak in. When custom is on the
        whole pane is editable and the studio summary stays as a reference.
        """
        scroll = getattr(self, "_video_custom_scroll", None)
        if scroll is not None:
            scroll.setEnabled(not inherit)
        preview = getattr(self, "_video_preview_pane", None)
        if preview is not None:
            preview.setEnabled(not inherit)
        summary = getattr(self, "studio_summary_label", None)
        refresh = getattr(self, "refresh_studio_summary_button", None)
        if summary is not None:
            summary.setVisible(inherit)
        if refresh is not None:
            refresh.setVisible(inherit)

    def _refresh_studio_summary(self) -> None:
        """Reload Video Studio settings into the read-only summary."""
        if not hasattr(self, "studio_summary_label"):
            return
        try:
            from app.services.auto_publish.studio_settings_reader import (
                load_studio_settings,
                studio_summary_lines,
            )

            studio = load_studio_settings()
        except Exception:  # noqa: BLE001
            logger.exception("Auto Publish: failed to load Studio settings")
            studio = {}

        if not studio:
            self.studio_summary_label.setText(
                "Chưa tìm thấy cài đặt Video Studio. Mở Studio, chỉnh và bấm "
                "'Save settings' rồi quay lại đây bấm 'Làm mới'."
            )
            return

        lines = studio_summary_lines(studio)
        body = "\n".join(f"<b>{label}:</b> {value}" for label, value in lines)
        self.studio_summary_label.setText(
            "Render sẽ chạy với cài đặt Studio sau:<br>" + body.replace("\n", "<br>")
        )

    # ----- helpers shared by Video tab --------------------------------------

    def _make_file_row(
        self, dialog_title: str, name_filter: str, *, allow_directory: bool = False
    ) -> tuple[QHBoxLayout, QLineEdit, QPushButton]:
        """Return a (layout, path_edit, browse_button) triple wired to a file dialog."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit()
        edit.setPlaceholderText("(không sử dụng)")
        button = QPushButton("Chọn…")

        def _browse() -> None:
            if allow_directory:
                # Two-step: ask file first, fall back to directory if user cancels.
                path, _ = QFileDialog.getOpenFileName(self, dialog_title, "", name_filter)
                if not path:
                    path = QFileDialog.getExistingDirectory(self, dialog_title)
            else:
                path, _ = QFileDialog.getOpenFileName(self, dialog_title, "", name_filter)
            if path:
                edit.setText(path)

        button.clicked.connect(_browse)
        row.addWidget(edit, 1)
        row.addWidget(button)
        return row, edit, button

    def _system_tts_provider(self) -> str:
        try:
            return AppConfig.load().tts_provider
        except Exception:
            return "(không xác định)"

    def _build_video_preview_panel(self) -> QWidget:
        """Right pane in Video tab: shared article list + real article image preview."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        title = QLabel("Xem trước nội dung & hình ảnh")
        f = title.font(); f.setBold(True); title.setFont(f)
        layout.addWidget(title)

        self.video_results_list = QListWidget()
        self.video_results_list.setMaximumHeight(140)
        self._register_article_list(self.video_results_list)
        self.video_results_list.itemSelectionChanged.connect(
            self._on_video_article_selection
        )
        layout.addWidget(self.video_results_list)

        self.video_preview_image = QLabel("Ảnh từ bài sẽ hiển thị ở đây")
        self.video_preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_preview_image.setMinimumHeight(200)
        self.video_preview_image.setStyleSheet(
            "QLabel { border: 1px dashed rgba(255,255,255,0.2); padding: 8px; }"
        )
        layout.addWidget(self.video_preview_image, 1)

        self.video_preview_text = QTextEdit()
        self.video_preview_text.setReadOnly(True)
        self.video_preview_text.setPlaceholderText(
            "Tiêu đề + tóm tắt của bài đã chọn sẽ hiển thị ở đây."
        )
        self.video_preview_text.setMaximumHeight(140)
        layout.addWidget(self.video_preview_text)

        render_row = QHBoxLayout()
        self.test_render_button = QPushButton("Render thử 5s")
        self.test_render_button.setToolTip(
            "Tạo MP4 5 giây từ ảnh + tiêu đề bài đã chọn, "
            "dùng đúng độ phân giải / template hiện tại."
        )
        self.test_render_button.clicked.connect(self._run_test_render)
        render_row.addWidget(self.test_render_button)
        self.test_render_status = QLabel("")
        self.test_render_status.setWordWrap(True)
        render_row.addWidget(self.test_render_status, 1)
        self.test_render_open_button = QPushButton("Mở video")
        self.test_render_open_button.setEnabled(False)
        self.test_render_open_button.clicked.connect(self._open_test_render_output)
        render_row.addWidget(self.test_render_open_button)
        layout.addLayout(render_row)

        self._test_render_thread: QThread | None = None
        self._test_render_output: Path | None = None
        self._test_render_image_reply: QNetworkReply | None = None
        self._video_image_loader = QNetworkAccessManager(panel)
        # Initialise list widget to current shared state so it never starts blank.
        self._set_shared_articles(self._shared_articles)
        return panel

    def _on_video_article_selection(self) -> None:
        item = self._selected_article(self.video_results_list)
        if item is None:
            return
        title = item.get("title") or "(không tiêu đề)"
        url = item.get("url") or ""
        published = item.get("published_at") or ""
        summary = item.get("summary") or ""
        body = f"{title}\n\n{published}\n{url}"
        if summary:
            body += f"\n\n{summary}"
        self.video_preview_text.setPlainText(body)
        image_url = item.get("image_url") or ""
        if image_url:
            self._load_video_preview_image(image_url)
        else:
            self.video_preview_image.setPixmap(QPixmap())
            self.video_preview_image.setText("(không có ảnh)")

    def _load_video_preview_image(self, url: str) -> None:
        if self._video_image_reply is not None:
            self._video_image_reply.abort()
            self._video_image_reply.deleteLater()
            self._video_image_reply = None
        self.video_preview_image.setText("Đang tải ảnh...")
        request = QNetworkRequest(url)
        request.setRawHeader(b"User-Agent", b"Mozilla/5.0 NewsFlow/1.0")
        self._video_image_reply = self._video_image_loader.get(request)
        self._video_image_reply.finished.connect(self._on_video_image_ready)

    def _on_video_image_ready(self) -> None:
        reply = self._video_image_reply
        if reply is None:
            return
        self._video_image_reply = None
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self.video_preview_image.setText("Không tải được ảnh")
            reply.deleteLater()
            return
        data = reply.readAll()
        reply.deleteLater()
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            self.video_preview_image.setText("Ảnh không hợp lệ")
            return
        scaled = pixmap.scaledToWidth(
            max(220, self.video_preview_image.width()),
            Qt.TransformationMode.SmoothTransformation,
        )
        self.video_preview_image.setPixmap(scaled)

    def _run_test_render(self) -> None:
        """Render a 5-second sample MP4 from the selected article + current video settings."""
        item = self._selected_article(self.video_results_list)
        if item is None:
            QMessageBox.information(
                self,
                "Thông tin",
                "Hãy chọn một bài (chạy test ở tab Nguồn tin nếu chưa có).",
            )
            return
        if self._test_render_thread is not None:
            QMessageBox.information(self, "Thông tin", "Đang render, vui lòng đợi.")
            return

        # Resolve resolution from current combo (e.g. "1080x1920 (TikTok/Shorts)").
        res_text = self.resolution_combo.currentText()
        try:
            dim = res_text.split(" ")[0]
            width_s, height_s = dim.split("x")
            width, height = int(width_s), int(height_s)
        except Exception:
            width, height = 720, 1280

        self.test_render_button.setEnabled(False)
        self.test_render_button.setText("Đang render...")
        self.test_render_status.setText("Đang chuẩn bị...")
        self.test_render_open_button.setEnabled(False)
        self._test_render_output = None

        worker = _TestRenderWorker(
            article=item,
            width=width,
            height=height,
            duration=5,
            template=str(self.template_combo.currentData() or self.template_combo.currentText()),
            voice=str(self.voice_combo.currentData() or self.voice_combo.currentText()),
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_test_render_progress)
        worker.finished.connect(self._on_test_render_finished)
        worker.failed.connect(self._on_test_render_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_render_thread)
        self._test_render_thread = thread
        thread.start()

    def _on_test_render_progress(self, message: str) -> None:
        self.test_render_status.setText(message)

    def _on_test_render_finished(self, output_path: str) -> None:
        path = Path(output_path)
        self._test_render_output = path
        self.test_render_status.setText(f"Xong: {path.name}")
        self.test_render_open_button.setEnabled(path.exists())
        self.test_render_button.setEnabled(True)
        self.test_render_button.setText("Render thử 5s")

    def _on_test_render_failed(self, message: str) -> None:
        self.test_render_status.setText(f"Lỗi: {message}")
        self.test_render_button.setEnabled(True)
        self.test_render_button.setText("Render thử 5s")
        QMessageBox.warning(self, "Lỗi render", message)

    def _clear_render_thread(self) -> None:
        self._test_render_thread = None

    def _open_test_render_output(self) -> None:
        path = self._test_render_output
        if path is None or not path.exists():
            QMessageBox.information(self, "Thông tin", "Chưa có file để mở.")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi", f"Không mở được file:\n{exc}")

    def _build_schedule_tab(self) -> QWidget:
        """Tab 4: Schedule and account settings.

        Heavy content lives behind a QScrollArea so the dialog's bottom
        button row (Save / Cancel) stays visible on shorter screens.
        """
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_host = QWidget()
        layout = QVBoxLayout(scroll_host)
        scroll.setWidget(scroll_host)
        outer.addWidget(scroll)

        self._account_checkboxes: dict[str, dict[str, QCheckBox]] = {
            "youtube": {},
            "facebook-reels": {},
            "tiktok": {},
        }
        self._account_section_layouts: dict[str, QVBoxLayout] = {}
        self._account_group_filters: dict[str, QComboBox] = {}
        self._account_records: dict[str, list] = {
            "youtube": [],
            "facebook-reels": [],
            "tiktok": [],
        }
        self._account_profiles: dict[str, dict[str, Any]] = {}

        # Account selection — populated from AccountManager (live data).
        account_group = QGroupBox("Tài khoản đăng bài")
        account_outer = QVBoxLayout()

        toolbar = QHBoxLayout()
        self._account_reload_button = QPushButton("Tải lại tài khoản")
        self._account_reload_button.clicked.connect(self._reload_real_accounts)
        toolbar.addWidget(self._account_reload_button)
        toolbar.addStretch(1)
        self._account_summary_label = QLabel("Đang tải tài khoản…")
        toolbar.addWidget(self._account_summary_label)
        account_outer.addLayout(toolbar)

        platforms_host = QWidget()
        columns = QHBoxLayout(platforms_host)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(8)

        for platform_key, platform_label in (
            ("youtube", "YouTube"),
            ("facebook-reels", "Facebook"),
            ("tiktok", "TikTok"),
        ):
            section = QGroupBox(platform_label)
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(8, 6, 8, 6)
            section_layout.setSpacing(4)

            filter_row = QHBoxLayout()
            filter_row.addWidget(QLabel("Nhóm:"))
            group_combo = QComboBox()
            group_combo.addItem("Tất cả nhóm", "")
            group_combo.currentIndexChanged.connect(
                lambda _idx, key=platform_key: self._refilter_platform_accounts(key)
            )
            filter_row.addWidget(group_combo, 1)
            select_all = QPushButton("Chọn tất cả")
            select_all.clicked.connect(
                lambda _checked=False, key=platform_key: self._toggle_all_accounts(key, True)
            )
            clear = QPushButton("Bỏ chọn")
            clear.clicked.connect(
                lambda _checked=False, key=platform_key: self._toggle_all_accounts(key, False)
            )
            filter_row.addWidget(select_all)
            filter_row.addWidget(clear)
            section_layout.addLayout(filter_row)

            list_scroll = QScrollArea()
            list_scroll.setWidgetResizable(True)
            list_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            list_host = QWidget()
            list_holder = QVBoxLayout(list_host)
            list_holder.setContentsMargins(0, 0, 0, 0)
            list_holder.setSpacing(2)
            list_scroll.setWidget(list_host)
            section_layout.addWidget(list_scroll, 1)

            self._account_group_filters[platform_key] = group_combo
            self._account_section_layouts[platform_key] = list_holder
            columns.addWidget(section, 1)

        account_outer.addWidget(platforms_host, 1)

        account_group.setLayout(account_outer)
        layout.addWidget(account_group, 1)

        self._reload_real_accounts()

        # Backwards-compatible aliases (legacy code at line 794+ used these).
        self.yt_accounts = self._account_checkboxes["youtube"]
        self.tt_accounts = self._account_checkboxes["tiktok"]
        self.fb_accounts = self._account_checkboxes["facebook-reels"]

        # Publishing schedule
        schedule_group = QGroupBox("Lịch đăng bài")
        schedule_layout = QFormLayout()

        self.videos_per_account_spin = QSpinBox()
        self.videos_per_account_spin.setRange(0, MAX_VIDEOS_PER_ACCOUNT)
        self.videos_per_account_spin.setSpecialValueText("Không giới hạn")
        self.videos_per_account_spin.setValue(1)
        schedule_layout.addRow("Số video/tài khoản:", self.videos_per_account_spin)
        self.daily_quota_repeat_check = QCheckBox("Lặp lại mỗi ngày (Daily Quota)")
        self.daily_quota_repeat_check.setToolTip("Cứ sang ngày mới sẽ tự động đăng lại số lượng video này, chia đều thời gian.")
        schedule_layout.addRow("", self.daily_quota_repeat_check)

        self.publish_interval_spin = QSpinBox()
        self.publish_interval_spin.setRange(1, 1440)
        self.publish_interval_spin.setValue(60)
        self.publish_interval_spin.setSuffix(" phút")
        schedule_layout.addRow("Khoảng cách giữa các lần đăng:", self.publish_interval_spin)

        # Concurrency cap — số job chạy song song thực sự ở pipeline. Khi bấm
        # "Khởi động Pipeline", UI tạo 1 job cho mỗi tài khoản đã tick (mọi
        # platform). Ô này cap bao nhiêu job được render/đăng đồng thời —
        # phần còn lại đợi trong PENDING tới khi có slot, đảm bảo MỌI tài
        # khoản đều được đăng theo đúng thứ tự. Mặc định 2 luồng là điểm cân
        # bằng throughput cho máy nhiều core; backend vẫn tự chia thread render.
        self.concurrent_jobs_spin = QSpinBox()
        self.concurrent_jobs_spin.setRange(1, MAX_AUTO_PUBLISH_CONCURRENT_JOBS)
        self.concurrent_jobs_spin.setValue(1)
        self.concurrent_jobs_spin.setSuffix(" luồng")
        self.concurrent_jobs_spin.setToolTip(
            "Số job được render/đăng đồng thời. 1 job = 1 tài khoản đã tick — "
            "nếu chọn nhiều tài khoản và đặt 2 luồng thì chỉ 2 job nặng chạy trước, "
            "các job còn lại đợi slot. Giữ 1-2 để app không bị Not Responding."
        )
        schedule_layout.addRow("Số luồng song song:", self.concurrent_jobs_spin)

        schedule_group.setLayout(schedule_layout)
        layout.addWidget(schedule_group)

        # Time range
        time_group = QGroupBox("Khung giờ đăng bài")
        time_layout = QFormLayout()

        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_date_edit.setDate(QDate.currentDate())
        self.start_date_edit.setToolTip(
            "Pipeline chỉ bắt đầu xếp lịch từ ngày này. Mở lại tool vẫn tiếp tục theo log đã đăng."
        )
        time_layout.addRow("Ngày bắt đầu:", self.start_date_edit)

        self.start_time_edit = QDateTimeEdit()
        self.start_time_edit.setDisplayFormat("HH:mm")
        self.start_time_edit.setTime(QTime(8, 0))
        time_layout.addRow("Từ:", self.start_time_edit)

        self.end_time_edit = QDateTimeEdit()
        self.end_time_edit.setDisplayFormat("HH:mm")
        self.end_time_edit.setTime(QTime(22, 0))
        time_layout.addRow("Đến:", self.end_time_edit)

        time_group.setLayout(time_layout)
        layout.addWidget(time_group)

        # Auto-schedule
        auto_group = QGroupBox("Tự động lên lịch")
        auto_layout = QVBoxLayout()

        self.auto_schedule = QCheckBox("Tự động tạo lịch đăng bài")
        self.auto_schedule.setChecked(True)
        auto_layout.addWidget(self.auto_schedule)

        self.distribute_evenly = QCheckBox("Phân phối đều trong ngày")
        self.distribute_evenly.setChecked(True)
        auto_layout.addWidget(self.distribute_evenly)

        self.avoid_overlap = QCheckBox("Tránh trùng giờ giữa các tài khoản")
        self.avoid_overlap.setChecked(True)
        auto_layout.addWidget(self.avoid_overlap)

        self.shuffle_order = QCheckBox("Xáo trộn thứ tự bài/tài khoản (tránh pattern)")
        auto_layout.addWidget(self.shuffle_order)

        auto_group.setLayout(auto_layout)
        layout.addWidget(auto_group)

        # Days of week — pipeline only schedules on the ticked days.
        days_group = QGroupBox("Ngày trong tuần được phép đăng")
        days_layout = QHBoxLayout()
        self.weekday_checks: dict[int, QCheckBox] = {}
        for index, label in enumerate(["T2", "T3", "T4", "T5", "T6", "T7", "CN"]):
            cb = QCheckBox(label)
            cb.setChecked(True)
            days_layout.addWidget(cb)
            self.weekday_checks[index] = cb
        days_layout.addStretch(1)
        days_group.setLayout(days_layout)
        layout.addWidget(days_group)

        # Skip dates — comma-separated YYYY-MM-DD list (holidays etc).
        skip_group = QGroupBox("Bỏ qua ngày")
        skip_layout = QFormLayout()
        self.skip_dates_edit = QLineEdit()
        self.skip_dates_edit.setPlaceholderText("VD: 2026-04-30, 2026-05-01")
        skip_layout.addRow("Ngày nghỉ:", self.skip_dates_edit)
        skip_group.setLayout(skip_layout)
        layout.addWidget(skip_group)

        # Auto-publish vs review-first.
        publish_group = QGroupBox("Chế độ đăng bài")
        publish_layout = QFormLayout()
        self.publish_mode_combo = QComboBox()
        self.publish_mode_combo.addItem("Tự động đăng (auto-publish)", "auto")
        self.publish_mode_combo.addItem("Lên lịch (scheduled)", "schedule")
        self.publish_mode_combo.addItem("Chờ duyệt thủ công", "review")
        self.publish_mode_combo.setToolTip(
            "auto: pipeline đăng ngay sau khi render xong.\n"
            "schedule: đẩy vào hàng đợi với thời gian tính theo lịch.\n"
            "review: chỉ render, video chờ user mở Quản lý đăng bài để duyệt."
        )
        publish_layout.addRow("Chế độ:", self.publish_mode_combo)

        self.dry_run_check = QCheckBox("Dry run (không thật sự gọi API publish)")
        self.dry_run_check.setToolTip(
            "Bật để pipeline chạy đầy đủ tới bước render nhưng KHÔNG đăng lên nền tảng. "
            "Hữu ích để test cài đặt mà không tốn quota."
        )
        publish_layout.addRow("", self.dry_run_check)

        self.auto_delete_rendered_video_check = QCheckBox(
            "Tự xóa video, ảnh bìa và file âm thanh local sau khi đăng thành công"
        )
        self.auto_delete_rendered_video_check.setChecked(False)
        self.auto_delete_rendered_video_check.setToolTip(
            "Chỉ xóa các file local do pipeline tạo hoặc được khai báo cho job: video render, voice/narration, ảnh bìa/thumbnail. "
            "Chỉ xóa khi tất cả nền tảng của job đăng thành công; nếu có lỗi thì giữ lại để đăng/test lại."
        )
        publish_layout.addRow("", self.auto_delete_rendered_video_check)

        self.platform_offset_minutes_spin = QSpinBox()
        self.platform_offset_minutes_spin.setRange(0, 240)
        self.platform_offset_minutes_spin.setValue(5)
        self.platform_offset_minutes_spin.setSuffix(" phút")
        self.platform_offset_minutes_spin.setToolTip(
            "Khi đăng cùng 1 video lên nhiều nền tảng, dời thời gian đăng giữa các "
            "nền tảng để tránh các thuật toán đánh dấu là spam đa kênh."
        )
        publish_layout.addRow("Offset giữa nền tảng:", self.platform_offset_minutes_spin)

        publish_group.setLayout(publish_layout)
        layout.addWidget(publish_group)

        # Retry policy — what the pipeline does when a publish call errors.
        retry_group = QGroupBox("Chính sách thử lại khi lỗi")
        retry_layout = QFormLayout()
        self.retry_max_spin = QSpinBox()
        self.retry_max_spin.setRange(0, 10)
        self.retry_max_spin.setValue(3)
        retry_layout.addRow("Số lần thử lại tối đa:", self.retry_max_spin)

        self.retry_initial_delay_spin = QSpinBox()
        self.retry_initial_delay_spin.setRange(5, 3600)
        self.retry_initial_delay_spin.setValue(30)
        self.retry_initial_delay_spin.setSuffix(" giây")
        retry_layout.addRow("Delay ban đầu:", self.retry_initial_delay_spin)

        self.retry_backoff_combo = QComboBox()
        self.retry_backoff_combo.addItems(["fixed", "linear", "exponential"])
        self.retry_backoff_combo.setCurrentText("exponential")
        retry_layout.addRow("Kiểu backoff:", self.retry_backoff_combo)

        self.retry_pause_on_rate_limit = QCheckBox(
            "Tự pause kênh dính rate-limit (Facebook #4 / TikTok 429)"
        )
        self.retry_pause_on_rate_limit.setChecked(True)
        retry_layout.addRow("", self.retry_pause_on_rate_limit)

        self.notify_on_failure_check = QCheckBox(
            "Ghi log cảnh báo khi job thất bại sau khi đã retry hết"
        )
        self.notify_on_failure_check.setChecked(True)
        retry_layout.addRow("", self.notify_on_failure_check)

        retry_group.setLayout(retry_layout)
        layout.addWidget(retry_group)

        layout.addStretch()
        return tab

    # ----- real account loading ---------------------------------------------

    def _reload_real_accounts(self) -> None:
        """Pull live accounts from AccountManager and rebuild the checkbox lists.

        DB-only listing misses YouTube channels that were saved by the older
        OAuth flow (they live in ``TokenVault`` under
        ``~/.ai_video_factory_pro/reup/user_data/accounts.json`` plus
        ``tokens/youtube_*.json``). We fold those vault entries into the list
        so the dialog shows every account the publishers can actually use.
        """
        try:
            from app.core.accounts.account_manager import AccountManager
        except Exception as exc:
            self._account_summary_label.setText(f"Lỗi tải tài khoản: {exc}")
            return

        try:
            manager = AccountManager()
        except Exception as exc:
            self._account_summary_label.setText(f"Lỗi khởi tạo AccountManager: {exc}")
            return

        totals = []
        for platform_key, label in (
            ("youtube", "YouTube"),
            ("facebook-reels", "Facebook"),
            ("tiktok", "TikTok"),
        ):
            try:
                accounts = list(manager.list_accounts(platform_key))
            except Exception as exc:
                logger.warning("List %s accounts failed: %s", platform_key, exc)
                accounts = []

            try:
                accounts = self._merge_vault_accounts(platform_key, accounts, manager)
            except Exception as exc:
                logger.warning("Merge vault accounts %s failed: %s", platform_key, exc)

            # TikTok Manager stores accounts in a separate sqlite table
            # (data/newsflow.db -> tiktok_accounts) with cookie-based sessions
            # rather than OAuth tokens, so the AccountManager / TokenVault never
            # sees them. Fold those rows in too.
            if platform_key == "tiktok":
                try:
                    accounts = self._merge_legacy_tiktok_accounts(accounts)
                except Exception as exc:
                    logger.warning("Merge legacy tiktok accounts failed: %s", exc)

            self._account_records[platform_key] = accounts
            self._refresh_group_filter(platform_key)
            self._refilter_platform_accounts(platform_key)
            totals.append(f"{label}: {len(accounts)}")

        self._account_summary_label.setText(" | ".join(totals))

    def _merge_vault_accounts(self, platform_key: str, db_accounts: list, manager) -> list:
        """Add accounts that exist only in the legacy TokenVault to the list.

        Used so a YouTube channel saved via the old OAuth-token-file flow shows
        up alongside DB-tracked accounts. We synthesize lightweight
        ``SocialAccount`` rows for these entries — enough for the checkbox
        list and ``_collect_platform_accounts`` to do its job.
        """
        from app.core.accounts.models import SocialAccount, SocialAccountStatus, account_db_id

        vault = getattr(manager, "legacy_vault", None)
        if vault is None:
            return db_accounts

        existing = {acc.id for acc in db_accounts}
        existing_public = {
            (acc.channel_id or acc.page_id or acc.open_id or acc.account_id or "")
            for acc in db_accounts
        }
        merged = list(db_accounts)
        for vault_id in vault.list_accounts(platform_key):
            payload = vault.load_account(platform_key, vault_id) or {}
            public_id = (
                str(payload.get("channel_id") or payload.get("page_id") or payload.get("open_id") or vault_id)
            )
            if not public_id:
                continue
            if public_id in existing_public:
                continue
            full_id = account_db_id(platform_key, public_id)
            if full_id in existing:
                continue
            merged.append(
                SocialAccount(
                    id=full_id,
                    platform=platform_key,
                    display_name=str(payload.get("display_name") or public_id),
                    account_id=public_id,
                    channel_id=str(payload.get("channel_id") or "") if platform_key == "youtube" else "",
                    page_id=str(payload.get("page_id") or "") if platform_key == "facebook-reels" else "",
                    open_id=str(payload.get("open_id") or "") if platform_key == "tiktok" else "",
                    status=SocialAccountStatus.CONNECTED.value,
                    metadata={"source": "legacy_vault", "can_post": True},
                )
            )
            existing.add(full_id)
            existing_public.add(public_id)
        return merged

    def _merge_legacy_tiktok_accounts(self, db_accounts: list) -> list:
        """Fold rows from the legacy ``tiktok_accounts`` sqlite table into the list.

        TikTok Manager runs cookie-based logins and writes them to
        ``data/newsflow.db`` (table ``tiktok_accounts``), bypassing the OAuth
        ``social_accounts`` table and ``TokenVault``. Without this merge those
        accounts never reach the Pipeline dialog even though they're live and
        usable for posting.
        """
        import sqlite3
        from pathlib import Path

        from app.core.accounts.models import SocialAccount, SocialAccountStatus, account_db_id

        candidate_paths = [
            Path("data/newsflow.db"),
            Path.cwd() / "data" / "newsflow.db",
        ]
        db_path = next((p for p in candidate_paths if p.exists()), None)
        if db_path is None:
            return db_accounts

        existing = {acc.id for acc in db_accounts}
        existing_public = {
            (acc.open_id or acc.account_id or "") for acc in db_accounts
        }
        merged = list(db_accounts)

        try:
            conn = sqlite3.connect(str(db_path))
            try:
                conn.row_factory = sqlite3.Row
                # Don't filter by is_enabled — the TikTok Manager toggles that
                # flag for its own queue, but the dialog should still surface
                # every account so the user can pick from the same list they
                # see in 'Quản lý TikTok'. Filter only by login state.
                rows = conn.execute(
                    "SELECT id, username, display_name, group_name, status, is_enabled "
                    "FROM tiktok_accounts WHERE COALESCE(status, '') != 'deleted'"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            logger.warning("Read tiktok_accounts failed: %s", exc)
            return db_accounts

        for row in rows:
            public_id = str(row["username"] or row["id"] or "").strip()
            if not public_id or public_id in existing_public:
                continue
            full_id = account_db_id("tiktok", public_id)
            if full_id in existing:
                continue
            metadata: dict = {
                "source": "tiktok_manager_db",
                "can_post": True,
                "tiktok_row_id": row["id"],
            }
            group = str(row["group_name"] or "").strip()
            if group:
                metadata["group_name"] = group
            merged.append(
                SocialAccount(
                    id=full_id,
                    platform="tiktok",
                    display_name=str(row["display_name"] or public_id),
                    account_id=public_id,
                    open_id=public_id,
                    status=SocialAccountStatus.CONNECTED.value,
                    metadata=metadata,
                )
            )
            existing.add(full_id)
            existing_public.add(public_id)
        return merged

    def _refresh_group_filter(self, platform_key: str) -> None:
        combo = self._account_group_filters[platform_key]
        previous = combo.currentData() or ""
        groups: set[str] = set()
        for account in self._account_records[platform_key]:
            metadata = getattr(account, "metadata", {}) or {}
            group = str(metadata.get("group_name") or "").strip()
            if group:
                groups.add(group)
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Tất cả nhóm", "")
        for group in sorted(groups):
            combo.addItem(group, group)
        # Restore prior selection if still present.
        idx = combo.findData(previous)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _refilter_platform_accounts(self, platform_key: str) -> None:
        holder = self._account_section_layouts[platform_key]
        previous_state = {
            account_id: cb.isChecked()
            for account_id, cb in self._account_checkboxes[platform_key].items()
        }
        # Clear existing widgets.
        while holder.count():
            item = holder.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._account_checkboxes[platform_key].clear()

        group_filter = self._account_group_filters[platform_key].currentData() or ""
        accounts = self._account_records[platform_key]
        visible: list = []
        for account in accounts:
            metadata = getattr(account, "metadata", {}) or {}
            account_group = str(metadata.get("group_name") or "").strip()
            if group_filter and account_group != group_filter:
                continue
            visible.append(account)

        if not visible:
            empty = QLabel(
                "Chưa có tài khoản phù hợp. Mở 'Quản lý YouTube/Facebook/TikTok' để kết nối."
            )
            empty.setStyleSheet("color: #6b7280; font-style: italic;")
            holder.addWidget(empty)
            return

        for account in visible:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            label = self._format_account_label(account)
            cb = QCheckBox(label)
            cb.setChecked(previous_state.get(account.id, False))
            row_layout.addWidget(cb, 1)
            settings_button = QPushButton("Cài đặt")
            settings_button.setToolTip("Tùy chỉnh video riêng cho tài khoản này")
            settings_button.clicked.connect(
                lambda _checked=False, acc=account: self._edit_account_profile(acc)
            )
            row_layout.addWidget(settings_button)
            holder.addWidget(row)
            self._account_checkboxes[platform_key][account.id] = cb

    def _edit_account_profile(self, account: object) -> None:
        platform = str(getattr(account, "platform", "") or "")
        account_id = str(
            getattr(account, "public_id", "")
            or getattr(account, "account_id", "")
            or getattr(account, "id", "")
        )
        key = profile_key(platform, account_id)
        dialog = AccountVideoProfileDialog(
            self._format_account_label(account),
            self._account_profiles.get(key),
            self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._account_profiles[key] = dialog.get_profile()

    def _toggle_all_accounts(self, platform_key: str, checked: bool) -> None:
        for cb in self._account_checkboxes[platform_key].values():
            cb.setChecked(checked)

    def _collect_selected_accounts(self) -> list[dict]:
        """Return every checked account across YouTube/Facebook/TikTok with real IDs."""
        selected: list[dict] = []
        for platform_key in ("youtube", "facebook-reels", "tiktok"):
            selected.extend(self._collect_platform_accounts(platform_key))
        return selected

    def _collect_platform_accounts(self, platform_key: str) -> list[dict]:
        selected: list[dict] = []
        records = {acc.id: acc for acc in self._account_records[platform_key]}
        for account_id, cb in self._account_checkboxes[platform_key].items():
            if not cb.isChecked():
                continue
            account = records.get(account_id)
            if account is None:
                continue
            metadata = getattr(account, "metadata", {}) or {}
            public_id = getattr(account, "public_id", "") or account_id
            selected.append(
                {
                    "id": account.id,
                    "platform": platform_key,
                    "display_name": getattr(account, "display_name", "") or account_id,
                    "account_id": public_id,
                    "public_id": public_id,
                    "group": str(metadata.get("group_name") or ""),
                }
            )
        return selected

    def _selection_dict(self, platform_key: str) -> dict[str, bool]:
        """Return a {account_id: checked} mapping for legacy callers."""
        return {
            account_id: cb.isChecked()
            for account_id, cb in self._account_checkboxes[platform_key].items()
        }

    @staticmethod
    def _format_account_label(account) -> str:
        name = getattr(account, "display_name", "") or getattr(account, "public_id", "") or account.id
        metadata = getattr(account, "metadata", {}) or {}
        group = str(metadata.get("group_name") or "").strip()
        suffix = f" — Nhóm: {group}" if group else ""
        public = getattr(account, "public_id", "") or ""
        if public and public != name:
            suffix = f" ({public}){suffix}"
        return f"{name}{suffix}"

    # ----- catalog lookups (voices / templates) ------------------------------

    @staticmethod
    def _available_voices() -> list[tuple[str, str]]:
        """Return selectable voices, including saved OmniVoice clone profiles."""
        voices: list[tuple[str, str]] = []
        seen: set[str] = set()

        try:
            from app.ui.voice_presets import build_voice_choices

            for label, value in build_voice_choices():
                voice_id = str(value or "").strip()
                if not voice_id or voice_id in seen:
                    continue
                voices.append((str(label or voice_id), voice_id))
                seen.add(voice_id)
        except Exception:
            logger.exception("Auto Publish: failed to load shared voice catalog")

        try:
            from app_newsflow_legacy.services.voice_catalog import (
                ALLOWED_VOICE_IDS,
                DEFAULT_VOICE_ID,
            )
        except Exception:
            return voices or [("banmai", "banmai")]

        ordered: list[str] = []
        local_seen: set[str] = set()
        if DEFAULT_VOICE_ID in ALLOWED_VOICE_IDS:
            ordered.append(DEFAULT_VOICE_ID)
            local_seen.add(DEFAULT_VOICE_ID)
        for voice_id in ALLOWED_VOICE_IDS:
            if voice_id not in local_seen:
                ordered.append(voice_id)
                local_seen.add(voice_id)
        for voice_id in ordered:
            if voice_id in seen:
                continue
            voices.append((voice_id, voice_id))
            seen.add(voice_id)
        return voices or [("banmai", "banmai")]

    @staticmethod
    def _available_templates() -> list[tuple[str, str]]:
        """Return render templates from the render service enum."""
        try:
            from app_newsflow_legacy.services.render_service import RenderTemplate
        except Exception:
            return [("Modern News", "modern_news")]

        labels = {
            "breaking_news": "Breaking News",
            "tiktok_news": "TikTok News",
            "modern_news": "Modern News",
            "fast_news": "Fast News",
        }
        return [(labels.get(t.value, t.value), t.value) for t in RenderTemplate]

    # ----- settings io -------------------------------------------------------

    def _default_promo_placements(
        self,
        *,
        youtube_comment: bool = True,
        facebook_comment: bool = True,
        tiktok_comment: bool = False,
    ) -> dict[str, dict[str, bool]]:
        return {
            "youtube": {"comment": youtube_comment, "title": False, "description": False},
            "facebook": {"comment": facebook_comment, "title": False, "description": False},
            "tiktok": {"comment": tiktok_comment, "title": False, "description": False},
        }

    def _build_promo_placement_group(
        self,
        prefix: str,
        title: str,
        *,
        youtube_comment: bool = True,
        facebook_comment: bool = True,
        tiktok_comment: bool = False,
    ) -> QGroupBox:
        group = QGroupBox(title)
        grid = QGridLayout(group)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("Nền tảng"), 0, 0)
        field_labels = {
            "comment": "Comment",
            "title": "Tiêu đề",
            "description": "Mô tả / caption",
        }
        for col, field in enumerate(("comment", "title", "description"), start=1):
            label = QLabel(field_labels[field])
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(label, 0, col)

        defaults = self._default_promo_placements(
            youtube_comment=youtube_comment,
            facebook_comment=facebook_comment,
            tiktok_comment=tiktok_comment,
        )
        checks: dict[str, dict[str, QCheckBox]] = {}
        for row, (platform, label) in enumerate(
            (("youtube", "YouTube"), ("facebook", "Facebook"), ("tiktok", "TikTok")),
            start=1,
        ):
            grid.addWidget(QLabel(label), row, 0)
            checks[platform] = {}
            for col, field in enumerate(("comment", "title", "description"), start=1):
                cb = QCheckBox()
                cb.setChecked(defaults[platform][field])
                cb.setToolTip(f"Bật/tắt {field} cho {label}")
                grid.addWidget(cb, row, col, alignment=Qt.AlignmentFlag.AlignCenter)
                checks[platform][field] = cb
                setattr(self, f"{prefix}_{platform}_{field}_check", cb)
        setattr(self, f"{prefix}_placement_checks", checks)
        return group

    def _apply_promo_placements(
        self,
        prefix: str,
        placements: dict[str, Any] | None,
        *,
        defaults: dict[str, dict[str, bool]],
    ) -> None:
        checks = getattr(self, f"{prefix}_placement_checks", {})
        if not isinstance(checks, dict):
            return
        placements = _as_dict(placements)
        for platform, fields in checks.items():
            platform_cfg = _as_dict(placements.get(platform))
            for field, cb in fields.items():
                cb.setChecked(bool(platform_cfg.get(field, defaults.get(platform, {}).get(field, False))))

    def _collect_promo_placements(self, prefix: str) -> dict[str, dict[str, bool]]:
        checks = getattr(self, f"{prefix}_placement_checks", {})
        out: dict[str, dict[str, bool]] = {}
        if not isinstance(checks, dict):
            return out
        for platform, fields in checks.items():
            out[platform] = {field: bool(cb.isChecked()) for field, cb in fields.items()}
        return out

    def _build_affiliate_tab(self) -> QWidget:
        """Tab: Shopee affiliate links used for post-upload comments."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        intro = QLabel(
            "Sau khi đăng video thành công, pipeline chọn ngẫu nhiên nhiều cặp nội dung-sản phẩm "
            "và đăng mỗi comment với đúng một link Shopee."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.affiliate_enabled_check = QCheckBox("Bật tiếp thị Shopee")
        layout.addWidget(self.affiliate_enabled_check)

        behavior_group = QGroupBox("Số lượng và thời gian chống spam")
        behavior_form = QFormLayout(behavior_group)
        self.affiliate_comment_count_spin = QSpinBox()
        self.affiliate_comment_count_spin.setRange(1, 20)
        self.affiliate_comment_count_spin.setValue(1)
        self.affiliate_comment_count_spin.setToolTip(
            "Số comment ngẫu nhiên cho mỗi bài, không lặp lại cùng sản phẩm."
        )
        self.affiliate_comment_delay_min_spin = QSpinBox()
        self.affiliate_comment_delay_min_spin.setRange(0, 600)
        self.affiliate_comment_delay_min_spin.setValue(8)
        self.affiliate_comment_delay_min_spin.setSuffix(" giây")
        self.affiliate_comment_delay_max_spin = QSpinBox()
        self.affiliate_comment_delay_max_spin.setRange(0, 600)
        self.affiliate_comment_delay_max_spin.setValue(15)
        self.affiliate_comment_delay_max_spin.setSuffix(" giây")
        behavior_form.addRow("Số comment mỗi bài:", self.affiliate_comment_count_spin)
        behavior_form.addRow("Nghỉ tối thiểu:", self.affiliate_comment_delay_min_spin)
        behavior_form.addRow("Nghỉ tối đa:", self.affiliate_comment_delay_max_spin)
        layout.addWidget(behavior_group)

        template_group = QGroupBox("Nội dung comment dự phòng")
        template_layout = QVBoxLayout(template_group)
        template_hint = QLabel(
            "Nội dung riêng trong từng dòng sản phẩm được ưu tiên; mẫu này chỉ dùng khi dòng đó để trống."
        )
        template_hint.setWordWrap(True)
        template_layout.addWidget(template_hint)
        self.affiliate_template_edit = QTextEdit()
        self.affiliate_template_edit.setMaximumHeight(92)
        self.affiliate_template_edit.setPlainText(DEFAULT_AFFILIATE_COMMENT_TEMPLATE)
        self.affiliate_template_edit.setPlaceholderText(
            "Dùng {link} để chèn link affiliate, {name} để chèn tên sản phẩm."
        )
        template_layout.addWidget(self.affiliate_template_edit)
        layout.addWidget(template_group)

        metadata_group = QGroupBox("Nội dung chèn vào tiêu đề / mô tả")
        metadata_layout = QVBoxLayout(metadata_group)
        self.affiliate_metadata_template_edit = QTextEdit()
        self.affiliate_metadata_template_edit.setMaximumHeight(70)
        self.affiliate_metadata_template_edit.setPlainText(DEFAULT_AFFILIATE_METADATA_TEMPLATE)
        self.affiliate_metadata_template_edit.setPlaceholderText(
            "Dùng {link} để chèn link affiliate, {name} để chèn tên sản phẩm."
        )
        metadata_layout.addWidget(self.affiliate_metadata_template_edit)
        layout.addWidget(metadata_group)

        layout.addWidget(
            self._build_promo_placement_group(
                "affiliate",
                "Chèn Shopee theo nền tảng",
                youtube_comment=True,
                facebook_comment=True,
                tiktok_comment=False,
            )
        )

        list_group = QGroupBox("Danh sách sản phẩm tiếp thị liên kết")
        list_layout = QHBoxLayout(list_group)
        self.affiliate_list_summary_label = QLabel("0 sản phẩm - 0 đang bật")
        self.affiliate_list_summary_label.setWordWrap(True)
        list_layout.addWidget(self.affiliate_list_summary_label, 1)
        self.affiliate_manage_button = QPushButton("Quản lý sản phẩm & comment")
        self.affiliate_manage_button.setMinimumHeight(36)
        self.affiliate_manage_button.clicked.connect(self._show_affiliate_manager)
        list_layout.addWidget(self.affiliate_manage_button)
        layout.addWidget(list_group)
        layout.addStretch(1)

        self.affiliate_manager_dialog = QDialog(self)
        self.affiliate_manager_dialog.setWindowTitle("Quản lý sản phẩm & comment tiếp thị liên kết")
        self.affiliate_manager_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.affiliate_manager_dialog.setMinimumSize(1100, 600)
        self.affiliate_manager_dialog.resize(1280, 720)
        self.affiliate_manager_dialog.setSizeGripEnabled(True)
        manager_layout = QVBoxLayout(self.affiliate_manager_dialog)
        manager_layout.setContentsMargins(12, 12, 12, 12)
        manager_layout.setSpacing(10)

        manager_hint = QLabel(
            "Mỗi dòng là một cặp nội dung comment và link sản phẩm. Nội dung có thể dùng {name} và {link}."
        )
        manager_hint.setWordWrap(True)
        manager_layout.addWidget(manager_hint)

        table_group = QGroupBox("Danh sách link Shopee (link đã chuyển đổi là link sẽ đăng)")
        table_layout = QVBoxLayout(table_group)
        self.affiliate_links_table = QTableWidget(0, 8)
        self.affiliate_links_table.setHorizontalHeaderLabels(
            [
                "Bật",
                "Tên sản phẩm",
                "Giá",
                "Shop",
                "Hoa hồng",
                "Link sẽ đăng / comment",
                "Link gốc / sản phẩm",
                "Nội dung comment",
            ]
        )
        self.affiliate_links_table.verticalHeader().setVisible(False)
        self.affiliate_links_table.setAlternatingRowColors(True)
        self.affiliate_links_table.setColumnWidth(0, 48)
        self.affiliate_links_table.setColumnWidth(1, 260)
        self.affiliate_links_table.setColumnWidth(5, 220)
        self.affiliate_links_table.setColumnWidth(6, 200)
        self.affiliate_links_table.setColumnWidth(7, 360)
        self.affiliate_links_table.horizontalHeader().setStretchLastSection(True)
        self.affiliate_links_table.itemChanged.connect(self._update_affiliate_list_summary)
        table_layout.addWidget(self.affiliate_links_table, 1)

        buttons = QWidget()
        buttons_layout = QHBoxLayout(buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        self.affiliate_import_clipboard_button = QPushButton("Import từ clipboard")
        self.affiliate_import_clipboard_button.clicked.connect(
            self._import_affiliate_links_from_clipboard
        )
        self.affiliate_paste_bulk_button = QPushButton("Dán link hàng loạt")
        self.affiliate_paste_bulk_button.clicked.connect(self._paste_affiliate_links_bulk)
        self.affiliate_import_file_button = QPushButton("Import file CSV/TXT")
        self.affiliate_import_file_button.clicked.connect(self._import_affiliate_links_from_file)
        self.affiliate_add_row_button = QPushButton("Thêm dòng")
        self.affiliate_add_row_button.clicked.connect(lambda: self._append_affiliate_items([{}]))
        self.affiliate_fill_templates_button = QPushButton("Điền 10 mẫu comment")
        self.affiliate_fill_templates_button.clicked.connect(self._fill_default_affiliate_comments)
        self.affiliate_remove_selected_button = QPushButton("Xóa dòng chọn")
        self.affiliate_remove_selected_button.clicked.connect(self._remove_selected_affiliate_links)
        self.affiliate_clear_button = QPushButton("Xóa tất cả")
        self.affiliate_clear_button.clicked.connect(self._clear_affiliate_links)
        for button in (
            self.affiliate_import_clipboard_button,
            self.affiliate_paste_bulk_button,
            self.affiliate_import_file_button,
            self.affiliate_add_row_button,
            self.affiliate_fill_templates_button,
            self.affiliate_remove_selected_button,
            self.affiliate_clear_button,
        ):
            buttons_layout.addWidget(button)
        buttons_layout.addStretch(1)
        table_layout.addWidget(buttons)
        manager_layout.addWidget(table_group, 1)

        manager_buttons = QDialogButtonBox(QDialogButtonBox.Close)
        manager_buttons.button(QDialogButtonBox.Close).setText("Đóng")
        manager_buttons.rejected.connect(self.affiliate_manager_dialog.close)
        manager_layout.addWidget(manager_buttons)
        return tab

    def _show_affiliate_manager(self) -> None:
        self._update_affiliate_list_summary()
        self.affiliate_manager_dialog.show()
        self.affiliate_manager_dialog.raise_()
        self.affiliate_manager_dialog.activateWindow()

    def _update_affiliate_list_summary(self, *_args: Any) -> None:
        if not hasattr(self, "affiliate_list_summary_label"):
            return
        table = self.affiliate_links_table
        enabled_count = 0
        for row in range(table.rowCount()):
            enabled_item = table.item(row, 0)
            if enabled_item is None or enabled_item.checkState() == Qt.CheckState.Checked:
                enabled_count += 1
        self.affiliate_list_summary_label.setText(
            f"{table.rowCount()} sản phẩm - {enabled_count} đang bật"
        )

    def _clear_affiliate_links(self) -> None:
        self.affiliate_links_table.setRowCount(0)
        self._update_affiliate_list_summary()

    def _append_affiliate_items(self, items: list[dict[str, Any]]) -> int:
        table = self.affiliate_links_table
        existing = {
            (table.item(row, 5).text().strip().lower() if table.item(row, 5) else "")
            for row in range(table.rowCount())
        }
        added = 0
        for item in items:
            url = str(item.get("url") or item.get("link") or "").strip()
            if url and url.lower() in existing:
                continue
            row = table.rowCount()
            table.insertRow(row)
            enabled_item = QTableWidgetItem("")
            enabled_item.setFlags(enabled_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            enabled_item.setCheckState(
                Qt.CheckState.Checked if item.get("enabled", True) is not False else Qt.CheckState.Unchecked
            )
            table.setItem(row, 0, enabled_item)
            values = [
                str(item.get("name") or ""),
                str(item.get("price") or ""),
                str(item.get("shop") or ""),
                str(item.get("commission") or item.get("commission_rate") or ""),
                url,
                str(item.get("product_url") or ""),
                str(
                    item.get("comment_template")
                    or item.get("comment")
                    or (
                        DEFAULT_AFFILIATE_COMMENT_TEMPLATES[
                            row % len(DEFAULT_AFFILIATE_COMMENT_TEMPLATES)
                        ]
                        if "comment_template" not in item and "comment" not in item
                        else ""
                    )
                ),
            ]
            for col, value in enumerate(values, start=1):
                table.setItem(row, col, QTableWidgetItem(value))
            if url:
                existing.add(url.lower())
            added += 1
        self._update_affiliate_list_summary()
        return added

    def _fill_default_affiliate_comments(self) -> int:
        """Fill the first ten blank comment cells without overwriting user text."""
        table = self.affiliate_links_table
        filled = 0
        for row in range(min(table.rowCount(), 10)):
            cell = table.item(row, 7)
            if cell is None:
                cell = QTableWidgetItem("")
                table.setItem(row, 7, cell)
            if cell.text().strip():
                continue
            cell.setText(DEFAULT_AFFILIATE_COMMENT_TEMPLATES[row])
            filled += 1
        return filled

    def _affiliate_items(self) -> list[dict[str, Any]]:
        table = self.affiliate_links_table
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in range(table.rowCount()):
            url_item = table.item(row, 5)
            url = url_item.text().strip() if url_item else ""
            if not url or url.lower() in seen:
                continue
            seen.add(url.lower())
            enabled = table.item(row, 0)
            items.append(
                {
                    "enabled": enabled.checkState() == Qt.CheckState.Checked if enabled else True,
                    "name": table.item(row, 1).text().strip() if table.item(row, 1) else "",
                    "price": table.item(row, 2).text().strip() if table.item(row, 2) else "",
                    "shop": table.item(row, 3).text().strip() if table.item(row, 3) else "",
                    "commission": table.item(row, 4).text().strip() if table.item(row, 4) else "",
                    "url": url,
                    "product_url": table.item(row, 6).text().strip() if table.item(row, 6) else "",
                    "comment_template": table.item(row, 7).text().strip() if table.item(row, 7) else "",
                }
            )
        return items

    def _import_affiliate_links_from_text(self, text: str) -> int:
        items = parse_shopee_affiliate_text(text)
        return self._append_affiliate_items(items)

    def _import_affiliate_links_from_clipboard(self) -> None:
        text = QApplication.clipboard().text()
        added = self._import_affiliate_links_from_text(text)
        QMessageBox.information(self, "Import link Shopee", f"Đã thêm {added} link mới.")

    def _paste_affiliate_links_bulk(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Dán link Shopee hàng loạt")
        layout = QVBoxLayout(dialog)

        label = QLabel(
            "Dán link Shopee, mỗi dòng một link. Link hợp lệ sẽ được thêm vào cột "
            "'Link sẽ đăng / comment'."
        )
        label.setWordWrap(True)
        layout.addWidget(label)

        edit = QTextEdit()
        edit.setPlaceholderText("https://s.shopee.vn/...\nhttps://s.shopee.vn/...")
        edit.setPlainText(QApplication.clipboard().text())
        layout.addWidget(edit, 1)

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.button(QDialogButtonBox.Ok).setText("Thêm link")
        button_box.button(QDialogButtonBox.Cancel).setText("Hủy")
        button_box.accepted.connect(dialog.accept)
        button_box.rejected.connect(dialog.reject)
        layout.addWidget(button_box)

        dialog.resize(620, 420)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        added = self._import_affiliate_links_from_text(edit.toPlainText())
        QMessageBox.information(self, "Dán link Shopee", f"Đã thêm {added} link mới.")

    def _import_affiliate_links_from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import link Shopee",
            "",
            "CSV/TXT (*.csv *.txt);;All files (*.*)",
        )
        if not path:
            return
        try:
            data = Path(path).read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            data = Path(path).read_text(encoding="utf-8", errors="ignore")
        except Exception as exc:
            QMessageBox.warning(self, "Import link Shopee", f"Không đọc được file: {exc}")
            return
        added = self._import_affiliate_links_from_text(data)
        QMessageBox.information(self, "Import link Shopee", f"Đã thêm {added} link mới.")

    def _remove_selected_affiliate_links(self) -> None:
        rows = sorted({index.row() for index in self.affiliate_links_table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.affiliate_links_table.removeRow(row)
        self._update_affiliate_list_summary()

    def _apply_affiliate_settings(self, affiliate: dict[str, Any]) -> None:
        if not hasattr(self, "affiliate_enabled_check"):
            return

        def setting_int(key: str, default: int) -> int:
            try:
                return int(affiliate.get(key, default))
            except (TypeError, ValueError):
                return default

        self.affiliate_enabled_check.setChecked(bool(affiliate.get("enabled", False)))
        self.affiliate_comment_count_spin.setValue(setting_int("comment_count", 1))
        self.affiliate_comment_delay_min_spin.setValue(
            setting_int("comment_delay_min_seconds", 8)
        )
        self.affiliate_comment_delay_max_spin.setValue(
            setting_int("comment_delay_max_seconds", 15)
        )
        self.affiliate_template_edit.setPlainText(
            str(affiliate.get("comment_template") or DEFAULT_AFFILIATE_COMMENT_TEMPLATE)
        )
        self.affiliate_metadata_template_edit.setPlainText(
            str(affiliate.get("metadata_template") or DEFAULT_AFFILIATE_METADATA_TEMPLATE)
        )
        self._apply_promo_placements(
            "affiliate",
            _as_dict(affiliate.get("placements")),
            defaults=self._default_promo_placements(
                youtube_comment=True,
                facebook_comment=True,
                tiktok_comment=False,
            ),
        )
        self.affiliate_links_table.setRowCount(0)
        raw_items = affiliate.get("items") or []
        if isinstance(raw_items, list):
            self._append_affiliate_items([dict(item) for item in raw_items if isinstance(item, dict)])
        self._update_affiliate_list_summary()

    def _collect_affiliate_settings(self) -> dict[str, Any]:
        return {
            "enabled": self.affiliate_enabled_check.isChecked(),
            "comment_count": self.affiliate_comment_count_spin.value(),
            "comment_delay_min_seconds": self.affiliate_comment_delay_min_spin.value(),
            "comment_delay_max_seconds": self.affiliate_comment_delay_max_spin.value(),
            "comment_template": self.affiliate_template_edit.toPlainText().strip()
            or DEFAULT_AFFILIATE_COMMENT_TEMPLATE,
            "metadata_template": self.affiliate_metadata_template_edit.toPlainText().strip()
            or DEFAULT_AFFILIATE_METADATA_TEMPLATE,
            "placements": self._collect_promo_placements("affiliate"),
            "items": self._affiliate_items(),
        }

    def _build_donate_tab(self) -> QWidget:
        """Tab: optional post-publish donation/support comments."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        intro = QLabel(
            "Tự comment kêu gọi ủng hộ admin sau khi đăng video. Facebook có thể kèm ảnh QR."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.donate_enabled_check = QCheckBox("Bật comment donate / ủng hộ admin")
        layout.addWidget(self.donate_enabled_check)

        basic_group = QGroupBox("Nội dung donate")
        basic_form = QFormLayout(basic_group)
        self.donate_link_edit = QLineEdit()
        self.donate_link_edit.setPlaceholderText("Link Momo, ngân hàng, BuyMeACoffee, link page...")
        self.donate_templates_edit = QTextEdit()
        self.donate_templates_edit.setMaximumHeight(130)
        self.donate_templates_edit.setPlaceholderText("Mỗi dòng là một mẫu comment. Dùng {donate_link} để chèn link.")
        self.donate_templates_edit.setPlainText("\n".join(DEFAULT_DONATE_COMMENT_TEMPLATES))
        self.donate_metadata_template_edit = QTextEdit()
        self.donate_metadata_template_edit.setMaximumHeight(70)
        self.donate_metadata_template_edit.setPlaceholderText(
            "Mẫu chèn vào tiêu đề/mô tả. Dùng {donate_link} hoặc {link}."
        )
        self.donate_metadata_template_edit.setPlainText(DEFAULT_DONATE_METADATA_TEMPLATE)
        basic_form.addRow("Link donate:", self.donate_link_edit)
        basic_form.addRow("Mẫu comment:", self.donate_templates_edit)
        basic_form.addRow("Mẫu tiêu đề/mô tả:", self.donate_metadata_template_edit)
        layout.addWidget(basic_group)

        layout.addWidget(
            self._build_promo_placement_group(
                "donate",
                "Chèn Donate theo nền tảng",
                youtube_comment=True,
                facebook_comment=True,
                tiktok_comment=False,
            )
        )

        rules_group = QGroupBox("Luật đăng comment")
        rules_form = QFormLayout(rules_group)
        platform_row = QWidget()
        platform_layout = QHBoxLayout(platform_row)
        platform_layout.setContentsMargins(0, 0, 0, 0)
        self.donate_youtube_check = QCheckBox("YouTube")
        self.donate_facebook_check = QCheckBox("Facebook")
        self.donate_tiktok_check = QCheckBox("TikTok")
        self.donate_youtube_check.setChecked(True)
        self.donate_facebook_check.setChecked(True)
        self.donate_tiktok_check.setChecked(False)
        for checkbox in (
            self.donate_youtube_check,
            self.donate_facebook_check,
            self.donate_tiktok_check,
        ):
            platform_layout.addWidget(checkbox)
        platform_layout.addStretch(1)
        platform_row.setVisible(False)
        self.donate_probability_spin = QSpinBox()
        self.donate_probability_spin.setRange(0, 100)
        self.donate_probability_spin.setSuffix("%")
        self.donate_probability_spin.setValue(100)
        self.donate_interval_spin = QSpinBox()
        self.donate_interval_spin.setRange(1, 1000)
        self.donate_interval_spin.setValue(1)
        self.donate_interval_spin.setSuffix(" video")
        rules_form.addRow("", platform_row)
        rules_form.addRow("Xác suất comment:", self.donate_probability_spin)
        rules_form.addRow("Cách nhau mỗi:", self.donate_interval_spin)
        layout.addWidget(rules_group)

        fb_group = QGroupBox("Ảnh comment Facebook")
        fb_form = QFormLayout(fb_group)
        self.donate_facebook_image_path_edit = QLineEdit()
        self.donate_facebook_image_path_edit.setPlaceholderText("Ảnh QR donate, ví dụ C:\\path\\qr.png")
        fb_row = QWidget()
        fb_layout = QHBoxLayout(fb_row)
        fb_layout.setContentsMargins(0, 0, 0, 0)
        fb_layout.addWidget(self.donate_facebook_image_path_edit, 1)
        browse_button = QPushButton("Chọn ảnh")
        browse_button.clicked.connect(self._browse_donate_facebook_image)
        fb_layout.addWidget(browse_button)
        fb_form.addRow("Ảnh QR:", fb_row)
        layout.addWidget(fb_group)
        layout.addStretch(1)
        return tab

    def _browse_donate_facebook_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn ảnh QR donate",
            "",
            "Images (*.png *.jpg *.jpeg *.webp);;All files (*.*)",
        )
        if path:
            self.donate_facebook_image_path_edit.setText(path)

    def _apply_donate_settings(self, donate: dict[str, Any]) -> None:
        if not hasattr(self, "donate_enabled_check"):
            return
        self.donate_enabled_check.setChecked(bool(donate.get("enabled", False)))
        self.donate_link_edit.setText(str(donate.get("donate_link") or ""))
        templates = donate.get("templates")
        if isinstance(templates, list) and templates:
            self.donate_templates_edit.setPlainText(
                "\n".join(str(item) for item in templates if str(item).strip())
            )
        else:
            self.donate_templates_edit.setPlainText("\n".join(DEFAULT_DONATE_COMMENT_TEMPLATES))
        platforms = _as_dict(donate.get("platforms"))
        self.donate_metadata_template_edit.setPlainText(
            str(donate.get("metadata_template") or DEFAULT_DONATE_METADATA_TEMPLATE)
        )
        defaults = self._default_promo_placements(
            youtube_comment=bool(platforms.get("youtube", True)),
            facebook_comment=bool(platforms.get("facebook", True)),
            tiktok_comment=bool(platforms.get("tiktok", False)),
        )
        self._apply_promo_placements(
            "donate",
            _as_dict(donate.get("placements")),
            defaults=defaults,
        )
        current = self._collect_promo_placements("donate")
        self.donate_youtube_check.setChecked(bool(current.get("youtube", {}).get("comment", True)))
        self.donate_facebook_check.setChecked(bool(current.get("facebook", {}).get("comment", True)))
        self.donate_tiktok_check.setChecked(bool(current.get("tiktok", {}).get("comment", False)))
        try:
            self.donate_probability_spin.setValue(int(donate.get("probability_percent", 100)))
        except (TypeError, ValueError):
            self.donate_probability_spin.setValue(100)
        try:
            self.donate_interval_spin.setValue(int(donate.get("interval", 1)))
        except (TypeError, ValueError):
            self.donate_interval_spin.setValue(1)
        self.donate_facebook_image_path_edit.setText(str(donate.get("facebook_image_path") or ""))

    def _collect_donate_settings(self) -> dict[str, Any]:
        placements = self._collect_promo_placements("donate")
        return {
            "enabled": self.donate_enabled_check.isChecked(),
            "donate_link": self.donate_link_edit.text().strip(),
            "templates": donate_templates_from_text(self.donate_templates_edit.toPlainText()),
            "metadata_template": self.donate_metadata_template_edit.toPlainText().strip()
            or DEFAULT_DONATE_METADATA_TEMPLATE,
            "placements": placements,
            "platforms": {
                "youtube": bool(placements.get("youtube", {}).get("comment", False)),
                "facebook": bool(placements.get("facebook", {}).get("comment", False)),
                "tiktok": bool(placements.get("tiktok", {}).get("comment", False)),
            },
            "probability_percent": int(self.donate_probability_spin.value()),
            "interval": int(self.donate_interval_spin.value()),
            "facebook_image_path": self.donate_facebook_image_path_edit.text().strip(),
        }

    def _build_proxy_tab(self) -> QWidget:
        """Tab 5: static/rotating proxy settings per platform."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        provider_group = QGroupBox("Nhà cung cấp proxy")
        provider_form = QFormLayout(provider_group)
        self.proxy_enabled_check = QCheckBox("Bật proxy cho đăng bài tự động")
        self.proxy_provider_combo = QComboBox()
        self.proxy_provider_combo.addItem("Proxy VN", "proxy_vn")
        provider_form.addRow("Trạng thái:", self.proxy_enabled_check)
        provider_form.addRow("Nguồn proxy:", self.proxy_provider_combo)
        layout.addWidget(provider_group)

        static_group = QGroupBox("Proxy tĩnh")
        static_form = QFormLayout(static_group)
        self.proxy_static_key_edit = QLineEdit()
        self.proxy_static_key_edit.setEchoMode(QLineEdit.Password)
        self.proxy_static_ids_edit = QLineEdit()
        self.proxy_static_ids_edit.setPlaceholderText("123,456")
        static_form.addRow("API key proxy tĩnh:", self.proxy_static_key_edit)
        static_form.addRow("ID proxy đã chọn:", self.proxy_static_ids_edit)
        layout.addWidget(static_group)

        rotating_group = QGroupBox("Proxy động / proxy xoay")
        rotating_form = QFormLayout(rotating_group)
        self.proxy_rotating_key_edit = QLineEdit()
        self.proxy_rotating_key_edit.setEchoMode(QLineEdit.Password)
        self.proxy_rotating_key_edit.setPlaceholderText("key1,key2,key3")
        rotating_key_row = QWidget()
        rotating_key_layout = QHBoxLayout(rotating_key_row)
        rotating_key_layout.setContentsMargins(0, 0, 0, 0)
        rotating_key_layout.addWidget(self.proxy_rotating_key_edit, 1)
        self.proxy_rotating_add_button = QPushButton("Thêm")
        self.proxy_rotating_add_button.clicked.connect(self._add_rotating_proxy_keys)
        rotating_key_layout.addWidget(self.proxy_rotating_add_button)

        self.proxy_rotating_keys_list = QListWidget()
        self.proxy_rotating_keys_list.setMaximumHeight(92)
        self.proxy_rotating_keys_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        rotating_buttons = QWidget()
        rotating_buttons_layout = QHBoxLayout(rotating_buttons)
        rotating_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self.proxy_rotating_remove_button = QPushButton("Xóa key")
        self.proxy_rotating_remove_button.clicked.connect(self._remove_selected_rotating_proxy_key)
        self.proxy_rotating_edit_button = QPushButton("Sửa key")
        self.proxy_rotating_edit_button.clicked.connect(self._edit_selected_rotating_proxy_key)
        self.proxy_rotating_view_button = QPushButton("Xem key")
        self.proxy_rotating_view_button.clicked.connect(self._view_selected_rotating_proxy_key)
        self.proxy_rotating_test_button = QPushButton("Test key")
        self.proxy_rotating_test_button.clicked.connect(self._test_selected_rotating_proxy_key)
        rotating_buttons_layout.addWidget(self.proxy_rotating_remove_button)
        rotating_buttons_layout.addWidget(self.proxy_rotating_edit_button)
        rotating_buttons_layout.addWidget(self.proxy_rotating_view_button)
        rotating_buttons_layout.addWidget(self.proxy_rotating_test_button)
        rotating_buttons_layout.addStretch(1)
        self.proxy_rotate_policy_combo = QComboBox()
        self.proxy_rotate_policy_combo.addItem("Mỗi job", "per_job")
        self.proxy_rotate_policy_combo.addItem("Mỗi tài khoản", "per_account")
        rotating_form.addRow("Thêm API key:", rotating_key_row)
        rotating_form.addRow("Danh sách key:", self.proxy_rotating_keys_list)
        rotating_form.addRow("Thao tác key:", rotating_buttons)
        rotating_form.addRow("Chính sách đổi proxy:", self.proxy_rotate_policy_combo)
        layout.addWidget(rotating_group)

        assignments_group = QGroupBox("Gán proxy theo nền tảng")
        assignments_form = QFormLayout(assignments_group)
        for platform in ("youtube", "facebook", "tiktok"):
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            mode_combo = self._proxy_mode_combo()
            manual_edit = QLineEdit()
            manual_edit.setPlaceholderText("http://user:pass@host:port")
            setattr(self, f"proxy_{platform}_mode_combo", mode_combo)
            setattr(self, f"proxy_{platform}_manual_edit", manual_edit)
            mode_combo.currentIndexChanged.connect(
                lambda _index, combo=mode_combo, edit=manual_edit: self._sync_proxy_manual_edit_visibility(
                    combo,
                    edit,
                )
            )
            row_layout.addWidget(mode_combo, 0)
            row_layout.addWidget(manual_edit, 1)
            self._sync_proxy_manual_edit_visibility(mode_combo, manual_edit)
            assignments_form.addRow(platform.title() + ":", row)
        layout.addWidget(assignments_group)
        layout.addStretch(1)
        return tab

    @staticmethod
    def _proxy_mode_combo() -> QComboBox:
        combo = QComboBox()
        combo.addItem("Không dùng", "none")
        combo.addItem("Proxy tĩnh", "static")
        combo.addItem("Proxy động", "rotating")
        combo.addItem("Nhập tay", "manual")
        return combo

    @staticmethod
    def _sync_proxy_manual_edit_visibility(mode_combo: QComboBox, manual_edit: QLineEdit) -> None:
        manual_edit.setVisible(str(mode_combo.currentData() or "none") == "manual")

    def _set_rotating_proxy_keys(self, keys: list[str]) -> None:
        if not hasattr(self, "proxy_rotating_keys_list"):
            return
        self.proxy_rotating_keys_list.clear()
        seen: set[str] = set()
        for key in keys:
            clean = str(key or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            item = QListWidgetItem(_mask_proxy_api_key(clean))
            item.setData(Qt.ItemDataRole.UserRole, clean)
            self.proxy_rotating_keys_list.addItem(item)
        if self.proxy_rotating_keys_list.count() > 0:
            self.proxy_rotating_keys_list.setCurrentRow(0)

    def _rotating_proxy_keys(self) -> list[str]:
        keys: list[str] = []
        seen: set[str] = set()
        if hasattr(self, "proxy_rotating_keys_list"):
            for index in range(self.proxy_rotating_keys_list.count()):
                item = self.proxy_rotating_keys_list.item(index)
                key = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    keys.append(key)
        for key in _split_proxy_api_keys(self.proxy_rotating_key_edit.text()):
            if key not in seen:
                seen.add(key)
                keys.append(key)
        return keys

    def _add_rotating_proxy_keys(self) -> None:
        keys = self._rotating_proxy_keys()
        self._set_rotating_proxy_keys(keys)
        self.proxy_rotating_key_edit.clear()

    def _remove_selected_rotating_proxy_key(self) -> None:
        if not hasattr(self, "proxy_rotating_keys_list"):
            return
        row = self.proxy_rotating_keys_list.currentRow()
        if row >= 0:
            self.proxy_rotating_keys_list.takeItem(row)

    def _selected_rotating_proxy_key(self) -> str:
        if not hasattr(self, "proxy_rotating_keys_list"):
            return ""
        item = self.proxy_rotating_keys_list.currentItem()
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _edit_selected_rotating_proxy_key(self) -> None:
        key = self._selected_rotating_proxy_key()
        if not key:
            QMessageBox.warning(self, "Sửa key", "Chọn một API key proxy xoay để sửa.")
            return
        self.proxy_rotating_key_edit.setText(key)
        self._remove_selected_rotating_proxy_key()

    def _view_selected_rotating_proxy_key(self) -> None:
        key = self._selected_rotating_proxy_key()
        if not key:
            QMessageBox.warning(self, "Xem key", "Chọn một API key proxy xoay để xem.")
            return
        QMessageBox.information(self, "API key proxy xoay", key)

    def _test_selected_rotating_proxy_key(self) -> None:
        if not hasattr(self, "proxy_rotating_keys_list"):
            return
        key = self._selected_rotating_proxy_key()
        if not key:
            QMessageBox.warning(self, "Test proxy", "Chọn một API key proxy xoay để test.")
            return
        try:
            proxy = ProxyVnClient(rotating_api_key=key).rotate_proxy().proxy_url
        except Exception as exc:
            logger.warning("Proxy rotating key test failed: %s", exc)
            QMessageBox.warning(self, "Test proxy", f"Không lấy được proxy: {exc}")
            return
        QMessageBox.information(self, "Test proxy", f"Lấy proxy thành công:\n{proxy}")

    def _apply_proxy_settings(self, proxy: dict[str, Any]) -> None:
        if not hasattr(self, "proxy_enabled_check"):
            return
        self.proxy_enabled_check.setChecked(bool(proxy.get("enabled", False)))
        provider = str(proxy.get("provider") or "proxy_vn")
        idx = self.proxy_provider_combo.findData(provider)
        if idx >= 0:
            self.proxy_provider_combo.setCurrentIndex(idx)
        static = _as_dict(proxy.get("static"))
        self.proxy_static_key_edit.setText(str(static.get("api_key") or ""))
        selected_ids = static.get("selected_ids") or []
        if isinstance(selected_ids, list):
            self.proxy_static_ids_edit.setText(",".join(str(value) for value in selected_ids))
        rotating = _as_dict(proxy.get("rotating"))
        raw_keys = rotating.get("api_keys")
        if isinstance(raw_keys, list) and raw_keys:
            self._set_rotating_proxy_keys([str(value) for value in raw_keys])
        else:
            self._set_rotating_proxy_keys(_split_proxy_api_keys(str(rotating.get("api_key") or "")))
        self.proxy_rotating_key_edit.clear()
        policy_idx = self.proxy_rotate_policy_combo.findData(rotating.get("rotate_policy") or "per_job")
        if policy_idx >= 0:
            self.proxy_rotate_policy_combo.setCurrentIndex(policy_idx)
        assignments = _as_dict(proxy.get("assignments"))
        for platform in ("youtube", "facebook", "tiktok"):
            assignment = _as_dict(assignments.get(platform))
            mode_combo = getattr(self, f"proxy_{platform}_mode_combo", None)
            manual_edit = getattr(self, f"proxy_{platform}_manual_edit", None)
            if mode_combo is not None:
                mode_idx = mode_combo.findData(assignment.get("mode") or "none")
                if mode_idx >= 0:
                    mode_combo.setCurrentIndex(mode_idx)
            if manual_edit is not None:
                manual_edit.setText(str(assignment.get("proxy") or ""))
            if mode_combo is not None and manual_edit is not None:
                self._sync_proxy_manual_edit_visibility(mode_combo, manual_edit)

    def _collect_proxy_settings(self) -> dict[str, Any]:
        assignments: dict[str, Any] = {"accounts": {}}
        for platform in ("youtube", "facebook", "tiktok"):
            mode_combo = getattr(self, f"proxy_{platform}_mode_combo")
            manual_edit = getattr(self, f"proxy_{platform}_manual_edit")
            assignments[platform] = {
                "mode": str(mode_combo.currentData() or "none"),
                "proxy": manual_edit.text().strip(),
            }
        rotating_keys = self._rotating_proxy_keys()
        return {
            "enabled": self.proxy_enabled_check.isChecked(),
            "provider": str(self.proxy_provider_combo.currentData() or "proxy_vn"),
            "static": {
                "api_key": self.proxy_static_key_edit.text().strip(),
                "selected_ids": [
                    value.strip()
                    for value in self.proxy_static_ids_edit.text().split(",")
                    if value.strip()
                ],
                "items": [],
            },
            "rotating": {
                "api_key": rotating_keys[0] if rotating_keys else "",
                "api_keys": rotating_keys,
                "rotate_policy": str(self.proxy_rotate_policy_combo.currentData() or "per_job"),
                "last_proxy": "",
            },
            "assignments": assignments,
        }
    def _load_settings(self) -> None:
        """Hydrate every control from AppConfig.ui_tab_settings['auto_publish']."""
        try:
            data = self._store.load().to_dict()
        except Exception:
            logger.exception("Auto Publish: failed to load saved settings")
            return
        if not data:
            return
        self._apply_settings(data)
        self.settings = data

    def _apply_settings(self, data: dict[str, Any]) -> None:
        """Push a previously-saved payload back into the widget tree."""
        sources = _as_dict(data.get("news_sources"))
        for key, block in getattr(self, "news_source_blocks", {}).items():
            saved = _as_dict(sources.get(key))
            if not saved:
                continue
            enabled = bool(saved.get("enabled", True))
            block["enable"].setChecked(enabled)
            wanted = set(saved.get("categories") or [])
            for slug, cb in block["categories"].items():
                cb.setChecked(slug in wanted)

        crawl = _as_dict(data.get("crawl"))
        # Restore the inherit-from-News-Feed toggle. Default for new installs is
        # ON (recommended). Legacy payloads (no flag) default to OFF — keep the
        # custom-source-list behavior they already had.
        if hasattr(self, "inherit_news_feed_radio"):
            inherit_news = bool(crawl.get("inherit_news_feed_sources", not bool(sources)))
            self.inherit_news_feed_radio.setChecked(inherit_news)
            self.custom_news_feed_radio.setChecked(not inherit_news)
            self._on_inherit_news_feed_toggle(inherit_news)
        self._apply_crawl_settings(crawl)

        script = _as_dict(data.get("script"))
        self._apply_script_settings(script)

        video = _as_dict(data.get("video"))
        self._apply_video_settings(video)

        schedule = _as_dict(data.get("schedule"))
        self._account_profiles = {
            str(key): dict(value)
            for key, value in _as_dict(schedule.get("account_profiles")).items()
            if isinstance(value, dict)
        }
        self._apply_schedule_settings(schedule)

        proxy = _as_dict(data.get("proxy"))
        self._apply_proxy_settings(proxy)

        affiliate = _as_dict(data.get("affiliate"))
        self._apply_affiliate_settings(affiliate)

        donate = _as_dict(data.get("donate"))
        self._apply_donate_settings(donate)

    def _apply_crawl_settings(self, crawl: dict[str, Any]) -> None:
        """Hydrate every article-filter control from a saved payload."""
        if not crawl:
            return
        for spin_attr, key in (
            ("crawl_recency_hours_spin", "recency_hours"),
            ("crawl_viral_threshold_spin", "viral_score_threshold"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is None or key not in crawl:
                continue
            try:
                spin.setValue(int(crawl[key]))
            except (TypeError, ValueError):
                pass
        for edit_attr, key in (
            ("crawl_must_keywords_edit", "must_keywords"),
            ("crawl_avoid_keywords_edit", "avoid_keywords"),
        ):
            edit = getattr(self, edit_attr, None)
            if edit is not None and key in crawl:
                edit.setText(str(crawl[key] or ""))
        for combo_attr, key in (
            ("crawl_language_combo", "language"),
            ("crawl_sort_combo", "sort"),
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None and key in crawl:
                idx = combo.findData(crawl[key])
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        for attr, key in (
            ("crawl_require_image_check", "require_image"),
            ("crawl_dedupe_check", "dedupe_by_url"),
            ("crawl_skip_published_check", "skip_already_published"),
            ("crawl_viral_scoring_check", "viral_scoring_enabled"),
            ("crawl_auto_skip_weak_check", "auto_skip_weak_news"),
            ("crawl_viral_ai_check", "viral_ai_filter_enabled"),
        ):
            widget = getattr(self, attr, None)
            if widget is not None and key in crawl:
                widget.setChecked(bool(crawl[key]))

    def _apply_script_settings(self, script: dict[str, Any]) -> None:
        """Hydrate every Script-tab control from a saved payload."""
        if not script:
            if hasattr(self, "inherit_studio_script_radio"):
                self.inherit_studio_script_radio.setChecked(True)
                self._on_inherit_studio_script_toggle(True)
            return
        inherit_script = bool(script.get("inherit_from_studio_script", False))
        if hasattr(self, "inherit_studio_script_radio"):
            self.inherit_studio_script_radio.setChecked(inherit_script)
            self.custom_studio_script_radio.setChecked(not inherit_script)
            self._on_inherit_studio_script_toggle(inherit_script)
        for combo_attr, key in (
            ("script_tone_combo", "tone"),
            ("script_length_combo", "length"),
            ("script_audience_combo", "audience"),
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None and key in script:
                idx = combo.findText(str(script[key]))
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        if hasattr(self, "script_language_combo") and "language" in script:
            idx = self.script_language_combo.findData(script["language"])
            if idx >= 0:
                self.script_language_combo.setCurrentIndex(idx)
        for spin_attr, key in (
            ("script_target_seconds_spin", "target_seconds"),
            ("script_max_words_spin", "max_words"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is not None and key in script:
                try:
                    spin.setValue(int(script[key]))
                except (TypeError, ValueError):
                    pass
        if hasattr(self, "script_temperature_spin") and "temperature" in script:
            try:
                self.script_temperature_spin.setValue(float(script["temperature"]))
            except (TypeError, ValueError):
                pass
        for attr, key in (
            ("include_intro", "include_intro"),
            ("include_hook", "include_hook"),
            ("include_conclusion", "include_conclusion"),
            ("include_cta", "include_cta"),
            ("include_emoji", "include_emoji"),
            ("include_hashtags", "include_hashtags"),
        ):
            widget = getattr(self, attr, None)
            if widget is not None and key in script:
                widget.setChecked(bool(script[key]))
        for edit_attr, key in (
            ("script_must_keywords_edit", "must_keywords"),
            ("script_avoid_keywords_edit", "avoid_keywords"),
            ("script_banned_words_edit", "banned_words"),
        ):
            edit = getattr(self, edit_attr, None)
            if edit is not None and key in script:
                edit.setText(str(script[key] or ""))
        if hasattr(self, "custom_instructions") and "custom_instructions" in script:
            self.custom_instructions.setPlainText(str(script["custom_instructions"] or ""))

    def _apply_video_settings(self, video: dict[str, Any]) -> None:
        if not video:
            # New install: default to inheriting Studio settings.
            if hasattr(self, "inherit_studio_radio"):
                self.inherit_studio_radio.setChecked(True)
                self._on_inherit_toggle(True)
            return
        # Legacy payloads (no flag) keep their existing behavior — custom mode.
        inherit = bool(video.get("inherit_from_studio", False))
        if hasattr(self, "inherit_studio_radio"):
            self.inherit_studio_radio.setChecked(inherit)
            self.custom_video_radio.setChecked(not inherit)
            self._on_inherit_toggle(inherit)
        # ---- format ----
        if hasattr(self, "resolution_combo") and "resolution_label" in video:
            idx = self.resolution_combo.findText(str(video["resolution_label"]))
            if idx >= 0:
                self.resolution_combo.setCurrentIndex(idx)
        if hasattr(self, "resolution_width_spin"):
            try:
                self.resolution_width_spin.setValue(int(video.get("width", 720)))
            except (TypeError, ValueError):
                pass
        if hasattr(self, "resolution_height_spin"):
            try:
                self.resolution_height_spin.setValue(int(video.get("height", 1280)))
            except (TypeError, ValueError):
                pass
        if hasattr(self, "fps_spin") and "fps" in video:
            try:
                self.fps_spin.setValue(int(video["fps"]))
            except (TypeError, ValueError):
                pass
        for combo_attr, key in (
            ("container_combo", "container"),
            ("codec_combo", "codec_label"),
            ("preset_combo", "preset"),
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None and key in video:
                idx = combo.findText(str(video[key]))
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        for spin_attr, key in (
            ("crf_spin", "crf"),
            ("bitrate_spin", "bitrate_kbps"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is not None and key in video:
                try:
                    spin.setValue(int(video[key]))
                except (TypeError, ValueError):
                    pass
        # ---- visuals ----
        for attr, key in (
            ("use_images", "use_images"),
            ("use_stock_images", "use_stock_images"),
            ("use_ai_images", "use_ai_images"),
            ("ken_burns_check", "ken_burns"),
            ("subtitle_enabled", "subtitle_enabled"),
            ("watermark_enabled", "watermark_enabled"),
            ("use_background_music", "background_music"),
            ("duck_music_check", "duck_music"),
        ):
            widget = getattr(self, attr, None)
            if widget is not None and key in video:
                widget.setChecked(bool(video[key]))
        for combo_attr, key in (
            ("image_fit_combo", "image_fit_label"),
            ("transition_combo", "transition"),
            ("subtitle_position_combo", "subtitle_position"),
            ("watermark_position_combo", "watermark_position"),
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None and key in video:
                idx = combo.findText(str(video[key]))
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        for spin_attr, key in (
            ("transition_duration_spin", "transition_duration"),
            ("image_per_segment_spin", "image_per_segment"),
            ("intro_duration_spin", "intro_duration"),
            ("outro_duration_spin", "outro_duration"),
            ("watermark_scale_spin", "watermark_scale_pct"),
            ("watermark_opacity_spin", "watermark_opacity"),
            ("voice_volume_spin", "voice_volume"),
            ("sentence_pause_spin", "sentence_pause"),
            ("bgm_volume_spin", "bgm_volume"),
            ("bgm_fade_spin", "bgm_fade"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is None or key not in video:
                continue
            try:
                spin.setValue(float(video[key]))
            except (TypeError, ValueError):
                pass
        for spin_attr, key in (
            ("subtitle_size_spin", "subtitle_size"),
            ("subtitle_outline_spin", "subtitle_outline"),
            ("subtitle_margin_spin", "subtitle_margin"),
            ("subtitle_max_chars_spin", "subtitle_max_chars"),
            ("voice_speed_spin", "voice_speed"),
            ("voice_pitch_spin", "voice_pitch"),
            ("target_visual_count_spin", "target_visual_count"),
            ("max_web_images_spin", "max_web_images"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is None or key not in video:
                continue
            try:
                spin.setValue(int(video[key]))
            except (TypeError, ValueError):
                pass
        for edit_attr, key in (
            ("subtitle_font_edit", "subtitle_font"),
            ("subtitle_color_edit", "subtitle_color"),
            ("subtitle_outline_color_edit", "subtitle_outline_color"),
            ("intro_path_edit", "intro_path"),
            ("outro_path_edit", "outro_path"),
            ("watermark_path_edit", "watermark_path"),
            ("bgm_path_edit", "bgm_path"),
        ):
            edit = getattr(self, edit_attr, None)
            if edit is not None and key in video:
                edit.setText(str(video[key] or ""))
        # voice + template are data-keyed combos
        if hasattr(self, "voice_combo") and "voice" in video:
            idx = self.voice_combo.findData(video["voice"])
            if idx >= 0:
                self.voice_combo.setCurrentIndex(idx)
        if hasattr(self, "template_combo") and "template" in video:
            idx = self.template_combo.findData(video["template"])
            if idx >= 0:
                self.template_combo.setCurrentIndex(idx)

    def _apply_schedule_settings(self, schedule: dict[str, Any]) -> None:
        if not schedule:
            return
        for spin_attr, key in (
            ("videos_per_account_spin", "videos_per_account"),
            ("publish_interval_spin", "publish_interval"),
            ("concurrent_jobs_spin", "concurrent_jobs"),
            ("platform_offset_minutes_spin", "platform_offset_minutes"),
            ("retry_max_spin", "retry_max"),
            ("retry_initial_delay_spin", "retry_initial_delay"),
        ):
            spin = getattr(self, spin_attr, None)
            if spin is None or key not in schedule:
                continue
            try:
                spin.setValue(int(schedule[key]))
            except (TypeError, ValueError):
                pass
        if hasattr(self, "start_time_edit") and "start_time" in schedule:
            self.start_time_edit.setTime(QTime.fromString(str(schedule["start_time"]), "HH:mm"))
        if hasattr(self, "start_date_edit") and "start_date" in schedule:
            parsed = QDate.fromString(str(schedule["start_date"]), "yyyy-MM-dd")
            if parsed.isValid():
                self.start_date_edit.setDate(parsed)
        if hasattr(self, "end_time_edit") and "end_time" in schedule:
            self.end_time_edit.setTime(QTime.fromString(str(schedule["end_time"]), "HH:mm"))
        for attr, key in (
            ("auto_schedule", "auto_schedule"),
            ("daily_quota_repeat_check", "daily_quota_repeat"),
            ("distribute_evenly", "distribute_evenly"),
            ("avoid_overlap", "avoid_overlap"),
            ("shuffle_order", "shuffle_order"),
            ("dry_run_check", "dry_run"),
            ("auto_delete_rendered_video_check", "auto_delete_rendered_video"),
            ("retry_pause_on_rate_limit", "retry_pause_on_rate_limit"),
            ("notify_on_failure_check", "notify_on_failure"),
        ):
            widget = getattr(self, attr, None)
            if widget is not None and key in schedule:
                widget.setChecked(bool(schedule[key]))
        if hasattr(self, "publish_mode_combo") and "publish_mode" in schedule:
            idx = self.publish_mode_combo.findData(schedule["publish_mode"])
            if idx >= 0:
                self.publish_mode_combo.setCurrentIndex(idx)
        if hasattr(self, "retry_backoff_combo") and "retry_backoff" in schedule:
            idx = self.retry_backoff_combo.findText(str(schedule["retry_backoff"]))
            if idx >= 0:
                self.retry_backoff_combo.setCurrentIndex(idx)
        weekdays = schedule.get("weekdays")
        if isinstance(weekdays, list) and hasattr(self, "weekday_checks"):
            wanted = {int(d) for d in weekdays if isinstance(d, (int, str)) and str(d).lstrip("-").isdigit()}
            for idx, cb in self.weekday_checks.items():
                cb.setChecked(idx in wanted)
        skip_dates = schedule.get("skip_dates")
        if isinstance(skip_dates, list) and hasattr(self, "skip_dates_edit"):
            self.skip_dates_edit.setText(", ".join(str(d) for d in skip_dates))
        # Restore previous account ticks (real selection rebuilds in
        # _refilter_platform_accounts; this just remembers ticks).
        for platform_key, schedule_key in (
            ("youtube", "yt_accounts"),
            ("facebook-reels", "fb_accounts"),
            ("tiktok", "tt_accounts"),
        ):
            previous = _as_dict(schedule.get(schedule_key))
            for account_id, cb in self._account_checkboxes.get(platform_key, {}).items():
                cb.setChecked(bool(previous.get(account_id, False)))

    def _save_settings(self) -> None:
        """Collect every control's value, persist via AppConfig, and accept()."""
        news_sources_payload: dict[str, dict] = {}
        for key, block in self.news_source_blocks.items():
            news_sources_payload[key] = {
                "enabled": block["enable"].isChecked(),
                "categories": [
                    slug for slug, cb in block["categories"].items() if cb.isChecked()
                ],
            }

        # Resolve the actual width/height pixel pair from either a preset or
        # the custom-resolution spinboxes — pipeline always wants integers.
        res_label = self.resolution_combo.currentText()
        if res_label == "Tùy chỉnh":
            width = int(self.resolution_width_spin.value())
            height = int(self.resolution_height_spin.value())
        else:
            try:
                dim = res_label.split(" ")[0]
                width_s, height_s = dim.split("x")
                width, height = int(width_s), int(height_s)
            except Exception:
                width, height = 720, 1280

        codec_label = self.codec_combo.currentText()
        codec_value = codec_label.split(" ")[0]  # libx264 / libx265 / h264_nvenc
        image_fit_label = self.image_fit_combo.currentText()
        image_fit_value = image_fit_label.split(" ")[0]  # cover / contain / stretch

        video_payload: dict[str, Any] = {
            # Render config source — when True, the auto-publish pipeline pulls
            # all render knobs from Video Studio's saved settings instead of the
            # fields below. The fields are still saved so toggling back to
            # custom mode keeps prior tuning.
            "inherit_from_studio": bool(
                getattr(self, "inherit_studio_radio", None)
                and self.inherit_studio_radio.isChecked()
            ),
            # Format
            "resolution_label": res_label,
            "width": width,
            "height": height,
            "fps": int(self.fps_spin.value()),
            "container": self.container_combo.currentText(),
            "codec": codec_value,
            "codec_label": codec_label,
            "crf": int(self.crf_spin.value()),
            "preset": self.preset_combo.currentText(),
            "bitrate_kbps": int(self.bitrate_spin.value()),
            # Visuals
            "use_images": self.use_images.isChecked(),
            "use_stock_images": self.use_stock_images.isChecked(),
            "use_ai_images": self.use_ai_images.isChecked(),
            "web_visual_search": self.use_stock_images.isChecked(),
            "auto_add_web_images": self.use_stock_images.isChecked(),
            "target_visual_count": int(self.target_visual_count_spin.value()),
            "max_web_images": int(self.max_web_images_spin.value()),
            "image_fit": image_fit_value,
            "image_fit_label": image_fit_label,
            "transition": self.transition_combo.currentText(),
            "transition_duration": float(self.transition_duration_spin.value()),
            "ken_burns": self.ken_burns_check.isChecked(),
            "image_per_segment": float(self.image_per_segment_spin.value()),
            # Subtitles
            "subtitle_enabled": self.subtitle_enabled.isChecked(),
            "subtitle_font": self.subtitle_font_edit.text().strip(),
            "subtitle_size": int(self.subtitle_size_spin.value()),
            "subtitle_color": self.subtitle_color_edit.text().strip() or "#FFFFFF",
            "subtitle_outline_color": self.subtitle_outline_color_edit.text().strip() or "#000000",
            "subtitle_outline": int(self.subtitle_outline_spin.value()),
            "subtitle_position": self.subtitle_position_combo.currentText(),
            "subtitle_margin": int(self.subtitle_margin_spin.value()),
            "subtitle_max_chars": int(self.subtitle_max_chars_spin.value()),
            # Intro / outro
            "intro_path": self.intro_path_edit.text().strip(),
            "intro_duration": float(self.intro_duration_spin.value()),
            "outro_path": self.outro_path_edit.text().strip(),
            "outro_duration": float(self.outro_duration_spin.value()),
            # Watermark
            "watermark_enabled": self.watermark_enabled.isChecked(),
            "watermark_path": self.watermark_path_edit.text().strip(),
            "watermark_position": self.watermark_position_combo.currentText(),
            "watermark_scale_pct": float(self.watermark_scale_spin.value()),
            "watermark_opacity": float(self.watermark_opacity_spin.value()),
            # Audio
            "voice": str(self.voice_combo.currentData() or self.voice_combo.currentText()),
            "voice_label": self.voice_combo.currentText(),
            "voice_speed": int(self.voice_speed_spin.value()),
            "voice_pitch": int(self.voice_pitch_spin.value()),
            "voice_volume": float(self.voice_volume_spin.value()),
            "sentence_pause": float(self.sentence_pause_spin.value()),
            "background_music": self.use_background_music.isChecked(),
            "bgm_path": self.bgm_path_edit.text().strip(),
            "bgm_volume": float(self.bgm_volume_spin.value()),
            "bgm_fade": float(self.bgm_fade_spin.value()),
            "duck_music": self.duck_music_check.isChecked(),
            # Template
            "template": str(self.template_combo.currentData() or self.template_combo.currentText()),
            "template_label": self.template_combo.currentText(),
        }

        inherit_news_feed = bool(
            getattr(self, "inherit_news_feed_radio", None)
            and self.inherit_news_feed_radio.isChecked()
        )
        settings = {
            "news_sources": news_sources_payload,
            "inherit_news_feed_sources": inherit_news_feed,
            "crawl": {
                "inherit_news_feed_sources": inherit_news_feed,
                "must_keywords": self.crawl_must_keywords_edit.text().strip(),
                "avoid_keywords": self.crawl_avoid_keywords_edit.text().strip(),
                "require_image": self.crawl_require_image_check.isChecked(),
                "recency_hours": int(self.crawl_recency_hours_spin.value()),
                "language": str(self.crawl_language_combo.currentData() or ""),
                "language_label": self.crawl_language_combo.currentText(),
                "sort": str(self.crawl_sort_combo.currentData() or "newest"),
                "dedupe_by_url": self.crawl_dedupe_check.isChecked(),
                "skip_already_published": self.crawl_skip_published_check.isChecked(),
                "viral_scoring_enabled": self.crawl_viral_scoring_check.isChecked(),
                "auto_skip_weak_news": self.crawl_auto_skip_weak_check.isChecked(),
                "viral_score_threshold": int(self.crawl_viral_threshold_spin.value()),
                "viral_ai_filter_enabled": self.crawl_viral_ai_check.isChecked(),
            },
            "script": {
                # When True, the pipeline pulls script knobs from Studio's
                # ``studio.script.*`` settings instead of the fields below.
                "inherit_from_studio_script": bool(
                    getattr(self, "inherit_studio_script_radio", None)
                    and self.inherit_studio_script_radio.isChecked()
                ),
                "tone": self.script_tone_combo.currentText(),
                "length": self.script_length_combo.currentText(),
                "target_seconds": int(self.script_target_seconds_spin.value()),
                "max_words": int(self.script_max_words_spin.value()),
                "temperature": float(self.script_temperature_spin.value()),
                "language": str(self.script_language_combo.currentData() or "vi"),
                "language_label": self.script_language_combo.currentText(),
                "audience": self.script_audience_combo.currentText(),
                "include_intro": self.include_intro.isChecked(),
                "include_hook": self.include_hook.isChecked(),
                "include_conclusion": self.include_conclusion.isChecked(),
                "include_cta": self.include_cta.isChecked(),
                "include_emoji": self.include_emoji.isChecked(),
                "include_hashtags": self.include_hashtags.isChecked(),
                "must_keywords": self.script_must_keywords_edit.text().strip(),
                "avoid_keywords": self.script_avoid_keywords_edit.text().strip(),
                "banned_words": self.script_banned_words_edit.text().strip(),
                "custom_instructions": self.custom_instructions.toPlainText(),
            },
            "video": video_payload,
            "proxy": self._collect_proxy_settings(),
            "affiliate": self._collect_affiliate_settings(),
            "donate": self._collect_donate_settings(),
            "schedule": {
                "accounts": self._collect_selected_accounts(),
                "account_profiles": dict(self._account_profiles),
                "yt_accounts": self._selection_dict("youtube"),
                "tt_accounts": self._selection_dict("tiktok"),
                "fb_accounts": self._selection_dict("facebook-reels"),
                "videos_per_account": self.videos_per_account_spin.value(),
                "publish_interval": self.publish_interval_spin.value(),
                "concurrent_jobs": int(self.concurrent_jobs_spin.value()),
                "start_date": self.start_date_edit.date().toString("yyyy-MM-dd"),
                "start_time": self.start_time_edit.time().toString("HH:mm"),
                "end_time": self.end_time_edit.time().toString("HH:mm"),
                "auto_schedule": self.auto_schedule.isChecked(),
                "daily_quota_repeat": self.daily_quota_repeat_check.isChecked(),
                "distribute_evenly": self.distribute_evenly.isChecked(),
                "avoid_overlap": self.avoid_overlap.isChecked(),
                "shuffle_order": self.shuffle_order.isChecked(),
                "weekdays": [
                    idx for idx, cb in self.weekday_checks.items() if cb.isChecked()
                ],
                "skip_dates": [
                    s.strip() for s in self.skip_dates_edit.text().split(",") if s.strip()
                ],
                "publish_mode": str(
                    self.publish_mode_combo.currentData() or "auto"
                ),
                "dry_run": self.dry_run_check.isChecked(),
                "auto_delete_rendered_video": self.auto_delete_rendered_video_check.isChecked(),
                "platform_offset_minutes": int(
                    self.platform_offset_minutes_spin.value()
                ),
                "retry_max": int(self.retry_max_spin.value()),
                "retry_initial_delay": int(self.retry_initial_delay_spin.value()),
                "retry_backoff": self.retry_backoff_combo.currentText(),
                "retry_pause_on_rate_limit": self.retry_pause_on_rate_limit.isChecked(),
                "notify_on_failure": self.notify_on_failure_check.isChecked(),
            },
        }

        self.settings = settings

        try:
            self._store.save(AutoPublishSettings.from_dict(settings))
        except Exception:
            logger.exception("Auto Publish: persistence failed")
            QMessageBox.warning(
                self,
                "Cài đặt",
                "Không lưu được cài đặt vào AppConfig. Xem log để biết chi tiết.",
            )
            return

        logger.info("Auto Publish settings persisted (%d top-level keys)", len(settings))
        self.accept()

    def get_settings(self) -> dict:
        """Get the saved settings."""
        return self.settings


class _TestCrawlWorker(QObject):
    """Background worker that fetches an RSS feed and parses sample articles."""

    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, rss_url: str, max_count: int) -> None:
        super().__init__()
        self._rss_url = rss_url
        self._max_count = max_count

    def run(self) -> None:
        try:
            import re
            import urllib.request
            from xml.etree import ElementTree as ET

            request = urllib.request.Request(
                self._rss_url,
                headers={"User-Agent": "Mozilla/5.0 NewsFlow/1.0"},
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                data = response.read()

            root = ET.fromstring(data)
            ns = {
                "media": "http://search.yahoo.com/mrss/",
                "content": "http://purl.org/rss/1.0/modules/content/",
            }
            results: list[dict] = []
            channel = root.find("channel") if root.tag.endswith("rss") else root
            items = channel.findall("item") if channel is not None else []
            for entry in items[: self._max_count]:
                title = (entry.findtext("title") or "").strip()
                url = (entry.findtext("link") or "").strip()
                published = (entry.findtext("pubDate") or "").strip()
                summary = (entry.findtext("description") or "").strip()
                image_url = ""
                enclosure = entry.find("enclosure")
                if enclosure is not None:
                    image_url = enclosure.attrib.get("url", "")
                if not image_url:
                    media = entry.find("media:content", ns)
                    if media is not None:
                        image_url = media.attrib.get("url", "")
                if not image_url and summary:
                    match = re.search(r'<img[^>]+src="([^">]+)"', summary)
                    if match:
                        image_url = match.group(1)
                if summary:
                    summary = re.sub(r"<[^>]+>", "", summary).strip()
                results.append(
                    {
                        "title": title,
                        "url": url,
                        "published_at": published,
                        "summary": summary[:400],
                        "image_url": image_url,
                    }
                )
            self.finished.emit(results)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class _TestScriptWorker(QObject):
    """Background worker that turns a fetched article into a sample video script.

    Builds the AI provider from AppConfig (same factory the workflow runner
    uses) so the test reflects the production path. Falls back to the local
    mock provider when the configured one fails to construct, otherwise the
    user has no feedback at all when their API key is missing.
    """

    finished = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        article: dict,
        *,
        tone: str,
        length: str,
        target_seconds: int,
        max_words: int,
        temperature: float,
        language: str,
        audience: str,
        include_intro: bool,
        include_hook: bool,
        include_conclusion: bool,
        include_cta: bool,
        include_emoji: bool,
        include_hashtags: bool,
        must_keywords: str,
        avoid_keywords: str,
        banned_words: str,
        extra: str,
    ) -> None:
        super().__init__()
        self._article = article
        self._tone = tone
        self._length = length
        self._target_seconds = target_seconds
        self._max_words = max_words
        self._temperature = temperature
        self._language = language
        self._audience = audience
        self._include_intro = include_intro
        self._include_hook = include_hook
        self._include_conclusion = include_conclusion
        self._include_cta = include_cta
        self._include_emoji = include_emoji
        self._include_hashtags = include_hashtags
        self._must_keywords = must_keywords
        self._avoid_keywords = avoid_keywords
        self._banned_words = banned_words
        self._extra = extra

    def run(self) -> None:
        try:
            from app.services.auto_publish.script_generator import ScriptGenerator

            duration = max(15, int(self._target_seconds or 60))

            extras: list[str] = [
                f"Ngôn ngữ: {self._language}",
                f"Đối tượng: {self._audience}",
                f"Tối đa {self._max_words} từ.",
            ]
            if self._include_intro:
                extras.append("Bao gồm phần giới thiệu ngắn ở đầu.")
            if self._include_hook:
                extras.append("Mở đầu bằng câu hook 2-3 giây để giữ người xem.")
            if self._include_conclusion:
                extras.append("Kết bằng một câu tổng kết / takeaway.")
            if self._include_cta:
                extras.append("Kết thúc bằng call-to-action mời subscribe / like.")
            if not self._include_emoji:
                extras.append("Không dùng emoji trong tiêu đề.")
            if self._include_hashtags:
                extras.append("Sinh thêm 5-8 hashtag liên quan ở cuối, prefix HASHTAGS:.")
            if self._must_keywords.strip():
                extras.append(f"Phải nhắc tới các từ: {self._must_keywords.strip()}.")
            if self._avoid_keywords.strip():
                extras.append(f"Tránh nhắc tới: {self._avoid_keywords.strip()}.")
            if self._banned_words.strip():
                extras.append(f"Cấm tuyệt đối: {self._banned_words.strip()}.")
            if self._extra.strip():
                extras.append(self._extra.strip())

            analysis = {
                "description": self._article.get("summary", ""),
                "mood": self._tone,
                "subjects": self._article.get("title", ""),
                "context": " | ".join(extras),
            }
            topic = self._article.get("title") or "Tin tức"
            generator = ScriptGenerator(provider=self._build_provider())
            result = generator.generate_script(
                analysis=analysis,
                topic=topic,
                duration=duration,
                tone=self._tone,
            )
            self.finished.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))

    @staticmethod
    def _build_provider():
        """Resolve the configured AI provider; fall back to LocalMockProvider."""
        try:
            from app.core.config import AppConfig
            from app.providers.custom_ai_provider import CustomAiProvider
            from app.providers.gemini_provider import GeminiProvider
            from app.providers.local_provider import LocalMockProvider
            from app.providers.ninerouter_ai_provider import NineRouterAiProvider
            from app.providers.openai_provider import OpenAiProvider

            cfg = AppConfig.load()
            name = (cfg.ai_provider or "local").strip().lower()
            if name == "ai_9router":
                return NineRouterAiProvider(
                    cfg.secrets.openai_compatible_api_key,
                    base_url=cfg.ninerouter_base_url,
                    model=cfg.ninerouter_model,
                )
            if name == "openai":
                return OpenAiProvider(cfg.secrets.openai_api_key)
            if name == "gemini":
                return GeminiProvider(cfg.secrets.gemini_api_key)
            if name == "custom":
                return CustomAiProvider(cfg.custom_ai_endpoint, cfg.secrets.custom_ai_api_key)
            return LocalMockProvider()
        except Exception:
            from app.providers.local_provider import LocalMockProvider

            return LocalMockProvider()


class _TestRenderWorker(QObject):
    """Render a 5-second sample MP4 from one article using VideoRenderer.

    Pipeline:
      1. Download the article's image to a temp file (or fall back to a solid
         colour title card if the article has no image).
      2. Call ``VideoRenderer.render_slideshow`` with the same width/height the
         user picked in the Video tab.
      3. Emit the output path so the dialog can open it for visual sign-off.
    """

    progress = Signal(str)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        article: dict,
        width: int,
        height: int,
        duration: int,
        template: str,
        voice: str,
    ) -> None:
        super().__init__()
        self._article = article
        self._width = width
        self._height = height
        self._duration = duration
        self._template = template
        self._voice = voice

    def run(self) -> None:
        """Render a 5s sample via the SAME path production uses (RenderService).

        We build a :class:`RenderSpec` from the dialog's current Video tab
        values (or Studio inherit mode, when on) and hand it to the shared
        :class:`RenderService` — same backend, same template surface as a real
        Auto Publish job. If the shared service can't be built (env without
        MoviePy), we fall back to the legacy ``VideoRenderer`` so users still
        get a sample.
        """
        try:
            import asyncio
            import tempfile
            import urllib.request
            from datetime import datetime
            from pathlib import Path as _Path

            from app.core.config import OUTPUT_DIR

            self.progress.emit("Chuẩn bị ảnh...")
            tmp_dir = _Path(tempfile.gettempdir()) / "newsflow_render_test"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            image_path = tmp_dir / f"frame_{datetime.now().strftime('%H%M%S')}.jpg"

            image_url = self._article.get("image_url") or ""
            wrote_image = False
            if image_url:
                try:
                    request = urllib.request.Request(
                        image_url,
                        headers={"User-Agent": "Mozilla/5.0 NewsFlow/1.0"},
                    )
                    with urllib.request.urlopen(request, timeout=15) as resp:
                        image_path.write_bytes(resp.read())
                    wrote_image = True
                except Exception as exc:  # noqa: BLE001
                    self.progress.emit(f"Không tải được ảnh ({exc}), dùng ảnh thay thế.")

            if not wrote_image:
                self._write_placeholder_image(image_path)

            output_dir = OUTPUT_DIR / "auto_publish" / "render_test"
            output_dir.mkdir(parents=True, exist_ok=True)

            try:
                from app.services.auto_publish.render_spec_builder import (
                    build_render_spec,
                )
                from app.services.auto_publish.shared_render_service import (
                    get_shared_render_service,
                )

                self.progress.emit("Đang gọi RenderService...")
                # Drive the test through the production payload so what the
                # user sees here matches what a real job would produce. The
                # dialog hasn't called _save_settings() yet, so we read the
                # current widget state via the snapshot helper.
                ap_video_cfg = self._video_payload_snapshot()
                spec, resolution, warnings = build_render_spec(
                    video_id=abs(hash(datetime.now().isoformat())) % (10**9),
                    images=[image_path],
                    script={
                        "title": self._article.get("title") or "Tin tức",
                        "script": self._article.get("summary") or "",
                    },
                    voice_path=None,
                    voice_duration=float(self._duration),
                    auto_publish_video=ap_video_cfg,
                    output_dir=output_dir,
                )
                for warn in warnings:
                    self.progress.emit(f"âš  {warn}")

                service = get_shared_render_service()
                result = asyncio.run(service.render(spec, resolution=resolution))
                self.finished.emit(str(result.output_path))
                return
            except Exception as exc:  # noqa: BLE001
                self.progress.emit(f"RenderService lỗi ({exc}), thử bản dự phòng...")

            # Fallback: legacy VideoRenderer, only when RenderService isn't usable.
            from app.services.auto_publish.renderer import VideoRenderer

            output_path = (
                output_dir
                / f"test_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
            )
            aspect_ratio = "9:16" if self._height >= self._width else "16:9"
            renderer = VideoRenderer()
            renderer.render_slideshow(
                image_paths=[image_path],
                script={
                    "title": self._article.get("title") or "Tin tức",
                    "script": self._article.get("summary") or "",
                },
                output_path=output_path,
                duration=self._duration,
                aspect_ratio=aspect_ratio,
            )
            self.finished.emit(str(output_path))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))

    def _video_payload_snapshot(self) -> dict:
        """Build a minimal Auto Publish video payload from the worker's args.

        The full dialog snapshot would require a Qt round-trip; for a 5s test
        we only need the knobs that drive RenderSpec — resolution, fps,
        template, voice. The render builder uses sensible defaults for the
        rest.
        """
        return {
            "width": int(self._width),
            "height": int(self._height),
            "fps": 30,
            "template": str(self._template or ""),
            "voice": str(self._voice or ""),
            "container": "mp4",
            "subtitle_enabled": True,
        }

    @staticmethod
    def _write_placeholder_image(path) -> None:
        """Write a tiny solid-colour JPEG placeholder when no image is available."""
        # 16x16 dark-grey JPEG (base64); good enough as a fallback frame so
        # FFmpeg still has something to render.
        import base64

        b64 = (
            "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
            "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
            "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAQABADASIA"
            "AhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEB"
            "AQAAAAAAAAAAAAAAAAAAAAX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCnAB//"
            "2Q=="
        )
        path.write_bytes(base64.b64decode(b64))



