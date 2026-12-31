"""YouTube Manager page (legacy shell).

File: app_newsflow_legacy/ui/pages/youtube_manager.py
Purpose: Surface the YouTube upload manager inside the running (legacy) desktop
    shell so it appears as a sidebar tab next to TikTok Manager. Wraps the
    self-contained :class:`YouTubeUploadManagerWidget` (video rows, channel
    mapping, schedule, queue) in a :class:`BasePage` so navigation, lazy loading
    and logging work end to end.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QWidget

from app_newsflow_legacy.ui.pages.base_page import BasePage

try:
    from app.ui.youtube_upload_manager import YouTubeUploadManagerWidget
    _IMPORT_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover - defensive import guard
    YouTubeUploadManagerWidget = None  # type: ignore[assignment]
    _IMPORT_ERROR = exc


class YouTubeManagerPage(BasePage):
    """YouTube post manager page mirroring the TikTok Manager tab."""

    status_message = Signal(str)
    error_message = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._manager: QWidget | None = None
        self._database = None
        self._vault = None
        self._account_manager = None
        self._queue = None
        self._queue_worker = None
        self._accounts_dialog = None

        if YouTubeUploadManagerWidget is None:
            placeholder = QLabel(
                "Khong the tai giao dien YouTube Manager.\n"
                f"Loi import: {_IMPORT_ERROR}"
            )
            placeholder.setObjectName("Muted")
            placeholder.setWordWrap(True)
            self.content_layout.insertWidget(0, placeholder)
            return

        self._manager = YouTubeUploadManagerWidget(owner=self)
        self.content_layout.insertWidget(0, self._manager, 1)

    @property
    def manager(self) -> QWidget | None:
        """Return the embedded YouTube upload manager widget, if available."""
        return self._manager

    @property
    def queue(self):
        self._ensure_reup_services()
        return self._queue

    def open_account_manager(self, platform: str = "youtube") -> None:
        self._ensure_reup_services()
        from app.ui.social_accounts_dialog import PlatformAccountDialog

        dialog = PlatformAccountDialog(self._account_manager, platform or "youtube", parent=self)
        self._accounts_dialog = dialog
        dialog.account_changed.connect(self._refresh_manager_channels)
        dialog.exec()
        self._refresh_manager_channels()

    def cached_social_accounts(self, platform: str = "") -> list:
        self._ensure_reup_services()
        return self._account_manager.list_accounts(platform)

    def cached_vault_accounts(self, platform: str) -> list[str]:
        self._ensure_reup_services()
        return self._vault.list_accounts(platform)

    def load_vault_payload(self, platform: str, account_id: str) -> dict:
        """Return the full saved payload for a vault account (display_name,
        oauth_tokens_path, custom_url, group, daily_post_limit, …).

        Without this the widget rebuilds vault rows as bare placeholders
        (title == channel_id, no token path) and the channel becomes unusable
        after restart even though the OAuth file is still on disk.
        """
        if not account_id:
            return {}
        self._ensure_reup_services()
        try:
            payload = self._vault.load_account(platform, account_id)
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    def delete_youtube_account(self, channel_id: str) -> None:
        """Purge a YouTube channel from durable storage.

        The widget's "Xoá mục chọn" used to only drop the row from the in-memory
        plan, so the next "Tải lại kênh" pulled the same channel back from the
        legacy vault. This wipes both DB-backed and legacy/manual entries so the
        delete sticks across reloads.
        """
        if not channel_id:
            return
        self._ensure_reup_services()
        try:
            self._account_manager.delete_account("youtube", channel_id)
        except Exception:
            # Legacy/manual accounts have no DB row — fall back to vault delete.
            try:
                self._vault.delete_account("youtube", channel_id)
            except Exception:
                pass

    def save_youtube_oauth_account(
        self,
        *,
        channel_id: str,
        title: str = "",
        custom_url: str = "",
        tokens_path: str = "",
        creds_json: str = "",
        group: str = "",
        daily_limit: int = 0,
    ) -> None:
        """Persist an OAuth-verified channel into the legacy vault.

        Without this the widget only wrote the token file under ``tokens/`` and
        kept the row in :attr:`plan.channels`. Any reload from owner (which
        rebuilds the list from vault + DB) would drop the new channel — i.e.
        the user's "Xác thực" looked successful but didn't persist.
        """
        if not channel_id:
            return
        self._ensure_reup_services()
        payload = {
            "display_name": title or channel_id,
            "channel_id": channel_id,
            "custom_url": custom_url,
            "oauth_tokens_path": tokens_path,
            "creds_json": creds_json,
            "group": group,
            "daily_post_limit": int(daily_limit or 0),
        }
        self._vault.save_account("youtube", channel_id, payload)

    def run_jobs(self, job_ids: list[str], *, max_concurrent: int = 1) -> None:
        if not job_ids:
            return
        self._ensure_reup_services()
        if self._queue_worker is not None:
            self.status_message.emit("YouTube queue dang chay, hay cho tac vu hien tai xong.")
            return

        from PySide6.QtCore import QThreadPool
        from app.core.workers.worker import FunctionWorker

        worker_holder: dict[str, FunctionWorker] = {}
        slots = max(1, int(max_concurrent or 1))

        def _run() -> dict[str, object]:
            worker = worker_holder["worker"]
            self._queue.run(
                job_ids,
                on_event=lambda event: worker.signals.status.emit(event),
                max_concurrent=slots,
            )
            return {"job_ids": job_ids}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._queue_worker = worker
        worker.signals.status.connect(self._handle_queue_event)
        worker.signals.finished.connect(lambda _result, worker=worker: self._on_queue_finished(worker))
        worker.signals.error.connect(lambda message, _trace, worker=worker: self._on_queue_error(message, worker))
        QThreadPool.globalInstance().start(worker)

    def _ensure_reup_services(self) -> None:
        if self._queue is not None:
            return
        from app.core.accounts.account_manager import AccountManager
        from app.core.database import AppDatabase
        from app.core.reup.queue import ReupQueue
        from app.core.reup.token_store import TokenVault

        self._database = AppDatabase()
        self._vault = TokenVault()
        self._account_manager = AccountManager(self._database, legacy_vault=self._vault)
        self._queue = ReupQueue(self._database, vault=self._vault, account_manager=self._account_manager)

    def _refresh_manager_channels(self) -> None:
        refresh = getattr(self._manager, "refresh_channels_from_owner", None)
        if callable(refresh):
            refresh()

    def _handle_queue_event(self, event: object) -> None:
        if isinstance(event, dict):
            message = str(event.get("message") or event.get("status") or event.get("type") or "")
            job_id = str(event.get("job_id") or "")
            if message:
                self.status_message.emit(f"{job_id}: {message}" if job_id else message)
            if event.get("type") in {"queue_finished", "job_finished", "job_retry", "job_skipped", "job_started"}:
                self._refresh_manager_channels()

    def _on_queue_finished(self, worker: object) -> None:
        if self._queue_worker is worker:
            self._queue_worker = None
        self.status_message.emit("YouTube queue hoan tat.")
        self._refresh_manager_channels()
        notify = getattr(self._manager, "_set_queue_run_active", None)
        if callable(notify):
            notify(False)

    def _on_queue_error(self, message: str, worker: object) -> None:
        if self._queue_worker is worker:
            self._queue_worker = None
        self.error_message.emit(f"YouTube queue loi: {message}")
        notify = getattr(self._manager, "_set_queue_run_active", None)
        if callable(notify):
            notify(False)

    def retranslate_ui(self) -> None:
        """Forward language changes to the embedded upload manager widget."""
        retranslate = getattr(self._manager, "retranslate_ui", None)
        if callable(retranslate):
            retranslate()
