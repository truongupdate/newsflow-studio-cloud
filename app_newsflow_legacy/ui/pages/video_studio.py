"""Video Studio page (unified workspace).

File: app/ui/pages/video_studio.py
Purpose: Single workspace that consolidates the former Video Queue and Renderer
    tabs into one screen. Phase 2 delivers the core: a toolbar, the video queue
    list (lazy-loaded on a background worker), and an in-place render trigger
    that drives a :class:`~app.workers.render_worker.RenderWorker` so the
    CPU-bound encode never blocks the Qt UI thread. Later phases add the
    collapsible settings panel, the preview surfaces, richer render telemetry,
    and the right-click context menu.
Author: NewsFlow AI Team — Video Studio stream
Date: 2026-06-01
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QItemSelection, QItemSelectionModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app_newsflow_legacy.core.constants import (
    DEFAULT_RENDER_THREADS,
    SETTINGS_KEY_AI_TEMPERATURE,
    SETTINGS_RENDER_PANEL_COLLAPSED,
    SETTINGS_RENDER_THREADS,
    RenderStatus,
    ScriptDuration,
)
from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.job_queue import QueueManager
from app_newsflow_legacy.services.render_service import (
    RESOLUTION_DRAFT,
    RESOLUTION_FINAL,
    SAMPLE_NEWS_BRAND_COLOR,
    SAMPLE_NEWS_BRAND_LABEL,
    RenderService,
    RenderSpec,
    RenderStylePreset,
    RenderTemplate,
)
from app_newsflow_legacy.services.video_pipeline_service import (
    VideoPipelineService,
    VideoQualityGateState,
)
from app_newsflow_legacy.services.vietnamese_normalizer import normalize_vietnamese
from app_newsflow_legacy.services.voice_emotion import VoiceEmotionInput
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.widgets.job_queue_panel import JobQueuePanel
from app_newsflow_legacy.ui.widgets.preview_panel import PreviewData, PreviewPanel
from app_newsflow_legacy.ui.widgets.selection_checkboxes import (
    checked_or_selected_table_rows,
    checked_table_rows,
    install_table_checkboxes,
    make_checkable_item,
)
from app_newsflow_legacy.ui.widgets.settings_panel import SettingsPanel
from app_newsflow_legacy.workers.pipeline_worker import PipelineWorker
from app_newsflow_legacy.workers.render_worker import RenderWorker

logger = get_logger("app.ui.pages.video_studio")

# Number of most-recent videos shown in the queue table.
QUEUE_LIMIT = 100

# Debounce (ms) before a title-search keystroke triggers a queue reload.
_SEARCH_DEBOUNCE_MS = 300
_MAX_RENDER_PIPELINE_CONCURRENCY = 5
_VIDEO_EDIT_LOG_MAX_LINES = 10000

_VIDEO_EDIT_LOG_PREFIXES = (
    "app.ui.main_window",
    "app.ui.pages.",
    "app_newsflow_legacy.bootstrap",
    "app_newsflow_legacy.core.",
    "app_newsflow_legacy.services.",
    "app_newsflow_legacy.workers.",
    "alembic.",
    "httpx",
    "moviepy",
    "primp",
)

# Sentinel combo entry meaning "no filter on this dimension".
_ALL = "all"

# Queue table column order (Req: Status, Title, Duration, Template, Created,
# Edited, Progress). Progress stays last so the live-progress writer can address
# it as ``len(_COLUMNS) - 1``.
_COLUMN_KEYS = (
    "video_studio.col_status",
    "video_studio.col_title",
    "video_studio.col_category",
    "video_studio.col_duration",
    "video_studio.col_template",
    "video_studio.col_created",
    "video_studio.col_updated",
    "video_studio.col_progress",
)
_COLUMNS = _COLUMN_KEYS  # count only; labels resolved via tr() at render time

_SELECT_BY_OPTIONS = (
    ("category", "video_studio.ctx_select_same_category"),
    ("topic", "video_studio.ctx_select_same_topic"),
    ("source", "video_studio.ctx_select_same_source"),
    ("status", "video_studio.ctx_select_same_status"),
    ("template", "video_studio.ctx_select_same_template"),
)

# Selectable output resolutions (draft vs final, Req 11.4 / Studio Req 4.4).
_RESOLUTIONS = (
    ("video_studio.resolution_draft", RESOLUTION_DRAFT),
    ("video_studio.resolution_final", RESOLUTION_FINAL),
)
_RESOLUTION_VALUES = {value for _label, value in _RESOLUTIONS}

__all__ = ["QUEUE_LIMIT", "VideoStore", "VideoStudioPage"]


@dataclass
class _VideoProgress:
    """Per-video render progress state for the queue + render panel."""

    percent: int = 0
    stage: str = ""
    started_at: float | None = None
    done: bool = False
    failed: bool = False
    #: Final elapsed-time text captured when processing finished/failed, so the
    #: queue keeps showing the real processing duration after a refresh.
    elapsed_text: str | None = None


class VideoStore(Protocol):
    """Read/write port for videos (satisfied by ``VideoRepository``)."""

    async def list(
        self,
        *,
        filters: dict[str, Any] | None = ...,
        order_by: str | None = ...,
        descending: bool = ...,
        limit: int | None = ...,
        offset: int | None = ...,
    ) -> list[Any]:
        """Return video rows matching the given query options."""
        ...

    async def delete_by_status(self, status: RenderStatus) -> int:
        """Delete videos matching a render status."""
        ...

    async def get(self, id_: int) -> Any | None:
        """Fetch a single video row by primary key."""
        ...

    async def delete(self, id_: int) -> bool:
        """Delete a single video row by primary key."""
        ...

    async def create(self, **values: Any) -> Any:
        """Insert a new video row and return the persisted instance."""
        ...

    async def update(self, id_: int, **fields: Any) -> Any:
        """Update a video row and return the persisted entity."""
        ...


class SettingsStore(Protocol):
    """Read/write port for persisted runtime settings."""

    async def get(self, key: str, default: Any = ...) -> Any:
        """Return a setting value or ``default`` when absent."""
        ...

    async def set(self, key: str, value: Any) -> None:
        """Persist a single setting value."""
        ...


def _format_created(value: object) -> str:
    """Render a video's created timestamp for the table."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return "" if value is None else str(value)


def _format_enum(value: object) -> str:
    """Render a (possibly enum) status value as plain text."""
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _format_duration(value: object) -> str:
    """Render a video duration in seconds for the table."""
    if isinstance(value, int | float):
        return f"{int(value)}s"
    return "—"


def _format_progress(value: object) -> str:
    """Render a render-progress fraction in ``[0, 1]`` as a percentage."""
    if isinstance(value, int | float):
        return f"{round(float(value) * 100)}%"
    return "0%"

def _quality_gate_status_text(state: VideoQualityGateState) -> str:
    """Return the operator-facing quality gate status."""
    if state.review_error:
        return tr("video_studio.quality_unavailable")
    if state.publish_ready:
        return tr("video_studio.quality_publish_ready")
    return tr("video_studio.quality_not_publish_ready")

def _quality_gate_score_text(state: VideoQualityGateState) -> str:
    """Return score text with threshold context."""
    if state.score is None:
        return "n/a"
    return f"{float(state.score):.1f}/100 (threshold {float(state.threshold):.0f})"

def _quality_gate_issues_text(state: VideoQualityGateState) -> str:
    """Return a compact issue list for the quality gate panel."""
    issues = list(state.critical_failures) + list(state.issues)
    return "; ".join(issues) if issues else tr("video_studio.quality_none")

def _quality_gate_fixes_text(state: VideoQualityGateState) -> str:
    """Return sorted safe fix suggestions for display."""
    if not state.suggested_fixes:
        return tr("video_studio.quality_none")
    return "; ".join(
        f"{key}={value}" for key, value in sorted(state.suggested_fixes.items())
    )

def _quality_gate_history_text(state: VideoQualityGateState) -> str:
    """Return a compact attempt-history string."""
    if not state.attempts:
        if state.review_error:
            return state.review_error
        return tr("video_studio.quality_none")
    parts: list[str] = []
    for attempt in state.attempts:
        score = "n/a" if attempt.score is None else f"{float(attempt.score):.1f}"
        status = "PASS" if attempt.passed else "FAIL"
        suffix = " rerender" if attempt.should_rerender else ""
        parts.append(f"#{attempt.attempt} {score} {status}{suffix}")
    return " | ".join(parts)


def _format_seconds(total_seconds: float) -> str:
    """Render an elapsed span in seconds as ``Xh Ym Zs`` / ``Ym Zs`` / ``Zs``."""
    total = max(0, int(total_seconds))
    minutes, seconds = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _format_elapsed(start: object, end: object) -> str:
    """Render how long an edit/processing took, as ``Xm Ys`` (or ``Xs``).

    Args:
        start: The start timestamp (e.g. the video's ``created_at``).
        end: The end timestamp (e.g. ``updated_at``/``completed_at``).

    Returns:
        A compact human duration like ``"1m 23s"`` or ``"45s"``; an em dash when
        either bound is missing or the span is negative.
    """
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return "—"
    total_seconds = int((end - start).total_seconds())
    if total_seconds < 0:
        return "—"
    return _format_seconds(total_seconds)


def _text_attr(obj: object, name: str) -> str:
    value = getattr(obj, name, None)
    return "" if value is None else str(value).strip()


def _first_text(*values: object) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _first_sequence_text(value: object) -> str:
    """Return the first non-empty item from a list/tuple/set-like value."""
    if isinstance(value, list | tuple | set):
        for item in value:
            text = str(item or "").strip()
            if text:
                return text
    return ""

def _append_image_path(paths: list[str], seen: set[str], value: object) -> None:
    """Append a non-empty image path/URL while preserving first-seen order."""
    if value is None:
        return
    text = str(value).strip()
    if not text or text in seen:
        return
    seen.add(text)
    paths.append(text)

def _append_image_entry(paths: list[str], seen: set[str], entry: object) -> None:
    """Append image paths from a string, dict, or asset-like object."""
    if isinstance(entry, str | Path):
        _append_image_path(paths, seen, entry)
        return
    if isinstance(entry, dict):
        before = len(paths)
        for key in ("local_path", "file_path", "path"):
            _append_image_path(paths, seen, entry.get(key))
        if len(paths) > before:
            return
        for key in ("url", "src", "thumbnail"):
            _append_image_path(paths, seen, entry.get(key))
        return
    media_type = _text_attr(entry, "type").lower()
    if media_type and media_type != "image":
        return
    before = len(paths)
    for name in ("local_path", "file_path", "path", "thumbnail_path"):
        _append_image_path(paths, seen, getattr(entry, name, None))
    if len(paths) > before:
        return
    for name in ("url", "src"):
        _append_image_path(paths, seen, getattr(entry, name, None))


def _selection_key(value: object) -> str:
    """Normalize a visible grouping label for row selection matching."""
    return _normalize_choice_key(value)


def _render_status_label(status: RenderStatus) -> str:
    """Return a localized render-status label with enum fallback."""
    key = f"render_status.{status.value}"
    label = tr(key)
    return status.label if label == key else label


def _normalize_subtitle_style(value: object) -> str:
    """Return the backend subtitle style key for a UI dropdown value."""
    normalized = _normalize_choice_key(value or "classic")
    if normalized in {"word_by_word", "wordbyword", "tung_tu", "tungtu"}:
        return "word_by_word"
    if normalized == "karaoke":
        return "karaoke"
    return "classic"


def _normalize_choice_key(value: object) -> str:
    """Fold display labels into a stable ASCII key for option matching."""
    text = str(value or "").strip().lower().replace("đ", "d")
    folded = unicodedata.normalize("NFD", text)
    ascii_text = "".join(char for char in folded if unicodedata.category(char) != "Mn")
    return re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")


def _normalize_key(value: object) -> str:
    """Normalize a display label into a lower snake-ish key."""
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _normalize_subtitle_position(value: object) -> str:
    """Return the backend subtitle position key."""
    normalized = _normalize_key(value)
    if normalized in {"top", "center"}:
        return normalized
    return "lower_safe"


def _normalize_banner_style(value: object) -> str:
    """Return the backend banner style key."""
    normalized = _normalize_key(value)
    if normalized in {"full_width", "none"}:
        return normalized
    return "compact"


def _normalize_source_position(value: object) -> str:
    """Return the backend source-bar position key."""
    normalized = _normalize_key(value)
    if normalized in {"top", "top_left", "hidden"}:
        return normalized
    return "bottom"


def _normalize_branded_overlay_style(value: object) -> str:
    """Return the backend key for the branded news graphic package."""
    normalized = _normalize_key(value)
    if normalized in {"brand_bug", "bug", "logo_bug"}:
        return "brand_bug"
    if normalized in {"compact_brand_strip", "compact"}:
        return "compact_brand_strip"
    return "news_graphic_package"


def _normalize_fit_mode(value: object) -> str:
    """Return the backend image-fit mode key."""
    normalized = _normalize_key(value)
    if normalized in {"cover", "cover_crop", "crop"}:
        return "cover_crop"
    return "fit_blur"


def _normalize_zoom_intensity(value: object) -> str:
    """Return the backend zoom intensity key."""
    normalized = _normalize_key(value)
    if normalized in {"strong", "off"}:
        return normalized
    return "gentle"

def _normalize_image_motion_style(value: object) -> str:
    """Return the backend still-image motion style key."""
    normalized = _normalize_key(value)
    if normalized in {"none", "off", "static", "no_motion"}:
        return "none"
    if normalized in {"zoom", "zoom_only", "ken_burns", "kenburns"}:
        return "zoom"
    if normalized in {"slide", "pan", "slide_alternate", "alternate"}:
        return "slide"
    if normalized in {"slide_left", "pan_left", "left"}:
        return "slide_left"
    if normalized in {"slide_right", "pan_right", "right"}:
        return "slide_right"
    if normalized in {"slide_up", "pan_up", "up"}:
        return "slide_up"
    if normalized in {"slide_down", "pan_down", "down"}:
        return "slide_down"
    return "zoom_slide"


def _normalize_quality(value: object) -> str:
    """Return the backend quality preset key."""
    normalized = _normalize_key(value)
    if normalized in {"draft", "balanced"}:
        return normalized
    return "high"


def _normalize_ai_edit_mode(value: object) -> str:
    """Return the AI auto-edit planning mode key."""
    normalized = _normalize_key(value)
    if normalized in {"safe", "balanced", "aggressive"}:
        return normalized
    return "balanced"


def _normalize_voice_emotion_profile(value: object) -> str:
    """Return the AI voice-emotion profile key."""
    normalized = _normalize_key(value)
    if normalized in {"urgent", "warm", "serious", "dramatic", "calm_explainer"}:
        return normalized
    return "auto"


