"""Reup tab UI: multi-platform re-upload (YouTube / Facebook Reels / TikTok).

This module hosts the two main widgets — :class:`ReupTab` (the orchestrator
that owns the queue, the platform panes and the bulk pages) and
:class:`ReupPlatformPageBase` (one per platform). Cohesive, testable pieces have
been extracted into sibling modules so this file stays focused on widget wiring:

- ``reup_widgets``          presentational section widgets + config dialog
- ``reup_utils``            pure format/parse helpers + table column constants
- ``reup_queue_controller`` queue/worker lifecycle (run/cancel/pause/...)
- ``reup_preflight``        pre-upload validation + due-schedule scan
- ``reup_folder``           folder-watch filesystem/job-status helpers
- ``reup_distribution``     video<->channel pairing algorithms
- ``reup_csv``              mapping CSV header + row parsing
- ``reup_mapping_filter``   pure mapping-table visibility predicate
- ``reup_platform``         platform-name / privacy normalisation
- ``reup_thumbnail``        pure QImage thumbnail/overlay helpers

Performance notes:
- ``refresh_all`` populates a request-scoped snapshot (jobs/videos/accounts/vault)
  so the many page/pane refreshes share a single query of each kind.
- Queue events are coalesced through a debounce timer to avoid a refresh storm
  during uploads (per-chunk progress events fire frequently).
- A single ``FfmpegService`` per pane is cached to keep its probe cache warm.
"""

from __future__ import annotations

import csv
import random
from collections.abc import Callable
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PySide6.QtCore import QDate, QDateTime, QRect, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.accounts.account_manager import AccountManager
from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION, normalize_facebook_graph_version
from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.frame_extractor import FrameExtractor
from app.core.reup.ai_metadata import AIMetadataResult, AIMetadataService
from app.core.reup.campaigns import video_content_hash, video_identity_hash
from app.core.reup.models import ReupJob, ReupStatus, normalize_platform, normalize_tags
from app.core.reup.queue import ReupQueue
from app.core.reup.schedule_planner import SchedulePlanner, schedule_warnings
from app.core.reup.token_store import TokenVault
from app.core.reup.upload_queue import JobUpload, QueueManager
from app.core.reup.uploaders import uploader_for_platform
from app.core.services.ffmpeg_service import FfmpegService
from app.core.workers.worker import FunctionWorker
from app.ui.base_tab import BaseTab
from app.ui.reup_bulk_widgets import (
    ReupAccountsPage,
    ReupCampaignPage,
    ReupHistoryLogPage,
    ReupOverviewPage,
    ReupTemplatesPage,
    ReupVideoLibraryPage,
)
from app.ui.reup_csv import MAPPING_CSV_HEADERS, parse_mapping_csv_row
from app.ui.reup_distribution import distribution_pairs
from app.ui.reup_folder import (
    DEFAULT_VIDEO_EXTENSIONS,
    active_job_status_by_path,
    is_file_stable,
    iter_folder_videos,
)
from app.ui.reup_mapping_filter import (
    MappingFilterCriteria,
    MappingRowValues,
    mapping_row_visible,
)
from app.ui.reup_platform import upload_platform, upload_privacy
from app.ui.reup_preflight import parse_schedule_datetime, verify_youtube_account
from app.ui.reup_queue_controller import ReupQueueController
from app.ui.reup_thumbnail import (
    normalize_thumbnail_canvas,
    overlay_template_preset,
    render_text_with_stroke,
    save_thumbnail_image,
    thumbnail_preview_path,
    update_preview_label,
    update_preview_label_from_image,
)
from app.ui.reup_utils import (
    FOLDER_NAME,
    FOLDER_STATUS,
    IMAGE_FILTER,
    MAP_CHANNEL,
    MAP_CHECK,
    MAP_COLUMNS,
    MAP_DESCRIPTION,
    MAP_ERROR,
    MAP_LINK,
    MAP_PLATFORM,
    MAP_PRIVACY,
    MAP_PROGRESS,
    MAP_SCHEDULE,
    MAP_STATUS,
    MAP_TAGS,
    MAP_THUMBNAIL,
    MAP_TITLE,
    MAP_VIDEO,
    SUBTITLE_FILTER,
    VIDEO_FILTER,
    _account_guide_text,
    _folder_display_title,
    _format_account_info,
    _format_command,
    _format_duration,
    _format_size,
    _format_time,
    _parse_command,
    _platform_label,
    _sanitize_filename_text,
    _set_combo_data,
)
from app.ui.reup_widgets import (
    ReupConfigDialog,
    ReupConfigTabs,
    ReupHistorySection,
    ReupMetadataSection,
    ReupPanel,
    ReupPreviewSection,
    ReupUploadSection,
    ReupVideoInputSection,
)
from app.ui.social_accounts_dialog import PlatformAccountDialog
from app.ui.tiktok_upload_manager import TikTokUploadManagerWidget
from app.ui.facebook_upload_manager import FacebookUploadManagerWidget
from app.ui.youtube_upload_manager import YouTubeUploadManagerWidget


class ReupTab(BaseTab):
    def __init__(self, database: AppDatabase, config: AppConfig | None = None):
        super().__init__(
            "Reup YouTube",
            "ĐĂng lại video do bạn sở hữu hoặc có quyền sử dụng lên từng nền tảng riêng.",
        )
        self.database = database
        self.config = config or AppConfig.load()
        self.vault = TokenVault()
        self.account_manager = AccountManager(self.database, legacy_vault=self.vault)
        self.upload_queue_manager = QueueManager()
        self.thread_pool = QThreadPool.globalInstance()
        self.queue_controller = ReupQueueController(self, self.database, self.config, self.vault)
        self._accounts_dialog: PlatformAccountDialog | None = None
        self.current_video_path = ""
        self._current_platform = "youtube"
        self._jobs_snapshot: list[dict[str, Any]] | None = None
        self._videos_snapshot: list[dict[str, Any]] | None = None
        self._social_accounts_snapshot: list | None = None
        self._vault_accounts_snapshot: dict[str, list[str]] | None = None

        try:
            self.config_button.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        self.config_button.clicked.connect(self.open_current_config)

        self.tabs = QStackedWidget()
        self.tabs.setObjectName("reupPlatformStack")
        self.overview_page = ReupOverviewPage(self)
        self.campaign_page = ReupCampaignPage(self)
        self.accounts_page = ReupAccountsPage(self)
        self.video_library_page = ReupVideoLibraryPage(self)
        self.templates_page = ReupTemplatesPage(self)
        self.history_page = ReupHistoryLogPage(self)
        self.tiktok_upload_manager = TikTokUploadManagerWidget(owner=self)
        self.youtube_upload_manager = YouTubeUploadManagerWidget(owner=self)
        self.facebook_upload_manager = FacebookUploadManagerWidget(owner=self)
        self.panes: list[ReupPlatformPageBase] = [
            ReupPlatformPageBase("Reup YouTube", "youtube", self),
            ReupPlatformPageBase("Reup Facebook", "facebook-reels", self),
            ReupPlatformPageBase("Reup TikTok", "tiktok", self),
        ]
        self.pane_by_platform = {pane.platform: pane for pane in self.panes}
        self.page_by_key: dict[str, QWidget] = {
            "overview": self.overview_page,
            "campaign": self.campaign_page,
            "accounts": self.accounts_page,
            "videos": self.video_library_page,
            "templates": self.templates_page,
            "history": self.history_page,
        }
        self.tabs.addWidget(self.overview_page)
        self.tabs.addWidget(self.campaign_page)
        for pane in self.panes:
            pane.log_requested.connect(self.log_requested)
            pane.save_config_requested.connect(self._on_platform_config_saved)
            self.tabs.addWidget(pane)
            self.page_by_key[pane.platform] = pane
        self.tabs.addWidget(self.tiktok_upload_manager)
        self.page_by_key["tiktok"] = self.tiktok_upload_manager
        self.tabs.addWidget(self.youtube_upload_manager)
        self.page_by_key["youtube-manager"] = self.youtube_upload_manager
        self.tabs.addWidget(self.facebook_upload_manager)
        self.page_by_key["facebook-manager"] = self.facebook_upload_manager
        self.tabs.addWidget(self.accounts_page)
        self.tabs.addWidget(self.video_library_page)
        self.tabs.addWidget(self.templates_page)
        self.tabs.addWidget(self.history_page)
        self.tabs.currentChanged.connect(lambda _index: self.update_config_summary())
        self.root.addWidget(self.tabs)

        interrupted = self.queue_controller.mark_interrupted_running_jobs()
        if interrupted:
            self.append_log(f"Đã resume {interrupted} job Reup bị ngắt về trạng thái pending.")
        self.refresh_all()
        self.select_page("overview")
        self.schedule_timer = QTimer(self)
        self.schedule_timer.setInterval(30_000)
        self.schedule_timer.timeout.connect(self._run_due_scheduled_jobs)
        self.schedule_timer.start()

        # Coalesce bursts of queue events (e.g. per-chunk upload progress) into a
        # single refresh so we don't run several full-table scans on the UI
        # thread for every progress tick. See handle_queue_event().
        self._refresh_debounce = QTimer(self)
        self._refresh_debounce.setSingleShot(True)
        self._refresh_debounce.setInterval(250)
        self._refresh_debounce.timeout.connect(self.refresh_all)

    def _request_refresh(self) -> None:
        """Schedule a coalesced refresh on the UI thread.

        Multiple calls within the debounce window collapse into one
        ``refresh_all()`` invocation.
        """
        self._refresh_debounce.start()

    @property
    def queue(self) -> ReupQueue:
        return self.queue_controller.queue

    @queue.setter
    def queue(self, value: ReupQueue) -> None:
        self.queue_controller.queue = value

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        # Stop the QueueManager autosave background thread so it does not keep
        # running (and touching storage) after the widget is destroyed. Without
        # this, each ReupTab leaks a daemon thread that survives into interpreter
        # teardown and can trigger native crashes during Qt object destruction.
        self.shutdown()
        super().closeEvent(event)

    def shutdown(self) -> None:
        """Release background resources owned by this tab. Idempotent."""
        # Stop UI timers so they do not fire (and touch the DB / a half-destroyed
        # widget tree) after the tab is closed.
        for timer_name in ("schedule_timer", "_refresh_debounce"):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        for pane in getattr(self, "panes", []):
            for timer_name in ("folder_watch_timer", "thumbnail_frame_preview_timer"):
                timer = getattr(pane, timer_name, None)
                if timer is not None:
                    try:
                        timer.stop()
                    except Exception:
                        pass
        manager = getattr(self, "upload_queue_manager", None)
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass

    def set_current_video(self, path: str) -> None:
        self.current_video_path = path or ""

    def select_platform(self, platform: str) -> None:
        platform = normalize_platform(platform)
        self.select_page(platform)

    def select_page(self, page_key: str) -> None:
        page_key = (
            normalize_platform(page_key)
            if page_key in {"youtube", "facebook", "facebook-reels", "tiktok"}
            else page_key
        )
        page = self.page_by_key.get(page_key)
        if page is None:
            return
        if page_key in self.pane_by_platform:
            self._current_platform = page_key
        self.tabs.setCurrentWidget(page)
        if hasattr(self, "title_label"):
            self.title_label.setText(_reup_page_title(page_key, page))
        self.update_config_summary()

    def _selected_platform_pane(self) -> ReupPlatformPageBase:
        return self.pane_by_platform.get(self._current_platform) or self.panes[0]

    def _legacy_select_platform(self, platform: str) -> None:
        platform = normalize_platform(platform)
        pane = self.pane_by_platform.get(platform)
        if pane is None:
            return
        self._current_platform = platform
        self.tabs.setCurrentWidget(pane)
        if hasattr(self, "title_label"):
            self.title_label.setText(pane.label)
        self.update_config_summary()

    def open_current_config(self) -> None:
        current = self.tabs.currentWidget()
        if isinstance(current, ReupPlatformPageBase):
            current.open_config()
            return
        self.append_log(
            "Màn hình Reup hiển tại không có popup cấu hình riêng; cấu hình nâng cao nằm trong từng nền tảng."
        )

    def open_account_manager(self, platform: str | None = None) -> None:
        dialog = PlatformAccountDialog(
            self.account_manager,
            platform or self._current_platform,
            parent=self,
        )
        self._accounts_dialog = dialog
        dialog.account_changed.connect(self.refresh_all)
        dialog.exec()
        self.refresh_all()

    def add_job_from_pane(self, pane: ReupPlatformPageBase, *, run_now: bool = False, draft: bool = False) -> None:
        try:
            upload_jobs = pane.build_upload_jobs(draft=draft, run_now=run_now)
            job_ids: list[str] = []
            created_jobs: list[tuple[str, JobUpload, str]] = []
            for upload_job in upload_jobs:
                self.upload_queue_manager.add_job(upload_job)
                status = ReupStatus.DRAFT.value if draft else ReupStatus.PENDING.value
                if upload_job.schedule_time and not run_now and not draft:
                    status = ReupStatus.WAITING_SCHEDULE.value
                job = pane.reup_job_from_upload_job(
                    upload_job,
                    status=status,
                )
                job_id = self.queue.add_job(job, draft=draft)
                job_ids.append(job_id)
                created_jobs.append((job_id, upload_job, status))
        except Exception as exc:
            pane.append_log(f"Lỗi tạo job: {exc}")
            return
        if created_jobs and hasattr(pane, "bind_created_upload_jobs"):
            pane.bind_created_upload_jobs(created_jobs)
        if not job_ids:
            pane.append_log("Không có job nào được tạo.")
            return
        if len(job_ids) != 1:
            pane.append_log(f"Đã {'lưu nháp' if draft else 'thêm job'}: {len(job_ids)} job")
            self.refresh_all()
            if run_now and not draft:
                self.run_jobs(job_ids)
            return
        job_id = job_ids[0]
        pane.append_log(f"Đã {'lưu nháp' if draft else 'thêm job'}: {job_id}")
        self.refresh_all()
        if run_now and not draft:
            self.run_jobs([job_id])

    def run_jobs(self, job_ids: list[str] | None = None) -> None:
        self.queue_controller.run_jobs(job_ids)

    def _run_due_scheduled_jobs(self) -> None:
        self.queue_controller.run_due_scheduled_jobs()

    def cancel_selected(self) -> None:
        pane = self.current_pane()
        selected = pane.selected_job_id()
        self.queue_controller.cancel(selected or None)
        self.refresh_all()
        self.append_log("Đã gửi lểnh hủy Reup Queue/job.")

    def pause_queue(self) -> None:
        self.queue_controller.pause()
        self.append_log("Đã tạm dừng Reup Queue. Job đang upload sẽ dừng ở ranh giới bước/job tiếp theo.")

    def resume_queue(self) -> None:
        self.queue_controller.resume()
        self.append_log("Đã tiếp tục Reup Queue.")

    def stop_queue(self) -> None:
        self.queue_controller.cancel()
        self.refresh_all()
        self.append_log("Đã dừng toàn bứ Reup Queue.")

    def retry_selected(self) -> None:
        job_id = self.current_pane().selected_job_id()
        if not job_id:
            self.append_log("Chưa chọn job đề retry.")
            return
        self.queue_controller.retry_job(job_id)
        self.refresh_all()
        self.append_log(f"Đã đưa job {job_id} về pending.")

    def current_pane(self) -> ReupPlatformPageBase:
        pane = self.tabs.currentWidget()
        if isinstance(pane, ReupPlatformPageBase):
            return pane
        return self._selected_platform_pane()

    def refresh_all(self) -> None:
        # Populate a request-scoped snapshot so the many page/pane refreshes
        # below share a single jobs/videos query instead of each opening its own
        # SQLite connection (each connect() also runs 4 PRAGMAs). The snapshot is
        # cleared in finally so standalone refresh_*() calls keep querying live.
        self._begin_refresh_snapshot()
        try:
            for page in (
                self.overview_page,
                self.campaign_page,
                self.accounts_page,
                self.video_library_page,
                self.templates_page,
                self.history_page,
            ):
                if hasattr(page, "refresh"):
                    page.refresh()
            for pane in self.panes:
                pane.refresh_accounts()
                pane.refresh_history()
            if hasattr(self, "tiktok_upload_manager"):
                self.tiktok_upload_manager.refresh_accounts_from_owner()
            if hasattr(self, "youtube_upload_manager"):
                self.youtube_upload_manager.refresh_channels_from_owner()
            if hasattr(self, "facebook_upload_manager"):
                self.facebook_upload_manager.refresh_accounts_from_owner()
        finally:
            self._end_refresh_snapshot()

    def _begin_refresh_snapshot(self) -> None:
        self._jobs_snapshot = self.database.list_reup_jobs(limit=5000)
        self._videos_snapshot = self.database.list_reup_videos(limit=5000)
        self._social_accounts_snapshot = self.account_manager.list_accounts()
        self._vault_accounts_snapshot = {
            platform: self.vault.list_accounts(platform)
            for platform in ("youtube", "facebook-reels", "tiktok")
        }

    def _end_refresh_snapshot(self) -> None:
        self._jobs_snapshot = None
        self._videos_snapshot = None
        self._social_accounts_snapshot = None
        self._vault_accounts_snapshot = None

    def cached_reup_jobs(self, *, platform: str = "") -> list[dict[str, Any]]:
        """Return reup jobs, served from the active refresh snapshot when set.

        Within a ``refresh_all()`` cycle this avoids re-querying the DB for every
        page/pane. Outside that cycle (snapshot is ``None``) it falls back to a
        live query so standalone callers keep their exact semantics.
        """
        snapshot = getattr(self, "_jobs_snapshot", None)
        if snapshot is None:
            return self.database.list_reup_jobs(limit=5000, platform=platform)
        if platform:
            return [job for job in snapshot if str(job.get("platform") or "") == platform]
        return snapshot

    def cached_reup_videos(self) -> list[dict[str, Any]]:
        """Return reup videos, served from the active refresh snapshot when set."""
        snapshot = getattr(self, "_videos_snapshot", None)
        if snapshot is None:
            return self.database.list_reup_videos(limit=5000)
        return snapshot

    def cached_social_accounts(self, platform: str = "") -> list:
        """Return social accounts, served from the active refresh snapshot.

        Falls back to a live ``account_manager`` query outside a refresh cycle.
        """
        snapshot = getattr(self, "_social_accounts_snapshot", None)
        if snapshot is None:
            return self.account_manager.list_accounts(platform)
        if platform:
            target = normalize_platform(platform)
            return [account for account in snapshot if normalize_platform(account.platform) == target]
        return snapshot

    def cached_vault_accounts(self, platform: str) -> list[str]:
        """Return legacy vault account ids, served from the active refresh snapshot.

        Falls back to a live ``vault`` read outside a refresh cycle.
        """
        snapshot = getattr(self, "_vault_accounts_snapshot", None)
        if snapshot is None:
            return self.vault.list_accounts(platform)
        key = normalize_platform(platform)
        if key in snapshot:
            return snapshot[key]
        # Platform not pre-fetched: read once and memoise into the snapshot.
        snapshot[key] = self.vault.list_accounts(platform)
        return snapshot[key]

    def handle_queue_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        message = str(event.get("message") or "")
        job_id = str(event.get("job_id") or "")
        if message:
            self.append_log(f"{job_id}: {message}" if job_id else message)
        event_type = event.get("type")
        if event_type == "queue_finished":
            # Terminal event: refresh immediately so the UI settles at once.
            self._refresh_debounce.stop()
            self.refresh_all()
            self._set_running(False)
        elif event_type in {"job_finished", "job_retry", "job_skipped", "job_started"}:
            # Lifecycle changes are infrequent and meaningful: refresh promptly.
            self.refresh_all()
        else:
            # High-frequency events (e.g. job_progress): coalesce refreshes.
            self._request_refresh()

    def append_log(self, message: str) -> None:
        current = self.tabs.currentWidget()
        if hasattr(current, "_log"):
            current._log(message)  # type: ignore[attr-defined]
        elif hasattr(current, "log") and hasattr(current.log, "appendPlainText"):  # type: ignore[attr-defined]
            current.log.appendPlainText(message)  # type: ignore[attr-defined]
        else:
            self.current_pane().append_log(message)

    def _set_running(self, running: bool) -> None:
        for pane in self.panes:
            pane.set_running(running)

    def _on_platform_config_saved(self) -> None:
        self.update_config_summary()
        self.save_config_requested.emit()

    def update_config_summary(self) -> None:
        current = self.tabs.currentWidget() if hasattr(self, "tabs") else None
        if isinstance(current, ReupPlatformPageBase):
            self.set_config_summary(self.current_pane().config_summary_items())
        elif current is self.campaign_page:
            self.set_config_summary(
                [
                    "Bulk campaign",
                    f"{len(self.campaign_page.videos)} video",
                    f"{len(self.campaign_page.targets)} target",
                ]
            )
        elif current is self.video_library_page:
            self.set_config_summary(["Kho video", f"{len(self.cached_reup_videos())} video"])
        else:
            self.set_config_summary(["Reup", "nhiều nền tảng", "queue thật"])

    def configuration_widgets(self):
        for pane in self.panes:
            for name, widget in vars(pane).items():
                if isinstance(widget, QWidget):
                    yield f"{pane.platform}.{name}", widget


