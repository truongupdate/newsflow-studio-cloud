"""Facebook Manager page (legacy shell), TikTok-style account form.

File: app_newsflow_legacy/ui/pages/facebook_manager.py
Purpose: Surface the Facebook account + post manager inside the legacy desktop
    shell. Mirrors the TikTok Manager page layout (account form on top, accounts
    table below, post manager tab) and reuses
    :class:`FacebookUploadManagerWidget` for the publish queue.

Saving a Page requires a Page ID + Page access token; the form calls
``FacebookAccountProvider.save_manual_page_token`` so the Graph API rejects
invalid tokens before they land in the local store.
"""

from __future__ import annotations

import webbrowser
from datetime import datetime
from typing import Any

from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION, normalize_facebook_graph_version
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_or_selected_table_rows,
    checked_table_rows,
    install_table_checkboxes,
    make_checkable_item,
    set_table_checkboxes,
)

try:
    from app.ui.facebook_upload_manager import FacebookUploadManagerWidget

    _UPLOAD_IMPORT_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover - defensive import guard
    FacebookUploadManagerWidget = None  # type: ignore[assignment]
    _UPLOAD_IMPORT_ERROR = exc


class FacebookManagerPage(BasePage):
    """Facebook account + publish manager mirroring the TikTok Manager tab."""

    status_message = Signal(str)
    error_message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.vault = None
        self.account_manager = None
        self._provider = None
        self._upload_manager: QWidget | None = None
        self._crawler_service: Any | None = None
        self._extraction_stage: Any | None = None
        self._feed_settings_manager: Any | None = None
        self._manual_groups: set[str] = set()
        self._account_rows: list[Any] = []

        self._ensure_account_services()
        if self.account_manager is None or self.vault is None:
            placeholder = QLabel(
                "Không thể khởi tạo Facebook account manager.\n"
                "Lỗi import service tài khoản/OAuth."
            )
            placeholder.setObjectName("Muted")
            placeholder.setWordWrap(True)
            self.content_layout.insertWidget(0, placeholder)
            return

        self._build_ui()
        self.refresh_accounts()
        self.refresh_facebook_accounts()

    # --- public API used by FacebookUploadManagerWidget / nav ----------------

    @property
    def manager(self) -> QWidget | None:
        return self._upload_manager

    def cached_social_accounts(self, platform: str = "") -> list:
        del platform
        self._ensure_account_services()
        return self.account_manager.list_accounts("facebook-reels")

    def cached_vault_accounts(self, platform: str) -> list[str]:
        self._ensure_account_services()
        return self.vault.list_accounts(platform)

    def load_facebook_account_secret(self, account_id: str) -> dict:
        self._ensure_account_services()
        payload = self.vault.load_account("facebook-reels", account_id)
        return payload if isinstance(payload, dict) else {}

    def open_account_manager(self, platform: str = "facebook-reels") -> None:
        self._ensure_account_services()
        from app.ui.social_accounts_dialog import PlatformAccountDialog

        dialog = PlatformAccountDialog(self.account_manager, platform, parent=self)
        dialog.account_changed.connect(self.refresh_accounts)
        dialog.account_changed.connect(self.refresh_facebook_accounts)
        dialog.exec()
        self.refresh_accounts()
        self.refresh_facebook_accounts()

    def refresh_facebook_accounts(self) -> None:
        refresh = getattr(self._upload_manager, "refresh_accounts_from_owner", None)
        if callable(refresh):
            refresh()

    def retranslate_ui(self) -> None:
        retranslate = getattr(self._upload_manager, "retranslate_ui", None)
        if callable(retranslate):
            retranslate()

    def set_services(
        self,
        *,
        crawler_service: Any | None = None,
        extraction_stage: Any | None = None,
        feed_settings_manager: Any | None = None,
    ) -> None:
        if crawler_service is not None:
            self._crawler_service = crawler_service
        if extraction_stage is not None:
            self._extraction_stage = extraction_stage
        if feed_settings_manager is not None:
            self._feed_settings_manager = feed_settings_manager
        self._apply_upload_manager_services()

    # --- UI construction -----------------------------------------------------

    def _build_ui(self) -> None:
        heading = QLabel("Quản lý Facebook")
        font = heading.font()
        font.setPointSize(font.pointSize() + 4)
        font.setBold(True)
        heading.setFont(font)
        self.content_layout.insertWidget(0, heading)

        self.tabs = QTabWidget()
        self.content_layout.insertWidget(1, self.tabs, 1)
        self._build_accounts_tab()
        self._build_upload_manager_tab()

    def _build_accounts_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)

        card = QFrame()
        card.setObjectName("Card")
        form = QFormLayout(card)

        self.page_id_edit = QLineEdit()
        self.page_id_edit.setPlaceholderText("Tự lấy từ token nếu để trống")
        self.display_name_edit = QLineEdit()
        self.display_name_edit.setPlaceholderText("Tự lấy từ token nếu để trống")
        self.account_group_combo = QComboBox()
        self.account_group_combo.setEditable(True)
        self.profile_key_edit = QLineEdit()
        self.profile_key_edit.setPlaceholderText("Hồ sơ Chrome/Firefox/GoLogin (tùy chọn)")
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 500)
        self.daily_limit_spin.setValue(0)
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("http://host:port hoặc socks5://host:port")
        self.graph_version_edit = QLineEdit(FACEBOOK_GRAPH_VERSION)
        self.graph_version_edit.setPlaceholderText("Phiên bản Graph API, mặc định v25.0")
        self.page_token_edit = QLineEdit()
        self.token_status_label = QLabel("Chua kiem tra")
        self.posting_permission_label = QLabel("Chua kiem tra")
        self.page_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.page_token_edit.setPlaceholderText("Page access token — bắt buộc; ID/tên sẽ tự lấy từ token")

        group_row = QHBoxLayout()
        group_row.addWidget(self.account_group_combo, 1)
        self.add_group_button = QPushButton("Thêm nhóm")
        self.add_group_button.clicked.connect(self.add_account_group)
        group_row.addWidget(self.add_group_button)

        form.addRow("Page ID", self.page_id_edit)
        form.addRow("Tên hiển thị", self.display_name_edit)
        form.addRow("Nhóm", group_row)
        form.addRow("Hồ sơ", self.profile_key_edit)
        form.addRow("Giới hạn/ngày", self.daily_limit_spin)
        form.addRow("Máy chủ proxy", self.proxy_edit)
        form.addRow("Graph API", self.graph_version_edit)
        form.addRow("Page token", self.page_token_edit)
        form.addRow("Token status", self.token_status_label)
        form.addRow("Posting permission", self.posting_permission_label)
        layout.addWidget(card)

        primary = QHBoxLayout()
        self.new_account_button = QPushButton("Tài khoản mới")
        self.new_account_button.clicked.connect(self.new_account)
        self.connect_oauth_button = QPushButton("Kết nối Page Facebook")
        self.connect_oauth_button.clicked.connect(self.open_oauth_dialog)
        self.save_account_button = QPushButton("Lưu tài khoản Facebook")
        self.save_account_button.setObjectName("Primary")
        self.save_account_button.clicked.connect(self.save_account)
        self.update_account_button = QPushButton("Cập nhật mục chọn")
        self.update_account_button.clicked.connect(self.update_selected_account)
        primary.addWidget(self.new_account_button)
        primary.addWidget(self.connect_oauth_button)
        primary.addWidget(self.save_account_button)
        primary.addWidget(self.update_account_button)
        primary.addStretch(1)
        layout.addLayout(primary)

        secondary = QHBoxLayout()
        self.delete_account_button = QPushButton("Xóa mục chọn")
        self.delete_account_button.clicked.connect(self.delete_selected_accounts)
        self.check_account_button = QPushButton("Kiểm tra phiên")
        self.check_account_button.clicked.connect(self.check_selected_account)
        self.set_default_button = QPushButton("Đặt mặc định")
        self.set_default_button.clicked.connect(self.set_selected_as_default)
        self.open_profile_button = QPushButton("Mở Page")
        self.open_profile_button.clicked.connect(self.open_selected_profile)
        self.refresh_button = QPushButton("Làm mới")
        self.refresh_button.clicked.connect(self.refresh_accounts)
        self.guide_button = QPushButton("Hướng dẫn thêm Page")
        self.guide_button.clicked.connect(self.show_guide)
        secondary.addWidget(self.delete_account_button)
        secondary.addWidget(self.check_account_button)
        secondary.addWidget(self.set_default_button)
        secondary.addWidget(self.open_profile_button)
        secondary.addWidget(self.refresh_button)
        secondary.addWidget(self.guide_button)
        secondary.addStretch(1)
        layout.addLayout(secondary)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Nhóm tài khoản"))
        self.account_group_filter = QComboBox()
        self.account_group_filter.currentIndexChanged.connect(lambda _idx: self._render_account_rows())
        self.add_group_filter_button = QPushButton("Thêm nhóm")
        self.add_group_filter_button.clicked.connect(self.add_account_group)
        self.rename_group_button = QPushButton("Sửa nhóm")
        self.rename_group_button.clicked.connect(self.rename_current_group)
        self.delete_group_button = QPushButton("Xoá nhóm")
        self.delete_group_button.clicked.connect(self.delete_current_group)
        self.select_all_button = QPushButton("Chọn tất cả")
        self.select_all_button.clicked.connect(lambda: set_table_checkboxes(self.accounts_table, True))
        self.clear_selection_button = QPushButton("Bỏ chọn")
        self.clear_selection_button.clicked.connect(lambda: set_table_checkboxes(self.accounts_table, False))
        filter_row.addWidget(self.account_group_filter, 1)
        filter_row.addWidget(self.add_group_filter_button)
        filter_row.addWidget(self.rename_group_button)
        filter_row.addWidget(self.delete_group_button)
        filter_row.addWidget(self.select_all_button)
        filter_row.addWidget(self.clear_selection_button)
        filter_row.addStretch(2)
        layout.addLayout(filter_row)

        headers = [
            "Chọn",
            "Mã",
            "Page ID",
            "Tên hiển thị",
            "Nhóm",
            "Đăng nhập",
            "Token",
            "Lần đăng cuối",
            "Tổng bài",
            "Đăng hôm nay",
            "Giới hạn/ngày",
            "Mặc định",
            "Hồ sơ",
            "Máy chủ proxy",
            "Lỗi gần nhất",
        ]
        headers.append("Posting permission")
        self.accounts_table = QTableWidget(0, len(headers))
        self.accounts_table.setHorizontalHeaderLabels(headers)
        self.accounts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.accounts_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.accounts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.accounts_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.accounts_table.itemSelectionChanged.connect(self._load_selected_account_into_form)
        self.accounts_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.accounts_table.customContextMenuRequested.connect(self._show_account_context_menu)
        install_table_checkboxes(self.accounts_table, column=0)
        layout.addWidget(self.accounts_table, 1)

        self.tabs.addTab(tab, "Tài khoản")

    def _build_upload_manager_tab(self) -> None:
        if FacebookUploadManagerWidget is None:
            wrapper = QWidget()
            layout = QVBoxLayout(wrapper)
            layout.setContentsMargins(0, 0, 0, 0)
            placeholder = QLabel(
                "Không thể tải giao diện Quản lý đăng bài Facebook.\n"
                f"Lỗi import: {_UPLOAD_IMPORT_ERROR}"
            )
            placeholder.setObjectName("Muted")
            placeholder.setWordWrap(True)
            layout.addWidget(placeholder)
            self.tabs.addTab(wrapper, "Quản lý đăng bài")
            return

        # Build the upload manager (which itself contains a QTabWidget with
        # Tài khoản / Quản lý đăng bài / Nhật ký / Cài đặt). The legacy page
        # already provides a form-based "Tài khoản" tab, so we drop the inner
        # duplicate and promote the remaining three pages into the outer tab
        # bar so the user sees a single flat row of tabs.
        self._upload_manager = FacebookUploadManagerWidget(owner=self)
        self._apply_upload_manager_services()
        inner = self._upload_manager.tabs
        # Drop the duplicate Tài khoản (table-based) tab.
        if inner.count() > 0:
            inner.removeTab(0)
        # Move every remaining inner tab page up to this page's outer tabs.
        while inner.count() > 0:
            page = inner.widget(0)
            label = inner.tabText(0)
            inner.removeTab(0)
            self.tabs.addTab(page, label)

    def _apply_upload_manager_services(self) -> None:
        setter = getattr(self._upload_manager, "set_auto_news_services", None)
        if not callable(setter):
            return
        setter(
            crawler_service=self._crawler_service,
            extraction_stage=self._extraction_stage,
            feed_settings_manager=self._feed_settings_manager,
        )

    # --- form actions --------------------------------------------------------

    def new_account(self) -> None:
        self.accounts_table.blockSignals(True)
        try:
            self.accounts_table.clearSelection()
            selection = self.accounts_table.selectionModel()
            if selection is not None:
                selection.clearCurrentIndex()
            for r in range(self.accounts_table.rowCount()):
                item = self.accounts_table.item(r, 0)
                if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.accounts_table.blockSignals(False)
        self.page_id_edit.clear()
        self.display_name_edit.clear()
        self.profile_key_edit.clear()
        self.proxy_edit.clear()
        self.graph_version_edit.setText(FACEBOOK_GRAPH_VERSION)
        self.page_token_edit.clear()
        self.page_token_edit.setPlaceholderText(
            "Page access token — bắt buộc; ID/tên sẽ tự lấy từ token"
        )
        self.daily_limit_spin.setValue(0)
        self.account_group_combo.setEditText("")
        self.page_id_edit.setFocus()
        self.status_message.emit("Form đã được làm sạch — nhập Page ID + token rồi nhấn Lưu.")

    def add_account_group(self) -> None:
        text, ok = QInputDialog.getText(self, "Thêm nhóm", "Tên nhóm:")
        if not ok:
            return
        name = self._normalize_group(text)
        if not name:
            return
        self._manual_groups.add(name)
        self._sync_group_controls()
        self.account_group_combo.setEditText(name)

    def _current_filter_group(self) -> str:
        """Return the group selected in the filter combo, or '' for 'all'."""
        if self.account_group_filter.currentIndex() <= 0:
            return ""
        return self._normalize_group(self.account_group_filter.currentText())

    def rename_current_group(self) -> None:
        old = self._current_filter_group()
        if not old:
            QMessageBox.information(
                self,
                "Sửa nhóm",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả nhóm').",
            )
            return
        text, ok = QInputDialog.getText(
            self, "Sửa nhóm", "Tên nhóm mới:", QLineEdit.EchoMode.Normal, old
        )
        if not ok:
            return
        new_name = self._normalize_group(text)
        if not new_name or new_name == old:
            return
        affected = 0
        for account in self._account_rows:
            if self._row_group(account) == old:
                self._merge_local_metadata(
                    account_id=account.id,
                    proxy=account.metadata.get("proxy", ""),
                    profile_key=account.metadata.get("profile_key", ""),
                    group_name=new_name,
                    daily_post_limit=int(account.metadata.get("daily_post_limit", 0) or 0),
                )
                affected += 1
        self._manual_groups.discard(old)
        self._manual_groups.add(new_name)
        self.refresh_accounts()
        self._sync_group_controls()
        idx = self.account_group_filter.findText(new_name)
        if idx >= 0:
            self.account_group_filter.setCurrentIndex(idx)
        self.status_message.emit(
            f"Đã đổi tên nhóm '{old}' thành '{new_name}' ({affected} Page)."
        )

    def delete_current_group(self) -> None:
        old = self._current_filter_group()
        if not old:
            QMessageBox.information(
                self,
                "Xoá nhóm",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả nhóm').",
            )
            return
        affected = sum(1 for a in self._account_rows if self._row_group(a) == old)
        confirm = QMessageBox.question(
            self,
            "Xoá nhóm",
            f"Xoá nhóm '{old}'? {affected} Page sẽ chuyển về 'Chưa có nhóm'.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        for account in self._account_rows:
            if self._row_group(account) == old:
                self._merge_local_metadata(
                    account_id=account.id,
                    proxy=account.metadata.get("proxy", ""),
                    profile_key=account.metadata.get("profile_key", ""),
                    group_name="",
                    daily_post_limit=int(account.metadata.get("daily_post_limit", 0) or 0),
                )
        self._manual_groups.discard(old)
        self.refresh_accounts()
        self._sync_group_controls()
        self.account_group_filter.setCurrentIndex(0)
        self.status_message.emit(f"Đã xoá nhóm '{old}' ({affected} Page).")

    def save_account(self) -> None:
        page_id = self.page_id_edit.text().strip()
        token = self.page_token_edit.text().strip()
        page_name = self.display_name_edit.text().strip()
        graph_version = normalize_facebook_graph_version(self.graph_version_edit.text())

        if not token:
            QMessageBox.warning(
                self,
                "Lưu Page Facebook",
                "Bắt buộc nhập Page access token để xác thực. Page ID và tên sẽ tự lấy từ token.",
            )
            self.error_message.emit("Lưu Page Facebook lỗi: chưa có Page access token.")
            return

        try:
            provider = self._facebook_provider()
            account = provider.save_manual_page_token(
                page_id=page_id,
                page_access_token=token,
                page_name=page_name,
                graph_version=graph_version,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Lưu Page Facebook", str(exc))
            self.error_message.emit(f"Lưu Page Facebook thất bại: {exc}")
            return

        # Provider only stores the validated token + page metadata; persist the
        # form-only metadata (proxy/profile/group/limit) afterwards.
        self._merge_local_metadata(
            account_id=account.id,
            proxy=self.proxy_edit.text().strip(),
            profile_key=self.profile_key_edit.text().strip(),
            group_name=self._normalize_group(self.account_group_combo.currentText()),
            daily_post_limit=int(self.daily_limit_spin.value()),
        )

        display = account.display_name or account.page_id or page_id
        self.status_message.emit(f"Đã lưu Page Facebook {display}.")
        self.page_token_edit.clear()
        self.refresh_accounts()
        self.refresh_facebook_accounts()

    def update_selected_account(self) -> None:
        account = self._selected_account()
        if account is None:
            QMessageBox.warning(
                self,
                "Cập nhật mục chọn",
                "Hãy tick chọn một Page Facebook trước khi cập nhật.",
            )
            self.error_message.emit("Chọn một Page Facebook trước khi cập nhật.")
            return

        dialog = _FacebookAccountEditDialog(account, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.status_message.emit("Đã hủy cập nhật Page Facebook.")
            return
        values = dialog.values()

        token = values["token"]
        page_id = values["page_id"] or account.page_id or account.account_id
        graph_version = normalize_facebook_graph_version(values["graph_version"])
        page_name = values["display_name"] or account.display_name

        if token:
            try:
                provider = self._facebook_provider()
                account = provider.save_manual_page_token(
                    page_id=page_id,
                    page_access_token=token,
                    page_name=page_name,
                    graph_version=graph_version,
                )
            except Exception as exc:
                QMessageBox.warning(self, "Cập nhật Page Facebook", str(exc))
                self.error_message.emit(f"Cập nhật Page Facebook thất bại: {exc}")
                return

        self._merge_local_metadata(
            account_id=account.id,
            proxy=values["proxy"],
            profile_key=values["profile_key"],
            group_name=self._normalize_group(values["group_name"]),
            daily_post_limit=int(values["daily_post_limit"]),
            display_name=page_name,
        )
        label = page_name or account.page_id
        QMessageBox.information(self, "Cập nhật mục chọn", f"Đã cập nhật Page {label}.")
        self.status_message.emit(f"Đã cập nhật Page {label}.")
        self.page_token_edit.clear()
        self.refresh_accounts()
        self.refresh_facebook_accounts()

    def delete_selected_accounts(self) -> None:
        accounts = self._checked_or_selected_accounts()
        if not accounts:
            self.error_message.emit("Chọn Page Facebook cần xóa.")
            return
        names = ", ".join(a.display_name or a.page_id or a.id for a in accounts)
        reply = QMessageBox.question(
            self,
            "Xóa Page Facebook",
            f"Xóa {len(accounts)} Page khỏi phần mềm?\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for acc in accounts:
            try:
                self.account_manager.delete_account("facebook-reels", acc.id)
            except Exception as exc:
                self.error_message.emit(f"Xóa Page {acc.display_name or acc.id} lỗi: {exc}")
        self.status_message.emit(f"Đã xóa {len(accounts)} Page.")
        self.refresh_accounts()
        self.refresh_facebook_accounts()

    def check_selected_account(self) -> None:
        account = self._selected_account()
        if account is None:
            QMessageBox.warning(self, "Kiểm tra phiên", "Hãy tick chọn một Page Facebook trước khi kiểm tra.")
            self.error_message.emit("Chọn một Page Facebook trước khi kiểm tra.")
            return
        token_input = self.page_token_edit.text()
        try:
            result = self.account_manager.check_account("facebook-reels", account.id)
        except Exception as exc:
            QMessageBox.warning(self, "Kiểm tra phiên", f"Kiểm tra Page lỗi: {exc}")
            self.error_message.emit(f"Kiểm tra Page lỗi: {exc}")
            return
        message = str(result.get("message") or "Kiểm tra thành công.")
        label = str(result.get("display_name") or account.display_name or account.page_id)
        if result.get("ok"):
            QMessageBox.information(self, "Kiểm tra phiên", f"{label}: {message}")
            self.status_message.emit(f"{label}: {message}")
        else:
            QMessageBox.warning(self, "Kiểm tra phiên", f"{label}: {message}")
            self.error_message.emit(f"{label}: {message}")
        self.refresh_accounts()
        refreshed = next(
            (item for item in self._account_rows if item.id == account.id),
            account,
        )
        page_id = result.get("page_id") or account.page_id or account.account_id or ""
        display_name = result.get("display_name") or account.display_name or ""
        self.page_id_edit.setText(str(page_id))
        self.display_name_edit.setText(str(display_name))
        self.token_status_label.setText(str(getattr(refreshed, "token_status_label", result.get("status") or "Chua kiem tra")))
        missing = result.get("missing_scopes") or []
        permission = result.get("posting_permission_label") or (
            "OK co the dang" if result.get("ok") else
            ("Thieu " + ", ".join(str(item) for item in missing) if missing else getattr(refreshed, "posting_permission_label", "Chua kiem tra"))
        )
        self.posting_permission_label.setText(str(permission))
        self.page_token_edit.setText(token_input)

    def set_selected_as_default(self) -> None:
        account = self._selected_account()
        if account is None:
            QMessageBox.warning(self, "Đặt mặc định", "Hãy tick chọn một Page trước khi đặt mặc định.")
            self.error_message.emit("Chọn một Page trước khi đặt mặc định.")
            return
        try:
            self.account_manager.set_default_account("facebook-reels", account.id)
        except Exception as exc:
            QMessageBox.warning(self, "Đặt mặc định", f"Đặt mặc định lỗi: {exc}")
            self.error_message.emit(f"Đặt mặc định lỗi: {exc}")
            return
        label = account.display_name or account.page_id
        QMessageBox.information(self, "Đặt mặc định", f"Đã đặt {label} làm Page mặc định.")
        self.status_message.emit(f"Đã đặt {label} làm Page mặc định.")
        self.refresh_accounts()

    def open_selected_profile(self) -> None:
        account = self._selected_account()
        if account is None:
            self.error_message.emit("Chọn một Page trước khi mở.")
            return
        page_id = account.page_id or account.account_id
        if not page_id:
            self.error_message.emit("Page chưa có Page ID hợp lệ.")
            return
        webbrowser.open(f"https://facebook.com/{page_id}")

    def open_oauth_dialog(self) -> None:
        self.open_account_manager("facebook-reels")

    def show_guide(self) -> None:
        dialog = FacebookGuideDialog(self)
        dialog.exec()

    # --- table data ----------------------------------------------------------

    def refresh_accounts(self) -> None:
        try:
            self._account_rows = self.account_manager.list_accounts("facebook-reels")
        except Exception as exc:
            self._account_rows = []
            self.error_message.emit(f"Tải danh sách Page Facebook lỗi: {exc}")
        self._sync_group_controls()
        self._render_account_rows()

    def _render_account_rows(self) -> None:
        rows = list(self._account_rows)
        if self.account_group_filter.currentIndex() > 0:
            group_filter = self._normalize_group(self.account_group_filter.currentText())
            if group_filter:
                rows = [r for r in rows if self._row_group(r) == group_filter]

        # Preserve which Pages were checked / highlighted across the rebuild.
        # check_account/set_default/etc. all call refresh_accounts() at the end,
        # which calls setRowCount(0) — that wipes the checkbox column and the
        # selection model. The next click on a context-menu action then sees an
        # empty selection and bails out with "Hãy tick chọn một Page".
        prior_checked: set[str] = set()
        for r in range(self.accounts_table.rowCount()):
            cell = self.accounts_table.item(r, 0)
            if cell is None:
                continue
            if cell.checkState() == Qt.CheckState.Checked:
                prior_checked.add(str(cell.data(Qt.ItemDataRole.UserRole) or ""))
        prior_selected: set[str] = set()
        selection = self.accounts_table.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                cell = self.accounts_table.item(index.row(), 0)
                if cell is not None:
                    prior_selected.add(str(cell.data(Qt.ItemDataRole.UserRole) or ""))

        self.accounts_table.setRowCount(0)
        rows_to_reselect: list[int] = []
        for row in rows:
            r = self.accounts_table.rowCount()
            self.accounts_table.insertRow(r)
            check_item = make_checkable_item(
                "", data=row.id, checked=row.id in prior_checked
            )
            self.accounts_table.setItem(r, 0, check_item)
            self.accounts_table.setItem(r, 1, _ro(row.id))
            self.accounts_table.setItem(r, 2, _ro(row.page_id or row.account_id))
            self.accounts_table.setItem(r, 3, _ro(row.display_name))
            self.accounts_table.setItem(r, 4, _ro(self._row_group(row)))
            self.accounts_table.setItem(r, 5, _ro("Đã kết nối" if row.access_token_encrypted else "Chưa"))
            self.accounts_table.setItem(r, 6, _ro(row.token_status_label))
            self.accounts_table.setItem(r, 7, _ro(_format_timestamp(row.last_checked_at)))
            self.accounts_table.setItem(r, 8, _ro(str(row.metadata.get("total_posts") or "")))
            self.accounts_table.setItem(r, 9, _ro(str(row.metadata.get("posts_today") or "")))
            self.accounts_table.setItem(r, 10, _ro(str(row.metadata.get("daily_post_limit") or "")))
            self.accounts_table.setItem(r, 11, _ro("Mặc định" if row.is_default else ""))
            self.accounts_table.setItem(r, 12, _ro(str(row.metadata.get("profile_key") or "")))
            self.accounts_table.setItem(r, 13, _ro(str(row.metadata.get("proxy") or "")))
            last_error = str(row.metadata.get("last_error") or "")
            err_item = _ro(last_error)
            if last_error:
                err_item.setForeground(QColor("#dc2626"))
            self.accounts_table.setItem(r, 14, err_item)
            self.accounts_table.setItem(r, 15, _ro(getattr(row, "posting_permission_label", "Chua kiem tra")))
            if row.id in prior_selected:
                rows_to_reselect.append(r)

        for r in rows_to_reselect:
            self.accounts_table.selectRow(r)

    def _show_account_context_menu(self, pos) -> None:
        # If right-click landed on a row, highlight it so the user sees what
        # the menu will act on. But DON'T overwrite an existing checkbox-based
        # selection — checked rows take priority in _selected_account() and
        # the user expected those to stay in play.
        row = self.accounts_table.rowAt(pos.y())
        if row >= 0 and not checked_table_rows(self.accounts_table):
            self.accounts_table.selectRow(row)
        # has_account previously was just `row >= 0`, which meant right-clicking
        # in the empty space below the rows (or between rows) silently disabled
        # every action — even when the user had a Page checked. That looked
        # exactly like "the menu randomly stops working".
        has_account = row >= 0 or bool(self._checked_or_selected_accounts())
        menu = QMenu(self)
        new_action = menu.addAction("Tài khoản mới")
        new_action.triggered.connect(self.new_account)
        select_all = menu.addAction("Chọn tất cả")
        select_all.triggered.connect(lambda: set_table_checkboxes(self.accounts_table, True))
        clear_action = menu.addAction("Bỏ chọn")
        clear_action.triggered.connect(lambda: set_table_checkboxes(self.accounts_table, False))
        menu.addSeparator()
        update_action = menu.addAction("Cập nhật mục chọn")
        update_action.triggered.connect(self.update_selected_account)
        delete_action = menu.addAction("Xóa mục chọn")
        delete_action.triggered.connect(self.delete_selected_accounts)
        check_action = menu.addAction("Kiểm tra phiên")
        check_action.triggered.connect(self.check_selected_account)
        default_action = menu.addAction("Đặt làm mặc định")
        default_action.triggered.connect(self.set_selected_as_default)
        open_action = menu.addAction("Mở Page Facebook")
        open_action.triggered.connect(self.open_selected_profile)
        for action in (update_action, delete_action, check_action, default_action, open_action):
            action.setEnabled(has_account)
        menu.exec(self.accounts_table.viewport().mapToGlobal(pos))

    def _load_selected_account_into_form(self) -> None:
        account = self._selected_account()
        if account is None:
            return
        self.page_id_edit.setText(account.page_id or account.account_id)
        self.display_name_edit.setText(account.display_name)
        self.account_group_combo.setEditText(self._row_group(account))
        self.profile_key_edit.setText(str(account.metadata.get("profile_key") or ""))
        self.proxy_edit.setText(str(account.metadata.get("proxy") or ""))
        self.daily_limit_spin.setValue(int(account.metadata.get("daily_post_limit") or 0))
        self.graph_version_edit.setText(
            normalize_facebook_graph_version(account.metadata.get("graph_version"))
        )
        self.token_status_label.setText(str(account.token_status_label))
        self.posting_permission_label.setText(str(getattr(account, "posting_permission_label", "Chua kiem tra")))
        # Stored tokens stay encrypted; an empty field means "keep current token"
        # so the user opts in to rotating by typing a new value.
        self.page_token_edit.clear()
        self.page_token_edit.setPlaceholderText(
            "Để trống nếu không đổi token; nhập token mới để xoay vòng."
        )

    # --- helpers -------------------------------------------------------------

    def _ensure_account_services(self) -> None:
        if self.account_manager is not None and self.vault is not None:
            return
        try:
            from app.core.accounts.account_manager import AccountManager
            from app.core.reup.token_store import TokenVault
        except Exception as exc:
            self.error_message.emit(f"Facebook account service import lỗi: {exc}")
            return
        self.vault = TokenVault()
        self.account_manager = AccountManager(legacy_vault=self.vault)

    def _facebook_provider(self):
        if self._provider is None:
            self._provider = self.account_manager.provider("facebook-reels")
        return self._provider

    def _selected_account(self):
        rows = self._checked_or_selected_accounts()
        return rows[0] if rows else None

    def _checked_or_selected_accounts(self) -> list:
        indexes = checked_or_selected_table_rows(self.accounts_table)
        accounts: list = []
        for r in indexes:
            item = self.accounts_table.item(r, 0)
            if item is None:
                continue
            account_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            account = next((a for a in self._account_rows if a.id == account_id), None)
            if account is not None:
                accounts.append(account)
        return accounts

    def _merge_local_metadata(
        self,
        *,
        account_id: str,
        proxy: str = "",
        profile_key: str = "",
        group_name: str = "",
        daily_post_limit: int = 0,
        display_name: str = "",
    ) -> None:
        row = self.account_manager.database.get_social_account(account_id)
        if not row:
            return
        from app.core.accounts.models import SocialAccount

        account = SocialAccount.from_row(row)
        metadata = dict(account.metadata)
        metadata["proxy"] = proxy
        metadata["profile_key"] = profile_key
        metadata["group_name"] = group_name
        if daily_post_limit > 0:
            metadata["daily_post_limit"] = int(daily_post_limit)
        else:
            metadata.pop("daily_post_limit", None)
        if display_name:
            account.display_name = display_name
        account.metadata = metadata
        self.account_manager.database.upsert_social_account(account.to_record())

    @staticmethod
    def _normalize_group(value: object) -> str:
        return str(value or "").strip()

    def _row_group(self, account) -> str:
        return str(account.metadata.get("group_name") or "")

    def _sync_group_controls(self) -> None:
        groups = {self._row_group(a) for a in self._account_rows if self._row_group(a)}
        groups |= self._manual_groups
        sorted_groups = sorted(groups)
        self._refill_group_combo(self.account_group_combo, sorted_groups, with_all=False)
        self._refill_group_combo(self.account_group_filter, sorted_groups, with_all=True)

    @staticmethod
    def _refill_group_combo(combo: QComboBox, groups: list[str], *, with_all: bool) -> None:
        current = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        if with_all:
            combo.addItem("Tất cả nhóm")
        for group in groups:
            combo.addItem(group)
        if current:
            idx = combo.findText(current)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setEditText(current)
        combo.blockSignals(False)


# --- module helpers ----------------------------------------------------------


def _ro(text: object) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text or ""))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _format_timestamp(ts: float | int) -> str:
    try:
        ts = float(ts or 0)
    except Exception:
        return ""
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


# --- Facebook account edit dialog --------------------------------------------


class _FacebookAccountEditDialog(QDialog):
    """Dialog popup để chỉnh sửa Page Facebook đang chọn.

    Hiển thị form gồm Page ID, Tên hiển thị, Nhóm, Hồ sơ, Giới hạn/ngày,
    Proxy, Graph API và Page token. User chỉ cần đổi field cần sửa rồi nhấn
    "Lưu" — các field bỏ trống sẽ giữ nguyên giá trị cũ (trừ token: rỗng =
    không xoay vòng token).
    """

    def __init__(self, account, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sửa Page Facebook")
        self.setMinimumWidth(520)

        metadata = dict(getattr(account, "metadata", {}) or {})

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        intro = QLabel(
            "Chỉnh sửa thông tin Page. Để trống Page token nếu không muốn "
            "xoay vòng token; các field còn lại sẽ ghi đè giá trị hiện tại."
        )
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        layout.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.page_id_edit = QLineEdit(account.page_id or account.account_id or "")
        self.display_name_edit = QLineEdit(account.display_name or "")
        self.group_edit = QLineEdit(str(metadata.get("group_name") or ""))
        self.profile_edit = QLineEdit(str(metadata.get("profile_key") or ""))
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 500)
        self.daily_limit_spin.setValue(int(metadata.get("daily_post_limit") or 0))
        self.proxy_edit = QLineEdit(str(metadata.get("proxy") or ""))
        self.graph_version_edit = QLineEdit(
            normalize_facebook_graph_version(metadata.get("graph_version"))
        )
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(
            "Để trống nếu không đổi token; nhập token mới để xoay vòng."
        )

        form.addRow("Page ID", self.page_id_edit)
        form.addRow("Tên hiển thị", self.display_name_edit)
        form.addRow("Nhóm", self.group_edit)
        form.addRow("Hồ sơ", self.profile_edit)
        form.addRow("Giới hạn/ngày", self.daily_limit_spin)
        form.addRow("Máy chủ proxy", self.proxy_edit)
        form.addRow("Graph API", self.graph_version_edit)
        form.addRow("Page token", self.token_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Lưu")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Hủy")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        return {
            "page_id": self.page_id_edit.text().strip(),
            "display_name": self.display_name_edit.text().strip(),
            "group_name": self.group_edit.text().strip(),
            "profile_key": self.profile_edit.text().strip(),
            "daily_post_limit": int(self.daily_limit_spin.value()),
            "proxy": self.proxy_edit.text().strip(),
            "graph_version": self.graph_version_edit.text().strip(),
            "token": self.token_edit.text().strip(),
        }


# --- Facebook guide dialog ---------------------------------------------------


class _CopyRow(QFrame):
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


class FacebookGuideDialog(QDialog):
    """Hướng dẫn chi tiết cách lấy Page ID + Page Access Token cho Facebook.

    Thiết kế: chia thành các bước rõ ràng, mỗi bước có:
      - Tiêu đề + mô tả ngắn
      - Link bấm được mở trình duyệt (QLabel với openExternalLinks)
      - Khối "copy" cho permission scope, URL, tên Use Case … để người
        dùng dán thẳng vào trang Meta for Developers, không cần gõ tay.
    """

    VIDEO_TUTORIAL_URL = "https://www.youtube.com/watch?v=pWVFRmgB9wA"
    GRAPH_EXPLORER_URL = "https://developers.facebook.com/tools/explorer/"
    APPS_URL = "https://developers.facebook.com/apps/"
    DOCS_PAGE_TOKEN_URL = (
        "https://developers.facebook.com/docs/pages/access-tokens/"
    )
    DOCS_LONG_LIVED_URL = (
        "https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/"
    )
    DEBUG_TOKEN_URL = "https://developers.facebook.com/tools/debug/accesstoken/"

    PERMISSIONS = (
        "pages_show_list,"
        "pages_read_engagement,"
        "pages_manage_posts,"
        "pages_manage_metadata,"
        "publish_video"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Hướng dẫn lấy Page ID + Page Access Token")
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

        title = QLabel("Hướng dẫn chi tiết — Lấy Page Access Token Facebook")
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

        # Khối copy URL video để người dùng có thể copy nhanh
        outer.addWidget(_CopyRow(self.VIDEO_TUTORIAL_URL))

        intro = QLabel(
            "Có 2 cách. <b>Cách A</b> dùng Graph API Explorer (nhanh, không cần "
            "tạo App Review). <b>Cách B</b> dùng OAuth chính thức trong app của "
            "bạn. Khi điền vào form, bắt buộc có <b>Page Access Token</b>; "
            "Page ID và Tên hiển thị sẽ tự lấy từ token."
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

        # ===== Cách A: Graph API Explorer ========================================
        body_layout.addWidget(self._section_header("CÁCH A — Graph API Explorer (khuyến nghị)"))

        body_layout.addWidget(
            self._step_card(
                "Bước A1. Mở Graph API Explorer",
                [
                    "Bấm link sau để mở trang Explorer trong trình duyệt:",
                ],
                link_label="Mở Graph API Explorer",
                link_url=self.GRAPH_EXPLORER_URL,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A2. Chọn App của bạn",
                [
                    "Ở góc phải trên, mục <b>Meta App</b> → chọn app bạn vừa tạo "
                    "(ví dụ <i>GETTOKEN</i>). Nếu chưa có app, mở:",
                ],
                link_label="Trang quản lý Apps",
                link_url=self.APPS_URL,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A3. Chọn loại token = User Token",
                [
                    "Mục <b>User or Page</b> → chọn <b>User Token</b>.",
                    "Mục <b>Permissions</b> → bấm <b>Add a Permission</b> và "
                    "tick đủ 5 quyền sau (hoặc dán cả chuỗi vào ô tìm kiếm "
                    "permissions, từng cái một):",
                ],
                copy_value=self.PERMISSIONS,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A4. Generate Access Token",
                [
                    "Bấm nút <b>Generate Access Token</b> màu xanh → cửa sổ "
                    "Facebook bật ra → đăng nhập tài khoản admin của Page → "
                    "bấm <b>Continue as …</b> → chọn các Page bạn muốn quản lý "
                    "→ <b>Continue</b> → tick toàn bộ quyền → <b>Save</b>.",
                    "Sau đó ô Access Token sẽ hiện chuỗi dài bắt đầu bằng "
                    "<code>EAA…</code>. Đây là <b>User Access Token</b>, "
                    "<u>chưa</u> phải Page Token.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A5. Đổi sang Page Access Token",
                [
                    "Trong ô query bên dưới, dán đúng chuỗi sau và bấm "
                    "<b>Submit</b>:",
                ],
                copy_value="me/accounts?fields=id,name,access_token",
                extra_lines=[
                    "Kết quả trả về JSON có dạng:",
                ],
                code_block=(
                    '{\n'
                    '  "data": [\n'
                    '    {\n'
                    '      "id": "1234567890",            ← đây là Page ID\n'
                    '      "name": "Tên Fanpage",\n'
                    '      "access_token": "EAA..."        ← đây là Page Access Token\n'
                    '    }\n'
                    '  ]\n'
                    '}'
                ),
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A6. Dán vào NewsFlow",
                [
                    "Quay lại form <b>Quản lý Facebook</b>:",
                    "• <b>Page token</b>: dán chuỗi <code>access_token</code> ở Bước A5.",
                    "• <b>Page ID</b>: có thể bỏ trống (phần mềm tự lấy từ token) "
                    "hoặc dán field <code>id</code> ở Bước A5.",
                    "• <b>Graph API</b>: giữ <code>v25.0</code>.",
                    "Bấm <b>Lưu tài khoản Facebook</b>. Phần mềm sẽ gọi Graph API "
                    "để xác thực; token sai sẽ bị từ chối ngay.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước A7. (Tuỳ chọn) Đổi sang Long-Lived Token (60 ngày)",
                [
                    "Token mặc định ở Explorer chỉ sống ~1–2 giờ. Để dùng lâu, "
                    "đổi sang Long-Lived bằng cách gọi:",
                ],
                copy_value=(
                    "https://graph.facebook.com/v25.0/oauth/access_token"
                    "?grant_type=fb_exchange_token"
                    "&client_id=APP_ID"
                    "&client_secret=APP_SECRET"
                    "&fb_exchange_token=USER_TOKEN_NGAN_HAN"
                ),
                extra_lines=[
                    "Thay <code>APP_ID</code>, <code>APP_SECRET</code> (lấy ở "
                    "<i>Dashboard → App settings → Basic</i>) và "
                    "<code>USER_TOKEN_NGAN_HAN</code> bằng token vừa lấy ở A4. "
                    "Mở URL trên trong trình duyệt → nhận token mới sống 60 ngày "
                    "→ lặp lại Bước A5 với token mới này để ra <b>Page Token "
                    "vĩnh viễn</b> (Page Token đổi từ Long-Lived User Token sẽ "
                    "không có ngày hết hạn).",
                ],
                link_label="Tài liệu chính thức về Long-Lived Token",
                link_url=self.DOCS_LONG_LIVED_URL,
            )
        )

        # ===== Cách B: OAuth ngay trong app =====================================
        body_layout.addWidget(self._section_header("CÁCH B — Bấm “Kết nối Page Facebook” (OAuth tự động)"))

        body_layout.addWidget(
            self._step_card(
                "Bước B1. Khai báo App ID + App Secret",
                [
                    "Mở Dashboard app → <i>App settings → Basic</i> → copy:",
                    "• <b>App ID</b>",
                    "• <b>App secret</b> (bấm <i>Show</i>, nhập mật khẩu Facebook).",
                    "Quay lại NewsFlow → mục cấu hình OAuth → dán 2 giá trị này "
                    "→ bấm <b>Lưu cấu hình OAuth</b>.",
                ],
                link_label="Mở Dashboard Apps",
                link_url=self.APPS_URL,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước B2. Thêm Use Case có quyền quản lý Page",
                [
                    "Trong Dashboard app → <b>Use cases</b> → bấm "
                    "<b>Add use cases</b> → chọn <i>Engage with customers on "
                    "your Facebook Page</i> hoặc <i>Manage everything on your "
                    "Page</i> → <b>Customize</b> → tab <b>Permissions</b> → "
                    "<b>Add</b> đủ các permission sau:",
                ],
                copy_value=self.PERMISSIONS,
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước B3. Khai báo Valid OAuth Redirect URI",
                [
                    "Cũng trong Use Case → tab <b>Settings</b> → mục "
                    "<b>Valid OAuth Redirect URIs</b> → thêm chính xác URL "
                    "callback mà NewsFlow log ra ở console khi bấm "
                    "<b>Kết nối Page Facebook</b> (thường có dạng):",
                ],
                copy_value="http://127.0.0.1:8765/oauth/facebook/callback",
                extra_lines=[
                    "Bấm <b>Save Changes</b>. Sai URI → Facebook trả lỗi "
                    "<i>URL Blocked</i>.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Bước B4. Bấm “Kết nối Page Facebook”",
                [
                    "Quay lại NewsFlow → bấm <b>Kết nối Page Facebook</b>. "
                    "Trình duyệt mở ra, đăng nhập, chọn Page → cho phép quyền. "
                    "Phần mềm tự đổi sang Page Token và lưu vào danh sách bên dưới.",
                ],
            )
        )

        # ===== Khắc phục sự cố ==================================================
        body_layout.addWidget(self._section_header("KHẮC PHỤC SỰ CỐ THƯỜNG GẶP"))

        body_layout.addWidget(
            self._step_card(
                "Token bị từ chối / hết hạn",
                [
                    "Dán token vào Access Token Debugger để xem hạn dùng và "
                    "scope hiện có:",
                ],
                link_label="Mở Access Token Debugger",
                link_url=self.DEBUG_TOKEN_URL,
                extra_lines=[
                    "• Nếu <i>Expires</i> = <i>never</i> và <i>Type</i> = "
                    "<i>Page</i> → token OK.",
                    "• Nếu thiếu permission <code>publish_video</code> hoặc "
                    "<code>pages_manage_posts</code> → quay lại Bước A3 / B2 "
                    "tick lại quyền.",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Lỗi (#200) Permissions error khi đăng",
                [
                    "App đang ở <b>Development Mode</b> mà tài khoản đăng "
                    "không phải Admin/Tester. Có 2 cách xử lý:",
                    "• Vào Dashboard → <b>App Roles → Roles</b> → thêm tài "
                    "khoản đó làm Tester.",
                    "• Hoặc gửi App Review để chuyển sang Live Mode (chỉ cần "
                    "khi nhiều người dùng).",
                ],
            )
        )

        body_layout.addWidget(
            self._step_card(
                "Tài liệu chính thức",
                [
                    "Đọc thêm về Page Access Token tại:",
                ],
                link_label="developers.facebook.com — Page Access Tokens",
                link_url=self.DOCS_PAGE_TOKEN_URL,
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
            layout.addWidget(_CopyRow(copy_value))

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