def _normalize_style_preset(value: object) -> str:
    """Return the backend render style preset key."""
    normalized = _normalize_key(value)
    if normalized in {"sample_news_style", "sample_style", "sample", "local_sample"}:
        return RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value
    if normalized in {"clean_editorial", "clean"}:
        return RenderStylePreset.CLEAN_EDITORIAL.value
    if normalized in {"classic", "legacy"}:
        return RenderStylePreset.CLASSIC.value
    return RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value

_SAMPLE_STYLE_KEYS = {"sample_news_style", "sample_style", "sample", "local_sample"}

_SAMPLE_STYLE_SAVED_SETTING_RESETS: dict[str, object] = {
    "studio.overlay.source_bar_position": "Top left",
    "studio.overlay.source_bar_opacity": 0.0,
    "studio.overlay.source_bar_font_size": 12,
    "studio.overlay.progress_bar": False,
    "studio.visuals.progress_bar": False,
    "studio.overlay.branded_overlay_style": "Brand Bug",
    "studio.overlay.branded_overlay_label": SAMPLE_NEWS_BRAND_LABEL,
    "studio.overlay.branded_overlay_color": SAMPLE_NEWS_BRAND_COLOR,
    "studio.overlay.branded_overlay_date_badge": False,
    "studio.overlay.branded_overlay_map_background": False,
    "studio.video.fps": "30",
    "studio.video.blur_background": True,
    "studio.motion.image_fit_mode": "Fit with blur background",
    "studio.motion.image_motion_enabled": True,
    "studio.motion.image_motion_style": "Zoom + Slide",
    "studio.motion.zoom_intensity": "Gentle",
    "studio.motion.scene_cut_seconds": 6.0,
}

def _is_sample_style_choice(value: object) -> bool:
    """Return whether a saved style label means the local sample preset."""
    return _normalize_key(value) in _SAMPLE_STYLE_KEYS


def _int_value(value: object, default: int, *, minimum: int, maximum: int) -> int:
    """Coerce and clamp an integer settings value."""
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _float_value(value: object, default: float, *, minimum: float, maximum: float) -> float:
    """Coerce and clamp a float settings value."""
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _color_value(value: object, default: str) -> str:
    """Return a safe #rrggbb color string."""
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            int(text[1:], 16)
        except ValueError:
            return default
        return text.lower()
    return default