class ReupPlatformPageBase(QWidget):
    log_requested = Signal(str)
    save_config_requested = Signal()

    def __init__(self, label: str, platform: str, owner: ReupTab):
        super().__init__()
        self.label = label
        self.platform = normalize_platform(platform)
        self.owner = owner
        self.database = owner.database
        self.vault = owner.vault
        self.video_path = ""
        self.thumbnail_path = ""
        self.watermark_path = ""
        self.intro_path = ""
        self.outro_path = ""
        self.subtitle_path = ""
        self.job_rows: dict[str, int] = {}
        self._account_worker: FunctionWorker | None = None
        self._syncing_account_editor = False
        self._syncing_fixed_schedule_table = False
        self._folder_scan_path = ""
        self._folder_file_state: dict[str, tuple[int, float]] = {}
        self._folder_auto_import_paths: set[str] = set()
        self._ai_metadata_result: AIMetadataResult | None = None
        self._config_pages: dict[str, QWidget] = {}
        self._ffmpeg_service: FfmpegService | None = None
        self._ffmpeg_service_paths: tuple[str, str] | None = None

        self.config_dialog = ReupConfigDialog(self, _platform_label(self.platform))

        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(0, 0, 0, 0)
        self.root.setSpacing(12)
        self._build_platform_header()
        self._build_youtube_upload_mode_panel()
        self.main_row = QHBoxLayout()
        self.main_row.setSpacing(12)
        self.left_column = QVBoxLayout()
        self.left_column.setSpacing(12)
        self.right_column = QVBoxLayout()
        self.right_column.setSpacing(12)
        self.main_row.addLayout(self.left_column, 5)
        self.main_row.addLayout(self.right_column, 7)
        self.root.addLayout(self.main_row)
        self._build_input_panel()
        self._build_preview_panel()
        self._build_metadata_panel()
        self._build_ai_metadata_panel()
        self._build_thumbnail_tools_panel()
        self._build_account_config()
        self._build_preprocess_config()
        self._build_queue_config()
        self._build_file_post_action_config()
        self._build_advanced_config()
        self._build_actions_panel()
        self._build_history_panel()
        self._apply_platform_defaults()

    def _build_platform_header(self) -> None:
        row = QHBoxLayout()
        title = QLabel(self.label)
        title.setObjectName("sectionTitle")
        row.addWidget(title, 1)
        hint = QLabel(self._platform_hint())
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        row.addWidget(hint, 3)
        self.root.addLayout(row)

    def _platform_hint(self) -> str:
        if self.platform == "youtube":
            return "Upload video dài, Shorts hoặc bản review lên kênh YouTube đã xác thực OAuth."
        if self.platform == "facebook-reels":
            return "ĐĂng video lên Facebook Reels/Page bằng Page access token hợp lể."
        if self.platform == "tiktok":
            return "ĐĂng video dọc lên TikTok qua Content Posting API hoặc local automation nếu đã cấu hình."
        return "ĐĂng lại video lên nền tảng đã chọn."

    def _build_youtube_upload_mode_panel(self) -> None:
        if self.platform != "youtube":
            self.youtube_upload_mode_group = None
            return
        section = ReupPanel("Chế đứ đăng")
        self.youtube_mode_section = section

        mode_row = QHBoxLayout()
        self.youtube_upload_mode_group = QButtonGroup(self)
        self.youtube_upload_mode_group.setExclusive(True)
        self.youtube_upload_modes: dict[str, QRadioButton] = {}
        for index, (label, value) in enumerate(
            [
                ("1 video â†’ 1 kênh", "one_video_one_channel"),
                ("Nhiều video â†’ 1 kênh", "many_videos_one_channel"),
                ("1 video â†’ Nhiều kênh", "one_video_many_channels"),
                ("Nhiều video â†’ Nhiều kênh", "many_videos_many_channels"),
            ]
        ):
            radio = QRadioButton(label)
            radio.setProperty("mode", value)
            self.youtube_upload_mode_group.addButton(radio, index)
            self.youtube_upload_modes[value] = radio
            mode_row.addWidget(radio)
        mode_row.addStretch(1)
        section.layout.addLayout(mode_row)

        self.youtube_mode_hint = QLabel("Chế đứ 1 giữ nguyên form upload hiển tại.")
        self.youtube_mode_hint.setObjectName("fieldHint")
        self.youtube_mode_hint.setWordWrap(True)
        section.layout.addWidget(self.youtube_mode_hint)

        self.youtube_bulk_controls = QWidget()
        controls_layout = QHBoxLayout(self.youtube_bulk_controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(10)

        video_box = QWidget()
        video_layout = QVBoxLayout(video_box)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_title = QLabel("Danh sách video")
        video_title.setObjectName("fieldHint")
        self.bulk_video_list = QListWidget()
        self.bulk_video_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.bulk_video_list.setMinimumHeight(120)
        video_actions = QHBoxLayout()
        self.add_bulk_videos_button = QPushButton("Thêm video")
        self.remove_bulk_videos_button = QPushButton("Xóa video")
        self.add_bulk_videos_button.clicked.connect(self._choose_bulk_videos)
        self.remove_bulk_videos_button.clicked.connect(self._remove_selected_bulk_videos)
        video_actions.addWidget(self.add_bulk_videos_button)
        video_actions.addWidget(self.remove_bulk_videos_button)
        video_actions.addStretch(1)
        video_layout.addWidget(video_title)
        video_layout.addWidget(self.bulk_video_list)
        video_layout.addLayout(video_actions)
        controls_layout.addWidget(video_box, 1)

        channel_box = QWidget()
        channel_layout = QVBoxLayout(channel_box)
        channel_layout.setContentsMargins(0, 0, 0, 0)
        channel_title = QLabel("Kênh đích")
        channel_title.setObjectName("fieldHint")
        self.channel_filter_input = QLineEdit()
        self.channel_filter_input.setPlaceholderText("Loc kenh theo ten/nhom/label")
        self.channel_filter_input.textChanged.connect(lambda _text: self._refresh_bulk_channels())
        self.bulk_channel_list = QListWidget()
        self.bulk_channel_list.setMinimumHeight(120)
        channel_actions = QHBoxLayout()
        self.refresh_bulk_channels_button = QPushButton("Tải kênh")
        self.add_mapping_button = QPushButton("Tạo mapping")
        self.select_all_channels_button = QPushButton("Chon tat ca")
        self.clear_all_channels_button = QPushButton("Bo chon tat ca")
        self.check_all_channels_button = QPushButton("Kiểm tra quyền tất cả kênh")
        self.refresh_bulk_channels_button.clicked.connect(self._refresh_bulk_channels)
        self.add_mapping_button.clicked.connect(self._add_mapping_rows)
        self.select_all_channels_button.clicked.connect(lambda: self._set_all_bulk_channels_checked(True))
        self.clear_all_channels_button.clicked.connect(lambda: self._set_all_bulk_channels_checked(False))
        self.check_all_channels_button.clicked.connect(self._check_selected_bulk_channels)
        channel_actions.addWidget(self.refresh_bulk_channels_button)
        channel_actions.addWidget(self.select_all_channels_button)
        channel_actions.addWidget(self.clear_all_channels_button)
        channel_actions.addWidget(self.check_all_channels_button)
        channel_actions.addWidget(self.add_mapping_button)
        channel_actions.addStretch(1)
        channel_layout.addWidget(channel_title)
        channel_layout.addWidget(self.channel_filter_input)
        channel_layout.addWidget(self.bulk_channel_list)
        channel_layout.addLayout(channel_actions)
        controls_layout.addWidget(channel_box, 1)
        section.layout.addWidget(self.youtube_bulk_controls)

        self.folder_schedule_panel = ReupPanel("ĐĂng hẹn giờ từ thư mục video")
        folder_actions = QHBoxLayout()
        self.choose_video_folder_button = QPushButton("Chọn thư mục video")
        self.rescan_video_folder_button = QPushButton("Quét lại")
        self.create_queue_from_folder_button = QPushButton("Tạo hàng đợi từ thư mục")
        self.folder_path_label = QLabel("Chưa chọn thư mục")
        self.folder_path_label.setObjectName("fieldHint")
        self.choose_video_folder_button.clicked.connect(self._choose_video_folder)
        self.rescan_video_folder_button.clicked.connect(self._scan_video_folder)
        self.create_queue_from_folder_button.clicked.connect(self._create_queue_from_folder)
        folder_actions.addWidget(self.choose_video_folder_button)
        folder_actions.addWidget(self.rescan_video_folder_button)
        folder_actions.addWidget(self.create_queue_from_folder_button)
        folder_actions.addWidget(self.folder_path_label, 1)
        self.folder_schedule_panel.layout.addLayout(folder_actions)
        folder_options = QHBoxLayout()
        self.folder_recursive_check = QCheckBox("Quét cả thư mục con")
        self.folder_watch_check = QCheckBox("Theo dõi thư mục realtime")
        self.folder_skip_uploaded_check = QCheckBox("Bỏ qua video đã đăng trước đó")
        self.folder_sanitize_check = QCheckBox("Tự sanitize tên file")
        self.folder_watch_check.stateChanged.connect(lambda _state: self._update_folder_watch_timer())
        for widget in (
            self.folder_recursive_check,
            self.folder_watch_check,
            self.folder_skip_uploaded_check,
            self.folder_sanitize_check,
        ):
            folder_options.addWidget(widget)
        folder_options.addStretch(1)
        self.folder_schedule_panel.layout.addLayout(folder_options)
        folder_format_row = QHBoxLayout()
        folder_format_row.addWidget(QLabel("Định dạng"))
        self.folder_format_checks: dict[str, QCheckBox] = {}
        for ext in ("mp4", "mov", "mkv", "avi", "webm"):
            checkbox = QCheckBox(ext)
            checkbox.setChecked(True)
            checkbox.stateChanged.connect(lambda _state: self._scan_video_folder() if self._folder_scan_path else None)
            self.folder_format_checks[ext] = checkbox
            folder_format_row.addWidget(checkbox)
        folder_format_row.addStretch(1)
        self.folder_schedule_panel.layout.addLayout(folder_format_row)
        self.folder_video_table = QTableWidget(0, 6)
        self.folder_video_table.setHorizontalHeaderLabels(
            ["Tên file", "Dung lượng", "Thời lượng", "Đứ phân giải", "Ngày tạo", "Trạng thái"]
        )
        self.folder_video_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.folder_video_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.folder_video_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        folder_header = self.folder_video_table.horizontalHeader()
        folder_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        folder_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        folder_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        folder_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        folder_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        folder_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.folder_video_table.setMinimumHeight(150)
        self.folder_video_table.setWordWrap(False)
        self.folder_video_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.folder_schedule_panel.layout.addWidget(self.folder_video_table)
        self.folder_watch_timer = QTimer(self)
        self.folder_watch_timer.setInterval(10_000)
        self.folder_watch_timer.timeout.connect(self._scan_video_folder)
        section.layout.addWidget(self.folder_schedule_panel)

        self.fixed_schedule_panel = ReupPanel("Lịch đăng cố định")
        schedule_form = QFormLayout()
        self.fixed_schedule_start_date = QDateEdit()
        self.fixed_schedule_start_date.setCalendarPopup(True)
        self.fixed_schedule_start_date.setDate(QDate.currentDate())
        self.fixed_schedule_times = QListWidget()
        self.fixed_schedule_times.setMinimumHeight(82)
        for value in ("08:00", "12:00", "18:00"):
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.fixed_schedule_times.addItem(item)
        self.fixed_schedule_max_per_day = QSpinBox()
        self.fixed_schedule_max_per_day.setRange(1, 100)
        self.fixed_schedule_max_per_day.setValue(3)
        self.fixed_schedule_min_gap = QSpinBox()
        self.fixed_schedule_min_gap.setRange(0, 1440)
        self.fixed_schedule_min_gap.setValue(0)
        self.fixed_schedule_min_gap.setSuffix(" phút")
        self.fixed_schedule_timezone = QComboBox()
        for timezone_name in ("Asia/Ho_Chi_Minh", "UTC", "Asia/Bangkok", "Asia/Tokyo", "America/Los_Angeles"):
            self.fixed_schedule_timezone.addItem(timezone_name, timezone_name)
        schedule_form.addRow("Ngày bắt đầu", self.fixed_schedule_start_date)
        schedule_form.addRow("Giờ đăng trong ngày", self.fixed_schedule_times)
        schedule_form.addRow("Số video tối đa mỗi ngày", self.fixed_schedule_max_per_day)
        schedule_form.addRow("Khoảng nghỉ tối thiều", self.fixed_schedule_min_gap)
        schedule_form.addRow("Timezone", self.fixed_schedule_timezone)
        self.fixed_schedule_panel.layout.addLayout(schedule_form)
        fixed_actions = QHBoxLayout()
        self.generate_fixed_schedule_button = QPushButton("Tạo lịch tự đứng")
        self.generate_fixed_schedule_button.clicked.connect(self._generate_fixed_schedule)
        fixed_actions.addWidget(self.generate_fixed_schedule_button)
        fixed_actions.addStretch(1)
        self.fixed_schedule_panel.layout.addLayout(fixed_actions)

        range_form = QFormLayout()
        self.range_schedule_start = QDateTimeEdit()
        self.range_schedule_start.setCalendarPopup(True)
        self.range_schedule_start.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        self.range_schedule_end = QDateTimeEdit()
        self.range_schedule_end.setCalendarPopup(True)
        self.range_schedule_end.setDateTime(QDateTime.currentDateTime().addSecs(86400))
        self.range_schedule_mode_group = QButtonGroup(self)
        self.range_schedule_mode_group.setExclusive(True)
        mode_widget = QWidget()
        mode_layout = QHBoxLayout(mode_widget)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        for label, value in (
            ("Chia đượu thời gian", "even"),
            ("Random trong khoảng", "random"),
            ("Khoảng cách cố định", "fixed_gap"),
        ):
            radio = QRadioButton(label)
            radio.setProperty("mode", value)
            self.range_schedule_mode_group.addButton(radio)
            mode_layout.addWidget(radio)
            if value == "even":
                radio.setChecked(True)
        mode_layout.addStretch(1)
        self.range_schedule_gap = QComboBox()
        for label, value in (("30 phút", 30), ("1h", 60), ("2h", 120), ("4h", 240)):
            self.range_schedule_gap.addItem(label, value)
        self.range_schedule_max_per_day = QSpinBox()
        self.range_schedule_max_per_day.setRange(1, 500)
        self.range_schedule_max_per_day.setValue(10)
        self.range_schedule_blocked = QLineEdit("00:00-06:00")
        self.range_schedule_blocked.setPlaceholderText("VD: 00:00-06:00, 12:00-13:00")
        self.range_schedule_no_duplicate = QCheckBox("Không trùng giờ")
        self.range_schedule_no_duplicate.setChecked(True)
        self.range_schedule_no_duplicate.setEnabled(False)
        jitter_widget = QWidget()
        jitter_layout = QHBoxLayout(jitter_widget)
        jitter_layout.setContentsMargins(0, 0, 0, 0)
        self.range_schedule_jitter_enabled = QCheckBox("Lểch ngẫu nhiên")
        self.range_schedule_jitter = QSpinBox()
        self.range_schedule_jitter.setRange(0, 240)
        self.range_schedule_jitter.setValue(0)
        self.range_schedule_jitter.setSuffix(" phút")
        jitter_layout.addWidget(self.range_schedule_jitter_enabled)
        jitter_layout.addWidget(self.range_schedule_jitter)
        jitter_layout.addStretch(1)
        range_form.addRow("Ngày giờ bắt đầu", self.range_schedule_start)
        range_form.addRow("Ngày giờ kết thúc", self.range_schedule_end)
        range_form.addRow("Kiều chia lịch", mode_widget)
        range_form.addRow("Khoảng cách cố định", self.range_schedule_gap)
        range_form.addRow("Tối đa video/ngày", self.range_schedule_max_per_day)
        range_form.addRow("Khung giờ cấm", self.range_schedule_blocked)
        range_form.addRow("", self.range_schedule_no_duplicate)
        range_form.addRow("Jitter", jitter_widget)
        self.fixed_schedule_panel.layout.addLayout(range_form)
        range_actions = QHBoxLayout()
        self.generate_range_schedule_button = QPushButton("Tạo lịch từ khoảng thời gian")
        self.generate_range_schedule_button.clicked.connect(self._generate_range_schedule)
        self.range_schedule_preset_name = QLineEdit()
        self.range_schedule_preset_name.setPlaceholderText("Tên preset lịch")
        self.range_schedule_preset_combo = QComboBox()
        self.save_range_schedule_preset_button = QPushButton("Lưu preset")
        self.load_range_schedule_preset_button = QPushButton("Tải preset")
        self.save_range_schedule_preset_button.clicked.connect(self._save_range_schedule_preset)
        self.load_range_schedule_preset_button.clicked.connect(self._load_range_schedule_preset)
        range_actions.addWidget(self.generate_range_schedule_button)
        range_actions.addWidget(self.range_schedule_preset_name)
        range_actions.addWidget(self.save_range_schedule_preset_button)
        range_actions.addWidget(self.range_schedule_preset_combo)
        range_actions.addWidget(self.load_range_schedule_preset_button)
        range_actions.addStretch(1)
        self.fixed_schedule_panel.layout.addLayout(range_actions)
        self._refresh_range_schedule_presets()

        self.fixed_schedule_table = QTableWidget(0, 8)
        self.fixed_schedule_table.setHorizontalHeaderLabels(
            ["STT", "Video", "Kênh", "Ngày giờ đăng", "Tiêu đượ", "Hashtag", "Thumbnail", "Trạng thái"]
        )
        self.fixed_schedule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.fixed_schedule_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.fixed_schedule_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.fixed_schedule_table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.fixed_schedule_table.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.fixed_schedule_table.setMinimumHeight(180)
        fixed_header = self.fixed_schedule_table.horizontalHeader()
        fixed_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        fixed_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        fixed_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        fixed_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        fixed_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        fixed_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        fixed_header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        fixed_header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        self.fixed_schedule_table.itemChanged.connect(lambda _item: self._refresh_fixed_schedule_warnings())
        try:
            self.fixed_schedule_table.model().rowsMoved.connect(
                lambda *_args: self._refresh_fixed_schedule_from_table_order()
            )
        except Exception:
            pass
        self.fixed_schedule_panel.layout.addWidget(self.fixed_schedule_table)
        self.range_schedule_timeline = QLabel("")
        self.range_schedule_timeline.setObjectName("fieldHint")
        self.range_schedule_timeline.setWordWrap(True)
        self.fixed_schedule_panel.layout.addWidget(self.range_schedule_timeline)
        section.layout.addWidget(self.fixed_schedule_panel)

        self.distribution_panel = ReupPanel("Kiều phân phối video")
        distribution_row = QHBoxLayout()
        self.distribution_group = QButtonGroup(self)
        self.distribution_group.setExclusive(True)
        for label, value in (
            ("Tất cả video -> tất cả kênh", "all_channels"),
            ("Chia đượu round-robin", "round_robin"),
            ("Random video cho từng kênh", "random"),
            ("Mapping thủ công", "manual"),
            ("Mỗi kênh dùng thư mục riêng", "folder_per_channel"),
        ):
            radio = QRadioButton(label)
            radio.setProperty("distribution", value)
            self.distribution_group.addButton(radio)
            distribution_row.addWidget(radio)
            if value == "all_channels":
                radio.setChecked(True)
        distribution_row.addStretch(1)
        self.distribution_panel.layout.addLayout(distribution_row)
        section.layout.addWidget(self.distribution_panel)

        self.mapping_table = QTableWidget(0, MAP_COLUMNS)
        self.mapping_table.setHorizontalHeaderLabels(
            [
                "âœ“",
                "Video",
                "Kênh",
                "Nền tảng",
                "Tiêu đượ",
                "Mô tả",
                "Hashtag",
                "Thumbnail",
                "Privacy",
                "Lịch đăng",
                "Trạng thái",
                "Progress",
                "Lỗi",
                "Link",
            ]
        )
        self.mapping_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.mapping_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.mapping_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        header = self.mapping_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(MAP_PLATFORM, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_TITLE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(MAP_DESCRIPTION, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(MAP_TAGS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_THUMBNAIL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(MAP_PRIVACY, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_SCHEDULE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_PROGRESS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(MAP_ERROR, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(MAP_LINK, QHeaderView.ResizeMode.Stretch)
        self.mapping_table.setMinimumHeight(190)
        self.mapping_table.setSortingEnabled(True)
        self.mapping_table.setWordWrap(False)
        self.mapping_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.mapping_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.mapping_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.mapping_table.verticalHeader().setDefaultSectionSize(30)
        section.layout.addWidget(self.mapping_table)

        filter_row = QHBoxLayout()
        self.mapping_search_input = QLineEdit()
        self.mapping_search_input.setPlaceholderText("Tìm nhanh video / kênh / trạng thái / ngày")
        self.mapping_search_input.textChanged.connect(lambda _text: self._apply_mapping_filter())
        self.mapping_status_filter = QComboBox()
        for label, value in (
            ("Tất cả trạng thái", ""),
            ("Chưa tạo job", "Chưa tạo job"),
            ("Lỗi", "lỗi"),
            ("Published", "published"),
        ):
            self.mapping_status_filter.addItem(label, value)
        self.mapping_status_filter.currentIndexChanged.connect(lambda _index: self._apply_mapping_filter())
        self.mapping_channel_filter = QComboBox()
        self.mapping_channel_filter.addItem("Tất cả kênh", "")
        self.mapping_channel_filter.currentIndexChanged.connect(lambda _index: self._apply_mapping_filter())
        self.mapping_video_filter = QComboBox()
        self.mapping_video_filter.addItem("Tất cả video", "")
        self.mapping_video_filter.currentIndexChanged.connect(lambda _index: self._apply_mapping_filter())
        self.mapping_date_filter = QComboBox()
        self.mapping_date_filter.addItem("Tất cả ngày", "")
        self.mapping_date_filter.currentIndexChanged.connect(lambda _index: self._apply_mapping_filter())
        filter_row.addWidget(self.mapping_search_input, 2)
        filter_row.addWidget(self.mapping_status_filter, 1)
        filter_row.addWidget(self.mapping_channel_filter, 1)
        filter_row.addWidget(self.mapping_video_filter, 1)
        filter_row.addWidget(self.mapping_date_filter, 1)
        filter_row.addStretch(1)
        section.layout.addLayout(filter_row)

        table_actions = QHBoxLayout()
        self.delete_mapping_rows_button = QPushButton("Xóa dòng đã chọn")
        self.duplicate_mapping_rows_button = QPushButton("Duplicate job")
        self.apply_metadata_all_channels_button = QPushButton("Áp dụng metadata cho tất cả kênh")
        self.variant_metadata_button = QPushButton("Tạo biến thề metadata")
        self.import_mapping_csv_button = QPushButton("Import CSV mapping")
        self.export_mapping_csv_button = QPushButton("Xuất CSV")
        self.retry_failed_mapping_button = QPushButton("Retry job lỗi")
        self.reupload_mapping_button = QPushButton("Re-upload")
        self.pause_mapping_queue_button = QPushButton("Tạm dừng queue")
        self.resume_mapping_queue_button = QPushButton("Tiếp tục queue")
        self.stop_mapping_queue_button = QPushButton("Dừng queue")
        self.bulk_schedule_input = QLineEdit()
        self.bulk_schedule_input.setPlaceholderText("YYYY-MM-DDTHH:MM:SS+07:00")
        self.bulk_channel_combo = QComboBox()
        self.bulk_privacy_combo = QComboBox()
        for label, value in [("Private", "private"), ("Public", "public"), ("Unlisted", "unlisted")]:
            self.bulk_privacy_combo.addItem(label, value)
        self.apply_bulk_schedule_button = QPushButton("Gán lịch")
        self.apply_bulk_channel_button = QPushButton("Đổi kênh")
        self.apply_bulk_privacy_button = QPushButton("Đổi privacy")
        self.delete_mapping_rows_button.clicked.connect(self._delete_selected_mapping_rows)
        self.duplicate_mapping_rows_button.clicked.connect(self._duplicate_selected_mapping_rows)
        self.apply_metadata_all_channels_button.clicked.connect(self._apply_metadata_to_all_mapping_rows)
        self.variant_metadata_button.clicked.connect(self._create_metadata_variants)
        self.import_mapping_csv_button.clicked.connect(self._import_mapping_csv)
        self.export_mapping_csv_button.clicked.connect(self._export_mapping_csv)
        self.retry_failed_mapping_button.clicked.connect(self._retry_failed_mapping_jobs)
        self.reupload_mapping_button.clicked.connect(self._reupload_mapping_jobs)
        self.pause_mapping_queue_button.clicked.connect(self.owner.pause_queue)
        self.resume_mapping_queue_button.clicked.connect(self.owner.resume_queue)
        self.stop_mapping_queue_button.clicked.connect(self.owner.stop_queue)
        self.apply_bulk_schedule_button.clicked.connect(self._apply_bulk_schedule)
        self.apply_bulk_channel_button.clicked.connect(self._apply_bulk_channel)
        self.apply_bulk_privacy_button.clicked.connect(self._apply_bulk_privacy)
        for widget in (
            self.delete_mapping_rows_button,
            self.duplicate_mapping_rows_button,
            self.apply_metadata_all_channels_button,
            self.variant_metadata_button,
            self.bulk_schedule_input,
            self.apply_bulk_schedule_button,
            self.bulk_channel_combo,
            self.apply_bulk_channel_button,
            self.bulk_privacy_combo,
            self.apply_bulk_privacy_button,
            self.import_mapping_csv_button,
            self.export_mapping_csv_button,
            self.retry_failed_mapping_button,
            self.reupload_mapping_button,
            self.pause_mapping_queue_button,
            self.resume_mapping_queue_button,
            self.stop_mapping_queue_button,
        ):
            table_actions.addWidget(widget)
        table_actions.addStretch(1)
        section.layout.addLayout(table_actions)

        self.root.addWidget(section)
        self.youtube_upload_mode_group.buttonClicked.connect(lambda _button: self._on_youtube_mode_changed())
        self.youtube_upload_modes["one_video_one_channel"].setChecked(True)
        self._on_youtube_mode_changed()

    def current_youtube_upload_mode(self) -> str:
        if self.platform != "youtube" or not getattr(self, "youtube_upload_mode_group", None):
            return "one_video_one_channel"
        button = self.youtube_upload_mode_group.checkedButton()
        return str(button.property("mode") or "one_video_one_channel") if button else "one_video_one_channel"

    def _on_youtube_mode_changed(self) -> None:
        if self.platform != "youtube":
            return
        mode = self.current_youtube_upload_mode()
        show_videos = mode in {"many_videos_one_channel", "many_videos_many_channels"}
        show_channels = mode in {"one_video_many_channels", "many_videos_many_channels"}
        show_mapping = mode in {"one_video_many_channels", "many_videos_many_channels"}
        show_fixed_schedule = mode == "many_videos_one_channel"
        self.youtube_bulk_controls.setVisible(mode != "one_video_one_channel")
        self.bulk_video_list.parentWidget().setVisible(show_videos)
        self.bulk_channel_list.parentWidget().setVisible(show_channels)
        self.folder_schedule_panel.setVisible(mode in {"many_videos_one_channel", "many_videos_many_channels"})
        self.fixed_schedule_panel.setVisible(show_fixed_schedule)
        self.distribution_panel.setVisible(mode == "many_videos_many_channels")
        self.mapping_table.setVisible(show_mapping)
        self.mapping_search_input.setVisible(show_mapping)
        self.mapping_status_filter.setVisible(show_mapping)
        self.mapping_channel_filter.setVisible(show_mapping)
        self.mapping_video_filter.setVisible(show_mapping)
        self.mapping_date_filter.setVisible(show_mapping)
        for widget in (
            self.delete_mapping_rows_button,
            self.duplicate_mapping_rows_button,
            self.apply_metadata_all_channels_button,
            self.variant_metadata_button,
            self.bulk_schedule_input,
            self.apply_bulk_schedule_button,
            self.bulk_channel_combo,
            self.apply_bulk_channel_button,
            self.bulk_privacy_combo,
            self.apply_bulk_privacy_button,
            self.import_mapping_csv_button,
            self.export_mapping_csv_button,
            self.retry_failed_mapping_button,
            self.reupload_mapping_button,
            self.pause_mapping_queue_button,
            self.resume_mapping_queue_button,
            self.stop_mapping_queue_button,
        ):
            widget.setVisible(show_mapping)
        hints = {
            "one_video_one_channel": "Chế đứ 1 giữ nguyên form upload hiển tại.",
            "many_videos_one_channel": "Chọn nhiều video, dùng kênh đang chọn ở ô Tài khoản đăng.",
            "one_video_many_channels": "Chọn 1 video ở form hiển tại, tick nhiều kênh rồi tạo mapping.",
            "many_videos_many_channels": "Chọn nhiều video, tick nhiều kênh rồi tạo bảng mapping video ↔ kênh.",
        }
        self.youtube_mode_hint.setText(hints.get(mode, ""))
        if mode in {"one_video_many_channels", "many_videos_many_channels"}:
            self._refresh_bulk_channels()
            self._refresh_mapping_filter_options()

    def _fixed_schedule_start_date_value(self) -> date:
        qdate = self.fixed_schedule_start_date.date()
        return date(qdate.year(), qdate.month(), qdate.day())

    def _choose_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục video")
        if not folder:
            return
        self._folder_scan_path = folder
        self._folder_auto_import_paths.clear()
        self.folder_path_label.setText(folder)
        self._scan_video_folder()
        self._update_folder_watch_timer()

    def _scan_video_folder(self) -> None:
        if not self._folder_scan_path:
            self.append_log("Chưa chọn thư mục video.")
            return
        root = Path(self._folder_scan_path)
        if not root.is_dir():
            self.append_log(f"Thư mục video không tồn tại: {root}")
            return
        paths = self._iter_folder_videos(root)
        existing_running_paths = set(self._folder_video_paths(statuses={"đang đăng", "dang dang"}))
        active_status_by_path = self._folder_active_job_status_by_path()
        auto_import_candidates: list[str] = []
        self.folder_video_table.setRowCount(0)
        for path in paths:
            status = self._append_folder_video_row(
                path,
                preserve_running=str(path) in existing_running_paths,
                active_status=active_status_by_path.get(str(path), ""),
            )
            if status == "chưa dùng":
                auto_import_candidates.append(str(path))
        if self.folder_watch_check.isChecked() and auto_import_candidates:
            self._create_queue_from_folder(paths=auto_import_candidates, source="watchdog")
        self.append_log(f"Đã quét thư mục video: {root} | {len(paths)} file")

    def _ffmpeg(self) -> FfmpegService:
        """Return a cached ``FfmpegService`` for this pane.

        Reusing one instance avoids reconstructing the service (and discarding
        its internal probe cache) for every folder row / thumbnail extraction.
        The instance is rebuilt only if the configured ffmpeg/ffprobe paths
        change.
        """
        paths = (self.owner.config.ffmpeg_path, self.owner.config.ffprobe_path)
        if self._ffmpeg_service is None or self._ffmpeg_service_paths != paths:
            self._ffmpeg_service = FfmpegService(*paths)
            self._ffmpeg_service_paths = paths
        return self._ffmpeg_service

    def _iter_folder_videos(self, root: Path) -> list[Path]:
        return iter_folder_videos(
            root,
            self._selected_folder_extensions(),
            recursive=self.folder_recursive_check.isChecked(),
        )

    def _append_folder_video_row(self, path: Path, *, preserve_running: bool = False, active_status: str = "") -> str:
        row = self.folder_video_table.rowCount()
        self.folder_video_table.insertRow(row)
        status = "đang đăng" if preserve_running else "chưa dùng"
        duration_text = ""
        resolution_text = ""
        signature = ""
        content_hash = ""
        size = path.stat().st_size if path.exists() else 0
        created = datetime.fromtimestamp(path.stat().st_ctime).strftime("%Y-%m-%d %H:%M:%S") if path.exists() else ""
        display_name = path.name
        if active_status:
            status = active_status
        elif not preserve_running and not self._is_folder_file_stable(path):
            status = "đang copy - chờ ổn định 10s"
        else:
            try:
                ffmpeg = self._ffmpeg()
                meta = ffmpeg.probe_video(str(path), require_audio=False)
                duration_text = _format_duration(float(meta.duration or 0))
                resolution_text = f"{meta.width or 0}x{meta.height or 0}" if meta.width or meta.height else ""
                signature = video_identity_hash(str(path), duration=float(meta.duration or 0))
                content_hash = video_content_hash(str(path))
                if self.folder_skip_uploaded_check.isChecked() and (
                    self.owner.database.find_uploaded_video_history(
                        identity_hash=signature, platform=self._upload_platform(), limit=1
                    )
                    or self.owner.database.find_uploaded_video_history(
                        video_hash=content_hash, platform=self._upload_platform(), limit=1
                    )
                ):
                    status = "đã đăng"
                elif self.folder_sanitize_check.isChecked():
                    display_name = _sanitize_filename_text(path.stem) + path.suffix.lower()
            except Exception as exc:
                status = "failed"
                self.append_log(
                    f"Folder video failed: {path.name} | {exc} | {datetime.now().isoformat(timespec='seconds')}"
                )
        values = [
            (display_name, str(path)),
            (_format_size(size), size),
            (duration_text, duration_text),
            (resolution_text, resolution_text),
            (created, created),
            (status, status),
        ]
        for col, (text_value, data_value) in enumerate(values):
            item = QTableWidgetItem(text_value)
            if data_value not in ("", None):
                item.setData(Qt.ItemDataRole.UserRole, data_value)
                item.setToolTip(str(data_value))
            self.folder_video_table.setItem(row, col, item)
        name_item = self.folder_video_table.item(row, FOLDER_NAME)
        if name_item:
            name_item.setData(Qt.ItemDataRole.UserRole + 1, signature)
            name_item.setData(Qt.ItemDataRole.UserRole + 2, content_hash)
            name_item.setToolTip(str(path))
        if status == "failed":
            self._mark_folder_row(row, QColor("#7f1d1d"))
        elif status == "đã đăng":
            self._mark_folder_row(row, QColor("#713f12"))
        elif status == "đang đăng":
            self._mark_folder_row(row, QColor("#14532d"))
        elif "copy" in status:
            self._mark_folder_row(row, QColor("#1e3a8a"))
        return status

    def _mark_folder_row(self, row: int, color: QColor) -> None:
        for col in range(self.folder_video_table.columnCount()):
            item = self.folder_video_table.item(row, col)
            if item:
                item.setBackground(color)

    def _is_folder_file_stable(self, path: Path) -> bool:
        return is_file_stable(path, self._folder_file_state)

    def _folder_video_paths(self, *, statuses: set[str] | None = None) -> list[str]:
        paths: list[str] = []
        for row in range(self.folder_video_table.rowCount()):
            status = (
                self.folder_video_table.item(row, FOLDER_STATUS).text().strip().lower()
                if self.folder_video_table.item(row, FOLDER_STATUS)
                else ""
            )
            if statuses and status not in statuses:
                continue
            item = self.folder_video_table.item(row, FOLDER_NAME)
            if item:
                path = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if path:
                    paths.append(path)
        return paths

    def _create_queue_from_folder(self, *, paths: list[str] | None = None, source: str = "manual") -> None:
        paths = paths or self._folder_video_paths(statuses={"chưa dùng"})
        if not paths:
            self.append_log("Không có video hợp lể trong thư mục đề tạo hàng đợi.")
            return
        new_paths: list[str] = []
        for path in paths:
            if path in self._folder_auto_import_paths:
                continue
            if not any(
                self.bulk_video_list.item(row).data(Qt.ItemDataRole.UserRole) == path
                for row in range(self.bulk_video_list.count())
            ):
                item = QListWidgetItem(_folder_display_title(path, sanitize=self.folder_sanitize_check.isChecked()))
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(path)
                self.bulk_video_list.addItem(item)
                new_paths.append(path)
        if not new_paths:
            return
        mode = self.current_youtube_upload_mode()
        if mode == "many_videos_many_channels":
            channels = self._selected_bulk_channels()
            if not channels:
                self.append_log("Chưa chọn kênh đề đưa video từ thư mục vào mapping.")
                return
            self._add_mapping_rows_for(new_paths, channels, checked=source == "manual")
        elif mode == "many_videos_one_channel":
            if not self.selected_account_id():
                self.append_log("Chưa chọn kênh YouTube đề tạo lịch từ thư mục.")
                return
            self._generate_fixed_schedule()
        else:
            self.append_log("Chế đứ hiển tại chưa hỗ trợ tạo hàng đợi từ thư mục video.")
            return
        self._folder_auto_import_paths.update(new_paths)
        self._mark_folder_paths_as_queued(new_paths)
        self.append_log(f"Đã đưa {len(new_paths)} video từ thư mục vào chế đứ hiển tại ({source}).")

    def _update_folder_watch_timer(self) -> None:
        if not hasattr(self, "folder_watch_timer"):
            return
        if self.folder_watch_check.isChecked() and self._folder_scan_path:
            self.folder_watch_timer.start()
            self.append_log(f"Đang theo dõi realtime thư mục: {self._folder_scan_path}")
        else:
            self.folder_watch_timer.stop()

    def _fixed_schedule_daily_times(self) -> list[time]:
        values: list[time] = []
        for row in range(self.fixed_schedule_times.count()):
            item = self.fixed_schedule_times.item(row)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            try:
                values.append(time.fromisoformat(item.text().strip()))
            except ValueError:
                continue
        return values

    def _generate_fixed_schedule(self) -> None:
        if self.current_youtube_upload_mode() != "many_videos_one_channel":
            return
        videos = self._bulk_video_paths()
        if not videos:
            self.append_log("Chưa chọn video đề tạo lịch cố định.")
            return
        account_id = self.selected_account_id()
        if not account_id:
            self.append_log("Chưa chọn kênh YouTube đề tạo lịch cố định.")
            return
        payloads = [
            {
                "video_path": path,
                "title": self.title_input.text().strip()
                or _folder_display_title(path, sanitize=self.folder_sanitize_check.isChecked()),
                "description": self.description_input.toPlainText(),
                "tags": self.tags_input.text(),
                "thumbnail_path": self.thumbnail_input.text().strip(),
                "privacy": str(self.privacy.currentData() or "private"),
            }
            for path in videos
        ]
        try:
            jobs = SchedulePlanner().generate_fixed_schedule(
                payloads,
                account_id,
                self._fixed_schedule_start_date_value(),
                self._fixed_schedule_daily_times(),
                self.fixed_schedule_max_per_day.value(),
                self.fixed_schedule_min_gap.value(),
                str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh"),
            )
        except Exception as exc:
            self.append_log(f"Lỗi tạo lịch cố định: {exc}")
            return
        self._syncing_fixed_schedule_table = True
        try:
            self.fixed_schedule_table.setRowCount(0)
            for job in jobs:
                self._append_fixed_schedule_row(job)
        finally:
            self._syncing_fixed_schedule_table = False
        self._refresh_fixed_schedule_warnings()
        self._render_range_schedule_timeline()
        self.append_log(f"Đã tạo lịch cố định cho {len(jobs)} video.")

    def _generate_range_schedule(self) -> None:
        if self.current_youtube_upload_mode() != "many_videos_one_channel":
            return
        videos = self._bulk_video_paths()
        if not videos:
            self.append_log("Chưa chọn video đề tạo lịch theo khoảng thời gian.")
            return
        account_id = self.selected_account_id()
        if not account_id:
            self.append_log("Chưa chọn kênh YouTube đề tạo lịch theo khoảng thời gian.")
            return
        timezone_name = str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")
        start_at = self._date_time_edit_value(self.range_schedule_start, timezone_name)
        end_at = self._date_time_edit_value(self.range_schedule_end, timezone_name)
        now = datetime.now(ZoneInfo(timezone_name))
        if start_at <= now:
            self.append_log("Cảnh báo: Ngày giờ bắt đầu đã qua. Nên chọn now + buffer hoặc bấm ĐĂng ngay.")
        payloads = [
            {
                "video_path": path,
                "account_id": account_id,
                "title": self.title_input.text().strip()
                or _folder_display_title(path, sanitize=self.folder_sanitize_check.isChecked()),
                "description": self.description_input.toPlainText(),
                "tags": self.tags_input.text(),
                "thumbnail_path": self.thumbnail_input.text().strip(),
                "privacy": str(self.privacy.currentData() or "private"),
            }
            for path in videos
        ]
        try:
            jobs = SchedulePlanner().generate_schedule_by_range(
                payloads,
                start_at,
                end_at,
                self._range_schedule_mode(),
                int(self.range_schedule_gap.currentData() or 60),
                self.range_schedule_max_per_day.value(),
                self._range_blocked_hours(),
                self.range_schedule_jitter.value() if self.range_schedule_jitter_enabled.isChecked() else 0,
            )
        except Exception as exc:
            self.append_log(f"Lỗi tạo lịch theo khoảng thời gian: {exc}")
            return
        self._syncing_fixed_schedule_table = True
        try:
            self.fixed_schedule_table.setRowCount(0)
            for job in jobs:
                self._append_fixed_schedule_row(job)
        finally:
            self._syncing_fixed_schedule_table = False
        if len(jobs) < len(videos):
            self.append_log(f"Cảnh báo: thiếu slot cho {len(videos) - len(jobs)} video trong khoảng thời gian đã chọn.")
        self._refresh_fixed_schedule_warnings()
        self._render_range_schedule_timeline()
        self.append_log(f"Đã tạo lịch theo khoảng thời gian cho {len(jobs)} video.")

    def _date_time_edit_value(self, widget: QDateTimeEdit, timezone_name: str) -> datetime:
        raw = widget.dateTime().toPython()
        zone = ZoneInfo(timezone_name)
        if raw.tzinfo is None:
            return raw.replace(tzinfo=zone, second=0, microsecond=0)
        return raw.astimezone(zone).replace(second=0, microsecond=0)

    def _range_schedule_mode(self) -> str:
        button = self.range_schedule_mode_group.checkedButton()
        return str(button.property("mode") or "even") if button else "even"

    def _range_blocked_hours(self) -> list[tuple[str, str]]:
        ranges: list[tuple[str, str]] = []
        for raw_part in self.range_schedule_blocked.text().replace(";", ",").split(","):
            part = raw_part.strip()
            if not part or "-" not in part:
                continue
            start, end = [item.strip() for item in part.split("-", 1)]
            ranges.append((start, end))
        return ranges

    def _save_range_schedule_preset(self) -> None:
        name = self.range_schedule_preset_name.text().strip()
        if not name:
            self.append_log("Chưa nhập tên preset lịch.")
            return
        timezone_name = str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")
        payload = {
            "start_time": self._date_time_edit_value(self.range_schedule_start, timezone_name).isoformat(),
            "end_time": self._date_time_edit_value(self.range_schedule_end, timezone_name).isoformat(),
            "mode": self._range_schedule_mode(),
            "gap_minutes": int(self.range_schedule_gap.currentData() or 60),
            "max_per_day": self.range_schedule_max_per_day.value(),
            "blocked_hours": self.range_schedule_blocked.text().strip(),
            "jitter_enabled": self.range_schedule_jitter_enabled.isChecked(),
            "jitter_minutes": self.range_schedule_jitter.value(),
            "timezone": timezone_name,
        }
        self.owner.database.save_preset(f"reup_schedule_range:{name}", "reup_schedule_range", payload)
        self._refresh_range_schedule_presets()
        self.append_log(f"Đã lưu preset lịch: {name}")

    def _refresh_range_schedule_presets(self) -> None:
        if not hasattr(self, "range_schedule_preset_combo"):
            return
        current = self.range_schedule_preset_combo.currentData()
        self.range_schedule_preset_combo.clear()
        for name, payload in self.owner.database.list_presets("reup_schedule_range").items():
            display = name.replace("reup_schedule_range:", "", 1)
            self.range_schedule_preset_combo.addItem(display, payload)
        index = self.range_schedule_preset_combo.findData(current)
        if index >= 0:
            self.range_schedule_preset_combo.setCurrentIndex(index)

    def _load_range_schedule_preset(self) -> None:
        payload = self.range_schedule_preset_combo.currentData()
        if not isinstance(payload, dict):
            return
        self.fixed_schedule_timezone.setCurrentText(str(payload.get("timezone") or "Asia/Ho_Chi_Minh"))
        self._set_datetime_edit(self.range_schedule_start, str(payload.get("start_time") or ""))
        self._set_datetime_edit(self.range_schedule_end, str(payload.get("end_time") or ""))
        for button in self.range_schedule_mode_group.buttons():
            if str(button.property("mode") or "") == str(payload.get("mode") or "even"):
                button.setChecked(True)
        _set_combo_data(self.range_schedule_gap, int(payload.get("gap_minutes") or 60))
        self.range_schedule_max_per_day.setValue(int(payload.get("max_per_day") or 10))
        self.range_schedule_blocked.setText(str(payload.get("blocked_hours") or ""))
        self.range_schedule_jitter_enabled.setChecked(bool(payload.get("jitter_enabled")))
        self.range_schedule_jitter.setValue(int(payload.get("jitter_minutes") or 0))
        self.append_log(f"Đã tải preset lịch: {self.range_schedule_preset_combo.currentText()}")

    def _set_datetime_edit(self, widget: QDateTimeEdit, value: str) -> None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return
        widget.setDateTime(QDateTime.fromSecsSinceEpoch(int(parsed.timestamp())))

    def _render_range_schedule_timeline(self) -> None:
        if not hasattr(self, "range_schedule_timeline"):
            return
        times: list[str] = []
        for row in range(self.fixed_schedule_table.rowCount()):
            item = self.fixed_schedule_table.item(row, 3)
            if item and item.text().strip():
                times.append(item.text().strip())
        if not times:
            self.range_schedule_timeline.setText("")
            return
        buckets: dict[str, int] = {}
        for value in times:
            day = value[:10]
            buckets[day] = buckets.get(day, 0) + 1
        timeline = " | ".join(f"{day} {'#' * min(count, 20)} {count}" for day, count in sorted(buckets.items()))
        self.range_schedule_timeline.setText(f"Timeline: {timeline}")

    def _append_fixed_schedule_row(self, job: JobUpload) -> None:
        row = self.fixed_schedule_table.rowCount()
        self.fixed_schedule_table.insertRow(row)
        schedule_text = job.schedule_time.isoformat(timespec="minutes") if job.schedule_time else ""
        values = [
            (str(row + 1), ""),
            (Path(job.video_path).name, job.video_path),
            (self._account_label(job.account_id), job.account_id),
            (schedule_text, ""),
            (job.title, ""),
            (", ".join(job.tags), ""),
            (job.thumbnail_path, job.thumbnail_path),
            ("scheduled", ""),
        ]
        for col, (text_value, data_value) in enumerate(values):
            item = QTableWidgetItem(text_value)
            if col == 0:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if data_value:
                item.setData(Qt.ItemDataRole.UserRole, data_value)
                item.setToolTip(data_value)
            self.fixed_schedule_table.setItem(row, col, item)

    def _refresh_fixed_schedule_from_table_order(self) -> None:
        if self._syncing_fixed_schedule_table or self.current_youtube_upload_mode() != "many_videos_one_channel":
            return
        rows = self._fixed_schedule_video_payloads()
        if not rows:
            return
        account_id = str(rows[0].get("account_id") or self.selected_account_id())
        if not account_id:
            return
        try:
            jobs = SchedulePlanner().generate_fixed_schedule(
                rows,
                account_id,
                self._fixed_schedule_start_date_value(),
                self._fixed_schedule_daily_times(),
                self.fixed_schedule_max_per_day.value(),
                self.fixed_schedule_min_gap.value(),
                str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh"),
            )
        except Exception as exc:
            self.append_log(f"Lỗi cập nhật lịch sau khi đổi thứ tự: {exc}")
            return
        self._syncing_fixed_schedule_table = True
        try:
            for row, job in enumerate(jobs):
                self.fixed_schedule_table.item(row, 0).setText(str(row + 1))
                channel = self.fixed_schedule_table.item(row, 2)
                channel.setText(self._account_label(job.account_id))
                channel.setData(Qt.ItemDataRole.UserRole, job.account_id)
                self.fixed_schedule_table.item(row, 3).setText(
                    job.schedule_time.isoformat(timespec="minutes") if job.schedule_time else ""
                )
                self.fixed_schedule_table.item(row, 7).setText("scheduled")
        finally:
            self._syncing_fixed_schedule_table = False
        self._refresh_fixed_schedule_warnings()

    def _fixed_schedule_video_payloads(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for row in range(self.fixed_schedule_table.rowCount()):
            video_item = self.fixed_schedule_table.item(row, 1)
            channel_item = self.fixed_schedule_table.item(row, 2)
            if not video_item:
                continue
            video_path = str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text()).strip()
            rows.append(
                {
                    "video_path": video_path,
                    "account_id": str(channel_item.data(Qt.ItemDataRole.UserRole) or self.selected_account_id())
                    if channel_item
                    else self.selected_account_id(),
                    "title": self.fixed_schedule_table.item(row, 4).text()
                    if self.fixed_schedule_table.item(row, 4)
                    else _folder_display_title(video_path, sanitize=self.folder_sanitize_check.isChecked()),
                    "tags": self.fixed_schedule_table.item(row, 5).text()
                    if self.fixed_schedule_table.item(row, 5)
                    else "",
                    "thumbnail_path": self.fixed_schedule_table.item(row, 6).text()
                    if self.fixed_schedule_table.item(row, 6)
                    else "",
                    "description": self.description_input.toPlainText(),
                    "privacy": str(self.privacy.currentData() or "private"),
                }
            )
        return rows

    def _refresh_fixed_schedule_warnings(self) -> None:
        if self._syncing_fixed_schedule_table or not hasattr(self, "fixed_schedule_table"):
            return
        jobs: list[JobUpload] = []
        invalid_rows: set[int] = set()
        for row in range(self.fixed_schedule_table.rowCount()):
            try:
                jobs.append(self._job_upload_from_fixed_schedule_row(row, run_now=False, validate_past=False))
            except Exception:
                invalid_rows.add(row)
        zone_name = str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")
        warnings = schedule_warnings(jobs, now=datetime.now(ZoneInfo(zone_name)))
        duplicate_ids = {
            job_id for warning in warnings if warning.code == "duplicate_time" for job_id in warning.job_ids
        }
        past_ids = {job_id for warning in warnings if warning.code == "past_time" for job_id in warning.job_ids}
        by_id = {job.job_id: index for index, job in enumerate(jobs)}
        self._syncing_fixed_schedule_table = True
        try:
            for row in range(self.fixed_schedule_table.rowCount()):
                for col in range(self.fixed_schedule_table.columnCount()):
                    item = self.fixed_schedule_table.item(row, col)
                    if item:
                        item.setBackground(QColor())
                status = self.fixed_schedule_table.item(row, 7)
                if status:
                    status.setText("scheduled")
            for row in invalid_rows:
                self._mark_fixed_schedule_row(row, QColor("#7f1d1d"), "Lỗi giờ đăng")
            for job_id in duplicate_ids:
                row = by_id.get(job_id)
                if row is not None:
                    self._mark_fixed_schedule_row(row, QColor("#713f12"), "Canh bao trung gio")
            for job_id in past_ids:
                row = by_id.get(job_id)
                if row is not None:
                    self._mark_fixed_schedule_row(row, QColor("#7f1d1d"), "Giờ đã qua - chờ ĐĂng ngay")
        finally:
            self._syncing_fixed_schedule_table = False
        self._render_range_schedule_timeline()

    def _mark_fixed_schedule_row(self, row: int, color: QColor, status_text: str) -> None:
        for col in range(self.fixed_schedule_table.columnCount()):
            item = self.fixed_schedule_table.item(row, col)
            if item:
                item.setBackground(color)
        status = self.fixed_schedule_table.item(row, 7)
        if status:
            status.setText(status_text)

    def _choose_bulk_videos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Chọn nhiều video YouTube", "", VIDEO_FILTER)
        for path in files:
            if not path:
                continue
            exists = any(
                self.bulk_video_list.item(row).data(Qt.ItemDataRole.UserRole) == path
                for row in range(self.bulk_video_list.count())
            )
            if exists:
                continue
            item = QListWidgetItem(Path(path).name)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.bulk_video_list.addItem(item)

    def _remove_selected_bulk_videos(self) -> None:
        for item in list(self.bulk_video_list.selectedItems()):
            self.bulk_video_list.takeItem(self.bulk_video_list.row(item))

    def _bulk_video_paths(self) -> list[str]:
        return [
            str(self.bulk_video_list.item(row).data(Qt.ItemDataRole.UserRole) or "")
            for row in range(self.bulk_video_list.count())
        ]

    def _available_youtube_accounts(self) -> list[tuple[str, str]]:
        accounts: list[tuple[str, str]] = []
        query = self.channel_filter_input.text().strip().lower() if hasattr(self, "channel_filter_input") else ""
        for account in self.owner.cached_social_accounts("youtube"):
            status = (
                "\u2713 xác thực"
                if account.status == "connected" and bool(account.metadata.get("can_post", True))
                else "\u2717 chưa"
            )
            group = str(account.metadata.get("group_name") or account.metadata.get("label") or "")
            label = f"[{status}] {account.display_name or account.public_id or account.id}"
            if group:
                label = f"{label} | {group}"
            if account.is_default:
                label = f"{label} | mặc định"
            haystack = f"{label} {account.id} {account.public_id} {group}".lower()
            if query and query not in haystack:
                continue
            accounts.append((account.id, label))
        social_ids = {account_id for account_id, _label in accounts}
        for account_id in self.owner.cached_vault_accounts("youtube"):
            if account_id not in social_ids:
                payload = self.vault.load_account("youtube", account_id)
                status = "\u2713 xác thực" if (payload.get("access_token") or payload.get("refresh_token")) else "\u2717 chưa"
                label = f"[{status}] Manual: {account_id}"
                if query and query not in label.lower():
                    continue
                accounts.append((account_id, label))
        return accounts

    def _set_all_bulk_channels_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.bulk_channel_list.count()):
            self.bulk_channel_list.item(row).setCheckState(state)

    def _check_selected_bulk_channels(self) -> None:
        channels = self._selected_bulk_channels() or [
            str(self.bulk_channel_list.item(row).data(Qt.ItemDataRole.UserRole) or "")
            for row in range(self.bulk_channel_list.count())
        ]
        channels = [channel for channel in channels if channel]
        if not channels:
            self.append_log("Chưa có kênh YouTube đề kiềm tra.")
            return

        def _check() -> dict[str, Any]:
            results: dict[str, Any] = {}
            social_ids = {account.id for account in self.owner.account_manager.list_accounts("youtube")}
            for account_id in channels:
                try:
                    if account_id in social_ids:
                        results[account_id] = self.owner.account_manager.check_account("youtube", account_id)
                    else:
                        results[account_id] = uploader_for_platform(
                            "youtube", self.vault, account_id=account_id
                        ).getAccountInfo()
                except Exception as exc:
                    results[account_id] = {"ok": False, "message": str(exc)}
            return results

        self._run_account_worker(
            f"Đang kiềm tra quyền đăng của {len(channels)} kênh YouTube...",
            _check,
            self._on_bulk_channels_checked,
        )

    def _on_bulk_channels_checked(self, results: dict[str, Any]) -> None:
        for account_id, result in results.items():
            ok = bool(result.get("ok", False)) if isinstance(result, dict) else False
            message = str(result.get("message") or result) if isinstance(result, dict) else str(result)
            self.append_log(f"YouTube/{account_id}: {'OK' if ok else 'LỖI'} | {message}")
        self.refresh_accounts()
        self._refresh_bulk_channels()

    def _refresh_bulk_channels(self) -> None:
        if self.platform != "youtube" or not hasattr(self, "bulk_channel_list"):
            return
        checked = set(self._selected_bulk_channels())
        current_combo = str(self.bulk_channel_combo.currentData() or "")
        self.bulk_channel_list.clear()
        self.bulk_channel_combo.clear()
        for account_id, label in self._available_youtube_accounts():
            item = QListWidgetItem(label)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if account_id in checked else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, account_id)
            item.setToolTip(account_id)
            self.bulk_channel_list.addItem(item)
            self.bulk_channel_combo.addItem(label, account_id)
        index = self.bulk_channel_combo.findData(current_combo)
        if index >= 0:
            self.bulk_channel_combo.setCurrentIndex(index)

    def _selected_bulk_channels(self) -> list[str]:
        channels: list[str] = []
        for row in range(self.bulk_channel_list.count()):
            item = self.bulk_channel_list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                channels.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
        return [channel for channel in channels if channel]

    def _selected_folder_extensions(self) -> list[str]:
        if not hasattr(self, "folder_format_checks"):
            return list(DEFAULT_VIDEO_EXTENSIONS)
        values = [ext for ext, checkbox in self.folder_format_checks.items() if checkbox.isChecked()]
        return values or list(DEFAULT_VIDEO_EXTENSIONS)

    def _folder_active_job_status_by_path(self) -> dict[str, str]:
        return active_job_status_by_path(self.database.list_reup_jobs(platform=self._upload_platform(), limit=5000))

    def _account_label(self, account_id: str) -> str:
        for item_id, label in self._available_youtube_accounts():
            if item_id == account_id:
                return label
        return account_id

    def _add_mapping_rows(self) -> None:
        mode = self.current_youtube_upload_mode()
        if mode == "one_video_many_channels":
            videos = [self.video_path] if self.video_path else []
            channels = self._selected_bulk_channels()
        elif mode == "many_videos_many_channels":
            videos = self._bulk_video_paths()
            channels = self._selected_bulk_channels()
        else:
            return
        if not videos:
            self.append_log("Chưa chọn video đề tạo mapping.")
            return
        if not channels:
            self.append_log("Chưa chọn kênh đề tạo mapping.")
            return
        self._add_mapping_rows_for(videos, channels)

    def _add_mapping_rows_for(self, videos: list[str], channels: list[str], *, checked: bool = False) -> None:
        pairs = (
            self._distribution_pairs(videos, channels)
            if self.current_youtube_upload_mode() == "many_videos_many_channels"
            else [(videos[0], channel) for channel in channels]
        )
        self.mapping_table.setUpdatesEnabled(False)
        for video, channel in pairs:
            self._append_mapping_row(
                video_path=video,
                account_id=channel,
                title=self.title_input.text().strip()
                or _folder_display_title(video, sanitize=self.folder_sanitize_check.isChecked()),
                description=self.description_input.toPlainText(),
                tags=self.tags_input.text().strip(),
                thumbnail=self.thumbnail_input.text().strip(),
                schedule=self.schedule_time.text().strip(),
                privacy=str(self.privacy.currentData() or "private"),
                status="Chưa tạo job",
            )
            if checked:
                row = self.mapping_table.rowCount() - 1
                check = self.mapping_table.item(row, MAP_CHECK)
                if check:
                    check.setCheckState(Qt.CheckState.Checked)
        self.mapping_table.setUpdatesEnabled(True)
        self._refresh_mapping_filter_options()
        self._apply_mapping_filter()

    def _distribution_mode(self) -> str:
        button = self.distribution_group.checkedButton() if hasattr(self, "distribution_group") else None
        return str(button.property("distribution") or "all_channels") if button else "all_channels"

    def _distribution_pairs(self, videos: list[str], channels: list[str]) -> list[tuple[str, str]]:
        distribution = self._distribution_mode()
        pairs = distribution_pairs(
            distribution,
            videos,
            channels,
            label_for=self._account_label,
            rng=random,
        )
        if distribution == "folder_per_channel" and not pairs:
            self.append_log("Không tìm thấy video nằm trong thư mục riêng khớp với kênh.")
        return pairs

    def _append_mapping_row(
        self,
        *,
        video_path: str,
        account_id: str,
        title: str,
        description: str,
        tags: str,
        thumbnail: str,
        schedule: str,
        privacy: str,
        status: str,
    ) -> None:
        sorting_enabled = self.mapping_table.isSortingEnabled()
        self.mapping_table.setSortingEnabled(False)
        row = self.mapping_table.rowCount()
        self.mapping_table.insertRow(row)
        check = QTableWidgetItem("")
        check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        check.setCheckState(Qt.CheckState.Unchecked)
        check.setData(Qt.ItemDataRole.UserRole, privacy or "private")
        self.mapping_table.setItem(row, MAP_CHECK, check)
        values = [
            (Path(video_path).name, video_path),
            (self._account_label(account_id), account_id),
            ("YouTube", "youtube"),
            (title, ""),
            (description, ""),
            (tags, ""),
            (thumbnail, thumbnail),
            (privacy or "private", privacy or "private"),
            (schedule, ""),
            (status, ""),
            ("0%", ""),
            ("", ""),
            ("", ""),
        ]
        for col, (text, data) in enumerate(values, start=1):
            item = QTableWidgetItem(text)
            if data:
                item.setData(Qt.ItemDataRole.UserRole, data)
                item.setToolTip(data)
            self.mapping_table.setItem(row, col, item)
        self.mapping_table.setSortingEnabled(sorting_enabled)

    def _mapping_target_rows(self) -> list[int]:
        rows = {index.row() for index in self.mapping_table.selectedIndexes()}
        for row in range(self.mapping_table.rowCount()):
            item = self.mapping_table.item(row, MAP_CHECK)
            if item and item.checkState() == Qt.CheckState.Checked:
                rows.add(row)
        return sorted(rows)

    def _delete_selected_mapping_rows(self) -> None:
        for row in reversed(self._mapping_target_rows()):
            self.mapping_table.removeRow(row)
        self._refresh_mapping_filter_options()
        self._apply_mapping_filter()

    def _duplicate_selected_mapping_rows(self) -> None:
        rows = self._mapping_target_rows()
        for row in rows:
            self._append_mapping_row(
                video_path=str(
                    self.mapping_table.item(row, MAP_VIDEO).data(Qt.ItemDataRole.UserRole)
                    or self.mapping_table.item(row, MAP_VIDEO).text()
                ),
                account_id=str(
                    self.mapping_table.item(row, MAP_CHANNEL).data(Qt.ItemDataRole.UserRole)
                    or self.mapping_table.item(row, MAP_CHANNEL).text()
                ),
                title=self.mapping_table.item(row, MAP_TITLE).text(),
                description=self.mapping_table.item(row, MAP_DESCRIPTION).text(),
                tags=self.mapping_table.item(row, MAP_TAGS).text(),
                thumbnail=str(
                    self.mapping_table.item(row, MAP_THUMBNAIL).data(Qt.ItemDataRole.UserRole)
                    or self.mapping_table.item(row, MAP_THUMBNAIL).text()
                ),
                schedule=self.mapping_table.item(row, MAP_SCHEDULE).text(),
                privacy=str(self.mapping_table.item(row, MAP_PRIVACY).data(Qt.ItemDataRole.UserRole) or "private"),
                status="Chưa tạo job",
            )
        self._refresh_mapping_filter_options()
        self._apply_mapping_filter()

    def _apply_bulk_schedule(self) -> None:
        value = self.bulk_schedule_input.text().strip()
        for row in self._mapping_target_rows():
            self.mapping_table.item(row, MAP_SCHEDULE).setText(value)

    def _apply_bulk_channel(self) -> None:
        account_id = str(self.bulk_channel_combo.currentData() or "")
        if not account_id:
            return
        label = self.bulk_channel_combo.currentText()
        for row in self._mapping_target_rows():
            item = self.mapping_table.item(row, MAP_CHANNEL)
            item.setText(label)
            item.setData(Qt.ItemDataRole.UserRole, account_id)
            item.setToolTip(account_id)
        self._refresh_mapping_filter_options()
        self._apply_mapping_filter()

    def _mark_folder_paths_as_queued(self, paths: list[str]) -> None:
        targets = {str(path) for path in paths}
        for row in range(self.folder_video_table.rowCount()):
            item = self.folder_video_table.item(row, FOLDER_NAME)
            if not item:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if path not in targets:
                continue
            status_item = self.folder_video_table.item(row, FOLDER_STATUS)
            if status_item:
                status_item.setText("đang đăng")
            self._mark_folder_row(row, QColor("#14532d"))

    def _apply_bulk_privacy(self) -> None:
        privacy = str(self.bulk_privacy_combo.currentData() or "private")
        for row in self._mapping_target_rows():
            check = self.mapping_table.item(row, MAP_CHECK)
            check.setData(Qt.ItemDataRole.UserRole, privacy)
            self.mapping_table.item(row, MAP_PRIVACY).setText(privacy)
            self.mapping_table.item(row, MAP_PRIVACY).setData(Qt.ItemDataRole.UserRole, privacy)

    def _apply_metadata_to_all_mapping_rows(self) -> None:
        title = self.title_input.text().strip()
        description = self.description_input.toPlainText()
        tags = self.tags_input.text().strip()
        thumbnail = self.thumbnail_input.text().strip()
        privacy = str(self.privacy.currentData() or "private")
        for row in range(self.mapping_table.rowCount()):
            video_path = str(
                self.mapping_table.item(row, MAP_VIDEO).data(Qt.ItemDataRole.UserRole)
                or self.mapping_table.item(row, MAP_VIDEO).text()
            )
            self.mapping_table.item(row, MAP_TITLE).setText(title or Path(video_path).stem)
            self.mapping_table.item(row, MAP_DESCRIPTION).setText(description)
            self.mapping_table.item(row, MAP_TAGS).setText(tags)
            self.mapping_table.item(row, MAP_THUMBNAIL).setText(thumbnail)
            self.mapping_table.item(row, MAP_THUMBNAIL).setData(Qt.ItemDataRole.UserRole, thumbnail)
            self.mapping_table.item(row, MAP_PRIVACY).setText(privacy)
            self.mapping_table.item(row, MAP_PRIVACY).setData(Qt.ItemDataRole.UserRole, privacy)
            self.mapping_table.item(row, MAP_CHECK).setData(Qt.ItemDataRole.UserRole, privacy)
        self.append_log("Đã áp dụng metadata hiển tại cho tất cả dòng mapping.")

    def _create_metadata_variants(self) -> None:
        prefixes = ["Review", "Tong hop", "Ban moi", "Goc nhin", "Clip hay"]
        rows = self._mapping_target_rows() or list(range(self.mapping_table.rowCount()))
        for index, row in enumerate(rows):
            title_item = self.mapping_table.item(row, MAP_TITLE)
            channel_item = self.mapping_table.item(row, MAP_CHANNEL)
            if not title_item:
                continue
            base = title_item.text().strip() or "Video"
            channel_label = channel_item.text().split("|", 1)[0].strip() if channel_item else ""
            prefix = prefixes[index % len(prefixes)]
            if not base.lower().startswith(prefix.lower()):
                title_item.setText(f"{prefix}: {base}")
            tags_item = self.mapping_table.item(row, MAP_TAGS)
            if tags_item and channel_label:
                tags = normalize_tags(tags_item.text())
                safe_channel = "".join(ch for ch in channel_label if ch.isalnum())[:24]
                if safe_channel:
                    tags_item.setText(", ".join(list(dict.fromkeys([*tags, safe_channel]))))
        self.append_log(f"Đã tạo biến thề metadata cho {len(rows)} dòng.")

    def _refresh_mapping_filter_options(self) -> None:
        if not hasattr(self, "mapping_table"):
            return
        current_channel = (
            str(self.mapping_channel_filter.currentData() or "") if hasattr(self, "mapping_channel_filter") else ""
        )
        current_video = (
            str(self.mapping_video_filter.currentData() or "") if hasattr(self, "mapping_video_filter") else ""
        )
        current_date = str(self.mapping_date_filter.currentData() or "") if hasattr(self, "mapping_date_filter") else ""
        channels: dict[str, str] = {}
        videos: dict[str, str] = {}
        dates: list[str] = []
        for row in range(self.mapping_table.rowCount()):
            channel_item = self.mapping_table.item(row, MAP_CHANNEL)
            if channel_item:
                account_id = str(channel_item.data(Qt.ItemDataRole.UserRole) or channel_item.text()).strip()
                if account_id and account_id not in channels:
                    channels[account_id] = channel_item.text().strip() or account_id
            video_item = self.mapping_table.item(row, MAP_VIDEO)
            if video_item:
                video_path = str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text()).strip()
                if video_path and video_path not in videos:
                    videos[video_path] = video_item.text().strip() or Path(video_path).name
            schedule_item = self.mapping_table.item(row, MAP_SCHEDULE)
            if schedule_item:
                schedule_text = schedule_item.text().strip()
                if len(schedule_text) >= 10:
                    day = schedule_text[:10]
                    if day and day not in dates:
                        dates.append(day)
        if hasattr(self, "mapping_channel_filter"):
            self.mapping_channel_filter.blockSignals(True)
            self.mapping_channel_filter.clear()
            self.mapping_channel_filter.addItem("Tất cả kênh", "")
            for account_id, label in channels.items():
                self.mapping_channel_filter.addItem(label, account_id)
            index = self.mapping_channel_filter.findData(current_channel)
            self.mapping_channel_filter.setCurrentIndex(index if index >= 0 else 0)
            self.mapping_channel_filter.blockSignals(False)
        if hasattr(self, "mapping_video_filter"):
            self.mapping_video_filter.blockSignals(True)
            self.mapping_video_filter.clear()
            self.mapping_video_filter.addItem("Tất cả video", "")
            for video_path, label in videos.items():
                self.mapping_video_filter.addItem(label, video_path)
            index = self.mapping_video_filter.findData(current_video)
            self.mapping_video_filter.setCurrentIndex(index if index >= 0 else 0)
            self.mapping_video_filter.blockSignals(False)
        if hasattr(self, "mapping_date_filter"):
            self.mapping_date_filter.blockSignals(True)
            self.mapping_date_filter.clear()
            self.mapping_date_filter.addItem("Tất cả ngày", "")
            for day in sorted(dates):
                self.mapping_date_filter.addItem(day, day)
            index = self.mapping_date_filter.findData(current_date)
            self.mapping_date_filter.setCurrentIndex(index if index >= 0 else 0)
            self.mapping_date_filter.blockSignals(False)

    def _apply_mapping_filter(self) -> None:
        criteria = MappingFilterCriteria(
            search=self.mapping_search_input.text().strip().lower() if hasattr(self, "mapping_search_input") else "",
            status=str(self.mapping_status_filter.currentData() or "").lower() if hasattr(self, "mapping_status_filter") else "",
            channel=str(self.mapping_channel_filter.currentData() or "") if hasattr(self, "mapping_channel_filter") else "",
            video=str(self.mapping_video_filter.currentData() or "") if hasattr(self, "mapping_video_filter") else "",
            date=str(self.mapping_date_filter.currentData() or "") if hasattr(self, "mapping_date_filter") else "",
        )
        for row in range(self.mapping_table.rowCount()):
            texts = []
            for col in (MAP_VIDEO, MAP_CHANNEL, MAP_PLATFORM, MAP_TITLE, MAP_TAGS, MAP_SCHEDULE, MAP_STATUS, MAP_ERROR):
                item = self.mapping_table.item(row, col)
                texts.append(item.text() if item else "")
            status_item = self.mapping_table.item(row, MAP_STATUS)
            channel_item = self.mapping_table.item(row, MAP_CHANNEL)
            video_item = self.mapping_table.item(row, MAP_VIDEO)
            schedule_item = self.mapping_table.item(row, MAP_SCHEDULE)
            row_values = MappingRowValues(
                haystack=" ".join(texts).lower(),
                status_text=(status_item.text() if status_item else "").lower(),
                channel_value=str(
                    (channel_item.data(Qt.ItemDataRole.UserRole) if channel_item else "")
                    or (channel_item.text() if channel_item else "")
                ),
                video_value=str(
                    (video_item.data(Qt.ItemDataRole.UserRole) if video_item else "")
                    or (video_item.text() if video_item else "")
                ),
                schedule_text=schedule_item.text().strip() if schedule_item else "",
            )
            self.mapping_table.setRowHidden(row, not mapping_row_visible(criteria, row_values))

    def _export_mapping_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất mapping Reup YouTube", "reup_youtube_mapping.csv", "CSV (*.csv)"
        )
        if not path:
            return
        headers = list(MAPPING_CSV_HEADERS)
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            for row in range(self.mapping_table.rowCount()):
                writer.writerow(
                    [
                        self.mapping_table.item(row, MAP_VIDEO).data(Qt.ItemDataRole.UserRole)
                        or self.mapping_table.item(row, MAP_VIDEO).text(),
                        self.mapping_table.item(row, MAP_CHANNEL).data(Qt.ItemDataRole.UserRole)
                        or self.mapping_table.item(row, MAP_CHANNEL).text(),
                        self.mapping_table.item(row, MAP_PLATFORM).data(Qt.ItemDataRole.UserRole) or "youtube",
                        self.mapping_table.item(row, MAP_TITLE).text(),
                        self.mapping_table.item(row, MAP_DESCRIPTION).text(),
                        self.mapping_table.item(row, MAP_TAGS).text(),
                        self.mapping_table.item(row, MAP_THUMBNAIL).data(Qt.ItemDataRole.UserRole)
                        or self.mapping_table.item(row, MAP_THUMBNAIL).text(),
                        self.mapping_table.item(row, MAP_PRIVACY).data(Qt.ItemDataRole.UserRole)
                        or self.mapping_table.item(row, MAP_PRIVACY).text(),
                        self.mapping_table.item(row, MAP_SCHEDULE).text(),
                        self.mapping_table.item(row, MAP_STATUS).text(),
                        self.mapping_table.item(row, MAP_PROGRESS).text(),
                        self.mapping_table.item(row, MAP_ERROR).text(),
                        self.mapping_table.item(row, MAP_LINK).text(),
                    ]
                )
        self.append_log(f"Đã xuất CSV mapping: {path}")

    def _import_mapping_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import mapping Reup YouTube", "", "CSV (*.csv);;All files (*.*)")
        if not path:
            return
        count = 0
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                parsed = parse_mapping_csv_row(row)
                if parsed is None:
                    continue
                self._append_mapping_row(**parsed)
                count += 1
        self._refresh_mapping_filter_options()
        self._apply_mapping_filter()
        self.append_log(f"Đã import {count} dòng mapping từ CSV.")

    def _retry_failed_mapping_jobs(self) -> None:
        retried = 0
        for row in self._mapping_target_rows() or range(self.mapping_table.rowCount()):
            status = (
                self.mapping_table.item(row, MAP_STATUS).text().lower()
                if self.mapping_table.item(row, MAP_STATUS)
                else ""
            )
            error = (
                self.mapping_table.item(row, MAP_ERROR).text().lower()
                if self.mapping_table.item(row, MAP_ERROR)
                else ""
            )
            job_id = (
                str(self.mapping_table.item(row, MAP_STATUS).data(Qt.ItemDataRole.UserRole) or "")
                if self.mapping_table.item(row, MAP_STATUS)
                else ""
            )
            if "loi" not in status and "failed" not in status and not error:
                continue
            if job_id:
                self.owner.queue.retry_job(job_id)
                retried += 1
        if retried:
            self.owner.refresh_all()
        self.append_log(f"Đã retry {retried} job lỗi từ bảng mapping.")

    def _reupload_mapping_jobs(self) -> None:
        reset = 0
        for row in self._mapping_target_rows() or range(self.mapping_table.rowCount()):
            status_item = self.mapping_table.item(row, MAP_STATUS)
            if not status_item:
                continue
            job_id = str(status_item.data(Qt.ItemDataRole.UserRole) or "")
            if not job_id:
                continue
            self.owner.queue.retry_job(job_id)
            self.database.update_reup_job(
                job_id,
                remote_id="",
                remote_url="",
                publish_url="",
                file_action="",
            )
            status_item.setText("pending")
            progress_item = self.mapping_table.item(row, MAP_PROGRESS)
            error_item = self.mapping_table.item(row, MAP_ERROR)
            link_item = self.mapping_table.item(row, MAP_LINK)
            if progress_item:
                progress_item.setText("0%")
            if error_item:
                error_item.setText("")
            if link_item:
                link_item.setText("")
                link_item.setToolTip("")
            reset += 1
        if reset:
            self.owner.refresh_all()
        self.append_log(f"Đã đưa {reset} job mapping về pending đề re-upload.")

    def _build_input_panel(self) -> None:
        section = ReupVideoInputSection()
        self.video_section = section
        self.video_label = section.video_label
        self.choose_video_button = section.choose_video_button
        self.use_current_button = section.use_current_button
        self.use_review_button = section.use_review_button
        self.choose_video_button.clicked.connect(self.choose_video)
        self.use_current_button.clicked.connect(self.use_current_video)
        self.use_review_button.clicked.connect(self.use_latest_review_output)
        self.left_column.addWidget(section)

    def _build_preview_panel(self) -> None:
        section = ReupPreviewSection()
        self.preview_section = section
        self.preview = section.preview
        self.left_column.addWidget(section, 1)

    def _build_metadata_panel(self) -> None:
        section = ReupMetadataSection()
        self.metadata_section = section
        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("Tiêu đượ video")
        self.description_input = QPlainTextEdit()
        self.description_input.setMinimumHeight(92)
        self.description_input.setPlaceholderText("Mô tả")
        self.tags_input = QLineEdit()
        self.tags_input.setPlaceholderText("tag1, tag2, tag3")
        self.thumbnail_input = QLineEdit()
        self.thumbnail_input.setReadOnly(True)
        self.account = QComboBox()
        self.account.setEditable(True)
        self.account.currentIndexChanged.connect(lambda _index: self._on_account_selection_changed())
        self.privacy = QComboBox()
        self.privacy.addItem("Private", "private")
        self.privacy.addItem("Public", "public")
        self.privacy.addItem("Unlisted", "unlisted")
        self.schedule_time = QLineEdit()
        self.schedule_time.setPlaceholderText("YYYY-MM-DDTHH:MM:SS+07:00 hoặc đề trống")
        self.rights_confirmed = QCheckBox(
            "Tôi xác nhận video này thuức quyền sở hữu của tôi hoặc tôi có quyền đăng lại"
        )

        thumb_row = QHBoxLayout()
        thumb_widget = QWidget()
        thumb_widget.setLayout(thumb_row)
        thumb_row.setContentsMargins(0, 0, 0, 0)
        thumb_row.addWidget(self.thumbnail_input, 1)
        self.choose_thumbnail_button = QPushButton("Chọn thumbnail")
        self.choose_thumbnail_button.clicked.connect(self.choose_thumbnail)
        thumb_row.addWidget(self.choose_thumbnail_button)

        account_row = QHBoxLayout()
        account_widget = QWidget()
        account_widget.setLayout(account_row)
        account_row.setContentsMargins(0, 0, 0, 0)
        account_row.setSpacing(8)
        account_row.addWidget(self.account, 1)
        self.add_connected_account_button = QPushButton("Thêm tài khoản")
        self.check_connected_account_button = QPushButton("Kiểm tra")
        self.add_connected_account_button.clicked.connect(self.open_account_manager)
        self.check_connected_account_button.clicked.connect(self.check_connected_account)
        account_row.addWidget(self.add_connected_account_button)
        account_row.addWidget(self.check_connected_account_button)

        section.form.addRow("Tiêu đượ", self.title_input)
        section.form.addRow("Mô tả", self.description_input)
        section.form.addRow("Hashtag/tags", self.tags_input)
        section.form.addRow("Thumbnail", thumb_widget)
        section.form.addRow("Tài khoản đăng", account_widget)
        section.form.addRow("Quyền hiền thị", self.privacy)
        section.form.addRow("Hẹn giờ đăng", self.schedule_time)
        section.form.addRow("", self.rights_confirmed)
        self.account_info_label = QLabel("Thông tin tài khoản: chưa kiềm tra")
        self.account_info_label.setObjectName("fieldHint")
        self.account_info_label.setWordWrap(True)
        section.layout.addWidget(self.account_info_label)
        self.right_column.addWidget(section)

        _frame, layout = self.config_panel(ReupConfigTabs.METADATA, "Metadata")
        form = QFormLayout()
        self.default_tags = QLineEdit()
        self.default_tags.setPlaceholderText("tag mặc định, cách nhau bằng dấu phẩy")
        form.addRow("Tags mặc định", self.default_tags)

        self.youtube_category = QLineEdit("22")
        self.youtube_made_for_kids = QCheckBox("Nứi dung dành cho trẻ em")
        self.tiktok_mode = QComboBox()
        self.tiktok_mode.addItem("Content Posting API chính thức", "content_posting_api")
        self.tiktok_mode.addItem("Local automation/cookie", "local_automation")
        self.tiktok_privacy = QComboBox()
        for label, value in [
            ("SELF_ONLY", "SELF_ONLY"),
            ("PUBLIC_TO_EVERYONE", "PUBLIC_TO_EVERYONE"),
            ("MUTUAL_FOLLOW_FRIENDS", "MUTUAL_FOLLOW_FRIENDS"),
            ("FOLLOWER_OF_CREATOR", "FOLLOWER_OF_CREATOR"),
        ]:
            self.tiktok_privacy.addItem(label, value)
        self.tiktok_disable_comment = QCheckBox("Tắt comment nếu API cho phép")
        self.tiktok_disable_duet = QCheckBox("Tắt duet nếu API cho phép")
        self.tiktok_disable_stitch = QCheckBox("Tắt stitch nếu API cho phép")
        self.facebook_publish_mode = QComboBox()
        self.facebook_publish_mode.addItem("Publish ngay", "public")
        self.facebook_publish_mode.addItem("Schedule/Private staging", "private")

        if self.platform == "youtube":
            form.addRow("YouTube categoryId", self.youtube_category)
            form.addRow("", self.youtube_made_for_kids)
        elif self.platform == "tiktok":
            form.addRow("Chế đứ TikTok", self.tiktok_mode)
            form.addRow("TikTok privacy", self.tiktok_privacy)
            form.addRow("", self.tiktok_disable_comment)
            form.addRow("", self.tiktok_disable_duet)
            form.addRow("", self.tiktok_disable_stitch)
        elif self.platform == "facebook-reels":
            form.addRow("Publish mode", self.facebook_publish_mode)
        layout.addLayout(form)

    def _build_ai_metadata_panel(self) -> None:
        section = ReupPanel("AI Metadata")
        form = QFormLayout()
        self.ai_content_type = QComboBox()
        for value in ("Review phim", "Recap", "Tin tức", "Shorts", "Giáo dục", "Giải trí", "Tùy chỉnh"):
            self.ai_content_type.addItem(value)
        self.ai_language = QComboBox()
        for value in ("Tiếng Viểt", "Tiếng Anh", "Song ngữ"):
            self.ai_language.addItem(value)
        self.ai_style = QComboBox()
        for value in ("Giật tò mò", "Tự nhiên", "SEO", "Viral Shorts", "Nghiêm túc", "Hài hước"):
            self.ai_style.addItem(value)
        self.ai_extra_prompt = QPlainTextEdit()
        self.ai_extra_prompt.setMinimumHeight(70)
        self.ai_extra_prompt.setPlaceholderText("Prompt bổ sung cho AI metadata")
        form.addRow("Loại nứi dung", self.ai_content_type)
        form.addRow("Ngôn ngữ", self.ai_language)
        form.addRow("Phong cách", self.ai_style)
        form.addRow("Prompt bổ sung", self.ai_extra_prompt)
        section.layout.addLayout(form)
        action_row = QHBoxLayout()
        self.ai_generate_button = QPushButton("AI tạo metadata")
        self.ai_generate_bulk_button = QPushButton("AI tạo hàng loạt")
        self.ai_apply_button = QPushButton("Áp dụng vào job này")
        self.ai_variant_channels_button = QPushButton("Tạo biến thề cho từng kênh")
        self.ai_generate_button.clicked.connect(self.generate_ai_metadata)
        self.ai_generate_bulk_button.clicked.connect(self.generate_ai_metadata_for_mapping)
        self.ai_apply_button.clicked.connect(self.apply_ai_metadata_to_current_job)
        self.ai_variant_channels_button.clicked.connect(self.apply_ai_metadata_channel_variants)
        for button in (
            self.ai_generate_button,
            self.ai_generate_bulk_button,
            self.ai_apply_button,
            self.ai_variant_channels_button,
        ):
            action_row.addWidget(button)
        action_row.addStretch(1)
        section.layout.addLayout(action_row)
        self.ai_titles = QListWidget()
        self.ai_titles.setMinimumHeight(96)
        self.ai_description = QPlainTextEdit()
        self.ai_description.setReadOnly(True)
        self.ai_description.setMinimumHeight(80)
        self.ai_hooks = QPlainTextEdit()
        self.ai_hooks.setReadOnly(True)
        self.ai_hooks.setMinimumHeight(60)
        self.ai_captions = QPlainTextEdit()
        self.ai_captions.setReadOnly(True)
        self.ai_captions.setMinimumHeight(60)
        section.layout.addWidget(QLabel("5 tiêu đượ gợi ý"))
        section.layout.addWidget(self.ai_titles)
        section.layout.addWidget(QLabel("Mô tả"))
        section.layout.addWidget(self.ai_description)
        section.layout.addWidget(QLabel("Hook / Caption"))
        section.layout.addWidget(self.ai_hooks)
        section.layout.addWidget(self.ai_captions)
        self.right_column.addWidget(section)

        _frame, layout = self.config_panel("AI Metadata", "AI Metadata")
        config_form = QFormLayout()
        self.ai_api_base_url = QLineEdit(
            self.owner.config.reup_metadata_base_url or self.owner.config.openai_compatible_base_url
        )
        self.ai_api_key = QLineEdit(
            self.owner.config.secrets.reup_metadata_api_key or self.owner.config.secrets.openai_compatible_api_key
        )
        self.ai_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_api_model = QLineEdit(
            self.owner.config.reup_metadata_model or self.owner.config.openai_compatible_model
        )
        self.ai_api_temperature = QLineEdit(str(self.owner.config.reup_metadata_temperature))
        self.ai_api_max_tokens = QLineEdit(str(self.owner.config.reup_metadata_max_tokens))
        self.ai_blacklist = QLineEdit(self.owner.config.reup_metadata_blacklist)
        config_form.addRow("Base URL", self.ai_api_base_url)
        config_form.addRow("API key", self.ai_api_key)
        config_form.addRow("Model", self.ai_api_model)
        config_form.addRow("Temperature", self.ai_api_temperature)
        config_form.addRow("Max tokens", self.ai_api_max_tokens)
        config_form.addRow("Blacklist", self.ai_blacklist)
        layout.addLayout(config_form)

    def _build_thumbnail_tools_panel(self) -> None:
        section = ReupPanel("Thumbnail thông minh")
        helper = QLabel(
            "Có thề chọn thủ công, lấy frame từ video hoặc tạo text overlay local. "
            "Nếu chưa cấu hình API ảnh thì hể thống vẫn hoạt đứng bằng thumbnail local."
        )
        helper.setObjectName("fieldHint")
        helper.setWordWrap(True)
        section.layout.addWidget(helper)
        self.thumbnail_tabs = QTabWidget()
        section.layout.addWidget(self.thumbnail_tabs)

        manual_tab = QWidget()
        manual_layout = QVBoxLayout(manual_tab)
        manual_actions = QHBoxLayout()
        self.manual_thumbnail_button = QPushButton("Chọn ảnh JPG/PNG")
        self.manual_thumbnail_button.clicked.connect(self.choose_thumbnail)
        manual_actions.addWidget(self.manual_thumbnail_button)
        manual_actions.addStretch(1)
        manual_layout.addLayout(manual_actions)
        self.thumbnail_preview_label = QLabel("Chưa có thumbnail")
        self.thumbnail_preview_label.setMinimumHeight(180)
        self.thumbnail_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail_preview_label.setObjectName("panel")
        self.thumbnail_preview_label.setWordWrap(True)
        manual_layout.addWidget(self.thumbnail_preview_label)
        self.thumbnail_tabs.addTab(manual_tab, "Chọn thủ công")

        frame_tab = QWidget()
        frame_layout = QVBoxLayout(frame_tab)
        self.thumbnail_frame_slider = QSlider(Qt.Orientation.Horizontal)
        self.thumbnail_frame_slider.setRange(0, 100)
        self.thumbnail_frame_slider.setValue(50)
        self.thumbnail_frame_slider.valueChanged.connect(self._on_thumbnail_frame_ratio_changed)
        self.thumbnail_frame_ratio_label = QLabel("Vị trí frame: 50%")
        frame_layout.addWidget(self.thumbnail_frame_ratio_label)
        frame_layout.addWidget(self.thumbnail_frame_slider)
        frame_actions = QHBoxLayout()
        self.extract_thumbnail_frame_button = QPushButton("Chụp frame tại về‹ trí này")
        self.extract_thumbnail_suggestions_button = QPushButton("Tự lấy 5 frame")
        self.extract_thumbnail_frame_button.clicked.connect(self.capture_thumbnail_from_video)
        self.extract_thumbnail_suggestions_button.clicked.connect(self.capture_thumbnail_candidates)
        frame_actions.addWidget(self.extract_thumbnail_frame_button)
        frame_actions.addWidget(self.extract_thumbnail_suggestions_button)
        frame_actions.addStretch(1)
        frame_layout.addLayout(frame_actions)
        self.thumbnail_candidate_list = QListWidget()
        self.thumbnail_candidate_list.setMinimumHeight(96)
        self.thumbnail_candidate_list.itemDoubleClicked.connect(lambda item: self._use_thumbnail_candidate(item))
        frame_layout.addWidget(self.thumbnail_candidate_list)
        self.frame_preview_label = QLabel("Preview frame sẽ hiển ở đây")
        self.frame_preview_label.setMinimumHeight(180)
        self.frame_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.frame_preview_label.setObjectName("panel")
        self.frame_preview_label.setWordWrap(True)
        frame_layout.addWidget(self.frame_preview_label)
        self.thumbnail_tabs.addTab(frame_tab, "Lấy frame")

        overlay_tab = QWidget()
        overlay_layout = QVBoxLayout(overlay_tab)
        overlay_form = QGridLayout()
        self.overlay_title_input = QLineEdit()
        self.overlay_subtitle_input = QLineEdit()
        self.overlay_font_size = QSpinBox()
        self.overlay_font_size.setRange(16, 96)
        self.overlay_font_size.setValue(30)
        self.overlay_sub_font_size = QSpinBox()
        self.overlay_sub_font_size.setRange(12, 72)
        self.overlay_sub_font_size.setValue(18)
        self.overlay_text_color = QComboBox()
        self.overlay_text_color.addItems(["#ffffff", "#fef3c7", "#fde68a", "#e5e7eb", "#fca5a5"])
        self.overlay_stroke_color = QComboBox()
        self.overlay_stroke_color.addItems(["#000000", "#111827", "#7f1d1d", "#1f2937"])
        self.overlay_stroke_width = QSpinBox()
        self.overlay_stroke_width.setRange(0, 12)
        self.overlay_stroke_width.setValue(3)
        self.overlay_anchor = QComboBox()
        for label, value in (
            ("Trên trái", "top_left"),
            ("Trên giữa", "top_center"),
            ("Trên phải", "top_right"),
            ("Giữa trái", "middle_left"),
            ("Chính giữa", "middle_center"),
            ("Giữa phải", "middle_right"),
            ("Dưới trái", "bottom_left"),
            ("Dưới giữa", "bottom_center"),
            ("Dưới phải", "bottom_right"),
        ):
            self.overlay_anchor.addItem(label, value)
        self.overlay_template = QComboBox()
        for label, value in (
            ("Review", "review"),
            ("Recap", "recap"),
            ("Shorts", "shorts"),
            ("Drama", "drama"),
            ("Tin tức", "news"),
            ("Tối giản", "minimal"),
        ):
            self.overlay_template.addItem(label, value)
        overlay_form.addWidget(QLabel("Text chính"), 0, 0)
        overlay_form.addWidget(self.overlay_title_input, 0, 1)
        overlay_form.addWidget(QLabel("Text phụ"), 1, 0)
        overlay_form.addWidget(self.overlay_subtitle_input, 1, 1)
        overlay_form.addWidget(QLabel("Font"), 2, 0)
        overlay_form.addWidget(self.overlay_font_size, 2, 1)
        overlay_form.addWidget(QLabel("Font phụ"), 3, 0)
        overlay_form.addWidget(self.overlay_sub_font_size, 3, 1)
        overlay_form.addWidget(QLabel("Màu chữ"), 4, 0)
        overlay_form.addWidget(self.overlay_text_color, 4, 1)
        overlay_form.addWidget(QLabel("Viền chữ"), 5, 0)
        overlay_form.addWidget(self.overlay_stroke_color, 5, 1)
        overlay_form.addWidget(QLabel("Stroke"), 6, 0)
        overlay_form.addWidget(self.overlay_stroke_width, 6, 1)
        overlay_form.addWidget(QLabel("Vị trí"), 7, 0)
        overlay_form.addWidget(self.overlay_anchor, 7, 1)
        overlay_form.addWidget(QLabel("Template"), 8, 0)
        overlay_form.addWidget(self.overlay_template, 8, 1)
        overlay_layout.addLayout(overlay_form)
        overlay_actions = QHBoxLayout()
        self.overlay_thumbnail_button = QPushButton("Tạo thumbnail overlay")
        self.overlay_variant_mapping_button = QPushButton("Tạo biến thề theo kênh")
        self.overlay_thumbnail_button.clicked.connect(self.create_thumbnail_overlay)
        self.overlay_variant_mapping_button.clicked.connect(self.create_thumbnail_overlay_variants_for_mapping)
        overlay_actions.addWidget(self.overlay_thumbnail_button)
        overlay_actions.addWidget(self.overlay_variant_mapping_button)
        overlay_actions.addStretch(1)
        overlay_layout.addLayout(overlay_actions)
        self.overlay_preview_label = QLabel("Preview overlay")
        self.overlay_preview_label.setMinimumHeight(200)
        self.overlay_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay_preview_label.setObjectName("panel")
        self.overlay_preview_label.setWordWrap(True)
        overlay_layout.addWidget(self.overlay_preview_label)
        for widget in (
            self.overlay_title_input,
            self.overlay_subtitle_input,
            self.overlay_font_size,
            self.overlay_sub_font_size,
            self.overlay_text_color,
            self.overlay_stroke_color,
            self.overlay_stroke_width,
            self.overlay_anchor,
            self.overlay_template,
        ):
            if hasattr(widget, "textChanged"):
                widget.textChanged.connect(self._refresh_overlay_preview)
            if hasattr(widget, "valueChanged"):
                widget.valueChanged.connect(lambda _value: self._refresh_overlay_preview())
            if hasattr(widget, "currentIndexChanged"):
                widget.currentIndexChanged.connect(lambda _index: self._refresh_overlay_preview())
        self.overlay_template.currentIndexChanged.connect(self._apply_overlay_template)
        self.thumbnail_tabs.addTab(overlay_tab, "Frame + Text overlay")

        ai_tab = QWidget()
        ai_layout = QVBoxLayout(ai_tab)
        ai_actions = QHBoxLayout()
        self.thumbnail_ai_button = QPushButton("AI gợi ý thumbnail")
        self.thumbnail_ai_button.clicked.connect(self.generate_ai_thumbnail_suggestions)
        ai_actions.addWidget(self.thumbnail_ai_button)
        ai_actions.addStretch(1)
        ai_layout.addLayout(ai_actions)
        self.thumbnail_ai_text = QLineEdit()
        self.thumbnail_ai_text.setPlaceholderText("Text thumbnail ngắn gọn (<= 6 từ)")
        self.thumbnail_ai_color = QLineEdit()
        self.thumbnail_ai_color.setPlaceholderText("Màu sắc cảm xúc")
        self.thumbnail_ai_layout = QLineEdit()
        self.thumbnail_ai_layout.setPlaceholderText("Gợi ý bố cục")
        self.thumbnail_ai_prompt = QPlainTextEdit()
        self.thumbnail_ai_prompt.setMinimumHeight(90)
        self.thumbnail_ai_prompt.setPlaceholderText("Prompt ảnh / gợi ý thumbnail từ AI")
        self.thumbnail_ai_apply_text_button = QPushButton("Áp dụng text vào overlay")
        self.thumbnail_ai_apply_text_button.clicked.connect(self.apply_ai_thumbnail_suggestion_to_overlay)
        ai_layout.addWidget(self.thumbnail_ai_text)
        ai_layout.addWidget(self.thumbnail_ai_color)
        ai_layout.addWidget(self.thumbnail_ai_layout)
        ai_layout.addWidget(self.thumbnail_ai_prompt)
        ai_layout.addWidget(self.thumbnail_ai_apply_text_button)
        self.thumbnail_tabs.addTab(ai_tab, "AI gợi ý")

        self.thumbnail_hint_label = QLabel("Thumbnail hiển tại dùng đường dẫn trong ô Thumbnail của job.")
        self.thumbnail_hint_label.setObjectName("fieldHint")
        self.thumbnail_hint_label.setWordWrap(True)
        section.layout.addWidget(self.thumbnail_hint_label)
        self.left_column.addWidget(section)
        self.thumbnail_frame_preview_timer = QTimer(self)
        self.thumbnail_frame_preview_timer.setSingleShot(True)
        self.thumbnail_frame_preview_timer.setInterval(220)
        self.thumbnail_frame_preview_timer.timeout.connect(self._refresh_current_frame_preview)
        self.title_input.textChanged.connect(self._refresh_overlay_preview)
        self.description_input.textChanged.connect(self._refresh_overlay_preview)
        self._apply_overlay_template()
        self._refresh_thumbnail_preview("")

    def _build_file_post_action_config(self) -> None:
        section = ReupPanel("Xử lý file sau đăng")
        helper = QLabel("Chỉ áp dụng cho file local. Không xóa video đã đăng trên nền tảng.")
        helper.setObjectName("fieldHint")
        helper.setWordWrap(True)
        section.layout.addWidget(helper)
        form = QFormLayout()
        self.post_upload_action = QComboBox()
        self.post_upload_action.addItem("Không làm gì", "none")
        self.post_upload_action.addItem("Chuyền vào thư mục Done", "move_done")
        self.post_upload_action.addItem("Chuyền vào thùng rác hể thống", "trash")
        self.post_upload_action.addItem("Xóa vĩnh viễn", "delete")
        self.post_upload_action.addItem("Chuyền sang thư mục tùy chọn", "move_custom")
        self.post_upload_action.currentIndexChanged.connect(self._update_file_post_action_state)
        self.post_upload_custom_dir = QLineEdit()
        self.post_upload_custom_dir.setPlaceholderText("Thư mục đích")
        form.addRow("Hành đứng", self.post_upload_action)
        form.addRow(
            "Thư mục tùy chọn", self._path_row(self.post_upload_custom_dir, self._choose_post_upload_custom_dir)
        )
        section.layout.addLayout(form)
        self.post_upload_wait_all = QCheckBox("Chờ TẤT CẢ kênh/job của video xong mới xử lý")
        self.post_upload_write_log = QCheckBox("Tạo file .upload.txt cạnh video")
        self.post_upload_require_confirm = QCheckBox("Bắt buức xác nhận trước khi xóa vĩnh viễn")
        self.post_upload_delete_confirmed = QCheckBox("Tôi xác nhận xóa vĩnh viễn file local")
        for widget in (
            self.post_upload_wait_all,
            self.post_upload_write_log,
            self.post_upload_require_confirm,
            self.post_upload_delete_confirmed,
        ):
            section.layout.addWidget(widget)
        self.left_column.addWidget(section)
        self._update_file_post_action_state()

    def _update_file_post_action_state(self) -> None:
        action = str(self.post_upload_action.currentData() or "none")
        is_custom = action == "move_custom"
        is_delete = action == "delete"
        self.post_upload_custom_dir.setEnabled(is_custom)
        self.post_upload_wait_all.setEnabled(action != "none")
        self.post_upload_write_log.setEnabled(action != "none")
        self.post_upload_require_confirm.setEnabled(is_delete)
        self.post_upload_delete_confirmed.setEnabled(is_delete)
        if not is_delete:
            self.post_upload_require_confirm.setChecked(False)
            self.post_upload_delete_confirmed.setChecked(False)
        if not is_custom:
            self.post_upload_custom_dir.clear()

    def _choose_post_upload_custom_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục đích sau khi đăng")
        if path:
            self.post_upload_custom_dir.setText(path)

    def _sync_ai_metadata_config(self) -> AIMetadataService:
        config = self.owner.config
        config.reup_metadata_base_url = self.ai_api_base_url.text().strip() or config.openai_compatible_base_url
        config.reup_metadata_model = self.ai_api_model.text().strip() or config.openai_compatible_model
        config.reup_metadata_blacklist = self.ai_blacklist.text().strip()
        try:
            config.reup_metadata_temperature = float(self.ai_api_temperature.text().strip() or 0.4)
        except ValueError:
            config.reup_metadata_temperature = 0.4
            self.ai_api_temperature.setText("0.4")
        try:
            config.reup_metadata_max_tokens = max(128, int(self.ai_api_max_tokens.text().strip() or 1200))
        except ValueError:
            config.reup_metadata_max_tokens = 1200
            self.ai_api_max_tokens.setText("1200")
        config.secrets.reup_metadata_api_key = self.ai_api_key.text().strip()
        config.save()
        self.save_config_requested.emit()
        return AIMetadataService(config)

    def _set_ai_buttons_enabled(self, enabled: bool) -> None:
        for widget in (
            self.ai_generate_button,
            self.ai_generate_bulk_button,
            self.ai_apply_button,
            self.ai_variant_channels_button,
        ):
            widget.setEnabled(enabled)

    def _current_video_for_ai(self) -> str:
        if self.video_path:
            return self.video_path
        if (
            hasattr(self, "fixed_schedule_table")
            and self.current_youtube_upload_mode() == "many_videos_one_channel"
            and self.fixed_schedule_table.rowCount() > 0
        ):
            item = self.fixed_schedule_table.item(0, 1)
            if item:
                return str(item.data(Qt.ItemDataRole.UserRole) or item.text())
        if hasattr(self, "mapping_table") and self.mapping_table.rowCount() > 0:
            rows = self._mapping_target_rows()
            item = self.mapping_table.item(rows[0] if rows else 0, MAP_VIDEO)
            if item:
                return str(item.data(Qt.ItemDataRole.UserRole) or item.text())
        videos = self._bulk_video_paths() if hasattr(self, "bulk_video_list") else []
        return videos[0] if videos else ""

    def _display_ai_metadata_result(self, result: AIMetadataResult) -> None:
        self._ai_metadata_result = result
        self.ai_titles.clear()
        for title in result.titles:
            self.ai_titles.addItem(title)
        if self.ai_titles.count() > 0:
            self.ai_titles.setCurrentRow(0)
        self.ai_description.setPlainText(result.description)
        self.ai_hooks.setPlainText("\n".join(result.hooks))
        self.ai_captions.setPlainText("\n".join(result.captions))

    def _selected_ai_title(self) -> str:
        item = self.ai_titles.currentItem()
        if item and item.text().strip():
            return item.text().strip()
        if self.ai_titles.count() > 0:
            return self.ai_titles.item(0).text().strip()
        return ""

    def generate_ai_metadata(self) -> None:
        video_path = self._current_video_for_ai()
        if not video_path:
            self.append_log("Chưa có video đề AI tạo metadata.")
            return
        service = self._sync_ai_metadata_config()
        if not service.is_configured():
            self.append_log("Chưa cấu hình AI Metadata API.")
            return
        self.append_log(f"AI metadata: đang tạo metadata cho {Path(video_path).name}...")
        self._set_ai_buttons_enabled(False)

        def _task() -> AIMetadataResult:
            return service.generate_metadata(
                platform=self._upload_platform(),
                video_path=video_path,
                content_type=self.ai_content_type.currentText(),
                language=self.ai_language.currentText(),
                style=self.ai_style.currentText(),
                extra_prompt=self.ai_extra_prompt.toPlainText().strip(),
            )

        worker = FunctionWorker(_task)

        def _finished(result: object) -> None:
            self._set_ai_buttons_enabled(True)
            if not isinstance(result, AIMetadataResult):
                self.append_log("AI metadata trả về dữ liểu không hợp lể.")
                return
            self._display_ai_metadata_result(result)
            self.append_log(f"AI metadata: đã tạo {len(result.titles)} tiêu đượ gợi ý.")

        def _error(message: str, trace: str) -> None:
            del trace
            self._set_ai_buttons_enabled(True)
            self.append_log(f"AI metadata loi: {message}")

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self.owner.thread_pool.start(worker)

    def generate_ai_metadata_for_mapping(self) -> None:
        service = self._sync_ai_metadata_config()
        if not service.is_configured():
            self.append_log("Chưa cấu hình AI Metadata API.")
            return
        tasks: list[tuple[str, int, str]] = []
        mode = self.current_youtube_upload_mode()
        if (
            hasattr(self, "fixed_schedule_table")
            and mode == "many_videos_one_channel"
            and self.fixed_schedule_table.rowCount() > 0
        ):
            for row in range(self.fixed_schedule_table.rowCount()):
                item = self.fixed_schedule_table.item(row, 1)
                if item:
                    tasks.append(("fixed", row, str(item.data(Qt.ItemDataRole.UserRole) or item.text())))
        elif hasattr(self, "mapping_table") and self.mapping_table.rowCount() > 0:
            for row in self._mapping_target_rows() or list(range(self.mapping_table.rowCount())):
                item = self.mapping_table.item(row, MAP_VIDEO)
                if item:
                    tasks.append(("mapping", row, str(item.data(Qt.ItemDataRole.UserRole) or item.text())))
        if not tasks:
            self.append_log("Chưa có dòng video/job đề AI tạo metadata hàng loạt.")
            return
        self.append_log(f"AI metadata: đang tạo hàng loạt cho {len(tasks)} dòng...")
        self._set_ai_buttons_enabled(False)

        def _task() -> list[tuple[str, int, AIMetadataResult]]:
            results: list[tuple[str, int, AIMetadataResult]] = []
            for scope, row, video_path in tasks:
                results.append(
                    (
                        scope,
                        row,
                        service.generate_metadata(
                            platform=self._upload_platform(),
                            video_path=video_path,
                            content_type=self.ai_content_type.currentText(),
                            language=self.ai_language.currentText(),
                            style=self.ai_style.currentText(),
                            extra_prompt=self.ai_extra_prompt.toPlainText().strip(),
                        ),
                    )
                )
            return results

        worker = FunctionWorker(_task)

        def _finished(result: object) -> None:
            self._set_ai_buttons_enabled(True)
            if not isinstance(result, list):
                self.append_log("AI metadata hàng loạt trả về dữ liểu không hợp lể.")
                return
            first_result: AIMetadataResult | None = None
            applied = 0
            for scope, row, payload in result:
                if not isinstance(payload, AIMetadataResult):
                    continue
                first_result = first_result or payload
                if scope == "fixed" and row < self.fixed_schedule_table.rowCount():
                    self.fixed_schedule_table.item(row, 4).setText(payload.titles[0])
                    self.fixed_schedule_table.item(row, 5).setText(", ".join(payload.hashtags))
                    self.fixed_schedule_table.item(row, 7).setText("AI metadata")
                    applied += 1
                elif scope == "mapping" and row < self.mapping_table.rowCount():
                    self.mapping_table.item(row, MAP_TITLE).setText(payload.titles[0])
                    self.mapping_table.item(row, MAP_DESCRIPTION).setText(payload.description)
                    self.mapping_table.item(row, MAP_TAGS).setText(", ".join(payload.hashtags))
                    self.mapping_table.item(row, MAP_STATUS).setText("AI metadata")
                    applied += 1
            if first_result is not None:
                self._display_ai_metadata_result(first_result)
            self.append_log(f"AI metadata: đã cập nhật {applied} dòng.")

        def _error(message: str, trace: str) -> None:
            del trace
            self._set_ai_buttons_enabled(True)
            self.append_log(f"AI metadata hang loat loi: {message}")

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self.owner.thread_pool.start(worker)

    def apply_ai_metadata_to_current_job(self) -> None:
        if self._ai_metadata_result is None:
            self.append_log("Chưa có kết quả AI metadata đề áp dụng.")
            return
        title = self._selected_ai_title() or self.title_input.text().strip()
        self.title_input.setText(title)
        self.description_input.setPlainText(self._ai_metadata_result.description)
        self.tags_input.setText(", ".join(self._ai_metadata_result.hashtags))
        if hasattr(self, "fixed_schedule_table") and self.current_youtube_upload_mode() == "many_videos_one_channel":
            for row in range(self.fixed_schedule_table.rowCount()):
                self.fixed_schedule_table.item(row, 4).setText(title)
                self.fixed_schedule_table.item(row, 5).setText(", ".join(self._ai_metadata_result.hashtags))
        elif hasattr(self, "mapping_table") and self.mapping_table.rowCount() > 0:
            for row in self._mapping_target_rows():
                self.mapping_table.item(row, MAP_TITLE).setText(title)
                self.mapping_table.item(row, MAP_DESCRIPTION).setText(self._ai_metadata_result.description)
                self.mapping_table.item(row, MAP_TAGS).setText(", ".join(self._ai_metadata_result.hashtags))
        self.append_log("Đã áp dụng AI metadata vào job hiển tại.")

    def apply_ai_metadata_channel_variants(self) -> None:
        if self._ai_metadata_result is None:
            self.append_log("Chưa có kết quả AI metadata đề tạo biến thề.")
            return
        if not hasattr(self, "mapping_table"):
            self.append_log("Chế đứ tạo biến thề metadata chỉ hỗ trợ bằng mapping kênh.")
            return
        rows = self._mapping_target_rows() or list(range(self.mapping_table.rowCount()))
        if not rows and self.current_youtube_upload_mode() == "one_video_many_channels":
            self._add_mapping_rows()
            rows = self._mapping_target_rows() or list(range(self.mapping_table.rowCount()))
        channels = [
            str(
                self.mapping_table.item(row, MAP_CHANNEL).data(Qt.ItemDataRole.UserRole)
                or self.mapping_table.item(row, MAP_CHANNEL).text()
            )
            for row in rows
            if self.mapping_table.item(row, MAP_CHANNEL)
        ]
        channels = [channel for channel in channels if channel]
        if not channels:
            self.append_log("Chưa có kênh/mapping đề tạo biến thề metadata.")
            return
        variants = self._sync_ai_metadata_config().create_channel_variants(
            self._ai_metadata_result,
            channels,
            platform=self._upload_platform(),
        )
        for row in rows:
            channel = str(
                self.mapping_table.item(row, MAP_CHANNEL).data(Qt.ItemDataRole.UserRole)
                or self.mapping_table.item(row, MAP_CHANNEL).text()
            )
            variant = variants.get(channel)
            if not variant:
                continue
            self.mapping_table.item(row, MAP_TITLE).setText(variant.titles[0])
            self.mapping_table.item(row, MAP_DESCRIPTION).setText(variant.description)
            self.mapping_table.item(row, MAP_TAGS).setText(", ".join(variant.hashtags))
            self.mapping_table.item(row, MAP_STATUS).setText("Variant metadata")
        self.append_log(f"Đã tạo biến thề metadata cho {len(variants)} kênh.")

    def _thumbnail_output_dir(self) -> Path:
        root = Path(self.owner.config.output_dir or Path.cwd())
        target = root / "reup_thumbnails"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _current_video_for_thumbnail(self) -> str:
        return self._current_video_for_ai()

    def _thumbnail_preview_path(self, stem: str, suffix: str) -> Path:
        return thumbnail_preview_path(self._thumbnail_output_dir(), stem, suffix)

    def _normalize_thumbnail_canvas(self, image: QImage) -> QImage:
        return normalize_thumbnail_canvas(image)

    def _save_thumbnail_image(self, image: QImage, output: Path) -> str:
        return save_thumbnail_image(image, output)

    def _update_preview_label(self, label: QLabel, image_path: str, empty_text: str) -> None:
        update_preview_label(label, image_path, empty_text)

    def _update_preview_label_from_image(self, label: QLabel, image: QImage | None, empty_text: str) -> None:
        update_preview_label_from_image(label, image, empty_text)

    def _set_thumbnail_path(self, path: str, *, log_message: str = "") -> None:
        self.thumbnail_path = path or ""
        self.thumbnail_input.setText(self.thumbnail_path)
        self._refresh_thumbnail_preview(self.thumbnail_path)
        if log_message and self.thumbnail_path:
            self.append_log(log_message)

    def _refresh_thumbnail_preview(self, path: str) -> None:
        self._update_preview_label(self.thumbnail_preview_label, path, "Chua co thumbnail")
        if not getattr(self.frame_preview_label, "pixmap", lambda: None)():
            self._update_preview_label(self.frame_preview_label, path, "Preview frame se hien o day")
        self._refresh_overlay_preview()

    def _extract_thumbnail_at(self, video_path: str, ratio: float, *, suffix: str) -> str:
        meta = self._ffmpeg().probe_video(video_path, require_audio=False)
        duration = max(float(meta.duration or 0), 0.1)
        timestamp = min(duration - 0.05, max(0.0, duration * ratio))
        output = self._thumbnail_preview_path(Path(video_path).stem, suffix)
        FrameExtractor(self.owner.config.ffmpeg_path).extract_frame(video_path, str(output), timestamp=timestamp)
        return self._save_thumbnail_image(QImage(str(output)), output)

    def _on_thumbnail_frame_ratio_changed(self) -> None:
        ratio = self.thumbnail_frame_slider.value()
        self.thumbnail_frame_ratio_label.setText(f"Vi tri frame: {ratio}%")
        if hasattr(self, "thumbnail_frame_preview_timer"):
            self.thumbnail_frame_preview_timer.start()

    def _refresh_current_frame_preview(self) -> None:
        video_path = self._current_video_for_thumbnail()
        if not video_path:
            self._update_preview_label(self.frame_preview_label, "", "Chua co video de preview frame")
            return
        try:
            ratio = max(0.0, min(1.0, self.thumbnail_frame_slider.value() / 100.0))
            preview_path = self._extract_thumbnail_at(video_path, ratio, suffix="frame_preview")
        except Exception:
            self._update_preview_label(
                self.frame_preview_label,
                "",
                "Không preview được frame. Kiểm tra FFmpeg hoặc file video.",
            )
            return
        self._update_preview_label(self.frame_preview_label, preview_path, "Preview frame")

    def _use_thumbnail_candidate(self, item: QListWidgetItem) -> None:
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path:
            return
        self._set_thumbnail_path(path, log_message=f"Đã chọn thumbnail candidate: {Path(path).name}")

    def _overlay_template_preset(self, template_key: str) -> dict[str, object]:
        return overlay_template_preset(template_key)

    def _apply_overlay_template(self) -> None:
        template_key = str(self.overlay_template.currentData() or "review")
        preset = self._overlay_template_preset(template_key)
        self.overlay_font_size.setValue(int(preset["font"]))
        self.overlay_sub_font_size.setValue(int(preset["sub_font"]))
        text_index = self.overlay_text_color.findText(str(preset["text"]))
        if text_index >= 0:
            self.overlay_text_color.setCurrentIndex(text_index)
        stroke_index = self.overlay_stroke_color.findText(str(preset["stroke"]))
        if stroke_index >= 0:
            self.overlay_stroke_color.setCurrentIndex(stroke_index)
        self.overlay_stroke_width.setValue(int(preset["stroke_width"]))
        anchor_index = self.overlay_anchor.findData(str(preset["anchor"]))
        if anchor_index >= 0:
            self.overlay_anchor.setCurrentIndex(anchor_index)
        self._refresh_overlay_preview()

    def _overlay_base_source_path(self) -> str:
        source_path = self.thumbnail_input.text().strip()
        if source_path and Path(source_path).exists():
            return source_path
        video_path = self._current_video_for_thumbnail()
        if not video_path:
            return ""
        try:
            return self._extract_thumbnail_at(
                video_path,
                max(0.0, min(1.0, self.thumbnail_frame_slider.value() / 100.0)),
                suffix="overlay_base",
            )
        except Exception:
            return ""

    def _render_text_with_stroke(
        self,
        painter: QPainter,
        rect: QRect,
        flags: int,
        text: str,
        *,
        text_color: QColor,
        stroke_color: QColor,
        stroke_width: int,
    ) -> None:
        render_text_with_stroke(
            painter,
            rect,
            flags,
            text,
            text_color=text_color,
            stroke_color=stroke_color,
            stroke_width=stroke_width,
        )

    def _render_overlay_canvas(
        self,
        source_path: str,
        *,
        title: str = "",
        subtitle: str = "",
    ) -> QImage | None:
        if not source_path or not Path(source_path).exists():
            return None
        image = QImage(source_path)
        if image.isNull():
            return None
        canvas = self._normalize_thumbnail_canvas(image)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        template_key = str(self.overlay_template.currentData() or "review")
        preset = self._overlay_template_preset(template_key)
        title_text = (
            title.strip()
            or self.overlay_title_input.text().strip()
            or self.title_input.text().strip()
            or (self._selected_ai_title() if self._ai_metadata_result else "")
            or Path(source_path).stem
        )
        subtitle_text = subtitle.strip() or self.overlay_subtitle_input.text().strip()
        if not subtitle_text:
            description = self.description_input.toPlainText().strip()
            subtitle_text = description.splitlines()[0][:90] if description else ""
        margin = 40
        block_width = 1160 if "center" in str(self.overlay_anchor.currentData() or "") else 840
        block_height = 210 if subtitle_text else 145
        anchor = str(self.overlay_anchor.currentData() or preset["anchor"])
        if anchor.endswith("left"):
            x = margin
            align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        elif anchor.endswith("right"):
            x = canvas.width() - block_width - margin
            align = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        else:
            x = (canvas.width() - block_width) // 2
            align = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        if anchor.startswith("top"):
            y = margin
        elif anchor.startswith("middle"):
            y = (canvas.height() - block_height) // 2
        else:
            y = canvas.height() - block_height - margin
        panel_rect = QRect(x, y, block_width, block_height)
        panel_alpha = 90 if template_key == "minimal" else 145
        painter.fillRect(panel_rect, QColor(0, 0, 0, panel_alpha))
        painter.fillRect(
            QRect(panel_rect.x(), panel_rect.y(), 10, panel_rect.height()),
            QColor(self.overlay_text_color.currentText()),
        )
        title_font = QFont()
        title_font.setPointSize(int(self.overlay_font_size.value()))
        title_font.setBold(True)
        painter.setFont(title_font)
        title_rect = QRect(panel_rect.x() + 28, panel_rect.y() + 18, panel_rect.width() - 56, 110)
        self._render_text_with_stroke(
            painter,
            title_rect,
            align,
            title_text[:180],
            text_color=QColor(self.overlay_text_color.currentText()),
            stroke_color=QColor(self.overlay_stroke_color.currentText()),
            stroke_width=int(self.overlay_stroke_width.value()),
        )
        if subtitle_text:
            sub_font = QFont()
            sub_font.setPointSize(int(self.overlay_sub_font_size.value()))
            sub_font.setBold(template_key in {"news", "shorts"})
            painter.setFont(sub_font)
            subtitle_rect = QRect(panel_rect.x() + 28, panel_rect.y() + 120, panel_rect.width() - 56, 60)
            self._render_text_with_stroke(
                painter,
                subtitle_rect,
                align,
                subtitle_text[:140],
                text_color=QColor("#e5e7eb"),
                stroke_color=QColor(self.overlay_stroke_color.currentText()),
                stroke_width=max(0, int(self.overlay_stroke_width.value()) - 1),
            )
        painter.end()
        return canvas

    def _refresh_overlay_preview(self) -> None:
        source_path = self._overlay_base_source_path()
        image = self._render_overlay_canvas(source_path) if source_path else None
        self._update_preview_label_from_image(self.overlay_preview_label, image, "Preview overlay se hien o day")

    def capture_thumbnail_from_video(self) -> None:
        video_path = self._current_video_for_thumbnail()
        if not video_path:
            self.append_log("Chưa có video đề chụp frame.")
            return
        try:
            output = self._extract_thumbnail_at(
                video_path,
                max(0.0, min(1.0, self.thumbnail_frame_slider.value() / 100.0)),
                suffix=f"thumb_{self.thumbnail_frame_slider.value()}",
            )
        except Exception as exc:
            self.append_log(f"Không tạo được thumbnail từ frame. Kiểm tra FFmpeg/video: {exc}")
            return
        self._set_thumbnail_path(
            output, log_message=f"Đã tạo thumbnail từ frame {self.thumbnail_frame_slider.value()}%: {output}"
        )
        self._update_preview_label(self.frame_preview_label, output, "Preview frame")

    def capture_thumbnail_candidates(self) -> None:
        video_path = self._current_video_for_thumbnail()
        if not video_path:
            self.append_log("Chưa có video đề lấy 5 frame.")
            return
        self.thumbnail_candidate_list.clear()
        generated: list[str] = []
        for index, ratio in enumerate((0.10, 0.25, 0.50, 0.75, 0.90), start=1):
            try:
                path = self._extract_thumbnail_at(video_path, ratio, suffix=f"thumb_{index}")
                generated.append(path)
                item = QListWidgetItem(f"{int(ratio * 100)}% - {Path(path).name}")
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(path)
                self.thumbnail_candidate_list.addItem(item)
            except Exception as exc:
                self.append_log(f"Loi tao frame {index}: {exc}")
        if not generated:
            self.append_log("Không tạo được candidate thumbnail nào.")
            return
        preferred = generated[min(2, len(generated) - 1)]
        self._set_thumbnail_path(
            preferred,
            log_message=f"Đã tạo {len(generated)} frame thumbnail, đang dùng mặc định: {Path(preferred).name}",
        )
        self._update_preview_label(self.frame_preview_label, preferred, "Preview frame")
        self.append_log(f"Frame thumbnail duoc luu trong {Path(preferred).parent}")

    def create_thumbnail_overlay(self) -> None:
        source_path = self._overlay_base_source_path()
        if not source_path:
            self.append_log("Chua co thumbnail hoac video de tao overlay.")
            return
        canvas = self._render_overlay_canvas(source_path)
        if canvas is None:
            self.append_log("Không mở được ảnh nền đề vẽ overlay.")
            return
        output = self._thumbnail_preview_path(Path(source_path).stem, "overlay")
        try:
            saved_path = self._save_thumbnail_image(canvas, output)
        except Exception as exc:
            self.append_log(f"Không lưu được thumbnail overlay: {exc}")
            return
        self._set_thumbnail_path(saved_path, log_message=f"Đã tạo thumbnail overlay: {saved_path}")

    def create_thumbnail_overlay_variants_for_mapping(self) -> None:
        if not hasattr(self, "mapping_table") or self.mapping_table.rowCount() <= 0:
            self.append_log("Chua co bang mapping de tao bien the thumbnail.")
            return
        rows = self._mapping_target_rows() or list(range(self.mapping_table.rowCount()))
        created = 0
        for row in rows:
            video_item = self.mapping_table.item(row, MAP_VIDEO)
            channel_item = self.mapping_table.item(row, MAP_CHANNEL)
            title_item = self.mapping_table.item(row, MAP_TITLE)
            desc_item = self.mapping_table.item(row, MAP_DESCRIPTION)
            thumb_item = self.mapping_table.item(row, MAP_THUMBNAIL)
            status_item = self.mapping_table.item(row, MAP_STATUS)
            if not video_item or not channel_item or not title_item or not thumb_item:
                continue
            video_path = str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text())
            source_path = str(
                thumb_item.data(Qt.ItemDataRole.UserRole) or thumb_item.text() or self.thumbnail_input.text().strip()
            )
            if not source_path or not Path(source_path).exists():
                try:
                    source_path = self._extract_thumbnail_at(video_path, 0.5, suffix=f"variant_src_{row}")
                except Exception as exc:
                    if status_item:
                        status_item.setText("Loi thumbnail")
                    self.append_log(f"Không tạo được thumbnail nền cho dòng {row + 1}: {exc}")
                    continue
            channel_label = channel_item.text().split("|", 1)[0].strip()
            subtitle = (
                desc_item.text().splitlines()[0].strip() if desc_item and desc_item.text().strip() else channel_label
            )[:120]
            canvas = self._render_overlay_canvas(source_path, title=title_item.text().strip(), subtitle=subtitle)
            if canvas is None:
                continue
            output = self._thumbnail_preview_path(f"{Path(video_path).stem}_{channel_label or row}", "variant")
            try:
                saved_path = self._save_thumbnail_image(canvas, output)
            except Exception as exc:
                self.append_log(f"Không lưu được biến thề thumbnail dòng {row + 1}: {exc}")
                continue
            thumb_item.setText(saved_path)
            thumb_item.setData(Qt.ItemDataRole.UserRole, saved_path)
            thumb_item.setToolTip(saved_path)
            if status_item:
                status_item.setText("Thumbnail variant")
            created += 1
        if created:
            self.append_log(f"Đã tạo {created} biến thề thumbnail theo kênh.")
        else:
            self.append_log("Không tạo được biến thề thumbnail nào.")

    def generate_ai_thumbnail_suggestions(self) -> None:
        video_path = self._current_video_for_thumbnail()
        if not video_path:
            self.append_log("Chua co video de AI goi y thumbnail.")
            return
        service = self._sync_ai_metadata_config()
        if not service.is_configured():
            self.append_log("Chua cau hinh API AI thumbnail. Fallback: dung frame + text overlay local.")
            return
        self.thumbnail_ai_button.setEnabled(False)
        self.append_log(f"AI thumbnail: dang phan tich {Path(video_path).name}...")

        def _task() -> dict[str, str]:
            return service.generate_thumbnail_ideas(
                platform=self._upload_platform(),
                video_path=video_path,
                content_type=self.ai_content_type.currentText(),
                language=self.ai_language.currentText(),
                style=self.ai_style.currentText(),
                extra_prompt=self.ai_extra_prompt.toPlainText().strip(),
            )

        worker = FunctionWorker(_task)

        def _finished(result: object) -> None:
            self.thumbnail_ai_button.setEnabled(True)
            if not isinstance(result, dict):
                self.append_log("AI thumbnail tra ve du lieu khong hop le.")
                return
            self.thumbnail_ai_text.setText(str(result.get("short_text") or ""))
            self.thumbnail_ai_color.setText(str(result.get("color_mood") or ""))
            self.thumbnail_ai_layout.setText(str(result.get("layout") or ""))
            self.thumbnail_ai_prompt.setPlainText(str(result.get("image_prompt") or ""))
            self.append_log("AI thumbnail: da tao goi y text/mau/bo cuc.")

        def _error(message: str, trace: str) -> None:
            del trace
            self.thumbnail_ai_button.setEnabled(True)
            self.append_log(f"AI thumbnail loi: {message}")

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self.owner.thread_pool.start(worker)

    def apply_ai_thumbnail_suggestion_to_overlay(self) -> None:
        short_text = self.thumbnail_ai_text.text().strip()
        if not short_text:
            self.append_log("Chua co goi y AI thumbnail de ap dung.")
            return
        self.overlay_title_input.setText(short_text)
        layout_hint = self.thumbnail_ai_layout.text().strip().lower()
        color_hint = self.thumbnail_ai_color.text().strip().lower()
        for keyword, anchor in (
            ("trai", "middle_left"),
            ("left", "middle_left"),
            ("phai", "middle_right"),
            ("right", "middle_right"),
            ("giua", "middle_center"),
            ("center", "middle_center"),
            ("tren", "top_center"),
            ("top", "top_center"),
            ("duoi", "bottom_center"),
            ("bottom", "bottom_center"),
        ):
            if keyword in layout_hint:
                index = self.overlay_anchor.findData(anchor)
                if index >= 0:
                    self.overlay_anchor.setCurrentIndex(index)
                break
        color_map = {
            "gold": "#fde68a",
            "vang": "#fde68a",
            "yellow": "#fde68a",
            "red": "#fca5a5",
            "do": "#fca5a5",
            "white": "#ffffff",
            "trang": "#ffffff",
            "gray": "#e5e7eb",
            "xam": "#e5e7eb",
        }
        for keyword, color in color_map.items():
            if keyword in color_hint:
                index = self.overlay_text_color.findText(color)
                if index >= 0:
                    self.overlay_text_color.setCurrentIndex(index)
                break
        self._refresh_overlay_preview()
        self.append_log("Đã áp dụng gợi ý AI vào overlay.")

    def _build_account_config(self) -> None:
        _frame, layout = self.config_panel(ReupConfigTabs.ACCOUNT, "Tài khoản đăng")
        guide = QLabel(_account_guide_text(self.platform))
        guide.setObjectName("fieldHint")
        guide.setWordWrap(True)
        layout.addWidget(guide)
        hint = QLabel(f"Lưu token cục bứ tại: {self.vault.path}")
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self.account_id_input = QLineEdit("default")
        self.account_id_input.setPlaceholderText("default, kenh-phim-1, page-review...")
        form.addRow("Tên account", self.account_id_input)

        self.youtube_client_id = QLineEdit()
        self.youtube_client_id.setPlaceholderText("Google OAuth client_id")
        self.youtube_client_secret = QLineEdit()
        self.youtube_client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.youtube_client_secret.setPlaceholderText("Google OAuth client_secret")
        self.youtube_access_token = QLineEdit()
        self.youtube_access_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.youtube_access_token.setPlaceholderText("Tự điền sau OAuth, hoặc paste thủ công")
        self.youtube_refresh_token = QLineEdit()
        self.youtube_refresh_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.youtube_refresh_token.setPlaceholderText("refresh_token đề upload lâu dài")

        self.account_tiktok_mode = QComboBox()
        self.account_tiktok_mode.addItem("Content Posting API", "content_posting_api")
        self.account_tiktok_mode.addItem("Local automation/cookie", "local_automation")
        self.tiktok_access_token = QLineEdit()
        self.tiktok_access_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.tiktok_access_token.setPlaceholderText("user_access_token có scope video.publish")
        self.tiktok_allow_local = QCheckBox("Cho phép local automation/cookie")
        self.tiktok_cookie_path = QLineEdit()
        self.tiktok_cookie_path.setPlaceholderText("Đường dẫn cookie file nếu dùng local automation")
        self.tiktok_local_command = QLineEdit()
        self.tiktok_local_command.setPlaceholderText('VD: python uploader.py "{video_path}" "{caption}"')

        self.facebook_page_id = QLineEdit()
        self.facebook_page_id.setPlaceholderText("Page ID")
        self.facebook_page_token = QLineEdit()
        self.facebook_page_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.facebook_page_token.setPlaceholderText("Page access token")
        self.facebook_graph_version = QLineEdit(FACEBOOK_GRAPH_VERSION)
        self.facebook_graph_version.setPlaceholderText(FACEBOOK_GRAPH_VERSION)
        self.facebook_permission_hint = QLabel(
            "Cần pages_show_list, pages_read_engagement, pages_manage_posts và quyền publish phù hợp với Page."
        )
        self.facebook_permission_hint.setObjectName("fieldHint")
        self.facebook_permission_hint.setWordWrap(True)

        if self.platform == "youtube":
            form.addRow("Client ID", self.youtube_client_id)
            form.addRow("Client secret", self.youtube_client_secret)
            form.addRow("Access token", self.youtube_access_token)
            form.addRow("Refresh token", self.youtube_refresh_token)
        elif self.platform == "tiktok":
            form.addRow("Mode", self.account_tiktok_mode)
            form.addRow("Access token", self.tiktok_access_token)
            form.addRow("", self.tiktok_allow_local)
            form.addRow("Cookie path", self.tiktok_cookie_path)
            form.addRow("Local command", self.tiktok_local_command)
        elif self.platform == "facebook-reels":
            form.addRow("Page ID", self.facebook_page_id)
            form.addRow("Page token", self.facebook_page_token)
            form.addRow("Graph version", self.facebook_graph_version)
            form.addRow("Quyền cần có", self.facebook_permission_hint)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.save_account_button = QPushButton("Lưu tài khoản")
        self.login_account_button = QPushButton("ĐĂng nhập OAuth")
        self.check_account_button = QPushButton("Kiểm tra tài khoản")
        self.fetch_account_info_button = QPushButton("Lấy thông tin")
        self.reload_account_button = QPushButton("Tải lại")
        self.delete_account_button = QPushButton("Xóa")
        self.delete_account_button.setObjectName("dangerButton")
        self.login_account_button.setVisible(self.platform == "youtube")
        for button in (
            self.save_account_button,
            self.login_account_button,
            self.check_account_button,
            self.fetch_account_info_button,
            self.reload_account_button,
            self.delete_account_button,
        ):
            button.setMinimumHeight(34)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

        self.save_account_button.clicked.connect(self.save_account_from_editor)
        self.login_account_button.clicked.connect(self.login_selected_account)
        self.check_account_button.clicked.connect(self.check_selected_account)
        self.fetch_account_info_button.clicked.connect(self.fetch_selected_account_info)
        self.reload_account_button.clicked.connect(lambda: self._sync_account_editor(self.account.currentText()))
        self.delete_account_button.clicked.connect(self.delete_selected_account)

    def _build_preprocess_config(self) -> None:
        _frame, layout = self.config_panel(ReupConfigTabs.VIDEO, "Xử lý video trước khi reup")
        self.preprocess_enabled = QCheckBox("Render lại nhẹ trước khi đăng bằng FFmpeg")
        layout.addWidget(self.preprocess_enabled)
        form = QFormLayout()
        self.ratio = QComboBox()
        self.ratio.addItem("Giữ nguyên", "source")
        self.ratio.addItem("9:16", "9:16")
        self.ratio.addItem("16:9", "16:9")
        self.ratio.addItem("1:1", "1:1")
        self.resolution = QComboBox()
        self.resolution.addItem("Giữ nguyên", "source")
        self.resolution.addItem("720p", "720p")
        self.resolution.addItem("1080p", "1080p")
        self.normalize_audio = QCheckBox("Normalize âm thanh")
        self.compress_video = QCheckBox("Nén video")
        self.crf = QSpinBox()
        self.crf.setRange(16, 35)
        self.crf.setValue(23)
        self.watermark_input = QLineEdit()
        self.intro_input = QLineEdit()
        self.outro_input = QLineEdit()
        self.subtitle_input = QLineEdit()
        form.addRow("Tỷ lệ", self.ratio)
        form.addRow("Resolution", self.resolution)
        form.addRow("", self.normalize_audio)
        form.addRow("", self.compress_video)
        form.addRow("CRF", self.crf)
        form.addRow("Watermark/logo", self._path_row(self.watermark_input, self.choose_watermark))
        form.addRow("Intro", self._path_row(self.intro_input, self.choose_intro))
        form.addRow("Outro", self._path_row(self.outro_input, self.choose_outro))
        form.addRow("Subtitle burn-in", self._path_row(self.subtitle_input, self.choose_subtitle))
        layout.addLayout(form)

    def _build_queue_config(self) -> None:
        _frame, layout = self.config_panel(ReupConfigTabs.QUEUE, "Upload / Queue")
        form = QFormLayout()
        self.retry_count = QSpinBox()
        self.retry_count.setRange(0, 10)
        self.retry_count.setValue(3)
        self.delay_seconds = QSpinBox()
        self.delay_seconds.setRange(0, 3600)
        self.delay_seconds.setValue(5)
        self.delay_seconds.setSuffix(" giây")
        self.upload_timeout = QSpinBox()
        self.upload_timeout.setRange(60, 86400)
        self.upload_timeout.setValue(3600)
        self.upload_timeout.setSuffix(" giây")
        self.resumable_upload = QCheckBox("Resumable upload nếu nền tảng hỗ trợ")
        self.resumable_upload.setChecked(self.platform == "youtube")
        self.chunk_upload = QCheckBox("Chunk upload nếu provider hỗ trợ")
        self.direct_post = QCheckBox("ĐĂng trực tiếp sau khi upload")
        self.direct_post.setChecked(True)
        form.addRow("Retry count", self.retry_count)
        form.addRow("Delay giữa job", self.delay_seconds)
        form.addRow("Timeout", self.upload_timeout)
        form.addRow("", self.resumable_upload)
        form.addRow("", self.chunk_upload)
        form.addRow("", self.direct_post)
        layout.addLayout(form)

    def _build_advanced_config(self) -> None:
        _frame, layout = self.config_panel(ReupConfigTabs.ADVANCED, "Nâng cao")
        form = QFormLayout()
        self.verbose_log = QCheckBox("Log verbose")
        self.custom_output_name = QLineEdit()
        self.custom_output_name.setPlaceholderText("{platform}_{title}_{date}")
        self.temp_dir = QLineEdit()
        self.temp_dir.setPlaceholderText("Đề trống đề dùng output/cache mặc định")
        self.quota_error_behavior = QComboBox()
        self.quota_error_behavior.addItem("Dừng job và giữ lại đề retry", "stop")
        self.quota_error_behavior.addItem("Chuyền job sang failed", "fail")
        self.quota_error_behavior.addItem("Delay rồi retry", "delay_retry")
        self.debug_mode = QCheckBox("Chế đứ debug")
        self.natural_delay = QSpinBox()
        self.natural_delay.setRange(0, 600)
        self.natural_delay.setSuffix(" giây")
        form.addRow("", self.verbose_log)
        form.addRow("Custom output name", self.custom_output_name)
        form.addRow("Thư mục tạm", self.temp_dir)
        form.addRow("Khi lỗi quota/API", self.quota_error_behavior)
        form.addRow("Delay tự nhiên", self.natural_delay)
        form.addRow("", self.debug_mode)
        layout.addLayout(form)

    def _build_actions_panel(self) -> None:
        section = ReupUploadSection()
        self.upload_section = section
        self.publish_now_button = QPushButton("ĐĂng ngay")
        self.queue_button = QPushButton("Thêm vào hàng đợi")
        self.draft_button = QPushButton("Lưu nháp")
        self.run_queue_button = QPushButton("Chạy hàng đợi")
        self.retry_button = QPushButton("Retry job")
        self.cancel_button = QPushButton("Hủy job")
        for button in (
            self.publish_now_button,
            self.queue_button,
            self.draft_button,
            self.run_queue_button,
            self.retry_button,
            self.cancel_button,
        ):
            button.setMinimumHeight(36)
            section.button_row.addWidget(button)
        section.button_row.addStretch(1)
        self.publish_now_button.setObjectName("primaryButton")
        self.cancel_button.setObjectName("dangerButton")
        self.publish_now_button.clicked.connect(lambda: self.owner.add_job_from_pane(self, run_now=True))
        self.queue_button.clicked.connect(lambda: self.owner.add_job_from_pane(self))
        self.draft_button.clicked.connect(lambda: self.owner.add_job_from_pane(self, draft=True))
        self.run_queue_button.clicked.connect(lambda: self.owner.run_jobs(self.selected_or_pending_job_ids()))
        self.retry_button.clicked.connect(self.owner.retry_selected)
        self.cancel_button.clicked.connect(self.owner.cancel_selected)
        self.current_progress = section.progress
        self.status_label = section.status_label
        self.right_column.addWidget(section)

    def _build_history_panel(self) -> None:
        section = ReupHistorySection()
        self.history_section = section
        self.history = section.history
        self.job_log = section.job_log
        self.history.itemSelectionChanged.connect(self.show_selected_log)
        self.root.addWidget(section)

    def config_panel(self, tab_title: str, title: str = "") -> tuple[QWidget, QVBoxLayout]:
        if tab_title not in self._config_pages:
            self._config_pages[tab_title] = self.config_dialog.add_tab(tab_title)
        page = self._config_pages[tab_title]
        frame = ReupPanel(title or tab_title)
        page.add_panel(frame)
        return frame, frame.layout

    def open_config(self) -> None:
        self.config_dialog.open_drawer()

    def open_account_manager(self) -> None:
        self.owner.open_account_manager(self.platform)

    def selected_account_id(self) -> str:
        data = self.account.currentData()
        if isinstance(data, str) and data.strip():
            return data.strip()
        text = self.account.currentText().strip()
        if text.startswith("Chưa có tài khoản"):
            return ""
        return text

    def _on_account_selection_changed(self) -> None:
        account_id = self.selected_account_id()
        if account_id:
            self._sync_account_editor(account_id)
        self._update_account_info_label(account_id)
        self.owner.update_config_summary()

    def check_connected_account(self) -> None:
        account_id = self.selected_account_id()
        if not account_id:
            self.open_account_manager()
            return
        social_accounts = {account.id for account in self.owner.account_manager.list_accounts(self.platform)}
        if account_id not in social_accounts:
            self.check_selected_account()
            return

        def _check() -> dict[str, Any]:
            return self.owner.account_manager.check_account(self.platform, account_id)

        self._run_account_worker(
            f"Đang kiềm tra tài khoản {_platform_label(self.platform)}...",
            _check,
            lambda result: self._on_connected_account_checked(account_id, result),
        )

    def _on_connected_account_checked(self, account_id: str, result: dict[str, Any]) -> None:
        self.refresh_accounts()
        self._set_current_account(account_id)
        self.append_log(str(result.get("message") or result))

    def restore_default_config(self) -> None:
        self.default_tags.clear()
        self.schedule_time.clear()
        self.preprocess_enabled.setChecked(False)
        self.normalize_audio.setChecked(False)
        self.compress_video.setChecked(False)
        self.crf.setValue(23)
        _set_combo_data(self.ratio, "source")
        _set_combo_data(self.resolution, "source")
        self.retry_count.setValue(3)
        self.delay_seconds.setValue(5)
        self.upload_timeout.setValue(3600)
        self.verbose_log.setChecked(False)
        self.custom_output_name.clear()
        self.temp_dir.clear()
        self.debug_mode.setChecked(False)
        self.natural_delay.setValue(0)
        self.post_upload_action.setCurrentIndex(0)
        self.post_upload_custom_dir.clear()
        self.post_upload_wait_all.setChecked(False)
        self.post_upload_write_log.setChecked(False)
        self.post_upload_require_confirm.setChecked(False)
        self.post_upload_delete_confirmed.setChecked(False)
        self._apply_platform_defaults()

    def _path_row(self, line: QLineEdit, callback: Callable[[], None]) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(line, 1)
        button = QPushButton("Chọn")
        button.clicked.connect(callback)
        layout.addWidget(button)
        return widget

    def _apply_platform_defaults(self) -> None:
        if self.platform == "tiktok":
            self.privacy.clear()
            self.privacy.addItem("SELF_ONLY", "SELF_ONLY")
            self.privacy.addItem("PUBLIC_TO_EVERYONE", "PUBLIC_TO_EVERYONE")
            _set_combo_data(self.ratio, "9:16")
        elif self.platform == "facebook-reels":
            self.privacy.clear()
            self.privacy.addItem("Publish", "public")
            self.privacy.addItem("Schedule/Private staging", "private")
            _set_combo_data(self.ratio, "9:16")
        elif self.platform == "youtube":
            _set_combo_data(self.privacy, "private")

    def choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn video reup", "", VIDEO_FILTER)
        if path:
            self.set_video_path(path)

    def use_current_video(self) -> None:
        if not self.owner.current_video_path:
            self.append_log("Chưa có video đang chọn ở workflow chính.")
            return
        self.set_video_path(self.owner.current_video_path)

    def use_latest_review_output(self) -> None:
        for job in self.database.list_jobs(120):
            payload = job.get("payload") or {}
            output = str(job.get("output_path") or payload.get("output_path") or "")
            if job.get("job_type") in {"recap_result", "render"} and output and Path(output).exists():
                self.set_video_path(output)
                self.append_log(f"Đã lấy output gần nhất từ Review/Render: {output}")
                return
        self.append_log("Không tìm thấy output Review/Render gần nhất còn tồn tại.")

    def choose_thumbnail(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn thumbnail", "", IMAGE_FILTER)
        if path:
            image = QImage(path)
            if image.isNull():
                self.append_log("Không mở được file thumbnail đã chọn.")
                return
            target = self._thumbnail_preview_path(Path(path).stem, "manual")
            try:
                saved_path = self._save_thumbnail_image(image, target)
            except Exception as exc:
                self.append_log(f"Không chuẩn hóa được thumbnail: {exc}")
                return
            self._set_thumbnail_path(saved_path, log_message=f"Đã chọn thumbnail thủ công: {saved_path}")

    def choose_watermark(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn watermark/logo", "", IMAGE_FILTER)
        if path:
            self.watermark_path = path
            self.watermark_input.setText(path)
            self.preprocess_enabled.setChecked(True)

    def choose_intro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn intro", "", VIDEO_FILTER)
        if path:
            self.intro_path = path
            self.intro_input.setText(path)
            self.preprocess_enabled.setChecked(True)

    def choose_outro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn outro", "", VIDEO_FILTER)
        if path:
            self.outro_path = path
            self.outro_input.setText(path)
            self.preprocess_enabled.setChecked(True)

    def choose_subtitle(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn subtitle", "", SUBTITLE_FILTER)
        if path:
            self.subtitle_path = path
            self.subtitle_input.setText(path)
            self.preprocess_enabled.setChecked(True)

    def set_video_path(self, path: str) -> None:
        self.video_path = path or ""
        self.video_label.setText(self.video_path or "Chưa chọn video")
        if self.video_path:
            self.preview.load(self.video_path)
            if not self.title_input.text().strip():
                self.title_input.setText(Path(self.video_path).stem)
        if hasattr(self, "thumbnail_frame_ratio_label"):
            self._on_thumbnail_frame_ratio_changed()
            self._refresh_overlay_preview()

    def save_account_from_editor(self) -> bool:
        account_id = self.account_id_input.text().strip() or "default"
        try:
            payload = self._account_payload_from_editor(account_id)
        except Exception as exc:
            self.append_log(f"Lỗi cấu hình tài khoản: {exc}")
            return False
        self.vault.save_account(self.platform, account_id, payload)
        self.account.setEditText(account_id)
        self.refresh_accounts()
        self.append_log(f"Đã lưu tài khoản {_platform_label(self.platform)}/{account_id}.")
        return True

    def delete_selected_account(self) -> None:
        account_id = self.account_id_input.text().strip() or self.selected_account_id() or "default"
        answer = QMessageBox.question(
            self,
            "Xóa tài khoản",
            f"Xóa cấu hình tài khoản {_platform_label(self.platform)}/{account_id}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.database.get_social_account(account_id):
            self.owner.account_manager.delete_account(self.platform, account_id)
        else:
            self.vault.delete_account(self.platform, account_id)
        self.account.setEditText("default")
        self.refresh_accounts()
        self.append_log(f"Đã xóa tài khoản {_platform_label(self.platform)}/{account_id}.")

    def login_selected_account(self) -> None:
        if not self.save_account_from_editor():
            return
        account_id = self.account_id_input.text().strip() or "default"

        def _login() -> dict[str, Any]:
            return uploader_for_platform(self.platform, self.vault, account_id=account_id).login()

        self._run_account_worker(
            "Đang mở OAuth, đăng nhập trên trình duyểt rồi quay lại app...",
            _login,
            lambda result: self._on_account_login_finished(account_id, result),
        )

    def check_selected_account(self) -> None:
        if not self.save_account_from_editor():
            return
        account_id = self.account_id_input.text().strip() or "default"

        def _check() -> dict[str, Any]:
            return uploader_for_platform(self.platform, self.vault, account_id=account_id).getAccountInfo()

        self._run_account_worker(
            f"Đang kiềm tra {_platform_label(self.platform)}/{account_id}...",
            _check,
            lambda result: self._on_account_info_finished(account_id, result, checked_only=True),
        )

    def fetch_selected_account_info(self) -> None:
        if not self.save_account_from_editor():
            return
        account_id = self.account_id_input.text().strip() or "default"

        def _info() -> dict[str, Any]:
            return uploader_for_platform(self.platform, self.vault, account_id=account_id).getAccountInfo()

        self._run_account_worker(
            f"Đang lấy thông tin {_platform_label(self.platform)}/{account_id}...",
            _info,
            lambda result: self._on_account_info_finished(account_id, result),
        )

    def _run_account_worker(
        self, start_message: str, fn: Callable[[], dict[str, Any]], on_finished: Callable[[dict[str, Any]], None]
    ) -> None:
        if self._account_worker is not None:
            self.append_log("Đang xử lý tài khoản, hãy chờ tác vụ hiển tại xong.")
            return
        self.append_log(start_message)
        self._set_account_buttons_enabled(False)
        worker = FunctionWorker(fn)
        self._account_worker = worker

        def _finished(result: object, worker=worker) -> None:
            if self._account_worker is worker:
                self._account_worker = None
            self._set_account_buttons_enabled(True)
            if isinstance(result, dict):
                on_finished(result)
            else:
                on_finished({"result": result})

        def _error(message: str, trace: str, worker=worker) -> None:
            del trace
            if self._account_worker is worker:
                self._account_worker = None
            self._set_account_buttons_enabled(True)
            self.append_log(f"Kiểm tra/đăng nhập tài khoản lỗi: {message}")

        worker.signals.finished.connect(_finished)
        worker.signals.error.connect(_error)
        self.owner.thread_pool.start(worker)

    def _on_account_login_finished(self, account_id: str, result: dict[str, Any]) -> None:
        self.refresh_accounts()
        self._sync_account_editor(account_id)
        self.append_log(
            f"OAuth hoàn tất cho {_platform_label(self.platform)}/{account_id}: {bool(result.get('ok', True))}."
        )
        self.fetch_selected_account_info()

    def _on_account_info_finished(self, account_id: str, result: dict[str, Any], *, checked_only: bool = False) -> None:
        account = self.vault.load_account(self.platform, account_id)
        for key in (
            "display_name",
            "channel_id",
            "page_id",
            "username",
            "custom_url",
            "country",
            "link",
            "privacy_options",
            "max_video_duration",
        ):
            if result.get(key):
                account[key] = result[key]
        if account:
            self.vault.save_account(self.platform, account_id, account)
        self.refresh_accounts()
        self._sync_account_editor(account_id)
        action = "Kiểm tra" if checked_only else "Lấy thông tin"
        self.append_log(f"{action} {_platform_label(self.platform)}/{account_id}: {_format_account_info(result)}")

    def _account_payload_from_editor(self, account_id: str) -> dict[str, Any]:
        payload = self.vault.load_account(self.platform, account_id)
        if self.platform == "youtube":
            self._set_if_text(payload, "client_id", self.youtube_client_id)
            self._set_if_text(payload, "client_secret", self.youtube_client_secret)
            self._set_if_text(payload, "access_token", self.youtube_access_token)
            self._set_if_text(payload, "refresh_token", self.youtube_refresh_token)
            if not payload.get("client_id") and not payload.get("access_token") and not payload.get("refresh_token"):
                raise ValueError("YouTube cần client_id/client_secret đề OAuth, hoặc access_token/refresh_token.")
        elif self.platform == "tiktok":
            payload["mode"] = str(self.account_tiktok_mode.currentData() or "content_posting_api")
            self._set_if_text(payload, "user_access_token", self.tiktok_access_token)
            self._set_if_text(payload, "access_token", self.tiktok_access_token)
            payload["allow_local_automation"] = self.tiktok_allow_local.isChecked()
            self._set_if_text(payload, "cookie_path", self.tiktok_cookie_path)
            command_text = self.tiktok_local_command.text().strip()
            if command_text:
                payload["local_command"] = _parse_command(command_text)
            if payload["mode"] == "content_posting_api" and not (
                payload.get("user_access_token") or payload.get("access_token")
            ):
                raise ValueError("TikTok Content Posting API cần user_access_token có scope video.publish.")
            if payload["mode"] == "local_automation" and not payload.get("local_command"):
                raise ValueError("TikTok local automation cần local_command.")
        elif self.platform == "facebook-reels":
            self._set_if_text(payload, "page_id", self.facebook_page_id)
            self._set_if_text(payload, "page_access_token", self.facebook_page_token)
            self._set_if_text(payload, "access_token", self.facebook_page_token)
            payload["graph_version"] = normalize_facebook_graph_version(
                self.facebook_graph_version.text()
            )
            if not payload.get("page_id") or not (payload.get("page_access_token") or payload.get("access_token")):
                raise ValueError("Facebook Reels cần page_id và Page access token.")
        return payload

    def _sync_account_editor(self, account_id: str) -> None:
        if self._syncing_account_editor or not hasattr(self, "account_id_input"):
            return
        self._syncing_account_editor = True
        try:
            account_id = (account_id or "").strip() or "default"
            payload = self.vault.load_account(self.platform, account_id)
            self.account_id_input.setText(account_id)
            if hasattr(self, "account_info_label"):
                self.account_info_label.setText("Thông tin tài khoản: " + _format_account_info(payload))
            self.youtube_client_id.setText(str(payload.get("client_id") or ""))
            self.youtube_client_secret.setText(str(payload.get("client_secret") or ""))
            self.youtube_access_token.setText(str(payload.get("access_token") or ""))
            self.youtube_refresh_token.setText(str(payload.get("refresh_token") or ""))
            _set_combo_data(self.account_tiktok_mode, payload.get("mode") or "content_posting_api")
            self.tiktok_access_token.setText(str(payload.get("user_access_token") or payload.get("access_token") or ""))
            self.tiktok_allow_local.setChecked(bool(payload.get("allow_local_automation", False)))
            self.tiktok_cookie_path.setText(str(payload.get("cookie_path") or ""))
            self.tiktok_local_command.setText(_format_command(payload.get("local_command") or []))
            self.facebook_page_id.setText(str(payload.get("page_id") or ""))
            self.facebook_page_token.setText(str(payload.get("page_access_token") or payload.get("access_token") or ""))
            self.facebook_graph_version.setText(
                normalize_facebook_graph_version(payload.get("graph_version"))
            )
        finally:
            self._syncing_account_editor = False

    def _set_account_buttons_enabled(self, enabled: bool) -> None:
        for button in (
            self.save_account_button,
            self.login_account_button,
            self.check_account_button,
            self.fetch_account_info_button,
            self.reload_account_button,
            self.delete_account_button,
        ):
            button.setEnabled(enabled)
        for name in ("add_connected_account_button", "check_connected_account_button"):
            button = getattr(self, name, None)
            if button is not None:
                button.setEnabled(enabled)

    def _set_if_text(self, payload: dict[str, Any], key: str, line: QLineEdit) -> None:
        value = line.text().strip()
        if value:
            payload[key] = value

    def _set_current_account(self, account_id: str) -> None:
        index = self.account.findData(account_id)
        if index >= 0:
            self.account.setCurrentIndex(index)
        elif account_id:
            self.account.setEditText(account_id)

    def _update_account_info_label(self, account_id: str) -> None:
        if not hasattr(self, "account_info_label"):
            return
        if not account_id:
            self.account_info_label.setText("Thông tin tài khoản: chưa kết nối. Bấm Thêm tài khoản đề đăng nhập OAuth.")
            return
        social = next(
            (
                account
                for account in self.owner.cached_social_accounts(self.platform)
                if account.id == account_id
            ),
            None,
        )
        if social:
            self.account_info_label.setText(
                "Thông tin tài khoản: "
                f"{social.display_name or social.public_id} | {social.public_id} | {social.posting_permission_label}"
            )
            return
        payload = self.vault.load_account(self.platform, account_id)
        self.account_info_label.setText("Thông tin tài khoản: " + _format_account_info(payload))

    def _ensure_file_delete_confirmed(self) -> None:
        action = str(self.post_upload_action.currentData() or "none")
        if action != "delete":
            return
        if not self.post_upload_require_confirm.isChecked():
            return
        if self.post_upload_delete_confirmed.isChecked():
            return
        answer = QMessageBox.question(
            self,
            "Xác nhận xóa vĩnh viễn",
            "Bạn đang chọn xóa vĩnh viễn file local sau khi đăng thành công. Xác nhận để tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            raise ValueError("Đã hủy tạo job do chưa xác nhận xóa vĩnh viễn.")
        self.post_upload_delete_confirmed.setChecked(True)

    def build_job(self, *, status: str = ReupStatus.PENDING.value) -> ReupJob:
        tags = normalize_tags(self.tags_input.text())
        default_tags = normalize_tags(self.default_tags.text())
        merged_tags = list(dict.fromkeys([*tags, *default_tags]))
        options = {
            "rights_confirmed": self.rights_confirmed.isChecked(),
            "preprocess_enabled": self.preprocess_enabled.isChecked(),
            "ratio": self.ratio.currentData(),
            "resolution": self.resolution.currentData(),
            "normalize_audio": self.normalize_audio.isChecked(),
            "compress": self.compress_video.isChecked(),
            "crf": self.crf.value(),
            "watermark_path": self.watermark_input.text().strip(),
            "watermark_position": "bottom-right",
            "intro_path": self.intro_input.text().strip(),
            "outro_path": self.outro_input.text().strip(),
            "subtitle_path": self.subtitle_input.text().strip(),
            "upload_timeout_seconds": self.upload_timeout.value(),
            "resumable_upload": self.resumable_upload.isChecked(),
            "chunk_upload": self.chunk_upload.isChecked(),
            "direct_post": self.direct_post.isChecked(),
            "verbose_log": self.verbose_log.isChecked(),
            "custom_output_name": self.custom_output_name.text().strip(),
            "temp_dir": self.temp_dir.text().strip(),
            "quota_error_behavior": self.quota_error_behavior.currentData(),
            "debug_mode": self.debug_mode.isChecked(),
            "natural_delay_seconds": self.natural_delay.value(),
            "post_upload_file_action": str(self.post_upload_action.currentData() or "none"),
            "post_upload_wait_all": self.post_upload_wait_all.isChecked(),
            "post_upload_write_log": self.post_upload_write_log.isChecked(),
            "post_upload_require_confirm": self.post_upload_require_confirm.isChecked(),
            "post_upload_delete_confirmed": self.post_upload_delete_confirmed.isChecked(),
            "post_upload_custom_dir": self.post_upload_custom_dir.text().strip(),
        }
        if self.platform == "youtube":
            options.update(
                {
                    "category_id": self.youtube_category.text().strip() or "22",
                    "made_for_kids": self.youtube_made_for_kids.isChecked(),
                }
            )
        elif self.platform == "tiktok":
            options.update(
                {
                    "tiktok_mode": self.tiktok_mode.currentData(),
                    "tiktok_privacy": self.tiktok_privacy.currentData(),
                    "disable_comment": self.tiktok_disable_comment.isChecked(),
                    "disable_duet": self.tiktok_disable_duet.isChecked(),
                    "disable_stitch": self.tiktok_disable_stitch.isChecked(),
                }
            )
        elif self.platform == "facebook-reels":
            options.update({"facebook_publish_mode": self.facebook_publish_mode.currentData()})
        return ReupJob(
            platform=self.platform,
            account_id=self.selected_account_id(),
            video_path=self.video_path,
            title=self.title_input.text(),
            description=self.description_input.toPlainText(),
            tags=merged_tags,
            thumbnail_path=self.thumbnail_input.text().strip(),
            privacy=str(self.privacy.currentData() or self.privacy.currentText()),
            schedule_time=self.schedule_time.text().strip(),
            status=status,
            options=options,
            max_retries=self.retry_count.value(),
            delay_seconds=self.delay_seconds.value(),
        )

    def build_upload_jobs(self, *, draft: bool = False, run_now: bool = False) -> list[JobUpload]:
        del draft
        self._ensure_file_delete_confirmed()
        mode = self.current_youtube_upload_mode()
        if self.platform == "youtube" and mode == "many_videos_one_channel":
            if self.fixed_schedule_table.rowCount() > 0:
                return [
                    self._job_upload_from_fixed_schedule_row(row, run_now=run_now, validate_past=not run_now)
                    for row in range(self.fixed_schedule_table.rowCount())
                ]
            videos = self._bulk_video_paths()
            if not videos:
                raise ValueError("Chưa chọn video cho chế đứ Nhiều video -> 1 kênh.")
            account_id = self.selected_account_id()
            return [
                self._make_upload_job(
                    video_path=path,
                    account_id=account_id,
                    title=self.title_input.text().strip() or Path(path).stem,
                    description=self.description_input.toPlainText(),
                    tags=self._merged_tags(),
                    thumbnail_path=self.thumbnail_input.text().strip(),
                    schedule_time=None if run_now else self._parse_schedule_datetime(self.schedule_time.text()),
                    privacy=str(self.privacy.currentData() or "private"),
                    status="pending",
                )
                for path in videos
            ]
        if self.platform == "youtube" and mode in {"one_video_many_channels", "many_videos_many_channels"}:
            if self.mapping_table.rowCount() <= 0:
                raise ValueError("Chưa có dòng mapping video/kênh. Hãy bấm Tạo mapping trước.")
            return [
                self._job_upload_from_mapping_row(row, run_now=run_now) for row in range(self.mapping_table.rowCount())
            ]

        job = self.build_job(status=ReupStatus.PENDING.value)
        return [
            self._make_upload_job(
                video_path=job.video_path,
                account_id=job.account_id,
                title=job.title,
                description=job.description,
                tags=job.tags,
                thumbnail_path=job.thumbnail_path,
                schedule_time=None if run_now else self._parse_schedule_datetime(job.schedule_time),
                privacy=job.privacy,
                status="pending",
            )
        ]

    def bind_created_upload_jobs(self, created_jobs: list[tuple[str, JobUpload, str]]) -> None:
        mode = self.current_youtube_upload_mode()
        if self.platform == "youtube" and mode in {"one_video_many_channels", "many_videos_many_channels"}:
            target_rows = [
                row
                for row in range(self.mapping_table.rowCount())
                if not str(
                    (
                        self.mapping_table.item(row, MAP_STATUS).data(Qt.ItemDataRole.UserRole)
                        if self.mapping_table.item(row, MAP_STATUS)
                        else ""
                    )
                    or ""
                )
            ]
            if len(target_rows) < len(created_jobs):
                target_rows = list(range(self.mapping_table.rowCount()))
            for row, (job_id, _upload_job, status) in zip(target_rows, created_jobs, strict=False):
                status_item = self.mapping_table.item(row, MAP_STATUS)
                progress_item = self.mapping_table.item(row, MAP_PROGRESS)
                error_item = self.mapping_table.item(row, MAP_ERROR)
                link_item = self.mapping_table.item(row, MAP_LINK)
                if status_item:
                    status_item.setText(status)
                    status_item.setData(Qt.ItemDataRole.UserRole, job_id)
                if progress_item:
                    progress_item.setText("0%")
                if error_item:
                    error_item.setText("")
                if link_item:
                    link_item.setText("")
                    link_item.setToolTip("")
            self._refresh_mapping_filter_options()
            self._apply_mapping_filter()
        elif (
            self.platform == "youtube"
            and mode == "many_videos_one_channel"
            and self.fixed_schedule_table.rowCount() > 0
        ):
            for row, (_job_id, _upload_job, status) in enumerate(created_jobs):
                if row >= self.fixed_schedule_table.rowCount():
                    break
                status_item = self.fixed_schedule_table.item(row, 7)
                if status_item:
                    status_item.setText(status)

    def _sync_mapping_rows_from_jobs(self, jobs: list[dict[str, Any]] | None = None) -> None:
        if not hasattr(self, "mapping_table") or self.mapping_table.rowCount() <= 0:
            return
        job_rows = {
            str(job["id"]): job for job in (jobs or self.database.list_reup_jobs(platform=self.platform, limit=5000))
        }
        for row in range(self.mapping_table.rowCount()):
            status_item = self.mapping_table.item(row, MAP_STATUS)
            if not status_item:
                continue
            job_id = str(status_item.data(Qt.ItemDataRole.UserRole) or "")
            if not job_id:
                continue
            job = job_rows.get(job_id)
            if not job:
                continue
            status_item.setText(str(job.get("status") or ""))
            progress_item = self.mapping_table.item(row, MAP_PROGRESS)
            error_item = self.mapping_table.item(row, MAP_ERROR)
            link_item = self.mapping_table.item(row, MAP_LINK)
            if progress_item:
                progress_item.setText(f"{int(job.get('progress') or 0)}%")
            if error_item:
                error_item.setText(str(job.get("error_message") or ""))
            if link_item:
                link = str(job.get("publish_url") or job.get("remote_id") or "")
                link_item.setText(link)
                link_item.setToolTip(link)

    def reup_job_from_upload_job(self, upload_job: JobUpload, *, status: str) -> ReupJob:
        job = self.build_job(status=status)
        job.account_id = upload_job.account_id
        job.video_path = upload_job.video_path
        job.title = upload_job.title
        job.description = upload_job.description
        job.tags = normalize_tags(upload_job.tags)
        job.thumbnail_path = upload_job.thumbnail_path
        if self.platform == "youtube":
            job.privacy = upload_job.privacy
        job.schedule_time = upload_job.schedule_time.isoformat(timespec="minutes") if upload_job.schedule_time else ""
        job.status = status
        job.options["upload_job_id"] = upload_job.job_id
        job.options["timezone"] = upload_job.timezone
        if upload_job.schedule_time:
            job.options["fixed_schedule"] = True
        return job

    def _merged_tags(self) -> list[str]:
        tags = normalize_tags(self.tags_input.text())
        default_tags = normalize_tags(self.default_tags.text())
        return list(dict.fromkeys([*tags, *default_tags]))

    def _make_upload_job(
        self,
        *,
        video_path: str,
        account_id: str,
        title: str,
        description: str,
        tags: list[str] | str,
        thumbnail_path: str,
        schedule_time: datetime | None,
        privacy: str,
        status: str,
    ) -> JobUpload:
        if not account_id:
            raise ValueError("Chưa chọn tài khoản/kênh đăng.")
        if not video_path:
            raise ValueError("Chưa chọn video đầu vào.")
        if self.platform == "youtube":
            self._ensure_youtube_account_verified(account_id)
        if not title:
            title = Path(video_path).stem
        upload_status = "scheduled" if schedule_time and status != "uploading" else status
        return JobUpload(
            video_path=video_path,
            platform=self._upload_platform(),
            account_id=account_id,
            title=title,
            description=description,
            tags=normalize_tags(tags),
            thumbnail_path=thumbnail_path,
            schedule_time=schedule_time,
            timezone=str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")
            if hasattr(self, "fixed_schedule_timezone")
            else "Asia/Ho_Chi_Minh",
            privacy=self._upload_privacy(privacy),
            status=upload_status,
        )

    def _ensure_youtube_account_verified(self, account_id: str) -> None:
        verify_youtube_account(self.owner.account_manager, self.vault, account_id)

    def _job_upload_from_mapping_row(self, row: int, *, run_now: bool) -> JobUpload:
        video_item = self.mapping_table.item(row, MAP_VIDEO)
        account_item = self.mapping_table.item(row, MAP_CHANNEL)
        if not video_item or not account_item:
            raise ValueError(f"Dòng mapping {row + 1} thiếu video hoặc kênh.")
        schedule_text = (
            self.mapping_table.item(row, MAP_SCHEDULE).text() if self.mapping_table.item(row, MAP_SCHEDULE) else ""
        )
        privacy = str(
            (self.mapping_table.item(row, MAP_PRIVACY) or QTableWidgetItem()).data(Qt.ItemDataRole.UserRole)
            or (self.mapping_table.item(row, MAP_CHECK) or QTableWidgetItem()).data(Qt.ItemDataRole.UserRole)
            or self.privacy.currentData()
            or "private"
        )
        return self._make_upload_job(
            video_path=str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text()),
            account_id=str(account_item.data(Qt.ItemDataRole.UserRole) or account_item.text()),
            title=self.mapping_table.item(row, MAP_TITLE).text() if self.mapping_table.item(row, MAP_TITLE) else "",
            description=self.mapping_table.item(row, MAP_DESCRIPTION).text()
            if self.mapping_table.item(row, MAP_DESCRIPTION)
            else "",
            tags=self.mapping_table.item(row, MAP_TAGS).text() if self.mapping_table.item(row, MAP_TAGS) else "",
            thumbnail_path=str(
                self.mapping_table.item(row, MAP_THUMBNAIL).data(Qt.ItemDataRole.UserRole)
                or self.mapping_table.item(row, MAP_THUMBNAIL).text()
            )
            if self.mapping_table.item(row, MAP_THUMBNAIL)
            else "",
            schedule_time=None if run_now else self._parse_schedule_datetime(schedule_text),
            privacy=privacy,
            status="pending",
        )

    def _job_upload_from_fixed_schedule_row(self, row: int, *, run_now: bool, validate_past: bool) -> JobUpload:
        video_item = self.fixed_schedule_table.item(row, 1)
        account_item = self.fixed_schedule_table.item(row, 2)
        if not video_item or not account_item:
            raise ValueError(f"Dòng lịch {row + 1} thiếu video hoặc kênh.")
        schedule_text = self.fixed_schedule_table.item(row, 3).text() if self.fixed_schedule_table.item(row, 3) else ""
        schedule_at = None if run_now else self._parse_schedule_datetime(schedule_text)
        if not run_now and schedule_at is None:
            raise ValueError(f"Dòng lịch {row + 1} chưa có giờ đăng.")
        if validate_past and schedule_at:
            now = datetime.now(ZoneInfo(str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")))
            if schedule_at <= now:
                raise ValueError("Giờ đăng đã qua. Hãy chọn ĐĂng ngay nếu muốn upload ngay.")
        return self._make_upload_job(
            video_path=str(video_item.data(Qt.ItemDataRole.UserRole) or video_item.text()),
            account_id=str(account_item.data(Qt.ItemDataRole.UserRole) or account_item.text()),
            title=self.fixed_schedule_table.item(row, 4).text() if self.fixed_schedule_table.item(row, 4) else "",
            description=self.description_input.toPlainText(),
            tags=self.fixed_schedule_table.item(row, 5).text() if self.fixed_schedule_table.item(row, 5) else "",
            thumbnail_path=str(
                self.fixed_schedule_table.item(row, 6).data(Qt.ItemDataRole.UserRole)
                or self.fixed_schedule_table.item(row, 6).text()
            )
            if self.fixed_schedule_table.item(row, 6)
            else "",
            schedule_time=schedule_at,
            privacy=str(self.privacy.currentData() or "private"),
            status="pending",
        )

    def _parse_schedule_datetime(self, value: str) -> datetime | None:
        timezone_name = "Asia/Ho_Chi_Minh"
        if hasattr(self, "fixed_schedule_timezone"):
            timezone_name = str(self.fixed_schedule_timezone.currentData() or "Asia/Ho_Chi_Minh")
        return parse_schedule_datetime(value, timezone_name=timezone_name)

    def _upload_platform(self) -> str:
        return upload_platform(self.platform)

    def _upload_privacy(self, value: str) -> str:
        return upload_privacy(value)

    def refresh_accounts(self) -> None:
        current = self.selected_account_id() or self.account.currentText().strip()
        social_accounts = self.owner.cached_social_accounts(self.platform)
        social_ids = {account.id for account in social_accounts}
        legacy_accounts = [
            account_id for account_id in self.owner.cached_vault_accounts(self.platform) if account_id not in social_ids
        ]
        self.account.blockSignals(True)
        try:
            self.account.clear()
            for account in social_accounts:
                suffix = " | mặc định" if account.is_default else ""
                self.account.addItem(f"{account.display_name or account.public_id}{suffix}", account.id)
            for account_id in legacy_accounts:
                self.account.addItem(f"Manual: {account_id}", account_id)
            if not social_accounts and not legacy_accounts:
                self.account.addItem("Chưa có tài khoản - bấm Thêm tài khoản", "")
            index = self.account.findData(current)
            if index >= 0:
                self.account.setCurrentIndex(index)
            elif social_accounts:
                default_index = next((i for i, account in enumerate(social_accounts) if account.is_default), 0)
                self.account.setCurrentIndex(default_index)
            else:
                self.account.setEditText(current)
        finally:
            self.account.blockSignals(False)
        self._on_account_selection_changed()
        self.check_connected_account_button.setEnabled(bool(self.selected_account_id()))
        self.owner.update_config_summary()

    def refresh_history(self) -> None:
        jobs = self.owner.cached_reup_jobs(platform=self.platform)
        selected = self.selected_job_id()
        checked_ids = self._checked_job_ids()
        self.job_rows = {}
        self.history.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            job_id = str(job["id"])
            self.job_rows[job_id] = row
            check = QTableWidgetItem("")
            check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            # Preserve the user's checkbox selection across refreshes (queue
            # events refresh the table mid-upload; resetting would wipe the
            # boxes the user ticked for batch cancel/retry).
            check.setCheckState(Qt.CheckState.Checked if job_id in checked_ids else Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, job_id)
            self.history.setItem(row, 0, check)
            values = [
                str(job.get("status") or ""),
                _platform_label(str(job.get("platform") or "")),
                str(job.get("account_id") or ""),
                _format_time(float(job.get("updated_at") or 0)),
                str(job.get("file_action") or ""),
                str(job.get("error_message") or ""),
                str(job.get("remote_id") or job.get("publish_url") or ""),
            ]
            for col, value in zip([1, 2, 3, 4, 6, 7, 8], values, strict=True):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col == 1:
                    item.setData(Qt.ItemDataRole.UserRole, job_id)
                self.history.setItem(row, col, item)
            # Reuse the existing QProgressBar for this cell when possible so we
            # don't churn a fresh widget on every (debounced) refresh.
            progress = self.history.cellWidget(row, 5)
            if not isinstance(progress, QProgressBar):
                progress = QProgressBar()
                progress.setRange(0, 100)
                progress.setFormat("%p%")
                self.history.setCellWidget(row, 5, progress)
            progress.setValue(max(0, min(100, int(job.get("progress") or 0))))
            if selected == job_id:
                self.history.selectRow(row)
        self._sync_mapping_rows_from_jobs(jobs)
        self._update_current_status(jobs)

    def selected_job_id(self) -> str:
        row = self.history.currentRow()
        if row >= 0:
            item = self.history.item(row, 0) or self.history.item(row, 1)
            if item:
                value = item.data(Qt.ItemDataRole.UserRole)
                if value:
                    return str(value)
        for row_index in range(self.history.rowCount()):
            item = self.history.item(row_index, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                value = item.data(Qt.ItemDataRole.UserRole)
                if value:
                    return str(value)
        return ""

    def _checked_job_ids(self) -> set[str]:
        """Return the set of job ids whose history-row checkbox is checked."""
        checked: set[str] = set()
        for row in range(self.history.rowCount()):
            item = self.history.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                value = item.data(Qt.ItemDataRole.UserRole)
                if value:
                    checked.add(str(value))
        return checked

    def selected_or_pending_job_ids(self) -> list[str]:
        checked = [
            str(self.history.item(row, 0).data(Qt.ItemDataRole.UserRole))
            for row in range(self.history.rowCount())
            if self.history.item(row, 0)
            and self.history.item(row, 0).checkState() == Qt.CheckState.Checked
            and self.history.item(row, 0).data(Qt.ItemDataRole.UserRole)
        ]
        if checked:
            return checked
        return [
            str(job["id"])
            for job in self.database.list_reup_jobs(platform=self.platform, limit=500)
            if str(job.get("status") or "") in {"pending", "failed", "retrying", "waiting_schedule"}
        ]

    def show_selected_log(self) -> None:
        job_id = self.selected_job_id()
        if not job_id:
            return
        logs = self.database.list_reup_logs(job_id, limit=500)
        self.job_log.setPlainText(
            "\n".join(f"{_format_time(float(row.get('created_at') or 0))} | {row.get('message')}" for row in logs)
        )

    def append_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.job_log.appendPlainText(f"{stamp} | {message}")
        self.log_requested.emit(message)

    def set_running(self, running: bool) -> None:
        for button in (self.publish_now_button, self.queue_button, self.draft_button, self.run_queue_button):
            button.setEnabled(not running)
        for button in (
            self.ai_generate_button,
            self.ai_generate_bulk_button,
            self.ai_apply_button,
            self.ai_variant_channels_button,
            self.extract_thumbnail_frame_button,
            self.extract_thumbnail_suggestions_button,
            self.overlay_thumbnail_button,
        ):
            button.setEnabled(not running)
        self.cancel_button.setEnabled(True)
        if hasattr(self, "save_account_button") and self._account_worker is None:
            self._set_account_buttons_enabled(not running)

    def _update_current_status(self, jobs: list[dict[str, Any]]) -> None:
        current = next(
            (job for job in jobs if str(job.get("status") or "") in {"processing", "uploading", "retrying"}), None
        )
        if not current and jobs:
            current = jobs[0]
        if not current:
            self.current_progress.setValue(0)
            self.status_label.setText("Chưa upload")
            return
        progress = max(0, min(100, int(current.get("progress") or 0)))
        self.current_progress.setValue(progress)
        self.status_label.setText(
            f"{current.get('status')} | {Path(str(current.get('video_path') or '')).name} | {progress}%"
        )

    def config_summary_items(self) -> list[str]:
        account_id = self.selected_account_id()
        social = next(
            (
                account
                for account in self.owner.cached_social_accounts(self.platform)
                if account.id == account_id
            ),
            None,
        )
        account = self.vault.load_account(self.platform, account_id) if account_id else {}
        return [
            _platform_label(self.platform),
            str((social.display_name if social else "") or account.get("display_name") or account_id or "chưa kết nối"),
            str(self.privacy.currentData() or self.privacy.currentText()),
            str(self.ratio.currentData() or "source"),
            self.resolution.currentText(),
            f"CRF {self.crf.value()}",
        ]


ReupPlatformPane = ReupPlatformPageBase


def _reup_page_title(page_key: str, page: QWidget) -> str:
    if isinstance(page, ReupPlatformPageBase):
        return page.label
    titles = {
        "overview": "Tổng quan Reup",
        "campaign": "Chiến dịch đăng hàng loạt",
        "accounts": "Tài khoản / Kênh",
        "videos": "Kho video",
        "tiktok": "TikTok Upload Manager",
        "youtube-manager": "YouTube Upload Manager",
        "facebook-manager": "Facebook Upload Manager",
        "templates": "Mẫu metadata",
        "history": "Lịch sử / Log",
    }
    return titles.get(page_key, "Reup")
