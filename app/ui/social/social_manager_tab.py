"""Social Manager desktop tab (PySide6).

Four areas: Accounts, Create Post, Queue/Schedule, Logs. All network calls run on
a background ``FunctionWorker`` so the UI thread never blocks; the UI talks only
to ``SocialManagerService`` (never HTTP directly).
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from PySide6.QtCore import Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.workers.worker import FunctionWorker
from app.social_manager.auth import PostizCredentials, PostizCredentialStore
from app.social_manager.media import ALLOWED_MIME
from app.social_manager.models import Integration, MediaFile, MediaRef
from app.social_manager.posts import PostPayloadBuilder, PostTargetInput
from app.social_manager.queue_store import PostQueueStore
from app.social_manager.scheduler import SchedulerService
from app.social_manager.service import SocialManagerService
from app.ui.social.logs_panel import SocialLogsPanel

_SCHEDULE_MODES = (("Đăng ngay", "now"), ("Hẹn giờ", "schedule"), ("Lưu nháp", "draft"))


class SocialManagerTab(QWidget):
    log_requested = Signal(str)

    def __init__(
        self,
        *,
        credential_store: PostizCredentialStore | None = None,
        queue_store: PostQueueStore | None = None,
        service_factory: Callable[[PostizCredentials], SocialManagerService] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = credential_store or PostizCredentialStore()
        self._queue_store = queue_store or PostQueueStore()
        self._service_factory = service_factory or self._default_service_factory
        self._service: SocialManagerService | None = None
        self._integrations: list[Integration] = []
        self._thread_pool = QThreadPool.globalInstance()
        self._busy = False
        self._active_worker: FunctionWorker | None = None
        self._uploaded_media: list[MediaRef] = []

        root = QVBoxLayout(self)
        title = QLabel("Social Manager (Postiz)")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_accounts_tab(), "Tài khoản")
        self.tabs.addTab(self._build_create_tab(), "Soạn bài")
        self.tabs.addTab(self._build_queue_tab(), "Lịch / Hàng đợi")
        self.logs = SocialLogsPanel()
        self.tabs.addTab(self.logs, "Log")
        root.addWidget(self.tabs, 1)

        self._load_saved_credentials()

    # -- service plumbing -------------------------------------------------- #

    def _default_service_factory(self, creds: PostizCredentials) -> SocialManagerService:
        return SocialManagerService(creds, queue_store=self._queue_store)

    def _ensure_service(self) -> SocialManagerService:
        creds = self._store.load()
        self._service = self._service_factory(creds)
        return self._service

    def _run_async(
        self,
        work: Callable[[], object],
        on_done: Callable[[object], None],
        *,
        busy_message: str = "",
    ) -> None:
        if self._busy:
            self.logs.append("Đang xử lý tác vụ khác, vui lòng chờ.", "WARNING")
            return
        self._busy = True
        if busy_message:
            self.logs.append(busy_message, "INFO")
        worker = FunctionWorker(work)
        self._active_worker = worker

        def _finished(result: object) -> None:
            self._busy = False
            self._active_worker = None
            on_done(result)

        def _error(message: str, _trace: str) -> None:
            self._busy = False
            self._active_worker = None
            self.logs.append(f"Lỗi: {message}", "ERROR")

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self._thread_pool.start(worker)

    # -- Accounts tab ------------------------------------------------------ #

    def _build_accounts_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        form = QFormLayout()
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Postiz API key")
        self.base_url_input = QLineEdit()
        self.base_url_input.setPlaceholderText("https://api.postiz.com/public/v1")
        form.addRow("API key", self.api_key_input)
        form.addRow("Base URL", self.base_url_input)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.connect_button = QPushButton("Kết nối")
        self.connect_button.clicked.connect(self._on_connect)
        self.refresh_button = QPushButton("Làm mới danh sách")
        self.refresh_button.clicked.connect(self._on_refresh_integrations)
        self.disconnect_button = QPushButton("Ngắt kết nối")
        self.disconnect_button.clicked.connect(self._on_disconnect)
        for button in (self.connect_button, self.refresh_button, self.disconnect_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.status_label = QLabel("Chưa kết nối")
        layout.addWidget(self.status_label)

        self.integrations_table = QTableWidget(0, 4)
        self.integrations_table.setHorizontalHeaderLabels(["Tên", "Nền tảng", "Handle", "Trạng thái"])
        layout.addWidget(self.integrations_table, 1)
        return widget

    def _load_saved_credentials(self) -> None:
        creds = self._store.load()
        if creds.api_key:
            self.api_key_input.setText(creds.api_key)
        if creds.base_url:
            self.base_url_input.setText(creds.base_url)
        if creds.has_credential:
            self.status_label.setText("Đã lưu credential — bấm Làm mới để tải danh sách.")

    def _on_connect(self) -> None:
        api_key = self.api_key_input.text().strip()
        base_url = self.base_url_input.text().strip()
        if not api_key:
            self.logs.append("Hãy nhập API key.", "WARNING")
            return
        self._store.save_api_key(api_key, base_url=base_url)

        def work() -> bool:
            return self._ensure_service().is_connected()

        def done(result: object) -> None:
            if result:
                self.status_label.setText("Đã kết nối")
                self.logs.append("Kết nối Postiz thành công.", "INFO")
                self._on_refresh_integrations()
            else:
                self.status_label.setText("API key không hợp lệ")
                self.logs.append("API key không hợp lệ.", "ERROR")

        self._run_async(work, done, busy_message="Đang kiểm tra kết nối...")

    def _on_disconnect(self) -> None:
        self._store.clear()
        self._service = None
        self._integrations = []
        self.integrations_table.setRowCount(0)
        self.status_label.setText("Chưa kết nối")
        self.logs.append("Đã ngắt kết nối và xoá credential cục bộ.", "INFO")

    def _on_refresh_integrations(self) -> None:
        def work() -> list[Integration]:
            return self._ensure_service().integrations.list_target_first()

        def done(result: object) -> None:
            integrations = result if isinstance(result, list) else []
            self._integrations = integrations
            self._populate_integrations(integrations)
            self._populate_target_list(integrations)
            self.logs.append(f"Đã tải {len(integrations)} tài khoản.", "INFO")

        self._run_async(work, done, busy_message="Đang tải danh sách tài khoản...")

    def _populate_integrations(self, integrations: list[Integration]) -> None:
        self.integrations_table.setRowCount(len(integrations))
        for row, integration in enumerate(integrations):
            self.integrations_table.setItem(row, 0, QTableWidgetItem(integration.name))
            self.integrations_table.setItem(row, 1, QTableWidgetItem(integration.identifier))
            self.integrations_table.setItem(row, 2, QTableWidgetItem(integration.profile or ""))
            state = "Vô hiệu" if integration.disabled else "Sẵn sàng"
            self.integrations_table.setItem(row, 3, QTableWidgetItem(state))

    # -- Create Post tab --------------------------------------------------- #

    def _build_create_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)

        layout.addWidget(QLabel("Chọn tài khoản đích (Ctrl/Shift để chọn nhiều):"))
        self.target_list = QListWidget()
        self.target_list.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        layout.addWidget(self.target_list, 1)

        self.content_input = QPlainTextEdit()
        self.content_input.setPlaceholderText("Nội dung bài đăng (text, hashtag, mention, link)...")
        self.content_input.textChanged.connect(self._update_char_count)
        layout.addWidget(self.content_input, 1)
        self.char_count_label = QLabel("0 ký tự")
        layout.addWidget(self.char_count_label)

        # Media (R6): upload files / from URL and attach to the post.
        media_row = QHBoxLayout()
        self.add_media_button = QPushButton("Thêm media…")
        self.add_media_button.clicked.connect(self._on_add_media_files)
        self.add_media_url_button = QPushButton("Thêm media từ URL")
        self.add_media_url_button.clicked.connect(self._on_add_media_url)
        self.clear_media_button = QPushButton("Xoá media")
        self.clear_media_button.clicked.connect(self._on_clear_media)
        for button in (self.add_media_button, self.add_media_url_button, self.clear_media_button):
            media_row.addWidget(button)
        media_row.addStretch(1)
        layout.addLayout(media_row)
        self.media_url_input = QLineEdit()
        self.media_url_input.setPlaceholderText("https://... (ảnh/video HTTPS công khai)")
        layout.addWidget(self.media_url_input)
        self.media_list = QListWidget()
        self.media_list.setMaximumHeight(90)
        layout.addWidget(self.media_list)

        row = QHBoxLayout()
        row.addWidget(QLabel("Chế độ:"))
        self.mode_box = QComboBox()
        for label, value in _SCHEDULE_MODES:
            self.mode_box.addItem(label, value)
        row.addWidget(self.mode_box)
        row.addWidget(QLabel("Hẹn (UTC ISO hoặc trống):"))
        self.schedule_input = QLineEdit()
        self.schedule_input.setPlaceholderText("2024-12-14T10:00:00Z")
        row.addWidget(self.schedule_input)
        row.addStretch(1)
        layout.addLayout(row)

        self.submit_button = QPushButton("Đăng / Lên lịch")
        self.submit_button.clicked.connect(self._on_submit_post)
        layout.addWidget(self.submit_button)
        return widget

    def _update_char_count(self) -> None:
        count = len(self.content_input.toPlainText())
        warning = ""
        if count > 280:
            warning = "  ⚠ vượt giới hạn nhiều nền tảng"
        self.char_count_label.setText(f"{count} ký tự{warning}")

    # -- media (R6) -------------------------------------------------------- #

    def _render_media_list(self) -> None:
        self.media_list.clear()
        for ref in self._uploaded_media:
            self.media_list.addItem(QListWidgetItem(f"{ref.id} — {ref.path}"))

    def _on_add_media_files(self) -> None:  # pragma: no cover - file dialog UI
        exts = " ".join(f"*.{m.split('/')[-1]}" for m in sorted(ALLOWED_MIME))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn media", "", f"Media ({exts});;Tất cả (*.*)"
        )
        if paths:
            self._upload_media_paths(paths)

    def _upload_media_paths(self, paths: list[str]) -> None:
        def work() -> list[MediaFile]:
            return self._ensure_service().media.upload_many(
                paths,
                on_progress=lambda done, total, name: self.logs.append(
                    f"Upload media {done}/{total}: {name}", "INFO"
                ),
            )

        def done(result: object) -> None:
            files = result if isinstance(result, list) else []
            self._uploaded_media.extend(f.as_ref() for f in files)
            self._render_media_list()
            self.logs.append(f"Đã upload {len(files)} media.", "INFO")

        self._run_async(work, done, busy_message="Đang upload media...")

    def _on_add_media_url(self) -> None:
        url = self.media_url_input.text().strip()
        if not url:
            self.logs.append("Hãy nhập URL media.", "WARNING")
            return

        def work() -> MediaFile:
            return self._ensure_service().media.upload_from_url(url)

        def done(result: object) -> None:
            if isinstance(result, MediaFile):
                self._uploaded_media.append(result.as_ref())
                self._render_media_list()
                self.media_url_input.clear()
                self.logs.append("Đã thêm media từ URL.", "INFO")

        self._run_async(work, done, busy_message="Đang tải media từ URL...")

    def _on_clear_media(self) -> None:
        self._uploaded_media = []
        self._render_media_list()
        self.logs.append("Đã xoá danh sách media.", "INFO")

    def _populate_target_list(self, integrations: list[Integration]) -> None:
        self.target_list.clear()
        for integration in integrations:
            item = QListWidgetItem(f"{integration.name} ({integration.identifier})")
            item.setData(Qt.ItemDataRole.UserRole, integration)
            if integration.disabled:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.target_list.addItem(item)

    def _selected_targets(self) -> list[Integration]:
        selected: list[Integration] = []
        for item in self.target_list.selectedItems():
            integration = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(integration, Integration) and not integration.disabled:
                selected.append(integration)
        return selected

    def _on_submit_post(self) -> None:
        targets = self._selected_targets()
        content = self.content_input.toPlainText().strip()
        if not targets:
            self.logs.append("Hãy chọn ít nhất một tài khoản.", "WARNING")
            return
        if not content:
            self.logs.append("Nội dung bài đăng trống.", "WARNING")
            return

        mode = self.mode_box.currentData() or "now"
        when = _parse_iso(self.schedule_input.text().strip())
        plan = SchedulerService().plan(mode=mode, when=when)
        if plan.warning:
            self.logs.append(plan.warning, "WARNING")

        builder = PostPayloadBuilder()
        request = builder.build(
            targets=[PostTargetInput(t, raw_settings=_default_settings(t)) for t in targets],
            content=content,
            media=list(self._uploaded_media),
            post_type=plan.post_type,
            date=when or datetime.now(UTC),
        )

        def work() -> list:
            return self._ensure_service().posts.create(request)

        def done(result: object) -> None:
            results = result if isinstance(result, list) else []
            self.logs.append(f"Đã tạo {len(results)} bài đăng.", "INFO")
            self._uploaded_media = []
            self._render_media_list()
            self._on_refresh_queue()

        self._run_async(work, done, busy_message="Đang gửi bài đăng...")

    # -- Queue tab --------------------------------------------------------- #

    def _build_queue_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        controls = QHBoxLayout()
        self.refresh_queue_button = QPushButton("Làm mới hàng đợi")
        self.refresh_queue_button.clicked.connect(self._on_refresh_queue)
        controls.addWidget(self.refresh_queue_button)
        self.delete_post_button = QPushButton("Xoá bài đã chọn")
        self.delete_post_button.setObjectName("dangerButton")
        self.delete_post_button.clicked.connect(self._on_delete_selected_post)
        controls.addWidget(self.delete_post_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.queue_table = QTableWidget(0, 5)
        self.queue_table.setHorizontalHeaderLabels(["Post ID", "Nền tảng", "Nội dung", "Thời điểm", "Trạng thái"])
        self.queue_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.queue_table, 1)
        self._render_queue_from_store()
        return widget

    def _render_queue_from_store(self) -> None:
        items = self._queue_store.list()
        self.queue_table.setRowCount(len(items))
        for row, item in enumerate(items):
            self.queue_table.setItem(row, 0, QTableWidgetItem(item.post_id))
            self.queue_table.setItem(row, 1, QTableWidgetItem(item.platform))
            self.queue_table.setItem(row, 2, QTableWidgetItem(item.content[:60]))
            when = item.publish_date.isoformat() if item.publish_date else ""
            self.queue_table.setItem(row, 3, QTableWidgetItem(when))
            self.queue_table.setItem(row, 4, QTableWidgetItem(item.local_state))

    def _on_refresh_queue(self) -> None:
        end = datetime.now(UTC) + timedelta(days=30)
        start = datetime.now(UTC) - timedelta(days=30)

        def work() -> int:
            self._ensure_service().posts.list(start, end)
            return 1

        def done(_result: object) -> None:
            self._render_queue_from_store()
            self.logs.append("Đã đồng bộ hàng đợi.", "INFO")

        self._run_async(work, done, busy_message="Đang đồng bộ hàng đợi...")

    def _selected_post_id(self) -> str:
        row = self.queue_table.currentRow()
        if row < 0:
            return ""
        item = self.queue_table.item(row, 0)
        return item.text() if item is not None else ""

    def _on_delete_selected_post(self) -> None:
        post_id = self._selected_post_id()
        if not post_id:
            self.logs.append("Hãy chọn một bài trong hàng đợi để xoá.", "WARNING")
            return

        def work() -> str:
            return self._ensure_service().posts.delete(post_id)

        def done(_result: object) -> None:
            self._render_queue_from_store()
            self.logs.append(f"Đã xoá bài {post_id}.", "INFO")

        self._run_async(work, done, busy_message=f"Đang xoá bài {post_id}...")


def _parse_iso(text: str) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _default_settings(integration: Integration) -> dict:
    """Reasonable defaults so common posts validate without extra UI input."""
    identifier = integration.identifier
    if identifier == "instagram" or identifier == "instagram-standalone":
        return {"post_type": "post"}
    if identifier == "x":
        return {"who_can_reply_post": "everyone"}
    if identifier == "youtube":
        return {"title": (integration.name or "Video")[:100], "type": "public"}
    if identifier == "tiktok":
        return {
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "duet": True,
            "stitch": True,
            "comment": True,
            "autoAddMusic": "no",
            "brand_content_toggle": False,
            "brand_organic_toggle": False,
            "content_posting_method": "DIRECT_POST",
        }
    return {}