def _bool_setting(value: object, *, default: bool) -> bool:
    """Coerce a persisted/JSON settings value into a boolean."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


class VideoStudioPage(BasePage):
    """Unified video-production workspace (queue + renderer).

    Constructed with an optional video store and render service. When a
    dependency is absent the related controls still render (placeholder-friendly
    for early bring-up and tests) but their action stays disabled until a store/
    service is attached via :meth:`set_store`/:meth:`set_service`. Selecting a
    row emits :attr:`video_selected`; rendering happens in place via a background
    :class:`RenderWorker` (no navigation away — Studio Req 1.4).
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)
    #: Emitted with the selected video's id when the user picks a row.
    video_selected = Signal(int)
    #: Emitted with the output file path when a render completes.
    render_finished = Signal(str)
    #: Emitted with a rendered MP4 path that should be prepared for TikTok upload.
    tiktok_publish_requested = Signal(str)
    #: Emitted as ``(key, value)`` when a settings-panel control changes.
    setting_changed = Signal(str, object)

    def __init__(
        self,
        *,
        video_store: VideoStore | None = None,
        render_service: RenderService | None = None,
        settings_manager: SettingsStore | None = None,
        job_queue_manager: QueueManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the Video Studio page.

        Args:
            video_store: Read port for listing videos; optional.
            render_service: Service used to render videos; optional.
            settings_manager: Store used to persist Studio settings; optional.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._videos = video_store
        self._service = render_service
        self._settings = settings_manager
        self._job_queue_manager = job_queue_manager
        self._pipeline: VideoPipelineService | None = None
        self._script_service: Any | None = None
        self._script_store: Any | None = None
        self._voice_service: Any | None = None
        self._workers: list[Any] = []
        self._row_ids: list[int] = []
        self._row_paths: list[str | None] = []
        self._row_statuses: list[str] = []
        self._row_previews: list[PreviewData] = []
        self._row_select_keys: list[dict[str, str]] = []
        self._select_by_button_actions: dict[str, QAction] = {}
        self._custom_output_dirs: dict[int, str] = {}
        self._last_output_path: str | None = None
        self._batch_video_queue: list[int] = []
        self._batch_running: set[int] = set()
        self._batch_total = 0
        self._batch_done = 0
        self._batch_failed = 0
        self._batch_max_concurrent = 1
        self._batch_resolution: str | None = None
        # Per-video render progress so the right-hand panel and the queue's
        # progress column reflect each video independently instead of sharing a
        # single global bar. Keyed by video id.
        self._video_progress: dict[int, _VideoProgress] = {}
        self._quality_gate_by_video: dict[int, VideoQualityGateState] = {}
        self._restoring_thread_count = False
        self._restoring_render_panel = False
        self._render_panel_collapsed = False
        log_panel = getattr(self, "_log_panel", None)
        if log_panel is not None:
            set_max_lines = getattr(log_panel, "set_max_lines", None)
            if callable(set_max_lines):
                set_max_lines(_VIDEO_EDIT_LOG_MAX_LINES)
            set_logger_prefixes = getattr(log_panel, "set_logger_prefixes", None)
            if callable(set_logger_prefixes):
                set_logger_prefixes(_VIDEO_EDIT_LOG_PREFIXES)
            set_title = getattr(log_panel, "set_title", None)
            if callable(set_title):
                set_title("Video logs")
        self._build_ui()

    def _show_video_logs(self) -> None:
        """Open the per-page log panel when a video edit/render starts."""
        log_panel = getattr(self, "_log_panel", None)
        if log_panel is None or getattr(log_panel, "_visible", False):
            return
        toggle = getattr(log_panel, "toggle", None)
        if callable(toggle):
            toggle()

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the static widget tree."""
        self._heading = QLabel(tr("video_studio.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 4)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        self.content_layout.addWidget(self._heading)

        self._build_toolbar()

        self._build_settings_dialog()

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._main_splitter = splitter
        splitter.setChildrenCollapsible(False)
        self.preview_panel = PreviewPanel()
        self.preview_panel.setMinimumWidth(260)
        queue_panel = self._build_queue_panel()
        queue_panel.setMinimumWidth(280)
        render_panel = self._build_render_panel()
        render_panel.setMinimumWidth(240)
        self._render_panel = render_panel
        splitter.addWidget(queue_panel)
        splitter.addWidget(render_panel)
        splitter.addWidget(self.preview_panel)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 3)
        splitter.setSizes([520, 340, 340])
        self.content_layout.addWidget(splitter, 1)
        self.preview_panel.images_changed.connect(self._on_preview_images_changed)
        self.preview_panel.clips_changed.connect(self._on_preview_clips_changed)

        self.job_queue_panel = JobQueuePanel(
            queue_manager=self._job_queue_manager,
            parent=self,
        )
        self.job_queue_panel.status_message.connect(self.status_message)
        self.content_layout.addWidget(self.job_queue_panel)

        self.refresh_button.clicked.connect(self.refresh)
        self.settings_button.clicked.connect(self._show_settings_dialog)
        self.select_all_button.clicked.connect(self._on_select_all_clicked)
        self.select_button.clicked.connect(self._emit_selected)
        self.generate_button.clicked.connect(self._on_generate_clicked)
        self.render_button.clicked.connect(self._on_render_clicked)
        self.open_output_button.clicked.connect(self._on_open_output_clicked)
        self.delete_drafts_button.clicked.connect(self.delete_all_drafts)
        self.delete_all_button.clicked.connect(self.delete_all_videos)
        self.table.doubleClicked.connect(self._emit_selected)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemChanged.connect(self._on_queue_item_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        self._set_queue_enabled(self._videos is not None)
        self._set_render_enabled(self._service is not None)
        self._set_generate_enabled(self._pipeline is not None)
        self.open_output_button.setEnabled(False)

    def _build_toolbar(self) -> None:
        """Build the top action toolbar."""
        toolbar = QHBoxLayout()
        self.refresh_button = QPushButton(tr("video_studio.refresh"))
        self.settings_button = QPushButton(tr("video_studio.settings_panel"))
        self.settings_button.setObjectName("Ghost")
        self.select_all_button = QPushButton(tr("video_studio.select_all"))
        self.select_all_button.setObjectName("Ghost")
        self.select_button = QPushButton(tr("video_studio.open_selected"))
        self.generate_button = QPushButton(tr("video_studio.generate_video"))
        self.generate_button.setObjectName("Primary")
        self.render_button = QPushButton(tr("video_studio.render"))
        self.open_output_button = QPushButton(tr("video_studio.open_output"))
        self.delete_drafts_button = QPushButton(tr("video_studio.delete_drafts"))
        self.delete_all_button = QPushButton(tr("video_studio.delete_all"))
        # Toolbar toggle to show/hide the whole render ("Kết xuất") pane so it
        # can fully get out of the way (no empty column left behind).
        self.render_panel_button = QPushButton(tr("video_studio.render_panel_hide_full"))
        self.render_panel_button.setObjectName("Ghost")
        self.render_panel_button.clicked.connect(self._on_render_panel_button_clicked)
        toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(self.settings_button)
        toolbar.addWidget(self.select_all_button)
        toolbar.addWidget(self.select_button)
        toolbar.addWidget(self.generate_button)
        toolbar.addWidget(self.render_button)
        toolbar.addWidget(self.open_output_button)
        toolbar.addWidget(self.render_panel_button)
        toolbar.addWidget(self.delete_drafts_button)
        toolbar.addWidget(self.delete_all_button)
        toolbar.addStretch(1)
        self.content_layout.addLayout(toolbar)

    def _build_settings_dialog(self) -> None:
        """Build the floating settings dialog opened from the toolbar."""
        self._settings_dialog = QDialog(self)
        self._settings_dialog.setWindowTitle(tr("video_studio.settings_panel"))
        self._settings_dialog.setModal(False)
        self._settings_dialog.resize(620, 720)

        layout = QVBoxLayout(self._settings_dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.settings_panel = SettingsPanel(
            self._settings_dialog,
            show_state_controls=False,
        )
        self.settings_panel.setMinimumWidth(540)
        self.settings_panel.save_button.setEnabled(self._settings is not None)
        self.settings_panel.setting_changed.connect(self.setting_changed)
        self.settings_panel.save_requested.connect(self.save_studio_settings)
        layout.addWidget(self.settings_panel, 1)

    def _show_settings_dialog(self) -> None:
        """Show and focus the settings dialog."""
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _build_queue_panel(self) -> QWidget:
        """Build the queue list panel."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self._lbl_queue = QLabel(tr("video_studio.queue"))
        layout.addWidget(self._lbl_queue)

        layout.addLayout(self._build_filter_bar())

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(k) for k in _COLUMN_KEYS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        install_table_checkboxes(self.table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        return panel

    def _build_filter_bar(self) -> QVBoxLayout:
        """Build the queue filter controls and batch render concurrency row.

        Mirrors the filter pattern used on News Feed/Logs so the operator can
        narrow the queue (e.g. show only failed renders) without scrolling.
        """
        layout = QVBoxLayout()
        layout.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)

        self._lbl_filter = QLabel(tr("video_studio.filter_status"))
        row.addWidget(self._lbl_filter)

        self.status_filter = QComboBox()
        self.status_filter.addItem(tr("video_studio.filter_all"), None)
        for status in RenderStatus:
            self.status_filter.addItem(_render_status_label(status), status)
        self.status_filter.setMinimumWidth(140)
        row.addWidget(self.status_filter)

        self._lbl_category_filter = QLabel(tr("video_studio.filter_category"))
        row.addWidget(self._lbl_category_filter)

        self.category_filter = QComboBox()
        self.category_filter.addItem(tr("video_studio.filter_all"), None)
        self.category_filter.setMinimumWidth(140)
        row.addWidget(self.category_filter)

        self.select_by_button = QPushButton(tr("video_studio.ctx_select_by"))
        self.select_by_button.setObjectName("Ghost")
        self.select_by_menu = self._build_select_by_button_menu()
        self.select_by_button.setMenu(self.select_by_menu)
        row.addWidget(self.select_by_button)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("Search")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText(tr("video_studio.search_placeholder"))
        row.addWidget(self.search_input, 1)

        layout.addLayout(row)

        batch_row = QHBoxLayout()
        batch_row.setSpacing(8)

        self._lbl_queue_concurrency = QLabel(tr("video_studio.render_threads"))
        batch_row.addWidget(self._lbl_queue_concurrency)
        self.queue_concurrency_spin = QSpinBox()
        self.queue_concurrency_spin.setRange(1, 16)
        self.queue_concurrency_spin.setValue(DEFAULT_RENDER_THREADS)
        self.queue_concurrency_spin.setToolTip(tr("video_studio.render_threads_tooltip"))
        batch_row.addWidget(self.queue_concurrency_spin)
        batch_row.addStretch(1)
        layout.addLayout(batch_row)

        # Debounce timer so each keystroke doesn't spawn a worker.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self.refresh)

        # Live ticker: refresh the per-row "edit time" column once a second while
        # any video is actively processing so the elapsed seconds count up in
        # real time rather than only updating when the render finishes.
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed_times)

        self.status_filter.currentIndexChanged.connect(self._on_filter_changed)
        self.category_filter.currentIndexChanged.connect(self._on_filter_changed)
        self.search_input.textChanged.connect(self._on_search_changed)
        return layout

    def _build_select_by_button_menu(self) -> QMenu:
        """Build the visible Select By menu shown above the queue table."""
        menu = QMenu(self.select_by_button)
        self._select_by_button_actions = {}
        for kind, label_key in _SELECT_BY_OPTIONS:
            action = QAction(tr(label_key), menu)
            action.triggered.connect(
                lambda _checked=False, match_kind=kind: self._select_matching_rows(match_kind)
            )
            menu.addAction(action)
            self._select_by_button_actions[kind] = action
        menu.aboutToShow.connect(self._refresh_select_by_button_actions)
        self._refresh_select_by_button_actions()
        return menu

    def _build_render_panel(self) -> QWidget:
        """Build the render controls + progress panel."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self._lbl_render = QLabel(tr("video_studio.render_section"))
        header.addWidget(self._lbl_render)
        header.addStretch(1)
        # Show/hide toggle for the render telemetry block. The collapsed state
        # persists across restarts and can be flipped at any time.
        # In-panel "Ẩn" button: collapses the whole render pane (the toolbar
        # "Hiện kết xuất" button brings it back). Not checkable — it only hides.
        self.render_panel_toggle = QPushButton(tr("video_studio.render_panel_hide"))
        self.render_panel_toggle.setObjectName("Ghost")
        self.render_panel_toggle.clicked.connect(self._on_render_panel_toggle_clicked)
        header.addWidget(self.render_panel_toggle)
        layout.addLayout(header)

        # Collapsible body: everything below the header hides when collapsed.
        self._render_panel_body = QWidget()
        body = QVBoxLayout(self._render_panel_body)
        body.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._render_panel_body)

        controls = QHBoxLayout()
        self.template_combo = QComboBox()
        for template in RenderTemplate:
            self.template_combo.addItem(template.value, template)
        self.resolution_combo = QComboBox()
        for label_key, value in _RESOLUTIONS:
            self.resolution_combo.addItem(tr(label_key), value)
        self._lbl_template = QLabel(tr("video_studio.template"))
        self._lbl_resolution = QLabel(tr("video_studio.resolution"))
        self._lbl_concurrency = QLabel(tr("video_studio.concurrency"))
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 16)
        self.concurrency_spin.setValue(DEFAULT_RENDER_THREADS)
        self.concurrency_spin.setToolTip(tr("video_studio.concurrency_tooltip"))
        self.concurrency_spin.valueChanged.connect(self._sync_queue_concurrency_spin)
        self.concurrency_spin.valueChanged.connect(self._persist_render_thread_count)
        self.queue_concurrency_spin.valueChanged.connect(self._sync_render_concurrency_spin)
        controls.addWidget(self._lbl_template)
        controls.addWidget(self.template_combo)
        controls.addWidget(self._lbl_resolution)
        controls.addWidget(self.resolution_combo)
        controls.addWidget(self._lbl_concurrency)
        controls.addWidget(self.concurrency_spin)
        controls.addStretch(1)
        body.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        body.addWidget(self.progress)

        # Render telemetry (Req 7.1). Metrics without a real source show "n/a"
        # rather than a fabricated value (Req 7.3).
        self.telemetry_caption_labels: dict[str, QLabel] = {}
        self.telemetry_labels: dict[str, QLabel] = {}
        for key in ("task", "eta", "fps", "cpu", "gpu"):
            row = QHBoxLayout()
            caption = QLabel(tr(f"video_studio.progress_{key}"))
            value = QLabel("n/a")
            value.setObjectName("Muted")
            self.telemetry_caption_labels[key] = caption
            self.telemetry_labels[key] = value
            row.addWidget(caption)
            row.addStretch(1)
            row.addWidget(value)
            body.addLayout(row)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        body.addWidget(self.status_label)
        self.batch_status_label = QLabel("")
        self.batch_status_label.setObjectName("Muted")
        body.addWidget(self.batch_status_label)

        self._lbl_quality_gate = QLabel(tr("video_studio.quality_gate"))
        body.addWidget(self._lbl_quality_gate)
        self.quality_gate_caption_labels: dict[str, QLabel] = {}
        self.quality_gate_labels: dict[str, QLabel] = {}
        for key in ("status", "score", "issues", "fixes", "history"):
            row = QHBoxLayout()
            caption = QLabel(tr(f"video_studio.quality_{key}"))
            value = QLabel("")
            value.setObjectName("Muted")
            value.setWordWrap(True)
            self.quality_gate_caption_labels[key] = caption
            self.quality_gate_labels[key] = value
            row.addWidget(caption)
            row.addStretch(1)
            row.addWidget(value, 1)
            body.addLayout(row)
        self._reset_quality_gate_panel()
        layout.addStretch(1)
        return panel

    # --- Enablement ----------------------------------------------------------

    def _set_queue_enabled(self, enabled: bool) -> None:
        """Enable or disable the queue refresh action and its filters."""
        self.refresh_button.setEnabled(enabled)
        self.delete_drafts_button.setEnabled(enabled)
        self.delete_all_button.setEnabled(enabled)
        self.status_filter.setEnabled(enabled)
        self.category_filter.setEnabled(enabled)
        self.select_by_button.setEnabled(enabled and bool(self._row_ids))
        self.search_input.setEnabled(enabled)

    def _set_render_enabled(self, enabled: bool) -> None:
        """Enable or disable the render action."""
        self.render_button.setEnabled(enabled)

    def _set_generate_enabled(self, enabled: bool) -> None:
        """Enable or disable the full-pipeline generate action."""
        self.generate_button.setEnabled(enabled)

    def set_store(self, video_store: VideoStore) -> None:
        """Attach the video store after construction.

        Args:
            video_store: Read port for listing videos.
        """
        self._videos = video_store
        self._set_queue_enabled(True)
        if self.is_loaded:
            self.refresh()

    def set_service(self, render_service: RenderService) -> None:
        """Attach a render service after construction.

        Args:
            render_service: The render service to use.
        """
        self._service = render_service
        self._set_render_enabled(True)

    def set_settings_manager(self, settings_manager: SettingsStore) -> None:
        """Attach the runtime settings store used by the settings panel.

        Args:
            settings_manager: Async key/value settings store.
        """
        self._settings = settings_manager
        self.settings_panel.save_button.setEnabled(True)
        if self.is_loaded:
            self.load_studio_settings()

    def set_pipeline_service(self, pipeline_service: VideoPipelineService) -> None:
        """Attach the content-to-video pipeline service after construction.

        Enables the "Generate Video" action and :meth:`run_pipeline`, which
        produce a finished video from a draft (voice → visuals → render) on a
        background worker.

        Args:
            pipeline_service: The pipeline orchestrator to drive.
        """
        self._pipeline = pipeline_service
        self._set_generate_enabled(True)

    def set_script_tools(self, script_service: Any, script_store: Any) -> None:
        """Attach AI script generation and script persistence dependencies."""
        self._script_service = script_service
        self._script_store = script_store

    def set_voice_service(self, voice_service: Any) -> None:
        """Attach the voice service used by the Generate Voice context action."""
        self._voice_service = voice_service

    def set_queue_manager(self, queue_manager: QueueManager) -> None:
        self._job_queue_manager = queue_manager
        self.job_queue_panel.set_queue_manager(queue_manager)

    def _sync_render_concurrency_spin(self, value: int) -> None:
        """Mirror the queue-bar render-thread spinner into the render panel."""
        blocked = self.concurrency_spin.blockSignals(True)
        self.concurrency_spin.setValue(value)
        self.concurrency_spin.blockSignals(blocked)

    def _sync_queue_concurrency_spin(self, value: int) -> None:
        """Mirror the render-panel concurrency spinner into the queue bar."""
        blocked = self.queue_concurrency_spin.blockSignals(True)
        self.queue_concurrency_spin.setValue(value)
        self.queue_concurrency_spin.blockSignals(blocked)

    def retranslate_ui(self) -> None:
        """Update Video Studio labels/buttons in the active language."""
        self._heading.setText(tr("video_studio.title"))
        self.refresh_button.setText(tr("video_studio.refresh"))
        self.settings_button.setText(tr("video_studio.settings_panel"))
        self._settings_dialog.setWindowTitle(tr("video_studio.settings_panel"))
        self.select_all_button.setText(tr("video_studio.select_all"))
        self.select_button.setText(tr("video_studio.open_selected"))
        self.generate_button.setText(tr("video_studio.generate_video"))
        self.render_button.setText(tr("video_studio.render"))
        self.open_output_button.setText(tr("video_studio.open_output"))
        self.delete_drafts_button.setText(tr("video_studio.delete_drafts"))
        self.delete_all_button.setText(tr("video_studio.delete_all"))

        self._lbl_queue.setText(tr("video_studio.queue"))
        self._lbl_filter.setText(tr("video_studio.filter_status"))
        self._lbl_category_filter.setText(tr("video_studio.filter_category"))
        self.select_by_button.setText(tr("video_studio.ctx_select_by"))
        for kind, label_key in _SELECT_BY_OPTIONS:
            action = self._select_by_button_actions.get(kind)
            if action is not None:
                action.setText(tr(label_key))
        blocked = self.status_filter.blockSignals(True)
        self.status_filter.setItemText(0, tr("video_studio.filter_all"))
        for index in range(1, self.status_filter.count()):
            status = self.status_filter.itemData(index)
            if isinstance(status, RenderStatus):
                self.status_filter.setItemText(index, _render_status_label(status))
        self.status_filter.blockSignals(blocked)
        blocked = self.category_filter.blockSignals(True)
        self.category_filter.setItemText(0, tr("video_studio.filter_all"))
        self.category_filter.blockSignals(blocked)
        self.search_input.setPlaceholderText(tr("video_studio.search_placeholder"))
        self._lbl_queue_concurrency.setText(tr("video_studio.render_threads"))
        self.queue_concurrency_spin.setToolTip(tr("video_studio.render_threads_tooltip"))
        self.table.setHorizontalHeaderLabels([tr(key) for key in _COLUMN_KEYS])

        self._lbl_render.setText(tr("video_studio.render_section"))
        self._set_render_panel_collapsed(self._render_panel_collapsed)
        self._lbl_template.setText(tr("video_studio.template"))
        self._lbl_resolution.setText(tr("video_studio.resolution"))
        self._lbl_concurrency.setText(tr("video_studio.concurrency"))
        self.concurrency_spin.setToolTip(tr("video_studio.concurrency_tooltip"))
        blocked = self.resolution_combo.blockSignals(True)
        for index, (label_key, _value) in enumerate(_RESOLUTIONS):
            if index < self.resolution_combo.count():
                self.resolution_combo.setItemText(index, tr(label_key))
        self.resolution_combo.blockSignals(blocked)
        for key, label in self.telemetry_caption_labels.items():
            label.setText(tr(f"video_studio.progress_{key}"))
        self._lbl_quality_gate.setText(tr("video_studio.quality_gate"))
        for key, label in self.quality_gate_caption_labels.items():
            label.setText(tr(f"video_studio.quality_{key}"))
        selected_id = self.selected_video_id()
        if selected_id is not None:
            self._show_quality_gate_for_video(selected_id)
        else:
            self._reset_quality_gate_panel()

        self.settings_panel.retranslate_ui()
        self.preview_panel.retranslate_ui()
        self.job_queue_panel.retranslate_ui()

    # --- Studio settings persistence ----------------------------------------

    def current_studio_settings(self) -> dict[str, object]:
        """Return the full set of persistable Video Studio settings."""
        values = dict(self.settings_panel.values())
        values[SettingsPanel.STATE_EXPANDED] = self.settings_panel.is_expanded
        values[SettingsPanel.STATE_PINNED] = self.settings_panel.is_pinned
        values[SETTINGS_RENDER_THREADS] = self.concurrency_spin.value()
        values[SETTINGS_RENDER_PANEL_COLLAPSED] = self._render_panel_collapsed
        return values

    def load_studio_settings(self) -> None:
        """Load persisted settings-panel values on a background worker."""
        if self._settings is None:
            return
        worker = self._spawn(self._load_studio_settings)
        worker.finished_ok.connect(self._apply_studio_settings)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _load_studio_settings(self) -> dict[str, object]:
        """Fetch persisted Video Studio settings, defaulting to current UI values."""
        assert self._settings is not None
        logger.info("Video Studio: loading settings...")
        defaults = self.current_studio_settings()
        values = {key: await self._settings.get(key, default) for key, default in defaults.items()}
        await self._merge_script_ai_runtime_settings(values)
        logger.info("Video Studio: loaded settings (%d values).", len(values))
        return values

    async def _merge_script_ai_runtime_settings(self, values: dict[str, object]) -> None:
        """Reflect the shared AI temperature in the Content AI controls.

        The active provider, base URL, API key, and model are configured once
        in the main Settings page (AI Models). Video Studio reuses whatever is
        wired there, so it only mirrors the temperature here.
        """
        assert self._settings is not None
        values["studio.script.temperature"] = await self._settings.get(
            SETTINGS_KEY_AI_TEMPERATURE,
            values.get("studio.script.temperature", 0.7),
        )

    def _apply_studio_settings(self, values: object) -> None:
        """Apply loaded Video Studio settings to the settings panel."""
        if not isinstance(values, dict):
            return
        panel_values = {
            str(key): value
            for key, value in values.items()
            if str(key).startswith("studio.") and not str(key).startswith("studio.panel.")
        }
        # Older saved settings could leave post-render AI review/rerender on.
        # That adds frame sampling, model review, and sometimes a second full
        # encode, so normal Video Studio renders reset to the fast path on load.
        panel_values["studio.edit.ai_review_after_render"] = False
        panel_values["studio.edit.ai_rerender_attempts"] = 0
        if _is_sample_style_choice(panel_values.get("studio.video.style_preset")):
            panel_values.update(_SAMPLE_STYLE_SAVED_SETTING_RESETS)
        self.settings_panel.set_values(panel_values)
        expanded = values.get(SettingsPanel.STATE_EXPANDED)
        if isinstance(expanded, bool):
            self.settings_panel.set_expanded(expanded)
        pinned = values.get(SettingsPanel.STATE_PINNED)
        if isinstance(pinned, bool):
            self.settings_panel.set_pinned(pinned)
        self._apply_render_thread_count(values.get(SETTINGS_RENDER_THREADS, DEFAULT_RENDER_THREADS))
        self._apply_render_panel_collapsed(values.get(SETTINGS_RENDER_PANEL_COLLAPSED, False))

    def _apply_render_thread_count(self, value: object) -> None:
        """Restore the render thread count into the spinner without re-saving.

        Clamps the persisted value to ``1..16`` (falling back to the default on
        bad input) and blocks the spinner's ``valueChanged`` connection while
        restoring so loading does not trigger a redundant background save.
        """
        threads = _int_value(value, DEFAULT_RENDER_THREADS, minimum=1, maximum=16)
        self._restoring_thread_count = True
        try:
            self.concurrency_spin.setValue(threads)
        finally:
            self._restoring_thread_count = False

    def _set_render_panel_collapsed(self, collapsed: bool) -> None:
        """Show or hide the entire render ("Kết xuất") pane.

        When collapsed, the whole pane is removed from view so it leaves no
        empty column — the queue and preview panes take all the width. The
        toolbar button label flips between hide/show and the state persists
        across restarts.
        """
        collapsed = bool(collapsed)
        self._render_panel_collapsed = collapsed
        panel = getattr(self, "_render_panel", None)
        if panel is not None:
            panel.setVisible(not collapsed)
        # Keep the in-panel body visible so it is ready when the pane reappears.
        if getattr(self, "_render_panel_body", None) is not None:
            self._render_panel_body.setVisible(True)
        button = getattr(self, "render_panel_button", None)
        if button is not None:
            button.setText(
                tr("video_studio.render_panel_show_full")
                if collapsed
                else tr("video_studio.render_panel_hide_full")
            )
        toggle = getattr(self, "render_panel_toggle", None)
        if toggle is not None:
            toggle.setText(tr("video_studio.render_panel_hide"))
        self._apply_render_panel_sizing(collapsed)

    def _apply_render_panel_sizing(self, collapsed: bool) -> None:
        """Rebalance the splitter after the render pane is shown/hidden."""
        splitter = getattr(self, "_main_splitter", None)
        if splitter is None:
            return
        total = sum(splitter.sizes()) or 1200
        if collapsed:
            # Render pane hidden (width 0): split between queue and preview.
            splitter.setSizes([int(total * 0.62), 0, int(total * 0.38)])
        else:
            splitter.setSizes([int(total * 0.45), int(total * 0.27), int(total * 0.28)])

    def _on_render_panel_button_clicked(self) -> None:
        """Toolbar toggle: flip the render pane visibility and persist it."""
        collapsed = not self._render_panel_collapsed
        self._set_render_panel_collapsed(collapsed)
        self._persist_render_panel_collapsed(collapsed)

    def _on_render_panel_toggle_clicked(self) -> None:
        """In-panel hide button: collapse the render pane and persist it."""
        self._set_render_panel_collapsed(True)
        self._persist_render_panel_collapsed(True)

    def _persist_render_panel_collapsed(self, collapsed: bool) -> None:
        """Auto-save the render-panel collapsed state (skips during restore)."""
        if self._restoring_render_panel or self._settings is None:
            return
        worker = self._spawn(lambda: self._save_render_panel_collapsed(bool(collapsed)))
        worker.error.connect(self._emit_error)
        worker.start()

    async def _save_render_panel_collapsed(self, collapsed: bool) -> None:
        """Persist the render-panel collapsed state under its settings key."""
        assert self._settings is not None
        await self._settings.set(SETTINGS_RENDER_PANEL_COLLAPSED, bool(collapsed))

    def _apply_render_panel_collapsed(self, value: object) -> None:
        """Restore the persisted render-panel collapsed state without re-saving."""
        collapsed = _bool_setting(value, default=False)
        self._restoring_render_panel = True
        try:
            self._set_render_panel_collapsed(collapsed)
        finally:
            self._restoring_render_panel = False

    def _persist_render_thread_count(self, value: int) -> None:
        """Auto-save the render thread count on every spinner change.

        Skips the save while a persisted value is being restored (guarded by
        :attr:`_restoring_thread_count`) and when no settings store is attached.
        A read/write failure is surfaced via the page's error slot and never
        crashes or blocks the UI.
        """
        if self._restoring_thread_count or self._settings is None:
            return
        threads = max(1, min(16, int(value)))
        worker = self._spawn(lambda: self._save_render_thread_count(threads))
        worker.error.connect(self._emit_error)
        worker.start()

    async def _save_render_thread_count(self, value: int) -> None:
        """Persist the render thread count under the namespaced settings key."""
        assert self._settings is not None
        await self._settings.set(SETTINGS_RENDER_THREADS, value)

    def save_studio_settings(self) -> None:
        """Persist the current settings-panel values on a background worker."""
        if self._settings is None:
            self._emit_error(tr("settings.settings_unavailable"))
            return
        values = self.current_studio_settings()
        self.settings_panel.save_button.setEnabled(False)
        worker = self._spawn(lambda: self._save_studio_settings(values))
        worker.finished_ok.connect(lambda _result: self._on_studio_settings_saved())
        worker.error.connect(self._on_studio_settings_error)
        worker.start()

    async def _save_studio_settings(self, values: dict[str, object]) -> None:
        """Persist each Video Studio settings value."""
        assert self._settings is not None
        logger.info("Video Studio: saving settings (%d values).", len(values))
        for key, value in values.items():
            await self._settings.set(key, value)
        await self._save_script_ai_runtime_settings(values)
        logger.info("Video Studio: settings saved.")

    async def _save_script_ai_runtime_settings(self, values: dict[str, object]) -> None:
        """Persist the shared AI temperature from the Content AI controls.

        Provider, base URL, API key, and model live in the main Settings page
        (AI Models) and are intentionally not written from here, so saving
        Video Studio settings never clobbers the central AI configuration.
        """
        assert self._settings is not None
        temperature = _float_value(
            values.get("studio.script.temperature"),
            0.7,
            minimum=0.0,
            maximum=2.0,
        )
        await self._settings.set(SETTINGS_KEY_AI_TEMPERATURE, temperature)

    def _on_studio_settings_saved(self) -> None:
        """Re-enable the save action and report success."""
        self.settings_panel.save_button.setEnabled(self._settings is not None)
        self.status_message.emit(tr("video_studio.settings_saved"))

    def _on_studio_settings_error(self, message: str) -> None:
        """Re-enable the save action and report failure."""
        self.settings_panel.save_button.setEnabled(self._settings is not None)
        logger.error("Video Studio: settings save failed: %s", message)
        self._emit_error(message)

    def run_pipeline(self, video_id: int, *, resolution: str | None = None) -> None:
        """Produce a finished video from a draft via the pipeline (Req 20).

        Runs voice → visuals → render on a background :class:`PipelineWorker`,
        reflecting each stage on the progress bar/status label. No-op (with a
        guidance message) when no pipeline service is attached. This is the
        canonical entry point; the toolbar "Generate Video" button and the
        cross-page handoff both route through it.

        Args:
            video_id: The draft video id to produce.
            resolution: Optional output resolution label; defaults to the
                current selection.
        """
        if self._pipeline is None:
            self.status_message.emit(tr("video_studio.generate_unavailable"))
            return
        self._show_video_logs()
        target_resolution = resolution or self.selected_resolution()
        logger.info(
            "Video Studio: starting pipeline for video_id=%d (resolution=%s).",
            video_id,
            target_resolution,
        )
        self.generate_button.setEnabled(False)
        self.render_button.setEnabled(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status_label.setText(tr("video_studio.generating"))
        # Start the ETA clock and show the first task immediately.
        import time

        self._pipeline_started_at = time.monotonic()
        self.telemetry_labels["task"].setText(tr("video_studio.generating"))
        self.telemetry_labels["eta"].setText("n/a")
        self._start_pipeline_worker(video_id, resolution=target_resolution)

    def _start_pipeline_worker(
        self,
        video_id: int,
        *,
        resolution: str | None = None,
    ) -> None:
        """Start one pipeline worker and connect it to single or batch handlers."""
        if self._pipeline is None:
            self.status_message.emit(tr("video_studio.generate_unavailable"))
            return
        target_resolution = resolution or self.selected_resolution()
        overlay_options = self.overlay_options()
        output_dir = self._custom_output_dirs.get(video_id)
        if output_dir:
            overlay_options["output_dir"] = output_dir
        # Seed this video's own progress state so concurrent renders never share
        # one bar and the queue/preview reflect each video independently.
        import time

        self._video_progress[video_id] = _VideoProgress(
            percent=0,
            stage=tr("video_studio.generating"),
            started_at=time.monotonic(),
        )
        self._quality_gate_by_video.pop(video_id, None)
        if video_id == self.selected_video_id():
            self._reset_quality_gate_panel()
        self._set_row_progress(video_id, 0)
        self._set_row_elapsed(video_id, _format_seconds(0))
        worker = PipelineWorker(
            self._pipeline,
            video_id,
            resolution=target_resolution,
            voice_id=self.selected_voice(),
            overlay_options=overlay_options,
            visuals_override=self._selected_visuals_for_video(video_id),
        )
        worker.progress.connect(
            lambda stage, percent, vid=video_id: self._on_video_progress(vid, stage, percent)
        )
        if video_id in self._batch_running:
            worker.finished_ok.connect(
                lambda output_path, vid=video_id: self._on_batch_pipeline_finished(vid, output_path)
            )
            worker.error.connect(
                lambda message, vid=video_id: self._on_batch_pipeline_error(vid, message)
            )
        else:
            worker.finished_ok.connect(
                lambda output_path, vid=video_id: self._on_pipeline_finished(output_path, vid)
            )
            worker.error.connect(self._on_pipeline_error)
        self._track(worker)
        worker.start()

    def run_pipeline_many(
        self,
        video_ids: list[int],
        *,
        resolution: str | None = None,
        max_concurrent: int = 1,
    ) -> None:
        """Run the full pipeline for many draft videos as a bounded queue.

        Starts up to ``max_concurrent`` workers at a time, then fills each free
        slot as a worker finishes. Each worker failure is isolated so the rest
        of the batch can continue.

        Args:
            video_ids: Draft video ids to generate.
            resolution: Optional output resolution label.
            max_concurrent: Requested concurrency. Values below 1 are clamped.
        """
        ids: list[int] = []
        seen: set[int] = set()
        for raw_id in video_ids:
            try:
                video_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if video_id > 0 and video_id not in seen:
                ids.append(video_id)
                seen.add(video_id)
        if not ids:
            self.status_message.emit(tr("video_studio.no_batch_videos"))
            return
        if self._pipeline is None:
            self.status_message.emit(tr("video_studio.generate_unavailable"))
            return
        self._show_video_logs()
        self._batch_video_queue = ids
        self._batch_running = set()
        self._batch_total = len(ids)
        self._batch_done = 0
        self._batch_failed = 0
        self._batch_resolution = resolution or self.selected_resolution()
        try:
            requested = int(max_concurrent)
        except (TypeError, ValueError):
            requested = 1
        self._batch_max_concurrent = max(
            1,
            min(_MAX_RENDER_PIPELINE_CONCURRENCY, requested),
        )
        self.generate_button.setEnabled(False)
        self.render_button.setEnabled(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status_label.setText(tr("video_studio.generating"))
        self.telemetry_labels["task"].setText(tr("video_studio.generating"))
        self.telemetry_labels["eta"].setText("n/a")
        import time

        self._pipeline_started_at = time.monotonic()
        self._update_batch_status()
        self._start_next_batch_videos()

    def _start_next_batch_videos(self) -> None:
        """Fill available batch slots until the concurrency limit is reached."""
        while self._batch_video_queue and len(self._batch_running) < self._batch_max_concurrent:
            next_video_id = self._batch_video_queue.pop(0)
            self._batch_running.add(next_video_id)
            self._start_pipeline_worker(next_video_id, resolution=self._batch_resolution)
        self._update_batch_status()

    def _update_batch_status(self) -> None:
        """Update the batch render summary label."""
        if self._batch_total <= 0:
            self.batch_status_label.setText("")
            return
        remaining = max(0, self._batch_total - self._batch_done - self._batch_failed)
        self.batch_status_label.setText(
            tr(
                "video_studio.batch_status",
                done=self._batch_done,
                failed=self._batch_failed,
                remaining=remaining,
                total=self._batch_total,
            )
        )

    def _finish_batch_if_idle(self) -> None:
        """Re-enable actions after every queued and running batch item finishes."""
        if self._batch_video_queue or self._batch_running:
            return
        self._set_generate_enabled(self._pipeline is not None)
        self.render_button.setEnabled(self._service is not None)

    def _reset_quality_gate_panel(self) -> None:
        """Show the neutral quality-gate state when no review is available."""
        labels = getattr(self, "quality_gate_labels", {})
        if not labels:
            return
        labels["status"].setText(tr("video_studio.quality_not_reviewed"))
        labels["score"].setText("n/a")
        labels["issues"].setText(tr("video_studio.quality_none"))
        labels["fixes"].setText(tr("video_studio.quality_none"))
        labels["history"].setText(tr("video_studio.quality_none"))

    def _capture_pipeline_quality_gate(self, video_id: int) -> VideoQualityGateState | None:
        """Read the latest quality gate result from the attached pipeline."""
        if self._pipeline is None:
            return None
        latest = getattr(self._pipeline, "latest_quality_gate", None)
        if not callable(latest):
            return None
        state = latest(video_id)
        if not isinstance(state, VideoQualityGateState):
            return None
        self._quality_gate_by_video[video_id] = state
        return state

    def _apply_quality_gate_state(
        self, video_id: int, state: VideoQualityGateState
    ) -> None:
        """Store and display a quality gate state for a rendered video."""
        self._quality_gate_by_video[video_id] = state
        self._show_quality_gate_state(state)

    def _show_quality_gate_for_video(self, video_id: int) -> None:
        """Show quality state for ``video_id`` or a neutral not-reviewed state."""
        state = self._quality_gate_by_video.get(video_id)
        if state is None:
            self._reset_quality_gate_panel()
            return
        self._show_quality_gate_state(state)

    def _show_quality_gate_state(self, state: VideoQualityGateState) -> None:
        labels = self.quality_gate_labels
        labels["status"].setText(_quality_gate_status_text(state))
        labels["score"].setText(_quality_gate_score_text(state))
        labels["issues"].setText(_quality_gate_issues_text(state))
        labels["fixes"].setText(_quality_gate_fixes_text(state))
        labels["history"].setText(_quality_gate_history_text(state))

    def _can_publish_selected(self) -> bool:
        """Return whether the selected completed video is publish-ready."""
        if self.selected_output_path() is None:
            return False
        video_id = self.selected_video_id()
        if video_id is None:
            return False
        state = self._quality_gate_by_video.get(video_id)
        return True if state is None else bool(state.publish_ready)

    def _publish_block_reason(self) -> str:
        """Return the status message/tooltip explaining why publish is blocked."""
        if self.selected_output_path() is None:
            return tr("video_studio.no_output")
        video_id = self.selected_video_id()
        state = self._quality_gate_by_video.get(video_id) if video_id is not None else None
        if state is not None and not state.publish_ready:
            return tr("video_studio.quality_not_publish_ready")
        return tr("video_studio.no_output")

    # --- Queue ---------------------------------------------------------------

    def on_first_show(self) -> None:
        """Lazily load the video queue on first display (Req 15.7)."""
        self.load_studio_settings()
        self.refresh()
        self.job_queue_panel.refresh()

    def refresh(self) -> None:
        """Reload recent videos from the store into the table.

        Honors the current "select by" status filter and the title search box.
        """
        if self._videos is None:
            return
        status = self.selected_status_filter()
        category = self.selected_category_filter()
        search = self.search_input.text().strip().lower()
        logger.info(
            "Video Studio: refreshing video queue (status=%s, category=%s, search=%r)...",
            status.value if status is not None else "all",
            category or "all",
            search,
        )
        worker = self._spawn(lambda: self._load_videos(status, search, category))
        worker.finished_ok.connect(self._apply_videos)
        worker.error.connect(self._emit_error)
        worker.start()

    def selected_status_filter(self) -> RenderStatus | None:
        """Return the render status selected in the filter, or None for all."""
        data = self.status_filter.currentData()
        return data if isinstance(data, RenderStatus) else None

    def selected_category_filter(self) -> str | None:
        """Return the selected category filter, or None for all categories."""
        data = self.category_filter.currentData()
        return str(data) if data else None

    def _on_filter_changed(self, _index: int) -> None:
        """Reload the queue when the status filter changes."""
        self.refresh()

    def _on_search_changed(self, _text: str) -> None:
        """Restart the debounce timer so search reloads after a short pause."""
        self._search_timer.start()

    def _on_select_all_clicked(self) -> None:
        """Check all visible video rows in the queue table."""
        column = 0
        checked_any = False
        for row in range(self.table.rowCount()):
            item = self.table.item(row, column)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)
                checked_any = True
        if checked_any:
            self.status_message.emit(
                tr("video_studio.selected_matching", count=self.table.rowCount())
            )

    def delete_all_drafts(self) -> None:
        """Delete all pending video drafts after operator confirmation."""
        if self._videos is None:
            self._emit_error(tr("video_studio.queue_unavailable"))
            return
        confirm = QMessageBox.question(
            self,
            tr("video_studio.delete_drafts_title"),
            tr("video_studio.delete_drafts_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self.delete_drafts_button.setEnabled(False)
        worker = self._spawn(self._delete_all_drafts)
        worker.finished_ok.connect(self._on_drafts_deleted)
        worker.error.connect(self._on_delete_drafts_error)
        worker.start()

    async def _delete_all_drafts(self) -> int:
        """Delete pending draft rows from the store."""
        assert self._videos is not None
        return await self._videos.delete_by_status(RenderStatus.PENDING)

    def _on_drafts_deleted(self, count: object) -> None:
        """Refresh the queue after deleting pending drafts."""
        self.delete_drafts_button.setEnabled(self._videos is not None)
        removed = count if isinstance(count, int) else 0
        self.preview_panel.clear()
        self.status_message.emit(tr("video_studio.drafts_deleted", count=removed))
        self.refresh()

    def _on_delete_drafts_error(self, message: str) -> None:
        """Re-enable the draft-delete action and surface the failure."""
        self.delete_drafts_button.setEnabled(self._videos is not None)
        self._emit_error(message)

    def delete_all_videos(self) -> None:
        """Delete every video row in the queue after operator confirmation."""
        if self._videos is None:
            self._emit_error(tr("video_studio.queue_unavailable"))
            return
        confirm = QMessageBox.question(
            self,
            tr("video_studio.delete_all_title"),
            tr("video_studio.delete_all_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self.delete_all_button.setEnabled(False)
        worker = self._spawn(self._delete_all_videos)
        worker.finished_ok.connect(self._on_all_videos_deleted)
        worker.error.connect(self._on_delete_all_error)
        worker.start()

    async def _delete_all_videos(self) -> int:
        """Delete videos across every render status from the store."""
        assert self._videos is not None
        removed = 0
        for status in RenderStatus:
            removed += await self._videos.delete_by_status(status)
        return removed

    def _on_all_videos_deleted(self, count: object) -> None:
        """Refresh the queue after deleting all videos."""
        self.delete_all_button.setEnabled(self._videos is not None)
        removed = count if isinstance(count, int) else 0
        self.preview_panel.clear()
        self.status_message.emit(tr("video_studio.all_deleted", count=removed))
        self.refresh()

    def _on_delete_all_error(self, message: str) -> None:
        """Re-enable the all-delete action and surface the failure."""
        self.delete_all_button.setEnabled(self._videos is not None)
        self._emit_error(message)

    async def _load_videos(
        self,
        status: RenderStatus | None = None,
        search: str = "",
        category: str | None = None,
    ) -> list[Any]:
        """Fetch recent videos from the store, filtered by status and title.

        The status filter is pushed down to the store as an equality filter; the
        title search is applied in-memory against the loaded page so the queue
        stays a lightweight read.

        Args:
            status: Optional render status to filter by; None means all.
            search: Optional case-insensitive substring matched on the title.

        Returns:
            Up to :data:`QUEUE_LIMIT` matching video rows, newest first.
        """
        assert self._videos is not None
        filters = {"render_status": status} if status is not None else None
        detailed = getattr(self._videos, "list_detailed", None)
        used_detailed = callable(detailed)
        if used_detailed:
            rows = await detailed(
                status=status,
                search=search or None,
                order_by="created_at",
                descending=True,
                limit=QUEUE_LIMIT,
            )
        else:
            rows = await self._videos.list(
                filters=filters,
                order_by="created_at",
                descending=True,
                limit=QUEUE_LIMIT,
            )
        if category:
            category_key = _selection_key(category)
            rows = [
                row
                for row in rows
                if _selection_key(self._category_for_video(row)) == category_key
            ]
        if search and not used_detailed:
            rows = [
                row
                for row in rows
                if search in str(getattr(row, "title", "") or "").lower()
                or search in str(getattr(row, "template", "") or "").lower()
                or search in self._category_for_video(row).lower()
            ]
        return rows

    def _article_for_video(self, video: object) -> object | None:
        return getattr(video, "article", None)

    def _script_for_video(self, video: object) -> object | None:
        return getattr(video, "script", None)

    def _template_for_video(self, video: object) -> str:
        item = getattr(video, "item", None)
        return _first_text(getattr(video, "template", None), getattr(item, "template", None))

    def _duration_for_video(self, video: object) -> object:
        item = getattr(video, "item", None)
        script = self._script_for_video(video)
        voice = getattr(video, "voice", None)
        for value in (
            getattr(video, "duration_sec", None),
            getattr(item, "duration_sec", None),
            getattr(voice, "duration_sec", None),
            getattr(script, "estimated_duration", None),
        ):
            if isinstance(value, int | float):
                return value
        return None

    def _created_for_video(self, video: object) -> object:
        item = getattr(video, "item", None)
        return getattr(video, "created_at", None) or getattr(item, "created_at", None)

    def _edit_elapsed_for_video(self, video: object) -> str:
        """Return how long editing/processing this video took, as ``Xm Ys``.

        Prefers live in-session state: a running video shows the seconds counted
        so far, and a finished/failed one shows its frozen total. Otherwise it
        falls back to the persisted span (``updated_at``/``completed_at`` minus
        ``created_at``) so reloaded rows still show a duration.
        """
        import time

        video_id = self._video_id_for_video(video)
        state = self._video_progress.get(video_id) if video_id is not None else None
        if state is not None:
            if state.elapsed_text is not None:
                return state.elapsed_text
            if state.started_at is not None and not state.done and not state.failed:
                return _format_seconds(time.monotonic() - state.started_at)

        item = getattr(video, "item", None)
        start = getattr(video, "created_at", None) or getattr(item, "created_at", None)
        end = (
            getattr(video, "updated_at", None)
            or getattr(item, "updated_at", None)
            or getattr(video, "completed_at", None)
            or getattr(item, "completed_at", None)
        )
        return _format_elapsed(start, end)

    def _progress_for_video(self, video: object) -> object:
        item = getattr(video, "item", None)
        progress = getattr(video, "render_progress", None)
        return progress if progress is not None else getattr(item, "render_progress", None)

    def _status_value_for_video(self, video: object) -> str:
        item = getattr(video, "item", None)
        return _first_text(
            _format_enum(getattr(video, "render_status", None)),
            _format_enum(getattr(item, "render_status", None)),
        )

    def _status_label_for_video(self, video: object) -> str:
        status = self._status_value_for_video(video)
        if status:
            try:
                return _render_status_label(RenderStatus(status))
            except ValueError:
                return status
        return ""

    def _source_name_for_video(self, video: object) -> str:
        item = getattr(video, "item", None)
        article = self._article_for_video(video)
        source = getattr(article, "source", None) if article is not None else None
        return _first_text(
            getattr(video, "source_name", None),
            getattr(item, "source_name", None),
            getattr(source, "name", None),
        )

    def _category_for_video(self, video: object) -> str:
        """Return the article/category label shown in the queue table."""
        item = getattr(video, "item", None)
        article = self._article_for_video(video)
        script = self._script_for_video(video)
        return _first_text(
            getattr(video, "category", None),
            getattr(item, "category", None),
            getattr(article, "category", None) if article is not None else None,
            _first_sequence_text(getattr(article, "tags", None) if article is not None else None),
            _first_sequence_text(getattr(script, "keywords", None) if script is not None else None),
        )

    def _topic_for_video(self, video: object) -> str:
        """Return the best topical label for grouping visible videos."""
        return _first_text(
            self._category_for_video(video),
            self._source_name_for_video(video),
            self._template_for_video(video),
        )

    def _select_keys_for_video(self, video: object) -> dict[str, str]:
        """Return normalized row keys used by context-menu selection."""
        return {
            "category": _selection_key(self._category_for_video(video)),
            "topic": _selection_key(self._topic_for_video(video)),
            "source": _selection_key(self._source_name_for_video(video)),
            "status": _selection_key(self._status_value_for_video(video)),
            "template": _selection_key(self._template_for_video(video)),
        }

    def _video_id_for_video(self, video: object) -> int:
        item = getattr(video, "item", None)
        video_id = getattr(video, "id", None)
        if video_id is None and item is not None:
            video_id = getattr(item, "id", None)
        try:
            return int(video_id)
        except (TypeError, ValueError):
            return -1

    def _preview_title(self, video: object) -> str:
        item = getattr(video, "item", None)
        script = getattr(video, "script", None)
        article = self._article_for_video(video)
        video_id = getattr(video, "id", None)
        if video_id is None and item is not None:
            video_id = getattr(item, "id", None)
        fallback = f"Video #{video_id}" if video_id not in (None, "") else ""
        return _first_text(
            getattr(video, "title", None),
            getattr(item, "title", None),
            getattr(article, "title", None),
            getattr(video, "article_title", None),
            getattr(item, "article_title", None),
            getattr(script, "title", None),
            fallback,
        )

    def _thumbnail_path_for_video(self, video: object) -> str | None:
        item = getattr(video, "item", None)
        direct = _first_text(
            getattr(video, "thumbnail_path", None),
            getattr(item, "thumbnail_path", None),
        )
        if direct:
            return direct
        for thumb in getattr(video, "thumbnails", []) or []:
            path = _text_attr(thumb, "file_path")
            if path:
                return path
        article = getattr(video, "article", None)
        images = getattr(article, "images", None) if article is not None else None
        if isinstance(images, list) and images:
            first = images[0]
            if isinstance(first, str) and first:
                return first
            if isinstance(first, dict) and isinstance(first.get("url"), str):
                return str(first["url"])
        return None

    def _image_paths_for_video(self, video: object) -> list[str]:
        """Return every known image path/URL for the selected video preview."""
        item = getattr(video, "item", None)
        article = getattr(video, "article", None)
        if article is None and item is not None:
            article = getattr(item, "article", None)
        paths: list[str] = []
        seen: set[str] = set()

        _append_image_path(paths, seen, getattr(video, "thumbnail_path", None))
        _append_image_path(paths, seen, getattr(item, "thumbnail_path", None))
        for thumb in getattr(video, "thumbnails", []) or []:
            _append_image_entry(paths, seen, thumb)

        for source in (video, item):
            for attr in ("image_paths", "images", "visuals"):
                raw = getattr(source, attr, None)
                if isinstance(raw, list | tuple | set):
                    for entry in raw:
                        _append_image_entry(paths, seen, entry)
                else:
                    _append_image_entry(paths, seen, raw)

        raw_images = getattr(article, "images", None) if article is not None else None
        if isinstance(raw_images, list | tuple | set):
            for entry in raw_images:
                _append_image_entry(paths, seen, entry)
        else:
            _append_image_entry(paths, seen, raw_images)

        for asset in getattr(article, "assets", []) or []:
            _append_image_entry(paths, seen, asset)
        return paths

    def _clip_paths_for_video(self, video: object) -> list[str]:
        """Return scraped article video clip paths/URLs for the preview.

        Only ``type="video"`` assets count; image assets are excluded so the
        scraped-video gallery shows exactly the editorial clips crawled from the
        source article (the same clips the render auto-includes).
        """
        item = getattr(video, "item", None)
        article = getattr(video, "article", None)
        if article is None and item is not None:
            article = getattr(item, "article", None)
        paths: list[str] = []
        seen: set[str] = set()
        for asset in getattr(article, "assets", []) or []:
            media_type = _text_attr(asset, "type").lower()
            if media_type != "video":
                continue
            _append_image_path(
                paths,
                seen,
                getattr(asset, "local_path", None) or getattr(asset, "url", None),
            )
        return paths

    def _video_path_for_video(self, video: object) -> str | None:
        item = getattr(video, "item", None)
        direct = _first_text(
            getattr(video, "file_path", None),
            getattr(item, "file_path", None),
        )
        return direct or None

    def _subtitle_text_for_video(self, video: object) -> str | None:
        direct = _first_text(
            getattr(video, "script_text", None),
            getattr(video, "subtitle_text", None),
            getattr(video, "narration", None),
        )
        if direct:
            return direct
        script = getattr(video, "script", None)
        parts = [
            _text_attr(script, "hook"),
            _text_attr(script, "body"),
            _text_attr(script, "ending"),
        ]
        text = "\n\n".join(part for part in parts if part)
        return text or None

    def _timeline_summary_for_video(self, video: object) -> str | None:
        item = getattr(video, "item", None)
        lines: list[str] = []
        source_name = self._source_name_for_video(video)
        if source_name:
            lines.append(f"Source: {source_name}")
        article_title = self._preview_title(video)
        if article_title:
            title_label = tr("video_studio.col_title")
            lines.append(f"{title_label}: {article_title}")
        status = self._status_label_for_video(video)
        if status:
            label = tr("video_studio.col_status")
            lines.append(f"{label}: {status}")
        template = self._template_for_video(video)
        if template:
            label = tr("video_studio.col_template")
            lines.append(f"{label}: {template}")
        duration = self._duration_for_video(video)
        if duration is not None:
            label = tr("video_studio.col_duration")
            lines.append(f"{label}: {_format_duration(duration)}")
        progress = self._progress_for_video(video)
        if progress is not None:
            label = tr("video_studio.col_progress")
            lines.append(f"{label}: {_format_progress(progress)}")
        resolution = _first_text(
            getattr(video, "resolution", None),
            getattr(item, "resolution", None),
        )
        if resolution:
            label = tr("video_studio.resolution").rstrip(":")
            lines.append(f"{label}: {resolution}")
        return "\n".join(lines) if lines else None

    def _preview_data_from_video(self, video: object) -> PreviewData:
        image_paths = self._image_paths_for_video(video)
        return PreviewData(
            video_id=self._video_id_for_video(video),
            title=self._preview_title(video),
            thumbnail_path=self._thumbnail_path_for_video(video)
            or (image_paths[0] if image_paths else None),
            subtitle_text=self._subtitle_text_for_video(video),
            timeline_summary=self._timeline_summary_for_video(video),
            video_path=self._video_path_for_video(video),
            image_paths=image_paths,
            clip_paths=self._clip_paths_for_video(video),
        )

    def _apply_videos(self, videos: object) -> None:
        """Populate the table from a list of video rows."""
        if not isinstance(videos, list):
            return
        self._refresh_category_filter_options(videos)
        self._row_ids = []
        self._row_paths = []
        self._row_statuses = []
        self._row_previews = []
        self._row_select_keys = []
        self.table.setRowCount(len(videos))
        for row, video in enumerate(videos):
            video_id = getattr(video, "id", None)
            self._row_ids.append(int(video_id) if video_id is not None else -1)
            file_path = getattr(video, "file_path", None)
            self._row_paths.append(str(file_path) if file_path else None)
            self._row_statuses.append(_format_enum(getattr(video, "render_status", None)))
            self._row_previews.append(self._preview_data_from_video(video))
            self._row_ids[-1] = self._video_id_for_video(video)
            self._row_paths[-1] = self._video_path_for_video(video)
            self._row_statuses[-1] = self._status_value_for_video(video)
            self._row_select_keys.append(self._select_keys_for_video(video))
            values = (
                _format_enum(getattr(video, "render_status", None)),
                str(getattr(video, "title", "") or getattr(video, "template", "")),
                _format_duration(getattr(video, "duration_sec", None)),
                str(getattr(video, "template", "")),
                _format_created(getattr(video, "created_at", None)),
                _format_elapsed(
                    getattr(video, "created_at", None),
                    getattr(video, "updated_at", None),
                ),
                _format_progress(getattr(video, "render_progress", None)),
            )
            values = (
                self._status_label_for_video(video),
                self._preview_title(video) or self._template_for_video(video),
                self._category_for_video(video),
                _format_duration(self._duration_for_video(video)),
                self._template_for_video(video),
                _format_created(self._created_for_video(video)),
                self._edit_elapsed_for_video(video),
                _format_progress(self._progress_for_video(video)),
            )
            for col, text in enumerate(values):
                item = make_checkable_item(text) if col == 0 else QTableWidgetItem(text)
                if col != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)
        # Overlay any live in-flight progress so a mid-batch refresh does not
        # reset the queue's progress column back to the stale DB value.
        for video_id, state in self._video_progress.items():
            self._set_row_progress(video_id, state.percent)
        self._refresh_select_by_button_actions()
        self.status_message.emit(tr("video_studio.loaded_videos", count=len(videos)))

    def _refresh_category_filter_options(self, videos: list[Any]) -> None:
        """Populate the category filter from loaded queue rows."""
        current = self.selected_category_filter()
        categories = sorted(
            {
                category
                for video in videos
                if (category := self._category_for_video(video))
            },
            key=str.casefold,
        )
        blocked = self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem(tr("video_studio.filter_all"), None)
        for category in categories:
            self.category_filter.addItem(category, category)
        if current:
            for index in range(self.category_filter.count()):
                if self.category_filter.itemData(index) == current:
                    self.category_filter.setCurrentIndex(index)
                    break
        self.category_filter.blockSignals(blocked)

    def selected_video_id(self) -> int | None:
        """Return the id of the currently selected video, if any."""
        row = self.table.currentRow()
        if 0 <= row < len(self._row_ids) and self._row_ids[row] >= 0:
            return self._row_ids[row]
        return None

    def selected_video_ids(self) -> list[int]:
        """Return all selected video ids in table order for batch actions."""
        rows: set[int] = set(checked_or_selected_table_rows(self.table))
        if not rows:
            current = self.table.currentRow()
            if current >= 0:
                rows.add(current)
        return [
            self._row_ids[row]
            for row in sorted(rows)
            if 0 <= row < len(self._row_ids) and self._row_ids[row] >= 0
        ]

    def selected_output_path(self) -> str | None:
        """Return the output file path of the selected row when it is done.

        Only rows whose render finished successfully (status ``done``) and that
        carry a stored ``file_path`` are considered playable; any other row
        returns ``None`` so the "Open Video" action stays disabled.
        """
        row = self.table.currentRow()
        if not (0 <= row < len(self._row_paths)):
            return None
        if self._row_statuses[row] != RenderStatus.DONE.value:
            return None
        return self._row_paths[row]

    def _can_open_selected(self) -> bool:
        """Return whether an "Open Video" action should be enabled.

        True when the selected row has a stored output path, or when the row is
        a completed render and a last-produced output exists for this session
        (covers rows rendered before file paths were persisted).
        """
        if self.selected_output_path() is not None:
            return True
        row = self.table.currentRow()
        if not (0 <= row < len(self._row_statuses)):
            return False
        is_done = self._row_statuses[row] == RenderStatus.DONE.value
        return is_done and bool(self._last_output_path)

    def _emit_selected(self) -> None:
        """Emit :attr:`video_selected` for the current selection."""
        video_id = self.selected_video_id()
        if video_id is None:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        self.video_selected.emit(video_id)

    def _preview_row(self) -> int | None:
        """Return the table row whose images/preview drive the right-hand panel.

        The preview follows the row *checkboxes*, not just the highlighted row:
        when nothing is ticked there is no current video (so the preview
        clears), and when several rows are ticked the most recently ticked one
        wins. The current row is treated as the most recent interaction (ticking
        a box makes that row current); if it is no longer ticked we fall back to
        the last ticked row.

        Returns:
            The row index driving the preview, or ``None`` when no row is
            checked.
        """
        checked = checked_table_rows(self.table)
        if not checked:
            return None
        current = self.table.currentRow()
        return current if current in checked else checked[-1]

    def _on_selection_changed(self) -> None:
        """Check the current row and refresh preview surfaces (Req 6.3)."""
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if (
            item is not None
            and item.flags() & Qt.ItemFlag.ItemIsUserCheckable
            and item.checkState() != Qt.CheckState.Checked
        ):
            item.setCheckState(Qt.CheckState.Checked)
        self._refresh_video_preview()

    def _on_queue_item_changed(self, item: QTableWidgetItem) -> None:
        """Refresh preview when a queue checkbox is checked or unchecked."""
        if item.column() != 0 or not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        self._refresh_video_preview()

    def _refresh_video_preview(self) -> None:
        """Update the preview surfaces to reflect the checked row."""
        self._refresh_select_by_button_actions()
        row = self._preview_row()
        if row is None or not (0 <= row < len(self._row_ids)) or self._row_ids[row] < 0:
            self.preview_panel.clear()
            self._reset_quality_gate_panel()
            return
        video_id = self._row_ids[row]
        # Mirror the selected video's own render progress into the right-hand
        # panel so picking a different row shows that video's state, not a
        # single global bar shared across all concurrent renders.
        if video_id in self._video_progress:
            self._render_panel_show_video(video_id)
        else:
            self._show_quality_gate_for_video(video_id)
        if 0 <= row < len(self._row_previews):
            data = replace(self._row_previews[row], video_id=video_id)
            if (
                not data.video_path
                and 0 <= row < len(self._row_statuses)
                and self._row_statuses[row] == RenderStatus.DONE.value
                and self._last_output_path
            ):
                data = replace(data, video_path=self._last_output_path)
            self.preview_panel.show_video(data)
            return
        title_item = self.table.item(row, 1)
        subtitle_item = self.table.item(row, 3)  # template column as a hint
        self.preview_panel.show_video(
            PreviewData(
                video_id=video_id,
                title=title_item.text() if title_item else "",
                timeline_summary=(subtitle_item.text() if subtitle_item else None),
                video_path=self._last_output_path,
            )
        )

    def _on_preview_images_changed(self, video_id: int, image_paths: list[str]) -> None:
        """Persist cover-gallery edits in the in-memory row preview cache."""
        thumbnail_path = image_paths[0] if image_paths else None
        for row, row_id in enumerate(self._row_ids):
            if row_id != video_id or not 0 <= row < len(self._row_previews):
                continue
            self._row_previews[row] = replace(
                self._row_previews[row],
                thumbnail_path=thumbnail_path,
                image_paths=list(image_paths),
            )

    def _on_preview_clips_changed(self, video_id: int, clip_paths: list[str]) -> None:
        """Persist scraped-clip gallery edits in the in-memory row preview cache."""
        for row, row_id in enumerate(self._row_ids):
            if row_id != video_id or not 0 <= row < len(self._row_previews):
                continue
            self._row_previews[row] = replace(
                self._row_previews[row],
                clip_paths=list(clip_paths),
            )

    def _preview_video_id(self) -> int | None:
        """Return the video id whose images are shown in the preview panel."""
        row = self._preview_row()
        if row is None or not (0 <= row < len(self._row_ids)) or self._row_ids[row] < 0:
            return None
        return self._row_ids[row]

    def _selected_visuals_for_video(self, video_id: int) -> list[str] | None:
        """Return the ticked gallery images to render for ``video_id``, if any.

        Only the video currently shown in the preview panel has a live ticked
        set; for it we honor exactly the checked tiles so unchecking an image
        keeps it out of the render. Other videos (e.g. a larger batch) fall back
        to auto-resolving their assets by returning ``None``.
        """
        if not self.preview_panel.has_selection:
            return None
        if self._preview_video_id() != video_id:
            return None
        # Honor exactly the ticked tiles across BOTH galleries: still images and
        # scraped video clips. Unticking either keeps it out of the render.
        checked = [
            *self.preview_panel.selected_image_paths(),
            *self.preview_panel.selected_clip_paths(),
        ]
        return checked or None

    # --- Context menu (Req 5.3) ----------------------------------------------

    def _build_context_menu(self) -> QMenu:
        """Build the per-row context menu without showing it."""
        menu = QMenu(self)
        has_selection = self.selected_video_id() is not None
        has_rows = self.table.rowCount() > 0

        generate = QAction(tr("video_studio.ctx_generate_video"), menu)
        generate.setEnabled(has_selection and self._pipeline is not None)
        generate.triggered.connect(self._on_generate_clicked)
        menu.addAction(generate)

        render = QAction(tr("video_studio.ctx_render"), menu)
        render.setEnabled(has_selection and self._service is not None)
        render.triggered.connect(self._on_render_clicked)
        menu.addAction(render)

        # Open the finished video — enabled when the selected row is done and a
        # playable file is known (the row's stored path, or the last produced
        # output in this session right after a render).
        open_video = QAction(tr("video_studio.ctx_open_video"), menu)
        open_video.setEnabled(self._can_open_selected())
        open_video.triggered.connect(self._on_open_selected_video)
        menu.addAction(open_video)

        menu.addSeparator()
        script_action = QAction(tr("video_studio.ctx_generate_script"), menu)
        script_action.setEnabled(
            has_selection and self._script_service is not None and self._script_store is not None
        )
        if not script_action.isEnabled():
            script_action.setToolTip(tr("video_studio.ctx_action_unavailable"))
        script_action.triggered.connect(self._on_generate_script_clicked)
        menu.addAction(script_action)

        voice_action = QAction(tr("video_studio.ctx_generate_voice"), menu)
        voice_action.setEnabled(has_selection and self._voice_service is not None)
        if not voice_action.isEnabled():
            voice_action.setToolTip(tr("video_studio.ctx_action_unavailable"))
        voice_action.triggered.connect(self._on_generate_voice_clicked)
        menu.addAction(voice_action)

        publish = QAction(tr("video_studio.ctx_publish"), menu)
        publish.setEnabled(self._can_publish_selected())
        if not publish.isEnabled():
            publish.setToolTip(self._publish_block_reason())
        publish.triggered.connect(self._on_publish_tiktok_clicked)
        menu.addAction(publish)

        menu.addSeparator()
        select_all = QAction(tr("video_studio.select_all"), menu)
        select_all.setEnabled(has_rows)
        select_all.triggered.connect(self._on_select_all_clicked)
        menu.addAction(select_all)

        select_menu = QMenu(tr("video_studio.ctx_select_by"), menu)
        select_menu.setEnabled(has_selection and bool(self._row_ids))
        for kind, label_key in _SELECT_BY_OPTIONS:
            action = QAction(tr(label_key), select_menu)
            action.setEnabled(self._can_select_matching(kind))
            action.triggered.connect(
                lambda _checked=False, match_kind=kind: self._select_matching_rows(match_kind)
            )
            select_menu.addAction(action)
        menu.addMenu(select_menu)

        output_folder = QAction(tr("video_studio.ctx_set_output_folder"), menu)
        output_folder.setEnabled(has_selection)
        output_folder.triggered.connect(self._on_set_output_folder_clicked)
        menu.addAction(output_folder)

        concurrency = QAction(tr("video_studio.ctx_render_concurrency"), menu)
        concurrency.triggered.connect(self._on_render_concurrency_clicked)
        menu.addAction(concurrency)

        menu.addSeparator()
        duplicate = QAction(tr("video_studio.ctx_duplicate"), menu)
        duplicate.setEnabled(has_selection and self._videos is not None)
        duplicate.triggered.connect(self._on_duplicate_clicked)
        menu.addAction(duplicate)

        delete = QAction(tr("video_studio.ctx_delete"), menu)
        delete.setEnabled(has_selection and self._videos is not None)
        delete.triggered.connect(self._on_delete_clicked)
        menu.addAction(delete)

        menu.setToolTipsVisible(True)
        return menu

    def _show_context_menu(self, _pos: object) -> None:
        """Show the per-row context menu."""
        menu = self._build_context_menu()
        viewport = self.table.viewport()
        if viewport is not None and hasattr(_pos, "x"):
            menu.exec(viewport.mapToGlobal(_pos))
        else:  # pragma: no cover - fallback when invoked without a position
            menu.exec()

    def _refresh_select_by_button_actions(self) -> None:
        """Update the visible Select By menu for the current row."""
        if not hasattr(self, "table"):
            for action in self._select_by_button_actions.values():
                action.setEnabled(False)
            return
        has_rows = bool(self._row_ids)
        has_selection = self.selected_video_id() is not None
        self.select_by_button.setEnabled(has_rows and self._videos is not None)
        for kind, action in self._select_by_button_actions.items():
            action.setEnabled(has_selection and self._can_select_matching(kind))

    def _can_select_matching(self, kind: str) -> bool:
        """Return whether the current row has a usable selection key."""
        row = self.table.currentRow()
        if not (0 <= row < len(self._row_select_keys)):
            return False
        return bool(self._row_select_keys[row].get(kind))

    def _select_matching_rows(self, kind: str) -> None:
        """Select visible rows sharing the current row's topic/source/etc."""
        current = self.table.currentRow()
        if not (0 <= current < len(self._row_select_keys)):
            self.status_message.emit(tr("video_studio.select_first"))
            return
        target = self._row_select_keys[current].get(kind, "")
        if not target:
            self.status_message.emit(tr("video_studio.select_group_unavailable"))
            return
        rows = [row for row, keys in enumerate(self._row_select_keys) if keys.get(kind) == target]
        self._select_table_rows(rows)
        self.status_message.emit(tr("video_studio.selected_matching", count=len(rows)))

    def _select_table_rows(self, rows: list[int]) -> None:
        """Check and select rows via checkboxes for batch operations."""
        # Clear all checkboxes first, then check the target rows.
        column = 0
        for row in range(self.table.rowCount()):
            item = self.table.item(row, column)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)
        for row in rows:
            item = self.table.item(row, column)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)
        # Also set Qt selection so the preview updates.
        if not rows:
            self.table.clearSelection()
            return
        model = self.table.model()
        selection_model = self.table.selectionModel()
        if selection_model is None:
            return
        selection = QItemSelection()
        last_column = max(self.table.columnCount() - 1, 0)
        for row in rows:
            selection.select(model.index(row, 0), model.index(row, last_column))
        selection_model.select(
            selection,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        selection_model.setCurrentIndex(
            model.index(rows[0], 0),
            QItemSelectionModel.SelectionFlag.NoUpdate,
        )

    def _on_set_output_folder_clicked(self) -> None:
        """Ask for a folder and apply it to selected videos."""
        if not self.selected_video_ids():
            self.status_message.emit(tr("video_studio.select_first"))
            return
        folder = QFileDialog.getExistingDirectory(
            self,
            tr("video_studio.output_folder_title"),
            "",
        )
        if not folder:
            return
        self._apply_output_folder_to_selection(folder)

    def _apply_output_folder_to_selection(self, folder: str) -> None:
        """Remember a custom output folder for selected videos in this session."""
        resolved = str(Path(folder).expanduser())
        video_ids = self.selected_video_ids()
        if not video_ids:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        for video_id in video_ids:
            self._custom_output_dirs[video_id] = resolved
        self.status_message.emit(
            tr("video_studio.output_folder_set", count=len(video_ids), path=resolved)
        )

    def _on_render_concurrency_clicked(self) -> None:
        """Prompt for batch render concurrency from the context menu."""
        value, accepted = QInputDialog.getInt(
            self,
            tr("video_studio.render_concurrency_title"),
            tr("video_studio.render_concurrency_prompt"),
            self.concurrency_spin.value(),
            self.concurrency_spin.minimum(),
            self.concurrency_spin.maximum(),
            1,
        )
        if accepted:
            self._set_render_concurrency(value)

    def _set_render_concurrency(self, value: int) -> None:
        """Set the number of videos generated at the same time."""
        self.concurrency_spin.setValue(value)
        self.queue_concurrency_spin.setValue(self.concurrency_spin.value())
        self.status_message.emit(
            tr("video_studio.render_concurrency_set", count=self.concurrency_spin.value())
        )

    # --- Duplicate / Delete (Req 5.3) ----------------------------------------

    def _on_duplicate_clicked(self) -> None:
        """Duplicate the selected video as a fresh pending draft."""
        if self._videos is None:
            self._emit_error(tr("video_studio.duplicate_unavailable"))
            return
        video_id = self.selected_video_id()
        if video_id is None:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        worker = self._spawn(lambda: self._duplicate_video(video_id))
        worker.finished_ok.connect(self._on_video_duplicated)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _duplicate_video(self, video_id: int) -> object:
        """Create a new pending draft cloning the source video's inputs."""
        assert self._videos is not None
        source = await self._videos.get(video_id)
        if source is None:
            raise ValueError(tr("video_studio.select_first"))
        title = getattr(source, "title", None)
        new_title = f"{title} (copy)" if title else None
        return await self._videos.create(
            article_id=getattr(source, "article_id", None),
            script_id=getattr(source, "script_id", None),
            voice_id=getattr(source, "voice_id", None),
            template=getattr(source, "template", ""),
            resolution=getattr(source, "resolution", None),
            title=new_title,
            render_status=RenderStatus.PENDING,
            render_progress=0.0,
        )

    def _on_video_duplicated(self, _result: object) -> None:
        """Refresh the queue after a successful duplicate."""
        self.status_message.emit(tr("video_studio.video_duplicated"))
        self.refresh()

    def _on_delete_clicked(self) -> None:
        """Delete all selected videos after operator confirmation."""
        if self._videos is None:
            self._emit_error(tr("video_studio.delete_unavailable"))
            return
        video_ids = self.selected_video_ids()
        if not video_ids:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        count = len(video_ids)
        confirm = QMessageBox.question(
            self,
            tr("video_studio.delete_video_title"),
            tr("video_studio.delete_video_confirm_many", count=count)
            if count > 1
            else tr("video_studio.delete_video_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        worker = self._spawn(lambda: self._delete_videos(video_ids))
        worker.finished_ok.connect(self._on_videos_deleted)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _delete_video(self, video_id: int) -> bool:
        """Delete a single video row by id."""
        assert self._videos is not None
        return await self._videos.delete(video_id)

    async def _delete_videos(self, video_ids: list[int]) -> int:
        """Delete multiple video rows by id, returning the count deleted."""
        assert self._videos is not None
        deleted = 0
        for video_id in video_ids:
            if await self._videos.delete(video_id):
                deleted += 1
        return deleted

    def _on_video_deleted(self, _result: object) -> None:
        """Refresh the queue and clear the preview after a delete."""
        self.preview_panel.clear()
        self.status_message.emit(tr("video_studio.video_deleted"))
        self.refresh()

    def _on_videos_deleted(self, result: object) -> None:
        """Refresh the queue and clear the preview after batch delete."""
        self.preview_panel.clear()
        count = int(result) if isinstance(result, (int, float)) else 0
        self.status_message.emit(tr("video_studio.videos_deleted", count=count))
        self.refresh()

    # --- Script / Voice / Publish context actions --------------------------

    def _on_generate_script_clicked(self) -> None:
        """Regenerate the selected draft's script via the wired AI service."""
        if self._videos is None or self._script_service is None or self._script_store is None:
            self._emit_error(tr("video_studio.ctx_action_unavailable"))
            return
        video_id = self.selected_video_id()
        if video_id is None:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        worker = self._spawn(lambda: self._generate_script_for_video(video_id))
        worker.finished_ok.connect(self._on_script_generated)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _generate_script_for_video(self, video_id: int) -> Any:
        """Generate one replacement script and attach it to the draft video."""
        if self._videos is None or self._script_service is None or self._script_store is None:
            raise ValueError(tr("video_studio.ctx_action_unavailable"))
        video = await self._get_video_for_action(video_id)
        if video is None:
            raise ValueError(tr("video_studio.select_first"))
        article = getattr(video, "article", None)
        if article is None:
            raise ValueError(tr("video_studio.select_first"))
        script = getattr(video, "script", None)
        duration_type = getattr(script, "duration_type", ScriptDuration.LONG_60)
        if not isinstance(duration_type, ScriptDuration):
            try:
                duration_type = ScriptDuration(str(getattr(duration_type, "value", duration_type)))
            except ValueError:
                duration_type = ScriptDuration.LONG_60

        generate = self._script_service.generate
        custom_prompt = str(
            self.settings_panel.values().get("studio.script.prompt", "") or ""
        ).strip()
        results = await generate(
            article,
            duration_type,
            n=1,
            custom_prompt=custom_prompt or None,
            persist=False,
        )
        if not results:
            raise ValueError(tr("video_studio.generate_unavailable"))
        result = results[0]
        payload = self._script_payload(result)
        replace_for_article = self._script_store.replace_for_article
        article_id = int(getattr(article, "id", getattr(video, "article_id", 0)) or 0)
        stored = await replace_for_article(article_id, [payload])
        stored_script = stored[0] if stored else None
        script_id = getattr(stored_script, "id", None)
        if script_id is None:
            raise ValueError(tr("video_studio.generate_unavailable"))
        await self._videos.update(
            video_id,
            script_id=script_id,
            title=str(getattr(result, "title", "") or ""),
        )
        return result

    async def _get_video_for_action(self, video_id: int) -> Any | None:
        """Fetch a video with relationships when the store supports it."""
        assert self._videos is not None
        get_detailed = getattr(self._videos, "get_detailed", None)
        if callable(get_detailed):
            return await get_detailed(video_id)
        return await self._videos.get(video_id)

    @staticmethod
    def _script_payload(result: object) -> dict[str, object]:
        """Map a ScriptResult-like object to the scripts table fields."""
        duration = getattr(result, "duration_type", ScriptDuration.LONG_60)
        if isinstance(duration, ScriptDuration):
            duration_value: object = duration.value
        else:
            duration_value = str(getattr(duration, "value", duration))
        return {
            "duration_type": duration_value,
            "hook": str(getattr(result, "hook", "") or "").strip(),
            "body": str(getattr(result, "body", "") or "").strip(),
            "ending": str(getattr(result, "ending", "") or "").strip(),
            "title": str(getattr(result, "title", "") or "").strip(),
            "caption": str(getattr(result, "caption", "") or "").strip(),
            "hashtags": list(getattr(result, "hashtags", []) or []),
            "keywords": list(getattr(result, "keywords", []) or []),
            "version": int(getattr(result, "version", 1) or 1),
            "word_count": int(getattr(result, "word_count", 0) or 0),
            "estimated_duration": float(getattr(result, "estimated_duration", 0.0) or 0.0),
        }

    def _on_script_generated(self, result: object) -> None:
        """Refresh after a replacement script is generated."""
        title = str(getattr(result, "title", "") or "")
        self.status_message.emit(tr("video_studio.script_generated", title=title))
        self.refresh()

    def _on_generate_voice_clicked(self) -> None:
        """Generate voice for the selected draft's current script."""
        if self._videos is None or self._voice_service is None:
            self._emit_error(tr("video_studio.ctx_action_unavailable"))
            return
        video_id = self.selected_video_id()
        if video_id is None:
            self.status_message.emit(tr("video_studio.select_first"))
            return
        worker = self._spawn(lambda: self._generate_voice_for_video(video_id))
        worker.finished_ok.connect(self._on_voice_generated)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _generate_voice_for_video(self, video_id: int) -> Any:
        """Generate a voice file for the selected draft's script."""
        if self._videos is None or self._voice_service is None:
            raise ValueError(tr("video_studio.ctx_action_unavailable"))
        video = await self._get_video_for_action(video_id)
        if video is None:
            raise ValueError(tr("video_studio.select_first"))
        script = getattr(video, "script", None)
        if script is None:
            raise ValueError(tr("video_studio.select_first"))
        text = "\n\n".join(
            part
            for part in (
                str(getattr(script, "hook", "") or "").strip(),
                str(getattr(script, "body", "") or "").strip(),
                str(getattr(script, "ending", "") or "").strip(),
            )
            if part
        )
        if not text:
            raise ValueError(tr("video_studio.select_first"))
        language = str(getattr(script, "language", "") or "").lower()
        spoken = normalize_vietnamese(text) if language.startswith("vi") else text
        voice_id = self.selected_voice()
        planner = getattr(self._pipeline, "_voice_emotion_planner", None)
        if planner is not None:
            article = getattr(video, "article", None)
            values = self.settings_panel.values()
            plan = await planner.plan(
                VoiceEmotionInput(
                    title=str(
                        getattr(script, "title", "")
                        or getattr(article, "title", "")
                        or getattr(script, "hook", "")
                        or ""
                    ),
                    category=str(getattr(article, "category", "") or ""),
                    narration=text,
                    tts_text=spoken,
                    requested_voice_id=voice_id,
                    profile=_normalize_voice_emotion_profile(
                        values.get("studio.script.voice_emotion_profile", "auto")
                    ),
                    enabled=bool(values.get("studio.script.voice_emotion_ai", True)),
                )
            )
            spoken = plan.tts_text
            voice_id = plan.voice_id
        generate = self._voice_service.generate
        return await generate(
            script_id=int(getattr(script, "id", getattr(video, "script_id", 0)) or 0),
            text=spoken,
            voice_id=voice_id,
        )

    def _on_voice_generated(self, result: object) -> None:
        """Report the generated voice file path."""
        path = getattr(result, "audio_path", "")
        message = tr("video_studio.voice_generated", path=str(path))
        self.status_label.setText(message)
        self.status_message.emit(message)

    def _on_publish_tiktok_clicked(self) -> None:
        """Emit the selected completed output path for TikTok publishing."""
        path = self.selected_output_path()
        if not path or not self._can_publish_selected():
            self.status_message.emit(self._publish_block_reason())
            return
        self.tiktok_publish_requested.emit(path)

    # --- Render --------------------------------------------------------------

    def selected_template(self) -> RenderTemplate:
        """Return the currently selected template.

        PySide may return the stored enum as its plain ``str`` value, so the
        value is coerced back to :class:`RenderTemplate` defensively.
        """
        data = self.template_combo.currentData()
        if isinstance(data, RenderTemplate):
            return data
        try:
            return RenderTemplate(str(data))
        except ValueError:
            return RenderTemplate.BREAKING_NEWS

    def selected_resolution(self) -> str:
        """Return the currently selected output resolution label."""
        settings_value = self.settings_panel.values().get("studio.video.resolution")
        if str(settings_value) in _RESOLUTION_VALUES:
            return str(settings_value)
        data = self.resolution_combo.currentData()
        return str(data) if data is not None else RESOLUTION_DRAFT

    def selected_voice(self) -> str:
        """Return the selected NGHI-TTS model id from the settings panel."""
        value = self.settings_panel.values().get("studio.voice.voice")
        return str(value) if value is not None else ""

    def overlay_options(self) -> dict[str, object]:
        """Return subtitle/background overlay toggles from the settings panel.

        Reads the Video/Subtitle/Visuals section toggles so the operator can
        show/hide captions, enable spoken-word highlighting, and choose whether
        non-vertical media gets a blurred fill behind it.

        Delegates to :func:`build_render_options` so Auto Publish (which reads
        the same ``studio.*`` keys from disk) ends up with the same dict.
        """
        from app_newsflow_legacy.services.studio_render_options import (
            build_render_options,
        )

        return build_render_options(self.settings_panel.values())


    def _preview_data_from_spec(self, spec: RenderSpec) -> PreviewData:
        template = spec.template.value if hasattr(spec.template, "value") else spec.template
        status_label = tr("video_studio.col_status")
        template_label = tr("video_studio.col_template")
        duration_label = tr("video_studio.col_duration")
        resolution_label = tr("video_studio.resolution").rstrip(":")
        timeline = "\n".join(
            [
                f"{status_label}: {_render_status_label(RenderStatus.RENDERING)}",
                f"{template_label}: {template}",
                f"{duration_label}: {_format_duration(spec.voice_duration)}",
                f"{resolution_label}: {self.selected_resolution()}",
            ]
        )
        title = _first_text(spec.headline, f"Video #{spec.video_id}")
        thumbnail_path = spec.visuals[0] if spec.visuals else None
        return PreviewData(
            video_id=spec.video_id,
            title=title,
            thumbnail_path=thumbnail_path,
            subtitle_text=spec.narration or None,
            timeline_summary=timeline,
            image_paths=list(spec.visuals),
        )

    def render_video(self, spec: RenderSpec) -> None:
        """Render a video on a background worker, in place (Studio Req 1.4).

        The spec's template is overridden with the page's current selection so
        the operator's choice in the UI wins.

        Args:
            spec: The render specification (visuals, voice, narration, etc.).
        """
        if self._service is None:
            self._emit_error(tr("video_studio.render_unavailable"))
            return
        self._show_video_logs()
        spec.template = self.selected_template()
        output_dir = self._custom_output_dirs.get(spec.video_id)
        if output_dir:
            spec.output_dir = output_dir
        options = self.overlay_options()
        spec.style_preset = RenderStylePreset(str(options["style_preset"]))
        spec.subtitles_enabled = options["subtitles_enabled"]
        spec.subtitle_style = str(options["subtitle_style"])
        spec.karaoke_captions = options["karaoke_captions"]
        spec.subtitle_highlight_current_word = bool(options["subtitle_highlight_current_word"])
        spec.subtitle_position = str(options["subtitle_position"])
        spec.subtitle_font_size = int(options["subtitle_font_size"])
        spec.subtitle_max_lines = int(options["subtitle_max_lines"])
        spec.subtitle_box = bool(options["subtitle_box"])
        spec.subtitle_stroke = bool(options["subtitle_stroke"])
        spec.subtitle_stroke_width = int(options["subtitle_stroke_width"])
        spec.subtitle_shadow = bool(options["subtitle_shadow"])
        spec.subtitle_sync_lead_seconds = float(
            options.get("subtitle_sync_lead_seconds", spec.subtitle_sync_lead_seconds)
        )
        spec.subtitle_highlight_color = str(options["subtitle_highlight_color"])
        spec.news_banner = options["news_banner"]
        spec.banner_style = str(options["banner_style"])
        spec.banner_color = str(options["banner_color"])
        spec.banner_max_chars = int(options["banner_max_chars"])
        spec.banner_font_size = int(options["banner_font_size"])
        spec.source_bar_enabled = bool(options["source_bar_enabled"])
        spec.source_bar_position = str(options["source_bar_position"])
        spec.source_bar_opacity = float(options["source_bar_opacity"])
        spec.source_bar_font_size = int(options["source_bar_font_size"])
        spec.progress_bar = options["progress_bar"]
        spec.number_popups = options["number_popups"]
        spec.branded_overlay_enabled = bool(options["branded_overlay_enabled"])
        spec.branded_overlay_style = str(options["branded_overlay_style"])
        spec.branded_overlay_label = str(options["branded_overlay_label"])
        spec.branded_overlay_color = str(options["branded_overlay_color"])
        spec.branded_overlay_date_badge = bool(options["branded_overlay_date_badge"])
        spec.branded_overlay_map_background = bool(options["branded_overlay_map_background"])
        spec.image_fit_mode = str(options["image_fit_mode"])
        spec.blur_background = options["blur_background"]
        spec.image_motion_enabled = bool(options["image_motion_enabled"])
        spec.image_motion_style = str(options["image_motion_style"])
        spec.zoom_intensity = str(options["zoom_intensity"])
        spec.scene_cut_seconds = float(options["scene_cut_seconds"])
        spec.render_quality = str(options["render_quality"])
        spec.render_crf = int(options["render_crf"])
        spec.render_bitrate = str(options["render_bitrate"])
        spec.ffmpeg_preset = str(options["ffmpeg_preset"])
        spec.fps = int(options["fps"])
        logger.info(
            "Video Studio: starting render (template=%s, resolution=%s).",
            spec.template.value if hasattr(spec.template, "value") else spec.template,
            self.selected_resolution(),
        )
        self.render_button.setEnabled(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.status_label.setText(tr("video_studio.rendering"))
        self.preview_panel.show_video(self._preview_data_from_spec(spec))
        worker = RenderWorker(self._service, spec, resolution=self.selected_resolution())
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_finished)
        worker.error.connect(self._on_error)
        self._track(worker)
        worker.start()

    def _on_render_clicked(self) -> None:
        """Handle the Render button when no spec is wired in."""
        if self._service is None:
            self._emit_error(tr("video_studio.render_unavailable"))
            return
        self.status_message.emit(tr("video_studio.select_to_render"))

    # --- Full pipeline (Generate Video) --------------------------------------

    def _on_generate_clicked(self) -> None:
        """Run the full content-to-video pipeline on the selected draft(s)."""
        if self._pipeline is None:
            self._emit_error(tr("video_studio.generate_unavailable"))
            return
        video_ids = self.selected_video_ids()
        if not video_ids:
            self.status_message.emit(tr("video_studio.select_to_generate"))
            return
        self.run_pipeline_many(
            video_ids,
            max_concurrent=min(
                _MAX_RENDER_PIPELINE_CONCURRENCY,
                max(1, self.concurrency_spin.value()),
            ),
        )

    def generate_video(self, video_id: int) -> None:
        """Run the full pipeline for a draft video (alias for :meth:`run_pipeline`).

        Args:
            video_id: The draft video id to produce.
        """
        self.run_pipeline(video_id)

    def _on_video_progress(self, video_id: int, stage: str, percent: int) -> None:
        """Record one video's stage progress and reflect it per-video.

        Updates the queue's progress column for that row immediately, and the
        right-hand render panel only when the reporting video is the one the
        operator currently has selected — so concurrent renders never share a
        single bar (the original bug where every row showed the same progress).
        """
        try:
            label = _render_status_label(RenderStatus(stage))
        except ValueError:
            label = stage
        state = self._video_progress.setdefault(video_id, _VideoProgress())
        state.percent = percent
        state.stage = label
        self._set_row_progress(video_id, percent)
        logger.info("Video Studio: video_id=%d %s (%d%%).", video_id, label, percent)
        if video_id == self.selected_video_id():
            self._render_panel_show_video(video_id)

    def _set_row_progress(self, video_id: int, percent: int) -> None:
        """Write a live percentage into the queue table's progress column."""
        try:
            row = self._row_ids.index(video_id)
        except ValueError:
            return
        progress_col = len(_COLUMNS) - 1
        item = self.table.item(row, progress_col)
        text = f"{int(percent)}%"
        if item is None:
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, progress_col, item)
        else:
            item.setText(text)
        self._sync_elapsed_timer()

    def _elapsed_column(self) -> int:
        """Return the table column index of the edit-time column."""
        return _COLUMN_KEYS.index("video_studio.col_updated")

    def _set_row_elapsed(self, video_id: int, text: str) -> None:
        """Write an elapsed-time string into a row's edit-time column."""
        try:
            row = self._row_ids.index(video_id)
        except ValueError:
            return
        col = self._elapsed_column()
        item = self.table.item(row, col)
        if item is None:
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, col, item)
        else:
            item.setText(text)

    def _sync_elapsed_timer(self) -> None:
        """Start the 1s ticker while any video is processing, stop otherwise."""
        timer = getattr(self, "_elapsed_timer", None)
        if timer is None:
            return
        active = any(
            not state.done and not state.failed and state.started_at is not None
            for state in self._video_progress.values()
        )
        if active and not timer.isActive():
            timer.start()
        elif not active and timer.isActive():
            timer.stop()

    def _tick_elapsed_times(self) -> None:
        """Update the edit-time column for every actively-processing video."""
        import time

        now = time.monotonic()
        any_active = False
        for video_id, state in self._video_progress.items():
            if state.done or state.failed or state.started_at is None:
                continue
            any_active = True
            self._set_row_elapsed(video_id, _format_seconds(now - state.started_at))
        if not any_active:
            self._sync_elapsed_timer()

    def _write_final_elapsed(self, video_id: int, state: _VideoProgress) -> None:
        """Freeze and display the total processing time when a video finishes."""
        import time

        if state.started_at is not None:
            state.elapsed_text = _format_seconds(time.monotonic() - state.started_at)
            self._set_row_elapsed(video_id, state.elapsed_text)
        self._sync_elapsed_timer()

    def _render_panel_show_video(self, video_id: int) -> None:
        """Drive the shared render panel from a single video's progress state."""
        state = self._video_progress.get(video_id)
        if state is None:
            return
        percent = state.percent
        self.progress.setRange(0, 100)
        self.progress.setValue(percent)
        self.telemetry_labels["task"].setText(state.stage)
        self._show_quality_gate_for_video(video_id)
        if state.started_at is not None:
            self._pipeline_started_at = state.started_at
        if state.failed:
            self.telemetry_labels["eta"].setText("n/a")
            self.status_label.setText(tr("video_studio.render_failed"))
            return
        if state.done:
            self.telemetry_labels["eta"].setText("0s")
            return
        self._update_eta(percent)
        self.status_label.setText(
            tr("video_studio.pipeline_stage", stage=state.stage, percent=percent)
        )

    def _on_pipeline_progress(self, stage: str, percent: int) -> None:
        """Reflect pipeline stage progress on the bar, telemetry, and logs.

        Retained for the single-run path and tests; batch/concurrent renders
        report through :meth:`_on_video_progress` so each video stays distinct.
        """
        self.progress.setRange(0, 100)
        self.progress.setValue(percent)
        try:
            label = _render_status_label(RenderStatus(stage))
        except ValueError:
            label = stage
        # Drive the telemetry panel so the operator sees the current edit step
        # and a live ETA instead of a static "n/a".
        self.telemetry_labels["task"].setText(label)
        self._update_eta(percent)
        self.status_label.setText(tr("video_studio.pipeline_stage", stage=label, percent=percent))
        logger.info("Video Studio: %s (%d%%).", label, percent)

    def _update_eta(self, percent: int) -> None:
        """Estimate and show remaining time from elapsed progress.

        Uses the wall-clock time since the run started and the current percent
        to extrapolate the remaining seconds. Shows ``n/a`` until there is
        enough signal (a few percent in).
        """
        import time

        now = time.monotonic()
        start = getattr(self, "_pipeline_started_at", None)
        if start is None or percent <= 2:
            self.telemetry_labels["eta"].setText("n/a")
            return
        elapsed = now - start
        if percent >= 100:
            self.telemetry_labels["eta"].setText("0s")
            return
        remaining = elapsed * (100 - percent) / max(percent, 1)
        self.telemetry_labels["eta"].setText(f"~{round(remaining)}s")

    def _on_pipeline_finished(self, output_path: str, video_id: int | None = None) -> None:
        """Handle a completed pipeline run."""
        logger.info("Video Studio: pipeline complete, output=%s.", output_path)
        self._set_generate_enabled(self._pipeline is not None)
        self.render_button.setEnabled(self._service is not None)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.telemetry_labels["task"].setText(tr("video_studio.done"))
        self.telemetry_labels["eta"].setText("0s")
        if video_id is not None:
            self._capture_pipeline_quality_gate(video_id)
            self._show_quality_gate_for_video(video_id)
        self._record_output(output_path)
        self.status_label.setText(tr("video_studio.render_complete", path=output_path))
        self.render_finished.emit(output_path)
        self.status_message.emit(tr("video_studio.render_complete", path=output_path))
        self.refresh()

    def _on_pipeline_error(self, message: str) -> None:
        """Handle a pipeline failure."""
        self._set_generate_enabled(self._pipeline is not None)
        self.render_button.setEnabled(self._service is not None)
        self.progress.setValue(0)
        self.telemetry_labels["task"].setText(tr("video_studio.render_failed"))
        self.telemetry_labels["eta"].setText("n/a")
        self.status_label.setText(tr("video_studio.render_failed"))
        self._emit_error(message)
        self.refresh()

    def _on_batch_pipeline_finished(self, video_id: int, output_path: str) -> None:
        """Handle one successful item in a batch pipeline run."""
        logger.info(
            "Video Studio: batch pipeline complete for video_id=%d, output=%s.",
            video_id,
            output_path,
        )
        if video_id in self._batch_running:
            self._batch_running.remove(video_id)
            self._batch_done += 1
        state = self._video_progress.setdefault(video_id, _VideoProgress())
        state.percent = 100
        state.stage = tr("video_studio.done")
        state.done = True
        self._set_row_progress(video_id, 100)
        self._write_final_elapsed(video_id, state)
        self._capture_pipeline_quality_gate(video_id)
        if video_id == self.selected_video_id():
            self._render_panel_show_video(video_id)
        self._record_output(output_path)
        self.render_finished.emit(output_path)
        self.status_message.emit(tr("video_studio.render_complete", path=output_path))
        self.refresh()
        self._start_next_batch_videos()
        self._finish_batch_if_idle()

    def _on_batch_pipeline_error(self, video_id: int, message: str) -> None:
        """Handle one failed item in a batch pipeline run without stopping it."""
        logger.warning(
            "Video Studio: batch pipeline failed for video_id=%d: %s.",
            video_id,
            message,
        )
        if video_id in self._batch_running:
            self._batch_running.remove(video_id)
            self._batch_failed += 1
        state = self._video_progress.setdefault(video_id, _VideoProgress())
        state.failed = True
        state.stage = tr("video_studio.render_failed")
        self._write_final_elapsed(video_id, state)
        if video_id == self.selected_video_id():
            self._render_panel_show_video(video_id)
        self._emit_error(message)
        self.refresh()
        self._start_next_batch_videos()
        self._finish_batch_if_idle()

    def _on_progress(self, done: int, total: int) -> None:
        """Reflect render progress on the progress bar."""
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(done)
        self.status_label.setText(tr("video_studio.rendering_progress", done=done, total=total))

    def _on_finished(self, output_path: str) -> None:
        """Handle a completed render."""
        self.render_button.setEnabled(self._service is not None)
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        self._record_output(output_path)
        self.status_label.setText(tr("video_studio.render_complete", path=output_path))
        self.render_finished.emit(output_path)
        self.status_message.emit(tr("video_studio.render_complete", path=output_path))

    def _on_error(self, message: str) -> None:
        """Handle a render failure."""
        self.render_button.setEnabled(self._service is not None)
        self.progress.setValue(0)
        self.status_label.setText(tr("video_studio.render_failed"))
        self._emit_error(message)

    # --- Output --------------------------------------------------------------

    def _record_output(self, output_path: str) -> None:
        """Remember the last produced file and enable the Open Output action.

        Args:
            output_path: Path to the rendered media file.
        """
        self._last_output_path = output_path or None
        self.open_output_button.setEnabled(bool(self._last_output_path))
        if self._last_output_path and self.preview_panel._data is not None:
            self.preview_panel.show_video(
                replace(self.preview_panel._data, video_path=self._last_output_path)
            )

    def _on_open_output_clicked(self) -> None:
        """Open the most recently produced output file via the OS."""
        path = self._last_output_path
        if not path:
            self.status_message.emit(tr("video_studio.no_output"))
            return
        self._open_path(path)

    def _on_open_selected_video(self) -> None:
        """Open the finished video for the selected queue row.

        Resolves the path from the row's stored ``file_path`` first, then falls
        back to the last produced output in this session (useful right after a
        render before the row is reloaded). Surfaces a clear message when no
        playable file is known.
        """
        path = self.selected_output_path() or self._last_output_path
        if not path:
            self.status_message.emit(tr("video_studio.no_output"))
            return
        self._open_path(path)

    def _open_path(self, path: str) -> None:
        """Open a media file path with the OS default application.

        Args:
            path: Absolute or relative path to the rendered media file.
        """
        from pathlib import Path

        resolved = Path(path)
        if not resolved.is_absolute():
            resolved = resolved.resolve()
        if not resolved.exists():
            logger.warning("Open video: file not found: %s", resolved)
            self.status_message.emit(tr("video_studio.output_missing"))
            return
        logger.info("Open video: launching %s", resolved)
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolved)))
        if opened:
            self.status_message.emit(tr("video_studio.opened_output"))
        else:  # pragma: no cover - platform-dependent failure
            self._emit_error(tr("video_studio.output_missing"))

    # --- Worker plumbing -----------------------------------------------------

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status signal."""
        self.status_message.emit(tr("common.error", message=message))

    def _spawn(self, coro_factory: Any) -> Any:
        """Create and track a CallableWorker for an ad-hoc coroutine."""
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        """Keep a reference to a worker and drop it when finished."""
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)
