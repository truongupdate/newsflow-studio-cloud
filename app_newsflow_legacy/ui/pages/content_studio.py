"""Content Studio page (Requirement 19).

File: app/ui/pages/content_studio.py
Purpose: Turn a selected news article into a video-ready script and asset set.
    The page has three columns: an article picker (eligible articles), a script
    panel (length selector + generated variant cards), and an
    asset panel (fetched visuals + template selector + "Create video draft").
    All generation runs on background workers so the UI never blocks (Req 19.6);
    confirming a script + assets persists a draft video for the Video Studio
    queue (Req 19.5).
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Protocol

from PySide6.QtCore import QModelIndex, QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import (
    DEFAULT_BATCH_THREADS,
    SCRIPT_DURATION_SECONDS,
    SCRIPT_WORD_RANGES,
    SETTINGS_CONTENT_THREADS,
    AssetOrigin,
    ContentJobStatus,
    ScriptDuration,
    category_display,
)
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.autonomous_video_workflow import (
    AutonomousVideoWorkflowOptions,
    AutonomousVideoWorkflowService,
)
from app_newsflow_legacy.services.content_job_service import BulkOp, ContentJobService
from app_newsflow_legacy.services.content_studio_service import (
    ContentStudioService,
    EligibleArticle,
    ScriptVariant,
)
from app_newsflow_legacy.services.render_service import RenderTemplate
from app_newsflow_legacy.services.visual_service import SelectedVisual
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.widgets.content_queue_table import ContentQueueTable
from app_newsflow_legacy.ui.widgets.content_queue_toolbar import ContentQueueToolbar
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_list_rows,
    checked_or_selected_list_rows,
    install_list_checkboxes,
    make_list_item_checkable,
    set_list_checkboxes,
)
from app_newsflow_legacy.workers.base_worker import AsyncWorker

logger = get_logger(__name__)

__all__ = ["ContentStudioPage"]

# Script length presets offered in the UI (value carried on the combo item).
_DURATIONS: tuple[tuple[str, ScriptDuration], ...] = (
    ("content_studio.duration_auto", ScriptDuration.AUTO),
    ("content_studio.duration_15", ScriptDuration.SHORT_15),
    ("content_studio.duration_30", ScriptDuration.MEDIUM_30),
    ("content_studio.duration_60", ScriptDuration.LONG_60),
    ("content_studio.duration_90", ScriptDuration.LONG_90),
    ("content_studio.duration_120", ScriptDuration.LONG_120),
    ("content_studio.duration_150", ScriptDuration.LONG_150),
    ("content_studio.duration_custom", ScriptDuration.CUSTOM),
)

_BATCH_VISUAL_MODES: tuple[tuple[str, str], ...] = (
    ("content_studio.batch_mode_article", "article"),
    ("content_studio.batch_mode_ai", "ai"),
    ("content_studio.batch_mode_ddgs", "ddgs"),
)

# Studio content should produce one current script, not a ranked set of variants.
_SCRIPT_VARIANT_COUNT = 1


def _duration_label(label_key: str, duration: ScriptDuration) -> str:
    """Build a dropdown label that shows the approximate word count.

    For concrete presets this appends the target word band (e.g.
    ``"60s (~125-180 words)"``) so the operator can see roughly how much script
    each length produces. Auto/Custom keep their plain label.

    Args:
        label_key: Translation key for the short label (e.g. ``"60s"``).
        duration: The associated :class:`ScriptDuration`.

    Returns:
        A display label, with a word-count hint for concrete presets.
    """
    base_label = tr(label_key)
    if duration in SCRIPT_DURATION_SECONDS:
        low, high = SCRIPT_WORD_RANGES[duration]
        return tr(
            "content_studio.duration_word_range",
            label=base_label,
            low=low,
            high=high,
        )
    return base_label


def _clamp_thread_count(value: object) -> int:
    """Clamp an arbitrary stored value into the 1..16 thread-count range.

    Used when restoring the persisted Content Studio thread count: a stored
    value outside the spin box range is pulled back to the nearest bound, and a
    missing/corrupt value falls back to :data:`DEFAULT_BATCH_THREADS` so the UI
    never sees an out-of-range or non-integer count.

    Args:
        value: The raw value read from settings (any type).

    Returns:
        An integer in ``1..16``.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return DEFAULT_BATCH_THREADS
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BATCH_THREADS
    return max(1, min(16, number))


class SettingsStore(Protocol):
    """Read/write port for persisted runtime settings.

    Structurally satisfied by ``SettingsManager``; mirrors the port used by
    :class:`~app.ui.pages.video_studio.VideoStudioPage` so the Content Studio
    page can persist its thread-count preference without a hard dependency.
    """

    async def get(self, key: str, default: Any = ...) -> Any:
        """Return a setting value or ``default`` when absent."""
        ...

    async def set(self, key: str, value: Any) -> None:
        """Persist a single setting value."""
        ...


class _WorkerUiRelay(QObject):
    """Forward worker signals through the page's GUI thread before touching UI."""

    finished = Signal(object)
    error = Signal(str)
    stopped = Signal()

    @Slot(object)
    def forward_finished(self, result: object) -> None:
        self.finished.emit(result)

    @Slot(str)
    def forward_error(self, message: str) -> None:
        self.error.emit(message)

    @Slot()
    def forward_stopped(self) -> None:
        self.stopped.emit()

