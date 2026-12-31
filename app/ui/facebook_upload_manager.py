from __future__ import annotations

import asyncio
import copy as _copy
import csv
import os
import sys
import uuid
import webbrowser
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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
    QInputDialog,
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

from app.core.config import AppConfig
from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION, normalize_facebook_graph_version
from app.core.i18n import tr
from app.core.facebook_upload_manager import (
    AccountStatus,
    FacebookAccountConfig,
    FacebookUploadPlan,
    ItemStatus,
    JobStatus,
    PostItem,
    PostKind,
    ScheduleRule,
    UploadJob,
    verify_before_upload,
)
from app.core.facebook_news_auto_post import (
    FacebookNewsArticle,
    article_from_mapping,
    create_news_post_items,
    load_news_articles_for_facebook,
)
from app.ui.flow_layout import FlowLayout

MEDIA_FILTER = (
    "Media (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.jpg *.jpeg *.png *.gif *.webp);;"
    "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;"
    "Image (*.jpg *.jpeg *.png *.gif *.webp);;All files (*.*)"
)
FACEBOOK_AUTO_NEWS_SETTINGS_KEY = "facebook_auto_news"

FACEBOOK_ACCOUNT_SETUP_GUIDE = """
╔══════════════════════════════════════════════════════════════════════════════╗
║                                                                              ║
║         HƯỚNG DẪN KẾT NỐI FACEBOOK PAGES VÀO PHẦN MỀM ĐỂ ĐĂNG BÀI          ║
║                                                                              ║
╚══════════════════════════════════════════════════════════════════════════════╝

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 TỔNG QUAN
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✨ Ưu điểm của phần mềm:
   • ĐĂNG NHẬP 1 LẦN → LẤY TẤT CẢ PAGES mà tài khoản của bạn quản lý
   • Không cần nhập token thủ công cho từng Page
   • Mỗi Page sẽ được lưu riêng với token độc lập
   • Có thể đăng bài lên nhiều Pages cùng lúc

⏱️  Thời gian cần thiết: 15-30 phút (lần đầu setup)
🔐 Yêu cầu: Tài khoản Facebook có quyền Admin/Editor trên các Pages cần kết nối


━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🚀 CÁCH 1: KẾT NỐI NHANH (KHUYẾN NGHỊ)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Phù hợp nếu bạn đã có Facebook App sẵn hoặc muốn setup nhanh.

┌────────────────────────────────────────────────────────────────────────────┐
│ BƯỚC 1: TẠO FACEBOOK APP                                                   │
└────────────────────────────────────────────────────────────────────────────┘

1.1. Truy cập: https://developers.facebook.com/apps

1.2. Nhấn nút Create App (Tạo ứng dụng)

1.3. Chọn loại ứng dụng:
     → Business (Doanh nghiệp) - KHUYẾN NGHỊ cho đăng bài thương mại
     → Consumer (Người tiêu dùng) - Cho sử dụng cá nhân

1.4. Điền thông tin:
     • App Name: Đặt tên bất kỳ (VD: Auto Post Manager)
     • App Contact Email: Email của bạn
     • App Purpose: Chọn Yourself or your own business

1.5. Sau khi tạo xong:
     → Vào: Settings > Basic (Cài đặt > Cơ bản)
     → Copy 2 thông tin quan trọng:
        📋 App ID: (dãy số)
        🔐 App Secret: (nhấn Show để xem, sau đó copy)

     ⚠️  LƯU Ý: Giữ App Secret bí mật, không chia sẻ công khai!


┌────────────────────────────────────────────────────────────────────────────┐
│ BƯỚC 2: CẤU HÌNH FACEBOOK LOGIN                                            │
└────────────────────────────────────────────────────────────────────────────┘

2.1. Từ Dashboard của App, tìm mục Add Product (Thêm sản phẩm)

2.2. Chọn Facebook Login → nhấn Set Up (Thiết lập)

2.3. Vào: Facebook Login > Settings (Cài đặt)

2.4. Tìm mục Valid OAuth Redirect URIs và thêm 2 URL sau:

     http://localhost:8765/callback
     http://127.0.0.1:8765/callback

     Giải thích: Đây là địa chỉ mà Facebook sẽ chuyển hướng sau khi đăng nhập

2.5. Kéo xuống dưới và nhấn Save Changes (Lưu thay đổi)


┌────────────────────────────────────────────────────────────────────────────┐
│ BƯỚC 3: YÊU CẦU QUYỀN TRUY CẬP (PERMISSIONS)                                │
└────────────────────────────────────────────────────────────────────────────┘

3.1. Vào: App Review > Permissions and Features

3.2. Tìm và yêu cầu Advanced Access cho các quyền sau:

     ✓ pages_show_list          - Xem danh sách Pages
     ✓ pages_read_engagement    - Đọc tương tác (likes, comments)
     ✓ pages_manage_posts       - Đăng/sửa/xóa bài viết
     ✓ pages_manage_engagement  - Quản lý comments, messages

     (Optional) publish_video    - Nếu cần đăng video

3.3. Facebook sẽ yêu cầu giải thích:
     • Lý do cần quyền: Để tự động đăng bài lên trang Facebook
     • Cách sử dụng: Phần mềm quản lý lịch đăng bài tự động

3.4. Thời gian duyệt: 1-7 ngày
     ⚠️  CHÚ Ý: Trong lúc chờ duyệt, bạn vẫn có thể dùng app ở chế độ Development
              với tài khoản được thêm vào Test Users hoặc có vai trò trong App


┌────────────────────────────────────────────────────────────────────────────┐
│ BƯỚC 4: KẾT NỐI VỚI PHẦN MỀM                                                │
└────────────────────────────────────────────────────────────────────────────┘

4.1. Mở phần mềm này, vào tab Tài khoản (Pages)

4.2. Nhấn nút Kết nối trang Facebook hoặc Thêm tài khoản

4.3. Nhập thông tin App từ Bước 1:
     • Facebook App ID: [paste App ID]
     • Facebook App Secret: [paste App Secret]
     • Graph API Version: v25.0 (hoặc để mặc định)

4.4. Nhấn Đăng nhập OAuth (hoặc Connect)

4.5. Trình duyệt sẽ tự động mở:
     → Đăng nhập tài khoản Facebook của bạn
     → Cho phép ứng dụng truy cập
     → Chọn các Pages muốn kết nối (hoặc chọn Select All)

     💡 MẸO: Chọn tất cả Pages ngay từ đầu, sau này có thể bỏ chọn trong phần mềm

4.6. Sau khi xác nhận:
     ✨ Phần mềm sẽ TỰ ĐỘNG lấy TOÀN BỘ Pages bạn vừa chọn
     ✨ Mỗi Page sẽ hiện trong danh sách với token riêng
     ✨ Sẵn sàng đăng bài ngay lập tức!

4.7. Kiểm tra kết nối:
     → Chọn 1 Page trong danh sách
     → Nhấn Test kết nối hoặc Kiểm tra
     → Nếu hiện ✓ Connected là thành công!


━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔧 CÁCH 2: SỬ DỤNG TOKEN THỦ CÔNG (CHO NGƯỜI DÙNG NÂNG CAO)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Nếu bạn đã có Page Access Token sẵn từ nguồn khác:

1. Vào tab Tài khoản > Nhấn Thêm token thủ công

2. Nhập thông tin:
   • Page ID: (Tìm trong About của Page)
   • Page Access Token: (Long-lived token)

3. Nhấn Lưu và Test kết nối

📝 Cách lấy Page Access Token thủ công:
   → Graph API Explorer: https://developers.facebook.com/tools/explorer
   → Access Token Tool: https://developers.facebook.com/tools/accesstoken


━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
❓ KHẮC PHỤC SỰ CỐ THƯỜNG GẶP
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

⚠️  This app is in Development Mode
   → Giải pháp: Thêm tài khoản của bạn vào App Roles > Administrators/Testers
   → Hoặc: Chuyển App sang chế độ Live (sau khi được duyệt quyền)

⚠️  Redirect URI Mismatch
   → Kiểm tra lại Bước 2.4: URL phải chính xác http://localhost:8765/callback
   → Không có dấu cách, không có ký tự thừa

⚠️  Insufficient permissions
   → Đợi Facebook duyệt quyền (Bước 3)
   → Hoặc dùng tài khoản Test User trong lúc chờ

⚠️  OAuth callback không phản hồi
   → Port 8765 có thể bị chiếm: Tắt các ứng dụng khác đang dùng port này
   → Kiểm tra Firewall có block không

⚠️  Không lấy được danh sách Pages
   → Đảm bảo tài khoản đăng nhập có quyền Admin/Editor trên các Pages
   → Kiểm tra quyền pages_show_list đã được cấp

⚠️  Token hết hạn
   → Page Access Tokens thường có thời hạn 60 ngày
   → Chọn Page trong danh sách > Nhấn Làm mới token để gia hạn


━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
💡 MẸO VÀ LƯU Ý
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

✓ Bạn có thể kết nối NHIỀU tài khoản Facebook khác nhau
  → Mỗi lần đăng nhập sẽ lấy tất cả Pages của tài khoản đó

✓ Nếu thêm Page mới vào tài khoản Facebook sau này:
  → Chỉ cần đăng nhập lại OAuth 1 lần nữa
  → Phần mềm sẽ tự động cập nhật danh sách

✓ Có thể xóa từng Page riêng lẻ khỏi phần mềm:
  → Chọn Page > Nhấn Xóa → Không ảnh hưởng đến Page trên Facebook

✓ Bảo mật:
  → App Secret được lưu local trên máy của bạn
  → Không gửi lên server nào cả
  → Token được mã hóa trong database


━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📚 TÀI LIỆU THAM KHẢO
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

• Facebook Login Documentation:
  https://developers.facebook.com/docs/facebook-login

• Page API Reference:
  https://developers.facebook.com/docs/pages

• Graph API Explorer (for testing):
  https://developers.facebook.com/tools/explorer

• Access Token Debugger:
  https://developers.facebook.com/tools/debug/accesstoken


╔══════════════════════════════════════════════════════════════════════════════╗
║  🎉 Chúc bạn sử dụng phần mềm hiệu quả!                                     ║
║  💬 Có thắc mắc? Liên hệ support hoặc tham khảo docs trong thư mục /docs    ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

ITEM_COLUMN_KEYS = [
    "facebook_manager.col_select",
    "facebook_manager.col_stt",
    "facebook_manager.col_type",
    "facebook_manager.col_file_message",
    "facebook_manager.col_duration",
    "facebook_manager.col_size",
    "facebook_manager.col_status",
    "facebook_manager.col_assigned_page",
    "facebook_manager.col_message",
    "facebook_manager.col_hashtags",
    "facebook_manager.col_schedule",
    "facebook_manager.col_posted_url",
    "facebook_manager.col_action",
]

ACCOUNT_COLUMN_KEYS = [
    "facebook_manager.acc_col_select",
    "facebook_manager.acc_col_account_name",
    "facebook_manager.acc_col_page_name",
    "facebook_manager.acc_col_page_id",
    "facebook_manager.acc_col_token_status",
    "facebook_manager.acc_col_posted_today",
    "facebook_manager.acc_col_daily_limit",
    "facebook_manager.acc_col_last_post",
    "facebook_manager.acc_col_proxy",
    "facebook_manager.acc_col_status",
    "facebook_manager.acc_col_action",
]
STATUS_COLORS = {
    ItemStatus.IMPORTED: QColor("#e5e7eb"),
    ItemStatus.PENDING: QColor("#fef3c7"),
    ItemStatus.ASSIGNED: QColor("#d1fae5"),
    ItemStatus.SCHEDULED: QColor("#dbeafe"),
    ItemStatus.WAITING: QColor("#e0f2fe"),
    ItemStatus.UPLOADING: QColor("#fed7aa"),
    ItemStatus.PROCESSING: QColor("#fde68a"),
    ItemStatus.POSTED: QColor("#bbf7d0"),
    ItemStatus.FAILED: QColor("#fecaca"),
    ItemStatus.SKIPPED: QColor("#ede9fe"),
    ItemStatus.CANCELLED: QColor("#d1d5db"),
}


class FacebookUploadManagerWidget(QWidget):
    """Unified Facebook post manager: post/video/reel rows, page mapping, schedule, queue.

    Mirrors the TikTok manager layout (queue, accounts, schedule, logs, settings)
    but targets Facebook Pages and supports three publish kinds: text/link posts,
    feed videos, and Reels. All assignment/schedule/queue state lives inside
    ``FacebookUploadPlan``; table cells are a projection of that plan so upload
    verification can trust the core mapping.
    """

    _log_requested = Signal(str)
    _error_requested = Signal(str)
    _refresh_requested = Signal()
    _auto_news_comment_scan_done = Signal(object)
    _auto_news_source_refresh_done = Signal(object)
    _queue_run_done = Signal(object)

    def __init__(
        self,
        accounts: Iterable[FacebookAccountConfig] | None = None,
        *,
        owner: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.owner = owner
        self.plan = FacebookUploadPlan(accounts=list(accounts or []))
        self.current_folder = ""
        self._last_selected_item_id = ""
        self._publish_session = None
        self._metadata_clipboard: dict[str, Any] | None = None
        self._auto_news_comment_running = False
        self._auto_news_running = False
        self._auto_news_saved_account_ids: set[str] = set()
        self._auto_news_crawler_service: Any | None = None
        self._auto_news_extraction_stage: Any | None = None
        self._auto_news_feed_settings_manager: Any | None = None
        self._auto_news_source_refresh_running = False
        self._auto_news_comment_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="fb-auto-news-comment",
        )
        self._auto_news_source_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="fb-auto-news-source",
        )
        self._queue_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="fb-publish-queue",
        )
        self._build_ui()
        self._log_requested.connect(self.append_log)
        self._error_requested.connect(self.append_error)
        self._refresh_requested.connect(self.refresh_items)
        self._auto_news_comment_scan_done.connect(self._finish_auto_news_comment_scan)
        self._auto_news_source_refresh_done.connect(self._finish_auto_news_source_refresh)
        self._queue_run_done.connect(self._finish_queue_run)
        self._auto_news_comment_timer = QTimer(self)
        self._auto_news_comment_timer.setInterval(60_000)
        self._auto_news_comment_timer.timeout.connect(self.process_due_auto_news_comments_async)
        self._auto_news_comment_timer.start()
        self._auto_news_cycle_timer = QTimer(self)
        self._auto_news_cycle_timer.setSingleShot(True)
        self._auto_news_cycle_timer.timeout.connect(self._run_auto_news_cycle)
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("facebookUploadManagerTabs")
        root.addWidget(self.tabs, 1)

        self._build_accounts_tab()
        self._build_post_queue_tab()
        self._build_auto_news_tab()
        self._build_schedule_tab()
        self._build_logs_tab()
        self._build_settings_tab()
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update every visible label to the active language."""
        tab_keys = [
            "facebook_manager.tab_pages",
            "facebook_manager.tab_post_queue",
            "facebook_manager.tab_auto_news",
            "facebook_manager.tab_logs",
            "facebook_manager.tab_settings",
        ]
        for index, key in enumerate(tab_keys):
            if index < self.tabs.count():
                self.tabs.setTabText(index, tr(key))

        toolbar_map = {
            "choose_folder_button": "facebook_manager.choose_folder",
            "add_media_button": "facebook_manager.add_files",
            "reload_folder_button": "facebook_manager.reload_folder",
            "pause_button": "facebook_manager.pause",
            "stop_button": "facebook_manager.stop",
            "export_log_button": "facebook_manager.export_log",
        }
        for attr, key in toolbar_map.items():
            button = getattr(self, attr, None)
            if button is not None:
                button.setText(tr(key))

        # start_button + concurrency widgets keep hardcoded VN text — locale
        # files in some installs don't ship the new keys, and the raw key
        # would otherwise leak into the toolbar.
        if hasattr(self, "start_button") and not getattr(self, "_queue_run_active", False):
            self.start_button.setText("Đăng")
        if hasattr(self, "concurrency_label"):
            self.concurrency_label.setText("Số luồng:")
        if hasattr(self, "concurrency_spin"):
            self.concurrency_spin.setToolTip(
                "Số luồng đăng chạy song song. Job xong sẽ tự kéo job kế tiếp vào pool."
            )

        # Filter row.
        self.search_input.setPlaceholderText(tr("facebook_manager.search_placeholder"))
        self.status_filter.setItemText(0, tr("facebook_manager.all_status"))
        self.kind_filter.setItemText(0, tr("facebook_manager.all_types"))
        self.select_all_checkbox.setText(tr("facebook_manager.select_all"))

        # Table headers.
        self.item_table.setHorizontalHeaderLabels([tr(k) for k in ITEM_COLUMN_KEYS])
        self.account_table.setHorizontalHeaderLabels([tr(k) for k in ACCOUNT_COLUMN_KEYS])

        # Pages tab buttons.
        self._reload_pages_button.setText(tr("facebook_manager.reload_pages"))
        self._connect_pages_button.setText(tr("facebook_manager.add_page"))
        self._manual_token_button.setText(tr("facebook_manager.add_manual_token"))
        self._manage_groups_button.setText(tr("facebook_manager.manage_groups"))
        self._sync_schedule_button.setText(tr("facebook_manager.sync_facebook_schedule"))
        self._guide_button.setText(tr("facebook_manager.show_guide"))

        # Schedule tab.
        self.schedule_mode_combo.setItemText(0, tr("facebook_manager.schedule_mode_now"))
        self.schedule_mode_combo.setItemText(1, tr("facebook_manager.schedule_mode_fixed_gap"))
        self.schedule_mode_combo.setItemText(2, tr("facebook_manager.schedule_mode_random_range"))
        self._set_form_labels(
            self._schedule_form,
            [
                "facebook_manager.schedule_field_mode",
                "facebook_manager.schedule_field_start",
                "facebook_manager.schedule_field_end",
                "facebook_manager.schedule_field_gap",
                "facebook_manager.schedule_field_min_gap",
                "facebook_manager.schedule_field_seed",
            ],
        )
        self._schedule_apply_button.setText(tr("facebook_manager.schedule_apply"))

        if hasattr(self, "auto_news_settings_button"):
            self.auto_news_settings_button.setText("Setting")
            self.auto_news_reload_button.setText("Lấy bài báo")
            self.auto_news_start_button.setText(
                "Dừng" if getattr(self, "_auto_news_running", False) else "Bắt đầu"
            )
            self.auto_news_dry_button.setText("Tạo queue")

        # Settings tab.
        self._set_form_labels(
            self._settings_form,
            [
                "facebook_manager.settings_message_template",
                "facebook_manager.settings_hashtag_template",
                "facebook_manager.settings_default_type",
                "facebook_manager.settings_max_retry",
                "facebook_manager.settings_telegram_enabled",
                "facebook_manager.settings_telegram_bot_token",
                "facebook_manager.settings_telegram_chat_id",
            ],
        )
        self._settings_bulk_button.setText(tr("facebook_manager.settings_apply_bulk"))

        # Detail panel.
        self._detail_panel_title.setText(tr("facebook_manager.detail_title"))
        self._set_form_labels(
            self._detail_form,
            [
                "facebook_manager.field_type",
                "facebook_manager.field_page",
                "facebook_manager.field_message",
                "facebook_manager.field_hashtags",
                "facebook_manager.field_link",
                "facebook_manager.field_schedule",
            ],
        )
        self.detail_link_input.setPlaceholderText(tr("facebook_manager.link_placeholder"))
        self._save_detail_button.setText(tr("facebook_manager.save_row_metadata"))
        self._row_log_label.setText(tr("facebook_manager.row_log"))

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
        self.choose_folder_button = self._toolbar_button("choose_folder_button", tr("facebook_manager.choose_folder"))
        self.add_media_button = self._toolbar_button("add_media_button", tr("facebook_manager.add_files"))
        self.add_post_button = self._toolbar_button("add_post_button", "Thêm bài text")
        self.reload_folder_button = self._toolbar_button("reload_folder_button", tr("facebook_manager.reload_folder"))
        self.add_account_button = self._toolbar_button("add_account_button", "Thêm Page")
        self.set_account_button = self._toolbar_button("set_account_button", "Gán Page")
        self.set_kind_button = self._toolbar_button("set_kind_button", "Đặt loại")
        self.set_schedule_button = self._toolbar_button("set_schedule_button", "Hẹn giờ")
        self.build_queue_button = self._toolbar_button("build_queue_button", "Tạo queue")
        self.dry_run_button = self._toolbar_button("dry_run_button", "Kiểm tra")
        # "Đăng" — hardcoded so installs missing the start_running locale key
        # still get readable feedback when the run flips the label.
        self.start_button = self._toolbar_button("start_button", "Đăng")
        self.pause_button = self._toolbar_button("pause_button", tr("facebook_manager.pause"))
        self.stop_button = self._toolbar_button("stop_button", tr("facebook_manager.stop"))
        self.export_log_button = self._toolbar_button("export_log_button", tr("facebook_manager.export_log"))

        # "Số luồng" spinner: caps how many Facebook publishes run in parallel
        # so picking N items doesn't fan out N Graph-API workers at once.
        # Label/tooltip hardcoded — locale files in some installs don't ship
        # the facebook_manager.concurrency_* keys, and we'd rather show the
        # right text than a raw key.
        self.concurrency_label = QLabel("Số luồng:")
        self.concurrency_label.setObjectName("ToolbarFieldLabel")
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setObjectName("facebook_concurrency_spin")
        self.concurrency_spin.setRange(1, 20)
        self.concurrency_spin.setValue(2)
        self.concurrency_spin.setMinimumWidth(64)
        self.concurrency_spin.setToolTip(
            "Số luồng đăng chạy song song. Job xong sẽ tự kéo job kế tiếp vào pool."
        )

        # Group label + spinner in one widget so FlowLayout never wraps the
        # label onto a separate row from its number.
        concurrency_box = QWidget()
        concurrency_box.setObjectName("ToolbarConcurrencyBox")
        concurrency_layout = QHBoxLayout(concurrency_box)
        concurrency_layout.setContentsMargins(0, 0, 0, 0)
        concurrency_layout.setSpacing(6)
        concurrency_layout.addWidget(self.concurrency_label)
        concurrency_layout.addWidget(self.concurrency_spin)

        for button in [
            self.choose_folder_button,
            self.add_media_button,
            self.add_post_button,
            self.reload_folder_button,
            self.add_account_button,
            self.set_account_button,
            self.set_kind_button,
            self.set_schedule_button,
            self.build_queue_button,
            self.dry_run_button,
        ]:
            toolbar.addWidget(button)
        toolbar.addWidget(concurrency_box)
        for button in [
            self.start_button,
            self.pause_button,
            self.stop_button,
            self.export_log_button,
        ]:
            toolbar.addWidget(button)
        layout.addLayout(toolbar)

        # Track whether a publish run is currently active so we can lock controls
        # the user must not change mid-publish (page assignment, item list, etc.).
        self._queue_run_active = False

        self.choose_folder_button.clicked.connect(self.choose_media_folder)
        self.add_media_button.clicked.connect(self.choose_media_files)
        self.add_post_button.clicked.connect(self.add_blank_post)
        self.reload_folder_button.clicked.connect(self.reload_folder)
        self.add_account_button.clicked.connect(self.open_account_manager)
        self.set_account_button.clicked.connect(self.assign_selected_to_current_account)
        self.set_kind_button.clicked.connect(self.apply_kind_from_controls)
        self.set_schedule_button.clicked.connect(self.set_schedule_via_dialog)
        self.build_queue_button.clicked.connect(self.build_queue)
        self.dry_run_button.clicked.connect(self.dry_run)
        self.start_button.clicked.connect(self.start_queue)
        self.pause_button.clicked.connect(self.pause_queue)
        self.stop_button.clicked.connect(self.stop_queue)
        self.export_log_button.clicked.connect(lambda: self.export_log_csv())

        summary = QGridLayout()
        summary.setHorizontalSpacing(14)
        self.current_folder_label = QLabel(tr("facebook_manager.summary_folder", folder="-"))
        self.total_items_label = QLabel(tr("facebook_manager.summary_total", count=0))
        self.assigned_count_label = QLabel(tr("facebook_manager.summary_assigned", assigned=0, total=0))
        self.scheduled_count_label = QLabel(tr("facebook_manager.summary_scheduled", scheduled=0, total=0))
        self.posted_count_label = QLabel(tr("facebook_manager.summary_posted", count=0))
        self.error_count_label = QLabel(tr("facebook_manager.summary_error", count=0))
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
        self.search_input.setPlaceholderText(tr("facebook_manager.search_placeholder"))
        self.status_filter = QComboBox()
        self.status_filter.setObjectName("item_status_filter")
        self.status_filter.addItem(tr("facebook_manager.all_status"), "")
        for status in ItemStatus:
            self.status_filter.addItem(status.value, status.value)
        self.kind_filter = QComboBox()
        self.kind_filter.setObjectName("item_kind_filter")
        self.kind_filter.addItem(tr("facebook_manager.all_types"), "")
        for kind in PostKind:
            self.kind_filter.addItem(kind.value, kind.value)
        self.select_all_checkbox = QCheckBox(tr("facebook_manager.select_all"))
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
        item_header = self.item_table.horizontalHeader()
        item_header.setMinimumSectionSize(60)
        item_header.setStretchLastSection(False)
        item_column_widths = [
            (0, QHeaderView.ResizeMode.Fixed, 50),         # Select
            (1, QHeaderView.ResizeMode.Fixed, 50),         # STT
            (2, QHeaderView.ResizeMode.Fixed, 80),         # Type
            (3, QHeaderView.ResizeMode.Stretch, None),     # File / Message
            (4, QHeaderView.ResizeMode.Fixed, 90),         # Duration
            (5, QHeaderView.ResizeMode.Fixed, 90),         # Size
            (6, QHeaderView.ResizeMode.Fixed, 110),        # Status
            (7, QHeaderView.ResizeMode.Fixed, 150),        # Assigned page
            (8, QHeaderView.ResizeMode.Stretch, None),     # Message
            (9, QHeaderView.ResizeMode.Fixed, 160),        # Hashtags
            (10, QHeaderView.ResizeMode.Fixed, 140),       # Schedule
            (11, QHeaderView.ResizeMode.Stretch, None),    # Posted URL
            (12, QHeaderView.ResizeMode.Fixed, 80),        # Action
        ]
        for index, mode, width in item_column_widths:
            item_header.setSectionResizeMode(index, mode)
            if width is not None:
                item_header.resizeSection(index, width)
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
        self.tabs.addTab(page, tr("facebook_manager.tab_post_queue"))

    def _build_auto_news_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        controls = FlowLayout(hspacing=6, vspacing=6)
        self.auto_news_settings_button = self._toolbar_button(
            "auto_news_settings_button", "Setting"
        )
        self.auto_news_reload_button = self._toolbar_button(
            "auto_news_reload_button", "Lấy bài báo"
        )
        self.auto_news_dry_button = self._toolbar_button(
            "auto_news_dry_button", "Tạo queue"
        )
        self.auto_news_start_button = self._toolbar_button(
            "auto_news_start_button", "Bắt đầu"
        )
        controls.addWidget(self.auto_news_settings_button)
        controls.addWidget(self.auto_news_reload_button)
        controls.addWidget(self.auto_news_dry_button)
        controls.addWidget(self.auto_news_start_button)
        layout.addLayout(controls)

        form = QFormLayout()
        self.auto_news_page_combo = QComboBox()
        self.auto_news_page_combo.setObjectName("auto_news_page_combo")
        self.auto_news_limit_spin = QSpinBox()
        self.auto_news_limit_spin.setObjectName("auto_news_limit_spin")
        self.auto_news_limit_spin.setRange(1, 200)
        self.auto_news_limit_spin.setValue(10)
        self.auto_news_gap_spin = QSpinBox()
        self.auto_news_gap_spin.setObjectName("auto_news_gap_spin")
        self.auto_news_gap_spin.setRange(0, 1440)
        self.auto_news_gap_spin.setValue(30)
        self.auto_news_start_edit = QDateTimeEdit(QDateTime.currentDateTime().addSecs(900))
        self.auto_news_start_edit.setObjectName("auto_news_start_edit")
        self.auto_news_start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.auto_news_publish_kind_combo = QComboBox()
        self.auto_news_publish_kind_combo.setObjectName("auto_news_publish_kind_combo")
        self.auto_news_publish_kind_combo.addItem("Bài viết text/link", PostKind.POST.value)
        self.auto_news_publish_kind_combo.addItem("Bài viết ảnh nếu có ảnh", "photo")
        self.auto_news_publish_kind_combo.addItem("Story ảnh/video", PostKind.STORY.value)
        self.auto_news_include_comment_checkbox = QCheckBox(
            "Comment nội dung bài báo + nguồn/chủ đề/thời gian"
        )
        self.auto_news_include_comment_checkbox.setObjectName(
            "auto_news_include_comment_checkbox"
        )
        self.auto_news_include_comment_checkbox.setChecked(True)
        self.auto_news_fallback_to_post_checkbox = QCheckBox(
            "Không có ảnh thì đăng bài viết thường"
        )
        self.auto_news_fallback_to_post_checkbox.setObjectName(
            "auto_news_fallback_to_post_checkbox"
        )
        self.auto_news_fallback_to_post_checkbox.setChecked(True)
        self.auto_news_use_feed_settings_checkbox = QCheckBox(
            "Lấy theo setting nguồn tin/chủ đề đang tick"
        )
        self.auto_news_use_feed_settings_checkbox.setObjectName(
            "auto_news_use_feed_settings_checkbox"
        )
        self.auto_news_use_feed_settings_checkbox.setChecked(True)
        form.addRow("Page đăng", self.auto_news_page_combo)
        form.addRow("Số bài lấy", self.auto_news_limit_spin)
        form.addRow("Giãn cách mỗi bài (phút)", self.auto_news_gap_spin)
        form.addRow("Bắt đầu lúc", self.auto_news_start_edit)
        form.addRow("Kiểu đăng", self.auto_news_publish_kind_combo)
        form.addRow("", self.auto_news_include_comment_checkbox)
        form.addRow("", self.auto_news_fallback_to_post_checkbox)
        form.addRow("", self.auto_news_use_feed_settings_checkbox)
        self.auto_news_inline_settings = QWidget()
        self.auto_news_inline_settings.setObjectName("auto_news_inline_settings")
        self.auto_news_inline_settings.setLayout(form)
        self.auto_news_inline_settings.hide()
        self.auto_news_setting_summary = QLabel()
        self.auto_news_setting_summary.setObjectName("auto_news_setting_summary")
        self.auto_news_setting_summary.setWordWrap(True)
        layout.addWidget(self.auto_news_setting_summary)

        self.auto_news_pages_table = QTableWidget(0, 4)
        self.auto_news_pages_table.setObjectName("auto_news_pages_table")
        self.auto_news_pages_table.setHorizontalHeaderLabels(
            ["Chọn", "Nick/Page", "Page ID", "Trạng thái"]
        )
        self.auto_news_pages_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.auto_news_pages_table.horizontalHeader().resizeSection(0, 56)
        self.auto_news_pages_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.auto_news_pages_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.auto_news_pages_table.horizontalHeader().resizeSection(2, 160)
        self.auto_news_pages_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.auto_news_pages_table.horizontalHeader().resizeSection(3, 110)
        self.auto_news_pages_table.verticalHeader().setVisible(False)
        self.auto_news_pages_table.setMaximumHeight(132)
        self.auto_news_pages_table.hide()

        self.auto_news_table = QTableWidget(0, 5)
        self.auto_news_table.setObjectName("auto_news_table")
        self.auto_news_table.setHorizontalHeaderLabels(
            ["Tiêu đề", "Nguồn", "Chủ đề", "Thời gian", "Link"]
        )
        self.auto_news_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.auto_news_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.auto_news_table.horizontalHeader().resizeSection(1, 120)
        self.auto_news_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.auto_news_table.horizontalHeader().resizeSection(2, 120)
        self.auto_news_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.auto_news_table.horizontalHeader().resizeSection(3, 150)
        self.auto_news_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.auto_news_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.auto_news_table.setAlternatingRowColors(True)
        layout.addWidget(self.auto_news_table, 1)

        self.auto_news_log_view = QPlainTextEdit()
        self.auto_news_log_view.setObjectName("auto_news_log_view")
        self.auto_news_log_view.setReadOnly(True)
        self.auto_news_log_view.setMinimumHeight(90)
        layout.addWidget(self.auto_news_log_view)

        self.auto_news_settings_button.clicked.connect(self.open_auto_news_settings_dialog)
        self.auto_news_reload_button.clicked.connect(self.load_auto_news_articles)
        self.auto_news_dry_button.clicked.connect(self.create_auto_news_posts)
        self.auto_news_start_button.clicked.connect(self.start_auto_news_posts)
        self._auto_news_articles: list[FacebookNewsArticle] = []
        self._sync_auto_news_page_combo()
        self._load_auto_news_settings()
        self._refresh_auto_news_setting_summary()
        self.tabs.addTab(page, tr("facebook_manager.tab_auto_news"))

    def _build_accounts_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        controls = QHBoxLayout()
        self._reload_pages_button = QPushButton(tr("facebook_manager.reload_pages"))
        self._reload_pages_button.clicked.connect(self.refresh_accounts_from_owner)
        self._connect_pages_button = QPushButton(tr("facebook_manager.add_page"))
        self._connect_pages_button.clicked.connect(self.open_account_manager)
        self._manual_token_button = QPushButton(tr("facebook_manager.add_manual_token"))
        self._manual_token_button.clicked.connect(self.open_manual_page_token_dialog)
        self._manage_groups_button = QPushButton(tr("facebook_manager.manage_groups"))
        self._manage_groups_button.clicked.connect(self.manage_account_groups)
        self._sync_schedule_button = QPushButton(tr("facebook_manager.sync_facebook_schedule"))
        self._sync_schedule_button.clicked.connect(self.sync_last_scheduled_posts)
        self._guide_button = QPushButton(tr("facebook_manager.show_guide"))
        self._guide_button.clicked.connect(self.show_account_guide)
        controls.addWidget(self._reload_pages_button)
        controls.addWidget(self._connect_pages_button)
        controls.addWidget(self._manual_token_button)
        controls.addWidget(self._manage_groups_button)
        controls.addWidget(self._sync_schedule_button)
        controls.addWidget(self._guide_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.account_table = QTableWidget(0, len(ACCOUNT_COLUMN_KEYS))
        self.account_table.setObjectName("account_table")
        self.account_table.setHorizontalHeaderLabels([tr(k) for k in ACCOUNT_COLUMN_KEYS])
        self.account_table.setAlternatingRowColors(True)
        self.account_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.account_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.account_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header = self.account_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)  # Select checkbox
        header.setMinimumSectionSize(150)  # Ensure minimum width for stretched columns
        header.resizeSection(0, 50)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)  # Page ID
        header.resizeSection(3, 120)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)  # Token status
        header.resizeSection(4, 120)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)  # Posted today
        header.resizeSection(5, 140)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)  # Daily limit
        header.resizeSection(6, 130)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)  # Last post time
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)  # Proxy
        header.resizeSection(8, 110)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Fixed)  # Status
        header.resizeSection(9, 100)
        self.account_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.account_table.customContextMenuRequested.connect(self.open_account_context_menu)
        layout.addWidget(self.account_table, 1)
        self._accounts_page = page
        self.tabs.addTab(page, tr("facebook_manager.tab_pages"))

    def _build_schedule_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._schedule_form = QFormLayout()
        form = self._schedule_form
        self.schedule_mode_combo = QComboBox()
        self.schedule_mode_combo.setObjectName("schedule_mode_combo")
        self.schedule_mode_combo.addItem(tr("facebook_manager.schedule_mode_now"), "now")
        self.schedule_mode_combo.addItem(tr("facebook_manager.schedule_mode_fixed_gap"), "fixed_gap")
        self.schedule_mode_combo.addItem("Cách nhau + random", "fixed_gap_random")
        self.schedule_mode_combo.addItem(tr("facebook_manager.schedule_mode_random_range"), "random_range")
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
        self.schedule_random_jitter_spin = QSpinBox()
        self.schedule_random_jitter_spin.setObjectName("schedule_random_jitter_spin")
        self.schedule_random_jitter_spin.setRange(0, 1440)
        self.schedule_random_jitter_spin.setValue(0)
        self.schedule_seed_spin = QSpinBox()
        self.schedule_seed_spin.setObjectName("schedule_seed_spin")
        self.schedule_seed_spin.setRange(0, 999999)
        self.schedule_seed_spin.setValue(0)
        form.addRow(tr("facebook_manager.schedule_field_mode"), self.schedule_mode_combo)
        form.addRow(tr("facebook_manager.schedule_field_start"), self.schedule_start_edit)
        form.addRow(tr("facebook_manager.schedule_field_end"), self.schedule_end_edit)
        form.addRow(tr("facebook_manager.schedule_field_gap"), self.schedule_gap_spin)
        form.addRow("Random thêm tối đa (phút)", self.schedule_random_jitter_spin)
        form.addRow(tr("facebook_manager.schedule_field_min_gap"), self.schedule_min_gap_spin)
        form.addRow(tr("facebook_manager.schedule_field_seed"), self.schedule_seed_spin)
        layout.addLayout(form)
        self._schedule_apply_button = QPushButton(tr("facebook_manager.schedule_apply"))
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
        self.tabs.addTab(page, tr("facebook_manager.tab_logs"))

    def _build_settings_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._settings_form = QFormLayout()
        form = self._settings_form
        self.message_template_input = QLineEdit("{filename}")
        self.message_template_input.setObjectName("message_template_input")
        self.hashtag_template_input = QLineEdit("#facebook")
        self.hashtag_template_input.setObjectName("hashtag_template_input")
        self.default_kind_combo = QComboBox()
        self.default_kind_combo.setObjectName("default_kind_combo")
        for kind in PostKind:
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
        form.addRow(tr("facebook_manager.settings_message_template"), self.message_template_input)
        form.addRow(tr("facebook_manager.settings_hashtag_template"), self.hashtag_template_input)
        form.addRow(tr("facebook_manager.settings_default_type"), self.default_kind_combo)
        form.addRow(tr("facebook_manager.settings_max_retry"), self.max_retry_spin)
        form.addRow(tr("facebook_manager.settings_telegram_enabled"), self.telegram_enabled_checkbox)
        form.addRow(tr("facebook_manager.settings_telegram_bot_token"), self.telegram_bot_token_input)
        form.addRow(tr("facebook_manager.settings_telegram_chat_id"), self.telegram_chat_id_input)
        layout.addLayout(form)
        self._settings_bulk_button = QPushButton(tr("facebook_manager.settings_apply_bulk"))
        self._settings_bulk_button.clicked.connect(self.apply_templates_to_selected)
        layout.addWidget(self._settings_bulk_button)
        layout.addStretch(1)
        self.tabs.addTab(page, tr("facebook_manager.tab_settings"))

    def _detail_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("facebookDetailPanel")
        panel.setMinimumWidth(360)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self._detail_panel_title = QLabel(tr("facebook_manager.detail_title"))
        self._detail_panel_title.setObjectName("panelTitle")
        title = self._detail_panel_title

        scroll_area = QScrollArea()
        scroll_area.setObjectName("facebook_detail_scroll_area")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.preview_label = QLabel(tr("facebook_manager.preview"))
        self.preview_label.setObjectName("media_preview_label")
        self.preview_label.setMinimumHeight(120)
        self.preview_label.setMaximumHeight(150)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_file_label = QLabel(tr("facebook_manager.detail_file_empty"))
        self.detail_file_label.setWordWrap(True)
        self.detail_kind_combo = QComboBox()
        self.detail_kind_combo.setObjectName("detail_kind_combo")
        for kind in PostKind:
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
        self.detail_link_input.setPlaceholderText(tr("facebook_manager.link_placeholder"))
        self.detail_schedule_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.detail_schedule_edit.setObjectName("detail_schedule_edit")
        self.detail_schedule_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.detail_status_label = QLabel(tr("facebook_manager.detail_status_empty"))
        self.detail_item_log = QPlainTextEdit()
        self.detail_item_log.setObjectName("detail_item_log")
        self.detail_item_log.setReadOnly(True)
        self.detail_item_log.setMinimumHeight(96)
        self.detail_item_log.setMaximumHeight(160)
        self.detail_item_log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._save_detail_button = QPushButton(tr("facebook_manager.save_row_metadata"))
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
        form.addRow(tr("facebook_manager.field_type"), self.detail_kind_combo)
        form.addRow(tr("facebook_manager.field_page"), self.detail_account_combo)
        form.addRow(tr("facebook_manager.field_message"), self.detail_message_edit)
        form.addRow(tr("facebook_manager.field_hashtags"), self.detail_hashtag_input)
        form.addRow(tr("facebook_manager.field_link"), self.detail_link_input)
        form.addRow(tr("facebook_manager.field_schedule"), self.detail_schedule_edit)
        layout.addWidget(title)
        content_layout.addWidget(self.preview_label)
        content_layout.addWidget(self.detail_file_label)
        content_layout.addLayout(form)
        content_layout.addWidget(save_detail)
        content_layout.addWidget(self.detail_status_label)
        self._row_log_label = QLabel(tr("facebook_manager.row_log"))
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

    def _default_kind(self) -> PostKind:
        if hasattr(self, "default_kind_combo"):
            return PostKind(str(self.default_kind_combo.currentData() or PostKind.POST.value))
        return PostKind.POST

    def add_media_paths(
        self, paths: Iterable[str | Path], *, kind: PostKind | None = None
    ) -> list[PostItem]:
        existing_paths = {str(Path(item.file_path)) for item in self.plan.items if item.file_path}
        unique_paths = [path for path in paths if str(Path(path)) not in existing_paths]
        added = self.plan.add_items_from_paths(unique_paths, kind=kind)
        start_index = len(self.plan.items) - len(added) + 1
        for index, item in enumerate(added, start=start_index):
            item.status = ItemStatus.PENDING
            item.message = self._render_message_template(item, index)
        if added:
            self.append_log(f"Added {len(added)} media item(s) to Facebook queue.")
        self.refresh_items()
        return added

    def add_blank_post(self) -> PostItem:
        item = self.plan.add_text_post("")
        item.status = ItemStatus.PENDING
        item.message = self._render_message_template(item, len(self.plan.items))
        self.append_log("Added a blank text/link post.")
        self.refresh_items()
        return item

    def scan_folder(
        self, folder: str | Path, *, recursive: bool = False, kind: PostKind | None = None
    ) -> list[PostItem]:
        self.current_folder = str(Path(folder))
        existing = {str(Path(item.file_path)) for item in self.plan.items if item.file_path}
        scanned = [
            item
            for item in FacebookUploadPlan().scan_folder(folder, recursive=recursive, kind=kind)
            if str(Path(item.file_path)) not in existing
        ]
        self.plan.items.extend(scanned)
        for item in scanned:
            item.status = ItemStatus.PENDING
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

    def import_scheduler_excel_file(self, path: str | Path | None = None) -> list[PostItem]:
        if path is None:
            selected, _filter = QFileDialog.getOpenFileName(
                self,
                tr("facebook_manager.import_excel_dialog_title"),
                self.current_folder or str(Path.home()),
                "Excel (*.xlsx)",
            )
            if not selected:
                return []
            path = selected
        from app.core.facebook_scheduler_importer import (
            FacebookSchedulerImportError,
            import_scheduler_workbook,
        )

        try:
            result = import_scheduler_workbook(path)
        except FacebookSchedulerImportError as exc:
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
            "Imported Facebook scheduler workbook: "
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
        self._sync_auto_news_page_combo()
        self._apply_auto_news_saved_account_selection()

    def _sync_auto_news_page_combo(self) -> None:
        combo = getattr(self, "auto_news_page_combo", None)
        if combo is None:
            return
        current = str(combo.currentData() or "")
        prior_checked = set(self._selected_auto_news_account_ids())
        saved_checked = set(getattr(self, "_auto_news_saved_account_ids", set()))
        combo.blockSignals(True)
        combo.clear()
        ready_accounts = [account for account in self.plan.accounts if account.is_ready]
        for account in ready_accounts:
            label = f"{account.page_name or account.account_id} ({account.account_id})"
            combo.addItem(label, account.account_id)
        if current:
            index = combo.findData(current)
            if index >= 0:
                combo.setCurrentIndex(index)
        combo.blockSignals(False)
        table = getattr(self, "auto_news_pages_table", None)
        if table is not None:
            table.setRowCount(len(ready_accounts))
            for row, account in enumerate(ready_accounts):
                checked = (
                    account.account_id in prior_checked
                    or (not prior_checked and account.account_id in saved_checked)
                    or (not prior_checked and account.account_id == str(combo.currentData() or ""))
                )
                table.setItem(row, 0, _check_item(checked))
                table.setItem(row, 1, _item(account.page_name or account.account_id))
                table.setItem(row, 2, _item(account.page_id or account.account_id))
                table.setItem(row, 3, _item(account.status.value))
        self._refresh_auto_news_setting_summary()

    def _selected_auto_news_account_ids(self) -> list[str]:
        table = getattr(self, "auto_news_pages_table", None)
        if table is None:
            current = str(getattr(self, "auto_news_page_combo", QComboBox()).currentData() or "")
            return [current] if current else []
        selected: list[str] = []
        for row in range(table.rowCount()):
            check = table.item(row, 0)
            if check is None or check.checkState() != Qt.CheckState.Checked:
                continue
            id_item = table.item(row, 2)
            page_id = id_item.text() if id_item is not None else ""
            for account in self.plan.accounts:
                if account.is_ready and (account.page_id == page_id or account.account_id == page_id):
                    selected.append(account.account_id)
                    break
        if selected:
            return selected
        current = str(self.auto_news_page_combo.currentData() or "")
        return [current] if current else []

    def _auto_news_config(self, *, allow_load: bool = False) -> Any | None:
        owner_config = getattr(self.owner, "config", None)
        if owner_config is not None and hasattr(owner_config, "ui_tab_settings"):
            return owner_config
        if not allow_load:
            return None
        try:
            return AppConfig.load()
        except Exception:
            return None

    def set_auto_news_services(
        self,
        *,
        crawler_service: Any | None = None,
        extraction_stage: Any | None = None,
        feed_settings_manager: Any | None = None,
    ) -> None:
        if crawler_service is not None:
            self._auto_news_crawler_service = crawler_service
        if extraction_stage is not None:
            self._auto_news_extraction_stage = extraction_stage
        if feed_settings_manager is not None:
            self._auto_news_feed_settings_manager = feed_settings_manager

    def _auto_news_settings_payload(self) -> dict[str, Any]:
        return {
            "account_ids": self._selected_auto_news_account_ids(),
            "limit": int(self.auto_news_limit_spin.value()),
            "gap_minutes": int(self.auto_news_gap_spin.value()),
            "start_time": _qt_datetime(self.auto_news_start_edit).isoformat(timespec="minutes"),
            "publish_kind": str(self.auto_news_publish_kind_combo.currentData() or ""),
            "include_comment": bool(self.auto_news_include_comment_checkbox.isChecked()),
            "fallback_to_post": bool(self.auto_news_fallback_to_post_checkbox.isChecked()),
            "use_feed_settings": bool(self.auto_news_use_feed_settings_checkbox.isChecked()),
        }

    def _save_auto_news_settings(self) -> bool:
        payload = self._auto_news_settings_payload()
        self._auto_news_saved_account_ids = {
            str(account_id) for account_id in payload.get("account_ids", []) if str(account_id)
        }
        config = self._auto_news_config(allow_load=True)
        if config is None:
            return False
        bucket = getattr(config, "ui_tab_settings", None)
        if not isinstance(bucket, dict):
            bucket = {}
            try:
                config.ui_tab_settings = bucket
            except Exception:
                return False
        bucket[FACEBOOK_AUTO_NEWS_SETTINGS_KEY] = payload
        try:
            config.save()
        except Exception:
            return False
        return True

    def _load_auto_news_settings(self) -> bool:
        config = self._auto_news_config(allow_load=True)
        bucket = getattr(config, "ui_tab_settings", None) if config is not None else None
        if not isinstance(bucket, dict):
            return False
        payload = bucket.get(FACEBOOK_AUTO_NEWS_SETTINGS_KEY)
        if not isinstance(payload, dict):
            return False
        self._apply_auto_news_settings_payload(payload)
        return True

    def _apply_auto_news_settings_payload(self, payload: dict[str, Any]) -> None:
        raw_account_ids = payload.get("account_ids", [])
        if isinstance(raw_account_ids, (str, int)):
            raw_account_ids = [raw_account_ids]
        account_ids = [str(account_id) for account_id in raw_account_ids if str(account_id)]
        self._auto_news_saved_account_ids = set(account_ids)
        self._apply_auto_news_saved_account_selection()

        self._set_spin_value_from_payload(self.auto_news_limit_spin, payload.get("limit"))
        self._set_spin_value_from_payload(self.auto_news_gap_spin, payload.get("gap_minutes"))

        start_raw = str(payload.get("start_time") or "").strip()
        if start_raw:
            try:
                self.auto_news_start_edit.setDateTime(QDateTime(datetime.fromisoformat(start_raw)))
            except ValueError:
                pass

        publish_kind = str(payload.get("publish_kind") or "").strip()
        if publish_kind:
            kind_index = self.auto_news_publish_kind_combo.findData(publish_kind)
            if kind_index >= 0:
                self.auto_news_publish_kind_combo.setCurrentIndex(kind_index)

        for checkbox, key in (
            (self.auto_news_include_comment_checkbox, "include_comment"),
            (self.auto_news_fallback_to_post_checkbox, "fallback_to_post"),
            (self.auto_news_use_feed_settings_checkbox, "use_feed_settings"),
        ):
            if key in payload:
                checkbox.setChecked(bool(payload.get(key)))
        self._refresh_auto_news_setting_summary()

    def _apply_auto_news_saved_account_selection(self) -> None:
        account_ids = set(getattr(self, "_auto_news_saved_account_ids", set()))
        if not account_ids:
            return
        target_combo_index = -1
        for account_id in account_ids:
            target_combo_index = self.auto_news_page_combo.findData(account_id)
            if target_combo_index >= 0:
                break
        if target_combo_index >= 0:
            self.auto_news_page_combo.setCurrentIndex(target_combo_index)

        table = getattr(self, "auto_news_pages_table", None)
        if table is None:
            return
        for row in range(table.rowCount()):
            id_item = table.item(row, 2)
            page_id = id_item.text() if id_item is not None else ""
            row_account_id = ""
            for account in self.plan.accounts:
                if account.page_id == page_id or account.account_id == page_id:
                    row_account_id = account.account_id
                    break
            check = table.item(row, 0)
            if check is not None:
                check.setCheckState(
                    Qt.CheckState.Checked
                    if row_account_id in account_ids
                    else Qt.CheckState.Unchecked
                )

    def _set_spin_value_from_payload(self, spin: QSpinBox, raw: Any) -> None:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return
        spin.setValue(max(spin.minimum(), min(spin.maximum(), value)))

    def _auto_news_start_time(self) -> datetime:
        selected = _qt_datetime(self.auto_news_start_edit)
        minimum = datetime.now() + timedelta(minutes=10)
        if selected <= minimum:
            selected = minimum.replace(second=0, microsecond=0)
            self.auto_news_start_edit.setDateTime(QDateTime(selected))
            self._append_auto_news_log(
                f"Giờ bắt đầu đã ở quá khứ/gần hiện tại, tự đẩy lên {selected:%Y-%m-%d %H:%M}."
            )
        return selected

    def _append_auto_news_log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}"
        if hasattr(self, "auto_news_log_view"):
            self.auto_news_log_view.appendPlainText(line)
        self.append_log(f"Auto News: {text}")

    def _refresh_auto_news_setting_summary(self) -> None:
        label = getattr(self, "auto_news_setting_summary", None)
        if label is None:
            return
        account_ids = self._selected_auto_news_account_ids()
        page_names: list[str] = []
        account_by_id = {account.account_id: account for account in self.plan.accounts}
        for account_id in account_ids:
            account = account_by_id.get(account_id)
            if account is not None:
                page_names.append(account.page_name or account.account_id)
        if not page_names:
            current = str(self.auto_news_page_combo.currentText() or "").strip()
            if current:
                page_names.append(current)
        kind = self.auto_news_publish_kind_combo.currentText()
        start_time = _qt_datetime(self.auto_news_start_edit)
        label.setText(
            "Setting: "
            f"{', '.join(page_names) if page_names else 'chưa chọn Page'} | "
            f"{kind} | "
            f"{self.auto_news_limit_spin.value()} bài/page | "
            f"cách {self.auto_news_gap_spin.value()} phút | "
            f"bắt đầu {start_time.strftime('%Y-%m-%d %H:%M')}"
        )

    def open_auto_news_settings_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Setting tự động đăng bài Facebook")
        dialog.setMinimumWidth(760)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()

        pages_table = QTableWidget(0, 4)
        pages_table.setObjectName("auto_news_settings_pages_table")
        pages_table.setHorizontalHeaderLabels(["Chọn", "Nick/Page", "Page ID", "Trạng thái"])
        pages_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        pages_table.horizontalHeader().resizeSection(0, 56)
        pages_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        pages_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        pages_table.horizontalHeader().resizeSection(2, 160)
        pages_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        pages_table.horizontalHeader().resizeSection(3, 110)
        pages_table.verticalHeader().setVisible(False)
        selected_ids = set(self._selected_auto_news_account_ids())
        for row, account in enumerate(self.plan.accounts):
            pages_table.insertRow(row)
            check = QTableWidgetItem("")
            check.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            checked = account.account_id in selected_ids
            if not selected_ids and row == self.auto_news_page_combo.currentIndex():
                checked = True
            check.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            pages_table.setItem(row, 0, check)
            pages_table.setItem(row, 1, _item(account.page_name or account.account_id))
            pages_table.setItem(row, 2, _item(account.page_id or account.account_id))
            pages_table.setItem(row, 3, _item(account.status.value))

        limit_spin = QSpinBox()
        limit_spin.setRange(self.auto_news_limit_spin.minimum(), self.auto_news_limit_spin.maximum())
        limit_spin.setValue(self.auto_news_limit_spin.value())
        gap_spin = QSpinBox()
        gap_spin.setRange(self.auto_news_gap_spin.minimum(), self.auto_news_gap_spin.maximum())
        gap_spin.setValue(self.auto_news_gap_spin.value())
        start_edit = QDateTimeEdit(self.auto_news_start_edit.dateTime())
        start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        kind_combo = QComboBox()
        for index in range(self.auto_news_publish_kind_combo.count()):
            kind_combo.addItem(
                self.auto_news_publish_kind_combo.itemText(index),
                self.auto_news_publish_kind_combo.itemData(index),
            )
        current_kind = self.auto_news_publish_kind_combo.currentData()
        kind_index = kind_combo.findData(current_kind)
        if kind_index >= 0:
            kind_combo.setCurrentIndex(kind_index)
        include_comment = QCheckBox("Sau khi đăng thì comment nội dung bài báo + nguồn/chủ đề/thời gian")
        include_comment.setChecked(self.auto_news_include_comment_checkbox.isChecked())
        fallback_to_post = QCheckBox("Nếu bài không có ảnh thì chuyển về bài viết thường")
        fallback_to_post.setChecked(self.auto_news_fallback_to_post_checkbox.isChecked())
        use_feed_settings = QCheckBox("Lấy theo setting nguồn tin/chủ đề đang tick")
        use_feed_settings.setChecked(self.auto_news_use_feed_settings_checkbox.isChecked())

        layout.addWidget(QLabel("Tài khoản/Page đăng"))
        layout.addWidget(pages_table)
        form.addRow("Kiểu đăng", kind_combo)
        form.addRow("Số bài lấy", limit_spin)
        form.addRow("Giãn cách mỗi bài (phút)", gap_spin)
        form.addRow("Bắt đầu lúc", start_edit)
        form.addRow("", include_comment)
        form.addRow("", fallback_to_post)
        form.addRow("", use_feed_settings)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected_page_ids: list[str] = []
        for row in range(pages_table.rowCount()):
            check = pages_table.item(row, 0)
            if check is None or check.checkState() != Qt.CheckState.Checked:
                continue
            id_item = pages_table.item(row, 2)
            page_id = id_item.text() if id_item is not None else ""
            for account in self.plan.accounts:
                if account.page_id == page_id or account.account_id == page_id:
                    selected_page_ids.append(account.account_id)
                    break
        if selected_page_ids:
            target_index = self.auto_news_page_combo.findData(selected_page_ids[0])
            if target_index >= 0:
                self.auto_news_page_combo.setCurrentIndex(target_index)
        for row in range(self.auto_news_pages_table.rowCount()):
            id_item = self.auto_news_pages_table.item(row, 2)
            page_id = id_item.text() if id_item is not None else ""
            account_id = ""
            for account in self.plan.accounts:
                if account.page_id == page_id or account.account_id == page_id:
                    account_id = account.account_id
                    break
            check = self.auto_news_pages_table.item(row, 0)
            if check is not None:
                check.setCheckState(
                    Qt.CheckState.Checked
                    if account_id in selected_page_ids
                    else Qt.CheckState.Unchecked
                )
        self.auto_news_limit_spin.setValue(limit_spin.value())
        self.auto_news_gap_spin.setValue(gap_spin.value())
        self.auto_news_start_edit.setDateTime(start_edit.dateTime())
        kind_target = self.auto_news_publish_kind_combo.findData(kind_combo.currentData())
        if kind_target >= 0:
            self.auto_news_publish_kind_combo.setCurrentIndex(kind_target)
        self.auto_news_include_comment_checkbox.setChecked(include_comment.isChecked())
        self.auto_news_fallback_to_post_checkbox.setChecked(fallback_to_post.isChecked())
        self.auto_news_use_feed_settings_checkbox.setChecked(use_feed_settings.isChecked())
        self._refresh_auto_news_setting_summary()
        if self._save_auto_news_settings():
            self._append_auto_news_log("Đã lưu setting tự động đăng bài Facebook.")
        else:
            self._append_auto_news_log("Đã áp dụng setting, nhưng chưa ghi được vào file config.")

    def load_auto_news_articles(self, *, candidate_limit: int | None = None) -> list[FacebookNewsArticle]:
        requested_limit = max(1, int(self.auto_news_limit_spin.value()))
        page_count = max(1, len(self._selected_auto_news_account_ids()))
        needed_limit = requested_limit * page_count
        query_limit = max(needed_limit, int(candidate_limit or needed_limit))
        loaded_articles = load_news_articles_for_facebook(
            limit=query_limit,
            use_news_feed_settings=self.auto_news_use_feed_settings_checkbox.isChecked(),
        )
        articles = [
            article if isinstance(article, FacebookNewsArticle) else article_from_mapping(article)
            for article in loaded_articles
        ]
        self._auto_news_articles = articles
        self._refresh_auto_news_table(articles[:needed_limit])
        newest = next((article.published_at for article in articles if article.published_at), None)
        if newest:
            self._append_auto_news_log(
                f"Lấy được {len(articles)} bài báo. Bài mới nhất trong DB: {newest:%Y-%m-%d %H:%M}."
            )
        else:
            self._append_auto_news_log(f"Lấy được {len(articles)} bài báo.")
        return articles

    def _refresh_auto_news_sources_for_auto_news(self) -> int:
        crawler = self._auto_news_crawler_service
        if crawler is None:
            return 0

        async def _crawl() -> int:
            summaries: list[Any] = []
            feed_settings = self._auto_news_feed_settings_manager
            if (
                feed_settings is not None
                and self.auto_news_use_feed_settings_checkbox.isChecked()
            ):
                settings = await feed_settings.load()
                feeds = settings.resolve_feeds() if settings is not None else []
                if not feeds:
                    return 0
                summaries = await crawler.crawl_resolved_feeds(feeds)
            elif hasattr(crawler, "crawl_active_sources"):
                summaries = await crawler.crawl_active_sources()

            created = sum(int(getattr(summary, "created", 0) or 0) for summary in summaries)
            new_ids = [
                article_id
                for summary in summaries
                for article_id in list(getattr(summary, "new_article_ids", []) or [])
                if isinstance(article_id, int)
            ]
            extraction = self._auto_news_extraction_stage
            if extraction is not None:
                try:
                    if new_ids and hasattr(extraction, "extract_ids"):
                        await extraction.extract_ids(new_ids)
                    if hasattr(extraction, "run_pending"):
                        await extraction.run_pending()
                except Exception:
                    pass
            return created

        return int(asyncio.run(_crawl()))

    def _refresh_auto_news_table(self, articles: list[FacebookNewsArticle]) -> None:
        table = getattr(self, "auto_news_table", None)
        if table is None:
            return
        table.setRowCount(len(articles))
        for row, article in enumerate(articles):
            published = (
                article.published_at.strftime("%Y-%m-%d %H:%M") if article.published_at else "-"
            )
            table.setItem(row, 0, _item(article.title))
            table.setItem(row, 1, _item(article.source_name or "-"))
            table.setItem(row, 2, _item(article.category or "-"))
            table.setItem(row, 3, _item(published))
            table.setItem(row, 4, _item(article.url or "-"))

    def create_auto_news_posts_from_articles(
        self,
        articles: Iterable[FacebookNewsArticle | dict[str, Any]],
        *,
        start_immediately: bool = False,
        per_page_limit: int | None = None,
    ) -> list[PostItem]:
        account_ids = self._selected_auto_news_account_ids()
        if not account_ids:
            raise ValueError("Chưa chọn Page để đăng.")
        source_articles = list(articles)
        added: list[PostItem] = []
        publish_kind = self.auto_news_publish_kind_combo.currentData() or PostKind.POST.value
        include_comment = self.auto_news_include_comment_checkbox.isChecked()
        start_time = None if start_immediately else self._auto_news_start_time()
        per_page_limit = max(
            1,
            int(per_page_limit if per_page_limit is not None else self.auto_news_limit_spin.value()),
        )
        used_article_keys: set[str] = set()
        for account_id in account_ids:
            existing_for_page = _auto_news_existing_article_keys(self.plan, account_id)
            page_articles: list[FacebookNewsArticle | dict[str, Any]] = []
            for article in source_articles:
                key = _auto_news_article_key(article)
                if key and key in existing_for_page:
                    continue
                if key and key in used_article_keys:
                    continue
                page_articles.append(article)
                if key:
                    used_article_keys.add(key)
                if len(page_articles) >= per_page_limit:
                    break
            added.extend(
                create_news_post_items(
                    self.plan,
                    page_articles,
                    account_id=account_id,
                    start_time=start_time,
                    gap_minutes=self.auto_news_gap_spin.value(),
                    limit=per_page_limit,
                    publish_kind=publish_kind,
                    include_comment=include_comment,
                )
            )
        if self.auto_news_fallback_to_post_checkbox.isChecked():
            for item in added:
                if item.kind is PostKind.STORY and not item.file_path:
                    item.kind = PostKind.POST
                    item.metadata["publish_surface"] = PostKind.POST.value.lower()
                    item.link = str(item.metadata.get("source_article_url") or "")
                    item.last_error = ""
        if added:
            self.append_log(
                f"Created {len(added)} Facebook news post(s) for {len(account_ids)} page(s)."
            )
        self.refresh_items()
        self._refresh_auto_news_setting_summary()
        return added

    def create_auto_news_posts(
        self,
        *,
        start_immediately: bool = False,
        reload_articles: bool = False,
        per_page_limit: int | None = None,
        show_errors: bool = True,
        refresh_sources: bool = False,
    ) -> list[PostItem]:
        articles = list(getattr(self, "_auto_news_articles", []) or [])
        if start_immediately or reload_articles:
            if refresh_sources:
                try:
                    created = self._refresh_auto_news_sources_for_auto_news()
                except Exception as exc:
                    self._append_auto_news_log(
                        f"Crawl bài mới thất bại, sẽ dùng DB hiện có: {exc}"
                    )
                else:
                    self._append_auto_news_log(
                        f"Đã refresh nguồn tin trước khi đăng: {created} bài mới."
                    )
            requested = max(
                1,
                int(per_page_limit if per_page_limit is not None else self.auto_news_limit_spin.value()),
            )
            page_count = max(1, len(self._selected_auto_news_account_ids()))
            requested_total = requested * page_count
            existing_auto_news = sum(
                1 for item in self.plan.items if item.metadata.get("auto_news_post")
            )
            articles = self.load_auto_news_articles(
                candidate_limit=max(requested_total * 10, requested_total + existing_auto_news, 50)
            )
        if not articles:
            articles = self.load_auto_news_articles()
        try:
            added = self.create_auto_news_posts_from_articles(
                articles,
                start_immediately=start_immediately,
                per_page_limit=per_page_limit,
            )
        except Exception as exc:
            self.append_error(f"Auto News loi: {exc}")
            if show_errors:
                QMessageBox.warning(self, "Auto News Posts", str(exc))
            return []
        if not added:
            self._append_auto_news_log(
                "Không có bài mới chưa trùng trong danh sách hiện tại; bỏ qua queue cũ."
            )
            return []
        self.build_queue([item.item_id for item in added], allow_fanout=False)
        if start_immediately:
            self._append_auto_news_log(f"Đã tạo {len(added)} bài đăng để đăng ngay.")
        else:
            self._append_auto_news_log(f"Đã tạo {len(added)} bài đăng và đưa vào queue.")
        return added

    def start_auto_news_posts(self) -> None:
        if self._auto_news_running:
            self.stop_auto_news_posts()
            return
        if not self._selected_auto_news_account_ids():
            self.append_error("Auto News loi: Chưa chọn Page để đăng.")
            QMessageBox.warning(self, "Auto News Posts", "Chưa chọn Page để đăng.")
            return
        self._save_auto_news_settings()
        self._set_auto_news_running(True)
        self._append_auto_news_log(
            "Đã bật tự động đăng: mỗi chu kỳ sẽ lấy bài mới nhất theo setting nguồn tin/chủ đề."
        )
        self._run_auto_news_cycle()

    def stop_auto_news_posts(self) -> None:
        if self._auto_news_cycle_timer.isActive():
            self._auto_news_cycle_timer.stop()
        if self._auto_news_running:
            self._append_auto_news_log("Đã dừng tự động đăng bài Facebook.")
        self._set_auto_news_running(False)

    def _run_auto_news_cycle(self) -> None:
        if not self._auto_news_running:
            return
        if self._auto_news_source_refresh_running:
            self._append_auto_news_log("Đang lấy bài mới, sẽ không mở thêm chu kỳ song song.")
            return
        if getattr(self, "_queue_run_active", False):
            self._append_auto_news_log("Queue đang đăng, sẽ thử lấy bài mới ở chu kỳ kế tiếp.")
            self._schedule_next_auto_news_cycle()
            return
        self._auto_news_source_refresh_running = True
        self._append_auto_news_log("Đang refresh nguồn tin ở nền trước khi đăng.")
        future = self._auto_news_source_executor.submit(
            self._refresh_auto_news_sources_for_auto_news
        )
        future.add_done_callback(self._auto_news_source_refresh_done.emit)

    def _finish_auto_news_source_refresh(self, future: Future) -> None:
        self._auto_news_source_refresh_running = False
        if not self._auto_news_running:
            return
        try:
            created = int(future.result())
        except Exception as exc:
            self._append_auto_news_log(f"Crawl bài mới thất bại, sẽ dùng DB hiện có: {exc}")
        else:
            self._append_auto_news_log(f"Đã refresh nguồn tin trước khi đăng: {created} bài mới.")
        added = self.create_auto_news_posts(
            start_immediately=True,
            reload_articles=True,
            per_page_limit=1,
            show_errors=False,
            refresh_sources=False,
        )
        if added:
            self._append_auto_news_log(
                f"Chu kỳ mới: đã lấy {len(added)} bài mới nhất chưa trùng và đăng ngay."
            )
            self.tabs.setCurrentWidget(self.tabs.widget(1))
            self.start_queue(publish=True, rebuild=False)
        else:
            self._append_auto_news_log("Chu kỳ mới: chưa có bài mới chưa trùng để đăng.")
        self._schedule_next_auto_news_cycle()

    def _schedule_next_auto_news_cycle(self) -> None:
        if not self._auto_news_running:
            return
        minutes = max(1, int(self.auto_news_gap_spin.value()))
        self._auto_news_cycle_timer.start(minutes * 60_000)
        next_time = datetime.now() + timedelta(minutes=minutes)
        self._append_auto_news_log(
            f"Lần lấy bài mới tiếp theo dự kiến lúc {next_time:%Y-%m-%d %H:%M}."
        )

    def _set_auto_news_running(self, active: bool) -> None:
        self._auto_news_running = bool(active)
        button = getattr(self, "auto_news_start_button", None)
        if button is not None:
            button.setText("Dừng" if active else "Bắt đầu")

    def refresh_accounts_from_owner(self) -> None:
        if self.owner is None:
            self.refresh_accounts()
            return
        accounts: list[FacebookAccountConfig] = []
        seen: set[str] = set()
        if hasattr(self.owner, "cached_social_accounts"):
            for account in self.owner.cached_social_accounts("facebook"):
                config = _coerce_account(account)
                self._merge_owner_secret(config, raw_account=account)
                accounts.append(config)
                seen.add(config.account_id)
        if hasattr(self.owner, "cached_vault_accounts"):
            for account_id in self.owner.cached_vault_accounts("facebook"):
                if account_id not in seen:
                    payload = self._owner_facebook_secret(account_id)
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
        """Show Facebook account setup guide dialog."""
        dialog = self.create_facebook_account_guide_dialog()
        dialog.exec()

    def create_facebook_account_guide_dialog(self) -> QDialog:
        """Create the Facebook account guide dialog matching YouTube style."""
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("facebook_manager.account_guide_title"))
        dialog.setMinimumSize(760, 620)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        title = QLabel(tr("facebook_manager.account_guide_title"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        guide_text = QPlainTextEdit()
        guide_text.setObjectName("facebook_account_guide_text")
        guide_text.setReadOnly(True)
        guide_text.setPlainText(FACEBOOK_ACCOUNT_SETUP_GUIDE)
        guide_text.setMinimumHeight(480)
        layout.addWidget(guide_text, 1)

        actions = QHBoxLayout()
        copy_button = QPushButton(tr("facebook_manager.copy_guide"))
        copy_button.setObjectName("facebook_account_guide_copy_button")
        copy_button.clicked.connect(lambda: self.copy_facebook_account_guide(guide_text.toPlainText()))
        close_button = QPushButton(tr("facebook_manager.close_guide"))
        close_button.clicked.connect(dialog.accept)
        actions.addStretch(1)
        actions.addWidget(copy_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        return dialog

    def copy_facebook_account_guide(self, text: str | None = None) -> None:
        """Copy Facebook account guide to clipboard."""
        from PySide6.QtWidgets import QApplication
        payload = text if text is not None else FACEBOOK_ACCOUNT_SETUP_GUIDE
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(payload)
        self.append_log("Copied Facebook account setup guide to clipboard.")

    def open_account_manager(self) -> None:
        if self.owner is not None and hasattr(self.owner, "open_account_manager"):
            self.owner.open_account_manager("facebook-reels")
            self.refresh_accounts_from_owner()
            return
        try:
            from app.core.accounts.account_manager import AccountManager
            from app.ui.social_accounts_dialog import PlatformAccountDialog
        except Exception as exc:
            self.append_error(f"Cannot open Facebook account manager: {exc}")
            return
        manager = getattr(self.owner, "account_manager", None) or AccountManager()
        dialog = PlatformAccountDialog(manager, "facebook-reels", parent=self)
        dialog.account_changed.connect(self.refresh_accounts_from_owner)
        dialog.exec()
        self.refresh_accounts_from_owner()

    def open_manual_page_token_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Add Facebook Page token")
        dialog.setMinimumWidth(520)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        page_id_input = QLineEdit()
        page_id_input.setPlaceholderText("Facebook Page ID")
        page_name_input = QLineEdit()
        page_name_input.setPlaceholderText("Optional display name")
        token_input = QLineEdit()
        token_input.setEchoMode(QLineEdit.EchoMode.Password)
        token_input.setPlaceholderText("Page access token")
        graph_version_input = QLineEdit(FACEBOOK_GRAPH_VERSION)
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
            QMessageBox.warning(self, "Facebook Page token", "Page ID and Page access token are required.")
            return
        try:
            from app.core.accounts.account_manager import AccountManager

            manager = getattr(self.owner, "account_manager", None) or AccountManager()
            provider = manager.provider("facebook-reels")
            save = getattr(provider, "save_manual_page_token")
            account = save(
                page_id=page_id,
                page_access_token=token,
                page_name=page_name_input.text().strip(),
                graph_version=normalize_facebook_graph_version(graph_version_input.text()),
            )
        except Exception as exc:
            self.append_error(f"Facebook Page token check failed: {exc}")
            QMessageBox.warning(self, "Facebook Page token", str(exc))
            return
        self.append_log(f"Connected Facebook Page: {getattr(account, 'display_name', page_id)}")
        self.refresh_accounts_from_owner()

    def sync_last_scheduled_posts(self) -> int:
        from app.core.facebook_publisher import FacebookPublishError, fetch_last_scheduled_post_time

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
            except FacebookPublishError as exc:
                self.append_error(f"Cannot sync Facebook schedule for {account.page_name}: {exc}")
                continue
            if latest is not None:
                account.last_post_at = latest
                changed += 1
        self.append_log(f"Synced Facebook scheduled post anchor for {changed} page(s).")
        self.refresh_accounts()
        return changed

    def _merge_owner_secret(self, config: FacebookAccountConfig, *, raw_account: Any | None = None) -> None:
        payload = self._owner_facebook_secret(config.account_id)
        if not payload and raw_account is not None and bool(getattr(raw_account, "is_default", False)):
            payload = self._owner_facebook_secret("default")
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
            config.graph_version = normalize_facebook_graph_version(payload.get("graph_version"))
        if config.access_token and config.page_id and config.status is AccountStatus.NEED_LOGIN:
            config.status = AccountStatus.READY

    def manage_account_groups(self) -> None:
        """Manage account groups - organize Facebook pages into groups."""
        from PySide6.QtWidgets import QMessageBox
        
        QMessageBox.information(
            self,
            tr("facebook_manager.group_dialog_title"),
            "Group management feature coming soon!\n\n"
            "This will allow you to:\n"
            "? Create and organize page groups\n"
            "? Assign pages to specific groups\n"
            "? Filter pages by group\n"
            "? Bulk operations on groups",
        )

    def _owner_facebook_secret(self, account_id: str) -> dict[str, Any]:
        owner = getattr(self, "owner", None)
        loader = getattr(owner, "load_facebook_account_secret", None)
        if callable(loader):
            payload = loader(account_id)
            return payload if isinstance(payload, dict) else {}
        vault = getattr(owner, "vault", None) or getattr(owner, "legacy_vault", None)
        load_account = getattr(vault, "load_account", None)
        if callable(load_account):
            try:
                payload = load_account("facebook-reels", account_id)
            except Exception:
                return {}
            return payload if isinstance(payload, dict) else {}
        return {}

    def add_placeholder_account(self) -> None:
        next_index = len(self.plan.accounts) + 1
        account = FacebookAccountConfig(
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

    def select_all_visible_items(self) -> int:
        """Tick checkbox + chọn dòng cho mọi bài đang hiển thị (sau filter)."""
        count = 0
        selection_model = self.item_table.selectionModel()
        selection_model.clearSelection()
        for row in range(self.item_table.rowCount()):
            if self.item_table.isRowHidden(row):
                continue
            item = self.item_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
            self.item_table.selectRow(row)
            count += 1
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(True)
            self.select_all_checkbox.blockSignals(False)
        self.append_log(f"Đã chọn {count} bài hiển thị.")
        return count

    def deselect_all_items(self) -> int:
        """Bỏ tick toàn bộ và xoá selection."""
        count = 0
        for row in range(self.item_table.rowCount()):
            item = self.item_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                count += 1
                item.setCheckState(Qt.CheckState.Unchecked)
        self.item_table.selectionModel().clearSelection()
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(False)
            self.select_all_checkbox.blockSignals(False)
        self.append_log(f"Đã bỏ chọn {count} bài.")
        return count

    def check_highlighted_rows(self) -> int:
        """Tick checkbox cho các dòng đang bôi đen."""
        rows = sorted({index.row() for index in self.item_table.selectionModel().selectedRows()})
        count = 0
        for row in rows:
            item = self.item_table.item(row, 0)
            if item and item.checkState() != Qt.CheckState.Checked:
                item.setCheckState(Qt.CheckState.Checked)
                count += 1
        self.append_log(f"Đã chọn {count} dòng đang bôi đen.")
        return count

    def uncheck_highlighted_rows(self) -> int:
        """Bỏ tick checkbox cho các dòng đang bôi đen."""
        rows = sorted({index.row() for index in self.item_table.selectionModel().selectedRows()})
        count = 0
        for row in rows:
            item = self.item_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                item.setCheckState(Qt.CheckState.Unchecked)
                count += 1
        self.append_log(f"Đã bỏ chọn {count} dòng đang bôi đen.")
        return count

    def invert_item_selection(self) -> int:
        """Đảo trạng thái checkbox trên toàn bảng."""
        count = 0
        for row in range(self.item_table.rowCount()):
            item = self.item_table.item(row, 0)
            if not item:
                continue
            new_state = (
                Qt.CheckState.Unchecked
                if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            item.setCheckState(new_state)
            count += 1
        self.append_log("Đã đảo chọn toàn bộ danh sách.")
        return count

    def select_items_by_status(self, status: ItemStatus) -> int:
        """Tick checkbox cho mọi bài có status trùng khớp."""
        ids = {item.item_id for item in self.plan.items if item.status is status}
        count = 0
        for row in range(self.item_table.rowCount()):
            id_item = self.item_table.item(row, 3)
            if not id_item:
                continue
            item_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "")
            if item_id in ids:
                check_item = self.item_table.item(row, 0)
                if check_item:
                    check_item.setCheckState(Qt.CheckState.Checked)
                self.item_table.selectRow(row)
                count += 1
        self.append_log(f"Đã chọn {count} bài có trạng thái {status.value}.")
        return count

    def select_items_by_account(self, account_id: str) -> int:
        """Tick checkbox cho mọi bài có trang được gán trùng khớp."""
        wanted = str(account_id or "")
        count = 0
        for row in range(self.item_table.rowCount()):
            id_item = self.item_table.item(row, 3)
            if not id_item:
                continue
            item_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "")
            post = next((p for p in self.plan.items if p.item_id == item_id), None)
            if post is None:
                continue
            assigned = str(post.assigned_account_id or "")
            if (wanted == "" and not assigned) or assigned == wanted:
                check_item = self.item_table.item(row, 0)
                if check_item:
                    check_item.setCheckState(Qt.CheckState.Checked)
                self.item_table.selectRow(row)
                count += 1
        self.append_log(f"Đã chọn {count} bài thuộc trang {wanted or '(chưa gán)'}.")
        return count

    def assign_selected_to_current_account(self) -> int:
        selected_accounts = self._selected_account_ids_for_fanout()
        if len(selected_accounts) > 1:
            ids = self.selected_item_ids() or [item.item_id for item in self.plan.items]
            changed = self.plan.fanout_items_to_accounts(ids, selected_accounts)
            self.append_log(
                f"Fan-out {changed} Facebook mapping(s) for {len(selected_accounts)} page(s)."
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

    def apply_kind_to_selected(self, kind: PostKind) -> int:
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
        elif mode == "fixed_gap_random":
            seed_value = self.schedule_seed_spin.value()
            rule = ScheduleRule.fixed_gap_random(
                start,
                gap_minutes=self.schedule_gap_spin.value(),
                random_jitter_minutes=self.schedule_random_jitter_spin.value(),
                seed=seed_value if seed_value else None,
            )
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

    def apply_fixed_gap_random_schedule_to_selected(
        self,
        start: str | datetime,
        *,
        gap_minutes: int,
        random_jitter_minutes: int,
        seed: int | None = None,
    ) -> int:
        start_dt = _parse_datetime(start)
        return self.apply_schedule_to_selected(
            ScheduleRule.fixed_gap_random(
                start_dt,
                gap_minutes=gap_minutes,
                random_jitter_minutes=random_jitter_minutes,
                seed=seed,
            )
        )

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
        item.kind = PostKind(str(self.detail_kind_combo.currentData() or PostKind.POST.value))
        item.message = self.detail_message_edit.toPlainText().strip()
        item.hashtags = _split_hashtags(self.detail_hashtag_input.text())
        item.link = self.detail_link_input.text().strip()
        item.schedule_time = _qt_datetime(self.detail_schedule_edit)
        if item.assigned_account_id and item.schedule_time:
            item.status = ItemStatus.SCHEDULED
        elif item.assigned_account_id:
            item.status = ItemStatus.ASSIGNED
        else:
            item.status = ItemStatus.PENDING
        item.log.append(f"Metadata saved at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    # ----- queue control -------------------------------------------------

    def build_queue(
        self,
        item_ids: Iterable[str] | None = None,
        *,
        allow_fanout: bool = True,
    ) -> list[UploadJob]:
        account_ids = self._selected_account_ids_for_fanout()
        target_item_ids = list(item_ids or self.selected_item_ids() or [item.item_id for item in self.plan.items])
        if allow_fanout and len(account_ids) > 1:
            changed = self.plan.fanout_items_to_accounts(target_item_ids, account_ids)
            if changed:
                self.append_log(
                    f"Fan-out {len(target_item_ids)} item(s) to {len(account_ids)} Facebook page(s)."
                )
                if item_ids is None:
                    target_item_ids = [item.item_id for item in self.plan.items]
        jobs = self.plan.build_queue(target_item_ids)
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

    def start_queue(self, *, publish: bool | None = None, rebuild: bool = True) -> Any:
        if publish is not False:
            self.process_due_auto_news_comments_async()
        if rebuild and (len(self._selected_account_ids_for_fanout()) > 1 or not self.plan.jobs):
            self.build_queue()
        result = self.plan.dry_run()
        if not result.ok:
            self.append_error("Start blocked by preflight errors.")
            QMessageBox.warning(self, tr("facebook_manager.preflight"), result.summary or tr("facebook_manager.queue_has_errors"))
            return result

        items = self.plan.item_by_id
        accounts = self.plan.account_by_id

        # First pass: verify everything and build the publish work-list. We
        # don't dispatch publishes inline here so the bounded pool below can
        # control how many run at the same time.
        publishable: list[tuple[UploadJob, PostItem, FacebookAccountConfig]] = []
        for job in self.plan.jobs:
            item = items.get(job.item_id)
            account = accounts.get(job.account_id)
            if item is None or account is None:
                continue
            verify = verify_before_upload(job, item, account)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                item.status = ItemStatus.FAILED
                item.last_error = verify.message
                continue
            should_publish = publish if publish is not None else bool(account.access_token)
            if should_publish:
                publishable.append((job, item, account))
                continue
            job.status = JobStatus.WAITING
            item.status = ItemStatus.WAITING
            item.log.append("Verified mapping and ready for upload worker.")

        if publishable:
            slots = self._current_concurrency()
            self.append_log(
                f"Publishing {len(publishable)} Facebook job(s) — chạy tối đa {slots} luồng."
            )
            self._set_queue_run_active(True)
            future = self._queue_executor.submit(
                self._run_publishable_jobs, publishable, slots
            )
            future.add_done_callback(self._queue_run_done.emit)
            self.refresh_items()
            return result

        self._log_queue_completion()
        self.refresh_items()
        return result

    def _run_publishable_jobs(
        self,
        publishable: list[tuple[UploadJob, PostItem, FacebookAccountConfig]],
        slots: int,
    ) -> None:
        if slots <= 1:
            for job, item, account in publishable:
                self._publish_job(job, item, account)
            return

        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=slots) as pool:
            futures = [
                pool.submit(self._publish_job, job, item, account)
                for job, item, account in publishable
            ]
            for future in as_completed(futures):
                exc = future.exception()
                if exc is not None:
                    self._error_requested.emit(f"Publish worker crashed: {exc}")

    def _finish_queue_run(self, future: Future) -> None:
        try:
            future.result()
        except Exception as exc:
            self.append_error(f"Publish queue crashed: {exc}")
        self._set_queue_run_active(False)
        self._log_queue_completion()
        self.refresh_items()

    def _log_queue_completion(self) -> None:
        if any(job.status is JobStatus.WAITING for job in self.plan.jobs):
            self.append_log("Queue started: runnable jobs verified and waiting for upload worker.")
        else:
            self.append_log("Queue finished processing.")

    def process_due_auto_news_comments_async(self) -> bool:
        """Scan scheduled auto-news comments off the UI thread."""
        if self._auto_news_comment_running:
            return False
        self._auto_news_comment_running = True
        future = self._auto_news_comment_executor.submit(self.process_due_auto_news_comments)
        future.add_done_callback(self._auto_news_comment_scan_done.emit)
        return True

    def _finish_auto_news_comment_scan(self, future: Future) -> None:
        self._auto_news_comment_running = False
        try:
            future.result()
        except Exception as exc:
            self.append_error(f"Auto News comment scan loi: {exc}")
        self.refresh_items()

    def process_due_auto_news_comments(self) -> int:
        from app.core.facebook_publisher import (
            FacebookPublishError,
            publish_auto_news_comment_if_published,
        )

        posted = 0
        now = datetime.now()
        accounts = self.plan.account_by_id
        for item in self.plan.items:
            metadata = item.metadata
            if metadata.get("auto_news_comment_pending") != "1":
                continue
            if metadata.get("auto_news_comment_status") == "posted":
                continue
            post_id = str(metadata.get("facebook_post_id") or "").strip()
            comment = str(metadata.get("auto_news_comment") or "").strip()
            if not post_id or not comment:
                continue
            due_at = _parse_metadata_datetime(
                metadata.get("auto_news_comment_due_at") or item.schedule_time
            )
            compare_now = datetime.now(due_at.tzinfo) if due_at and due_at.tzinfo else now
            if due_at and due_at > compare_now:
                continue
            account = accounts.get(item.assigned_account_id)
            if account is None:
                metadata["auto_news_comment_status"] = "error"
                metadata["auto_news_comment_error"] = "missing_account"
                continue
            try:
                result = publish_auto_news_comment_if_published(
                    post_id,
                    comment,
                    account,
                    session=self._publish_session,
                    on_log=self._log_requested.emit,
                )
            except FacebookPublishError as exc:
                metadata["auto_news_comment_status"] = "error"
                metadata["auto_news_comment_error"] = str(exc)
                item.log.append(f"Auto news comment failed: {exc}")
                self._error_requested.emit(f"Auto News comment loi cho {post_id}: {exc}")
                continue
            metadata["auto_news_comment_last_checked_at"] = datetime.now().isoformat(timespec="seconds")
            if not result.ok:
                metadata["auto_news_comment_status"] = "pending"
                continue
            metadata["auto_news_comment_status"] = "posted"
            metadata["auto_news_comment_pending"] = "0"
            metadata["auto_news_comment_id"] = result.post_id
            metadata["auto_news_comment_error"] = ""
            item.log.append(f"Auto news comment posted: {result.post_id}")
            posted += 1
        if posted:
            self._log_requested.emit(f"Auto News: đã comment tự động {posted} bài hẹn giờ.")
            self._refresh_requested.emit()
        return posted

    def _current_concurrency(self) -> int:
        """Read the user-picked thread cap from the toolbar spinner.

        Defaults to 1 when the spinner isn't built (e.g. headless tests).
        """
        spin = getattr(self, "concurrency_spin", None)
        if spin is None:
            return 1
        try:
            return max(1, int(spin.value()))
        except Exception:
            return 1

    def _set_queue_run_active(self, active: bool) -> None:
        """Lock controls that must not change mid-publish.

        Concurrency spinner + Pause/Stop/Export log stay enabled. Everything
        else (file pickers, page assignment, build queue, dry run, Start) is
        disabled until publishes drain.
        """
        self._queue_run_active = bool(active)
        lock_attrs = (
            "choose_folder_button",
            "add_media_button",
            "reload_folder_button",
            "start_button",
        )
        for attr in lock_attrs:
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setEnabled(not active)

        # Hardcoded labels — locale files in some installs don't ship the
        # facebook_manager.start_running key, so calling tr() would leak the
        # raw key into the toolbar.
        start_btn = getattr(self, "start_button", None)
        if start_btn is not None:
            start_btn.setText("Đang chạy…" if active else "Đăng")

    def _publish_job(self, job: UploadJob, item: PostItem, account: FacebookAccountConfig) -> None:
        from app.core.facebook_publisher import FacebookPublishError, publish_job

        job.status = JobStatus.UPLOADING
        item.status = ItemStatus.UPLOADING
        item.progress = 10
        self._refresh_requested.emit()
        max_attempts = max(1, int(job.max_retry or 0) + 1)
        last_error = ""
        try:
            self._notify_telegram(f"Facebook upload started: {item.title or item.file_name or item.item_id}")
            for attempt in range(1, max_attempts + 1):
                job.attempt = attempt
                try:
                    outcome = publish_job(
                        job,
                        item,
                        account,
                        session=self._publish_session,
                        on_log=self._log_requested.emit,
                        on_progress=lambda value: self._set_item_progress(item, value),
                    )
                    break
                except FacebookPublishError as exc:
                    last_error = str(exc)
                    if attempt >= max_attempts:
                        raise
                    self._log_requested.emit(
                        f"Facebook publish retry {attempt + 1}/{max_attempts} for "
                        f"{item.file_name or item.item_id}: {exc}"
                    )
            else:  # pragma: no cover - loop always breaks or raises.
                raise FacebookPublishError(last_error or "Facebook publish failed.")
        except FacebookPublishError as exc:
            job.status = JobStatus.FAILED
            job.last_error = str(exc)
            item.status = ItemStatus.FAILED
            item.last_error = str(exc)
            item.log.append(f"Publish failed: {exc}")
            self._error_requested.emit(f"Publish failed for {item.file_name or item.item_id}: {exc}")
            self._notify_telegram(f"Facebook upload failed: {item.file_name or item.item_id}\n{exc}")
            return
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.last_error = str(exc)
            item.status = ItemStatus.FAILED
            item.last_error = str(exc)
            item.log.append(f"Publish error: {exc}")
            self._error_requested.emit(f"Publish error for {item.file_name or item.item_id}: {exc}")
            self._notify_telegram(f"Facebook upload error: {item.file_name or item.item_id}\n{exc}")
            return
        job.status = JobStatus.POSTED
        job.post_url = outcome.post_url
        job.posted_at = datetime.now()
        item.metadata["facebook_post_id"] = outcome.post_id
        if outcome.post_url:
            item.metadata["post_url"] = outcome.post_url
        if item.metadata.get("auto_news_comment"):
            comment_body = outcome.raw.get("comment") if isinstance(outcome.raw, dict) else None
            if isinstance(comment_body, dict) and comment_body.get("id"):
                item.metadata["auto_news_comment_status"] = "posted"
                item.metadata["auto_news_comment_pending"] = "0"
                item.metadata["auto_news_comment_id"] = str(comment_body.get("id") or "")
            elif job.schedule_time:
                item.metadata["auto_news_comment_status"] = "pending"
                item.metadata["auto_news_comment_pending"] = "1"
                item.metadata["auto_news_comment_due_at"] = job.schedule_time.isoformat()
        item.status = ItemStatus.POSTED
        item.progress = 100
        item.last_error = ""
        account.posted_today += 1
        account.last_post_at = job.posted_at
        item.log.append(f"Posted to {account.page_name}: {outcome.post_url or outcome.post_id}")
        self._update_imported_excel_row(item, outcome.post_id, job.schedule_time or job.posted_at)
        self._log_requested.emit(f"Posted {item.file_name or item.item_id} -> {outcome.post_url or outcome.post_id}")
        self._notify_telegram(
            f"Facebook upload posted: {item.title or item.file_name or item.item_id}\n"
            f"{outcome.post_url or outcome.post_id}"
        )

    def _set_item_progress(self, item: PostItem, value: int) -> None:
        item.progress = max(0, min(100, int(value)))

    def _update_imported_excel_row(self, item: PostItem, facebook_id: str, scheduled_at: datetime | None) -> None:
        if not item.metadata.get("facebook_excel_path"):
            return
        try:
            from app.core.facebook_scheduler_importer import update_scheduler_workbook_row
        except Exception:
            return
        if update_scheduler_workbook_row(item, facebook_id=facebook_id, scheduled_at=scheduled_at):
            item.log.append("Updated source Facebook scheduler workbook row.")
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
            if item.status not in {ItemStatus.POSTED, ItemStatus.FAILED}:
                item.status = ItemStatus.CANCELLED
        self.append_log("Queue stopped; pending rows marked Cancelled.")
        self.refresh_items()

    def preview_selected_item(self) -> None:
        item = self._current_item()
        if item is None:
            return
        self.preview_label.setText(item.file_name or tr("facebook_manager.preview_text_post"))
        self.append_log(f"Preview requested: {item.file_path or item.message[:40]}")
        self._open_preview_dialog(item)

    def _open_preview_dialog(self, item: PostItem) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("facebook_manager.ctx_preview"))
        dialog.setMinimumSize(560, 480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        header = QLabel(item.file_name or tr("facebook_manager.preview_text_post"))
        header.setObjectName("panelTitle")
        layout.addWidget(header)
        info_lines = [
            f"{tr('facebook_manager.field_type')}: {item.kind.value}",
            f"{tr('facebook_manager.field_page')}: {item.assigned_account_id or '-'}",
            f"{tr('facebook_manager.col_status')}: {item.status.value}",
        ]
        if item.schedule_time:
            info_lines.append(
                f"{tr('facebook_manager.field_schedule')}: "
                f"{item.schedule_time.isoformat(sep=' ', timespec='minutes')}"
            )
        if item.file_path:
            info_lines.append(f"{tr('facebook_manager.detail_file', name=item.file_path)}")
        info = QLabel("\n".join(info_lines))
        info.setWordWrap(True)
        layout.addWidget(info)
        message_view = QPlainTextEdit()
        message_view.setReadOnly(True)
        body_lines = [item.message or "(empty)"]
        if item.hashtags:
            body_lines.append(" ".join(f"#{tag}" for tag in item.hashtags))
        if item.link:
            body_lines.append(item.link)
        message_view.setPlainText("\n\n".join(body_lines))
        layout.addWidget(message_view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        if item.file_path:
            open_button = buttons.addButton(
                tr("facebook_manager.ctx_open_folder"), QDialogButtonBox.ButtonRole.ActionRole
            )
            open_button.clicked.connect(lambda: self._open_containing_folder(item))
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()

    def open_item_context_menu(self, position) -> None:
        menu = self.build_item_context_menu()
        menu.exec(self.item_table.viewport().mapToGlobal(position))

    def build_item_context_menu(self) -> QMenu:
        """Construct the post-queue context menu (without executing it)."""
        ids = self.selected_item_ids()
        item = self._current_item()
        has_selection = bool(ids) or item is not None
        has_highlight = bool(self.item_table.selectionModel().selectedRows())
        menu = QMenu(self)

        # --- Chọn / Bỏ chọn ---------------------------------------------------
        select_menu = menu.addMenu(tr("facebook_manager.ctx_selection"))
        select_menu.addAction(
            tr("facebook_manager.ctx_select_all"),
            self.select_all_visible_items,
        )
        select_menu.addAction(
            tr("facebook_manager.ctx_deselect_all"),
            self.deselect_all_items,
        )
        check_highlight_action = select_menu.addAction(
            tr("facebook_manager.ctx_check_highlighted"),
            self.check_highlighted_rows,
        )
        check_highlight_action.setEnabled(has_highlight)
        uncheck_highlight_action = select_menu.addAction(
            tr("facebook_manager.ctx_uncheck_highlighted"),
            self.uncheck_highlighted_rows,
        )
        uncheck_highlight_action.setEnabled(has_highlight)
        select_menu.addAction(
            tr("facebook_manager.ctx_invert_selection"),
            self.invert_item_selection,
        )
        by_status_menu = select_menu.addMenu(tr("facebook_manager.ctx_select_by_status"))
        for status in ItemStatus:
            by_status_menu.addAction(
                status.value,
                lambda s=status: self.select_items_by_status(s),
            )
        by_account_menu = select_menu.addMenu(tr("facebook_manager.ctx_select_by_account"))
        for account in self.plan.accounts:
            label = f"{account.page_name or account.account_id}"
            by_account_menu.addAction(
                label,
                lambda aid=account.account_id: self.select_items_by_account(aid),
            )
        by_account_menu.addAction(
            tr("facebook_manager.ctx_select_unassigned"),
            lambda: self.select_items_by_account(""),
        )

        menu.addSeparator()

        assign_menu = menu.addMenu(tr("facebook_manager.ctx_assign_page"))
        if not self.plan.accounts:
            empty = assign_menu.addAction(tr("facebook_manager.ctx_no_page"))
            empty.setEnabled(False)
        else:
            for account in self.plan.accounts:
                action = assign_menu.addAction(
                    f"{account.page_name or account.account_id} - {account.status.value}"
                )
                action.setEnabled(account.is_ready and has_selection)
                action.triggered.connect(
                    lambda _checked=False, account_id=account.account_id: self.assign_selected_to_account(account_id)
                )
        bulk_menu = menu.addMenu(tr("facebook_manager.ctx_bulk_assign"))
        ready_account_ids = [a.account_id for a in self.plan.accounts if a.is_ready]
        round_action = bulk_menu.addAction(tr("facebook_manager.ctx_bulk_round_robin"))
        round_action.setEnabled(bool(ready_account_ids) and has_selection)
        round_action.triggered.connect(
            lambda: self.bulk_assign_selected("round_robin", ready_account_ids)
        )
        random_action = bulk_menu.addAction(tr("facebook_manager.ctx_bulk_random"))
        random_action.setEnabled(bool(ready_account_ids) and has_selection)
        random_action.triggered.connect(
            lambda: self.bulk_assign_selected("random", ready_account_ids)
        )

        kind_menu = menu.addMenu(tr("facebook_manager.ctx_set_type"))
        for kind in PostKind:
            action = kind_menu.addAction(kind.value)
            action.setEnabled(has_selection)
            action.triggered.connect(lambda _checked=False, k=kind: self.apply_kind_to_selected(k))

        menu.addSeparator()

        edit_message_action = menu.addAction(tr("facebook_manager.ctx_edit_message"))
        edit_message_action.setEnabled(item is not None)
        edit_message_action.triggered.connect(self.edit_selected_message)
        edit_hashtags_action = menu.addAction(tr("facebook_manager.ctx_edit_hashtags"))
        edit_hashtags_action.setEnabled(item is not None)
        edit_hashtags_action.triggered.connect(self.edit_selected_hashtags)
        edit_link_action = menu.addAction(tr("facebook_manager.ctx_edit_link"))
        edit_link_action.setEnabled(item is not None)
        edit_link_action.triggered.connect(self.edit_selected_link)
        edit_title_action = menu.addAction(tr("facebook_manager.ctx_edit_title"))
        edit_title_action.setEnabled(item is not None)
        edit_title_action.triggered.connect(self.edit_selected_title)
        edit_thumb_action = menu.addAction(tr("facebook_manager.ctx_edit_thumbnail"))
        edit_thumb_action.setEnabled(item is not None)
        edit_thumb_action.triggered.connect(self.set_selected_thumbnail)
        template_action = menu.addAction(tr("facebook_manager.ctx_set_template"))
        template_action.setEnabled(has_selection)
        template_action.triggered.connect(self.apply_templates_to_selected)

        menu.addSeparator()

        # --- Cài đặt đăng (Graph API) ----------------------------------------
        publish_menu = menu.addMenu(tr("facebook_manager.ctx_section_publish"))
        publish_menu.setEnabled(has_selection)

        privacy_menu = publish_menu.addMenu(tr("facebook_manager.ctx_set_privacy"))
        for key, value in [
            ("ctx_privacy_everyone", "EVERYONE"),
            ("ctx_privacy_friends", "ALL_FRIENDS"),
            ("ctx_privacy_friends_of_friends", "FRIENDS_OF_FRIENDS"),
            ("ctx_privacy_self", "SELF"),
        ]:
            action = privacy_menu.addAction(tr(f"facebook_manager.{key}"))
            action.triggered.connect(
                lambda _checked=False, v=value, label=key: self.apply_publish_setting(
                    "privacy", v, label_key=label
                )
            )

        category_menu = publish_menu.addMenu(tr("facebook_manager.ctx_set_category"))
        for key, value in [
            ("ctx_category_beauty", "BEAUTY_FASHION"),
            ("ctx_category_business", "BUSINESS"),
            ("ctx_category_cars", "CARS_TRUCKS"),
            ("ctx_category_comedy", "COMEDY"),
            ("ctx_category_animals", "CUTE_ANIMALS"),
            ("ctx_category_entertainment", "ENTERTAINMENT"),
            ("ctx_category_family", "FAMILY"),
            ("ctx_category_fitness", "FITNESS_HEALTH"),
            ("ctx_category_food", "FOOD"),
            ("ctx_category_home", "HOME"),
            ("ctx_category_lifestyle", "LIFESTYLE"),
            ("ctx_category_music", "MUSIC"),
            ("ctx_category_news", "NEWS"),
            ("ctx_category_politics", "POLITICS"),
            ("ctx_category_science", "SCIENCE"),
            ("ctx_category_sports", "SPORTS"),
            ("ctx_category_tech", "TECHNOLOGY"),
            ("ctx_category_gaming", "VIDEO_GAMING"),
            ("ctx_category_other", "OTHER"),
        ]:
            action = category_menu.addAction(tr(f"facebook_manager.{key}"))
            action.triggered.connect(
                lambda _checked=False, v=value, label=key: self.apply_publish_setting(
                    "content_category", v, label_key=label
                )
            )

        cta_menu = publish_menu.addMenu(tr("facebook_manager.ctx_set_cta"))
        for key, value in [
            ("ctx_cta_none", ""),
            ("ctx_cta_learn_more", "LEARN_MORE"),
            ("ctx_cta_shop_now", "SHOP_NOW"),
            ("ctx_cta_sign_up", "SIGN_UP"),
            ("ctx_cta_book_travel", "BOOK_TRAVEL"),
            ("ctx_cta_download", "DOWNLOAD"),
            ("ctx_cta_listen_now", "LISTEN_NOW"),
            ("ctx_cta_watch_more", "WATCH_MORE"),
            ("ctx_cta_get_directions", "GET_DIRECTIONS"),
            ("ctx_cta_message_page", "MESSAGE_PAGE"),
            ("ctx_cta_subscribe", "SUBSCRIBE"),
            ("ctx_cta_follow_page", "FOLLOW_PAGE"),
        ]:
            action = cta_menu.addAction(tr(f"facebook_manager.{key}"))
            action.triggered.connect(
                lambda _checked=False, v=value, label=key: self.apply_publish_setting(
                    "call_to_action", v, label_key=label
                )
            )

        publish_menu.addAction(
            tr("facebook_manager.ctx_set_place"), self.set_selected_place
        )
        publish_menu.addAction(
            tr("facebook_manager.ctx_set_language"), self.set_selected_language
        )
        publish_menu.addAction(
            tr("facebook_manager.ctx_set_targeting"), self.set_selected_targeting
        )

        publish_menu.addSeparator()

        for key, field in [
            ("ctx_toggle_comments", "allow_comments"),
            ("ctx_toggle_embed", "embeddable"),
            ("ctx_toggle_notify", "notify_subscribers"),
            ("ctx_toggle_branded", "branded_content"),
            ("ctx_toggle_pin", "pinned"),
            ("ctx_toggle_draft", "publish_as_draft"),
            ("ctx_toggle_no_story", "no_story"),
            ("ctx_toggle_crosspost", "allow_crossposting"),
        ]:
            action = publish_menu.addAction(tr(f"facebook_manager.{key}"))
            action.setCheckable(True)
            action.setChecked(self._publish_flag_active(field))
            action.triggered.connect(
                lambda checked=False, f=field, label=key: self.toggle_publish_flag(
                    f, checked, label_key=label
                )
            )

        publish_menu.addSeparator()
        publish_menu.addAction(
            tr("facebook_manager.ctx_clear_publish_settings"),
            self.clear_publish_settings,
        )

        menu.addSeparator()

        schedule_action = menu.addAction(tr("facebook_manager.ctx_set_schedule"))
        schedule_action.setEnabled(has_selection)
        schedule_action.triggered.connect(self.set_schedule_via_dialog)
        schedule_dialog_action = menu.addAction(tr("facebook_manager.ctx_set_schedule_dialog"))
        schedule_dialog_action.setEnabled(has_selection)
        schedule_dialog_action.triggered.connect(self.set_schedule_via_dialog)
        clear_schedule_action = menu.addAction(tr("facebook_manager.ctx_clear_schedule"))
        clear_schedule_action.setEnabled(has_selection)
        clear_schedule_action.triggered.connect(self.clear_selected_schedule)
        post_now_action = menu.addAction(tr("facebook_manager.ctx_post_now"))
        post_now_action.setEnabled(has_selection)
        post_now_action.triggered.connect(
            lambda: self.apply_schedule_to_selected(ScheduleRule.now())
        )

        menu.addSeparator()

        copy_meta_action = menu.addAction(tr("facebook_manager.ctx_copy_metadata"))
        copy_meta_action.setEnabled(item is not None)
        copy_meta_action.triggered.connect(self.copy_selected_metadata)
        paste_meta_action = menu.addAction(tr("facebook_manager.ctx_paste_metadata"))
        paste_meta_action.setEnabled(has_selection and self._metadata_clipboard is not None)
        paste_meta_action.triggered.connect(self.paste_metadata_to_selected)
        duplicate_action = menu.addAction(tr("facebook_manager.ctx_duplicate"))
        duplicate_action.setEnabled(has_selection)
        duplicate_action.triggered.connect(self.duplicate_selected_items)

        menu.addSeparator()

        preview_action = menu.addAction(tr("facebook_manager.ctx_preview"))
        preview_action.setEnabled(item is not None)
        preview_action.triggered.connect(self.preview_selected_item)
        open_folder_action = menu.addAction(tr("facebook_manager.ctx_open_folder"))
        open_folder_action.setEnabled(item is not None and bool(item.file_path))
        open_folder_action.triggered.connect(lambda: self._open_containing_folder(item) if item else None)
        open_url_action = menu.addAction(tr("facebook_manager.ctx_open_post_url"))
        posted_url = self._posted_url_for(item) if item else ""
        open_url_action.setEnabled(bool(posted_url))
        open_url_action.triggered.connect(self.open_selected_post_url)
        copy_url_action = menu.addAction(tr("facebook_manager.ctx_copy_post_url"))
        copy_url_action.setEnabled(bool(posted_url))
        copy_url_action.triggered.connect(self.copy_selected_post_url)

        menu.addSeparator()

        status_menu = menu.addMenu(tr("facebook_manager.ctx_set_status"))
        pending_action = status_menu.addAction(tr("facebook_manager.ctx_mark_pending"))
        pending_action.setEnabled(has_selection)
        pending_action.triggered.connect(lambda: self.set_selected_status(ItemStatus.PENDING))
        skipped_action = status_menu.addAction(tr("facebook_manager.ctx_mark_skipped"))
        skipped_action.setEnabled(has_selection)
        skipped_action.triggered.connect(lambda: self.set_selected_status(ItemStatus.SKIPPED))
        reset_action = menu.addAction(tr("facebook_manager.ctx_reset_status"))
        reset_action.setEnabled(has_selection)
        reset_action.triggered.connect(self.reset_selected_status)

        menu.addSeparator()

        remove_action = menu.addAction(tr("facebook_manager.ctx_remove_from_queue"))
        remove_action.setEnabled(has_selection)
        remove_action.triggered.connect(self.remove_selected_from_queue)

        return menu

    def edit_selected_message(self) -> None:
        item = self._current_item()
        if item is None:
            return
        text, ok = QInputDialog.getMultiLineText(
            self,
            tr("facebook_manager.edit_message_title"),
            tr("facebook_manager.edit_message_prompt"),
            item.message,
        )
        if not ok:
            return
        item.message = text.strip()
        item.log.append(f"Message edited at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    def edit_selected_hashtags(self) -> None:
        item = self._current_item()
        if item is None:
            return
        current = " ".join(f"#{tag}" for tag in item.hashtags)
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.edit_hashtags_title"),
            tr("facebook_manager.edit_hashtags_prompt"),
            QLineEdit.EchoMode.Normal,
            current,
        )
        if not ok:
            return
        item.hashtags = _split_hashtags(text)
        item.log.append(f"Hashtags edited at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    def edit_selected_link(self) -> None:
        item = self._current_item()
        if item is None:
            return
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.edit_link_title"),
            tr("facebook_manager.edit_link_prompt"),
            QLineEdit.EchoMode.Normal,
            item.link,
        )
        if not ok:
            return
        item.link = text.strip()
        item.log.append(f"Link edited at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    def edit_selected_title(self) -> None:
        item = self._current_item()
        if item is None:
            return
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.edit_title_title"),
            tr("facebook_manager.edit_title_prompt"),
            QLineEdit.EchoMode.Normal,
            item.title,
        )
        if not ok:
            return
        item.title = text.strip()
        item.log.append(f"Title edited at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_items()

    def set_selected_thumbnail(self) -> None:
        item = self._current_item()
        if item is None:
            return
        path, _filter = QFileDialog.getOpenFileName(
            self,
            tr("facebook_manager.thumbnail_dialog_title"),
            str(Path(item.file_path).parent if item.file_path else Path.home()),
            tr("facebook_manager.thumbnail_filter"),
        )
        if not path:
            return
        item.thumbnail_path = path
        item.log.append(f"Thumbnail set to {Path(path).name}.")
        self.refresh_items()

    # ----- Graph API publish settings ------------------------------------

    def _publish_settings(self, item: PostItem) -> dict[str, Any]:
        raw = item.metadata.get("publish_settings") if item.metadata else None
        if isinstance(raw, dict):
            return raw
        return {}

    def _set_publish_setting(self, item: PostItem, key: str, value: Any) -> None:
        settings = dict(self._publish_settings(item))
        if value in ("", None, False):
            settings.pop(key, None)
        else:
            settings[key] = value
        if settings:
            item.metadata["publish_settings"] = settings
        else:
            item.metadata.pop("publish_settings", None)

    def _publish_flag_active(self, field: str) -> bool:
        item = self._current_item()
        if item is None:
            return False
        return bool(self._publish_settings(item).get(field, False))

    def apply_publish_setting(self, key: str, value: Any, *, label_key: str = "") -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        if not ids:
            return 0
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            self._set_publish_setting(item, key, value)
            item.log.append(
                f"{key}={value!r} at {datetime.now().isoformat(timespec='seconds')}."
            )
            changed += 1
        if changed:
            label = tr(f"facebook_manager.{label_key}") if label_key else key
            self.append_log(
                tr("facebook_manager.publish_setting_applied", setting=label, count=changed)
            )
            self.refresh_items()
        return changed

    def toggle_publish_flag(self, field: str, checked: bool, *, label_key: str = "") -> int:
        return self.apply_publish_setting(field, bool(checked), label_key=label_key)

    def set_selected_place(self) -> int:
        item = self._current_item()
        current = ""
        if item is not None:
            current = str(self._publish_settings(item).get("place", "") or "")
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.place_dialog_title"),
            tr("facebook_manager.place_dialog_prompt"),
            QLineEdit.EchoMode.Normal,
            current,
        )
        if not ok:
            return 0
        return self.apply_publish_setting("place", text.strip(), label_key="ctx_set_place")

    def set_selected_language(self) -> int:
        item = self._current_item()
        current = ""
        if item is not None:
            current = str(self._publish_settings(item).get("locale", "") or "")
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.language_dialog_title"),
            tr("facebook_manager.language_dialog_prompt"),
            QLineEdit.EchoMode.Normal,
            current,
        )
        if not ok:
            return 0
        return self.apply_publish_setting("locale", text.strip(), label_key="ctx_set_language")

    def set_selected_targeting(self) -> int:
        item = self._current_item()
        current = ""
        if item is not None:
            existing = self._publish_settings(item).get("targeting_countries") or []
            if isinstance(existing, list):
                current = ",".join(str(value) for value in existing)
        text, ok = QInputDialog.getText(
            self,
            tr("facebook_manager.targeting_dialog_title"),
            tr("facebook_manager.targeting_dialog_prompt"),
            QLineEdit.EchoMode.Normal,
            current,
        )
        if not ok:
            return 0
        countries = [c.strip().upper() for c in text.split(",") if c.strip()]
        return self.apply_publish_setting(
            "targeting_countries", countries, label_key="ctx_set_targeting"
        )

    def clear_publish_settings(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        if not ids:
            return 0
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            if not self._publish_settings(item):
                continue
            item.metadata.pop("publish_settings", None)
            item.log.append("Cleared publish settings.")
            changed += 1
        if changed:
            self.append_log(
                tr("facebook_manager.publish_settings_cleared", count=changed)
            )
            self.refresh_items()
        return changed

    def set_schedule_via_dialog(self) -> int:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("facebook_manager.schedule_dialog_title"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Đặt lịch cho các bài đang chọn. Nếu chưa chọn bài nào sẽ áp dụng toàn bộ."))

        form = QFormLayout()
        start_edit = QDateTimeEdit(QDateTime.currentDateTime().addSecs(600))
        start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        start_edit.setCalendarPopup(True)
        gap_spin = QSpinBox()
        gap_spin.setRange(0, 1440)
        gap_spin.setValue(max(1, self.schedule_gap_spin.value()))
        gap_spin.setSuffix(" phút")
        jitter_spin = QSpinBox()
        jitter_spin.setRange(0, 1440)
        jitter_spin.setValue(self.schedule_random_jitter_spin.value())
        jitter_spin.setSuffix(" phút")
        seed_spin = QSpinBox()
        seed_spin.setRange(0, 999999)
        seed_spin.setValue(self.schedule_seed_spin.value())
        seed_spin.setSpecialValueText("Tự nhiên")
        form.addRow("Bắt đầu đăng:", start_edit)
        form.addRow("Cách nhau mỗi bài:", gap_spin)
        form.addRow("Random thêm tối đa:", jitter_spin)
        form.addRow("Seed random:", seed_spin)
        layout.addLayout(form)

        hint = QLabel("Ví dụ: cách nhau 30 phút, random 10 phút -> bài sau cách bài trước 30-40 phút.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return 0
        start = _qt_datetime(start_edit)
        gap_minutes = gap_spin.value()
        jitter_minutes = jitter_spin.value()
        seed_value = seed_spin.value()
        self.schedule_start_edit.setDateTime(start_edit.dateTime())
        self.schedule_gap_spin.setValue(gap_minutes)
        self.schedule_random_jitter_spin.setValue(jitter_minutes)
        self.schedule_seed_spin.setValue(seed_value)
        if jitter_minutes > 0:
            self.schedule_mode_combo.setCurrentIndex(
                max(0, self.schedule_mode_combo.findData("fixed_gap_random"))
            )
            rule = ScheduleRule.fixed_gap_random(
                start,
                gap_minutes=gap_minutes,
                random_jitter_minutes=jitter_minutes,
                seed=seed_value if seed_value else None,
            )
        else:
            self.schedule_mode_combo.setCurrentIndex(
                max(0, self.schedule_mode_combo.findData("fixed_gap"))
            )
            rule = ScheduleRule.fixed_gap(start, gap_minutes=gap_minutes)
        return self.apply_schedule_to_selected(rule)

    def clear_selected_schedule(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            if item.schedule_time is None and item.status is not ItemStatus.SCHEDULED:
                continue
            item.schedule_time = None
            if item.status is ItemStatus.SCHEDULED:
                item.status = ItemStatus.ASSIGNED if item.assigned_account_id else ItemStatus.PENDING
            changed += 1
        if changed:
            self.append_log(f"Cleared schedule on {changed} post(s).")
            self.refresh_items()
        return changed

    def copy_selected_metadata(self) -> None:
        item = self._current_item()
        if item is None:
            return
        self._metadata_clipboard = {
            "kind": item.kind,
            "message": item.message,
            "hashtags": list(item.hashtags),
            "link": item.link,
        }
        self.append_log(tr("facebook_manager.metadata_copied"))

    def paste_metadata_to_selected(self) -> int:
        if self._metadata_clipboard is None:
            self.append_log(tr("facebook_manager.no_metadata_to_paste"))
            return 0
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            item.kind = self._metadata_clipboard["kind"]
            item.message = self._metadata_clipboard["message"]
            item.hashtags = list(self._metadata_clipboard["hashtags"])
            item.link = self._metadata_clipboard["link"]
            item.log.append(f"Metadata pasted at {datetime.now().isoformat(timespec='seconds')}.")
            changed += 1
        if changed:
            self.append_log(tr("facebook_manager.metadata_pasted", count=changed))
            self.refresh_items()
        return changed

    def duplicate_selected_items(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items[-1:]])
        if not ids:
            return 0
        new_items: list[PostItem] = []
        for item in list(self.plan.items):
            if item.item_id not in ids:
                continue
            clone = _copy.deepcopy(item)
            clone.item_id = f"fb_{uuid.uuid4().hex[:12]}"
            clone.status = ItemStatus.PENDING
            clone.progress = 0
            clone.last_error = ""
            clone.schedule_time = None
            clone.log = []
            clone.metadata = dict(item.metadata)
            new_items.append(clone)
        if not new_items:
            return 0
        self.plan.items.extend(new_items)
        self.append_log(tr("facebook_manager.duplicated", count=len(new_items)))
        self.refresh_items()
        return len(new_items)

    def remove_selected_from_queue(self) -> int:
        ids = set(self.selected_item_ids())
        if not ids:
            return 0
        reply = QMessageBox.question(
            self,
            tr("facebook_manager.ctx_remove_from_queue"),
            tr("facebook_manager.confirm_remove", count=len(ids)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return 0
        before = len(self.plan.items)
        self.plan.items = [item for item in self.plan.items if item.item_id not in ids]
        self.plan.jobs = [job for job in self.plan.jobs if job.item_id not in ids]
        removed = before - len(self.plan.items)
        if removed:
            self.append_log(tr("facebook_manager.removed", count=removed))
            self.refresh_items()
        return removed

    def set_selected_status(self, status: ItemStatus) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            item.status = status
            if status is ItemStatus.PENDING:
                item.progress = 0
                item.last_error = ""
            changed += 1
        if changed:
            self.append_log(f"Set status {status.value} for {changed} post(s).")
            self.refresh_items()
        return changed

    def reset_selected_status(self) -> int:
        ids = set(self.selected_item_ids() or [item.item_id for item in self.plan.items])
        changed = 0
        for item in self.plan.items:
            if item.item_id not in ids:
                continue
            item.status = ItemStatus.PENDING
            item.progress = 0
            item.last_error = ""
            changed += 1
        if changed:
            self.append_log(f"Reset status for {changed} post(s).")
            self.refresh_items()
        return changed

    def _open_containing_folder(self, item: PostItem | None) -> None:
        if item is None or not item.file_path:
            QMessageBox.information(self, tr("facebook_manager.ctx_open_folder"), tr("facebook_manager.no_file_to_open"))
            return
        target = Path(item.file_path)
        folder = target.parent if target.exists() else Path(item.source_folder or target.parent)
        if not folder or not Path(folder).exists():
            self.append_error(tr("facebook_manager.no_file_to_open"))
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(folder))  # type: ignore[attr-defined]
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except Exception as exc:
            self.append_error(f"Cannot open folder: {exc}")

    def _posted_url_for(self, item: PostItem | None) -> str:
        if item is None:
            return ""
        url = str(item.metadata.get("post_url") or "") if item.metadata else ""
        if url:
            return url
        for job in self.plan.jobs:
            if job.item_id == item.item_id and job.post_url:
                return job.post_url
        return ""

    def open_selected_post_url(self) -> None:
        item = self._current_item()
        url = self._posted_url_for(item)
        if not url:
            QMessageBox.information(
                self,
                tr("facebook_manager.ctx_open_post_url"),
                tr("facebook_manager.no_url_to_open"),
            )
            return
        webbrowser.open(url)

    def copy_selected_post_url(self) -> None:
        item = self._current_item()
        url = self._posted_url_for(item)
        if not url:
            QMessageBox.information(
                self,
                tr("facebook_manager.ctx_copy_post_url"),
                tr("facebook_manager.no_url_to_open"),
            )
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(url)
        self.append_log(tr("facebook_manager.post_url_copied"))

    def open_account_context_menu(self, position) -> None:
        """Right-click menu for the Facebook page table."""
        menu = self.build_account_context_menu()
        menu.exec(self.account_table.viewport().mapToGlobal(position))

    def build_account_context_menu(self) -> QMenu:
        """Construct the page-table context menu (without executing it)."""
        selected_rows = self._account_action_rows()
        has_account = bool(selected_rows)

        menu = QMenu(self)
        new_action = menu.addAction("Trang mới")
        new_action.triggered.connect(self.open_account_manager)
        select_all_action = menu.addAction("Chọn tất cả")
        select_all_action.triggered.connect(self.select_all_accounts)
        clear_selection_action = menu.addAction("Bỏ chọn")
        clear_selection_action.triggered.connect(self.deselect_all_accounts)
        menu.addSeparator()

        manual_token_action = menu.addAction("Thêm token thủ công")
        manual_token_action.triggered.connect(self.open_manual_page_token_dialog)
        sync_action = menu.addAction("Đồng bộ lịch đăng")
        sync_action.triggered.connect(self.sync_last_scheduled_posts)
        menu.addSeparator()

        toggle_action = menu.addAction("Bật/Tắt")
        toggle_action.triggered.connect(lambda: self._toggle_selected_accounts(selected_rows))
        open_profile_action = menu.addAction("Mở Page Facebook")
        open_profile_action.triggered.connect(lambda: self._open_selected_account_profile(selected_rows))
        menu.addSeparator()

        delete_action = menu.addAction("Xóa mục chọn")
        delete_action.triggered.connect(lambda: self._delete_selected_accounts(selected_rows))

        for action in (toggle_action, open_profile_action, delete_action):
            action.setEnabled(has_account)
        return menu

    def select_all_accounts(self) -> None:
        for row in range(self.account_table.rowCount()):
            if self.account_table.isRowHidden(row):
                continue
            item = self.account_table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked)
            self.account_table.selectRow(row)

    def deselect_all_accounts(self) -> None:
        for row in range(self.account_table.rowCount()):
            item = self.account_table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.account_table.clearSelection()

    def _checked_account_rows(self) -> list[int]:
        rows: list[int] = []
        for row in range(self.account_table.rowCount()):
            item = self.account_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows

    def _account_action_rows(self) -> list[int]:
        """Return checked page rows, falling back to highlighted rows."""
        checked_rows = self._checked_account_rows()
        if checked_rows:
            return checked_rows
        return sorted({idx.row() for idx in self.account_table.selectedIndexes()})

    def _toggle_selected_accounts(self, rows: list[int]) -> None:
        if not rows:
            return
        for row in rows:
            if 0 <= row < len(self.plan.accounts):
                account = self.plan.accounts[row]
                if account.status is AccountStatus.DISABLED:
                    account.status = AccountStatus.READY
                else:
                    account.status = AccountStatus.DISABLED
        self.refresh_accounts()

    def _open_selected_account_profile(self, rows: list[int]) -> None:
        if not rows:
            return
        for row in rows:
            if 0 <= row < len(self.plan.accounts):
                account = self.plan.accounts[row]
                page_id = account.page_id or account.account_id
                if page_id:
                    webbrowser.open(f"https://facebook.com/{page_id}")

    def _delete_selected_accounts(self, rows: list[int]) -> None:
        if not rows:
            return
        reply = QMessageBox.question(
            self,
            "Xác nhận xóa",
            f"Xóa {len(rows)} Page khỏi danh sách quản lý?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for row in sorted(rows, reverse=True):
            if 0 <= row < len(self.plan.accounts):
                del self.plan.accounts[row]
        self.refresh_accounts()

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

        # Preserve checked + highlighted rows across the rebuild — otherwise
        # context-menu actions like "Bật/Tắt", "Xóa mục chọn", etc. that all
        # call refresh_accounts() at the end wipe the selection model and
        # leave the user unable to fire any further action.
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
            self.account_table.setItem(row, 4, _item("OK" if account.access_token else "Cơn token"))
            self.account_table.setItem(row, 5, _item(str(account.posted_today)))
            self.account_table.setItem(row, 6, _item(str(account.daily_post_limit or "Khạng giới hạn")))
            last_post = (
                account.last_post_at.isoformat(sep=" ", timespec="minutes") if account.last_post_at else "-"
            )
            self.account_table.setItem(row, 7, _item(last_post))
            self.account_table.setItem(row, 8, _item(account.proxy))
            self.account_table.setItem(row, 9, _item(account.status.value))
            self.account_table.setItem(row, 10, _item("..."))
            if aid in prior_selected:
                rows_to_reselect.append(row)
        self.account_table.setSortingEnabled(True)
        for row in rows_to_reselect:
            self.account_table.selectRow(row)
        self._sync_auto_news_page_combo()

    def _snapshot_account_selection(self) -> tuple[set[str], set[str]]:
        """Capture (checked_ids, highlighted_ids) for the FB account table.

        Used to keep selection alive across ``setRowCount`` rebuilds. Without
        this, every refresh wipes the selection model so the next click on a
        context-menu action sees an empty selection and silently bails.
        """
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
                id_cell = self.account_table.item(index.row(), 1)
                if id_cell is not None and id_cell.text():
                    highlighted.add(id_cell.text())
        return checked, highlighted

    def _selected_account_ids_for_fanout(self) -> list[str]:
        """Return checked/highlighted page ids in table order."""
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
        """Same idea as ``_snapshot_account_selection`` for the item table."""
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
            self.item_table.setItem(row, 11, _item(self._posted_url_for(item) or "-"))
            self.item_table.setItem(row, 12, _item("..."))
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
        posted = sum(1 for item in self.plan.items if item.status is ItemStatus.POSTED)
        failed = sum(1 for item in self.plan.items if item.status is ItemStatus.FAILED or item.last_error)
        folder = self.current_folder or "-"
        self.current_folder_label.setText(tr("facebook_manager.summary_folder", folder=folder))
        self.total_items_label.setText(tr("facebook_manager.summary_total", count=total))
        self.assigned_count_label.setText(tr("facebook_manager.summary_assigned", assigned=assigned, total=total))
        self.scheduled_count_label.setText(tr("facebook_manager.summary_scheduled", scheduled=scheduled, total=total))
        self.posted_count_label.setText(tr("facebook_manager.summary_posted", count=posted))
        self.error_count_label.setText(tr("facebook_manager.summary_error", count=failed))

    def refresh_detail_panel(self) -> None:
        item = self._current_item()
        if item is None:
            self.detail_file_label.setText(tr("facebook_manager.detail_file_empty"))
            self.detail_message_edit.setPlainText("")
            self.detail_hashtag_input.setText("")
            self.detail_link_input.setText("")
            self.detail_status_label.setText(tr("facebook_manager.detail_status_empty"))
            self.detail_item_log.setPlainText("")
            return
        self._last_selected_item_id = item.item_id
        self.detail_file_label.setText(tr("facebook_manager.detail_file", name=item.file_name or tr("facebook_manager.preview_text_post")))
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
        self.detail_status_label.setText(tr("facebook_manager.detail_status", status=item.status.value))
        self.detail_item_log.setPlainText("\n".join(item.log[-20:]))

    def export_log_csv(self, path: str | Path | None = None) -> str:
        if path is None:
            selected, _filter = QFileDialog.getSaveFileName(
                self, tr("facebook_manager.export_dialog_title"), "facebook_upload_log.csv", "CSV (*.csv)"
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
            "project_name": "facebook_upload_manager",
            "folder_path": self.current_folder,
            "accounts": [_serialize_account(account) for account in self.plan.accounts],
            "items": [_serialize_item(item) for item in self.plan.items],
            "queue": [_serialize_job(job) for job in self.plan.jobs],
            "settings": {
                "message_template": self.message_template_input.text(),
                "hashtag_template": self.hashtag_template_input.text(),
                "default_kind": str(self.default_kind_combo.currentData() or PostKind.POST.value),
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

    def _current_item(self) -> PostItem | None:
        selected_rows = sorted({index.row() for index in self.item_table.selectionModel().selectedRows()})
        row = selected_rows[0] if selected_rows else 0 if self.item_table.rowCount() else -1
        if row < 0:
            return None
        id_item = self.item_table.item(row, 3)
        item_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "") if id_item else self._last_selected_item_id
        return self.plan.item_by_id.get(item_id)

    def _render_message_template(self, item: PostItem, index: int) -> str:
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


def _status_item(status: ItemStatus) -> QTableWidgetItem:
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


def _parse_metadata_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return _parse_datetime(value)
    except Exception:
        return None

def _auto_news_article_key(article: FacebookNewsArticle | dict[str, Any]) -> str:
    if isinstance(article, FacebookNewsArticle):
        raw = article.url or article.article_id or article.title
    elif isinstance(article, dict):
        raw = (
            article.get("url")
            or article.get("article_id")
            or article.get("id")
            or article.get("title")
            or ""
        )
    else:
        raw = ""
    return str(raw or "").strip().lower()

def _auto_news_existing_article_keys(plan: FacebookUploadPlan, account_id: str) -> set[str]:
    keys: set[str] = set()
    for item in plan.items:
        if item.assigned_account_id != account_id:
            continue
        metadata = item.metadata
        for raw in (
            metadata.get("source_article_url"),
            metadata.get("source_article_id"),
            item.message,
            item.title,
        ):
            text = str(raw or "").strip().lower()
            if text:
                keys.add(text)
    return keys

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


def _coerce_account(raw: Any) -> FacebookAccountConfig:
    if isinstance(raw, FacebookAccountConfig):
        return raw
    if isinstance(raw, dict):
        status = _coerce_status(raw.get("status"))
        metadata = raw.get("metadata") or {}
        account_id = str(
            raw.get("id") or raw.get("account_id") or raw.get("page_id") or raw.get("page_name") or ""
        )
        return FacebookAccountConfig(
            account_id=account_id,
            page_name=str(raw.get("display_name") or raw.get("page_name") or raw.get("account_id") or account_id),
            page_id=str(metadata.get("page_id") or raw.get("page_id") or ""),
            access_token=str(metadata.get("page_access_token") or raw.get("access_token") or ""),
            graph_version=normalize_facebook_graph_version(
                metadata.get("graph_version") or raw.get("graph_version")
            ),
            proxy=str(metadata.get("proxy") or raw.get("proxy") or ""),
            status=status,
            daily_post_limit=int(metadata.get("daily_post_limit") or raw.get("daily_post_limit") or 5),
            min_gap_minutes=int(metadata.get("min_gap_minutes") or raw.get("min_gap_minutes") or 15),
            posted_today=int(metadata.get("posted_today") or raw.get("posted_today") or 0),
        )
    metadata = getattr(raw, "metadata", {}) or {}
    public_id = getattr(raw, "public_id", "") or getattr(raw, "account_id", "") or getattr(raw, "page_id", "")
    account_id = str(getattr(raw, "id", "") or public_id)
    return FacebookAccountConfig(
        account_id=account_id,
        page_name=str(getattr(raw, "display_name", "") or public_id or account_id),
        page_id=str(metadata.get("page_id") or getattr(raw, "page_id", "") or getattr(raw, "account_id", "") or ""),
        access_token=str(metadata.get("page_access_token") or metadata.get("access_token") or ""),
        graph_version=normalize_facebook_graph_version(metadata.get("graph_version")),
        proxy=str(metadata.get("proxy") or ""),
        status=_coerce_status(getattr(raw, "status", "")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 5),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 15),
        posted_today=int(metadata.get("posted_today") or 0),
    )


def _serialize_account(account: FacebookAccountConfig) -> dict[str, Any]:
    payload = asdict(account)
    payload["status"] = account.status.value
    payload["last_post_at"] = account.last_post_at.isoformat() if account.last_post_at else None
    payload["access_token"] = ""
    return payload


def _serialize_item(item: PostItem) -> dict[str, Any]:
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


