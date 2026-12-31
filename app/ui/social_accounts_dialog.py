from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.accounts.account_manager import AccountManager
from app.core.accounts.models import SocialAccount, platform_label, status_label
from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION, normalize_facebook_graph_version
from app.core.reup.models import normalize_platform
from app.core.workers.worker import FunctionWorker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ACCOUNT_SETUP_DOC = PROJECT_ROOT / "docs" / "ACCOUNT_SETUP.md"
ACCOUNT_SETUP_DOCS = {
    "youtube": PROJECT_ROOT / "docs" / "ACCOUNT_SETUP_YOUTUBE.md",
    "facebook-reels": PROJECT_ROOT / "docs" / "ACCOUNT_SETUP_FACEBOOK.md",
    "tiktok": PROJECT_ROOT / "docs" / "ACCOUNT_SETUP_TIKTOK.md",
}


class PlatformAccountDialog(QDialog):
    """Dialog for managing accounts of a single platform"""
    account_changed = Signal()

    def __init__(self, manager: AccountManager, platform: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.manager = manager
        self.platform = normalize_platform(platform)
        self.setWindowTitle(f"Quản lý tài khoản {platform_label(self.platform)}")
        self.setMinimumSize(980, 600)
        self.resize(1120, 680)
        self.thread_pool = QThreadPool.globalInstance()
        self._worker: FunctionWorker | None = None

        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(16, 16, 16, 16)
        self.root.setSpacing(12)
        
        self._build_header()
        self._build_credentials()
        self._build_actions()
        self._build_table()
        self._build_log()
        self._build_footer()
        
        self.load_credentials()
        self.refresh_accounts()

    def _build_header(self) -> None:
        title = QLabel(f"Quản lý tài khoản {platform_label(self.platform)}")
        title.setObjectName("panelTitle")
        self.root.addWidget(title)

        hint = QLabel(
            "Kết nối bằng OAuth/API chính thức. Phần mềm không nhập mật khẩu, không lấy cookie trình duyệt, không vượt captcha hoặc 2FA."
        )
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        self.root.addWidget(hint)

    def _build_credentials(self) -> None:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        title = QLabel(f"Cấu hình OAuth {platform_label(self.platform)}")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        form = QFormLayout()
        self.primary_id = QLineEdit()
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.graph_version = QLineEdit(FACEBOOK_GRAPH_VERSION)
        if self.platform == "youtube":
            self.primary_id.setPlaceholderText("YOUTUBE_CLIENT_ID")
            self.secret.setPlaceholderText("YOUTUBE_CLIENT_SECRET")
            form.addRow("Client ID", self.primary_id)
            form.addRow("Client secret", self.secret)
        elif self.platform == "facebook-reels":
            self.primary_id.setPlaceholderText("FACEBOOK_APP_ID")
            self.secret.setPlaceholderText("FACEBOOK_APP_SECRET")
            self.graph_version.setPlaceholderText(FACEBOOK_GRAPH_VERSION)
            form.addRow("App ID", self.primary_id)
            form.addRow("App secret", self.secret)
            form.addRow("Graph version", self.graph_version)
        else:
            self.primary_id.setPlaceholderText("TIKTOK_CLIENT_KEY")
            self.secret.setPlaceholderText("TIKTOK_CLIENT_SECRET")
            form.addRow("Client key", self.primary_id)
            form.addRow("Client secret", self.secret)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.save_credentials_button = QPushButton("Lưu cấu hình OAuth")
        self.save_credentials_button.clicked.connect(self.save_credentials)
        row.addWidget(self.save_credentials_button)
        self.guide_button = QPushButton("Hướng dẫn lấy API/OAuth")
        self.guide_button.clicked.connect(lambda _checked=False: open_account_setup_doc(self.platform))
        row.addWidget(self.guide_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.root.addWidget(box)

    def _build_actions(self) -> None:
        row = QHBoxLayout()
        self.add_button = QPushButton("Thêm tài khoản")
        self.login_button = QPushButton("Đăng nhập / Kết nối")
        self.check_button = QPushButton("Kiểm tra tài khoản")
        self.refresh_token_button = QPushButton("Làm mới token")
        self.default_button = QPushButton("Đặt mặc định")
        self.delete_button = QPushButton("Xóa tài khoản")
        self.delete_button.setObjectName("dangerButton")
        for button in (
            self.add_button,
            self.login_button,
            self.check_button,
            self.refresh_token_button,
            self.default_button,
            self.delete_button,
        ):
            button.setMinimumHeight(34)
            row.addWidget(button)
        row.addStretch(1)
        self.root.addLayout(row)

        self.add_button.clicked.connect(self.start_login)
        self.login_button.clicked.connect(self.start_login)
        self.check_button.clicked.connect(lambda: self.check_account(self.selected_account_id()))
        self.refresh_token_button.clicked.connect(lambda: self.refresh_token(self.selected_account_id()))
        self.default_button.clicked.connect(lambda: self.set_default(self.selected_account_id()))
        self.delete_button.clicked.connect(lambda: self.delete_account(self.selected_account_id()))

    def _build_table(self) -> None:
        headers = [
            "Nền tảng",
            "Tên tài khoản/kênh/page",
            "Account ID / Channel ID / Page ID / Open ID",
            "Trạng thái",
            "Quyền đăng bài",
            "Token status",
            "Lần kiểm tra cuối",
            "Mặc định",
            "Kiểm tra",
            "Xóa",
        ]
        self.table = QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(280)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.root.addWidget(self.table, 1)

    def _build_log(self) -> None:
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(110)
        self.log.setPlaceholderText("Kết quả kết nối/kiểm tra tài khoản")
        self.root.addWidget(self.log)

    def _build_footer(self) -> None:
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_button = QPushButton("Đóng")
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.close_button)
        self.root.addLayout(footer)

    def load_credentials(self) -> None:
        values = self.manager.load_credentials(self.platform)
        if self.platform == "youtube":
            self.primary_id.setText(values.get("client_id", ""))
            self.secret.setText(values.get("client_secret", ""))
        elif self.platform == "facebook-reels":
            self.primary_id.setText(values.get("app_id", ""))
            self.secret.setText(values.get("app_secret", ""))
            self.graph_version.setText(normalize_facebook_graph_version(values.get("graph_version")))
        else:
            self.primary_id.setText(values.get("client_key", ""))
            self.secret.setText(values.get("client_secret", ""))

    def save_credentials(self) -> None:
        if self.platform == "youtube":
            payload = {"client_id": self.primary_id.text().strip(), "client_secret": self.secret.text().strip()}
        elif self.platform == "facebook-reels":
            payload = {
                "app_id": self.primary_id.text().strip(),
                "app_secret": self.secret.text().strip(),
                "graph_version": normalize_facebook_graph_version(self.graph_version.text()),
            }
        else:
            payload = {"client_key": self.primary_id.text().strip(), "client_secret": self.secret.text().strip()}
        self.manager.save_credentials(self.platform, payload)
        self.append_log("Đã lưu cấu hình OAuth vào thư mục người dùng.")

    def refresh_accounts(self) -> None:
        accounts = self.manager.list_accounts(self.platform)
        selected = self.selected_account_id()
        self.table.setRowCount(len(accounts))
        for row, account in enumerate(accounts):
            self._set_item(row, 0, platform_label(account.platform), account.id)
            self._set_item(row, 1, account.display_name, account.id)
            self._set_item(row, 2, account.public_id, account.id)
            self._set_item(row, 3, status_label(account.status), account.id)
            self._set_item(row, 4, account.posting_permission_label, account.id)
            self._set_item(row, 5, account.token_status_label, account.id)
            self._set_item(row, 6, _format_time(account.last_checked_at), account.id)
            default_button = QPushButton("Mặc định" if account.is_default else "Đặt")
            default_button.clicked.connect(lambda _checked=False, account_id=account.id: self.set_default(account_id))
            self.table.setCellWidget(row, 7, default_button)
            check_button = QPushButton("Kiểm tra")
            check_button.clicked.connect(lambda _checked=False, account_id=account.id: self.check_account(account_id))
            self.table.setCellWidget(row, 8, check_button)
            delete_button = QPushButton("Xóa")
            delete_button.setObjectName("dangerButton")
            delete_button.clicked.connect(lambda _checked=False, account_id=account.id: self.delete_account(account_id))
            self.table.setCellWidget(row, 9, delete_button)
            if account.id == selected:
                self.table.selectRow(row)
        self._update_buttons()

    def _set_item(self, row: int, col: int, text: str, account_id: str) -> None:
        item = QTableWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, account_id)
        item.setToolTip(text)
        self.table.setItem(row, col, item)

    def selected_account_id(self) -> str:
        row = self.table.currentRow()
        if row < 0:
            return ""
        item = self.table.item(row, 0)
        value = item.data(Qt.ItemDataRole.UserRole) if item else ""
        return str(value or "")

    def start_login(self) -> None:
        self.save_credentials()
        if self.platform == "youtube":
            self.append_log(
                "Neu Google bao Access blocked: them email dang nhap vao OAuth consent screen > Audience/Test users "
                "hoac publish/verify app trong Google Cloud."
            )
        self._run_worker(
            "Đang mở trình duyệt để đăng nhập OAuth...",
            lambda: self.manager.start_login(self.platform),
            lambda result: self._after_login(result),
        )

    def check_account(self, account_id: str) -> None:
        if not account_id:
            self.append_log("Chưa chọn tài khoản để kiểm tra.")
            return
        self._run_worker(
            f"Đang kiểm tra {platform_label(self.platform)}...",
            lambda: self.manager.check_account(self.platform, account_id),
            lambda result: self._after_check(result),
        )

    def refresh_token(self, account_id: str) -> None:
        if not account_id:
            self.append_log("Chưa chọn tài khoản để làm mới token.")
            return
        self._run_worker(
            f"Đang làm mới token {platform_label(self.platform)}...",
            lambda: self.manager.refresh_token(self.platform, account_id),
            lambda result: self._after_refresh(result),
        )

    def set_default(self, account_id: str) -> None:
        if not account_id:
            return
        self.manager.set_default_account(self.platform, account_id)
        self.append_log("Đã đặt tài khoản mặc định.")
        self.refresh_accounts()
        self.account_changed.emit()

    def delete_account(self, account_id: str) -> None:
        if not account_id:
            return
        answer = QMessageBox.question(
            self,
            "Xóa tài khoản",
            "Xóa tài khoản đã kết nối khỏi phần mềm? Hành động này không xóa tài khoản trên nền tảng.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.manager.delete_account(self.platform, account_id)
        self.append_log("Đã xóa tài khoản khỏi danh sách kết nối.")
        self.refresh_accounts()
        self.account_changed.emit()

    def _after_login(self, result: object) -> None:
        accounts = result if isinstance(result, list) else []
        if accounts:
            names = ", ".join(account.display_name for account in accounts if isinstance(account, SocialAccount))
            self.append_log(f"Đã kết nối {len(accounts)} tài khoản: {names}")
        else:
            self.append_log("OAuth hoàn tất nhưng chưa lưu được tài khoản nào.")
        self.refresh_accounts()
        self.account_changed.emit()

    def _after_check(self, result: object) -> None:
        if isinstance(result, dict):
            status = str(result.get("status") or "")
            missing = result.get("missing_scopes") or []
            suffix = f" | Thiếu: {', '.join(str(item) for item in missing)}" if missing else ""
            self.append_log(
                f"{status_label(status) if status else 'Kết quả'} | {result.get('message') or result}{suffix}"
            )
        else:
            self.append_log("Đã kiểm tra tài khoản.")
        self.refresh_accounts()
        self.account_changed.emit()

    def _after_refresh(self, result: object) -> None:
        if isinstance(result, SocialAccount):
            self.append_log(
                f"Làm mới token: {result.display_name} | {status_label(result.status)} | {result.posting_permission_label}"
            )
        else:
            self.append_log("Đã làm mới token.")
        self.refresh_accounts()
        self.account_changed.emit()

    def _run_worker(self, start_message: str, fn: Callable[[], object], on_finished: Callable[[object], None]) -> None:
        if self._worker is not None:
            self.append_log("Đang xử lý tài khoản, hãy chờ tác vụ hiện tại xong.")
            return
        self.append_log(start_message)
        self._set_buttons_enabled(False)
        worker = FunctionWorker(fn)
        self._worker = worker

        def _finished(result: object, worker=worker) -> None:
            if self._worker is worker:
                self._worker = None
            self._set_buttons_enabled(True)
            on_finished(result)

        def _error(message: str, trace: str, worker=worker) -> None:
            del trace
            if self._worker is worker:
                self._worker = None
            self._set_buttons_enabled(True)
            self.append_log(f"Lỗi: {message}")
            self.refresh_accounts()

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self.thread_pool.start(worker)

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for button in (
            self.save_credentials_button,
            self.add_button,
            self.login_button,
            self.check_button,
            self.refresh_token_button,
            self.default_button,
            self.delete_button,
        ):
            button.setEnabled(enabled)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has_selected = bool(self.selected_account_id())
        if self._worker is not None:
            has_selected = False
        for button in (self.check_button, self.refresh_token_button, self.default_button, self.delete_button):
            button.setEnabled(has_selected)

    def append_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.appendPlainText(f"{stamp} | {message}")


# Backward compatibility alias
SocialAccountsDialog = PlatformAccountDialog


def open_account_setup_doc(platform: str = "") -> None:
    path = ACCOUNT_SETUP_DOCS.get(normalize_platform(platform), ACCOUNT_SETUP_DOC) if platform else ACCOUNT_SETUP_DOC
    if path.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    else:
        QMessageBox.information(None, "Huong dan", f"Chua tim thay file huong dan: {path}")
        return


def _format_time(timestamp: float) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d %H:%M")