class ContentStudioPage(BasePage):
    """Author scripts and assets from an article and create a video draft.

    Constructed with an optional :class:`ContentStudioService` so it renders
    (disabled) during early bring-up or in tests. :meth:`set_service` attaches
    the service, enabling the controls and loading eligible articles.
    """

    #: Emitted with an info status message suitable for a toast.
    status_message = Signal(str)
    #: Emitted with an error message suitable for an error toast.
    error_message = Signal(str)
    #: Emitted with the new draft video's id after a draft is created.
    draft_created = Signal(int)
    #: Emitted with Content Job ids to batch hand off to Video Studio.
    batch_content_handoff_requested = Signal(list)

    #: Emitted with the draft video id to trigger one-touch video generation.
    generate_video_requested = Signal(int)

    def __init__(
        self,
        *,
        service: ContentStudioService | None = None,
        provider_names: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the Content Studio page.

        Args:
            service: The content studio service; optional for bring-up/tests.
            provider_names: Ignored; Content Studio uses the Settings AI provider.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._service = service
        self._content_job_service: ContentJobService | None = None
        self._autonomous_workflow_service: AutonomousVideoWorkflowService | None = None
        self._settings: SettingsStore | None = None
        self._restoring_thread_count = False
        self._workers: list[Any] = []
        self._worker_relays: list[Any] = []
        self._articles: list[EligibleArticle] = []
        self._article_context_item: QListWidgetItem | None = None
        self._failed_script_article_ids: set[int] = set()
        self._failed_visual_article_ids: set[int] = set()
        self._variants: list[ScriptVariant] = []
        self._variants_article_id: int | None = None
        self._selected_visuals: list[Any] = []
        self._source_article_title = ""
        self._source_article_content = ""
        self._source_article_images: list[str] = []
        self._source_article_videos: list[str] = []
        self._visual_count = 0
        self._article_image_count = 0
        #: Article id whose detail/scripts are currently being loaded for the
        #: preview. Used to drop stale background results that resolve after the
        #: selection has moved on (which would otherwise show old content).
        self._preview_loading_article_id: int | None = None
        self._build_ui()
        self._set_enabled(service is not None)

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the static three-column widget tree."""
        self._heading = QLabel(tr("content_studio.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 4)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        self.content_layout.addWidget(self._heading)

        columns = QHBoxLayout()
        columns.setSpacing(16)
        columns.addLayout(self._build_article_column(), 2)
        columns.addLayout(self._build_script_column(), 3)
        columns.addLayout(self._build_asset_column(), 2)
        self.content_layout.addLayout(columns, 1)
        self._build_content_queue_section()

    def _build_content_queue_section(self) -> None:
        """Build the Content Job queue controls below the authoring columns.

        The queue body (toolbar + filter row + table) lives in a collapsible
        container so the operator can hide it and reclaim vertical space for the
        authoring columns via the header toggle button.
        """
        header_row = QHBoxLayout()
        self._lbl_content_queue = QLabel(tr("content_queue.title"))
        self._lbl_content_queue.setObjectName("GroupLabel")
        header_row.addWidget(self._lbl_content_queue)
        self.content_queue_status = QLabel(tr("content_queue.summary", total=0, completed=0))
        self.content_queue_status.setObjectName("Muted")
        header_row.addWidget(self.content_queue_status)
        header_row.addStretch(1)
        self.toggle_queue_button = QPushButton(tr("content_queue.hide"))
        self.toggle_queue_button.setObjectName("Ghost")
        self.toggle_queue_button.clicked.connect(self._on_toggle_queue)
        header_row.addWidget(self.toggle_queue_button)
        self.content_layout.addLayout(header_row)

        self._content_queue_body = QWidget()
        body = QVBoxLayout(self._content_queue_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        self.content_queue_toolbar = ContentQueueToolbar()
        self.content_queue_toolbar.refresh_requested.connect(self.refresh_content_queue)
        self.content_queue_toolbar.run_selected_requested.connect(
            self._on_run_content_selected
        )
        self.content_queue_toolbar.run_all_waiting_requested.connect(
            self._on_run_content_all_waiting
        )
        self.content_queue_toolbar.pause_selected_requested.connect(
            self._on_pause_content_selected
        )
        self.content_queue_toolbar.delete_selected_requested.connect(
            self._on_delete_content_selected
        )
        self.content_queue_toolbar.send_completed_selected_requested.connect(
            self._on_send_completed_selected
        )
        self.content_queue_toolbar.send_completed_all_requested.connect(self._on_send_completed_all)
        self.content_queue_toolbar.concurrency_spin.valueChanged.connect(
            self._on_thread_count_changed
        )
        self.content_queue_toolbar.concurrency_spin.valueChanged.connect(
            self._sync_batch_concurrency_spin
        )
        self.batch_concurrency_spin.valueChanged.connect(self._sync_queue_concurrency_spin)
        self._sync_batch_concurrency_spin(self.content_queue_toolbar.concurrency_spin.value())
        body.addWidget(self.content_queue_toolbar)

        queue_filter_row = QHBoxLayout()
        self.completed_only_checkbox = QCheckBox(tr("content_queue.completed_only"))
        self.completed_only_checkbox.toggled.connect(lambda _checked: self.refresh_content_queue())
        queue_filter_row.addWidget(self.completed_only_checkbox)
        queue_filter_row.addStretch(1)
        body.addLayout(queue_filter_row)

        self.content_queue = ContentQueueTable()
        body.addWidget(self.content_queue, 1)

        self.content_layout.addWidget(self._content_queue_body, 1)
        self._content_queue_body.setVisible(False)
        self.toggle_queue_button.setText(tr("content_queue.show"))

    def _on_toggle_queue(self) -> None:
        """Collapse or expand the Content Job queue section."""
        visible = not self._content_queue_body.isVisible()
        self._content_queue_body.setVisible(visible)
        self.toggle_queue_button.setText(
            tr("content_queue.hide") if visible else tr("content_queue.show")
        )

    def show_content_queue(self) -> None:
        """Expand the Content Job queue section for operator feedback."""
        self._content_queue_body.setVisible(True)
        self.toggle_queue_button.setText(tr("content_queue.hide"))

    def _build_article_column(self) -> QVBoxLayout:
        """Build the left column: search + article list + content preview."""
        column = QVBoxLayout()
        column.setSpacing(8)
        self._lbl_articles = QLabel(tr("content_studio.articles"))
        column.addWidget(self._lbl_articles)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("content_studio.search_placeholder"))
        self.search_edit.textChanged.connect(self._filter_articles)
        column.addWidget(self.search_edit)

        self.article_list = QListWidget()
        self.article_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        install_list_checkboxes(self.article_list)
        self.article_list.itemSelectionChanged.connect(self._on_article_selected)
        self.article_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.article_list.customContextMenuRequested.connect(self._show_article_context_menu)
        column.addWidget(self.article_list, 1)

        # Current content preview: generated script when selected, otherwise source.
        content_header = QHBoxLayout()
        self._lbl_content = QLabel(tr("content_studio.article_content"))
        content_header.addWidget(self._lbl_content)
        content_header.addStretch(1)
        self.word_count_label = QLabel("")
        self.word_count_label.setObjectName("Muted")
        content_header.addWidget(self.word_count_label)
        column.addLayout(content_header)
        self.article_content = QPlainTextEdit()
        self.article_content.setReadOnly(True)
        self.article_content.setPlaceholderText(tr("content_studio.select_article"))
        self.article_content.setMaximumHeight(150)
        column.addWidget(self.article_content)

        # Current image preview: selected visuals when present, otherwise source images.
        self._lbl_article_images = QLabel(tr("content_studio.article_images"))
        column.addWidget(self._lbl_article_images)
        self.article_images_list = QListWidget()
        self.article_images_list.setMaximumHeight(100)
        self.article_images_list.setToolTip(tr("content_studio.image_links_tip"))
        self.article_images_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.article_images_list.customContextMenuRequested.connect(
            self._show_current_image_menu
        )
        column.addWidget(self.article_images_list)

        # Current scraped videos: editorial video clips crawled from the source
        # article, shown beside the images so the operator sees what footage the
        # render can cut to.
        self._lbl_article_videos = QLabel(tr("content_studio.article_videos"))
        column.addWidget(self._lbl_article_videos)
        self.article_videos_list = QListWidget()
        self.article_videos_list.setMaximumHeight(80)
        self.article_videos_list.setToolTip(tr("content_studio.video_links_tip"))
        self.article_videos_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.article_videos_list.customContextMenuRequested.connect(
            self._show_current_video_menu
        )
        column.addWidget(self.article_videos_list)

        self.refresh_button = QPushButton(tr("content_studio.refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        column.addWidget(self.refresh_button)
        return column

    def _build_script_column(self) -> QVBoxLayout:
        """Build the middle column: controls + variant list."""
        column = QVBoxLayout()
        column.setSpacing(8)
        self._lbl_script = QLabel(tr("content_studio.script"))
        column.addWidget(self._lbl_script)

        controls = QHBoxLayout()
        self.duration_combo = QComboBox()
        for label, value in _DURATIONS:
            self.duration_combo.addItem(_duration_label(label, value), value)
        self.duration_combo.currentIndexChanged.connect(self._on_duration_changed)
        self.custom_seconds = QSpinBox()
        self.custom_seconds.setRange(5, 600)
        self.custom_seconds.setSuffix("s")
        self.custom_seconds.setValue(90)
        self.custom_seconds.setEnabled(False)
        controls.addWidget(QLabel(tr("content_studio.length")))
        controls.addWidget(self.duration_combo)
        controls.addWidget(self.custom_seconds)
        controls.addStretch(1)
        column.addLayout(controls)

        self.generate_button = QPushButton(tr("content_studio.generate"))
        self.generate_button.setObjectName("Primary")
        self.generate_button.clicked.connect(self._on_generate)
        column.addWidget(self.generate_button)

        self.variant_list = QListWidget()
        self.variant_list.itemSelectionChanged.connect(self._on_variant_selected)
        column.addWidget(self.variant_list)

        # Narration preview for the selected variant.
        self._lbl_narration = QLabel(tr("content_studio.narration"))
        column.addWidget(self._lbl_narration)
        self.narration_edit = QPlainTextEdit()
        self.narration_edit.setReadOnly(True)
        self.narration_edit.setPlaceholderText(tr("content_studio.select_variant"))
        column.addWidget(self.narration_edit, 1)

        # Caption display.
        self._lbl_caption = QLabel(tr("content_studio.caption"))
        column.addWidget(self._lbl_caption)
        self.caption_edit = QPlainTextEdit()
        self.caption_edit.setReadOnly(True)
        self.caption_edit.setMaximumHeight(60)
        column.addWidget(self.caption_edit)

        # Quality score label.
        self.quality_label = QLabel("")
        self.quality_label.setObjectName("QualityScore")
        column.addWidget(self.quality_label)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        column.addWidget(self.status_label)
        return column

    def _build_asset_column(self) -> QVBoxLayout:
        """Build the right column: visuals + template + create draft."""
        column = QVBoxLayout()
        column.setSpacing(8)
        self._lbl_assets = QLabel(tr("content_studio.assets"))
        column.addWidget(self._lbl_assets)

        self.fetch_button = QPushButton(tr("content_studio.fetch_article_visuals"))
        self.fetch_button.clicked.connect(self._on_fetch_visuals)
        column.addWidget(self.fetch_button)

        self.ai_image_button = QPushButton(tr("content_studio.ai_match_visuals"))
        self.ai_image_button.clicked.connect(self._on_ai_match_visuals)
        column.addWidget(self.ai_image_button)

        self.ddgs_image_button = QPushButton(tr("content_studio.ddgs_match_visuals"))
        self.ddgs_image_button.clicked.connect(self._on_ddgs_match_visuals)
        column.addWidget(self.ddgs_image_button)

        self.clear_visuals_button = QPushButton(tr("content_studio.clear_visuals"))
        self.clear_visuals_button.clicked.connect(self._on_clear_visuals)
        column.addWidget(self.clear_visuals_button)

        self._lbl_bulk_tools = QLabel(tr("content_studio.bulk_tools"))
        self._lbl_bulk_tools.setObjectName("GroupLabel")
        column.addWidget(self._lbl_bulk_tools)

        batch_source_row = QHBoxLayout()
        self._lbl_batch_visual_source = QLabel(tr("content_studio.batch_visual_source"))
        batch_source_row.addWidget(self._lbl_batch_visual_source)
        self.batch_visual_mode_combo = QComboBox()
        for label_key, value in _BATCH_VISUAL_MODES:
            self.batch_visual_mode_combo.addItem(tr(label_key), value)
        batch_source_row.addWidget(self.batch_visual_mode_combo, 1)
        column.addLayout(batch_source_row)

        batch_threads_row = QHBoxLayout()
        self._lbl_batch_threads = QLabel(tr("content_studio.batch_threads"))
        batch_threads_row.addWidget(self._lbl_batch_threads)
        self.batch_concurrency_spin = QSpinBox()
        self.batch_concurrency_spin.setRange(1, 16)
        self.batch_concurrency_spin.setValue(DEFAULT_BATCH_THREADS)
        self.batch_concurrency_spin.setMaximumWidth(64)
        self.batch_concurrency_spin.setToolTip(tr("content_queue.concurrency_tooltip"))
        batch_threads_row.addWidget(self.batch_concurrency_spin)
        batch_threads_row.addStretch(1)
        column.addLayout(batch_threads_row)

        self.batch_visuals_button = QPushButton(tr("content_studio.batch_fetch_visuals"))
        self.batch_visuals_button.clicked.connect(self._on_fetch_selected_articles_visuals)
        column.addWidget(self.batch_visuals_button)

        self.batch_draft_button = QPushButton(tr("content_studio.batch_create_drafts"))
        self.batch_draft_button.clicked.connect(self._on_create_selected_article_drafts)
        column.addWidget(self.batch_draft_button)

        self.auto_workflow_button = QPushButton(tr("content_studio.auto_produce_improve"))
        self.auto_workflow_button.clicked.connect(self._on_run_autonomous_workflow)
        column.addWidget(self.auto_workflow_button)

        self.asset_list = QListWidget()
        self.asset_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.asset_list.customContextMenuRequested.connect(self._show_asset_menu)
        self.asset_list.itemDoubleClicked.connect(self._open_asset_item)
        self.asset_list.setToolTip(tr("content_studio.asset_open_tip"))
        column.addWidget(self.asset_list, 1)

        template_row = QHBoxLayout()
        self.template_combo = QComboBox()
        for template in RenderTemplate:
            self.template_combo.addItem(template.value, template)
        template_row.addWidget(QLabel(tr("content_studio.template")))
        template_row.addWidget(self.template_combo)
        template_row.addStretch(1)
        column.addLayout(template_row)

        self.create_button = QPushButton(tr("content_studio.create_draft"))
        self.create_button.clicked.connect(self._on_create_draft)
        column.addWidget(self.create_button)

        return column

    # --- Service wiring ------------------------------------------------------

    def set_service(
        self, service: ContentStudioService, *, provider_names: list[str] | None = None
    ) -> None:
        """Attach the content studio service after construction.

        Args:
            service: The content studio service.
            provider_names: Ignored; Content Studio uses the Settings AI provider.
        """
        self._service = service
        self._set_enabled(True)
        if self.is_loaded:
            self.refresh()

    def set_content_job_service(self, service: ContentJobService) -> None:
        """Attach the Content Job service used by the embedded queue.

        Args:
            service: Content Job lifecycle/handoff service.
        """
        self._content_job_service = service
        if self.is_loaded:
            self.refresh_content_queue()

    def set_autonomous_workflow_service(
        self, service: AutonomousVideoWorkflowService
    ) -> None:
        """Attach the one-shot autonomous production workflow."""
        self._autonomous_workflow_service = service
        self.auto_workflow_button.setEnabled(True)

    def set_settings_manager(self, manager: SettingsStore) -> None:
        """Attach the settings store used to persist the thread count.

        Mirrors :meth:`VideoStudioPage.set_settings_manager`. When the page has
        already performed its first-show load, the stored thread count is
        restored immediately; otherwise it is restored lazily on first show.

        Args:
            manager: Async key/value settings store.
        """
        self._settings = manager
        if self.is_loaded:
            self._load_thread_count()

    def _set_enabled(self, enabled: bool) -> None:
        """Enable or disable the action buttons.

        Args:
            enabled: Whether the service is available.
        """
        self.refresh_button.setEnabled(enabled)
        self.generate_button.setEnabled(enabled)
        self.fetch_button.setEnabled(enabled)
        self.ai_image_button.setEnabled(enabled)
        self.ddgs_image_button.setEnabled(enabled)
        self.clear_visuals_button.setEnabled(enabled)
        self.batch_visual_mode_combo.setEnabled(enabled)
        self.batch_concurrency_spin.setEnabled(enabled)
        self.batch_visuals_button.setEnabled(enabled)
        self.batch_draft_button.setEnabled(enabled)
        self.auto_workflow_button.setEnabled(self._autonomous_workflow_service is not None)
        self.create_button.setEnabled(enabled)

    def retranslate_ui(self) -> None:
        """Update labels/placeholders/buttons in the active language."""
        self._heading.setText(tr("content_studio.title"))
        self._lbl_articles.setText(tr("content_studio.articles"))
        self._lbl_script.setText(tr("content_studio.script"))
        self._lbl_assets.setText(tr("content_studio.assets"))
        self._lbl_content.setText(tr("content_studio.article_content"))
        self.article_content.setPlaceholderText(tr("content_studio.select_article"))
        self._lbl_article_images.setText(tr("content_studio.article_images"))
        self.article_images_list.setToolTip(tr("content_studio.image_links_tip"))
        self._lbl_article_videos.setText(tr("content_studio.article_videos"))
        self.article_videos_list.setToolTip(tr("content_studio.video_links_tip"))
        self._lbl_narration.setText(tr("content_studio.narration"))
        self.narration_edit.setPlaceholderText(tr("content_studio.select_variant"))
        self._lbl_caption.setText(tr("content_studio.caption"))
        self.search_edit.setPlaceholderText(tr("content_studio.search_placeholder"))
        self.refresh_button.setText(tr("content_studio.refresh"))
        self.generate_button.setText(tr("content_studio.generate"))
        self.fetch_button.setText(tr("content_studio.fetch_article_visuals"))
        self.ai_image_button.setText(tr("content_studio.ai_match_visuals"))
        self.ddgs_image_button.setText(tr("content_studio.ddgs_match_visuals"))
        self.clear_visuals_button.setText(tr("content_studio.clear_visuals"))
        self._lbl_bulk_tools.setText(tr("content_studio.bulk_tools"))
        self._lbl_batch_visual_source.setText(tr("content_studio.batch_visual_source"))
        self._lbl_batch_threads.setText(tr("content_studio.batch_threads"))
        self.batch_concurrency_spin.setToolTip(tr("content_queue.concurrency_tooltip"))
        for index, (label_key, duration) in enumerate(_DURATIONS):
            if index < self.duration_combo.count():
                self.duration_combo.setItemText(index, _duration_label(label_key, duration))
        for index, (label_key, _value) in enumerate(_BATCH_VISUAL_MODES):
            self.batch_visual_mode_combo.setItemText(index, tr(label_key))
        self.batch_visuals_button.setText(tr("content_studio.batch_fetch_visuals"))
        self.batch_draft_button.setText(tr("content_studio.batch_create_drafts"))
        self.auto_workflow_button.setText(tr("content_studio.auto_produce_improve"))
        self.create_button.setText(tr("content_studio.create_draft"))
        self._lbl_content_queue.setText(tr("content_queue.title"))
        queue_visible = self._content_queue_body.isVisible()
        self.toggle_queue_button.setText(
            tr("content_queue.hide") if queue_visible else tr("content_queue.show")
        )
        self.content_queue_toolbar.retranslate_ui()
        self.content_queue.retranslate_ui()

    def set_default_duration(self, duration: str) -> None:
        """Pre-select a default script duration from settings."""
        try:
            target = ScriptDuration(duration)
        except ValueError:
            return
        for index in range(self.duration_combo.count()):
            if self.duration_combo.itemData(index) == target:
                self.duration_combo.setCurrentIndex(index)
                self._on_duration_changed()
                return

    def set_image_source(self, _image_source: str) -> None:
        """Compatibility hook for shared Auto Content settings."""

    def set_auto_generate(self, _enabled: bool) -> None:
        """Compatibility hook; Content Studio generation remains explicit."""

    def _on_duration_changed(self) -> None:
        """Show custom seconds only for custom-length generation."""
        self.custom_seconds.setEnabled(self.duration_combo.currentData() == ScriptDuration.CUSTOM)

    def _selected_script_duration(self) -> ScriptDuration:
        """Return the currently selected script duration, falling back safely."""
        duration = self.duration_combo.currentData()
        if isinstance(duration, ScriptDuration):
            return duration
        try:
            return ScriptDuration(str(duration))
        except ValueError:
            return ScriptDuration.MEDIUM_30

    def _selected_target_seconds(
        self,
        *,
        custom_only: bool = False,
        duration: ScriptDuration | None = None,
    ) -> int | None:
        """Return selected seconds for custom/preset draft creation."""
        duration = duration or self._selected_script_duration()
        if duration == ScriptDuration.CUSTOM:
            return int(self.custom_seconds.value())
        if custom_only:
            return None
        return SCRIPT_DURATION_SECONDS.get(duration)

    # --- Lifecycle -----------------------------------------------------------

    def on_first_show(self) -> None:
        """Lazily load eligible articles on first display (Req 15.7)."""
        self.refresh()
        self.refresh_content_queue()
        self._load_thread_count()

    def refresh_content_queue(self) -> None:
        """Reload Content Jobs into the embedded queue table."""
        if self._content_job_service is None:
            return
        service = self._content_job_service
        status = ContentJobStatus.COMPLETED if self.completed_only_checkbox.isChecked() else None

        def factory(_progress: Any) -> Any:
            return service.list_items(status=status, limit=100)

        self._run(factory, self._apply_content_jobs, self.error_message.emit)

    def _apply_content_jobs(self, jobs: object) -> None:
        """Populate the embedded Content Job queue."""
        items = jobs if isinstance(jobs, list) else []
        self.content_queue.set_items(items)
        completed = sum(
            1 for job in items if getattr(job, "status", None) == ContentJobStatus.COMPLETED
        )
        self.content_queue_status.setText(
            tr("content_queue.summary", total=len(items), completed=completed)
        )

    def _queue_concurrency(self) -> int:
        """Return the selected Content Job concurrency limit."""
        return int(self.content_queue_toolbar.concurrency_spin.value())

    def _sync_queue_concurrency_spin(self, value: int) -> None:
        """Mirror the visible batch spinner into the shared queue spinner."""
        if not hasattr(self, "content_queue_toolbar"):
            return
        self.content_queue_toolbar.concurrency_spin.setValue(value)

    def _sync_batch_concurrency_spin(self, value: int) -> None:
        """Mirror the shared queue spinner into the visible batch spinner."""
        if not hasattr(self, "batch_concurrency_spin"):
            return
        blocked = self.batch_concurrency_spin.blockSignals(True)
        try:
            self.batch_concurrency_spin.setValue(value)
        finally:
            self.batch_concurrency_spin.blockSignals(blocked)

    # --- Thread-count persistence -------------------------------------------

    def _load_thread_count(self) -> None:
        """Restore the persisted Content Studio thread count in the background.

        Reads :data:`SETTINGS_CONTENT_THREADS` (defaulting to
        :data:`DEFAULT_BATCH_THREADS`) on a background worker so first-show is
        never blocked, then applies the clamped value to the toolbar spin box.
        A read failure logs and leaves the spin box at its default (Req 6.5).
        """
        if self._settings is None:
            return
        settings = self._settings

        async def _get(_progress: Any) -> object:
            return await settings.get(SETTINGS_CONTENT_THREADS, DEFAULT_BATCH_THREADS)

        self._run(_get, self._apply_thread_count, self._on_thread_count_load_error)

    def _apply_thread_count(self, value: object) -> None:
        """Apply a restored thread count to the spin box without auto-saving.

        Signals are blocked while setting the value so the programmatic restore
        does not trigger :meth:`_on_thread_count_changed` and immediately write
        the value straight back to storage.

        Args:
            value: The raw value read from settings.
        """
        spin = self.content_queue_toolbar.concurrency_spin
        self._restoring_thread_count = True
        blocked = spin.blockSignals(True)
        try:
            spin.setValue(_clamp_thread_count(value))
            self._sync_batch_concurrency_spin(spin.value())
        finally:
            spin.blockSignals(blocked)
            self._restoring_thread_count = False

    def _on_thread_count_load_error(self, message: str) -> None:
        """Log a thread-count read failure and keep the default (Req 6.5)."""
        logger.warning("Content Studio: thread count load failed: %s", message)

    def _on_thread_count_changed(self, value: int) -> None:
        """Persist the operator's new thread count on a background worker.

        Skips the write while a restore is in progress (the restored value is
        already what storage holds) so a load does not echo straight back.

        Args:
            value: The new spin box value (already constrained to 1..16).
        """
        if self._restoring_thread_count or self._settings is None:
            return
        settings = self._settings
        clamped = _clamp_thread_count(value)

        async def _set(_progress: Any) -> object:
            await settings.set(SETTINGS_CONTENT_THREADS, clamped)
            return None

        self._run(_set, lambda _result: None, self._on_thread_count_save_error)

    def _on_thread_count_save_error(self, message: str) -> None:
        """Log a thread-count write failure without disrupting the UI (Req 6.5)."""
        logger.warning("Content Studio: thread count save failed: %s", message)


    def _on_run_content_selected(self) -> None:
        """Run selected Content Jobs through the AI content pipeline."""
        selected_ids = self.content_queue.selected_job_ids()
        if not selected_ids:
            self.status_message.emit(tr("content_queue.select_jobs"))
            return
        self._run_content_job_ids(selected_ids)

    def _on_run_content_all_waiting(self) -> None:
        """Load all waiting jobs and process them with bounded concurrency."""
        if self._content_job_service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        service = self._content_job_service
        concurrency = self._queue_concurrency()

        async def _run_waiting() -> object:
            jobs = await service.list_items(status=ContentJobStatus.WAITING, limit=500)
            ids = [int(getattr(job, "id", 0) or 0) for job in jobs]
            ids = [job_id for job_id in ids if job_id > 0]
            if not ids:
                return SimpleNamespace(
                    completed_job_ids=[], failed_job_ids=[], skipped_job_ids=[]
                )
            return await service.run_many(ids, max_concurrent=concurrency)

        self._run(lambda _progress: _run_waiting(), self._on_content_run_finished)

    def _run_content_job_ids(self, job_ids: list[int]) -> None:
        """Run specific Content Job ids with the selected concurrency limit."""
        if self._content_job_service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        service = self._content_job_service
        concurrency = self._queue_concurrency()

        def factory(_progress: Any) -> Any:
            return service.run_many(job_ids, max_concurrent=concurrency)

        self._run(factory, self._on_content_run_finished, self.error_message.emit)

    def _on_content_run_finished(self, outcome: object) -> None:
        """Report a completed Content Job batch and refresh the queue."""
        done = len(getattr(outcome, "completed_job_ids", []) or [])
        failed = len(getattr(outcome, "failed_job_ids", []) or [])
        skipped = len(getattr(outcome, "skipped_job_ids", []) or [])
        self.status_message.emit(
            tr("content_queue.run_finished", done=done, failed=failed, skipped=skipped)
        )
        self.refresh_content_queue()

    def _on_pause_content_selected(self) -> None:
        """Pause selected running Content Jobs."""
        self._run_content_bulk(BulkOp.PAUSE_SELECTED)

    def _on_delete_content_selected(self) -> None:
        """Delete selected Content Jobs from the queue."""
        self._run_content_bulk(BulkOp.DELETE_SELECTED)

    def _run_content_bulk(self, op: BulkOp) -> None:
        """Run a selected Content Job bulk operation and refresh the queue."""
        if self._content_job_service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        selected_ids = self.content_queue.selected_job_ids()
        if not selected_ids:
            self.status_message.emit(tr("content_queue.select_jobs"))
            return
        service = self._content_job_service

        def factory(_progress: Any) -> Any:
            return service.bulk(op, selected_ids)

        def on_finished(count: object) -> None:
            self.status_message.emit(tr("content_queue.bulk_done", count=int(count or 0)))
            self.refresh_content_queue()

        self._run(factory, on_finished, self.error_message.emit)

    def _on_send_completed_selected(self) -> None:
        """Request batch handoff for selected completed queue jobs."""
        selected_ids = self.content_queue.selected_job_ids()
        if not selected_ids:
            self.status_message.emit(tr("content_queue.select_jobs"))
            return
        self.batch_content_handoff_requested.emit(selected_ids)

    def _on_send_completed_all(self) -> None:
        """Load all completed jobs and request batch handoff for them."""
        if self._content_job_service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        service = self._content_job_service

        def factory(_progress: Any) -> Any:
            return service.list_items(status=ContentJobStatus.COMPLETED, limit=500)

        self._run(factory, self._emit_completed_job_ids, self.error_message.emit)

    def _emit_completed_job_ids(self, jobs: object) -> None:
        """Emit ids for completed Content Job items."""
        if not isinstance(jobs, list):
            self.status_message.emit(tr("content_queue.no_completed_jobs"))
            return
        ids = [
            int(getattr(job, "id", 0) or 0)
            for job in jobs
            if getattr(job, "status", None) == ContentJobStatus.COMPLETED
        ]
        ids = [job_id for job_id in ids if job_id > 0]
        if not ids:
            self.status_message.emit(tr("content_queue.no_completed_jobs"))
            return
        self.batch_content_handoff_requested.emit(ids)

    def _autonomous_workflow_options(self) -> AutonomousVideoWorkflowOptions:
        """Build workflow options from the current Studio controls."""
        template = self.template_combo.currentData()
        if isinstance(template, RenderTemplate):
            template_value = template.value
        else:
            template_value = str(template or RenderTemplate.TIKTOK_NEWS.value)
        return AutonomousVideoWorkflowOptions(
            duration=self._selected_script_duration().value,
            template=template_value,
            max_content_concurrent=self._queue_concurrency(),
            max_quality_rounds=3,
            max_workflow_iterations=3,
        )

    def _on_run_autonomous_workflow(self) -> None:
        """Run crawl/script/image/draft/render/review as one workflow."""
        if self._autonomous_workflow_service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        service = self._autonomous_workflow_service
        options = self._autonomous_workflow_options()
        article_ids = self.selected_article_ids()
        self.auto_workflow_button.setEnabled(False)
        if article_ids:
            self.status_message.emit(
                tr(
                    "content_studio.autonomous_workflow_started_selected",
                    count=len(article_ids),
                )
            )

            def factory(_progress: Any) -> Any:
                run_until_ready = getattr(service, "run_until_ready_from_articles", None)
                if callable(run_until_ready):
                    return run_until_ready(article_ids, options=options)
                return service.run_from_articles(article_ids, options=options)
        else:
            self.status_message.emit(tr("content_studio.autonomous_workflow_started_crawl"))

            def factory(_progress: Any) -> Any:
                run_until_ready = getattr(service, "run_until_ready_from_crawl", None)
                if callable(run_until_ready):
                    return run_until_ready(options=options)
                return service.run_from_crawl(options=options)

        self._run(
            factory,
            self._on_autonomous_workflow_finished,
            self._on_autonomous_workflow_error,
        )

    def _on_autonomous_workflow_finished(self, outcome: object) -> None:
        """Summarize a finished autonomous workflow for the operator."""
        self.auto_workflow_button.setEnabled(self._autonomous_workflow_service is not None)
        articles = len(getattr(outcome, "crawled_article_ids", []) or [])
        jobs = len(getattr(outcome, "content_job_ids", []) or [])
        drafts = len(getattr(outcome, "draft_video_ids", []) or [])
        ready = len(getattr(outcome, "publish_ready_video_ids", []) or [])
        improve = len(getattr(outcome, "needs_improvement_video_ids", []) or [])
        failed = len(getattr(outcome, "render_failed_video_ids", []) or [])
        message = tr(
            "content_studio.autonomous_workflow_finished",
            articles=articles,
            jobs=jobs,
            drafts=drafts,
            ready=ready,
            improve=improve,
            failed=failed,
        )
        self.status_label.setText(message)
        self.status_message.emit(message)
        self.refresh_content_queue()
        errors = list(getattr(outcome, "errors", []) or [])
        if errors:
            self.error_message.emit("; ".join(str(error) for error in errors[:3]))

    def _on_autonomous_workflow_error(self, message: str) -> None:
        """Re-enable the autonomous workflow action after a worker error."""
        self.auto_workflow_button.setEnabled(self._autonomous_workflow_service is not None)
        self.error_message.emit(message)

    def refresh(self) -> None:
        """Reload eligible articles from the service on a background worker."""
        if self._service is None:
            return
        logger.info("Content Studio: refreshing eligible articles...")
        service = self._service

        def factory(_progress: Any) -> Any:
            return service.list_eligible_articles()

        self._run(factory, self._apply_articles)

    def load_article_by_id(self, article_id: int) -> None:
        """Load and select a source article by id.

        This is the target for the News Feed Rewrite action. It keeps the user
        in the single Content Studio workspace, with the selected article ready
        for script generation.

        Args:
            article_id: The article to select and preview.
        """
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        service = self._service
        self.status_label.setText(tr("content_studio.loading_article"))

        def factory(_progress: Any) -> Any:
            return service.get_article_detail(article_id)

        self._run(factory, self._apply_rewrite_article, self.error_message.emit)

    def _apply_rewrite_article(self, detail: object) -> None:
        """Select and preview the article loaded from a Rewrite action."""
        if detail is None:
            self.status_label.setText("")
            self.status_message.emit(tr("content_studio.select_article"))
            return
        article = _eligible_article_from_detail(detail)
        if article.id <= 0:
            self.status_label.setText("")
            self.status_message.emit(tr("content_studio.select_article"))
            return
        self._upsert_article(article)
        self.search_edit.clear()
        self._filter_articles()
        self._select_article_id(article.id)
        self._apply_article_detail(detail)
        self.status_label.setText("")
        self.status_message.emit(tr("content_studio.article_loaded", title=article.title))

    # --- Article selection ---------------------------------------------------

    def _apply_articles(self, articles: object) -> None:
        """Populate the article list from loaded eligible articles."""
        self._articles = (
            [a for a in articles if isinstance(a, EligibleArticle)]
            if (isinstance(articles, list))
            else []
        )
        self._filter_articles()
        self.status_message.emit(tr("content_studio.loaded_articles", count=len(self._articles)))

    def _filter_articles(self) -> None:
        """Rebuild the visible article list applying the search filter."""
        query = self.search_edit.text().strip().lower()
        self._article_context_item = None
        self.article_list.clear()
        for article in self._articles:
            if query and query not in article.title.lower():
                continue
            badge = self._script_status_badge(article)
            label = f"{badge}{article.title} - {article.source_name}"
            item = QListWidgetItem(label)
            make_list_item_checkable(item)
            item.setData(Qt.ItemDataRole.UserRole, article.id)
            tooltip = self._script_status_tooltip(article)
            if tooltip:
                item.setToolTip(tooltip)
            self.article_list.addItem(item)

    def _effective_script_status(self, article: EligibleArticle) -> str:
        """Return the script status to display, honoring batch failures.

        A failure recorded for the current session takes precedence over the
        persisted state so a just-failed article is flagged even though no
        script row was written.
        """
        if article.id in self._failed_script_article_ids:
            return "failed"
        return getattr(article, "script_status", "unknown") or "unknown"

    def _effective_visual_status(self, article: EligibleArticle) -> str:
        """Return the selected-image status to display, honoring failures."""
        if article.id in self._failed_visual_article_ids:
            return "failed"
        return getattr(article, "visual_status", "unknown") or "unknown"

    @staticmethod
    def _status_marker(status: str, *, ok_value: str) -> str:
        """Map a stored status into a compact list marker."""
        if status == ok_value:
            return "OK"
        if status == "failed":
            return "X"
        return "--"

    def _script_status_badge(self, article: EligibleArticle) -> str:
        """Return a compact leading marker for script and image status."""
        script = self._status_marker(
            self._effective_script_status(article), ok_value="scripted"
        )
        visual = self._status_marker(
            self._effective_visual_status(article), ok_value="ready"
        )
        return f"[K:{script} A:{visual}] "

    def _script_status_tooltip(self, article: EligibleArticle) -> str:
        """Return a localized tooltip describing script and image status."""
        script_keys = {
            "scripted": "content_studio.script_status_scripted",
            "failed": "content_studio.script_status_failed",
            "none": "content_studio.script_status_none",
        }
        visual_keys = {
            "ready": "content_studio.visual_status_ready",
            "failed": "content_studio.visual_status_failed",
            "none": "content_studio.visual_status_none",
        }
        parts: list[str] = []
        script_key = script_keys.get(self._effective_script_status(article))
        visual_key = visual_keys.get(self._effective_visual_status(article))
        if script_key:
            parts.append(tr(script_key))
        if visual_key:
            parts.append(tr(visual_key))
        return "\n".join(parts)

    def _upsert_article(self, article: EligibleArticle) -> None:
        """Insert or replace an article in the in-memory article list."""
        self._articles = [a for a in self._articles if a.id != article.id]
        self._articles.insert(0, article)

    def _select_article_id(self, article_id: int) -> None:
        """Select a visible article row by id."""
        for row in range(self.article_list.count()):
            item = self.article_list.item(row)
            if item is None:
                continue
            if item.data(Qt.ItemDataRole.UserRole) == article_id:
                self.article_list.setCurrentRow(row)
                return

    def _article_title_for_id(self, article_id: int | None) -> str:
        """Return the loaded article title for a preview id, if available."""
        if article_id is None:
            return ""
        for article in self._articles:
            if article.id == article_id:
                return str(article.title or "").strip()
        return ""

    def selected_article_id(self) -> int | None:
        """Return the id of the currently selected article, if any."""
        item = self.article_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return int(value) if value is not None else None

    def selected_article_ids(self) -> list[int]:
        """Return selected article ids in visible list order."""
        ids: list[int] = []
        seen: set[int] = set()
        for row in checked_or_selected_list_rows(self.article_list):
            item = self.article_list.item(row)
            if item is None:
                continue
            value = item.data(Qt.ItemDataRole.UserRole)
            try:
                article_id = int(value)
            except (TypeError, ValueError):
                continue
            if article_id > 0 and article_id not in seen:
                ids.append(article_id)
                seen.add(article_id)
        if ids:
            return ids
        single = self.selected_article_id()
        return [single] if single is not None else []

    def _preview_article_id(self) -> int | None:
        """Return the article whose content/images drive the "current" preview.

        The preview follows the highlighted row first so a normal click shows
        that article's title/content immediately. Checked rows still drive batch
        operations; they are only used as a fallback when there is no current
        highlighted row.

        Returns:
            The article id driving the preview, or ``None`` when no row is
            selected or checked.
        """
        current = self.article_list.currentRow()
        if current >= 0:
            item = self.article_list.item(current)
            if item is not None:
                value = item.data(Qt.ItemDataRole.UserRole)
                try:
                    article_id = int(value)
                except (TypeError, ValueError):
                    article_id = 0
                if article_id > 0:
                    return article_id
        checked = checked_list_rows(self.article_list)
        if not checked:
            return None
        row = checked[-1]
        item = self.article_list.item(row)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return int(value) if value is not None else None

    def _on_article_selected(self) -> None:
        """Load article content and images when the selection changes."""
        self.variant_list.clear()
        self.asset_list.clear()
        self._variants = []
        self._variants_article_id = None
        self._selected_visuals = []
        self._source_article_title = ""
        self._source_article_content = ""
        self._source_article_images = []
        self._source_article_videos = []
        self._visual_count = 0
        self._article_image_count = 0
        self.narration_edit.clear()
        self.caption_edit.clear()
        self.quality_label.setText("")
        self._refresh_current_content_preview()
        self._refresh_current_images_preview()
        self._refresh_current_videos_preview()
        # Load article detail (content + images) in background. The preview
        # follows the checked article(s): nothing checked → nothing to preview.
        article_id = self._preview_article_id()
        self._preview_loading_article_id = article_id
        if article_id is None or self._service is None:
            return
        service = self._service
        get_detail = getattr(service, "get_article_detail", None)
        if callable(get_detail):
            def factory(_progress: Any) -> Any:
                return get_detail(article_id)

            self._run(
                factory,
                lambda detail: self._apply_article_detail(detail, article_id=article_id),
                self._on_detail_error,
            )

        list_scripts = getattr(service, "list_script_variants", None)
        if callable(list_scripts):
            def script_factory(_progress: Any) -> Any:
                return list_scripts(article_id=article_id)

            self._run(
                script_factory,
                lambda variants: self._apply_variants(variants, article_id=article_id),
                self._on_scripts_load_error,
            )

    def _on_scripts_load_error(self, message: str) -> None:
        """Ignore persisted script load failures without disrupting article preview."""
        logger.warning("Content Studio: script preview load failed: %s", message)

    def _set_word_count(self, content: str) -> None:
        """Show the current content word count next to its heading.

        Args:
            content: The article content; empty clears the label.
        """
        text = content.strip()
        if not text:
            self.word_count_label.setText("")
            return
        count = len(text.split())
        self.word_count_label.setText(tr("content_studio.word_count", count=count))

    def _apply_article_detail(self, detail: object, *, article_id: int | None = None) -> None:
        """Store source detail and refresh the current preview fallback.

        Args:
            detail: The loaded article detail (content + images), or ``None``.
            article_id: The article this load was started for. When it no longer
                matches the article currently driving the preview, the result is
                stale (the user moved on) and is dropped so old content does not
                flash in.
        """
        if article_id is not None and article_id != self._preview_article_id():
            return
        if detail is None:
            self._source_article_title = ""
            self._source_article_content = ""
            self._source_article_images = []
            self._source_article_videos = []
            self._article_image_count = 0
            self._refresh_current_content_preview()
            self._refresh_current_images_preview()
            self._refresh_current_videos_preview()
            return
        title = getattr(detail, "title", "") or self._article_title_for_id(article_id)
        content = getattr(detail, "content", "") or getattr(detail, "summary", "") or ""
        self._source_article_title = str(title).strip()
        self._source_article_content = str(content).strip()
        images = getattr(detail, "images", []) or []
        valid_images = [img for img in images if isinstance(img, str) and img.strip()]
        self._source_article_images = [img.strip() for img in valid_images]
        self._article_image_count = len(valid_images)
        videos = getattr(detail, "video_urls", []) or []
        self._source_article_videos = [
            vid.strip() for vid in videos if isinstance(vid, str) and vid.strip()
        ]
        if not self._selected_visuals:
            self._selected_visuals = self._merge_source_into_visuals(
                self._visual_assets_from_detail(detail)
            )
            self._rebuild_asset_list()
        self._refresh_current_content_preview()
        self._refresh_current_images_preview()
        self._refresh_current_videos_preview()

    def _merge_source_into_visuals(self, visuals: list[Any]) -> list[Any]:
        """Return the article's own scraped images plus ``visuals``, de-duplicated.

        Seeding the source images as ARTICLE-origin selections means a later
        DDGS/AI fetch *accumulates* onto them instead of replacing them (the
        article images were previously only a fallback that vanished the moment
        any web/AI image was added).
        """
        merged: list[Any] = list(visuals)
        seen = {key for visual in merged if (key := self._visual_target(visual))}
        for url in self._source_article_images:
            if url in seen:
                continue
            merged.append(SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url))
            seen.add(url)
        return merged

    def _visual_assets_from_detail(self, detail: object) -> list[Any]:
        """Return persisted visual assets loaded with an article detail."""
        raw_assets = getattr(detail, "assets", []) or []
        if not isinstance(raw_assets, list | tuple):
            return []
        visuals: list[Any] = []
        seen: set[str] = set()
        for asset in raw_assets:
            target = self._visual_target(asset)
            if not target or target in seen:
                continue
            media_type = str(getattr(asset, "type", "image") or "image").lower()
            if media_type not in {"image", "video"}:
                continue
            seen.add(target)
            visuals.append(asset)
        return visuals

    def _refresh_current_content_preview(self) -> None:
        """Render the script currently used for the draft, falling back to source."""
        variant = self.selected_variant()
        source_parts = [
            part
            for part in (self._source_article_title, self._source_article_content)
            if part.strip()
        ]
        source_text = "\n\n".join(source_parts)
        content = variant.narration if variant is not None else source_text
        self.article_content.setPlainText(content)
        self._set_word_count(content)

    def _current_image_targets(self) -> list[str]:
        """Return selected visual targets, falling back to source image URLs."""
        selected = [
            target
            for visual in self._selected_visuals
            if (target := self._visual_target(visual))
        ]
        return selected if selected else list(self._source_article_images)

    def _refresh_current_images_preview(self) -> None:
        """Render image links currently used for the draft preview."""
        self.article_images_list.clear()
        targets = self._current_image_targets()
        if not targets:
            self.article_images_list.addItem(QListWidgetItem(tr("content_studio.no_images")))
            return
        for target in targets:
            item = QListWidgetItem(target)
            item.setToolTip(target)
            item.setData(Qt.ItemDataRole.UserRole, target)
            self.article_images_list.addItem(item)

    def _refresh_current_videos_preview(self) -> None:
        """Render the scraped article video clips used for this draft."""
        self.article_videos_list.clear()
        if not self._source_article_videos:
            self.article_videos_list.addItem(
                QListWidgetItem(tr("content_studio.no_videos"))
            )
            return
        for target in self._source_article_videos:
            item = QListWidgetItem(target)
            item.setToolTip(target)
            item.setData(Qt.ItemDataRole.UserRole, target)
            self.article_videos_list.addItem(item)

    def _on_detail_error(self, message: str) -> None:
        """Handle article detail load failure silently."""
        self._source_article_title = ""
        self._source_article_content = ""
        self._source_article_images = []
        self._source_article_videos = []
        self._article_image_count = 0
        self._refresh_current_content_preview()
        self._refresh_current_images_preview()
        self._refresh_current_videos_preview()

    # --- Right-click "select by criteria" menu --------------------------------

    def _show_article_context_menu(self, pos: Any) -> None:
        """Show a right-click menu to select articles by criteria.

        The menu offers "Select by" with submenus for Source, Category, and
        Language. Each submenu lists the distinct values currently loaded with
        their counts. Clicking a value selects all matching articles.

        Args:
            pos: The click position in the list widget's viewport coordinates.
        """
        if not self._articles:
            return

        self._article_context_item = self.article_list.itemAt(pos)
        menu = QMenu(self)
        self._add_batch_script_menu(menu)

        bulk_visuals_menu = menu.addMenu(tr("content_studio.ctx_fetch_batch_visuals"))
        bulk_visuals_menu.setEnabled(
            self._service is not None and bool(self.selected_article_ids())
        )
        for label_key, mode in _BATCH_VISUAL_MODES:
            action = bulk_visuals_menu.addAction(tr(label_key))
            action.triggered.connect(
                lambda _checked=False, m=mode: self._on_fetch_selected_articles_visuals(m)
            )

        bulk_drafts_action = menu.addAction(tr("content_studio.ctx_create_batch_drafts"))
        bulk_drafts_action.setEnabled(
            self._service is not None and bool(self.selected_article_ids())
        )
        bulk_drafts_action.triggered.connect(self._on_create_selected_article_drafts)
        menu.addSeparator()

        select_highlighted_action = menu.addAction(
            tr("content_studio.ctx_select_highlighted")
        )
        select_highlighted_action.setEnabled(
            self._article_context_item is not None or bool(self.article_list.selectedItems())
        )
        select_highlighted_action.triggered.connect(self._select_highlighted_articles)

        select_all_action = menu.addAction(tr("content_studio.ctx_select_all"))
        select_all_action.setEnabled(self.article_list.count() > 0)
        select_all_action.triggered.connect(self._select_all_articles)

        unselect_highlighted_action = menu.addAction(
            tr("content_studio.ctx_unselect_highlighted")
        )
        unselect_highlighted_action.setEnabled(bool(self.article_list.selectedItems()))
        unselect_highlighted_action.triggered.connect(self._unselect_highlighted_articles)

        unselect_all_action = menu.addAction(tr("content_studio.ctx_unselect_all"))
        unselect_all_action.setEnabled(bool(self.selected_article_ids()))
        unselect_all_action.triggered.connect(self._unselect_all_articles)
        menu.addSeparator()

        select_menu = menu.addMenu(tr("content_studio.ctx_select_by"))

        # (label key, attribute, formatter)
        criteria: list[tuple[str, str, Any]] = [
            ("news_feed.source", "source_name", lambda v: str(v) if v else "—"),
            ("news_feed.category", "category", lambda v: category_display(v) or "—"),
            ("news_feed.lang", "language", lambda v: str(v).upper() if v else "—"),
        ]

        any_values = False
        for label_key, attr, formatter in criteria:
            counts = self._article_distinct_values(attr)
            if not counts:
                continue
            any_values = True
            sub = select_menu.addMenu(tr(label_key))
            for value, count in counts:
                action = sub.addAction(f"{formatter(value)}  ({count})")
                action.triggered.connect(
                    lambda _checked=False, a=attr, v=value: self._select_articles_by(a, v)
                )

        select_menu.setEnabled(any_values)
        viewport = self.article_list.viewport()
        origin = viewport if viewport is not None else self.article_list
        menu.exec(origin.mapToGlobal(pos))
        self._article_context_item = None

    def _add_batch_script_menu(self, menu: QMenu) -> QMenu:
        """Add batch script duration choices to an article context menu."""
        submenu = menu.addMenu(tr("content_studio.ctx_generate_batch_scripts"))
        submenu.setEnabled(self._service is not None and bool(self.selected_article_ids()))
        for label_key, duration in _DURATIONS:
            action = submenu.addAction(self._batch_script_duration_label(label_key, duration))
            action.triggered.connect(
                lambda _checked=False, d=duration: self._on_generate_selected_articles(d)
            )
        return submenu

    def _batch_script_duration_label(
        self, label_key: str, duration: ScriptDuration
    ) -> str:
        """Return the context-menu label for a batch script duration."""
        base_label = tr(label_key)
        if duration == ScriptDuration.CUSTOM:
            return f"{base_label} ({int(self.custom_seconds.value())}s)"
        return _duration_label(label_key, duration)

    def _article_distinct_values(self, attr: str) -> list[tuple[Any, int]]:
        """Return distinct values of ``attr`` across loaded articles with counts.

        Args:
            attr: The :class:`EligibleArticle` attribute name to group by.

        Returns:
            ``(value, count)`` pairs sorted by descending count then label.
        """
        counts: dict[Any, int] = {}
        for article in self._articles:
            value = getattr(article, attr, None)
            if value is None or value == "":
                continue
            counts[value] = counts.get(value, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))

    def _select_articles_by(self, attr: str, value: Any) -> None:
        """Select every article in the list whose ``attr`` equals ``value``.

        Ticks the checkbox (checked state) of matching articles so they are
        included in batch operations (generate scripts, fetch visuals, etc.).

        Args:
            attr: The :class:`EligibleArticle` attribute to match on.
            value: The value articles must equal to be selected.
        """
        # Build a set of matching article ids.
        matching_ids: set[int] = set()
        for article in self._articles:
            if getattr(article, attr, None) == value:
                matching_ids.add(article.id)

        # Tick checkboxes of matching items (the real "selection" for bulk ops).
        matched = 0
        for row in range(self.article_list.count()):
            item = self.article_list.item(row)
            if item is None:
                continue
            article_id = item.data(Qt.ItemDataRole.UserRole)
            if article_id in matching_ids:
                if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    item.setCheckState(Qt.CheckState.Checked)
                item.setSelected(True)
                matched += 1

        self.status_message.emit(tr("content_studio.selected_count", count=matched))

    def _select_highlighted_articles(self) -> None:
        """Check the highlighted/context article rows for bulk actions."""
        items = list(self.article_list.selectedItems())
        if not items:
            item = self._article_context_item or self.article_list.currentItem()
            if item is not None:
                items = [item]
        for item in items:
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)
        self.status_message.emit(
            tr("content_studio.selected_count", count=len(self.selected_article_ids()))
        )

    def _select_all_articles(self) -> None:
        """Check every visible article row for bulk actions."""
        set_list_checkboxes(self.article_list, True)
        self.status_message.emit(
            tr("content_studio.selected_count", count=len(self.selected_article_ids()))
        )

    def _unselect_highlighted_articles(self) -> None:
        """Uncheck the currently highlighted article rows."""
        items = list(self.article_list.selectedItems())
        for item in items:
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)
        if items:
            self.article_list.clearSelection()
            self.article_list.setCurrentRow(-1)
        self.status_message.emit(
            tr("content_studio.selected_count", count=len(self.selected_article_ids()))
        )

    def _unselect_all_articles(self) -> None:
        """Uncheck every article checkbox."""
        for row in range(self.article_list.count()):
            item = self.article_list.item(row)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.article_list.clearSelection()
        self.article_list.setCurrentRow(-1)
        self.status_message.emit(tr("content_studio.selected_count", count=0))

    # --- Script generation ---------------------------------------------------

    def _on_generate(self) -> None:
        """Generate script variants for the selected article."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        duration = self._selected_script_duration()
        target_seconds = self._selected_target_seconds(custom_only=True)
        self.status_label.setText(tr("content_studio.generating"))

        def factory(_progress: Any) -> Any:
            return service.generate_scripts(
                article_id=article_id,
                duration=duration,
                provider_name=None,
                n=_SCRIPT_VARIANT_COUNT,
                target_seconds=target_seconds,
            )

        self._run(
            factory,
            lambda variants: self._apply_variants(variants, article_id=article_id),
            self._on_generate_error,
        )

    def _apply_variants(
        self,
        variants: object,
        *,
        article_id: int | None = None,
        require_current: bool = True,
    ) -> None:
        """Populate the variant list from generated scripts."""
        current_article_id = self._preview_article_id()
        if require_current and article_id is not None and current_article_id != article_id:
            self._variants = []
            self._variants_article_id = None
            self.variant_list.clear()
            self._refresh_current_content_preview()
            self.status_label.setText("")
            return
        self._variants = (
            [v for v in variants if isinstance(v, ScriptVariant)]
            if (isinstance(variants, list))
            else []
        )
        self._variants_article_id = article_id if article_id is not None else current_article_id
        self.variant_list.clear()
        for variant in self._variants:
            score_str = f" score {variant.quality_score:.1f}" if variant.quality_score else ""
            label = f"#{variant.version}  {variant.title}  ({variant.word_count}w{score_str})"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, variant.version)
            self.variant_list.addItem(item)
        self.status_label.setText(tr("content_studio.generated", count=len(self._variants)))
        self.status_message.emit(tr("content_studio.generated", count=len(self._variants)))
        resolved_id = self._variants_article_id
        if self._variants:
            if resolved_id is not None:
                self._record_script_results([resolved_id], [])
            self.variant_list.setCurrentRow(0)
            self._on_variant_selected()
        else:
            self._on_variant_selected()

    def _on_generate_error(self, message: str) -> None:
        """Surface a generation failure."""
        self.status_label.setText(tr("content_studio.generate_failed"))
        self.generate_button.setEnabled(self._service is not None)
        self.error_message.emit(message)

    def _on_generate_selected_articles(
        self, duration_override: ScriptDuration | None = None
    ) -> None:
        """Generate replacement scripts for every selected article."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_ids = self.selected_article_ids()
        if not article_ids:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        duration = duration_override or self._selected_script_duration()
        target_seconds = self._selected_target_seconds(
            custom_only=True,
            duration=duration,
        )
        concurrency = self._queue_concurrency()
        self.generate_button.setEnabled(False)
        self.status_label.setText(
            tr("content_studio.batch_generating", count=len(article_ids))
        )

        def factory(_progress: Any) -> Any:
            return service.generate_scripts_for_articles(
                article_ids,
                duration=duration,
                provider_name=None,
                n=_SCRIPT_VARIANT_COUNT,
                target_seconds=target_seconds,
                max_concurrent=concurrency,
            )

        self._run(factory, self._on_batch_scripts_generated, self._on_generate_error)

    def _on_batch_scripts_generated(self, outcome: object) -> None:
        """Report batch script replacement and refresh the current preview."""
        self.generate_button.setEnabled(self._service is not None)
        completed = list(getattr(outcome, "completed_article_ids", []) or [])
        failed = list(getattr(outcome, "failed_article_ids", []) or [])
        skipped = list(getattr(outcome, "skipped_article_ids", []) or [])
        variants_by_article = getattr(outcome, "variants_by_article", {}) or {}
        preview = self._batch_preview_article(variants_by_article)
        if preview is not None:
            current_article_id, current_variants = preview
            self._apply_variants(
                current_variants,
                article_id=current_article_id,
                require_current=False,
            )
        self._record_script_results(completed, failed)
        message = tr(
            "content_studio.batch_generated",
            done=len(completed),
            failed=len(failed),
            skipped=len(skipped),
        )
        self.status_label.setText(message)
        self.status_message.emit(message)
        if failed:
            errors = getattr(outcome, "errors", []) or []
            if errors:
                self.error_message.emit("; ".join(str(error) for error in errors[:3]))

    def _batch_preview_article(self, variants_by_article: object) -> tuple[int, object] | None:
        """Choose which completed batch article should populate the preview."""
        if not isinstance(variants_by_article, dict) or not variants_by_article:
            return None
        normalized: dict[int, object] = {}
        for key, value in variants_by_article.items():
            try:
                article_id = int(key)
            except (TypeError, ValueError):
                continue
            if article_id > 0:
                normalized[article_id] = value
        if not normalized:
            return None
        current_article_id = self.selected_article_id()
        if current_article_id in normalized:
            return current_article_id, normalized[current_article_id]
        for article_id in self.selected_article_ids():
            if article_id in normalized:
                return article_id, normalized[article_id]
        article_id = next(iter(normalized))
        return article_id, normalized[article_id]

    def _record_script_results(self, completed: list[int], failed: list[int]) -> None:
        """Update per-article script status from a batch result and refresh.

        Completed articles are marked scripted and cleared of any prior failure
        flag; failed articles are flagged so the list shows which ones need a
        retry without digging through the logs.
        """
        completed_ids = {int(value) for value in completed}
        failed_ids = {int(value) for value in failed}
        if not completed_ids and not failed_ids:
            return
        self._failed_script_article_ids -= completed_ids
        self._failed_script_article_ids |= failed_ids
        for index, article in enumerate(self._articles):
            if article.id in completed_ids and article.script_status != "scripted":
                self._articles[index] = replace(article, script_status="scripted")
        self._refresh_article_status_labels()

    def _record_visual_results(
        self,
        completed: list[int],
        failed: list[int],
        *,
        cleared: list[int] | None = None,
    ) -> None:
        """Update per-article selected-image status and refresh row markers."""
        completed_ids = {int(value) for value in completed}
        failed_ids = {int(value) for value in failed}
        cleared_ids = {int(value) for value in (cleared or [])}
        if not completed_ids and not failed_ids and not cleared_ids:
            return
        self._failed_visual_article_ids -= completed_ids | cleared_ids
        self._failed_visual_article_ids |= failed_ids
        for index, article in enumerate(self._articles):
            if article.id in completed_ids and article.visual_status != "ready":
                self._articles[index] = replace(article, visual_status="ready")
            elif article.id in cleared_ids and article.visual_status != "none":
                self._articles[index] = replace(article, visual_status="none")
        self._refresh_article_status_labels()
    def _refresh_article_status_labels(self) -> None:
        """Re-render the status badge/tooltip of visible rows without a reload.

        Updating items in place (instead of rebuilding the list) keeps the
        current selection and the variant preview intact after a generation.
        Signals are blocked while the labels are rewritten because the article
        list couples checkboxes to selection: an ``itemChanged`` from
        ``setText`` would otherwise re-fire ``itemSelectionChanged`` and reset
        the selection, wiping the just-fetched DDGS/AI visuals.
        """
        by_id = {article.id: article for article in self._articles}
        blocked = self.article_list.blockSignals(True)
        try:
            for row in range(self.article_list.count()):
                item = self.article_list.item(row)
                if item is None:
                    continue
                value = item.data(Qt.ItemDataRole.UserRole)
                try:
                    article_id = int(value)
                except (TypeError, ValueError):
                    continue
                article = by_id.get(article_id)
                if article is None:
                    continue
                badge = self._script_status_badge(article)
                item.setText(f"{badge}{article.title} - {article.source_name}")
                tooltip = self._script_status_tooltip(article)
                item.setToolTip(tooltip)
        finally:
            self.article_list.blockSignals(blocked)

    def _on_variant_selected(self) -> None:
        """Display narration, caption, and quality score for the selected variant."""
        variant = self.selected_variant()
        if variant is None:
            self.narration_edit.clear()
            self.caption_edit.clear()
            self.quality_label.setText("")
            self._refresh_current_content_preview()
            return
        self.narration_edit.setPlainText(variant.narration)
        self.caption_edit.setPlainText(variant.caption)
        self._refresh_current_content_preview()
        # Quality score display.
        score = variant.quality_score
        if score >= 8.0:
            color, label = "#4ade80", "Excellent"
        elif score >= 6.0:
            color, label = "#facc15", "Good"
        elif score >= 4.0:
            color, label = "#fb923c", "Fair"
        else:
            color, label = "#f87171", "Poor"
        self.quality_label.setText(
            f'<span style="color:{color}">\u2605 {score:.1f}/10 \u00b7 {label}</span>'
        )

    def selected_variant(self) -> ScriptVariant | None:
        """Return the currently selected script variant, if any."""
        item = self.variant_list.currentItem()
        if item is None:
            selected = self.variant_list.selectedItems()
            item = selected[0] if selected else None
        if item is None:
            return None
        version = item.data(Qt.ItemDataRole.UserRole)
        for variant in self._variants:
            if variant.version == version:
                return variant
        return None

    # --- Visuals -------------------------------------------------------------

    def _on_fetch_visuals(self) -> None:
        """Fetch visuals embedded in the selected source article."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        self.status_message.emit(tr("content_studio.fetching_article_visuals"))

        def factory(_progress: Any) -> Any:
            return service.fetch_article_visuals(article_id=article_id)

        self._run(factory, self._apply_visuals, self.error_message.emit)

    def _on_ai_match_visuals(self) -> None:
        """Find matching real images on the web using AI search terms."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        self.status_message.emit(tr("content_studio.matching_ai_visuals"))

        def factory(_progress: Any) -> Any:
            return service.search_ai_visuals(article_id=article_id)

        self._run(factory, self._apply_visuals, self.error_message.emit)

    def _on_ddgs_match_visuals(self) -> None:
        """Find matching real images using direct DDGS web search."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        self.status_message.emit(tr("content_studio.matching_ddgs_visuals"))

        def factory(_progress: Any) -> Any:
            return service.search_ddgs_visuals(article_id=article_id)

        self._run(factory, self._apply_visuals, self.error_message.emit)

    def _current_batch_visual_mode(self) -> str:
        """Return the selected batch image source mode."""
        value = self.batch_visual_mode_combo.currentData()
        mode = str(value or "article").strip().lower()
        return mode if mode in {"article", "ai", "ddgs"} else "article"

    def _on_fetch_selected_articles_visuals(self, mode: object = None) -> None:
        """Fetch visuals for every selected article with isolated assets."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_ids = self.selected_article_ids()
        if not article_ids:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        selected_mode = str(mode).strip().lower() if isinstance(mode, str) else ""
        if selected_mode not in {"article", "ai", "ddgs"}:
            selected_mode = self._current_batch_visual_mode()
        service = self._service
        concurrency = self._queue_concurrency()
        self.batch_visuals_button.setEnabled(False)
        self.status_label.setText(
            tr("content_studio.batch_fetching_visuals", count=len(article_ids))
        )

        def factory(_progress: Any) -> Any:
            return service.fetch_visuals_for_articles(
                article_ids,
                mode=selected_mode,
                max_concurrent=concurrency,
            )

        self._run(factory, self._on_batch_visuals_fetched, self._on_batch_visuals_error)

    def _on_batch_visuals_fetched(self, outcome: object) -> None:
        """Report a batch visual fetch and refresh the current preview if present."""
        self.batch_visuals_button.setEnabled(self._service is not None)
        completed = list(getattr(outcome, "completed_article_ids", []) or [])
        failed = list(getattr(outcome, "failed_article_ids", []) or [])
        skipped = list(getattr(outcome, "skipped_article_ids", []) or [])
        visuals_by_article = getattr(outcome, "visuals_by_article", {}) or {}
        current_article_id = self.selected_article_id()
        if current_article_id in visuals_by_article:
            # Merge (do not clear) so a bulk fetch accumulates onto the article's
            # existing images instead of replacing them.
            self._apply_visuals(visuals_by_article[current_article_id])
        self._record_visual_results(completed, failed)
        message = tr(
            "content_studio.batch_visuals_fetched",
            done=len(completed),
            failed=len(failed),
            skipped=len(skipped),
        )
        self.status_label.setText(message)
        self.status_message.emit(message)
        if failed:
            errors = getattr(outcome, "errors", []) or []
            if errors:
                self.error_message.emit("; ".join(str(error) for error in errors[:3]))

    def _on_batch_visuals_error(self, message: str) -> None:
        """Re-enable batch visual controls after a worker error."""
        self.batch_visuals_button.setEnabled(self._service is not None)
        self.error_message.emit(message)

    def _apply_visuals(self, visuals: object) -> None:
        """Merge newly selected visuals into the asset list."""
        items = visuals if isinstance(visuals, list) else []
        if not items:
            self.status_message.emit(tr("content_studio.no_visuals_found"))
            return
        seen = {key for visual in self._selected_visuals if (key := self._visual_target(visual))}
        added = 0
        for visual in items:
            key = self._visual_target(visual)
            if not key or key in seen:
                continue
            self._selected_visuals.append(visual)
            seen.add(key)
            added += 1
        self._rebuild_asset_list()
        if added == 0:
            self.status_message.emit(tr("content_studio.no_visuals_found"))
            return
        article_id = self.selected_article_id()
        if article_id is not None:
            self._record_visual_results([article_id], [])
        self.status_message.emit(tr("content_studio.fetched_visuals", count=self._visual_count))

    def _rebuild_asset_list(self) -> None:
        """Render ``_selected_visuals`` into the visible asset list."""
        self.asset_list.clear()
        self._visual_count = len(self._selected_visuals)
        for visual in self._selected_visuals:
            origin = getattr(getattr(visual, "origin", None), "value", "")
            label = self._visual_target(visual) or ""
            item = QListWidgetItem(f"[{origin}] {label}")
            item.setData(Qt.ItemDataRole.UserRole, label or None)
            item.setToolTip(str(label))
            self.asset_list.addItem(item)
        self._refresh_current_images_preview()

    def _remove_asset_item(self, item: object) -> None:
        """Remove one visual from the current UI selection."""
        target = self._asset_target(item)
        if not target:
            self.status_message.emit(tr("content_studio.no_image_url"))
            return
        self._selected_visuals = [
            visual for visual in self._selected_visuals if self._visual_target(visual) != target
        ]
        self._rebuild_asset_list()
        self.status_message.emit(tr("content_studio.removed_image"))

    def _clear_visuals_ui(self) -> None:
        """Clear the in-memory and visible visual selection."""
        self._selected_visuals = []
        self._visual_count = 0
        self.asset_list.clear()
        self._refresh_current_images_preview()

    def _on_clear_visuals(self) -> None:
        """Clear all selected visual assets for the current article."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service

        def factory(_progress: Any) -> Any:
            return service.clear_visuals(article_id=article_id)

        def on_finished(_deleted: object) -> None:
            self._clear_visuals_ui()
            self._record_visual_results([], [], cleared=[article_id])
            self.status_message.emit(tr("content_studio.cleared_visuals"))

        self._run(factory, on_finished, self.error_message.emit)

    def _show_current_image_menu(self, pos: object) -> None:
        """Right-click menu for the "current images" preview: open / remove."""
        item = self.article_images_list.itemAt(pos)  # type: ignore[arg-type]
        if item is None:
            return
        target = self._asset_target(item)
        if not target:
            return
        menu = QMenu(self)
        open_action = menu.addAction(tr("content_studio.ctx_open_image"))
        copy_action = menu.addAction(tr("content_studio.ctx_copy_image_url"))
        menu.addSeparator()
        remove_action = menu.addAction(tr("content_studio.ctx_remove_image"))
        viewport = self.article_images_list.viewport()
        chosen = menu.exec(viewport.mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen == open_action:
            self._open_asset_item(item)
        elif chosen == copy_action:
            self._copy_asset_url(item)
        elif chosen == remove_action:
            self._remove_current_image(target)

    def _remove_current_image(self, target: str) -> None:
        """Remove one image from the current preview (selection + source fallback)."""
        before = len(self._selected_visuals)
        self._selected_visuals = [
            visual for visual in self._selected_visuals if self._visual_target(visual) != target
        ]
        # Also drop it from the source fallback so it does not reappear when the
        # explicit selection becomes empty again.
        self._source_article_images = [
            url for url in self._source_article_images if url != target
        ]
        if len(self._selected_visuals) != before:
            self._rebuild_asset_list()
        else:
            self._refresh_current_images_preview()
        self.status_message.emit(tr("content_studio.removed_image"))

    def _show_current_video_menu(self, pos: object) -> None:
        """Right-click menu for the "current videos" preview: open / copy / remove."""
        item = self.article_videos_list.itemAt(pos)  # type: ignore[arg-type]
        if item is None:
            return
        target = self._asset_target(item)
        if not target:
            return
        menu = QMenu(self)
        open_action = menu.addAction(tr("content_studio.ctx_open_video"))
        copy_action = menu.addAction(tr("content_studio.ctx_copy_video_url"))
        menu.addSeparator()
        remove_action = menu.addAction(tr("content_studio.ctx_remove_video"))
        viewport = self.article_videos_list.viewport()
        chosen = menu.exec(viewport.mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen == open_action:
            self._open_video_item(item)
        elif chosen == copy_action:
            self._copy_video_url(item)
        elif chosen == remove_action:
            self._remove_current_video(target)

    def _open_video_item(self, item: object) -> None:
        """Open the video's URL/path in the system browser or player."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        target = self._asset_target(item)
        if not target:
            self.status_message.emit(tr("content_studio.no_video_url"))
            return
        if target.startswith(("http://", "https://")):
            url = QUrl(target)
        else:
            url = QUrl.fromLocalFile(target)
        if QDesktopServices.openUrl(url):
            self.status_message.emit(tr("content_studio.opened_video"))
        else:  # pragma: no cover - platform-dependent failure
            self.error_message.emit(tr("content_studio.no_video_url"))

    def _copy_video_url(self, item: object) -> None:
        """Copy the video's URL/path to the clipboard."""
        from PySide6.QtWidgets import QApplication

        target = self._asset_target(item)
        if not target:
            self.status_message.emit(tr("content_studio.no_video_url"))
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(target)
            self.status_message.emit(tr("content_studio.copied_video_url"))

    def _remove_current_video(self, target: str) -> None:
        """Remove one scraped video clip from the current preview."""
        before = len(self._source_article_videos)
        self._source_article_videos = [
            url for url in self._source_article_videos if url != target
        ]
        if len(self._source_article_videos) != before:
            self._refresh_current_videos_preview()
            self.status_message.emit(tr("content_studio.removed_video"))

    def _show_asset_menu(self, pos: object) -> None:
        """Show a right-click menu for a visual asset (open in browser)."""
        item = self.asset_list.itemAt(pos)  # type: ignore[arg-type]
        if item is None:
            return
        menu = QMenu(self)
        open_action = menu.addAction(tr("content_studio.ctx_open_image"))
        copy_action = menu.addAction(tr("content_studio.ctx_copy_image_url"))
        menu.addSeparator()
        remove_action = menu.addAction(tr("content_studio.ctx_remove_image"))
        viewport = self.asset_list.viewport()
        chosen = menu.exec(viewport.mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen == open_action:
            self._open_asset_item(item)
        elif chosen == copy_action:
            self._copy_asset_url(item)
        elif chosen == remove_action:
            self._remove_asset_item(item)

    def _open_asset_item(self, item: object) -> None:
        """Open the asset's URL/path in the system browser or viewer."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        target = self._asset_target(item)
        if not target:
            self.status_message.emit(tr("content_studio.no_image_url"))
            return
        if target.startswith(("http://", "https://")):
            url = QUrl(target)
        else:
            url = QUrl.fromLocalFile(target)
        if QDesktopServices.openUrl(url):
            self.status_message.emit(tr("content_studio.opened_image"))
        else:  # pragma: no cover - platform-dependent failure
            self.error_message.emit(tr("content_studio.no_image_url"))

    def _copy_asset_url(self, item: object) -> None:
        """Copy the asset's URL/path to the clipboard."""
        from PySide6.QtWidgets import QApplication

        target = self._asset_target(item)
        if not target:
            self.status_message.emit(tr("content_studio.no_image_url"))
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(target)
            self.status_message.emit(tr("content_studio.copied_image_url"))

    @staticmethod
    def _asset_target(item: object) -> str | None:
        """Return the URL/path stored on an asset list item, if any."""
        if item is None or not hasattr(item, "data"):
            return None
        value = item.data(Qt.ItemDataRole.UserRole)  # type: ignore[attr-defined]
        return str(value) if value else None

    @staticmethod
    def _visual_target(visual: object) -> str | None:
        """Return a visual's URL or local path for display/deduplication."""
        url = getattr(visual, "url", None)
        if isinstance(url, str) and url.strip():
            return url.strip()
        local_path = getattr(visual, "local_path", None)
        if isinstance(local_path, str) and local_path.strip():
            return local_path.strip()
        return None

    # --- Draft creation ------------------------------------------------------

    def _on_create_draft(self) -> None:
        """Create a draft video from the selected article, script, and template."""
        self._submit_draft()

    def _on_create_selected_article_drafts(self) -> None:
        """Create draft videos for all selected articles."""
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_ids = self.selected_article_ids()
        if not article_ids:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        service = self._service
        template = self.template_combo.currentData()
        template_value = getattr(template, "value", str(template))
        variant = self.selected_variant()
        script_version = int(getattr(variant, "version", 1) or 1) if variant else 1
        visual_mode = self._current_batch_visual_mode()
        concurrency = self._queue_concurrency()
        target_seconds = self._selected_target_seconds()
        self.batch_draft_button.setEnabled(False)
        self.status_label.setText(
            tr("content_studio.batch_creating_drafts", count=len(article_ids))
        )

        def factory(_progress: Any) -> Any:
            return service.create_drafts_for_articles(
                article_ids,
                template=template_value,
                script_version=script_version,
                visual_mode=visual_mode,
                target_seconds=target_seconds,
                max_concurrent=concurrency,
            )

        self._run(factory, self._on_batch_drafts_created, self._on_batch_drafts_error)

    def _on_batch_drafts_created(self, outcome: object) -> None:
        """Report batch draft creation and refresh Video Studio once."""
        self.batch_draft_button.setEnabled(self._service is not None)
        completed = list(getattr(outcome, "completed_article_ids", []) or [])
        failed = list(getattr(outcome, "failed_article_ids", []) or [])
        skipped = list(getattr(outcome, "skipped_article_ids", []) or [])
        message = tr(
            "content_studio.batch_drafts_created",
            done=len(completed),
            failed=len(failed),
            skipped=len(skipped),
        )
        self.status_label.setText(message)
        self.status_message.emit(message)
        if failed:
            errors = getattr(outcome, "errors", []) or []
            if errors:
                self.error_message.emit("; ".join(str(error) for error in errors[:3]))
        video_ids_by_article = getattr(outcome, "video_ids_by_article", {}) or {}
        for article_id in reversed(completed):
            video_id = video_ids_by_article.get(article_id)
            if video_id:
                self.draft_created.emit(int(video_id))
                break

    def _on_batch_drafts_error(self, message: str) -> None:
        """Re-enable batch draft controls after a worker error."""
        self.batch_draft_button.setEnabled(self._service is not None)
        self.error_message.emit(message)

    def _submit_draft(self) -> None:
        """Validate the selection and create a draft video on a worker.

        When no script variant is selected, the draft is created from the source
        article's original text instead (with a notification), so the operator
        can still produce a video without generating an AI script first.
        """
        if self._service is None:
            self.error_message.emit(tr("content_studio.unavailable"))
            return
        article_id = self.selected_article_id()
        if article_id is None:
            self.status_message.emit(tr("content_studio.select_article"))
            return
        # Visuals: prefer the fetched/AI-matched assets, but if none were
        # fetched, fall back to the article's own images (the render pipeline
        # uses them automatically). Only block when there are no images at all.
        if self._visual_count == 0:
            if self._article_image_count > 0:
                self.status_message.emit(tr("content_studio.using_article_images"))
            else:
                self.status_message.emit(tr("content_studio.fetch_first"))
                return
        service = self._service
        template = self.template_combo.currentData()
        template_value = getattr(template, "value", str(template))
        target_seconds = self._selected_target_seconds()
        variant = self.selected_variant()
        if (
            variant is not None
            and self._variants_article_id is not None
            and self._variants_article_id != article_id
        ):
            variant = None

        if variant is None:
            # No AI script chosen: fall back to the original article text.
            self.status_message.emit(tr("content_studio.using_source_article"))

            def factory(_progress: Any) -> Any:
                return service.create_draft_from_source(
                    article_id=article_id,
                    template=template_value,
                    target_seconds=target_seconds,
                )
        else:
            # The persisted script id is resolved by the service from the
            # article + the chosen variant's version.
            def factory(_progress: Any) -> Any:
                selected_visuals = list(self._selected_visuals)
                if selected_visuals:
                    return service.create_draft(
                        article_id=article_id,
                        script_version=variant.version,
                        template=template_value,
                        visuals=selected_visuals,
                        target_seconds=target_seconds,
                    )
                return service.create_draft(
                    article_id=article_id,
                    script_version=variant.version,
                    template=template_value,
                    target_seconds=target_seconds,
                )

        def on_finished(video_id: object) -> None:
            self._on_draft_created(video_id)

        self._run(factory, on_finished, self.error_message.emit)

    def _on_draft_created(self, video_id: object) -> None:
        """Handle a created draft: notify and emit the draft id.

        Args:
            video_id: The new draft video's id.
        """
        vid = int(video_id) if isinstance(video_id, int) else 0
        logger.info("Content Studio: draft created (video_id=%d).", vid)
        self.status_label.setText(tr("content_studio.draft_created", id=vid))
        self.status_message.emit(tr("content_studio.draft_created", id=vid))
        # Only hand the draft over to the Video Studio (navigate + refresh).
        # We intentionally do NOT auto-start the render pipeline here so the
        # operator can review/edit the draft first and trigger generation
        # themselves from the Video Studio.
        self.draft_created.emit(vid)

    # --- Worker plumbing -----------------------------------------------------

    def _run(
        self,
        factory: Any,
        on_finished: Any,
        on_error: Any | None = None,
    ) -> None:
        """Start an AsyncWorker for a coroutine factory and wire its signals.

        Args:
            factory: A callable receiving a progress callback and returning a
                coroutine.
            on_finished: Slot for the coroutine's result.
            on_error: Optional slot for an error message (defaults to the page's
                error signal).
        """
        worker = AsyncWorker(factory)
        relay = _WorkerUiRelay(self)
        worker.finished.connect(
            relay.forward_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.error.connect(
            relay.forward_error,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.stopped.connect(
            relay.forward_stopped,
            Qt.ConnectionType.QueuedConnection,
        )
        relay.finished.connect(on_finished)
        relay.error.connect(on_error or self.error_message.emit)
        relay.stopped.connect(lambda: self._release(worker, relay))
        self._workers.append(worker)
        self._worker_relays.append(relay)
        worker.start()

    def _release(self, worker: object, relay: object | None = None) -> None:
        """Drop a finished worker and its GUI-thread signal relay."""
        if worker in self._workers:
            self._workers.remove(worker)
        if relay in self._worker_relays:
            self._worker_relays.remove(relay)
        if isinstance(relay, QObject):
            relay.deleteLater()


def _visual_status_from_detail(detail: object) -> str:
    """Return image-ready status from loaded article asset rows."""
    assets = getattr(detail, "assets", None)
    if assets is None:
        return "unknown"
    try:
        for asset in assets:
            target = getattr(asset, "local_path", None) or getattr(asset, "url", None)
            media_type = str(getattr(asset, "type", "image") or "image").lower()
            if isinstance(target, str) and target.strip() and media_type in {"image", "video"}:
                return "ready"
    except TypeError:
        return "unknown"
    return "none"
def _eligible_article_from_detail(detail: object) -> EligibleArticle:
    """Build an eligible-article row from a detailed article object."""
    source = getattr(detail, "source", None)
    status = getattr(detail, "status", None)
    category = getattr(detail, "category", "")
    return EligibleArticle(
        id=int(getattr(detail, "id", 0) or 0),
        title=str(getattr(detail, "title", "") or ""),
        source_name=str(getattr(source, "name", "") or ""),
        category=str(getattr(category, "value", category) or ""),
        language=str(getattr(detail, "language", "") or ""),
        viral_score=getattr(detail, "viral_score", None),
        status=str(getattr(status, "value", status) or ""),
        visual_status=_visual_status_from_detail(detail),
    )


