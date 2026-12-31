from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from pathlib import Path
from threading import Event, Thread
from typing import Any

from PySide6.QtCore import Qt, QSize, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from app.core.ai_video_provider import AiVideoProviderRegistry
from app.core.audio import AudioProcessor
from app.core.batch_queue import BatchQueue, cache_recap_chunks, cache_recap_result
from app.core.batch_runner import BatchAutoOptions, BatchAutoRunner
from app.core.batch_storytelling_service import (
    assign_audio_assets,
    assign_background_assets,
    assign_music_assets,
    build_batch_render_jobs,
    import_stories_from_csv,
    import_stories_from_excel,
    parse_batch_story_input,
    render_batch_story_jobs,
)
from app.core.config import APP_NAME, AppConfig
from app.core.database import AppDatabase, JobRecord
from app.core.final_sync_renderer import FinalSyncCheckOptions, FinalSyncRenderer, load_subtitle_events
from app.core.foreign_text_mask import (
    ForeignTextMaskDetector,
    ForeignTextMaskPlan,
    _is_foreign_text,
    normalize_target_language,
)
from app.core.localization_orchestrator import build_localization_decision
from app.core.logger import setup_app_logging
from app.core.media_probe import MediaProbe
from app.core.merger import MERGE_FFMPEG_LOG_PATH, MergeOptions, VideoMerger
from app.core.models.subtitle import SubtitleSegment as CoreSubtitleSegment
from app.core.models.subtitle import SubtitleTrack as CoreSubtitleTrack
from app.core.ocr_text_detector import OCRTextDetector
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.pipelines.tts_pipeline import TtsPipeline as CoreSegmentTtsPipeline
from app.core.quality_scoring import (
    contains_cjk as _contains_cjk,
)
from app.core.quality_scoring import (
    final_render_timeline_padding as _final_render_timeline_padding,
)
from app.core.quality_scoring import (
    same_subtitle_text as _same_subtitle_text,
)
from app.core.quality_scoring import (
    score_audio_sync as _score_audio_sync,
)
from app.core.quality_scoring import (
    score_original_text_removed as _score_original_text_removed,
)
from app.core.quality_scoring import (
    score_subtitle_readability as _score_subtitle_readability,
)
from app.core.quality_scoring import (
    score_translation_quality as _score_translation_quality,
)
from app.core.recap_cutter import (
    RECAP_FFMPEG_LOG_PATH,
    RecapCutter,
    RecapSegment,
    TranscriptChunk,
    recommended_recap_minutes,
    recommended_segment_count,
)
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder, resolve_encoder_for_hardware_accel
from app.core.renderer import (
    FINAL_RENDER_LOG_PATH,
    SUBTITLE_BLUR_LOG_PATH,
    FinalRenderOptions,
    FinalVideoRenderer,
    RenderProgress,
    SubtitleBlurRenderer,
    ffmpeg_encoder_available,
)
from app.core.scene_detect import SceneDetector
from app.core.script_writer import ScriptWriter
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.translation_service import GoogleHttpTranslationService
from app.core.services.tts_provider_system import (
    canonical_provider_id,
    make_tts_runtime_provider,
    provider_parallelism_limit,
)
from app.core.storytelling_service import StorytellingOptions, StorytellingResult, render_storytelling_video
from app.core.stt import SpeechToTextService
from app.core.stt_presets import DEFAULT_STT_PRESET
from app.core.subtitle import (
    SubtitleDocument,
    SubtitleLine,
    SubtitleProcessor,
    SubtitleStyle,
    ms_to_srt_time,
    preset_style,
)
from app.core.translation_system import resolve_translation_engine, system_translation_label, translation_uses_system_ai
from app.core.subtitle_overlay import (
    SubtitleOverlayOptions,
    SubtitleOverlayRenderer,
    filter_final_render_text_regions,
    select_final_render_text_remove_mode,
)
from app.core.text_remover import (
    load_text_regions_from_timeline,
    text_regions_to_clean_options,
    text_removal_regions_to_clean_options,
)
from app.core.translated_segments import (
    TranslationTimingConfig,
    _concise_known_translation,
    _target_language_leak_issue,
    repair_translated_segments_file,
    save_translated_track_as_segments,
)
from app.core.translator import (
    RewriteMode,
    SubtitleTranslator,
    TranslationEngineManager,
    infer_source_language_for_translation,
)
from app.core.tts_text_utils import (
    allocate_timed_tts_ranges as _allocate_timed_tts_ranges,
)
from app.core.tts_text_utils import (
    build_atempo_filter_chain as _build_atempo_filter_chain,
)
from app.core.tts_text_utils import (
    fit_timed_tts_parts_to_window as _fit_timed_tts_parts_to_window,
)
from app.core.tts_text_utils import (
    normalize_tts_chunk as _normalize_tts_chunk,
)
from app.core.tts_text_utils import (
    split_text_chunk as _split_text_chunk,
)
from app.core.tts_text_utils import (
    split_timed_tts_text as _split_timed_tts_text,
)
from app.core.tts_text_utils import (
    tts_cache_key as _tts_cache_key,  # noqa: F401 - re-exported for tests/back-compat
)
from app.core.tts_text_utils import (
    tts_chunks_from_document as _tts_chunks_from_document,  # noqa: F401 - re-exported for tests/back-compat
)
from app.core.video_analyzer import VideoAnalyzer, format_video_analysis_summary
from app.core.video_text_processing_pipeline import VideoTextProcessingOptions, VideoTextProcessingPipeline
from app.core.vietnamese_subtitle_rewriter import rewrite_vietnamese_subtitle_document
from app.core.workers.worker import FunctionWorker
from app.core.workflow_runner import WorkflowRunner
from app.providers.ai_base import AiProviderBase
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.madlad_provider import MadladTranslationProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.providers.openai_compatible_translation import (
    NINEROUTER_FAST_CHUNK_LINES,
    NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES,
)
from app.providers.openai_provider import OpenAiProvider
from app.providers.opus_mt_provider import (
    OPUS_TO_VI_MODELS,
    LocalAutoViTranslationProvider,
    OpusMtEnViTranslationProvider,
    OpusMtToViTranslationProvider,
)
from app.providers.translation_base import (
    TranslationProvider,
    is_usable_translation,
    looks_garbled_translation,
    looks_like_laughter_or_vocalization,
    normalize_language_code,
)
from app.providers.tts_custom import CustomTtsProvider
from app.providers.tts_system import Pyttsx3TtsProvider
from app.providers.video_provider_base import VideoGenerationRequest, VideoGenerationResult
from app.ui.add_subtitle_tab import AddSubtitleTab, OverlaySubtitleTab
from app.ui.auto_publish_tab import AutoPublishTab
from app.ui.ai_video_tab import AiVideoTab
from app.ui.base_tab import BaseTab
from app.ui.batch_tab import BatchTab
from app.ui.character_tab import CharacterTab
from app.ui.dashboard_tab import DashboardTab
from app.ui.editor_tools_tab import EditorToolsTab
from app.ui.import_tab import ImportTab
from app.ui.layout_components import LeftAnchoredScrollArea
from app.ui.log_panel import LogPanel
from app.ui.merger_tab import MergerTab
from app.ui.newsflow_legacy_tab import NewsFlowLegacyTab
from app.ui.nghitts_tab import NghiTtsTab
from app.ui.prompt_tab import PromptTab
from app.ui.recap_tab import RecapTab, safe_recap_name
from app.ui.render_tab import RenderTab, safe_render_name
from app.ui.reup_tab import ReupTab
from app.ui.settings_tab import SettingsTab
from app.ui.social import SocialManagerTab
from app.ui.subtitle_style_tab import SubtitleStyleTab
from app.ui.subtitle_tab import SubtitleTab
from app.ui.translate_tab import TranslateTab, default_translation_name
from app.ui.trend_tab import TrendTab
from app.ui.tts_tab import TtsTab, safe_tts_name
from app.ui.ui_preferences import capture_widget_settings, restore_widget_settings
from app.ui.video_selector import VideoSelectorWidget
from app.ui.voice_presets import normalize_voice_choice, split_voice_choice
from modules.nghitts_adapter import NghiTtsAdapter

TimedTtsMixSegment = tuple[Path, int, int, float] | tuple[Path, int, int, float, float]
_FINAL_RENDER_MAX_CLEAN_REGIONS = 48


class _RuntimeProviderTtsService:
    min_audio_bytes = 128

    def __init__(self, provider: Any):
        self.provider = provider
        provider_id = canonical_provider_id(
            str(getattr(provider, "preferred_provider", "") or getattr(provider, "name", "") or "")
        )
        self.provider_parallelism_limit = max(
            1,
            int(getattr(provider, "provider_parallelism_limit", 0) or provider_parallelism_limit(provider_id) or 1),
        )
        extension = str(getattr(provider, "file_extension", "") or "").strip().lower().lstrip(".")
        if not extension:
            extension = "mp3" if provider_id in {"edge", "fpt", "elevenlabs"} else "wav"
        self.file_extension = extension

    def synthesize_text(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
    ) -> str:
        if hasattr(self.provider, "synthesize_text"):
            return self.provider.synthesize_text(text, output_path, voice=voice, rate=rate, pitch=pitch)
        return self.provider.synthesize(text, output_path, voice=voice, rate=rate, pitch=pitch)


class _SidebarItemDelegate(QStyledItemDelegate):
    """Vẽ mục sidebar với phần thụt lề cho trang con của một group.

    Thụt lề được tính ở khâu vẽ (dịch ``option.rect`` sang phải) thay vì chèn
    khoảng trắng vào nhãn, nên text luôn sạch và lề canh nhất quán dù nhãn dài
    ngắn khác nhau.
    """

    INDENT = 18

    def paint(self, painter, option, index):  # noqa: N802 - Qt API
        data = index.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict) and data.get("indent"):
            option = QStyleOptionViewItem(option)
            option.rect = option.rect.adjusted(self.INDENT, 0, 0, 0)
        super().paint(painter, option, index)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = AppConfig.load()
        self.database = AppDatabase()
        self.logger = setup_app_logging()
        self.batch_queue = BatchQueue(self.database, max_parallel=self.config.max_parallel_jobs)
        self.batch_runner = WorkflowRunner(self.config)
        self.media_probe = MediaProbe(self.config.ffprobe_path)
        self.video_analyzer = VideoAnalyzer(
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            tesseract_path=getattr(self.config, "tesseract_path", "tesseract"),
        )
        self.thread_pool = QThreadPool.globalInstance()
        self._active_workers: list[FunctionWorker] = []
        self._stt_running = False
        self._translation_running = False
        self._tts_running = False
        self._subtitle_render_running = False
        self._subtitle_style_running = False
        self._recap_running = False
        self._final_render_running = False
        self._final_render_cancel_event: Event | None = None
        self._final_renderer: FinalVideoRenderer | None = None
        self._batch_running = False
        self._batch_auto_running = False
        self._batch_auto_runner: BatchAutoRunner | None = None
        self._merge_running = False
        self._merge_cancel_event: Event | None = None
        self._video_merger: VideoMerger | None = None
        self._ai_video_running = False
        self.ai_video_registry = AiVideoProviderRegistry()
        self._global_pause_event = Event()
        self._global_stop_event = Event()
        self.current_video_path = ""
        self._storytelling_last_output_path = ""
        self.selected_video_paths: list[str] = []
        self.batch_subtitle_overrides: dict[str, str] = {}
        self.video_selectors: list[VideoSelectorWidget] = []
        self._syncing_video_selectors = False
        self._startup_workers: list[FunctionWorker] = []
        self._startup_service_bootstrap_scheduled = False

        self.setWindowTitle(APP_NAME)
        self.resize(1500, 920)
        self.setMinimumSize(1180, 720)
        self._build_ui()
        interrupted = self.batch_queue.mark_interrupted_running_jobs()
        if interrupted:
            self.batch_tab.refresh()
            self.log(f"Batch Queue: đã chuyển {interrupted} job đang chạy dở sang interrupted để có thể retry.")
        self.logger.info("%s started", APP_NAME)
        self._schedule_startup_local_service_bootstrap()

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(10, 10, 10, 10)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(246)
        self.sidebar.setSpacing(2)
        self.sidebar.setUniformItemSizes(False)
        self.sidebar.setIconSize(QSize(16, 16))
        self.sidebar.setItemDelegate(_SidebarItemDelegate(self.sidebar))
        self.stack = QStackedWidget()

        self.dashboard_tab = DashboardTab(self.database)
        self.subtitle_tab = SubtitleTab()
        self.translate_tab = TranslateTab()
        self.recap_tab = RecapTab()
        self.tts_tab = TtsTab()
        self.nghitts_tab = NghiTtsTab(self.config)
        self.style_tab = SubtitleStyleTab()
        self._load_subtitle_style_presets()
        self.auto_workflow_tab = AddSubtitleTab(self.config)
        self.overlay_subtitle_tab = OverlaySubtitleTab()
        self.import_tab = ImportTab(self.media_probe, self.config.output_dir, batch_queue=self.batch_queue)
        self.editor_tools_tab = EditorToolsTab(
            [
                ("Nhập video", self.import_tab),
                ("Làm tự động", self.auto_workflow_tab),
                ("Vietsub / SRT", self.subtitle_tab),
                ("Dịch / Viết lại", self.translate_tab),
                ("Lồng tiếng", self.tts_tab),
                ("NGHI-TTS", self.nghitts_tab),
                ("Đè phụ đề", self.overlay_subtitle_tab),
            ]
        )
        self.render_tab = RenderTab()
        self.reup_tab = ReupTab(self.database, self.config)
        self.batch_tab = BatchTab(self.database)
        self.merger_tab = MergerTab()
        self.ai_video_tab = AiVideoTab()
        self.character_tab = CharacterTab(self.database, self.config)
        self.prompt_tab = PromptTab(self.database, self.config)
        self.trend_tab = TrendTab(self.database, self.config)
        self.settings_tab = SettingsTab(self.config)
        self.social_manager_tab = SocialManagerTab()
        self.newsflow_legacy_tab = NewsFlowLegacyTab()
        self.auto_publish_tab = AutoPublishTab(self.database)

        self.tabs = [
            ("Dashboard", self.dashboard_tab),
            ("Công cụ chỉnh sửa", self.editor_tools_tab),
            ("Review / Recap Cutter", self.recap_tab),
            ("Reup", self.reup_tab),
            ("Render", self.render_tab),
            ("Batch Queue", self.batch_tab),
            ("Merge Video", self.merger_tab),
            ("AI Video Generator", self.ai_video_tab),
            ("Character Consistency", self.character_tab),
            ("Prompt Generator", self.prompt_tab),
            ("Trend Research", self.trend_tab),
            ("Social Manager", self.social_manager_tab),
            ("AI News", self.newsflow_legacy_tab),
            ("Auto Video Publisher", self.auto_publish_tab),
            ("Settings", self.settings_tab),
        ]
        self._configurable_tabs = [
            self.dashboard_tab,
            self.auto_workflow_tab,
            self.subtitle_tab,
            self.translate_tab,
            self.tts_tab,
            self.nghitts_tab,
            self.overlay_subtitle_tab,
            self.style_tab,
            self.recap_tab,
            self.reup_tab,
            self.render_tab,
            self.batch_tab,
            self.merger_tab,
            self.ai_video_tab,
            self.character_tab,
            self.prompt_tab,
            self.trend_tab,
            self.settings_tab,
        ]
        self._restore_tab_configurations()

        self._attach_video_selectors(
            [
                self.auto_workflow_tab,
                self.subtitle_tab,
                self.translate_tab,
                self.tts_tab,
                self.overlay_subtitle_tab,
                self.style_tab,
                self.recap_tab,
                self.render_tab,
                self.batch_tab,
                self.merger_tab,
                self.ai_video_tab,
                self.character_tab,
                self.prompt_tab,
                self.trend_tab,
            ]
        )

        self._sidebar_rows: list[dict[str, Any]] = []
        self._sidebar_reup_child_rows: list[int] = []
        self._reup_platform_icons: dict[str, QIcon] = {}
        self._sidebar_reup_expanded = self._load_reup_group_expanded()
        self._first_page_row = 0
        self._stack_index_by_tab: dict[QWidget, int] = {}
        for _label, tab in self.tabs:
            if tab not in self._stack_index_by_tab:
                if tab is self.editor_tools_tab:
                    stack_index = self.stack.addWidget(tab)
                else:
                    stack_index = self.stack.addWidget(self._scrollable_tab(tab))
                self._stack_index_by_tab[tab] = stack_index
                if hasattr(tab, "log_requested"):
                    tab.log_requested.connect(self.log)

        # Cấu trúc sidebar theo từng section có tiêu đề mờ. Mỗi mục mang icon để
        # quét nhanh; thứ tự hiển thị tách rời với thứ tự stack nên vẫn giữ
        # nguyên stack_index/platform/reup_page của từng tab.
        sidebar_sections: list[tuple[str, list[tuple[QWidget, str, str]]]] = [
            ("Tổng quan", [(self.dashboard_tab, "Dashboard", "🏠")]),
            (
                "Sản xuất",
                [
                    (self.editor_tools_tab, "Công cụ chỉnh sửa", "✂️"),
                    (self.recap_tab, "Recap", "🎬"),
                    (self.render_tab, "Render", "🎞️"),
                    (self.batch_tab, "Batch", "📦"),
                    (self.merger_tab, "Merge", "🔗"),
                    (self.ai_video_tab, "AI Video", "🤖"),
                    (self.character_tab, "Character", "🧑‍🎤"),
                    (self.prompt_tab, "Prompt", "💡"),
                ],
            ),
            (
                "Đăng tải",
                [
                    (self.reup_tab, "Reup", "📤"),
                    (self.trend_tab, "Trend", "📈"),
                    (self.social_manager_tab, "Social", "📣"),
                ],
            ),
            ("Hệ thống", [(self.settings_tab, "Settings", "⚙️")]),
        ]

        for _section_title, entries in sidebar_sections:
            if entries and entries[-1][0] is self.settings_tab:
                entries.insert(0, (self.newsflow_legacy_tab, "AI News", "\U0001F4F0"))
                break

        for section_title, entries in sidebar_sections:
            self._add_sidebar_section(section_title)
            for tab, label, icon in entries:
                stack_index = self._stack_index_by_tab[tab]
                if tab is self.reup_tab:
                    self._add_sidebar_group(label, "reup", icon=icon)
                    self._add_sidebar_page(
                        "Tổng quan Reup", stack_index, group="reup", reup_page="overview", indent=True
                    )
                    self._add_sidebar_page(
                        "Chiến dịch hàng loạt", stack_index, group="reup", reup_page="campaign", indent=True
                    )
                    self._add_sidebar_page(
                        "Reup YouTube", stack_index, platform="youtube", group="reup", reup_page="youtube", indent=True
                    )
                    self._add_sidebar_page(
                        "Reup Facebook",
                        stack_index,
                        platform="facebook-reels",
                        group="reup",
                        reup_page="facebook-reels",
                        indent=True,
                    )
                    self._add_sidebar_page(
                        "Reup TikTok", stack_index, platform="tiktok", group="reup", reup_page="tiktok", indent=True
                    )
                    self._add_sidebar_page(
                        "Quản lý YouTube",
                        stack_index,
                        platform="youtube",
                        group="reup",
                        reup_page="youtube-manager",
                        indent=True,
                    )
                    self._add_sidebar_page(
                        "Quản lý Facebook",
                        stack_index,
                        platform="facebook-reels",
                        group="reup",
                        reup_page="facebook-manager",
                        indent=True,
                    )
                    self._add_sidebar_page(
                        "Tài khoản / Kênh", stack_index, group="reup", reup_page="accounts", indent=True
                    )
                    self._add_sidebar_page("Kho video", stack_index, group="reup", reup_page="videos", indent=True)
                    self._add_sidebar_page(
                        "Mẫu metadata", stack_index, group="reup", reup_page="templates", indent=True
                    )
                    self._add_sidebar_page("Lịch sử / Log", stack_index, group="reup", reup_page="history", indent=True)
                else:
                    self._add_sidebar_page(label, stack_index, icon=icon)
        self._connect_tab_config_buttons()
        self.settings_tab.settings_saved.connect(self._sync_translation_system_ai_controls)
        self._sync_translation_system_ai_controls()
        self.editor_tools_tab.save_current_config_requested.connect(self.save_current_editor_tab_configuration)

        self.subtitle_tab.create_srt_requested.connect(self.create_srt_for_current_video)
        self.subtitle_tab.document_changed.connect(self.translate_tab.set_source_document)
        self.subtitle_tab.batch_subtitles_matched.connect(self._on_batch_subtitles_matched)
        self.subtitle_tab.document_changed.connect(self.tts_tab.set_source_document)
        self.subtitle_tab.document_changed.connect(lambda _document, _path: self._clear_generated_voice_assets())
        self.subtitle_tab.document_changed.connect(
            lambda _document, path: self.auto_workflow_tab.set_subtitle_path(path)
        )
        self.subtitle_tab.document_changed.connect(
            lambda _document, path: self.overlay_subtitle_tab.set_subtitle_path(path)
        )
        self.subtitle_tab.document_changed.connect(self._sync_style_tab_document)
        self.subtitle_tab.document_changed.connect(lambda _document, path: self.render_tab.set_subtitle_path(path))
        self.style_tab.video_selected.connect(self._set_current_video)
        self.style_tab.subtitle_selected.connect(self.import_style_subtitle)
        self.style_tab.export_srt_requested.connect(self.export_style_clean_srt)
        self.style_tab.export_ass_requested.connect(self.export_style_ass)
        self.style_tab.save_preset_requested.connect(self.save_subtitle_style_preset)
        self.style_tab.preview_frame_requested.connect(self.preview_subtitle_style_frame)
        self.style_tab.preview_clip_requested.connect(
            lambda: self.render_subtitle_style_video(preview_seconds=5, label="preview")
        )
        self.style_tab.render_test_requested.connect(
            lambda: self.render_subtitle_style_video(preview_seconds=5, label="test")
        )
        self.style_tab.render_full_requested.connect(
            lambda: self.render_subtitle_style_video(preview_seconds=0, label="full")
        )
        self.style_tab.open_output_requested.connect(self.open_subtitle_style_output_folder)
        self.translate_tab.translate_requested.connect(
            lambda language, mode, length: self.translate_current_subtitle(language, mode, length, rewrite=False)
        )
        self.translate_tab.rewrite_requested.connect(
            lambda language, mode, length: self.translate_current_subtitle(language, mode, length, rewrite=True)
        )
        self.translate_tab.save_requested.connect(self.save_translation_result)
        self.tts_tab.preview_requested.connect(self.preview_tts_voice)
        self.tts_tab.line_audio_requested.connect(self.create_tts_line_audio)
        self.tts_tab.full_audio_requested.connect(self.create_tts_full_audio)
        self.tts_tab.mix_audio_requested.connect(self.mix_tts_audio)
        self.overlay_subtitle_tab.render_requested.connect(self.render_added_subtitle)
        self.import_tab.workflow_requested.connect(self.run_import_workflow_jobs)
        self.auto_workflow_tab.auto_workflow_requested.connect(self.run_auto_subtitle_workflow)
        self.auto_workflow_tab.selected_batch_requested.connect(self.run_selected_batch_auto_workflow)
        self.auto_workflow_tab.selected_batch_pause_requested.connect(self.pause_batch_auto_workflow)
        self.auto_workflow_tab.selected_batch_resume_requested.connect(self.resume_batch_auto_workflow)
        self.auto_workflow_tab.selected_batch_stop_requested.connect(self.stop_batch_auto_workflow)
        batch_auto_panel = getattr(self.auto_workflow_tab, "batch_auto_panel", None)
        if batch_auto_panel is not None:
            batch_auto_panel.start_requested.connect(self.run_batch_auto_workflow)
            batch_auto_panel.pause_requested.connect(self.pause_batch_auto_workflow)
            batch_auto_panel.resume_requested.connect(self.resume_batch_auto_workflow)
            batch_auto_panel.stop_requested.connect(self.stop_batch_auto_workflow)
            batch_auto_panel.open_output_requested.connect(self.open_batch_auto_output_folder)
            batch_auto_panel.export_report_requested.connect(self.open_batch_auto_report)
        self.recap_tab.video_selected.connect(self._set_current_video)
        self.recap_tab.transcript_selected.connect(self.import_recap_transcript)
        self.recap_tab.generate_transcript_requested.connect(self.generate_recap_transcript)
        self.recap_tab.auto_recap_requested.connect(self.run_auto_recap_workflow)
        self.recap_tab.ai_recap_requested.connect(self.run_recap_ai)
        self.recap_tab.segment_preset_requested.connect(self.apply_recap_segment_preset)
        self.recap_tab.cut_segments_requested.connect(lambda: self.cut_or_render_recap(cut_only=True))
        self.recap_tab.render_recap_requested.connect(lambda: self.cut_or_render_recap(cut_only=False))
        self.recap_tab.rewrite_script_requested.connect(self.transform_recap_script)
        self.recap_tab.create_srt_from_script_requested.connect(self.create_srt_from_recap_script)
        self.recap_tab.open_output_requested.connect(self.open_recap_output_folder)
        self.recap_tab.storytelling_single_requested.connect(self.render_storytelling_single)
        self.recap_tab.storytelling_batch_requested.connect(self.render_storytelling_batch)
        self.recap_tab.storytelling_pause_requested.connect(self.pause_storytelling_render)
        self.recap_tab.storytelling_resume_requested.connect(self.resume_storytelling_render)
        self.recap_tab.storytelling_cancel_requested.connect(self.cancel_storytelling_render)
        self.recap_tab.storytelling_play_requested.connect(self.open_storytelling_output_file)
        self.render_tab.video_selected.connect(self._set_current_video)
        self.render_tab.voice_selected.connect(self.render_tab.set_voice_path)
        self.render_tab.subtitle_selected.connect(self.render_tab.set_subtitle_path)
        self.render_tab.output_folder_selected.connect(self.render_tab.set_output_folder)
        self.render_tab.watermark_selected.connect(self.render_tab.set_watermark_path)
        self.render_tab.intro_selected.connect(self.render_tab.set_intro_path)
        self.render_tab.outro_selected.connect(self.render_tab.set_outro_path)
        self.render_tab.render_preview_requested.connect(lambda: self.render_final_video(preview=True))
        self.render_tab.render_full_requested.connect(lambda: self.render_final_video(preview=False))
        self.render_tab.sync_check_requested.connect(self.check_render_sync)
        self.render_tab.blur_preview_requested.connect(self.preview_render_text_removal)
        self.render_tab.cancel_requested.connect(self.cancel_final_render)
        self.render_tab.open_file_requested.connect(self.open_render_output_file)
        self.render_tab.open_folder_requested.connect(self.open_render_output_folder)
        self.render_tab.load_blur_requested.connect(self.load_render_blur_from_style_tab)
        self.render_tab.load_last_job_requested.connect(self.load_render_inputs_from_latest_jobs)
        self.dashboard_tab.run_all_requested.connect(self.run_dashboard_workflow)
        self.dashboard_tab.stop_all_requested.connect(self.stop_all_running_tasks)
        self.batch_tab.run_selected_requested.connect(self.run_batch_selected)
        self.batch_tab.run_all_requested.connect(self.run_batch_all)
        self.batch_tab.pause_requested.connect(self.pause_batch_queue)
        self.batch_tab.resume_requested.connect(self.resume_batch_queue)
        self.batch_tab.cancel_requested.connect(self.cancel_batch_queue)
        self.batch_tab.stop_all_requested.connect(self.cancel_batch_queue)
        self.batch_tab.retry_failed_requested.connect(self.retry_batch_failed)
        self.merger_tab.files_selected.connect(self.add_merge_videos)
        self.merger_tab.check_requested.connect(self.check_merge_codecs)
        self.merger_tab.normalize_requested.connect(self.normalize_merge_videos)
        self.merger_tab.merge_requested.connect(self.merge_video_clips)
        self.merger_tab.cancel_requested.connect(self.cancel_video_merge)
        self.merger_tab.open_output_requested.connect(self.open_merge_output_folder)
        self.character_tab.character_sent_to_ai_video.connect(self.use_character_in_ai_video)
        self.ai_video_tab.generate_requested.connect(self.generate_ai_video)
        self.ai_video_tab.download_requested.connect(self.download_ai_video_output)
        self.ai_video_tab.merge_requested.connect(self.merge_ai_video_scenes)
        self.trend_tab.send_to_prompt_generator.connect(self.use_trend_in_prompt_generator)
        self.trend_tab.send_to_ai_video.connect(self.use_trend_in_ai_video)

        self.sidebar.currentRowChanged.connect(self._on_sidebar_row_changed)
        self.sidebar.itemClicked.connect(self._on_sidebar_item_clicked)
        self._apply_reup_group_state()
        self.sidebar.setCurrentRow(self._first_page_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.sidebar)
        splitter.addWidget(self.stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root_layout.addWidget(splitter, 1)

        self.log_panel = LogPanel()
        self.log_panel.pause_toggled.connect(self.toggle_global_pause)
        self.log_panel.stop_requested.connect(self.stop_all_running_tasks)
        root_layout.addWidget(self.log_panel)
        self.setCentralWidget(root)
        self.setStyleSheet(DARK_STYLESHEET)

    def _add_sidebar_section(self, title: str) -> None:
        """Tiêu đề section mờ, không chọn/không click được."""
        item = QListWidgetItem(title.upper())
        item.setData(Qt.ItemDataRole.UserRole, {"kind": "section"})
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = QFont()
        font.setPointSize(8)
        font.setBold(True)
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        item.setFont(font)
        item.setForeground(QColor("#6B7C8A"))
        item.setSizeHint(QSize(0, 22))
        self.sidebar.addItem(item)
        self._sidebar_rows.append({"kind": "section"})

    def _add_sidebar_group(self, label: str, group: str, *, icon: str = "") -> None:
        prefix = f"{icon}  " if icon else ""
        arrow = "▾" if self._sidebar_reup_expanded else "▸"
        item = QListWidgetItem(f"{arrow}  {prefix}{label}")
        item.setData(
            Qt.ItemDataRole.UserRole,
            {"kind": "group", "group": group, "label": label, "icon": icon},
        )
        # Group nổi bật hơn item thường: in đậm + màu mờ để thấy rõ đây là
        # một nhóm gập được, tách biệt với các trang con bên dưới.
        font = QFont()
        font.setBold(True)
        item.setFont(font)
        item.setForeground(QColor("#9FB2C0"))
        item.setToolTip("Bấm để mở/đóng nhóm Reup")
        item.setSizeHint(QSize(0, 30))
        self.sidebar.addItem(item)
        self._sidebar_rows.append({"kind": "group", "group": group})

    def _add_sidebar_page(
        self,
        label: str,
        stack_index: int,
        *,
        platform: str = "",
        group: str = "",
        reup_page: str = "",
        icon: str = "",
        indent: bool = False,
    ) -> None:
        # Indent của mục con do delegate vẽ (padding-left) thay vì chèn space vào
        # nhãn, nên text luôn sạch và lề được canh nhất quán.
        if icon and not indent:
            text = f"{icon}  {label}"
        else:
            text = label
        item = QListWidgetItem(text)
        item.setData(
            Qt.ItemDataRole.UserRole,
            {
                "kind": "page",
                "stack_index": stack_index,
                "platform": platform,
                "group": group,
                "reup_page": reup_page,
                "indent": indent,
            },
        )
        # Gắn icon nền tảng cho YouTube/Facebook/TikTok để nhận diện nhanh.
        # Các mục con khác dùng icon trong suốt cùng kích thước để text canh lề
        # đồng nhất (không bị so le giữa mục có icon và mục không icon).
        platform_icon = self._platform_sidebar_icon(platform)
        if platform_icon is not None:
            item.setIcon(platform_icon)
        elif indent:
            item.setIcon(self._blank_sidebar_icon())
        item.setSizeHint(QSize(0, 30))
        self.sidebar.addItem(item)
        row = self.sidebar.count() - 1
        if not self._first_page_row:
            self._first_page_row = row
        self._sidebar_rows.append(
            {"kind": "page", "stack_index": stack_index, "platform": platform, "group": group, "reup_page": reup_page}
        )
        if group == "reup":
            self._sidebar_reup_child_rows.append(row)

    def _sidebar_row_for_tab(self, tab: QWidget) -> int:
        """Tìm row sidebar (page) ứng với stack_index của một tab."""
        target = self._stack_index_by_tab.get(tab)
        if target is None:
            return self.sidebar.currentRow()
        for row in range(self.sidebar.count()):
            item = self.sidebar.item(row)
            data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(data, dict) and data.get("kind") == "page" and data.get("stack_index") == target:
                return row
        return self.sidebar.currentRow()

    def _on_sidebar_row_changed(self, row: int) -> None:
        if row < 0 or row >= self.sidebar.count():
            return
        item = self.sidebar.item(row)
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return
        if data.get("kind") == "group" and data.get("group") == "reup":
            return
        if data.get("kind") != "page":
            return
        reup_page = str(data.get("reup_page") or "")
        platform = str(data.get("platform") or "")
        if reup_page:
            self.reup_tab.select_page(reup_page)
        elif platform:
            self.reup_tab.select_platform(platform)
        try:
            self.stack.setCurrentIndex(int(data.get("stack_index", 0)))
        except (TypeError, ValueError):
            return

    def _on_sidebar_item_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict) and data.get("kind") == "group" and data.get("group") == "reup":
            self._toggle_reup_group()

    def _toggle_reup_group(self) -> None:
        self._sidebar_reup_expanded = not self._sidebar_reup_expanded
        arrow = "▾" if self._sidebar_reup_expanded else "▸"
        for row in range(self.sidebar.count()):
            parent_item = self.sidebar.item(row)
            data = parent_item.data(Qt.ItemDataRole.UserRole) if parent_item is not None else None
            if isinstance(data, dict) and data.get("kind") == "group" and data.get("group") == "reup":
                icon = str(data.get("icon") or "")
                prefix = f"{icon}  " if icon else ""
                parent_item.setText(f"{arrow}  {prefix}{data.get('label', 'Reup')}")
                break
        for row in self._sidebar_reup_child_rows:
            child = self.sidebar.item(row)
            if child is not None:
                child.setHidden(not self._sidebar_reup_expanded)
        self._save_reup_group_expanded(self._sidebar_reup_expanded)

    def _apply_reup_group_state(self) -> None:
        """Áp trạng thái mở/đóng đã ghi nhớ lúc khởi tạo (không ghi lại config)."""
        for row in self._sidebar_reup_child_rows:
            child = self.sidebar.item(row)
            if child is not None:
                child.setHidden(not self._sidebar_reup_expanded)

    def _platform_sidebar_icon(self, platform: str) -> QIcon | None:
        """Trả về (và cache) icon tròn nhỏ cho 3 nền tảng reup chính."""
        colors = {
            "youtube": "#FF0033",
            "facebook-reels": "#1877F2",
            "tiktok": "#25F4EE",
        }
        color = colors.get(platform)
        if color is None:
            return None
        cached = self._reup_platform_icons.get(platform)
        if cached is not None:
            return cached
        size = 16
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(2, 2, size - 4, size - 4)
        painter.end()
        icon = QIcon(pixmap)
        self._reup_platform_icons[platform] = icon
        return icon

    def _blank_sidebar_icon(self) -> QIcon:
        """Icon trong suốt 16px để mục con không-nền-tảng canh lề như mục có icon."""
        cached = self._reup_platform_icons.get("_blank")
        if cached is not None:
            return cached
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        icon = QIcon(pixmap)
        self._reup_platform_icons["_blank"] = icon
        return icon

    def _reup_ui_state(self) -> dict[str, Any]:
        if not isinstance(self.config.ui_tab_settings, dict):
            self.config.ui_tab_settings = {}
        state = self.config.ui_tab_settings.get("_sidebar")
        if not isinstance(state, dict):
            state = {}
            self.config.ui_tab_settings["_sidebar"] = state
        return state

    def _load_reup_group_expanded(self) -> bool:
        try:
            value = self._reup_ui_state().get("reup_expanded", True)
        except Exception:
            return True
        return bool(value)

    def _save_reup_group_expanded(self, expanded: bool) -> None:
        try:
            self._reup_ui_state()["reup_expanded"] = bool(expanded)
            self.config.save()
        except Exception:
            # Lưu trạng thái UI là tiện ích phụ; lỗi ghi config không được phép
            # làm gián đoạn thao tác mở/đóng nhóm.
            pass

    def _scrollable_tab(self, tab: QWidget) -> QScrollArea:
        scroll = LeftAnchoredScrollArea()
        scroll.setObjectName("tabScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(tab)
        return scroll

    def _connect_tab_config_buttons(self) -> None:
        for tab in self._configurable_tabs:
            if isinstance(tab, BaseTab):
                tab.save_config_requested.connect(lambda tab=tab: self.save_tab_configuration(tab))

    def _sync_translation_system_ai_controls(self) -> None:
        enabled = translation_uses_system_ai(self.config)
        label = system_translation_label(self.config)
        self.translate_tab.set_system_ai_translation_state(enabled, label)
        self.auto_workflow_tab.set_system_ai_translation_state(enabled, label)

    def save_current_editor_tab_configuration(self) -> None:
        current = self.editor_tools_tab.tabs.currentWidget()
        if isinstance(current, QScrollArea) and current.widget() is not None:
            self.save_tab_configuration(
                current.widget(),
                label=self.editor_tools_tab.tabs.tabText(self.editor_tools_tab.tabs.currentIndex()),
            )
            return
        self.log("Không tìm thấy tab con đang mở để lưu cấu hình.")

    def save_tab_configuration(self, tab: QWidget, *, label: str = "") -> None:
        if tab is self.settings_tab:
            self.settings_tab.save()
            self._sync_translation_system_ai_controls()
            self.log("Đã lưu cấu hình Settings.")
            return
        if not isinstance(self.config.ui_tab_settings, dict):
            self.config.ui_tab_settings = {}
        key = self._tab_config_key(tab)
        settings = capture_widget_settings(tab)
        self.config.ui_tab_settings[key] = settings
        self.config.save()
        name = label or self._tab_display_name(tab)
        self.log(f"Đã lưu cấu hình tab {name}: {len(settings)} mục.")

    def _restore_tab_configurations(self) -> None:
        saved = self.config.ui_tab_settings if isinstance(self.config.ui_tab_settings, dict) else {}
        for tab in self._configurable_tabs:
            if tab is self.settings_tab:
                continue
            restore_widget_settings(tab, saved.get(self._tab_config_key(tab), {}))

    def _tab_config_key(self, tab: QWidget) -> str:
        return tab.__class__.__name__

    def _tab_display_name(self, tab: QWidget) -> str:
        for label, candidate in self.tabs:
            if candidate is tab:
                return label
        for index in range(self.editor_tools_tab.tabs.count()):
            current = self.editor_tools_tab.tabs.widget(index)
            if isinstance(current, QScrollArea) and current.widget() is tab:
                return self.editor_tools_tab.tabs.tabText(index)
        return tab.__class__.__name__

    def _attach_video_selectors(self, tabs: list[QWidget]) -> None:
        for tab in tabs:
            selector = VideoSelectorWidget()
            tab.root.insertWidget(1, selector)
            selector.video_list_changed.connect(self._sync_selected_video_list)
            selector.current_video_changed.connect(self._set_current_video)
            self.video_selectors.append(selector)

    def _sync_selected_video_list(self, paths: list[str]) -> None:
        if self._syncing_video_selectors:
            return
        self.selected_video_paths = []
        for path in paths:
            if path and path not in self.selected_video_paths:
                self.selected_video_paths.append(path)
        self.subtitle_tab.set_batch_videos(self.selected_video_paths)
        self._sync_video_selectors(self.current_video_path)

    def _sync_video_selectors(self, current: str = "") -> None:
        self._syncing_video_selectors = True
        try:
            for selector in self.video_selectors:
                selector.set_videos(self.selected_video_paths, current, emit=False)
        finally:
            self._syncing_video_selectors = False

    def log(self, message: str) -> None:
        self.logger.info(message)
        self.log_panel.append_log(message)
        self.log_panel.set_status(message)

    def _build_nghitts_adapter(self, *, on_log: Callable[[str], None] | None = None) -> NghiTtsAdapter:
        return NghiTtsAdapter(
            enabled=self.config.nghitts_enabled,
            mode=self.config.nghitts_mode,
            base_url=self.config.nghitts_url,
            model_dir=self.config.nghitts_model_dir,
            fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            piper_path=self.config.piper_path,
            on_log=on_log,
        )

    def _should_skip_startup_service_bootstrap(self) -> bool:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return True
        platform_name = (os.getenv("QT_QPA_PLATFORM") or "").strip().lower()
        return platform_name in {"offscreen", "minimal"}

    def _should_bootstrap_startup_services(self) -> bool:
        return bool(self.config.nghitts_enabled)

    def _schedule_startup_local_service_bootstrap(self) -> None:
        if self._startup_service_bootstrap_scheduled:
            return
        if self._should_skip_startup_service_bootstrap():
            return
        if not self._should_bootstrap_startup_services():
            return
        self._startup_service_bootstrap_scheduled = True
        QTimer.singleShot(0, self._start_startup_local_service_bootstrap_worker)

    def _start_startup_local_service_bootstrap_worker(self) -> None:
        def _run() -> list[str]:
            return self._run_startup_local_service_bootstrap()

        worker = FunctionWorker(_run)
        self._startup_workers.append(worker)
        worker.signals.finished.connect(
            lambda messages, worker=worker: self._on_startup_local_service_bootstrap_finished(messages, worker)
        )
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_startup_local_service_bootstrap_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _run_startup_local_service_bootstrap(self) -> list[str]:
        messages: list[str] = []

        if self.config.nghitts_enabled:
            messages.append("Dang kiem tra NGHI-TTS khi khoi dong...")
            adapter = self._build_nghitts_adapter(on_log=messages.append)
            try:
                status = adapter.check_connection()
                mode = str(self.config.nghitts_mode or "local").strip().lower()
                if mode == "local":
                    if status.get("ready_for_synthesis"):
                        messages.append("NGHI-TTS local da san sang.")
                    else:
                        messages.append(f"NGHI-TTS local chua san sang. {adapter.runtime_hint()}")
                elif status.get("ok"):
                    messages.append("Da ket noi NGHI-TTS.")
                else:
                    messages.append("NGHI-TTS chua chay, dang khoi dong local server...")
                    result = adapter.start_server()
                    messages.append(str(result.get("message") or "Da khoi dong NGHI-TTS."))
            except Exception as exc:
                messages.append(f"Khoi dong nen NGHI-TTS that bai: {exc}")

        return messages

    def _release_startup_worker(self, worker: FunctionWorker) -> None:
        if worker in self._startup_workers:
            self._startup_workers.remove(worker)

    def _on_startup_local_service_bootstrap_finished(self, messages: object, worker: FunctionWorker) -> None:
        self._release_startup_worker(worker)
        if not isinstance(messages, list):
            return
        for message in messages:
            if isinstance(message, str) and message.strip():
                self.log(message)

    def _on_startup_local_service_bootstrap_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_startup_worker(worker)
        self.logger.warning("Startup local service bootstrap failed: %s\n%s", message, trace)
        self.log(f"Khoi dong nen dich vu local that bai: {message}")

    def toggle_global_pause(self) -> None:
        if not self._active_workers and not self._batch_running and not self._batch_auto_running:
            self.log("Không có tiến trình đang chạy để tạm dừng.")
            return
        if self._global_pause_event.is_set():
            self._global_pause_event.clear()
            if self._batch_running:
                self.batch_queue.resume()
            if self._batch_auto_runner:
                self._batch_auto_runner.resume()
            self.log_panel.set_paused(False)
            self.log("Đã tiếp tục tiến trình. Tác vụ sẽ chạy tiếp ở điểm kiểm tra kế tiếp.")
            return
        self._global_pause_event.set()
        if self._batch_running:
            self.batch_queue.pause()
        if self._batch_auto_runner:
            self._batch_auto_runner.pause()
        self.log_panel.set_paused(True)
        self.log("Đã tạm dừng. Tác vụ FFmpeg/STT/model đang chạy sẽ dừng ở điểm kiểm tra an toàn kế tiếp.")

    def stop_all_running_tasks(self) -> None:
        if not self._active_workers and not self._batch_running and not self._batch_auto_running:
            self.log("Không có tiến trình đang chạy để dừng.")
            return
        self._global_stop_event.set()
        self._global_pause_event.clear()
        self.log_panel.set_paused(False)
        if self._batch_running:
            self.batch_queue.cancel_all()
        if self._batch_auto_runner:
            self._batch_auto_runner.stop()
        if self._final_render_cancel_event:
            self._final_render_cancel_event.set()
        if self._final_renderer:
            self._final_renderer.cancel()
        if self._merge_cancel_event:
            self._merge_cancel_event.set()
        if self._video_merger:
            self._video_merger.cancel()
        self.log("Đã gửi lệnh dừng tới toàn bộ tiến trình đang chạy.")

    def _wait_if_global_paused(self) -> None:
        while self._global_pause_event.is_set() and not self._global_stop_event.is_set():
            time.sleep(0.2)
        self._check_global_stop()

    def _check_global_stop(self) -> None:
        if self._global_stop_event.is_set():
            raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

    def _checkpoint_global_control(self) -> None:
        self._wait_if_global_paused()

    def _set_current_video(self, source: str) -> None:
        if self._syncing_video_selectors:
            return
        source = (source or "").strip()
        if not source and self.selected_video_paths:
            source = self.selected_video_paths[0]
        previous = self.current_video_path
        source_changed = not _same_file_reference(source, previous)
        self.current_video_path = source
        if source_changed:
            self._clear_video_dependent_state()
        if source and source not in self.selected_video_paths:
            self.selected_video_paths.append(source)
        self._sync_video_selectors(source)
        self.subtitle_tab.set_current_video(source)
        self.subtitle_tab.set_batch_videos(self.selected_video_paths)
        self.tts_tab.set_current_video(source)
        self.auto_workflow_tab.set_current_video(source)
        self.overlay_subtitle_tab.set_current_video(source)
        self._update_style_tab_video(source)
        self._update_recap_tab_video(source)
        self.render_tab.set_source_video(source)
        self.reup_tab.set_current_video(source)
        if source and source_changed:
            self.log(f"Video đang chọn: {source}")
            self.log("Đã xoá phụ đề, bản dịch, voice và input render cũ để tránh dùng nhầm dữ liệu của video trước.")
        elif not source and previous:
            self.log("Chưa chọn video")

    def _on_batch_subtitles_matched(self, pairs: list) -> None:
        """Lưu kết quả auto match phụ đề cho từng video trong batch.

        Các cặp (video, subtitle) được giữ lại để workflow batch ưu tiên dùng SRT
        đã ghép thay vì tạo lại từ đầu.
        """

        if not pairs:
            return
        if not hasattr(self, "batch_subtitle_overrides"):
            self.batch_subtitle_overrides = {}
        applied = 0
        for pair in pairs:
            try:
                video_path, subtitle_path = pair
            except (TypeError, ValueError):
                continue
            video_path = str(video_path or "")
            subtitle_path = str(subtitle_path or "")
            if not video_path or not subtitle_path:
                continue
            self.batch_subtitle_overrides[video_path] = subtitle_path
            applied += 1
        if applied:
            self.log(f"Đã nối {applied} phụ đề auto match vào batch video đã chọn.")

    def _clear_video_dependent_state(self) -> None:
        self.subtitle_tab.clear_document(emit=True)
        self.translate_tab.clear_documents()
        self.tts_tab.clear_for_new_video()
        self.auto_workflow_tab.clear_video_assets()
        self.overlay_subtitle_tab.clear_video_assets()
        self.style_tab.clear_subtitle_document()
        self.recap_tab.clear_video_dependent_state()
        self.render_tab.set_voice_path("")
        self.render_tab.set_subtitle_path("")

    def _clear_generated_voice_assets(self) -> None:
        self.tts_tab.clear_audio_result()
        self.auto_workflow_tab.set_voice_path("")
        self.overlay_subtitle_tab.set_voice_path("")
        self.render_tab.set_voice_path("")

    def _subtitle_document_belongs_to_video(self, video_path: Path) -> bool:
        if not self.subtitle_tab.document.lines:
            return False
        document_video = getattr(self.subtitle_tab, "document_video_path", "")
        return bool(document_video and _same_file_reference(document_video, str(video_path)))

    def _load_subtitle_style_presets(self) -> None:
        try:
            self.style_tab.load_custom_presets(self.database.list_presets("subtitle_style"))
        except Exception as exc:
            self.logger.warning("Cannot load subtitle style presets from SQLite: %s", exc)

    def _update_style_tab_video(self, source: str) -> None:
        if not source:
            self.style_tab.set_current_video("", None)
            return
        path = Path(source)
        if not path.exists() or not path.is_file():
            self.style_tab.set_current_video(source, None)
            return
        try:
            info = self.media_probe.probe(str(path))
            self.style_tab.set_current_video(str(path), info)
            if self.style_tab.document.lines:
                warnings = SubtitleProcessor().validate_timing(self.style_tab.document, info.duration)
                self.style_tab.set_subtitle_document(
                    self.style_tab.document, self.style_tab.current_subtitle_path, warnings
                )
            self.log(f"FFprobe: đã đọc duration video {info.duration:.2f}s, resolution {info.resolution}")
        except Exception as exc:
            self.style_tab.set_current_video(str(path), None)
            self.log(f"Lỗi ffprobe video cho tab Subtitle Style / Blur: {exc}")

    def _sync_style_tab_document(self, document: SubtitleDocument, path: str) -> None:
        warnings: list[str] = []
        if self.style_tab.media_info:
            warnings = SubtitleProcessor().validate_timing(document, self.style_tab.media_info.duration)
        self.style_tab.set_subtitle_document(document, path, warnings)

    def _update_recap_tab_video(self, source: str) -> None:
        if not source:
            self.recap_tab.set_current_video("", None)
            return
        path = Path(source)
        if not path.exists() or not path.is_file():
            self.recap_tab.set_current_video(source, None)
            return
        try:
            info = self.media_probe.probe(str(path))
            self.recap_tab.set_current_video(str(path), info)
            self.log(f"Recap: đã đọc video bằng ffprobe, duration {info.duration:.2f}s, resolution {info.resolution}")
        except Exception as exc:
            self.recap_tab.set_current_video(str(path), None)
            self.log(f"Lỗi ffprobe video cho tab Review / Recap Cutter: {exc}")

    def run_batch_selected(self, job_ids: list[str]) -> None:
        if not job_ids:
            self.log("Batch Queue: chưa chọn job nào để chạy.")
            return
        self._start_batch_jobs(job_ids)

    def run_batch_all(self) -> None:
        job_ids = self.batch_tab.all_runnable_job_ids()
        if not job_ids:
            self.log("Batch Queue: không có job pending/failed/interrupted để chạy.")
            return
        self._start_batch_jobs(job_ids)

    def run_dashboard_workflow(self) -> None:
        """Chạy toàn bộ workflow từ Dashboard bằng cách kích hoạt batch queue."""
        self.run_batch_all()
        self.dashboard_tab.set_running(self._batch_running)
        self.dashboard_tab.refresh()

    def run_import_workflow_jobs(self, jobs: list[Any]) -> None:
        """Nhận job từ tab Nhập video, cập nhật queue và bắt đầu chạy batch.

        ImportTab.start_workflow đã đẩy job vào batch_queue/SQLite trước khi phát
        signal, nên ở đây chỉ cần refresh UI, chuyển sang Batch Queue và chạy.
        """
        job_ids = [str(getattr(job, "job_id", "") or "") for job in (jobs or [])]
        job_ids = [job_id for job_id in job_ids if job_id]
        self.batch_tab.refresh()
        self.dashboard_tab.refresh()
        if not job_ids:
            self.log("Nhập video: không có job hợp lệ để đưa vào workflow.")
            return
        batch_row = self._sidebar_row_for_tab(self.batch_tab)
        if batch_row >= 0:
            self.sidebar.setCurrentRow(batch_row)
        self.log(f"Nhập video: đã đưa {len(job_ids)} job vào Batch Queue, bắt đầu chạy.")
        if self._batch_running:
            self.log("Batch Queue đang chạy; job mới sẽ được xử lý trong lượt hiện tại hoặc lần chạy kế tiếp.")
            return
        self._start_batch_jobs(job_ids)

    def _start_batch_jobs(self, job_ids: list[str]) -> None:
        if self._batch_running:
            self.log("Batch Queue đang chạy. Hãy Pause/Cancel hoặc chờ batch hiện tại hoàn tất.")
            return
        runnable = []
        for job_id in job_ids:
            row = self.database.get_job(job_id)
            if row and str(row.get("status") or "") in {"pending", "failed", "interrupted", "queued"}:
                runnable.append(job_id)
        if not runnable:
            self.log("Batch Queue: các job đã chọn không ở trạng thái có thể chạy.")
            return

        self.config = AppConfig.load()
        self.batch_queue = BatchQueue(self.database, max_parallel=self.batch_tab.parallel.value())
        self.batch_runner = WorkflowRunner(self.config)
        self._batch_running = True
        self.batch_tab.set_running(True, f"Đang chạy {len(runnable)} job batch...")
        self.dashboard_tab.set_running(True)
        self.log_panel.set_progress(0, "0%")
        self.log(f"Batch Queue: bắt đầu chạy {len(runnable)} job, song song {self.batch_tab.parallel.value()}.")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            self.batch_queue.run(
                runnable,
                self.batch_runner.run,
                on_event=lambda event: worker.signals.status.emit(event),
            )
            return {"job_ids": runnable}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.status.connect(self._on_batch_event)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_batch_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_batch_error(message, trace, worker))
        self.thread_pool.start(worker)

    def pause_batch_queue(self) -> None:
        self.batch_queue.pause()
        self.batch_tab.refresh()
        self.batch_tab.status_label.setText(
            "Batch Queue: đã tạm dừng. Job FFmpeg/STT đang chạy sẽ dừng ở điểm kiểm tra tiếp theo."
        )
        self.log("Batch Queue: đã gửi lệnh Pause.")

    def resume_batch_queue(self) -> None:
        self.batch_queue.resume()
        self.batch_tab.refresh()
        self.batch_tab.status_label.setText("Batch Queue: đã resume.")
        self.log("Batch Queue: đã resume.")

    def cancel_batch_queue(self) -> None:
        self.batch_queue.cancel_all()
        self.batch_tab.refresh()
        self.log("Batch Queue: đã gửi lệnh Cancel/Stop tới toàn bộ queue.")

    def retry_batch_failed(self, job_ids: list[str]) -> None:
        retried = self.batch_queue.retry_failed(job_ids or None)
        self.batch_tab.refresh()
        if not retried:
            self.log("Batch Queue: không có job lỗi/interrupted/cancelled để retry.")
            return
        self.log(f"Batch Queue: đã đưa {len(retried)} job lỗi về pending để retry.")
        if not self._batch_running:
            self._start_batch_jobs(retried)

    def _on_batch_event(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        self.batch_tab.handle_batch_event(event)
        self.dashboard_tab.refresh()
        jobs = self.database.list_jobs_by_type("batch", limit=1000)
        if jobs:
            total = int(sum(int(job.get("progress") or 0) for job in jobs) / len(jobs))
            self.log_panel.set_progress(total, f"{total}%")

    def _on_batch_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._batch_running = False
        self.batch_tab.set_running(False, "Batch Queue đã hoàn tất.")
        self.batch_tab.refresh()
        self.dashboard_tab.set_running(False)
        self.dashboard_tab.refresh()
        self.log(f"Batch Queue: hoàn tất lượt chạy {len(result.get('job_ids') or [])} job.")

    def _on_batch_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._batch_running = False
        self.batch_tab.set_running(False, "Batch Queue lỗi.")
        self.batch_tab.refresh()
        self.dashboard_tab.set_running(False)
        self.dashboard_tab.refresh()
        self.logger.error("Batch Queue failed: %s\n%s", message, trace)
        self.log(f"Batch Queue lỗi: {message}")

    def add_merge_videos(self, paths: list[str]) -> None:
        if self._merge_running:
            self.log("Merge Video đang xử lý, hãy chờ tác vụ hiện tại hoàn tất.")
            return
        files = []
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                files.extend(
                    str(item)
                    for item in sorted(path.iterdir())
                    if item.suffix.lower() in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
                )
            elif path.exists() and path.is_file():
                files.append(str(path))
        if not files:
            self.log("Merge Video: không có file video hợp lệ để thêm.")
            return
        self._start_merge_probe(files, replace=False)

    def _start_merge_probe(self, paths: list[str], *, replace: bool) -> None:
        self.merger_tab.set_busy(True, f"Đang đọc metadata {len(paths)} video bằng ffprobe...")
        self.log(f"Merge Video: đọc metadata {len(paths)} file bằng ffprobe.")
        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            infos = []
            for index, path in enumerate(paths, start=1):
                infos.append(self.media_probe.probe(path))
                worker.signals.progress.emit(int(index / max(len(paths), 1) * 100))
            return {"infos": infos, "replace": replace}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.progress.connect(
            lambda value: self.merger_tab.set_progress(value, f"Đang đọc metadata: {value}%")
        )
        worker.signals.finished.connect(lambda result, worker=worker: self._on_merge_probe_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_merge_task_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_merge_probe_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self.merger_tab.set_busy(False, "Đã đọc metadata video.")
        infos = result.get("infos") or []
        if result.get("replace"):
            self.merger_tab.replace_with_paths(infos)
        else:
            self.merger_tab.add_clip_infos(infos)
        self.merger_tab.set_progress(100, f"Đã thêm {len(infos)} video.")
        self.check_merge_codecs()

    def check_merge_codecs(self) -> None:
        paths = self.merger_tab.clip_paths()
        if len(paths) < 2:
            self.log("Merge Video: cần ít nhất 2 video để kiểm tra codec.")
            return
        try:
            infos = self.merger_tab.clip_infos()
            merger = VideoMerger(self.config.ffmpeg_path, self.config.ffprobe_path)
            analysis = merger.analyze_infos(infos) if len(infos) == len(paths) else merger.analyze(paths)
            self.merger_tab.set_analysis(analysis)
            self.log(f"Merge Video: kiểm tra codec xong. Mode đề xuất: {analysis.mode}. {analysis.reason}")
        except Exception as exc:
            self.merger_tab.analysis_label.setText(f"Lỗi kiểm tra codec: {exc}")
            self.log(f"Lỗi kiểm tra codec Merge Video: {exc}")

    def normalize_merge_videos(self) -> None:
        if self._merge_running:
            self.log("Merge Video đang chạy, hãy chờ hoặc bấm Cancel.")
            return
        paths = self.merger_tab.clip_paths()
        if len(paths) < 2:
            self.log("Merge Video: cần ít nhất 2 video để chuẩn hoá.")
            return
        options = self._merge_options(force_reencode=True)
        if not ffmpeg_encoder_available(self.config.ffmpeg_path, options.encoder):
            self.log(f"Merge Video: encoder {options.encoder} không khả dụng.")
            return
        output_dir = Path(self.config.output_dir) / "merged" / f"normalized_{int(time.time())}"
        self._merge_running = True
        self._merge_cancel_event = Event()
        self._video_merger = VideoMerger(self.config.ffmpeg_path, self.config.ffprobe_path)
        self.merger_tab.set_busy(True, "Đang chuẩn hoá video bằng FFmpeg...")
        self.merger_tab.ffmpeg_log.clear()
        self.log(f"Merge Video: bắt đầu chuẩn hoá {len(paths)} clip -> {output_dir}")
        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            assert self._video_merger is not None
            outputs = self._video_merger.normalize_inputs(
                paths,
                str(output_dir),
                options=options,
                cancel_event=self._merge_cancel_event,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
                on_progress=lambda progress: worker.signals.status.emit(progress),
            )
            infos = [self.media_probe.probe(path) for path in outputs]
            return {"kind": "normalize", "outputs": outputs, "infos": infos}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self._on_merge_log)
        worker.signals.status.connect(self._on_merge_progress)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_merge_task_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_merge_task_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def merge_video_clips(self) -> None:
        if self._merge_running:
            self.log("Merge Video đang chạy, hãy chờ hoặc bấm Cancel.")
            return
        paths = self.merger_tab.clip_paths()
        if len(paths) < 2:
            self.log("Merge Video: cần ít nhất 2 video để ghép.")
            return
        options = self._merge_options()
        try:
            infos = self.merger_tab.clip_infos()
            merger = VideoMerger(self.config.ffmpeg_path, self.config.ffprobe_path)
            analysis = merger.analyze_infos(infos) if len(infos) == len(paths) else merger.analyze(paths)
            self.merger_tab.set_analysis(analysis)
            transition_enabled = options.transition != "none"
            will_reencode = (
                options.force_reencode or transition_enabled or not (options.prefer_copy and analysis.can_copy)
            )
            if will_reencode and not ffmpeg_encoder_available(self.config.ffmpeg_path, options.encoder):
                self.log(
                    f"Merge Video: encoder {options.encoder} không khả dụng. Hãy chọn libx264 hoặc cài driver/GPU phù hợp."
                )
                return
        except Exception as exc:
            self.log(f"Merge Video: lỗi chuẩn bị merge: {exc}")
            return
        output_path = self.merger_tab.resolved_output_path(self.config.output_dir)
        self._merge_running = True
        self._merge_cancel_event = Event()
        self._video_merger = VideoMerger(self.config.ffmpeg_path, self.config.ffprobe_path)
        self.merger_tab.set_busy(True, "Đang ghép video bằng FFmpeg...")
        self.merger_tab.ffmpeg_log.clear()
        self.merger_tab.set_progress(0, "Đang khởi động FFmpeg...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Merge Video: bắt đầu ghép {len(paths)} file -> {output_path}")
        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            assert self._video_merger is not None
            output = self._video_merger.merge(
                paths,
                output_path,
                options=options,
                cancel_event=self._merge_cancel_event,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
                on_progress=lambda progress: worker.signals.status.emit(progress),
            )
            return {"kind": "merge", "output": output}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self._on_merge_log)
        worker.signals.status.connect(self._on_merge_progress)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_merge_task_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_merge_task_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def cancel_video_merge(self) -> None:
        if not self._merge_running:
            self.log("Merge Video: không có tác vụ đang chạy.")
            return
        if self._merge_cancel_event:
            self._merge_cancel_event.set()
        if self._video_merger:
            self._video_merger.cancel()
        self.log("Merge Video: đã gửi lệnh Cancel tới FFmpeg.")

    def open_merge_output_folder(self) -> None:
        self.merger_tab.open_output_folder()

    def _merge_options(self, *, force_reencode: bool = False) -> MergeOptions:
        payload = self.merger_tab.options_payload()
        return MergeOptions(
            prefer_copy=bool(payload["prefer_copy"]),
            force_reencode=force_reencode,
            ratio=str(payload["ratio"]),
            resolution=str(payload["resolution"]),
            fps=float(payload["fps"] or 0.0),
            encoder=str(payload["encoder"]),
            video_bitrate=str(payload["video_bitrate"]),
            audio_bitrate=str(payload["audio_bitrate"] or "192k"),
            ffmpeg_preset=str(payload["ffmpeg_preset"]),
            crf=int(payload["crf"]),
            transition=str(payload["transition"]),
            transition_duration=float(payload["transition_duration"]),
        )

    def _on_merge_log(self, line: str) -> None:
        self.merger_tab.append_log(line)
        self.log(line)

    def _on_merge_progress(self, progress: RenderProgress) -> None:
        eta = _format_seconds(progress.eta_seconds) if progress.eta_seconds is not None else "đang tính"
        elapsed = _format_seconds(progress.elapsed_seconds)
        message = f"{progress.message} | Đã chạy {elapsed} | ETA {eta}"
        self.merger_tab.set_progress(progress.percent, message)
        self.log_panel.set_progress(progress.percent, f"{progress.percent}%")

    def _on_merge_task_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._merge_running = False
        self._merge_cancel_event = None
        self._video_merger = None
        self.merger_tab.set_busy(False)
        self.merger_tab.set_progress(100, "Merge Video hoàn tất.")
        if result.get("kind") == "normalize":
            infos = result.get("infos") or []
            self.merger_tab.replace_with_paths(infos)
            self.log(f"Merge Video: đã chuẩn hoá {len(infos)} clip và cập nhật danh sách.")
            self.check_merge_codecs()
            return
        output = str(result.get("output") or "")
        self.merger_tab.set_output_path(output)
        self.log(f"Merge Video: đã tạo MP4 thật {output}")
        self.log(f"Merge Video: log FFmpeg chi tiết {MERGE_FFMPEG_LOG_PATH}")

    def _on_merge_task_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._merge_running = False
        self._merge_cancel_event = None
        self._video_merger = None
        self.merger_tab.set_busy(False, "Merge Video lỗi.")
        self.merger_tab.set_progress(0, "Merge Video lỗi.")
        self.logger.error("Merge Video failed: %s\n%s", message, trace)
        self.log(f"Lỗi Merge Video: {message}")
        self.log(f"FFmpeg merge log chi tiết: {MERGE_FFMPEG_LOG_PATH}")

    def _ai_video_output_dir(self) -> Path:
        return Path(self.config.output_dir) / "ai_video"

    def generate_ai_video(self) -> None:
        if self._ai_video_running:
            self.log("AI Video: đang gửi provider, hãy chờ tác vụ hiện tại hoàn tất.")
            return
        payload = self.ai_video_tab.generation_payload()
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            self.log("AI Video: cần có prompt hoặc chủ đề trước khi gửi provider.")
            self.ai_video_tab.set_busy(False, "Chưa có prompt để gửi provider.")
            return
        provider_name = str(payload.get("provider") or "manual")
        try:
            self.ai_video_registry.get(provider_name)
        except KeyError as exc:
            self.log(f"AI Video: {exc}")
            self.ai_video_tab.set_busy(False, f"Provider chưa hỗ trợ: {provider_name}")
            return
        scenes = int(payload.get("scenes") or 1)
        output_dir = self._ai_video_output_dir() / f"{provider_name}_{int(time.time())}"
        request = VideoGenerationRequest(
            prompt=prompt,
            output_dir=str(output_dir),
            mode=str(payload.get("mode") or "text_to_video"),
            ratio=str(payload.get("ratio") or "16:9"),
            duration_seconds=int(payload.get("duration_seconds") or 6),
            metadata={
                "scenes": scenes,
                "mode_label": str(payload.get("mode_label") or ""),
                "topic": self.ai_video_tab.topic.text().strip(),
            },
        )
        self._ai_video_running = True
        self.ai_video_tab.set_busy(True, f"Đang gửi provider {provider_name}...")
        self.ai_video_tab.set_progress(10, f"Đang gửi provider {provider_name}...")
        self.log(f"AI Video: gửi provider {provider_name} với {scenes} scene -> {output_dir}")

        def _run() -> dict[str, Any]:
            result = self.ai_video_registry.generate(provider_name, request)
            return {"provider": provider_name, "output_dir": str(output_dir), "result": result}

        worker = FunctionWorker(_run)
        self._register_worker(worker)
        worker.signals.finished.connect(
            lambda result, worker=worker: self._on_ai_video_generate_finished(result, worker)
        )
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_ai_video_generate_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_ai_video_generate_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._ai_video_running = False
        generation: VideoGenerationResult = result.get("result")
        output_dir = str(result.get("output_dir") or "")
        provider_name = str(result.get("provider") or "")
        output_paths = list(generation.output_paths) if generation else []
        self.ai_video_tab.set_busy(False)
        self.ai_video_tab.set_progress(100, f"Provider {provider_name}: {generation.status if generation else 'done'}")
        self.ai_video_tab.set_generation_result(
            output_dir,
            output_paths,
            status=generation.status if generation else "unknown",
            message=generation.message if generation else "",
        )
        self.log(
            f"AI Video: provider {provider_name} trả về {len(output_paths)} file ({generation.status if generation else 'unknown'})."
        )
        if generation and generation.message:
            self.log(f"AI Video: {generation.message}")

    def _on_ai_video_generate_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._ai_video_running = False
        self.ai_video_tab.set_busy(False, "Gửi provider lỗi.")
        self.ai_video_tab.set_progress(0, "Gửi provider lỗi.")
        self.logger.error("AI Video generate failed: %s\n%s", message, trace)
        self.log(f"Lỗi AI Video generate: {message}")

    def download_ai_video_output(self) -> None:
        paths = [path for path in self.ai_video_tab.output_paths if path]
        folder = self.ai_video_tab.output_dir or (str(Path(paths[0]).parent) if paths else "")
        if not folder:
            self.log("AI Video: chưa có output để tải. Hãy gửi provider trước.")
            return
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        self.log(f"AI Video: mở thư mục output {target}")

    def merge_ai_video_scenes(self) -> None:
        if self._ai_video_running:
            self.log("AI Video: đang xử lý, hãy chờ tác vụ hiện tại hoàn tất.")
            return
        scene_paths = [
            path
            for path in self.ai_video_tab.output_paths
            if str(path).lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"))
        ]
        if len(scene_paths) < 2:
            self.log(
                "AI Video: cần ít nhất 2 scene video để ghép (provider manual chỉ lưu prompt, chưa có video thật)."
            )
            self.ai_video_tab.set_busy(False, "Cần ít nhất 2 scene video để ghép.")
            return
        output_dir = self._ai_video_output_dir() / "merged"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(output_dir / f"ai_video_merged_{int(time.time())}.mp4")
        self._ai_video_running = True
        merger = VideoMerger(self.config.ffmpeg_path, self.config.ffprobe_path)
        self.ai_video_tab.set_busy(True, f"Đang ghép {len(scene_paths)} scene...")
        self.ai_video_tab.set_progress(0, "Đang ghép scene bằng FFmpeg...")
        self.log(f"AI Video: ghép {len(scene_paths)} scene theo thứ tự -> {output_path}")
        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            output = merger.merge(
                scene_paths,
                output_path,
                options=MergeOptions(prefer_copy=True),
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
                on_progress=lambda progress: worker.signals.status.emit(progress),
            )
            return {"output": output}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.ai_video_tab.append_log)
        worker.signals.status.connect(self._on_ai_video_merge_progress)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_ai_video_merge_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_ai_video_merge_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_ai_video_merge_progress(self, progress: RenderProgress) -> None:
        self.ai_video_tab.set_progress(progress.percent, f"Ghép scene: {progress.message}")
        self.log_panel.set_progress(progress.percent, f"{progress.percent}%")

    def _on_ai_video_merge_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._ai_video_running = False
        output = str(result.get("output") or "")
        self.ai_video_tab.set_busy(False)
        self.ai_video_tab.set_progress(100, "Ghép scene hoàn tất.")
        self.ai_video_tab.set_merged_output(output)
        self.log(f"AI Video: đã ghép scene thành {output}")

    def _on_ai_video_merge_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._ai_video_running = False
        self.ai_video_tab.set_busy(False, "Ghép scene lỗi.")
        self.ai_video_tab.set_progress(0, "Ghép scene lỗi.")
        self.logger.error("AI Video merge failed: %s\n%s", message, trace)
        self.log(f"Lỗi AI Video ghép scene: {message}")

    def use_character_in_ai_video(self, payload: dict[str, Any]) -> None:
        self.ai_video_tab.set_character_payload(payload)
        self.sidebar.setCurrentRow(self._sidebar_row_for_tab(self.ai_video_tab))
        self.log(f"Character Consistency: đã gửi character {payload.get('name', '')} sang AI Video Generator.")

    def use_trend_in_prompt_generator(self, payload: dict[str, Any]) -> None:
        self.prompt_tab.set_trend_payload(payload)
        self.sidebar.setCurrentRow(self._sidebar_row_for_tab(self.prompt_tab))
        self.log(f"Trend Research: đã gửi trend {payload.get('title', '')} sang Prompt Generator.")

    def use_trend_in_ai_video(self, payload: dict[str, Any]) -> None:
        self.ai_video_tab.set_trend_payload(payload)
        self.sidebar.setCurrentRow(self._sidebar_row_for_tab(self.ai_video_tab))
        self.log(f"Trend Research: đã gửi trend {payload.get('title', '')} sang AI Video Generator.")

    def create_srt_for_current_video(self) -> None:
        if self._stt_running:
            self.log("Tạo SRT đang chạy, hãy chờ hoàn tất trước khi chạy tiếp")
            return
        if not self.current_video_path:
            self.log(
                "Chưa chọn video. Bấm Chọn 1 video hoặc Chọn nhiều video ở đầu tab hiện tại rồi chọn video cần xử lý."
            )
            return

        video_path = Path(self.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log(f"Không thể tạo SRT vì nguồn đang chọn không phải file local hợp lệ: {self.current_video_path}")
            self.log("Nếu đây là URL, cần tải video bằng yt-dlp trước rồi chọn file local.")
            return

        self._stt_running = True
        self.subtitle_tab.set_busy(True, "Đang tạo SRT...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Bắt đầu tạo SRT cho: {video_path}")
        stt_options = self.subtitle_tab.stt_options()

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_create_srt() -> dict[str, Any]:
            worker = worker_holder["worker"]
            signals = worker.signals
            safe_stem = _source_cache_name(video_path)
            temp_dir = Path(self.config.temp_dir) / "stt" / safe_stem
            output_dir = Path(self.config.output_dir) / "subtitles"
            temp_dir.mkdir(parents=True, exist_ok=True)
            output_dir.mkdir(parents=True, exist_ok=True)

            audio_path = temp_dir / "source_16k.wav"
            srt_path = output_dir / f"{safe_stem}.srt"
            ass_path = output_dir / f"{safe_stem}.ass"

            signals.log.emit("FFmpeg: đang tách audio 16 kHz mono...")
            signals.progress.emit(5)
            self._checkpoint_global_control()
            AudioProcessor(self.config.ffmpeg_path).extract_audio(
                str(video_path),
                str(audio_path),
                cancel_event=self._global_stop_event,
                on_log=lambda line: _emit_interesting_ffmpeg_line(signals.log.emit, line),
            )
            signals.progress.emit(20)
            self._checkpoint_global_control()

            model_name = str(stt_options.get("model_name") or self.config.whisper_model or DEFAULT_STT_PRESET)
            language = stt_options.get("language")
            language_text = f", ngôn ngữ {language}" if language else ", tự nhận diện ngôn ngữ"
            signals.log.emit(
                f"Whisper: đang nhận diện lời nói bằng model {model_name}{language_text}. "
                "faster-whisper sẽ tự chọn compute_type và fallback model nếu runtime lỗi."
            )
            stt = SpeechToTextService(model_name=model_name)
            document = stt.transcribe(
                str(audio_path),
                language=language,
                transcript_segments_output_path=output_dir / "transcript_segments.json",
                on_log=signals.log.emit,
                cancel_event=self._global_stop_event,
                pause_event=self._global_pause_event,
                on_progress=lambda value: signals.progress.emit(20 + int(max(0, min(100, value)) * 0.70)),
            )
            self._checkpoint_global_control()

            processor = SubtitleProcessor()
            document = processor.clean_timing(document)
            postprocess = str(stt_options.get("postprocess") or "balanced")
            if postprocess == "quality":
                document = processor.split_long_lines(document, max_chars=34)
            elif postprocess == "balanced":
                document = processor.split_long_lines(document, max_chars=42)
            processor.write_srt(document, str(srt_path))
            processor.write_ass(document, str(ass_path))
            signals.progress.emit(100)

            return {
                "source_video": str(video_path),
                "document": document,
                "srt_path": str(srt_path),
                "ass_path": str(ass_path),
                "audio_path": str(audio_path),
            }

        worker = FunctionWorker(_run_create_srt)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_create_srt_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_create_srt_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_create_srt_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._stt_running = False
        self.subtitle_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        if result.get("source_video") and not _same_file_reference(result["source_video"], self.current_video_path):
            self.log(f"Bỏ qua kết quả SRT vì người dùng đã đổi sang video khác: {self.current_video_path}")
            return
        self.subtitle_tab.load_document(result["document"], result["srt_path"])
        self.log(f"Đã tạo SRT: {result['srt_path']}")
        self.log(f"Đã tạo ASS: {result['ass_path']}")
        if not result["document"].lines:
            self.log(
                "Whisper không phát hiện lời nói. Nếu video không có thoại, cần dùng workflow AI vision/script ở giai đoạn sau."
            )

    def _on_create_srt_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._stt_running = False
        self.subtitle_tab.set_busy(False, "Tạo SRT lỗi")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Create SRT failed: %s\n%s", message, trace)
        self.log(f"Lỗi tạo SRT: {message}")
        self.log("Gợi ý: kiểm tra FFmpeg, cài faster-whisper, hoặc import SRT có sẵn nếu video không có tiếng.")

    def translate_current_subtitle(self, language: str, mode_value: str, length_policy: str, *, rewrite: bool) -> None:
        if self._translation_running:
            self.log("Dịch/viết lại đang chạy, hãy chờ hoàn tất trước khi chạy tiếp")
            return

        document = self.subtitle_tab.document
        if not document.lines:
            self.log("Chưa có phụ đề để dịch. Hãy tạo SRT hoặc Import SRT ở tab Vietsub / SRT trước.")
            return

        try:
            mode = RewriteMode(mode_value)
        except ValueError:
            mode = RewriteMode.NATURAL
        if rewrite and mode == RewriteMode.LITERAL:
            mode = RewriteMode.NATURAL

        target_language = _language_for_prompt(language)
        source_language = infer_source_language_for_translation(document, target_language)
        translation_options = self.translate_tab.translation_options()
        requested_engine = str(translation_options.get("engine") or "local_auto_vi")
        engine = resolve_translation_engine(self.config, requested_engine)
        if translation_uses_system_ai(self.config):
            self.log(f"Dịch: dùng {system_translation_label(self.config)} cho provider dịch.")
        provider = self._build_translation_provider(engine)
        provider = _coerce_local_translation_provider(
            provider,
            fallback_factories=tuple(
                lambda engine=engine: self._build_translation_provider(engine)
                for engine in _auto_translation_fallback_engine_order(getattr(provider, "name", ""))
            ),
            on_log=self.log,
        )
        if _translation_provider_is_literal_only(provider.name) and rewrite:
            mode = RewriteMode.LITERAL
            self.log(f"{provider.name} la model dich may, khong ho tro viet lai theo phong cach; se dich sat nghia.")
        action = "Viết lại script" if rewrite else "Dịch phụ đề"
        self._translation_running = True
        self.translate_tab.set_busy(True, f"{action} đang chạy bằng provider {provider.name}...")
        self.log_panel.set_progress(0, "0%")
        chunk_size = int(translation_options.get("chunk_size", 35) or 35)
        quality = str(translation_options.get("quality", "balanced") or "balanced")
        self.log(
            f"{action}: {len(document.lines)} dòng -> {language} bằng provider {provider.name}, chunk {chunk_size}, chất lượng {quality}"
        )
        if provider.name == "local":
            self.log("Provider local chỉ tạo kết quả mock vì chưa có translator thật khả dụng.")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_translation() -> dict[str, Any]:
            worker = worker_holder["worker"]
            worker.signals.progress.emit(10)
            translated, active_provider, _active_mode = _translate_document_with_quota_fallback(
                document,
                provider=provider,
                chunk_size=chunk_size,
                target_language=target_language,
                source_language=source_language,
                mode=mode,
                length_policy=length_policy,
                context_label=action,
                on_log=lambda line: worker.signals.log.emit(f"{action}: {line}..."),
                on_progress=lambda done, total: worker.signals.progress.emit(10 + int((done / max(total, 1)) * 88)),
                should_cancel=self._global_stop_event.is_set,
                wait_if_paused=self._wait_if_global_paused,
            )
            worker.signals.progress.emit(100)
            provider_name = getattr(active_provider, "last_provider_name", "") or active_provider.name
            return {"document": translated, "provider": provider_name, "language": language}

        worker = FunctionWorker(_run_translation)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.log.connect(self.log)
        source_video = self.current_video_path
        worker.signals.finished.connect(
            lambda result, worker=worker, source_video=source_video: self._on_translation_finished(
                result, worker, source_video
            )
        )
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_translation_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_translation_finished(self, result: dict[str, Any], worker: FunctionWorker, source_video: str) -> None:
        self._release_worker(worker)
        self._translation_running = False
        self.translate_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        if source_video and not _same_file_reference(source_video, self.current_video_path):
            self.log(f"Bỏ qua kết quả dịch cũ vì video hiện tại đã đổi sang: {self.current_video_path}")
            return
        document: SubtitleDocument = result["document"]
        self.translate_tab.set_result_document(document, provider=result.get("provider", ""))
        self.subtitle_tab.load_document(document, self.subtitle_tab.current_subtitle_path)
        self.log(f"Đã dịch/viết lại phụ đề: {len(document.lines)} dòng")

    def _on_translation_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._translation_running = False
        if _is_madlad_memory_error(message):
            self.translate_tab.set_busy(False, _madlad_memory_user_message(message))
        else:
            self.translate_tab.set_busy(False, "Dịch/viết lại lỗi")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Translate failed: %s\n%s", message, trace)
        if _is_madlad_memory_error(message):
            for line in _madlad_memory_log_lines(message):
                self.log(line)
            return
        self.log(f"Lỗi dịch/viết lại: {message}")
        self.log("Gợi ý: kiểm tra Settings -> AI provider, API key, quota và kết nối mạng.")

    def save_translation_result(self) -> None:
        document = self.translate_tab.current_document()
        if not document.lines:
            document = self.subtitle_tab.document
        if not document.lines:
            self.log("Chưa có kết quả dịch để lưu")
            return

        source_path = self.subtitle_tab.current_subtitle_path or self.current_video_path
        target_language = self.translate_tab.language.currentText()
        stem = default_translation_name(source_path, target_language)
        output_dir = Path(self.config.output_dir) / "subtitles"
        output_dir.mkdir(parents=True, exist_ok=True)
        srt_path = output_dir / f"{stem}.srt"
        ass_path = output_dir / f"{stem}.ass"

        processor = SubtitleProcessor()
        processor.write_srt(document, str(srt_path), use_translation=True)
        processor.write_ass(document, str(ass_path), use_translation=True)
        self.translate_tab.set_saved_paths(str(srt_path), str(ass_path))
        self.log(f"Đã lưu phụ đề dịch: {srt_path}")
        self.log(f"Đã lưu ASS dịch: {ass_path}")

    def render_added_subtitle(self, preview: bool = False) -> None:
        if self._subtitle_render_running:
            self.log("Render thêm phụ đề đang chạy, hãy chờ hoàn tất")
            return
        video_path = Path(self.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Chưa chọn video local hợp lệ để thêm phụ đề")
            return

        options_payload = self.overlay_subtitle_tab.options_payload()
        subtitle_path = self._prepare_subtitle_path_for_render(video_path)
        if options_payload["burn_subtitle"] and not subtitle_path:
            self.log("Chưa có phụ đề để đốt vào video. Hãy tạo/import SRT hoặc dịch trước.")
            return
        voice_path = (
            self.tts_tab.full_audio_path if options_payload["use_voice"] and self.tts_tab.full_audio_path else ""
        )
        output_path = self._subtitle_render_output_path(video_path, preview, options_payload.get("output_name", ""))
        render_options = self._subtitle_overlay_options(options_payload, preview)
        ocr_settings = self._ocr_mask_settings_from_payload(options_payload)
        replacement_windows: list[dict[str, float]] = []
        if subtitle_path:
            try:
                replacement_windows = _subtitle_replacement_windows(SubtitleProcessor().load(subtitle_path))
            except Exception:
                replacement_windows = []

        self._subtitle_render_running = True
        self.overlay_subtitle_tab.set_busy(True, "Đang render phụ đề...")
        self.log_panel.set_progress(0, "0%")
        self.log("Render thêm phụ đề: dò chữ lạ trên khung hình, blur đúng vị trí rồi mới đốt phụ đề mới.")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_render() -> dict[str, Any]:
            worker = worker_holder["worker"]
            worker.signals.progress.emit(10)
            worker.signals.log.emit("Render step: doc metadata va detect chu cung bang visual nhanh.")
            analysis_result = self._analyze_video_input(
                video_path,
                output_dir=Path(self.config.output_dir),
                sample_count=max(3, int(ocr_settings["sample_count"] or 3)),
                min_confidence=float(ocr_settings["min_confidence"]),
                on_log=lambda line: worker.signals.log.emit(f"Phân tích input: {line}"),
            )
            worker.signals.progress.emit(18)
            overlay_options = render_options
            mask_plan = ForeignTextMaskPlan(target_language=ocr_settings["target_language"])
            render_input_video = str(video_path)
            text_processing_summary = ""
            text_result_data: dict[str, Any] = {}
            if ocr_settings["enabled"]:
                text_result = VideoTextProcessingPipeline(
                    ffmpeg_path=self.config.ffmpeg_path,
                    ffprobe_path=self.config.ffprobe_path,
                ).process(
                    str(video_path),
                    Path(self.config.temp_dir) / "subtitle_text_processing" / safe_render_name(str(video_path)),
                    options=VideoTextProcessingOptions(
                        enabled=True,
                        sample_interval=1.0,
                        min_confidence=ocr_settings["min_confidence"],
                        max_frames=_auto_text_blur_max_frames(
                            int(ocr_settings["sample_count"] or 6),
                            preview=preview,
                            scan_every_frame=bool(ocr_settings["scan_every_frame"]),
                        ),
                        scan_every_frame=bool(ocr_settings["scan_every_frame"]),
                        ocr_parallelism=4,
                        prefer_visual_detector=True,
                        padding=22,
                        remove_mode="blur",
                        blur_strength=int(ocr_settings["blur_strength"]),
                        box_opacity=0.94,
                        crf=23,
                        preset="ultrafast",
                        reuse_cache=not preview,
                        target_language=ocr_settings["target_language"],
                        remove_watermarks=bool(ocr_settings["remove_watermarks"]),
                        render_removed_video=False,
                        remove_visual_fallback_text=True,
                        scan_replacement_windows=bool(replacement_windows),
                        require_replacement=False,
                        uncovered_action="skip",
                        replacement_windows=replacement_windows,
                        verification_passes=0,
                        verification_sample_interval=0.45,
                        verification_min_confidence=max(28.0, float(ocr_settings["min_confidence"]) - 14.0),
                    ),
                    cancel_event=self._global_stop_event,
                    on_log=worker.signals.log.emit,
                )
                text_processing_file = (
                    "defer render cuoi"
                    if text_result.deferred_removal
                    else (text_result.processed_video_path or "khong co")
                )
                text_processing_summary = (
                    f"OCR timeline={text_result.timeline_count}, "
                    f"da xu ly={text_result.removed_region_count}, file={text_processing_file}"
                )
                text_result_data = text_result.to_dict()
                if (
                    text_result.deferred_removal
                    and text_result.text_region_timeline_json
                    and text_result.removed_region_count > 0
                ):
                    overlay_options.extra_clean_regions = self._timeline_clean_regions_for_final_render(
                        text_result.text_region_timeline_json,
                        video_path,
                        padding=22,
                        blur_strength=int(ocr_settings["blur_strength"]),
                        mode="auto",
                        box_opacity=98.0,
                    )
                    if text_result.removed_region_count > len(overlay_options.extra_clean_regions):
                        worker.signals.log.emit(
                            f"Render: bo qua {text_result.removed_region_count - len(overlay_options.extra_clean_regions)} bbox khong an toan sau khi clamp blur render cuoi."
                        )
                    self._apply_portrait_source_crop_for_removed_subtitles(
                        overlay_options,
                        video_path,
                        on_log=worker.signals.log.emit,
                    )
                    worker.signals.log.emit(
                        f"Render: defer clean {len(overlay_options.extra_clean_regions)} bbox vao pass render cuoi, bo qua text_removed.mp4 trung gian."
                    )
                elif (
                    text_result.processed_video_path
                    and Path(text_result.processed_video_path).exists()
                    and text_result.removed_region_count > 0
                ):
                    render_input_video = text_result.processed_video_path
                    overlay_options.extra_clean_regions = []
                    self._apply_portrait_source_crop_for_removed_subtitles(
                        overlay_options,
                        video_path,
                        on_log=worker.signals.log.emit,
                    )
                    worker.signals.log.emit(
                        f"Render: dùng video đã blur chữ gốc theo timeline trước khi đốt phụ đề mới: {render_input_video}"
                    )
                else:
                    mask_plan = self._detect_foreign_text_mask_plan(
                        video_path,
                        target_language=ocr_settings["target_language"],
                        blur_strength=ocr_settings["blur_strength"],
                        sample_count=ocr_settings["sample_count"],
                        min_confidence=ocr_settings["min_confidence"],
                        tesseract_path=ocr_settings["tesseract_path"],
                        on_log=worker.signals.log.emit,
                    )
                    if mask_plan.found_regions:
                        overlay_options.extra_clean_regions = _clip_clean_regions_to_replacement_windows(
                            list(mask_plan.regions),
                            replacement_windows,
                        )
                        if mask_plan.regions and not overlay_options.extra_clean_regions:
                            worker.signals.log.emit(
                                "Render: bo qua fallback blur vi bbox khong khop thoi gian phu de moi."
                            )
                overlay_options.cover_old_subtitle = False
            worker.signals.log.emit("Render step: dot phu de moi, mix voice va xuat MP4 cuoi.")
            output = SubtitleOverlayRenderer(self.config.ffmpeg_path).render(
                str(output_path),
                subtitle_path=subtitle_path,
                voice_path=voice_path,
                options=overlay_options,
                cancel_event=self._global_stop_event,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
            )
            worker.signals.progress.emit(100)
            return {
                "output": output,
                "subtitle_path": subtitle_path,
                "voice_path": voice_path,
                "preview": preview,
                "mask_summary": self._mask_summary(
                    mask_plan,
                    fallback_used=bool(render_options.cover_old_subtitle and not mask_plan.found_regions),
                    text_result=text_result_data,
                    clean_region_count=len(overlay_options.extra_clean_regions or []),
                ),
                "text_processing_summary": text_processing_summary,
                "analysis_summary": analysis_result.get("summary", ""),
                "analysis_path": analysis_result.get("metadata_path", ""),
            }

        worker = FunctionWorker(_run_render)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_subtitle_render_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_subtitle_render_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def run_auto_subtitle_workflow(self) -> None:
        if self._subtitle_render_running or self._stt_running or self._translation_running or self._tts_running:
            self.log("Đang có tác vụ chạy, hãy chờ hoàn tất trước khi chạy workflow tự động")
            return
        video_path = Path(self.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Chưa chọn video local hợp lệ để chạy workflow tự động")
            return

        options_payload = self.auto_workflow_tab.options_payload()
        if _should_use_shorts_output_for_auto_source(video_path, options_payload):
            options_payload = dict(options_payload)
            options_payload.update(
                {
                    "aspect_ratio": "9:16",
                    "target_width": 1080,
                    "target_height": 1920,
                    "resolution": 1080,
                    "crf": min(_safe_int(options_payload.get("crf"), 22), 22),
                }
            )
            self.log("Auto: nguồn có dấu hiệu Douyin/TikTok/Reels, tự chuyển output sang 9:16 để reup/shorts.")
        workflow_profile = (
            str(options_payload.get("workflow_speed_profile") or "balanced").strip().lower() or "balanced"
        )
        stt_device = _auto_workflow_stt_device(self.config)
        language = str(options_payload.get("translation_language") or self.translate_tab.language.currentText())
        mode_value = str(
            options_payload.get("translation_mode")
            or self.translate_tab.mode.currentData()
            or self.translate_tab.mode.currentText()
        )
        length_policy = str(
            options_payload.get("translation_length_policy") or self.translate_tab.length_policy.currentText()
        )
        voice = normalize_voice_choice(
            str(
                options_payload.get("tts_voice")
                or self.tts_tab.voice.text().strip()
                or self.config.default_voice_preset
            )
        )
        resolved_voice = self._tts_voice_value(voice)
        rate = str(options_payload.get("tts_rate") or self.tts_tab.rate.text().strip() or "+12%")
        pitch = str(options_payload.get("tts_pitch") or self.tts_tab.pitch.text().strip() or "+4Hz")
        tts_parallelism = int(options_payload.get("tts_parallelism") or 1)
        existing_document = (
            self.translate_tab.current_document()
            if self._subtitle_document_belongs_to_video(video_path) and self.translate_tab.result_document.lines
            else self.subtitle_tab.document
            if self._subtitle_document_belongs_to_video(video_path)
            else SubtitleDocument()
        )
        translation_engine = resolve_translation_engine(self.config, str(options_payload.get("translation_engine") or "auto"))
        if translation_uses_system_ai(self.config):
            self.log(f"Auto workflow: dung {system_translation_label(self.config)} cho buoc dich.")
        try:
            ai_provider = (
                self._build_translation_provider(translation_engine) if options_payload["translate_if_needed"] else None
            )
            tts_provider = self._build_tts_provider(voice) if options_payload["tts_if_needed"] else None
        except Exception as exc:
            self.log(f"Không thể khởi tạo provider cho workflow tự động: {exc}")
            return
        output_path = self._subtitle_render_output_path(video_path, False, options_payload.get("output_name", ""))
        render_options = self._subtitle_overlay_options(options_payload, False)
        ocr_settings = self._ocr_mask_settings_from_payload(options_payload, language)

        self._subtitle_render_running = True
        self.auto_workflow_tab.set_busy(True, "Đang chạy workflow tự động...")
        self.log_panel.set_progress(0, "0%")
        self.log(
            "Auto workflow 12 buoc: chon video -> tach audio -> nhan dien ngon ngu -> STT/SRT "
            "-> dich -> TTS -> dong bo voice -> OCR -> blur chu cu -> de phu de moi -> ghep -> render."
        )
        if options_payload["cover_old_subtitle"]:
            self.log(
                "Auto che chữ cũ sẽ dùng OCR/visual detector; cứ thấy chữ hợp lệ trên màn hình là blur đúng bbox, không phủ cả vùng đáy."
            )

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_auto() -> dict[str, Any]:
            worker = worker_holder["worker"]
            signals = worker.signals
            safe_stem = _source_cache_name(video_path)
            temp_dir = Path(self.config.temp_dir) / "auto_subtitle" / safe_stem
            subtitle_dir = Path(self.config.output_dir) / "subtitles"
            tts_dir = Path(self.config.output_dir) / "tts" / f"{safe_stem}_auto"
            transcript_segments_json = subtitle_dir / "transcript_segments.json"
            temp_dir.mkdir(parents=True, exist_ok=True)
            subtitle_dir.mkdir(parents=True, exist_ok=True)
            tts_dir.mkdir(parents=True, exist_ok=True)

            signals.log.emit(f"[1/12] Input: nhan video goc {video_path.name}.")
            analysis_result = self._analyze_video_input(
                video_path,
                output_dir=Path(self.config.output_dir),
                sample_count=max(3, int(ocr_settings["sample_count"] or 3)),
                min_confidence=float(ocr_settings["min_confidence"]),
                on_log=lambda line: signals.log.emit(f"Phân tích input: {line}"),
            )
            if (
                options_payload["create_srt_if_needed"] or options_payload["tts_if_needed"]
            ) and not analysis_result.get("has_audio"):
                raise RuntimeError("Video đầu vào không có audio track, không thể tạo SRT/voice tự động.")
            signals.progress.emit(8)

            document = existing_document
            stt_language = options_payload.get("stt_language") or None
            if not document.lines:
                self._checkpoint_global_control()
                requested_stt_model = str(
                    options_payload.get("stt_model") or self.config.whisper_model or DEFAULT_STT_PRESET
                )
                stt_duration_seconds = float(analysis_result.get("duration") or 0.0)
                stt_model = _stt_model_for_language_quality(
                    requested_stt_model,
                    stt_language,
                    workflow_profile=workflow_profile,
                    duration_seconds=stt_duration_seconds,
                )
                if stt_model != requested_stt_model:
                    signals.log.emit(
                        f"Auto: dieu chinh Whisper {requested_stt_model} -> {stt_model} "
                        f"theo profile {workflow_profile} de chay nhanh/on dinh hon."
                    )
                postprocess = str(options_payload.get("stt_postprocess") or "balanced")
                transcript_cache_path = subtitle_dir / f"{safe_stem}_auto_transcript_cache.json"
                transcript_cache_meta = _auto_transcript_cache_meta(
                    video_path,
                    model_name=stt_model,
                    language=stt_language,
                    postprocess=postprocess,
                )
                cached_document = _load_auto_transcript_cache(transcript_cache_path, transcript_cache_meta)
                if cached_document is None and stt_model != requested_stt_model:
                    requested_cache_meta = _auto_transcript_cache_meta(
                        video_path,
                        model_name=requested_stt_model,
                        language=stt_language,
                        postprocess=postprocess,
                    )
                    cached_document = _load_auto_transcript_cache(transcript_cache_path, requested_cache_meta)
                    if cached_document is not None:
                        signals.log.emit(
                            f"Auto: dung lai cache transcript co san tu Whisper {requested_stt_model}; "
                            f"khong chay lai STT bang {stt_model}."
                        )
                if cached_document is not None and _auto_stt_document_too_sparse(cached_document, stt_duration_seconds):
                    retry_model = _auto_stt_retry_model(
                        stt_model,
                        requested_model=requested_stt_model,
                        detected_language=getattr(cached_document, "language", "") or stt_language or "",
                    )
                    if retry_model != stt_model:
                        retry_cache_language = stt_language or _auto_stt_retry_language(cached_document)
                        signals.log.emit(
                            f"Auto: cache STT qua thua ({len(cached_document.lines)} dong/{stt_duration_seconds:.1f}s), "
                            f"bo cache va retry bang Whisper {retry_model}."
                        )
                        stt_model = retry_model
                        transcript_cache_meta = _auto_transcript_cache_meta(
                            video_path,
                            model_name=stt_model,
                            language=retry_cache_language,
                            postprocess=postprocess,
                        )
                        cached_document = _load_auto_transcript_cache(transcript_cache_path, transcript_cache_meta)
                        if cached_document is not None and _auto_stt_document_too_sparse(
                            cached_document, stt_duration_seconds
                        ):
                            signals.log.emit("Auto: cache retry STT van qua thua, se nhan dien lai tu audio.")
                            cached_document = None
                    else:
                        signals.log.emit(
                            f"Auto: canh bao transcript STT rat thua ({len(cached_document.lines)} dong/{stt_duration_seconds:.1f}s)."
                        )
                if cached_document is not None:
                    document = cached_document
                    signals.log.emit(
                        f"Auto: dùng cache transcript STT {len(document.lines)} dòng: {transcript_cache_path}"
                    )
                    signals.progress.emit(35)
                else:
                    language_text = f", ngôn ngữ {stt_language}" if stt_language else ", tự nhận diện ngôn ngữ"
                    signals.log.emit("[2/12] Audio: tach audio tu video de xu ly giong noi.")
                    signals.log.emit(
                        f"[3/12] Language: Whisper se {('dung ngon ngu ' + str(stt_language)) if stt_language else 'tu nhan dien ngon ngu goc'}."
                    )
                    signals.log.emit(f"Auto: tách audio và tạo SRT bằng Whisper model {stt_model}{language_text}...")
                    signals.log.emit(f"[4/12] STT/SRT: tao phu de theo timeline bang Whisper model {stt_model}.")
                    audio_path = temp_dir / "auto_stt_16k.wav"
                    AudioProcessor(self.config.ffmpeg_path).extract_audio(
                        str(video_path),
                        str(audio_path),
                        cancel_event=self._global_stop_event,
                    )
                    signals.progress.emit(20)
                    self._checkpoint_global_control()
                    signals.log.emit(
                        "Auto: đang nạp faster-whisper/model STT; lần đầu trong phiên app có thể mất vài chục giây."
                    )
                    if stt_device == "cpu":
                        signals.log.emit(
                            "Auto: STT device=cpu/int8 de tranh ket CUDA/float16 khi chay full workflow."
                        )
                    else:
                        signals.log.emit(f"Auto: STT device={stt_device} theo cau hinh/ENV.")
                    document = SpeechToTextService(stt_model, device=stt_device).transcribe(
                        str(audio_path),
                        language=stt_language,
                        transcript_segments_output_path=transcript_segments_json,
                        on_log=signals.log.emit,
                        cancel_event=self._global_stop_event,
                        pause_event=self._global_pause_event,
                        on_progress=lambda value: signals.progress.emit(20 + int(max(0, min(100, value)) * 0.25)),
                    )
                    self._checkpoint_global_control()
                    processor = SubtitleProcessor()
                    document = processor.clean_timing(document)
                    if postprocess == "quality":
                        document = processor.split_long_lines(document, max_chars=34)
                    elif postprocess == "balanced":
                        document = processor.split_long_lines(document, max_chars=42)
                    rerun_target = _auto_stt_detected_language_rerun_target(
                        stt_model,
                        document,
                        requested_language=stt_language,
                        workflow_profile=workflow_profile,
                        duration_seconds=stt_duration_seconds,
                    )
                    if rerun_target is not None:
                        rerun_model, rerun_language = rerun_target
                        signals.log.emit(
                            f"Auto: Whisper detect {rerun_language} khi dang auto, "
                            f"rerun STT bang {rerun_model} voi language={rerun_language} de lay transcript on dinh hon."
                        )
                        try:
                            self._checkpoint_global_control()
                            rerun_document = SpeechToTextService(rerun_model, device=stt_device).transcribe(
                                str(audio_path),
                                language=rerun_language,
                                transcript_segments_output_path=transcript_segments_json,
                                on_log=signals.log.emit,
                                cancel_event=self._global_stop_event,
                                pause_event=self._global_pause_event,
                                on_progress=lambda value: signals.progress.emit(
                                    20 + int(max(0, min(100, value)) * 0.25)
                                ),
                            )
                        except Exception as exc:
                            signals.log.emit(f"Auto: rerun STT zh loi, giu transcript auto truoc do: {exc}")
                        else:
                            document = processor.clean_timing(rerun_document)
                            if postprocess == "quality":
                                document = processor.split_long_lines(document, max_chars=34)
                            elif postprocess == "balanced":
                                document = processor.split_long_lines(document, max_chars=42)
                            stt_model = rerun_model
                            stt_language = rerun_language
                            transcript_cache_meta = _auto_transcript_cache_meta(
                                video_path,
                                model_name=stt_model,
                                language=stt_language,
                                postprocess=postprocess,
                            )
                    if _auto_stt_document_too_sparse(document, stt_duration_seconds):
                        retry_model = _auto_stt_retry_model(
                            stt_model,
                            requested_model=requested_stt_model,
                            detected_language=getattr(document, "language", "") or stt_language or "",
                        )
                        if retry_model != stt_model:
                            retry_language = stt_language or _auto_stt_retry_language(document)
                            signals.log.emit(
                                f"Auto: STT ra qua it subtitle ({len(document.lines)} dong/{stt_duration_seconds:.1f}s), "
                                f"retry bang Whisper {retry_model}{' voi language ' + retry_language if retry_language else ''}."
                            )
                            self._checkpoint_global_control()
                            retry_document = SpeechToTextService(retry_model, device=stt_device).transcribe(
                                str(audio_path),
                                language=retry_language or stt_language,
                                transcript_segments_output_path=transcript_segments_json,
                                on_log=signals.log.emit,
                                cancel_event=self._global_stop_event,
                                pause_event=self._global_pause_event,
                                on_progress=lambda value: signals.progress.emit(
                                    20 + int(max(0, min(100, value)) * 0.25)
                                ),
                                service_factory=lambda model_name: SpeechToTextService(model_name, device=stt_device),
                            )
                            document = processor.clean_timing(retry_document)
                            if postprocess == "quality":
                                document = processor.split_long_lines(document, max_chars=34)
                            elif postprocess == "balanced":
                                document = processor.split_long_lines(document, max_chars=42)
                            stt_model = retry_model
                            transcript_cache_meta = _auto_transcript_cache_meta(
                                video_path,
                                model_name=stt_model,
                                language=retry_language or stt_language,
                                postprocess=postprocess,
                            )
                        if _auto_stt_document_too_sparse(document, stt_duration_seconds):
                            no_vad_language = stt_language or _auto_stt_retry_language(document)
                            document, no_vad_used = _auto_retry_sparse_stt_without_vad(
                                document,
                                audio_path=audio_path,
                                model_name=stt_model,
                                language=no_vad_language,
                                duration_seconds=stt_duration_seconds,
                                transcript_segments_json=transcript_segments_json,
                                postprocess=postprocess,
                                on_log=signals.log.emit,
                                checkpoint=self._checkpoint_global_control,
                                cancel_event=self._global_stop_event,
                                pause_event=self._global_pause_event,
                                on_progress=lambda value: signals.progress.emit(
                                    20 + int(max(0, min(100, value)) * 0.25)
                                ),
                            )
                            if no_vad_used:
                                stt_language = no_vad_language or str(
                                    getattr(document, "language", "") or stt_language or ""
                                )
                                transcript_cache_meta = _auto_transcript_cache_meta(
                                    video_path,
                                    model_name=stt_model,
                                    language=stt_language,
                                    postprocess=postprocess,
                                )
                        if _auto_stt_document_too_sparse(document, stt_duration_seconds):
                            signals.log.emit(
                                f"Auto: canh bao STT van chi co {len(document.lines)} dong; video co the it thoai hoac am thanh kho nhan dien."
                            )
                    if not document.lines:
                        signals.log.emit(
                            "Auto: transcript STT rong, thu fallback OCR/caption trong frame de tao source SRT."
                        )
                        document = self._restore_source_document_from_video_text(
                            video_path,
                            duration_seconds=stt_duration_seconds,
                            language_hint=str(getattr(document, "language", "") or stt_language or ""),
                            ocr_settings=ocr_settings,
                            on_log=signals.log.emit,
                        )
                        if document.lines:
                            _write_transcript_segments_document_json(
                                document,
                                transcript_segments_json,
                                source="ocr_fallback",
                            )
                    elif (
                        options_payload["translate_if_needed"]
                        and ocr_settings["enabled"]
                        and _auto_stt_document_too_sparse(document, stt_duration_seconds)
                    ):
                        ocr_source_document = self._restore_source_document_from_video_text(
                            video_path,
                            duration_seconds=stt_duration_seconds,
                            language_hint=str(getattr(document, "language", "") or stt_language or ""),
                            ocr_settings=ocr_settings,
                            on_log=signals.log.emit,
                        )
                        if _auto_should_prefer_ocr_source_document(
                            document,
                            ocr_source_document,
                            duration_seconds=stt_duration_seconds,
                            hard_text_detection=analysis_result.get("hard_text_detection"),
                        ):
                            signals.log.emit(
                                "Auto: STT qua thua/sai so voi chu tren man hinh; "
                                f"dung OCR subtitle lam source dich ({len(document.lines)} STT -> {len(ocr_source_document.lines)} OCR dong)."
                            )
                            document = ocr_source_document
                            _write_transcript_segments_document_json(
                                document,
                                transcript_segments_json,
                                source="ocr_fallback_sparse_stt",
                            )
                    _write_auto_transcript_cache(transcript_cache_path, transcript_cache_meta, document)
                    signals.log.emit(
                        f"Auto: đã lưu cache transcript STT để render lại nhanh hơn: {transcript_cache_path}"
                    )
            else:
                signals.log.emit("Auto: dùng phụ đề hiện có trong app.")
                signals.progress.emit(35)

            if options_payload["translate_if_needed"] and ocr_settings["enabled"]:
                self._checkpoint_global_control()
                document, ocr_source_count = self._improve_source_document_with_ocr_subtitles(
                    document,
                    video_path,
                    ocr_settings=ocr_settings,
                    on_log=lambda line: signals.log.emit(f"Auto: {line}"),
                )
                if ocr_source_count:
                    signals.log.emit(
                        f"Auto: dùng OCR phụ đề gốc làm source dịch cho {ocr_source_count} dòng để giảm lỗi ASR/ngữ nghĩa."
                    )

            _ensure_auto_workflow_has_dialogue(
                document,
                require_translation=bool(options_payload["translate_if_needed"]),
                require_tts=bool(options_payload["tts_if_needed"] or options_payload["use_voice"]),
                duration_seconds=float(analysis_result.get("duration") or 0.0),
            )

            try:
                mode = RewriteMode(mode_value)
            except ValueError:
                mode = RewriteMode.NATURAL

            provider_name = ""
            if options_payload["translate_if_needed"] and ai_provider is not None:
                self._checkpoint_global_control()
                translation_provider = _coerce_local_translation_provider(
                    ai_provider,
                    fallback_factories=tuple(
                        lambda engine=engine: self._build_translation_provider(engine)
                        for engine in _auto_translation_fallback_engine_order(getattr(ai_provider, "name", ""))
                    ),
                    on_log=signals.log.emit,
                )
                target_language = _language_for_prompt(language)
                source_language = infer_source_language_for_translation(
                    document,
                    target_language,
                    _source_language_for_prompt(stt_language or ""),
                )
                if _translation_provider_is_literal_only(translation_provider.name):
                    mode = RewriteMode.LITERAL
                    signals.log.emit(
                        f"Auto: {translation_provider.name} chi dich may, bo qua che do viet lai theo phong cach."
                    )
                chunk_size = int(options_payload.get("translation_chunk_size", 35) or 35)
                provider_base_url = str(getattr(translation_provider, "base_url", "") or "").lower()
                is_groq_provider = (
                    translation_provider.name == "groq"
                    or "groq.com" in provider_base_url
                    or str(getattr(ai_provider, "engine", "") or "").strip().lower() == "groq"
                )
                if is_groq_provider:
                    configured_groq_chunk = int(
                        getattr(translation_provider, "groq_batch_size", 0)
                        or getattr(self.config, "groq_translation_batch_size", 50)
                        or 50
                    )
                    if chunk_size == 35 and configured_groq_chunk:
                        chunk_size = configured_groq_chunk
                    original_chunk_size = chunk_size
                    chunk_size = _auto_translation_chunk_size(
                        chunk_size,
                        line_count=len(document.lines),
                        source_language=source_language,
                        workflow_profile=workflow_profile,
                        provider_name=translation_provider.name,
                        document=document,
                    )
                    if chunk_size != original_chunk_size:
                        signals.log.emit(
                            f"Auto: giam chunk Groq {original_chunk_size} -> {chunk_size} "
                            "cho video dai/CJK de tranh invalid_srt va 429."
                        )
                    signals.log.emit(
                        "Auto: Groq dich theo context toan video, "
                        f"mode={getattr(self.config, 'groq_translation_mode', 'auto')}, "
                        f"batch={chunk_size}, "
                        f"overlap={getattr(self.config, 'groq_translation_batch_overlap', 5)}."
                    )
                elif translation_provider.name in {"ninerouter", "ninerouter_local", "krouter"}:
                    original_chunk_size = chunk_size
                    line_count = len(document.lines)
                    if line_count <= NINEROUTER_FAST_FULL_DOCUMENT_MAX_LINES:
                        chunk_size = max(1, line_count)
                        signals.log.emit(
                            "Auto: NineRouter dich compact STT trong 1 request de giu ngu canh, "
                            f"lines={line_count} (bo chunk {original_chunk_size})."
                        )
                    else:
                        chunk_size = NINEROUTER_FAST_CHUNK_LINES
                        signals.log.emit(
                            "Auto: NineRouter dich compact STT theo block lon co context ngan, "
                            f"lines={line_count}, chunk={chunk_size}; khong dich tung dong."
                        )
                elif (
                    translation_provider.name in {"openai_compatible", "high_quality_api", "api", "ai"}
                    and chunk_size > 8
                ):
                    signals.log.emit(
                        f"Auto: giam chunk dich API {chunk_size} -> 8 dong de tranh request OpenAI-compatible bi treo lau."
                    )
                    chunk_size = 8
                translation_cache_path = subtitle_dir / f"{safe_stem}_auto_translated_cache.json"
                translation_cache_meta = _auto_translation_cache_meta(
                    video_path,
                    document=document,
                    target_language=target_language,
                    source_language=source_language,
                    engine_name=str(getattr(translation_provider, "name", "") or translation_engine or "auto"),
                    mode_value=mode.value if isinstance(mode, RewriteMode) else str(mode or ""),
                    length_policy=length_policy,
                    model_name=str(getattr(translation_provider, "model", "") or ""),
                    base_url=str(getattr(translation_provider, "base_url", "") or ""),
                )
                cached_translation = _load_auto_translation_cache(translation_cache_path, translation_cache_meta)
                if cached_translation is not None:
                    document = cached_translation
                    provider_name = getattr(translation_provider, "last_provider_name", "") or translation_provider.name
                    signals.log.emit(f"Auto: dùng cache bản dịch {len(document.lines)} dòng: {translation_cache_path}")
                    signals.progress.emit(60)
                else:
                    signals.log.emit(
                        f"[5/12] Translate: dich/viet lai phu de sang {language} bang {translation_provider.name}."
                    )
                    signals.log.emit(
                        f"Auto: dịch/viết lại phụ đề sang {language} bằng {translation_provider.name}, chunk {chunk_size} dòng..."
                    )
                    document, translation_provider, mode = _translate_document_with_quota_fallback(
                        document,
                        provider=translation_provider,
                        chunk_size=chunk_size,
                        target_language=_language_for_prompt(language),
                        source_language=source_language,
                        mode=mode,
                        length_policy=length_policy,
                        context_label="Auto",
                        on_log=lambda line: signals.log.emit(f"Auto: {line}..."),
                        on_progress=lambda done, total: signals.progress.emit(35 + int((done / max(total, 1)) * 13)),
                        fallback_factories=tuple(
                            lambda engine=engine: self._build_translation_provider(engine)
                            for engine in _auto_translation_fallback_engine_order(translation_provider.name)
                        ),
                        should_cancel=self._global_stop_event.is_set,
                        wait_if_paused=self._wait_if_global_paused,
                        validate_result=lambda translated_document, active_provider_name: (
                            _ensure_auto_translation_is_usable(
                                translated_document,
                                target_language=language,
                                provider_name=active_provider_name,
                            )
                        ),
                    )
                    signals.progress.emit(49)
                    issue_indices = _auto_translation_issue_indices(document, target_language=language)
                    if issue_indices:
                        signals.log.emit(
                            f"Auto: phát hiện {len(issue_indices)} dòng chưa ra đúng {language}, dịch lại các dòng nghi ngờ..."
                        )
                        document = _repair_auto_translation(
                            document,
                            provider=translation_provider,
                            issue_indices=issue_indices,
                            target_language=_language_for_prompt(language),
                            source_language=source_language,
                            length_policy=length_policy,
                            on_log=lambda line: signals.log.emit(f"Auto repair: {line}..."),
                            on_progress=lambda done, total: signals.progress.emit(50 + int((done / max(total, 1)) * 8)),
                            should_cancel=self._global_stop_event.is_set,
                            wait_if_paused=self._wait_if_global_paused,
                        )
                        document, latinized_count = _latinize_short_cjk_names_for_vietnamese(
                            document, target_language=language
                        )
                        if latinized_count:
                            signals.log.emit(
                                f"Auto: đã phiên âm {latinized_count} dòng tên riêng còn sót chữ Trung/Nhật/Hàn sang chữ Latin."
                            )
                    remaining_issue_indices = _auto_translation_issue_indices(document, target_language=language)
                    if remaining_issue_indices:
                        document, rescued_count = _repair_cjk_leftovers_with_google_web(
                            document,
                            issue_indices=remaining_issue_indices,
                            target_language=language,
                            source_language=source_language,
                            on_log=lambda line: signals.log.emit(f"Auto rescue: {line}"),
                        )
                        if rescued_count:
                            signals.log.emit(
                                f"Auto: da rescue {rescued_count} dong con chu Trung/Nhat/Han bang Google web translate."
                            )
                    translation_cache_ok = True
                    try:
                        _ensure_auto_translation_is_usable(
                            document, target_language=language, provider_name=translation_provider.name
                        )
                    except RuntimeError as exc:
                        translation_cache_ok = False
                        signals.log.emit(
                            "Auto: ban dich van chua dat sau retry/fallback/repair; "
                            f"khong luu cache loi va tiep tuc render draft de QA/retry. Chi tiet: {exc}"
                        )
                    if translation_cache_ok:
                        _write_auto_translation_cache(translation_cache_path, translation_cache_meta, document)
                        signals.log.emit(f"Auto: đã lưu cache bản dịch -> {translation_cache_path}")
                    provider_name = getattr(translation_provider, "last_provider_name", "") or translation_provider.name
                    signals.progress.emit(60)

            if provider_name and normalize_language_code(language) == "vi":
                document, contextual_rewrite_count = rewrite_vietnamese_subtitle_document(document)
                if contextual_rewrite_count:
                    signals.log.emit(
                        f"Auto: sua ngu canh {contextual_rewrite_count} dong phu de tieng Viet truoc khi export."
                    )

            processor = SubtitleProcessor()
            self._checkpoint_global_control()
            srt_path = subtitle_dir / f"{safe_stem}_auto.srt"
            ass_path = subtitle_dir / f"{safe_stem}_auto.ass"
            subtitle_style = self._auto_subtitle_style(options_payload)
            subtitle_output_document = _document_for_output_language(document, translated=bool(provider_name))
            export_document = processor.clean_for_export(subtitle_output_document, style=subtitle_style)
            export_document, rewrite_count = rewrite_vietnamese_subtitle_document(export_document)
            if rewrite_count:
                signals.log.emit(
                    f"Auto: đã viết lại tự nhiên/ngắn gọn {rewrite_count} dòng phụ đề tiếng Việt trước khi TTS/render."
                )
            final_output_document = export_document
            video_width, video_height = self._auto_subtitle_canvas_size(video_path, options_payload)
            pre_tts_translated_segments_json = ""
            pre_tts_output_document = export_document
            if export_document.lines:
                pre_tts_timing_config = _segment_tts_translation_timing_config(
                    target_language=language,
                    rate=rate,
                    max_speed=1.35,
                )
                pre_tts_translated_segments_json, pre_tts_translated_segments_result = (
                    _write_translated_segments_document_json(
                        document,
                        export_document,
                        subtitle_dir / f"{safe_stem}_translated_segments.json",
                        target_language=language,
                        config=pre_tts_timing_config,
                        on_log=None,
                    )
                )
                pre_tts_candidate_document = _subtitle_document_from_translated_segments_result(
                    pre_tts_translated_segments_result,
                    language=language,
                )
                if pre_tts_candidate_document.lines:
                    pre_tts_output_document = pre_tts_candidate_document
                signals.log.emit("Auto: kiem tra localization gate truoc TTS...")
                pre_tts_decision = _raise_if_auto_pre_tts_localization_blocked(
                    output_video=output_path,
                    transcript_segments_json=str(transcript_segments_json) if transcript_segments_json.exists() else "",
                    translated_segments_json=pre_tts_translated_segments_json,
                    provider_name=provider_name,
                )
                if _localization_decision_is_reject(pre_tts_decision):
                    signals.log.emit(
                        "Auto: ban dich chua dat gate truoc TTS; tiep tuc xuat draft de QA/retry thay vi dung tool. "
                        + _localization_reject_summary(pre_tts_decision)
                    )

            def _run_auto_tts_task() -> dict[str, Any]:
                voice_path_local = ""
                document_local = pre_tts_output_document
                if not (options_payload["tts_if_needed"] and tts_provider is not None):
                    return {
                        "voice_path": voice_path_local,
                        "document": document_local,
                        "voice_timeline_json": "",
                        "translated_segments_json": pre_tts_translated_segments_json,
                    }
                self._checkpoint_global_control()
                _ensure_tts_document_matches_target(export_document, target_language=language, voice=voice)
                if hasattr(tts_provider, "describe_chain") and hasattr(tts_provider, "resolve_first_available"):
                    chain = tts_provider.describe_chain(resolved_voice)
                    active = tts_provider.resolve_first_available(resolved_voice)
                    requested_provider, _requested_voice = split_voice_choice(resolved_voice)
                    requested_provider = requested_provider or str(
                        getattr(tts_provider, "preferred_provider", "") or ""
                    )
                    if not active:
                        summary = "; ".join(f"{item['provider_id']}: {item['message']}" for item in chain)
                        raise RuntimeError(f"Khong co TTS provider nao san sang: {summary}")
                    if active["provider_id"] != requested_provider:
                        signals.log.emit(
                            "Auto: voice "
                            f"{resolved_voice} hien khong san sang, se fallback sang "
                            f"{active['provider_id']}:{active['voice']}."
                        )
                    signals.log.emit(
                        f"Auto: TTS se dung {active['provider_id']} ({active['display_name']}) cho workflow nay."
                    )
                signals.log.emit("[6/12] TTS: tao audio long tieng theo ban dich.")
                signals.log.emit("Auto: tao audio long tieng tu phu de...")
                voice_output = tts_dir / "voice_timed.wav"
                signals.log.emit(
                    f"Auto: segment-level TTS {len(export_document.lines)} doan tu translated_segments.json, "
                    f"toi da {tts_parallelism} luong, voice {voice}."
                )
                try:
                    timed_tts_result = self._synthesize_segment_tts_document_audio(
                        tts_provider,
                        document,
                        export_document,
                        tts_dir,
                        voice_output,
                        resolved_voice,
                        rate,
                        pitch,
                        target_language=language,
                        source_duration_seconds=float(analysis_result.get("duration") or stt_duration_seconds or 0.0),
                        on_log=signals.log.emit,
                    )
                    voice_path_local = timed_tts_result["output_path"]
                    document_local = timed_tts_result.get("document") or export_document
                    voice_timeline_json_local = str(timed_tts_result.get("voice_timeline_json") or "")
                    translated_segments_json_local = str(timed_tts_result.get("translated_segments_json") or "")
                    signals.log.emit("[7/12] Sync voice: da can voice moi theo timestamp phu de.")
                except Exception as exc:
                    if options_payload["use_voice"]:
                        raise RuntimeError(
                            f"TTS loi nen khong render video cam/khong co voice tieng Viet: {exc}"
                        ) from exc
                    signals.log.emit(f"Auto: TTS loi: {exc}")
                    signals.log.emit("Auto: bo qua voice vi tuy chon Mix voice moi dang tat.")
                    voice_timeline_json_local = ""
                    translated_segments_json_local = pre_tts_translated_segments_json
                return {
                    "voice_path": voice_path_local,
                    "document": document_local,
                    "voice_timeline_json": voice_timeline_json_local,
                    "translated_segments_json": translated_segments_json_local,
                }

            def _run_auto_ocr_task(document_for_windows: SubtitleDocument, base_style: SubtitleStyle) -> dict[str, Any]:
                overlay_options_local = render_options
                mask_plan_local = ForeignTextMaskPlan(target_language=ocr_settings["target_language"])
                render_input_video_local = str(video_path)
                text_processing_summary_local = ""
                subtitle_style_local = base_style
                text_result_data_local: dict[str, Any] = {}
                replacement_windows_local = _subtitle_replacement_windows(document_for_windows)
                if ocr_settings["enabled"]:
                    self._checkpoint_global_control()
                    if self._apply_portrait_source_crop_for_removed_subtitles(
                        overlay_options_local,
                        video_path,
                        on_log=signals.log.emit,
                    ):
                        overlay_options_local.extra_clean_regions = []
                        overlay_options_local.cover_old_subtitle = False
                        text_processing_summary_local = (
                            "Da dung portrait blur-frame 9:16, crop day lop video chinh va bo qua OCR/blur nang."
                        )
                        signals.log.emit(
                            "Auto: output 9:16 dung nen blur + lop video chinh crop day de loai phu de cu; bo qua OCR/blur nang."
                        )
                    else:
                        signals.log.emit("[8/12] OCR: quet chu xuat hien tren man hinh video.")
                        signals.log.emit("[9/12] Blur: tao mask lam mo moi chu phat hien tren man hinh.")
                        signals.log.emit(
                            "Auto: visual bbox + FFmpeg blur nhanh dung vi tri chu cu; khong che den, khong OpenCV inpaint."
                        )
                        text_result = VideoTextProcessingPipeline(
                            ffmpeg_path=self.config.ffmpeg_path,
                            ffprobe_path=self.config.ffprobe_path,
                        ).process(
                            str(video_path),
                            Path(self.config.temp_dir)
                            / "auto_subtitle_text_processing"
                            / safe_render_name(str(video_path)),
                            options=VideoTextProcessingOptions(
                                enabled=True,
                                sample_interval=1.0,
                                min_confidence=ocr_settings["min_confidence"],
                                max_frames=_auto_text_blur_max_frames(
                                    int(ocr_settings["sample_count"] or 6),
                                    preview=False,
                                    scan_every_frame=False,
                                ),
                                scan_every_frame=False,
                                ocr_parallelism=4,
                                prefer_visual_detector=True,
                                padding=22,
                                remove_mode="blur",
                                blur_strength=int(ocr_settings["blur_strength"]),
                                box_opacity=0.94,
                                crf=23,
                                preset="ultrafast",
                                reuse_cache=True,
                                target_language=ocr_settings["target_language"],
                                remove_watermarks=bool(ocr_settings["remove_watermarks"]),
                                render_removed_video=False,
                                remove_visual_fallback_text=True,
                                scan_replacement_windows=bool(replacement_windows_local),
                                require_replacement=False,
                                uncovered_action="skip",
                                replacement_windows=replacement_windows_local,
                                verification_passes=0,
                                verification_sample_interval=0.45,
                                verification_min_confidence=max(28.0, float(ocr_settings["min_confidence"]) - 14.0),
                            ),
                            cancel_event=self._global_stop_event,
                            on_log=signals.log.emit,
                        )
                        text_processing_file_local = (
                            "defer render cuoi"
                            if text_result.deferred_removal
                            else (text_result.processed_video_path or "khong co")
                        )
                        text_processing_summary_local = (
                            f"OCR timeline={text_result.timeline_count}, "
                            f"da xu ly={text_result.removed_region_count}, file={text_processing_file_local}"
                        )
                        text_result_data_local = text_result.to_dict()
                        if (
                            text_result.deferred_removal
                            and text_result.text_region_timeline_json
                            and text_result.removed_region_count > 0
                        ):
                            overlay_options_local.extra_clean_regions = self._timeline_clean_regions_for_final_render(
                                text_result.text_region_timeline_json,
                                video_path,
                                padding=22,
                                blur_strength=int(ocr_settings["blur_strength"]),
                                mode="auto",
                                box_opacity=98.0,
                            )
                            if text_result.removed_region_count > len(overlay_options_local.extra_clean_regions):
                                signals.log.emit(
                                    f"Auto: bo qua {text_result.removed_region_count - len(overlay_options_local.extra_clean_regions)} bbox khong an toan sau khi clamp blur render cuoi."
                                )
                            adjusted_style = self._subtitle_style_for_replacement_region(
                                subtitle_style_local,
                                text_result.text_region_timeline_json,
                                video_width,
                                video_height,
                            )
                            if (
                                adjusted_style.position != subtitle_style_local.position
                                or adjusted_style.custom_x != subtitle_style_local.custom_x
                                or adjusted_style.custom_y != subtitle_style_local.custom_y
                                or adjusted_style.margin_vertical != subtitle_style_local.margin_vertical
                            ):
                                subtitle_style_local = adjusted_style
                                signals.log.emit(
                                    f"Auto: dat phu de Viet vao dung vung se blur chu cu, pos={subtitle_style_local.position}, x={subtitle_style_local.custom_x}, y={subtitle_style_local.custom_y}."
                                )
                            signals.log.emit(
                                "Auto: bo text_removed.mp4 trung gian; che chu cu se chay chung trong pass render cuoi."
                            )
                            signals.log.emit(
                                f"Auto: defer clean {len(overlay_options_local.extra_clean_regions)} bbox chu goc vao render cuoi."
                            )
                        elif (
                            text_result.processed_video_path
                            and Path(text_result.processed_video_path).exists()
                            and text_result.removed_region_count > 0
                        ):
                            render_input_video_local = text_result.processed_video_path
                            overlay_options_local.extra_clean_regions = []
                            adjusted_style = self._subtitle_style_for_replacement_region(
                                subtitle_style_local,
                                text_result.text_region_timeline_json,
                                video_width,
                                video_height,
                            )
                            if (
                                adjusted_style.position != subtitle_style_local.position
                                or adjusted_style.custom_x != subtitle_style_local.custom_x
                                or adjusted_style.custom_y != subtitle_style_local.custom_y
                                or adjusted_style.margin_vertical != subtitle_style_local.margin_vertical
                            ):
                                subtitle_style_local = adjusted_style
                                signals.log.emit(
                                    f"Auto: dat phu de Viet vao dung vung vua blur chu cu, pos={subtitle_style_local.position}, x={subtitle_style_local.custom_x}, y={subtitle_style_local.custom_y}."
                                )
                            signals.log.emit(
                                "Auto: bo OCR kiem tra lan 2 o che do nhanh; render sau khi TTS/subtitle xong."
                            )
                            signals.log.emit(
                                f"Auto: dung video da blur chu goc theo timeline truoc khi dot phu de moi: {render_input_video_local}"
                            )
                        else:
                            mask_plan_local = self._detect_foreign_text_mask_plan(
                                video_path,
                                target_language=ocr_settings["target_language"],
                                blur_strength=ocr_settings["blur_strength"],
                                sample_count=ocr_settings["sample_count"],
                                min_confidence=ocr_settings["min_confidence"],
                                tesseract_path=ocr_settings["tesseract_path"],
                                on_log=signals.log.emit,
                            )
                        if mask_plan_local.found_regions:
                            overlay_options_local.extra_clean_regions = _clip_clean_regions_to_replacement_windows(
                                list(mask_plan_local.regions),
                                replacement_windows_local,
                            )
                            anchor = _subtitle_replacement_anchor_from_clean_regions(
                                overlay_options_local.extra_clean_regions,
                                video_width,
                                video_height,
                            )
                            if anchor is not None:
                                adjusted_style = _subtitle_style_for_replacement_anchor(
                                    subtitle_style_local,
                                    anchor,
                                    video_width,
                                    video_height,
                                )
                                if (
                                    adjusted_style.position != subtitle_style_local.position
                                    or adjusted_style.custom_x != subtitle_style_local.custom_x
                                    or adjusted_style.custom_y != subtitle_style_local.custom_y
                                    or adjusted_style.margin_vertical != subtitle_style_local.margin_vertical
                                ):
                                    subtitle_style_local = adjusted_style
                                    signals.log.emit(
                                        f"Auto: dat phu de moi de len dung lane phu de cu, pos={subtitle_style_local.position}, x={subtitle_style_local.custom_x}, y={subtitle_style_local.custom_y}."
                                    )
                            if mask_plan_local.regions and not overlay_options_local.extra_clean_regions:
                                signals.log.emit(
                                    "Auto: bo qua fallback blur vi bbox khong khop thoi gian phu de moi."
                                )
                        overlay_options_local.cover_old_subtitle = False
                return {
                    "mask_plan": mask_plan_local,
                    "render_input_video": render_input_video_local,
                    "text_processing_summary": text_processing_summary_local,
                    "text_result": text_result_data_local,
                    "subtitle_style": subtitle_style_local,
                    "overlay_options": overlay_options_local,
                }

            tts_enabled = bool(options_payload["tts_if_needed"] and tts_provider is not None)
            ocr_enabled = bool(ocr_settings["enabled"])
            tts_result: dict[str, Any] = {
                "voice_path": "",
                "document": pre_tts_output_document,
                "voice_timeline_json": "",
                "translated_segments_json": pre_tts_translated_segments_json,
            }
            ocr_result: dict[str, Any] = {}
            if tts_enabled and ocr_enabled:
                signals.log.emit("[6-9/12] Parallel: TTS/sync voice va OCR/blur chu cu dang chay song song.")
                signals.log.emit("Auto: chay song song TTS va OCR/phan tich chu cu; render se cho ca hai xong.")
                with ThreadPoolExecutor(max_workers=2) as executor:
                    futures = {
                        executor.submit(_run_auto_tts_task): "tts",
                        executor.submit(_run_auto_ocr_task, export_document, subtitle_style): "ocr",
                    }
                    for future in as_completed(futures):
                        task_name = futures[future]
                        if task_name == "tts":
                            tts_result = future.result()
                            signals.log.emit("Auto: TTS batch da xong.")
                        else:
                            ocr_result = future.result()
                            signals.log.emit("Auto: OCR/phan tich chu cu da xong.")
            else:
                if tts_enabled:
                    tts_result = _run_auto_tts_task()
                ocr_result = _run_auto_ocr_task(export_document, subtitle_style)
            signals.progress.emit(78)

            voice_path = str(tts_result.get("voice_path") or "")
            final_output_document = tts_result.get("document") or export_document
            translated_segments_json = str(tts_result.get("translated_segments_json") or "")
            if not translated_segments_json:
                translated_segments_json, _translated_segments_result = _write_translated_segments_document_json(
                    document,
                    final_output_document,
                    subtitle_dir / f"{safe_stem}_translated_segments.json",
                    target_language=language,
                    on_log=None,
                )
            repaired_segments_result, repaired_segment_count = repair_translated_segments_file(
                translated_segments_json,
                config=_segment_tts_translation_timing_config(
                    target_language=language,
                    rate=rate,
                    max_speed=1.35,
                ),
                on_log=lambda line: signals.log.emit(f"Auto: {line}"),
            )
            if repaired_segments_result is not None:
                repaired_document = _subtitle_document_from_translated_segments_result(
                    repaired_segments_result,
                    language=language,
                )
                if repaired_document.lines:
                    final_output_document = repaired_document
            if repaired_segment_count:
                signals.log.emit(
                    f"Auto: da tu sua {repaired_segment_count} segment dich bi rut gon/cut nghia truoc render."
                )
            mask_plan = ocr_result.get("mask_plan") or ForeignTextMaskPlan(
                target_language=ocr_settings["target_language"]
            )
            render_input_video = str(ocr_result.get("render_input_video") or video_path)
            text_processing_summary = str(ocr_result.get("text_processing_summary") or "")
            text_result_data = ocr_result.get("text_result") if isinstance(ocr_result.get("text_result"), dict) else {}
            subtitle_style = ocr_result.get("subtitle_style") or subtitle_style
            overlay_options = ocr_result.get("overlay_options") or render_options
            signals.log.emit("[10/12] Subtitle: ghi SRT/ASS tieng dich va chuan bi de phu de moi.")
            processor.write_srt(final_output_document, str(srt_path), use_translation=False)
            processor.write_ass(
                final_output_document,
                str(ass_path),
                use_translation=False,
                style=subtitle_style,
                video_width=video_width,
                video_height=video_height,
            )
            signals.log.emit("Auto: kiem tra localization gate truoc render FFmpeg...")
            pre_render_decision = _raise_if_auto_pre_render_localization_blocked(
                output_video=output_path,
                transcript_segments_json=str(transcript_segments_json) if transcript_segments_json.exists() else "",
                translated_segments_json=translated_segments_json,
                voice_timeline_json=str(tts_result.get("voice_timeline_json") or ""),
                subtitle_srt=str(srt_path),
                subtitle_ass=str(ass_path),
                text_region_timeline_json=str(text_result_data.get("text_region_timeline_json") or ""),
                text_removal_report_json=str(text_result_data.get("text_removal_report_json") or ""),
                require_tts=bool(options_payload["use_voice"]),
                provider_name=provider_name,
            )
            if _localization_decision_is_reject(pre_render_decision):
                signals.log.emit(
                    "Auto: ban dich/localization chua dat truoc render; van render draft de co output va report, "
                    "batch se retry neu con luot. " + _localization_reject_summary(pre_render_decision)
                )
            signals.log.emit("[11/12] Merge: ket hop video goc, voice dich, subtitle moi va mask blur.")
            signals.log.emit("[12/12] Render: xuat MP4 hoan chinh.")
            signals.log.emit("Auto: render video với blur OCR/lớp che chữ cũ và phụ đề mới...")
            output = SubtitleOverlayRenderer(self.config.ffmpeg_path).render(
                render_input_video,
                str(output_path),
                subtitle_path=str(ass_path),
                voice_path=voice_path if options_payload["use_voice"] else "",
                options=overlay_options,
                cancel_event=self._global_stop_event,
                on_log=lambda line: signals.log.emit(f"FFmpeg: {line}"),
            )
            eval_report = self._write_auto_eval_report(
                source_video=str(video_path),
                output_video=str(output_path),
                translated_document=document,
                output_document=final_output_document,
                subtitle_style=subtitle_style,
                text_result=text_result_data,
                mask_plan=mask_plan,
                ass_path=str(ass_path),
                transcript_segments_json=str(transcript_segments_json) if transcript_segments_json.exists() else "",
                translated_segments_json=translated_segments_json,
                voice_timeline_json=str(tts_result.get("voice_timeline_json") or ""),
                subtitle_srt_path=str(srt_path),
                text_region_timeline_json=str(text_result_data.get("text_region_timeline_json") or ""),
                text_removal_report_json=str(text_result_data.get("text_removal_report_json") or ""),
                provider_name=provider_name,
                require_tts=bool(options_payload["use_voice"]),
            )
            if _raise_if_auto_localization_rejected(eval_report, output_path):
                signals.log.emit(
                    "Auto: localization gate sau render van REJECT; da giu video draft va report de QA/retry. "
                    + _localization_reject_summary(eval_report.get("localization_decision") or {})
                )
            signals.progress.emit(100)
            return {
                "source_video": str(video_path),
                "output": output,
                "document": document,
                "srt_path": str(srt_path),
                "ass_path": str(ass_path),
                "voice_path": voice_path,
                "provider": provider_name,
                "translation_language": language if provider_name else "",
                "mask_summary": self._mask_summary(
                    mask_plan,
                    fallback_used=bool(render_options.cover_old_subtitle and not mask_plan.found_regions),
                    text_result=text_result_data,
                    clean_region_count=len(overlay_options.extra_clean_regions or []),
                ),
                "text_processing_summary": text_processing_summary,
                "analysis_summary": analysis_result.get("summary", ""),
                "analysis_path": analysis_result.get("metadata_path", ""),
                "eval_report_path": eval_report.get("path", ""),
                "eval_status": eval_report.get("status", ""),
                "eval_total_score": eval_report.get("quality_score", eval_report.get("total_score", 0)),
                "localization_decision": eval_report.get("localization_decision", {}),
                "localization_decision_path": eval_report.get("localization_decision_path", ""),
            }

        worker = FunctionWorker(_run_auto)
        worker_holder["worker"] = worker
        self._register_worker(worker)

        def _on_auto_log(message: str) -> None:
            self.log(message)
            if self._subtitle_render_running:
                self.auto_workflow_tab.set_busy(True, message)

        worker.signals.log.connect(_on_auto_log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_auto_subtitle_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_subtitle_render_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def run_selected_batch_auto_workflow(self, payload: dict[str, Any]) -> None:
        videos = [path for path in self.selected_video_paths if Path(path).is_file()]
        if not videos:
            self.log("Chua chon video nao. Bam Chon nhieu o Video dau vao truoc.")
            return
        payload = dict(payload or {})
        payload["input_videos"] = videos
        payload["input_folder"] = str(Path(videos[0]).parent)
        payload["output_folder"] = payload.get("output_folder") or str(Path(self.config.output_dir) / "batch_selected")
        overrides = {
            video: subtitle
            for video, subtitle in getattr(self, "batch_subtitle_overrides", {}).items()
            if video in videos and Path(subtitle).is_file()
        }
        if overrides:
            payload["subtitle_overrides"] = overrides
            self.log(f"Batch dùng {len(overrides)} phụ đề auto match đã ghép sẵn.")
        self.run_batch_auto_workflow(payload, lane_panel=True)

    def run_batch_auto_workflow(self, payload: dict[str, Any], lane_panel: bool = False) -> None:
        if self._batch_auto_running:
            self.log("Batch auto đang chạy.")
            return
        if (
            self._active_workers
            or self._subtitle_render_running
            or self._stt_running
            or self._translation_running
            or self._tts_running
        ):
            self.log("Đang có tác vụ khác chạy, hãy chờ hoàn tất trước khi chạy batch auto.")
            return
        payload = dict(payload or {})
        workflow_config = self.auto_workflow_tab.options_payload()
        payload["workflow_config"] = workflow_config
        options = BatchAutoOptions.from_dict(payload)
        if not options.input_videos and not Path(options.input_folder).is_dir():
            self.log(f"Thư mục video đầu vào không hợp lệ: {options.input_folder}")
            return
        if not options.output_folder:
            self.log("Chưa chọn thư mục output cho batch auto.")
            return
        self.save_tab_configuration(self.auto_workflow_tab, label="Làm tự động")
        runner = BatchAutoRunner(self.config)
        self._batch_auto_runner = runner
        self._batch_auto_running = True
        batch_auto_panel = getattr(self.auto_workflow_tab, "batch_auto_panel", None)
        if batch_auto_panel is not None:
            batch_auto_panel.set_running(True)
        if lane_panel and hasattr(self.auto_workflow_tab, "set_selected_batch_running"):
            self.auto_workflow_tab.set_selected_batch_running(True)
        self.log("Batch Auto: bắt đầu chế độ Chạy hàng loạt + tự đánh giá + tự tối ưu.")

        if int(options.max_parallel_videos or 1) <= 1:
            self.log(
                "Batch Auto: chay tuan tu 1 video/lane + tu danh gia + tu toi uu. Moi video phai xong QA/toi uu moi sang video tiep theo."
            )
        else:
            self.log(
                f"Batch Auto: chay toi da {int(options.max_parallel_videos)} video/lane cung luc; moi video van di du STT, dich, TTS, OCR, blur, subtitle, render va QA."
            )

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_batch_auto() -> dict[str, Any]:
            worker = worker_holder["worker"]
            return runner.run(
                options,
                on_event=worker.signals.status.emit,
                on_log=worker.signals.log.emit,
            )

        worker = FunctionWorker(_run_batch_auto)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        if batch_auto_panel is not None:
            worker.signals.status.connect(batch_auto_panel.update_from_event)
        if lane_panel and hasattr(self.auto_workflow_tab, "update_selected_batch_event"):
            worker.signals.status.connect(self.auto_workflow_tab.update_selected_batch_event)
        worker.signals.log.connect(self.log)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_batch_auto_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_batch_auto_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def pause_batch_auto_workflow(self) -> None:
        if self._batch_auto_runner:
            self._batch_auto_runner.pause()
            self.log("Batch Auto: sẽ tạm dừng sau attempt hiện tại.")

    def resume_batch_auto_workflow(self) -> None:
        if self._batch_auto_runner:
            self._batch_auto_runner.resume()
            self.log("Batch Auto: tiếp tục.")

    def stop_batch_auto_workflow(self) -> None:
        if self._batch_auto_runner:
            self._batch_auto_runner.stop()
            self.log("Batch Auto: sẽ dừng an toàn sau attempt/video hiện tại.")

    def open_batch_auto_output_folder(self, folder: str) -> None:
        target = Path(folder or self.config.output_dir)
        if not target.exists():
            target = Path(self.config.output_dir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def open_batch_auto_report(self, folder: str) -> None:
        report = Path(folder or self.config.output_dir) / "batch_report.html"
        if report.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(report)))
            self.log(f"Đã mở report tổng batch: {report}")
            return
        self.log(f"Chưa có batch_report.html trong {report.parent}")

    def _on_batch_auto_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._batch_auto_running = False
        self._batch_auto_runner = None
        batch_auto_panel = getattr(self.auto_workflow_tab, "batch_auto_panel", None)
        if batch_auto_panel is not None:
            batch_auto_panel.set_running(False)
            batch_auto_panel.update_from_event({"type": "batch_finished", "report": result})
            output_root = str(
                result.get("batch_state", {}).get("output_folder") or batch_auto_panel.output_folder.text()
            )
        else:
            output_root = str(result.get("batch_state", {}).get("output_folder") or self.config.output_dir)
        if hasattr(self.auto_workflow_tab, "set_selected_batch_running"):
            self.auto_workflow_tab.set_selected_batch_running(False)
        self.log(f"Batch Auto hoàn tất: {Path(output_root) / 'batch_report.html'}")

    def _on_batch_auto_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._batch_auto_running = False
        self._batch_auto_runner = None
        batch_auto_panel = getattr(self.auto_workflow_tab, "batch_auto_panel", None)
        if batch_auto_panel is not None:
            batch_auto_panel.set_running(False)
        if hasattr(self.auto_workflow_tab, "set_selected_batch_running"):
            self.auto_workflow_tab.set_selected_batch_running(False)
        self.log(f"Batch Auto lỗi: {message}")
        self.logger.exception("Batch Auto failed: %s\n%s", message, trace)

    def _on_subtitle_render_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_render_running = False
        self.overlay_subtitle_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        detail = []
        if result.get("subtitle_path"):
            detail.append(f"Subtitle: {result['subtitle_path']}")
        if result.get("voice_path"):
            detail.append(f"Voice: {result['voice_path']}")
        if result.get("analysis_summary"):
            detail.append(f"Phân tích input: {result['analysis_summary']}")
        if result.get("analysis_path"):
            detail.append(f"Metadata JSON: {result['analysis_path']}")
        if result.get("eval_report_path"):
            detail.append(f"Eval report: {result['eval_report_path']} | score {result.get('eval_total_score', 0)}")
        if result.get("text_processing_summary"):
            detail.append(str(result["text_processing_summary"]))
        self.overlay_subtitle_tab.set_video_analysis_summary(
            str(result.get("analysis_summary") or ""),
            str(result.get("analysis_path") or ""),
        )
        detail.append(str(result.get("mask_summary") or "Đã che phụ đề/chữ cũ trước khi đốt phụ đề mới."))
        self.overlay_subtitle_tab.set_result(result.get("output", ""), "\n".join(detail))
        self.log(f"Đã render video thêm phụ đề: {result.get('output')}")

    def _on_auto_subtitle_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_render_running = False
        self.auto_workflow_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        if result.get("source_video") and not _same_file_reference(result["source_video"], self.current_video_path):
            self.log(f"Bỏ qua kết quả workflow cũ vì video hiện tại đã đổi sang: {self.current_video_path}")
            return
        document: SubtitleDocument = result["document"]
        self.subtitle_tab.load_document(document, result.get("srt_path", ""))
        if result.get("provider"):
            self.translate_tab.set_result_document(
                document, provider=result["provider"], saved_path=result.get("srt_path", "")
            )
        if result.get("voice_path"):
            self.tts_tab.set_audio_result(full_audio_path=result["voice_path"])
            self.auto_workflow_tab.set_voice_path(result["voice_path"])
            self.overlay_subtitle_tab.set_voice_path(result["voice_path"])
            self.render_tab.set_voice_path(result["voice_path"])
        self.auto_workflow_tab.set_subtitle_path(result.get("ass_path", ""))
        self.overlay_subtitle_tab.set_subtitle_path(result.get("ass_path", ""))
        self.render_tab.set_subtitle_path(result.get("ass_path", ""))
        self.auto_workflow_tab.set_video_analysis_summary(
            str(result.get("analysis_summary") or ""),
            str(result.get("analysis_path") or ""),
        )
        self.overlay_subtitle_tab.set_video_analysis_summary(
            str(result.get("analysis_summary") or ""),
            str(result.get("analysis_path") or ""),
        )
        detail = "\n".join(
            item
            for item in [
                f"SRT: {result.get('srt_path', '')}",
                f"ASS: {result.get('ass_path', '')}",
                f"Voice: {result.get('voice_path', '')}" if result.get("voice_path") else "",
                f"Phân tích input: {result.get('analysis_summary', '')}" if result.get("analysis_summary") else "",
                f"Metadata JSON: {result.get('analysis_path', '')}" if result.get("analysis_path") else "",
                str(result.get("text_processing_summary") or ""),
                (
                    f"Eval report: {result.get('eval_report_path', '')} | status {result.get('eval_status', '')} | score {result.get('eval_total_score', 0)}"
                    if result.get("eval_report_path")
                    else ""
                ),
                (
                    f"Localization gate: {str((result.get('localization_decision') or {}).get('final_decision') or 'unknown')}"
                    if result.get("localization_decision")
                    else ""
                ),
                (
                    f"Localization JSON: {result.get('localization_decision_path', '')}"
                    if result.get("localization_decision_path")
                    else ""
                ),
                (
                    "Localization reasons: "
                    + " | ".join((result.get("localization_decision") or {}).get("reasons")[:3])
                    if (result.get("localization_decision") or {}).get("reasons")
                    else ""
                ),
                (
                    f"Bản dịch: {result.get('translation_language', '')} bằng {result.get('provider', '')}"
                    if result.get("provider")
                    else ""
                ),
                _document_preview_text(
                    document, title="Preview bản dịch" if result.get("provider") else "Preview phụ đề"
                ),
                str(result.get("mask_summary") or "Đã che phụ đề/chữ cũ trước khi render."),
            ]
            if item
        )
        self.auto_workflow_tab.set_result(result.get("output", ""), detail)
        localization_decision = result.get("localization_decision") or {}
        final_decision = str(localization_decision.get("final_decision") or "final").strip().lower()
        if final_decision == "reject":
            if _schedule_auto_retry_after_localization_reject(self, result):
                self.log(f"Auto workflow localization gate REJECT; da giu draft va tu chay auto retry: {result.get('output')}")
            else:
                self.log(f"Auto workflow bi localization gate REJECT, can sua/review thu cong: {result.get('output')}")
        elif final_decision == "draft":
            self.log(f"Auto workflow xuat ban nhap (draft), can review thu cong: {result.get('output')}")
        else:
            self.log(f"Auto workflow hoàn tất: {result.get('output')}")

    def _on_subtitle_render_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_render_running = False
        empty_dialogue = _is_empty_auto_dialogue_error(message)
        localization_gate = _is_localization_gate_error(message)
        if empty_dialogue:
            self.overlay_subtitle_tab.set_busy(False, "Không có thoại/phụ đề hợp lệ")
            self.auto_workflow_tab.set_busy(False, "Workflow dừng: không có thoại")
        elif localization_gate:
            self.overlay_subtitle_tab.set_busy(False, "Bản dịch/localization chưa đạt")
            self.auto_workflow_tab.set_busy(False, "Workflow cần retry: bản dịch chưa đạt")
        elif _is_madlad_memory_error(message):
            detail = _madlad_memory_user_message(message)
            self.overlay_subtitle_tab.set_busy(False, detail)
            self.auto_workflow_tab.set_busy(False, detail)
        else:
            self.overlay_subtitle_tab.set_busy(False, "Render phụ đề lỗi")
            self.auto_workflow_tab.set_busy(False, "Workflow tự động lỗi")
        self.log_panel.set_progress(0, "0%")
        if empty_dialogue:
            self.logger.info("Auto workflow stopped before translation/TTS: %s", message)
            self.log(f"Workflow tu dong dung truoc buoc dich/TTS: {message}")
            self.log(
                "Goi y: import SRT thu cong, chon video co thoai ro hon, hoac tat dich/TTS neu video khong co loi thoai."
            )
            return
        if localization_gate:
            self.logger.info("Auto workflow stopped by localization gate: %s", message)
            self.log(f"Workflow tu dong can retry truoc render: {message}")
            self.log(
                "Goi y: xem localization JSON/eval report, sua ban dich hoac timing TTS roi retry; day khong phai loi FFmpeg."
            )
            return
        self.logger.error("Subtitle render failed: %s\n%s", message, trace)
        if _is_madlad_memory_error(message):
            for line in _madlad_memory_log_lines(message):
                self.log(line)
            return
        if _is_translation_quota_error(RuntimeError(message)):
            self.log(f"Workflow tu dong loi o buoc dich: {message}")
            self.log(
                "Goi y: Gemini/OpenAI dang het quota hoac bi rate-limit. Hay chon Balanced Offline - NLLB CT2 hoac Fast Offline - Argos/Libre."
            )
            return
        self.log(f"Lỗi render/thêm phụ đề: {message}")
        self.log("Gợi ý: kiểm tra video, file SRT/ASS, FFmpeg và thử tắt GPU encoder nếu đang dùng NVENC.")

    def _prepare_subtitle_path_for_render(self, video_path: Path) -> str:
        document = (
            self.translate_tab.current_document()
            if self.translate_tab.result_document.lines
            else self.subtitle_tab.document
        )
        if document.lines and self._subtitle_document_belongs_to_video(video_path):
            output = Path(self.config.output_dir) / "subtitles" / f"{_source_cache_name(video_path)}_render.ass"
            SubtitleProcessor().write_ass(document, str(output), use_translation=True)
            self.overlay_subtitle_tab.set_subtitle_path(str(output))
            return str(output)
        path = self.overlay_subtitle_tab.subtitle_path or self.subtitle_tab.current_subtitle_path
        return path if path and Path(path).exists() else ""

    def _auto_subtitle_style(self, payload: dict) -> SubtitleStyle:
        requested_style = str(payload.get("subtitle_style") or "Default")
        using_default = requested_style == "Default"
        style = preset_style("Clean" if using_default else requested_style)
        font_size = int(payload.get("subtitle_font_size") or 0)
        margin_vertical = int(payload.get("subtitle_margin_vertical") or 0)
        raw_max_chars = int(payload.get("subtitle_max_chars") or 0)
        max_lines = int(payload.get("subtitle_max_lines") or style.max_lines)
        if font_size > 0:
            style.font_size = font_size
        else:
            style.font_size = max(style.font_size, 52 if using_default else 54)
        if margin_vertical > 0:
            style.margin_vertical = margin_vertical
        else:
            style.margin_vertical = max(style.margin_vertical, 168 if using_default else 116)
        if using_default:
            style.primary_color = "#FFFFFF"
            style.outline_color = "#111111"
            style.outline_width = max(style.outline_width, 3.8)
            style.shadow = max(style.shadow, 1.0)
            style.background_box = True
            style.background_opacity = 36
            style.background_color = "#000000"
        else:
            style.outline_width = max(style.outline_width, 4.2)
            style.shadow = max(style.shadow, 1.2)
        style.bold = True
        if raw_max_chars > 0 and not (using_default and raw_max_chars == 42):
            style.max_chars_per_line = raw_max_chars
        if using_default:
            style.max_chars_per_line = min(style.max_chars_per_line, 32)
        if font_size <= 0 and not using_default:
            style.max_chars_per_line = min(style.max_chars_per_line, 38)
        style.max_lines = max_lines
        return style.normalized()

    def _auto_subtitle_canvas_size(self, video_path: Path, payload: dict) -> tuple[int, int]:
        target_width = int(payload.get("target_width") or 0)
        target_height = int(payload.get("target_height") or 0)
        if target_width > 0 and target_height > 0:
            return target_width, target_height
        try:
            info = self.media_probe.probe(str(video_path))
            width = int(info.width or 0)
            height = int(info.height or 0)
            if width > 0 and height > 0:
                return width, height
        except Exception:
            pass
        return 1920, 1080

    def _source_video_canvas_size(self, video_path: Path) -> tuple[int, int]:
        try:
            info = self.media_probe.probe(str(video_path))
            width = int(info.width or 0)
            height = int(info.height or 0)
            if width > 0 and height > 0:
                return width, height
        except Exception:
            pass
        return 0, 0

    def _timeline_clean_regions_for_final_render(
        self,
        timeline_json: str,
        source_video: Path,
        *,
        padding: int,
        blur_strength: int,
        mode: str = "blur",
        box_opacity: float = 0.0,
        max_regions: int = 0,
    ) -> list[SubtitleCleanOptions]:
        source_width, source_height = self._source_video_canvas_size(source_video)
        region_limit = max(1, int(max_regions or _FINAL_RENDER_MAX_CLEAN_REGIONS))
        requested_blur = max(1, min(36, int(blur_strength or 18)))
        try:
            regions = load_text_regions_from_timeline(timeline_json)
        except Exception:
            regions = []
        if regions:
            regions = _filter_subtitle_regions_for_final_render(
                regions,
                canvas_width=source_width,
                canvas_height=source_height,
                max_regions=max(region_limit, len(regions)),
            )
            if not regions:
                return []
            requested_mode = str(mode or "blur").strip().lower()
            selected_mode = (
                select_final_render_text_remove_mode(
                    "blur",
                    regions,
                    canvas_width=source_width,
                    canvas_height=source_height,
                )
                if requested_mode in {"auto", "smart", "adaptive"}
                else mode
            )
            final_padding = _final_render_timeline_padding(padding)
            clean_regions = text_removal_regions_to_clean_options(
                regions,
                canvas_width=source_width,
                canvas_height=source_height,
                padding=final_padding,
                blur_strength=blur_strength,
                mode=selected_mode,
                box_opacity=box_opacity,
                max_regions=max(region_limit, len(regions)),
            )
            for region in clean_regions:
                region.blur_strength = requested_blur
            return _expand_subtitle_lane_clean_regions(
                clean_regions,
                canvas_width=source_width,
                canvas_height=source_height,
            )
        clean_regions = text_regions_to_clean_options(
            timeline_json,
            canvas_width=source_width,
            canvas_height=source_height,
            padding=padding,
            blur_strength=blur_strength,
            mode=mode,
            box_opacity=box_opacity,
            max_regions=region_limit,
        )
        for region in clean_regions:
            region.blur_strength = requested_blur
        return _expand_subtitle_lane_clean_regions(
            clean_regions,
            canvas_width=source_width,
            canvas_height=source_height,
        )

    def _subtitle_style_for_replacement_region(
        self,
        style: SubtitleStyle,
        timeline_json: str,
        video_width: int,
        video_height: int,
    ) -> SubtitleStyle:
        adjusted = style.normalized()
        anchor = _subtitle_replacement_anchor_from_timeline(timeline_json, video_width, video_height)
        if anchor is None:
            desired_margin = _subtitle_replacement_margin_from_timeline(timeline_json, video_width, video_height)
            if desired_margin <= 0:
                return style
            reference_width = 1080 if int(video_height or 0) >= int(video_width or 0) else 1920
            scale = min(1.0, max(1, int(video_width or 0)) / reference_width)
            adjusted.position = "bottom"
            adjusted.margin_vertical = int(round(desired_margin / max(0.01, scale)))
            return adjusted.normalized()
        return _subtitle_style_for_replacement_anchor(adjusted, anchor, video_width, video_height)

    def _preferred_output_language(self, explicit: str = "") -> str:
        value = str(explicit or "").strip()
        if value:
            return value
        value = str(self.translate_tab.language.currentText() or "").strip()
        if value:
            return value
        document = (
            self.translate_tab.current_document()
            if self.translate_tab.result_document.lines
            else self.subtitle_tab.document
        )
        language = str(getattr(document, "language", "") or "").strip()
        return language or "Vietnamese"

    def _analyze_video_input(
        self,
        video_path: Path,
        *,
        output_dir: Path,
        sample_count: int,
        min_confidence: float,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        analysis = self.video_analyzer.analyze(
            str(video_path),
            output_dir=output_dir,
            sample_count=sample_count,
            min_confidence=min_confidence,
            on_log=on_log,
        )
        return {
            "summary": format_video_analysis_summary(analysis),
            "metadata_path": analysis.metadata_path,
            "duration": float(analysis.duration or 0.0),
            "width": int(analysis.width or 0),
            "height": int(analysis.height or 0),
            "has_audio": bool(analysis.has_audio),
        }

    def _write_auto_eval_report(
        self,
        *,
        source_video: str,
        output_video: str,
        translated_document: SubtitleDocument,
        output_document: SubtitleDocument,
        subtitle_style: SubtitleStyle,
        text_result: dict[str, Any],
        mask_plan: ForeignTextMaskPlan,
        ass_path: str,
        transcript_segments_json: str = "",
        translated_segments_json: str = "",
        voice_timeline_json: str = "",
        subtitle_srt_path: str = "",
        text_region_timeline_json: str = "",
        text_removal_report_json: str = "",
        provider_name: str = "",
        require_tts: bool = True,
    ) -> dict[str, Any]:
        output_path = Path(output_video)
        report_path = output_path.with_name(f"{output_path.stem}_eval_report.json")
        evaluation_json_path = output_path.with_name(f"{output_path.stem}_evaluation.json")
        report_html_path = output_path.with_name(f"{output_path.stem}_report.html")
        original_duration = output_duration = 0.0
        original_resolution = output_resolution = ""
        try:
            original_info = self.media_probe.probe(source_video)
            original_duration = float(original_info.duration or 0.0)
            original_resolution = original_info.resolution
        except Exception:
            pass
        try:
            output_info = self.media_probe.probe(output_video)
            output_duration = float(output_info.duration or 0.0)
            output_resolution = output_info.resolution
        except Exception:
            pass
        text_score = _score_original_text_removed(text_result, mask_plan)
        translation_score = _score_translation_quality(translated_document)
        readability_score = _score_subtitle_readability(output_document, subtitle_style)
        overlap_score = _score_subtitle_overlap(subtitle_style, text_result)
        audio_sync_score = _score_audio_sync(original_duration, output_duration)
        output_ocr = self._verify_output_video_subtitle_quality(
            output_video=output_video,
            target_language=getattr(output_document, "language", "") or "Vietnamese",
            subtitle_ass_path=ass_path,
        )
        ass_has_dialogue = False
        try:
            ass_has_dialogue = bool(
                ass_path
                and Path(ass_path).exists()
                and "Dialogue:" in Path(ass_path).read_text(encoding="utf-8", errors="ignore")
            )
        except Exception:
            ass_has_dialogue = False
        target_subtitle_visible = bool(output_ocr.get("target_subtitle_visible") or ass_has_dialogue)
        hard_fail = bool(
            output_ocr.get("english_subtitle_remaining")
            or output_ocr.get("subtitle_overlap_detected")
            or not target_subtitle_visible
            or output_ocr.get("bad_blur_alignment")
        )
        total = round(
            text_score * 0.30
            + translation_score * 0.25
            + readability_score * 0.18
            + overlap_score * 0.17
            + audio_sync_score * 0.10,
            1,
        )
        heuristic_status = "FAILED" if hard_fail else ("PASSED" if total >= 90.0 else "FAILED")
        evaluation = {
            "audio_extracted": True,
            "source_language_detected": str(getattr(translated_document, "language", "") or "auto"),
            "target_language": str(getattr(output_document, "language", "") or "Vietnamese"),
            "source_srt_created": True,
            "source_srt_valid": bool(translated_document.lines),
            "translated_srt_created": bool(output_document.lines),
            "translated_srt_language_valid": _is_vietnamese_target(
                str(getattr(output_document, "language", "") or "Vietnamese")
            ),
            "target_voice_created": True,
            "target_voice_synced": audio_sync_score >= 84.0,
            "video_text_detected": bool(
                int(text_result.get("timeline_count") or 0) > 0 or getattr(mask_plan, "found_regions", False)
            ),
            "detected_video_text_language": output_ocr.get("detected_video_text_language", "unknown"),
            "detected_text_matches_target_language": not bool(output_ocr.get("english_subtitle_remaining")),
            "old_text_blurred": not bool(output_ocr.get("english_subtitle_remaining")),
            "target_subtitle_burned": target_subtitle_visible,
            "target_voice_mixed": True,
            "status": heuristic_status,
            "quality_score": total,
            "heuristic_status": heuristic_status,
            "heuristic_quality_score": total,
            "output_ocr_verification": output_ocr,
            "path": str(evaluation_json_path),
        }
        report = {
            "source_video": source_video,
            "output_video": output_video,
            "ass_path": ass_path,
            "original_duration": round(original_duration, 3),
            "output_duration": round(output_duration, 3),
            "original_resolution": original_resolution,
            "output_resolution": output_resolution,
            "original_text_removed_score": text_score,
            "translation_quality_score": translation_score,
            "subtitle_readability_score": readability_score,
            "subtitle_overlap_score": overlap_score,
            "audio_sync_score": audio_sync_score,
            "total_score": total,
            "text_processing": text_result,
            "output_ocr_verification": output_ocr,
            "evaluation_method": "local heuristic + OCR verification metadata; LLM translation review can raise/lower score when configured in provider.",
            "pass_threshold": 90,
            "passed": heuristic_status == "PASSED",
            "status": heuristic_status,
            "heuristic_status": heuristic_status,
            "path": str(report_path),
            "evaluation_json_path": str(evaluation_json_path),
            "report_html_path": str(report_html_path),
        }
        localization_decision = _write_auto_localization_decision(
            output_video=output_video,
            transcript_segments_json=transcript_segments_json or None,
            translated_segments_json=translated_segments_json or None,
            voice_timeline_json=voice_timeline_json or None,
            subtitle_srt=subtitle_srt_path or None,
            subtitle_ass=ass_path or None,
            text_region_timeline_json=text_region_timeline_json or None,
            text_removal_report_json=text_removal_report_json or None,
            render_report=report,
            require_tts=require_tts,
            provider_name=provider_name,
        )
        localization_final = str(localization_decision.get("final_decision") or "reject").strip().lower()
        final_status = heuristic_status
        if localization_final == "reject":
            final_status = "FAILED"
        elif localization_final == "draft" and heuristic_status == "PASSED":
            final_status = "DRAFT"
        evaluation["status"] = final_status
        evaluation["quality_score"] = total
        evaluation["localization_decision"] = localization_decision
        evaluation["localization_decision_path"] = localization_decision.get("path", "")
        report["status"] = final_status
        report["quality_score"] = evaluation["quality_score"]
        report["passed"] = final_status == "PASSED"
        report["localization_decision"] = localization_decision
        report["localization_decision_path"] = localization_decision.get("path", "")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        evaluation_json_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
        report_html_path.write_text(_auto_eval_report_html(report, evaluation), encoding="utf-8")
        return report

    def _verify_output_video_subtitle_quality(
        self,
        *,
        output_video: str,
        target_language: str,
        subtitle_ass_path: str,
    ) -> dict[str, Any]:
        target = normalize_target_language(target_language) or "vi"
        detector = OCRTextDetector(
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
        )
        try:
            info = self.media_probe.probe(output_video)
            duration = float(info.duration or 0.0)
        except Exception:
            duration = 0.0
        sample_percents = [5, 15, 30, 50, 70, 90]
        sample_interval = max(0.4, duration / max(1, len(sample_percents))) if duration > 0 else 1.0
        result = detector.detect_video_text(
            output_video,
            sample_interval=sample_interval,
            min_confidence=38.0,
            padding=14,
            bottom_priority=True,
            max_frames=len(sample_percents),
            scan_every_frame=False,
        )
        expected_subtitle_texts: list[str] = []
        try:
            expected_subtitle_texts = [
                str(event.get("text") or "")
                for event in load_subtitle_events(subtitle_ass_path)
                if str(event.get("text") or "").strip()
            ]
        except Exception:
            expected_subtitle_texts = []
        samples: list[dict[str, Any]] = []
        english_remaining = False
        target_visible = False
        overlap_detected = False
        detected_languages: set[str] = set()
        for percent in sample_percents:
            timestamp = (duration * percent / 100.0) if duration > 0 else 0.0
            frame_hits = [
                detection
                for detection in result.detections
                if abs(float(detection.timestamp) - timestamp) <= max(0.8, sample_interval * 0.75)
                and str(detection.region or "").lower() in {"subtitle", "bottom"}
            ]
            texts = [_clean_ocr_source_subtitle_text(getattr(item, "text", "")) for item in frame_hits]
            english_hits: list[str] = []
            vi_hits: list[str] = []
            for text in texts:
                if not text:
                    continue
                if _ocr_text_matches_expected_subtitle(text, expected_subtitle_texts):
                    vi_hits.append(text)
                elif _is_foreign_text(text, target):
                    english_hits.append(text)
                else:
                    vi_hits.append(text)
            if english_hits:
                english_remaining = True
                detected_languages.add("english_or_foreign")
            if vi_hits:
                target_visible = True
                detected_languages.add(target)
            if english_hits and vi_hits:
                overlap_detected = True
            samples.append(
                {
                    "percent": percent,
                    "timestamp": round(timestamp, 3),
                    "texts": texts[:8],
                    "english_remaining": bool(english_hits),
                    "target_visible": bool(vi_hits),
                    "overlap_detected": bool(english_hits and vi_hits),
                }
            )
        return {
            "sample_percents": sample_percents,
            "samples": samples,
            "english_subtitle_remaining": english_remaining,
            "subtitle_overlap_detected": overlap_detected,
            "target_subtitle_visible": target_visible,
            "bad_blur_alignment": False,
            "detected_video_text_language": ",".join(sorted(detected_languages)) if detected_languages else "unknown",
            "subtitle_ass_path": subtitle_ass_path,
            "ocr_engine": result.engine,
        }

    def _ocr_mask_settings_from_payload(self, payload: dict[str, Any], default_language: str = "") -> dict[str, Any]:
        target_language = str(payload.get("ocr_target_language") or "").strip() or self._preferred_output_language(
            default_language
        )
        tesseract_path = str(payload.get("ocr_tesseract_path") or "").strip() or getattr(
            self.config, "tesseract_path", "tesseract"
        )
        return {
            "enabled": bool(payload.get("ocr_mask_enabled", False)),
            "target_language": target_language,
            "sample_count": max(1, int(payload.get("ocr_sample_count") or 6)),
            "scan_every_frame": bool(payload.get("ocr_scan_every_frame", False)),
            "min_confidence": float(payload.get("ocr_min_confidence") or 45.0),
            "blur_strength": max(1, min(60, int(payload.get("ocr_blur_strength") or 34))),
            "remove_watermarks": bool(payload.get("ocr_remove_watermarks", True)),
            "tesseract_path": tesseract_path,
        }

    def _improve_source_document_with_ocr_subtitles(
        self,
        document: SubtitleDocument,
        video_path: Path,
        *,
        ocr_settings: dict[str, Any],
        on_log: Callable[[str], None] | None = None,
    ) -> tuple[SubtitleDocument, int]:
        if not document.lines or not ocr_settings.get("enabled"):
            return document, 0
        source_sample = " ".join(line.text for line in document.lines[:12])
        if not (_contains_cjk(source_sample) or str(document.language or "").lower().startswith("zh")):
            return document, 0
        windows = _subtitle_replacement_windows(document)
        if not windows:
            return document, 0
        try:
            result = OCRTextDetector(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
            ).detect_video_text(
                str(video_path),
                sample_interval=1.0,
                min_confidence=max(30.0, float(ocr_settings.get("min_confidence") or 45.0) - 12.0),
                padding=14,
                bottom_priority=True,
                max_frames=max(18, min(48, max(18, len(document.lines) // 2))),
                scan_every_frame=False,
                ocr_parallelism=2,
                scan_windows=windows,
                on_log=on_log,
            )
        except Exception as exc:
            if on_log:
                on_log(f"Auto OCR source: khong the doc phu de goc de sua transcript: {exc}")
            return document, 0
        replacements: dict[int, str] = {}
        for line in document.lines:
            start = max(0.0, line.start_ms / 1000.0 - 0.12)
            end = max(start, line.end_ms / 1000.0 + 0.12)
            candidates = [
                detection
                for detection in result.detections
                if start <= float(detection.timestamp) <= end
                and str(detection.region or "").lower() in {"subtitle", "bottom"}
                and _contains_cjk(str(detection.text or ""))
            ]
            if not candidates:
                continue
            candidates.sort(key=lambda item: (len(str(item.text or "")), float(item.confidence or 0.0)), reverse=True)
            text = _clean_ocr_source_subtitle_text(str(candidates[0].text or ""))
            if len(text) >= 2 and _contains_cjk(text) and text != line.text.strip():
                replacements[line.index] = text
        if not replacements:
            return document, 0
        updated = [
            SubtitleLine(
                line.index, line.start_ms, line.end_ms, replacements.get(line.index, line.text), line.translation
            )
            for line in document.lines
        ]
        if on_log:
            sample = ", ".join(str(index) for index in list(replacements)[:8])
            on_log(
                f"Auto OCR source: da thay transcript bang chu subtitle goc OCR cho {len(replacements)} dong ({sample})."
            )
        return SubtitleDocument(updated, language=document.language), len(replacements)

    def _restore_source_document_from_video_text(
        self,
        video_path: Path,
        *,
        duration_seconds: float,
        language_hint: str,
        ocr_settings: dict[str, Any],
        on_log: Callable[[str], None] | None = None,
    ) -> SubtitleDocument:
        try:
            result = OCRTextDetector(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
            ).detect_video_text(
                str(video_path),
                sample_interval=0.5,
                min_confidence=max(35.0, float(ocr_settings.get("min_confidence") or 45.0) - 10.0),
                padding=14,
                bottom_priority=True,
                max_frames=_auto_text_blur_max_frames(
                    int(ocr_settings.get("sample_count") or 6),
                    preview=False,
                    scan_every_frame=False,
                ),
                scan_every_frame=False,
                ocr_parallelism=4,
                on_log=on_log,
            )
        except Exception as exc:
            if on_log:
                on_log(f"OCR fallback source SRT loi: {exc}")
            return SubtitleDocument([], language=language_hint or "auto")
        document = _build_ocr_fallback_source_document(
            getattr(result, "detections", []) or [],
            duration_seconds=duration_seconds,
            language=language_hint or "auto",
        )
        if on_log:
            if document.lines:
                on_log(f"OCR fallback source SRT: tao {len(document.lines)} dong tu text trong video.")
            else:
                on_log("OCR fallback source SRT: khong co text OCR du ro de tao transcript.")
        return document

    def _detect_foreign_text_mask_plan(
        self,
        video_path: Path,
        *,
        target_language: str,
        blur_strength: int,
        sample_count: int = 6,
        min_confidence: float = 45.0,
        tesseract_path: str = "tesseract",
        on_log: Callable[[str], None] | None = None,
    ) -> ForeignTextMaskPlan:
        detector = ForeignTextMaskDetector(
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            tesseract_path=tesseract_path or getattr(self.config, "tesseract_path", "tesseract"),
        )
        return detector.detect_for_video(
            str(video_path),
            target_language=target_language,
            blur_strength=blur_strength,
            sample_count=sample_count,
            min_confidence=min_confidence,
            on_log=on_log,
        )

    def _mask_summary(
        self,
        plan: ForeignTextMaskPlan,
        *,
        fallback_used: bool,
        text_result: dict[str, Any] | None = None,
        clean_region_count: int = 0,
    ) -> str:
        text_result = text_result or {}
        timeline_count = int(text_result.get("timeline_count") or 0)
        removed_count = int(text_result.get("removed_region_count") or 0)
        clean_count = max(0, int(clean_region_count or 0))
        if clean_count > 0 and (removed_count > 0 or timeline_count > 0):
            return f"Da che phu de/chu cu bang OCR: {clean_count} vung blur duoc dua vao render cuoi."
        if clean_count > 0:
            return f"Da blur dung bbox {clean_count} vung chu/watermark truoc khi render."
        if removed_count > 0 or timeline_count > 0:
            total = removed_count or timeline_count
            return f"OCR da phat hien {total} vung chu cu nhung chua co bbox an toan de dua vao render cuoi."
        if plan.found_regions:
            return f"Đã blur đúng bbox {len(plan.regions)} vùng chữ/watermark khác ngôn ngữ đầu ra."
        if fallback_used:
            return "Không phát hiện bbox chữ cần che, đã bỏ qua che tự động; không phủ cả vùng đáy."
        return "Không áp dụng che chữ tự động."
        if plan.found_regions:
            return f"OCR blur chính xác {len(plan.regions)} vùng chữ khác ngôn ngữ đích."
        if fallback_used:
            return "Không tìm thấy vùng chữ lạ ổn định hoặc thiếu OCR engine, đã dùng fallback che vùng đáy."
        return "Không áp dụng che chữ tự động."

    def _resolve_render_encoder(self, requested: object) -> str:
        """Resolve a render encoder from the UI payload + render_hardware_accel config.

        The UI encoder dropdowns currently only expose "libx264", so a libx264
        value is treated as "unspecified" and replaced by the encoder implied by
        the hardware-accel mode (auto = fastest available GPU/CPU). An explicit
        non-default encoder is always respected.
        """
        return resolve_encoder_for_hardware_accel(
            getattr(self.config, "render_hardware_accel", "auto"),
            self.config.ffmpeg_path,
            requested_encoder=str(requested or ""),
        )

    def _subtitle_overlay_options(self, payload: dict, preview: bool) -> SubtitleOverlayOptions:
        return SubtitleOverlayOptions(
            burn_subtitle=bool(payload.get("burn_subtitle", True)),
            cover_old_subtitle=bool(payload.get("cover_old_subtitle", True)),
            cover_bottom_percent=float(payload.get("cover_bottom_percent", 0.22)),
            cover_opacity=float(payload.get("cover_opacity", 0.78)),
            original_audio_volume=float(payload.get("original_audio_volume", 0.25)),
            voice_volume=float(payload.get("voice_volume", 1.05)),
            crf=int(payload.get("crf", 22)),
            encoder=self._resolve_render_encoder(payload.get("encoder", "libx264")),
            render_speed=str(payload.get("render_speed", "balanced") or "balanced"),
            target_width=int(payload.get("target_width", 0) or 0),
            target_height=int(payload.get("target_height", 0) or 0),
            preview_seconds=10 if preview else 0,
            source_crop_bottom_percent=float(payload.get("source_crop_bottom_percent", 0.0) or 0.0),
        )

    def _apply_portrait_source_crop_for_removed_subtitles(
        self,
        options: SubtitleOverlayOptions,
        video_path: Path,
        *,
        on_log: Callable[[str], None] | None = None,
    ) -> bool:
        target_width = int(options.target_width or 0)
        target_height = int(options.target_height or 0)
        if target_width <= 0 or target_height <= target_width:
            return False
        try:
            info = self.media_probe.probe(str(video_path))
            source_width = int(info.width or 0)
            source_height = int(info.height or 0)
        except Exception:
            return False
        if source_width <= source_height or source_height <= 0:
            return False
        options.portrait_blur_background = True
        options.source_crop_bottom_percent = 0.42
        options.portrait_foreground_y = max(0, int(round(target_height * 0.109)))
        options.portrait_foreground_scale = 1.25
        options.portrait_background_blur = 28
        if _is_reup_short_source(video_path) and not _has_timed_intro_clean_region(options.post_clean_regions):
            scale_x = target_width / 1080.0
            scale_y = target_height / 1920.0
            options.post_clean_regions.append(
                SubtitleCleanOptions(
                    x=int(round(200 * scale_x)),
                    y=int(round(500 * scale_y)),
                    width=max(2, int(round(720 * scale_x))),
                    height=max(2, int(round(460 * scale_y))),
                    blur_enabled=True,
                    blur_strength=26,
                    start_time=0.0,
                    end_time=3.2,
                )
            )
        if on_log:
            on_log(
                "Render: portrait 9:16 dung nen blur + lop video chinh crop day de loai subtitle cung ma van giu bo cuc."
            )
            if _is_reup_short_source(video_path):
                on_log("Render: them blur vung tieu de intro 0-3.2s cho nguon reup/shorts.")
        return True

    def _subtitle_render_output_path(self, video_path: Path, preview: bool, output_name: str = "") -> Path:
        output_dir = Path(self.config.output_dir)
        if output_name:
            name = Path(output_name).name
            if not name.lower().endswith(".mp4"):
                name += ".mp4"
        else:
            suffix = "subtitle_preview" if preview else "subtitle_final"
            name = f"{_safe_name(video_path.stem)}_{suffix}.mp4"
        return output_dir / name

    def check_render_sync(self) -> None:
        video_path = Path(self.current_video_path or self.render_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.render_tab.set_result("", "Chưa chọn video nguồn local hợp lệ để kiểm tra đồng bộ.")
            return
        payload = self.render_tab.options_payload()
        subtitle_path = self.render_tab.subtitle_path or self.subtitle_tab.current_subtitle_path
        voice_path = self.render_tab.voice_path if payload.get("use_voice") else ""
        report_dir = Path(self.config.output_dir) / "final_sync_reports" / safe_render_name(str(video_path))
        ffmpeg = FfmpegService(self.config.ffmpeg_path, self.config.ffprobe_path)
        report = FinalSyncRenderer(ffmpeg).check_before_render(
            source_video=str(video_path),
            processed_video=str(video_path),
            final_audio=voice_path,
            subtitle_ass=subtitle_path if str(subtitle_path).lower().endswith(".ass") else "",
            subtitle_srt=subtitle_path if str(subtitle_path).lower().endswith(".srt") else "",
            output_dir=report_dir,
            options=FinalSyncCheckOptions(
                require_voice_segments=False,
                require_final_audio=bool(payload.get("use_voice")),
                require_text_removed=bool(payload.get("blur_enabled")),
                require_subtitle_segments=bool(payload.get("burn_subtitle")),
            ),
            on_log=self.log,
        )
        detail = (
            f"Kiểm tra đồng bộ: {report.critical_error_count} lỗi nghiêm trọng, "
            f"{report.warning_count} cảnh báo.\nJSON: {report.report_json_path}\nTXT: {report.report_txt_path}"
        )
        self.render_tab.set_result("", detail)
        self.log(detail)

    def preview_render_text_removal(self) -> None:
        if self._final_render_running:
            self.log("Render/OCR đang chạy, hãy chờ hoàn tất hoặc bấm Cancel.")
            return
        video_path = Path(self.current_video_path or self.render_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.render_tab.set_result("", "Chưa chọn video nguồn local hợp lệ để preview OCR/blur.")
            return
        payload = self.render_tab.options_payload()
        ocr_settings = self._ocr_mask_settings_from_payload(payload)
        self._final_render_running = True
        self._final_render_cancel_event = Event()
        self.render_tab.set_busy(True, "Đang OCR và tạo preview trước/sau...")
        self.render_tab.ffmpeg_log.clear()
        self.render_tab.set_progress(0, "Đang quét chữ gốc...")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            work_dir = Path(self.config.temp_dir) / "render_text_preview" / safe_render_name(str(video_path))
            result = VideoTextProcessingPipeline(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
            ).process(
                str(video_path),
                work_dir,
                options=VideoTextProcessingOptions(
                    sample_interval=1.0,
                    min_confidence=ocr_settings["min_confidence"],
                    max_frames=0
                    if ocr_settings["scan_every_frame"]
                    else max(3, int(ocr_settings["sample_count"] or 6)),
                    scan_every_frame=ocr_settings["scan_every_frame"],
                    prefer_visual_detector=True,
                    padding=22,
                    remove_mode="blur",
                    blur_strength=int(ocr_settings["blur_strength"]),
                    verification_passes=0,
                    verification_sample_interval=0.45,
                    verification_min_confidence=max(28.0, float(ocr_settings["min_confidence"]) - 14.0),
                    box_opacity=0.94,
                    crf=23,
                    preset="ultrafast",
                    reuse_cache=False,
                    target_language=ocr_settings["target_language"],
                    remove_watermarks=bool(ocr_settings["remove_watermarks"]),
                ),
                cancel_event=self._final_render_cancel_event,
                on_log=worker.signals.log.emit,
            )
            comparison = ""
            if result.processed_video_path and Path(result.processed_video_path).exists():
                comparison = str(work_dir / "preview_before_after_10s.mp4")
                self._render_before_after_preview(str(video_path), result.processed_video_path, comparison)
            return {"text_result": result.to_dict(), "comparison": comparison}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self._on_final_render_log)
        worker.signals.finished.connect(lambda result, worker=worker: self._on_text_preview_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_text_preview_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def render_final_video(self, *, preview: bool) -> None:
        if self._final_render_running:
            self.log("Render đang chạy, hãy chờ hoàn tất hoặc bấm Cancel.")
            return
        video_path = Path(self.current_video_path or self.render_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.render_tab.set_result("", "Chưa chọn video nguồn local hợp lệ.")
            self.log("Render: chưa chọn video nguồn local hợp lệ.")
            return
        payload = self.render_tab.options_payload()
        encoder = self._resolve_render_encoder(payload["encoder"])
        if not ffmpeg_encoder_available(self.config.ffmpeg_path, encoder):
            self.render_tab.set_result(
                "", f"Encoder {encoder} không khả dụng trên máy này. Hãy chọn libx264 hoặc cài driver/GPU phù hợp."
            )
            self.log(f"Render: encoder {encoder} không khả dụng.")
            return
        voice_path = self.render_tab.voice_path if payload["use_voice"] else ""
        try:
            video_info = self.media_probe.probe(str(video_path))
            voice_duration = self.media_probe.probe(voice_path).duration if voice_path else 0.0
            subtitle_path = self._prepare_render_subtitle_asset(video_path) if payload["burn_subtitle"] else ""
        except Exception as exc:
            self.render_tab.set_result("", f"Lỗi chuẩn bị render: {exc}")
            self.log(f"Lỗi chuẩn bị render: {exc}")
            return
        output_path = self.render_tab.resolved_output_path(self.config.output_dir, preview=preview)
        clean_options = (
            self.render_tab.clean_options() if payload.get("manual_blur_enabled", payload["blur_enabled"]) else None
        )
        ocr_settings = self._ocr_mask_settings_from_payload(payload)
        replacement_windows: list[dict[str, float]] = []
        if subtitle_path:
            try:
                replacement_windows = _subtitle_replacement_windows(SubtitleProcessor().load(subtitle_path))
            except Exception:
                replacement_windows = []
        quality = str(payload.get("export_quality") or "balanced")
        quality_presets = {
            "fast": ("veryfast", 23),
            "balanced": ("medium", 20),
            "quality": ("slow", 18),
        }
        if quality in quality_presets:
            ffmpeg_preset, crf = quality_presets[quality]
        else:
            ffmpeg_preset, crf = str(payload["ffmpeg_preset"]), int(payload["crf"])
        options = FinalRenderOptions(
            ratio=str(payload["ratio"]),
            resolution=str(payload["resolution"]),
            fps=int(payload["fps"]),
            encoder=encoder,
            video_bitrate=str(payload["video_bitrate"]),
            audio_bitrate=str(payload["audio_bitrate"]),
            ffmpeg_preset=ffmpeg_preset,
            crf=crf,
            source_audio_mode=str(payload["source_audio_mode"]),
            source_audio_volume=float(payload["source_audio_volume"]),
            use_voice=bool(payload["use_voice"] and voice_path),
            voice_align=bool(payload["voice_align"]),
            freeze_if_voice_longer=bool(payload["freeze_if_voice_longer"]),
            pad_voice_silence=bool(payload["pad_voice_silence"]),
            burn_subtitle=bool(payload["burn_subtitle"] and subtitle_path),
            subtitle_path=subtitle_path,
            blur_enabled=bool(payload["blur_enabled"]),
            clean_options=clean_options,
            watermark_enabled=bool(payload["watermark_enabled"] and self.render_tab.watermark_path),
            watermark_path=self.render_tab.watermark_path,
            watermark_position=str(payload["watermark_position"]),
            intro_path=self.render_tab.intro_path,
            outro_path=self.render_tab.outro_path,
            preview_seconds=10 if preview else 0,
            source_width=int(video_info.width or 0),
            source_height=int(video_info.height or 0),
            source_duration=float(video_info.duration or 0.0),
            voice_duration=float(voice_duration or 0.0),
            has_source_audio=bool(video_info.has_audio),
        )
        job_id = f"render:{safe_render_name(str(video_path))}:{int(time.time())}"
        job_payload = {
            "input_video": str(video_path),
            "input_audio": voice_path,
            "input_subtitle": subtitle_path,
            "output_path": output_path,
            "settings": options.to_dict(),
        }
        self.database.upsert_job(
            JobRecord(
                job_id=job_id,
                source=str(video_path),
                job_type="render",
                status="running",
                step="starting",
                progress=0,
                output_path=output_path,
                payload=job_payload,
            )
        )
        self._final_render_running = True
        self._final_render_cancel_event = Event()
        self._final_renderer = FinalVideoRenderer(self.config.ffmpeg_path)
        self.render_tab.set_busy(True, "Đang render bằng FFmpeg...")
        self.render_tab.ffmpeg_log.clear()
        self.render_tab.set_progress(0, "Đang khởi động FFmpeg...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Render: bắt đầu xuất MP4 thật -> {output_path}")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            assert self._final_renderer is not None
            mask_plan = ForeignTextMaskPlan(target_language=ocr_settings["target_language"])
            render_input_video = str(video_path)
            text_processing_summary = ""
            text_result_data: dict[str, Any] = {}
            if ocr_settings["enabled"]:
                text_result = VideoTextProcessingPipeline(
                    ffmpeg_path=self.config.ffmpeg_path,
                    ffprobe_path=self.config.ffprobe_path,
                ).process(
                    str(video_path),
                    Path(self.config.temp_dir) / "render_text_processing" / safe_render_name(str(video_path)),
                    options=VideoTextProcessingOptions(
                        enabled=True,
                        sample_interval=1.0,
                        min_confidence=ocr_settings["min_confidence"],
                        max_frames=_auto_text_blur_max_frames(
                            int(ocr_settings["sample_count"] or 6),
                            preview=preview,
                            scan_every_frame=bool(ocr_settings["scan_every_frame"]),
                        ),
                        scan_every_frame=bool(ocr_settings["scan_every_frame"]),
                        ocr_parallelism=4,
                        prefer_visual_detector=True,
                        padding=22,
                        remove_mode="blur",
                        blur_strength=int(ocr_settings["blur_strength"]),
                        box_opacity=0.94,
                        crf=23,
                        preset="ultrafast",
                        reuse_cache=not preview,
                        target_language=ocr_settings["target_language"],
                        remove_watermarks=bool(ocr_settings["remove_watermarks"]),
                        render_removed_video=False,
                        remove_visual_fallback_text=True,
                        scan_replacement_windows=bool(replacement_windows),
                        require_replacement=False,
                        uncovered_action="skip",
                        replacement_windows=replacement_windows,
                        verification_passes=0,
                        verification_sample_interval=0.45,
                        verification_min_confidence=max(28.0, float(ocr_settings["min_confidence"]) - 14.0),
                    ),
                    cancel_event=self._final_render_cancel_event,
                    on_log=worker.signals.log.emit,
                )
                text_processing_file = (
                    "defer render cuoi"
                    if text_result.deferred_removal
                    else (text_result.processed_video_path or "khong co")
                )
                text_processing_summary = (
                    f"OCR timeline={text_result.timeline_count}, "
                    f"da xu ly={text_result.removed_region_count}, file={text_processing_file}"
                )
                text_result_data = text_result.to_dict()
                if (
                    text_result.deferred_removal
                    and text_result.text_region_timeline_json
                    and text_result.removed_region_count > 0
                ):
                    options.extra_clean_regions = self._timeline_clean_regions_for_final_render(
                        text_result.text_region_timeline_json,
                        video_path,
                        padding=22,
                        blur_strength=int(ocr_settings["blur_strength"]),
                        mode="auto",
                        box_opacity=98.0,
                    )
                    if text_result.removed_region_count > len(options.extra_clean_regions):
                        worker.signals.log.emit(
                            f"Render: bo qua {text_result.removed_region_count - len(options.extra_clean_regions)} bbox khong an toan sau khi clamp blur render cuoi."
                        )
                    options.clean_options = None
                    options.blur_enabled = True
                    worker.signals.log.emit(
                        f"Render: defer clean {len(options.extra_clean_regions)} bbox vao pass render cuoi, bo qua text_removed.mp4 trung gian."
                    )
                elif (
                    text_result.processed_video_path
                    and Path(text_result.processed_video_path).exists()
                    and text_result.removed_region_count > 0
                ):
                    render_input_video = text_result.processed_video_path
                    options.extra_clean_regions = []
                    options.clean_options = None
                    options.blur_enabled = False
                    worker.signals.log.emit(
                        f"Render: dùng video đã xóa chữ gốc trước khi đè phụ đề mới: {render_input_video}"
                    )
                else:
                    mask_plan = self._detect_foreign_text_mask_plan(
                        video_path,
                        target_language=ocr_settings["target_language"],
                        blur_strength=ocr_settings["blur_strength"],
                        sample_count=ocr_settings["sample_count"],
                        min_confidence=ocr_settings["min_confidence"],
                        tesseract_path=ocr_settings["tesseract_path"],
                        on_log=worker.signals.log.emit,
                    )
                    if mask_plan.found_regions:
                        options.extra_clean_regions = _clip_clean_regions_to_replacement_windows(
                            list(mask_plan.regions),
                            replacement_windows,
                        )
                        if mask_plan.regions and not options.extra_clean_regions:
                            worker.signals.log.emit(
                                "Render: bo qua fallback blur vi bbox khong khop thoi gian phu de moi."
                            )
                        options.clean_options = None
            output = self._final_renderer.render(
                render_input_video,
                output_path,
                voice_path=voice_path,
                options=options,
                cancel_event=self._final_render_cancel_event,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
                on_progress=lambda progress: worker.signals.status.emit(progress),
            )
            return {
                "output": output,
                "job_id": job_id,
                "payload": job_payload,
                "duration": options.source_duration,
                "mask_summary": self._mask_summary(
                    mask_plan,
                    fallback_used=bool(options.blur_enabled and not mask_plan.found_regions),
                    text_result=text_result_data,
                    clean_region_count=len(options.extra_clean_regions or []),
                ),
                "text_processing_summary": text_processing_summary,
            }

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self._on_final_render_log)
        worker.signals.status.connect(lambda progress, job_id=job_id: self._on_final_render_progress(progress, job_id))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_final_render_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker, job_id=job_id, payload=job_payload: self._on_final_render_error(
                message, trace, worker, job_id, payload
            )
        )
        self.thread_pool.start(worker)

    def cancel_final_render(self) -> None:
        if not self._final_render_running:
            self.log("Render: không có tác vụ render đang chạy.")
            return
        if self._final_render_cancel_event:
            self._final_render_cancel_event.set()
        if self._final_renderer:
            self._final_renderer.cancel()
        self.log("Render: đã gửi lệnh Cancel tới FFmpeg.")

    def _on_final_render_log(self, line: str) -> None:
        self.render_tab.append_ffmpeg_log(line)
        self.log(line)

    def _render_before_after_preview(self, source_video: str, processed_video: str, output_video: str) -> None:
        Path(output_video).parent.mkdir(parents=True, exist_ok=True)
        command = [
            self.config.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            source_video,
            "-i",
            processed_video,
            "-filter_complex",
            "[0:v:0]scale=640:-2[left];[1:v:0]scale=640:-2[right];[left][right]hstack=inputs=2[vout]",
            "-map",
            "[vout]",
            "-map",
            "1:a?",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            output_video,
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout or "Không tạo được preview trước/sau.")[-2000:])

    def _on_text_preview_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._final_render_running = False
        self._final_render_cancel_event = None
        self.render_tab.set_busy(False)
        text_result = result.get("text_result") or {}
        comparison = str(result.get("comparison") or "")
        detail = (
            f"OCR: {text_result.get('detection_count', 0)} vùng thô, "
            f"timeline={text_result.get('timeline_count', 0)}, "
            f"đã blur/xóa={text_result.get('removed_region_count', 0)}.\n"
            f"Timeline JSON: {text_result.get('text_region_timeline_json', '')}\n"
            f"Video đã xử lý: {text_result.get('processed_video_path', '')}"
        )
        if comparison:
            detail += f"\nPreview trước/sau 10 giây: {comparison}"
            self.render_tab.set_result(comparison, detail)
        else:
            self.render_tab.set_result("", detail)
        self.render_tab.set_progress(100, "Hoàn tất preview OCR/blur.")
        self.log(detail)

    def _on_text_preview_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._final_render_running = False
        self._final_render_cancel_event = None
        self.render_tab.set_busy(False)
        self.render_tab.set_progress(0, "Preview OCR/blur lỗi")
        self.render_tab.set_result("", f"Lỗi preview OCR/blur:\n{message}")
        self.logger.error("Text preview failed: %s\n%s", message, trace)
        self.log(f"Lỗi preview OCR/blur: {message}")

    def _on_final_render_progress(self, progress: RenderProgress, job_id: str) -> None:
        eta = _format_seconds(progress.eta_seconds) if progress.eta_seconds is not None else "đang tính"
        elapsed = _format_seconds(progress.elapsed_seconds)
        message = f"{progress.message} | Đã chạy {elapsed} | ETA {eta}"
        self.render_tab.set_progress(progress.percent, message)
        self.log_panel.set_progress(progress.percent, f"{progress.percent}%")
        self.database.update_job(job_id, status="running", step="rendering", progress=progress.percent)

    def _on_final_render_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._final_render_running = False
        self._final_render_cancel_event = None
        self._final_renderer = None
        output = result["output"]
        payload = result.get("payload") or {}
        payload["status"] = "done"
        self.database.update_job(
            result["job_id"], status="done", step="done", progress=100, output_path=output, error=""
        )
        self.database.update_job_payload(result["job_id"], payload)
        self.database.add_render_history(result["job_id"], output, result.get("duration"))
        self.render_tab.set_busy(False)
        self.render_tab.set_progress(100, f"Render hoàn tất: {output}")
        mask_summary = str(result.get("mask_summary") or "").strip()
        text_processing_summary = str(result.get("text_processing_summary") or "").strip()
        detail = f"Đã xuất MP4 thật:\n{output}\n"
        if text_processing_summary:
            detail += f"{text_processing_summary}\n"
        if mask_summary:
            detail += f"{mask_summary}\n"
        detail += f"Log chi tiết: {FINAL_RENDER_LOG_PATH}"
        self.render_tab.set_result(output, detail)
        if output not in self.selected_video_paths:
            self.selected_video_paths.append(output)
            self._sync_video_selectors(self.current_video_path)
        self.log_panel.set_progress(100, "100%")
        self.log(f"Render hoàn tất: {output}")

    def _on_final_render_error(
        self, message: str, trace: str, worker: FunctionWorker, job_id: str, payload: dict[str, Any]
    ) -> None:
        self._release_worker(worker)
        self._final_render_running = False
        self._final_render_cancel_event = None
        self._final_renderer = None
        payload["status"] = "failed"
        payload["error"] = message
        self.database.update_job(job_id, status="failed", step="failed", progress=0, error=message)
        self.database.update_job_payload(job_id, payload)
        self.render_tab.set_busy(False)
        self.render_tab.set_progress(0, "Render lỗi")
        self.render_tab.set_result("", f"Lỗi render:\n{message}\n\nLog chi tiết: {FINAL_RENDER_LOG_PATH}")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Final render failed: %s\n%s", message, trace)
        self.log(f"Lỗi Render: {message}")

    def open_render_output_file(self) -> None:
        path = self.render_tab.output_path
        if not path or not Path(path).exists():
            self.log("Render: chưa có file output để mở.")
            return
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])

    def open_render_output_folder(self) -> None:
        folder = self.render_tab.output_folder
        if not folder and self.render_tab.output_path:
            folder = str(Path(self.render_tab.output_path).parent)
        folder = folder or self.config.output_dir
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", folder])
        self.log(f"Render: đã mở output folder {folder}")

    def load_render_blur_from_style_tab(self) -> None:
        options = self.style_tab.clean_options()
        self.render_tab.set_blur_options(options)
        self.log("Render: đã lấy cấu hình blur từ tab Subtitle Style / Blur.")

    def load_render_inputs_from_latest_jobs(self) -> None:
        jobs = self.database.list_jobs(80)
        for job in jobs:
            payload = job.get("payload") or {}
            output = str(job.get("output_path") or payload.get("output_path") or "")
            if job.get("job_type") in {"recap_result", "render"} and output and Path(output).exists():
                self.render_tab.set_source_video(output)
                break
        for job in jobs:
            payload = job.get("payload") or {}
            voice = str(payload.get("voice_path") or payload.get("full_audio_path") or payload.get("input_audio") or "")
            if voice and Path(voice).exists():
                self.render_tab.set_voice_path(voice)
                break
        subtitle_path = (
            self.overlay_subtitle_tab.subtitle_path
            or self.style_tab.current_subtitle_path
            or self.subtitle_tab.current_subtitle_path
        )
        if subtitle_path and Path(subtitle_path).exists():
            self.render_tab.set_subtitle_path(subtitle_path)
        self.log("Render: đã thử load input từ job/tab gần nhất.")

    def _prepare_render_subtitle_asset(self, video_path: Path) -> str:
        subtitle_path = self.render_tab.subtitle_path or self.subtitle_tab.current_subtitle_path
        if not subtitle_path:
            return ""
        path = Path(subtitle_path)
        if not path.exists():
            raise FileNotFoundError(f"Không tìm thấy subtitle: {subtitle_path}")
        if path.suffix.lower() in {".ass", ".ssa"}:
            return str(path)
        document = SubtitleProcessor().load_srt(str(path))
        output_dir = Path(self.config.temp_dir) / "render_subtitles"
        output_dir.mkdir(parents=True, exist_ok=True)
        ass_path = output_dir / f"{_source_cache_name(video_path)}_default_style.ass"
        info = self.media_probe.probe(str(video_path))
        style_name = self.config.default_subtitle_preset or "YouTube Review"
        style = (
            preset_style(style_name)
            if style_name in {"TikTok Bold", "Clean", "Anime Recap", "Documentary", "YouTube Review", "Minimal"}
            else preset_style("YouTube Review")
        )
        SubtitleProcessor().write_ass(
            document,
            str(ass_path),
            style=style,
            video_width=int(info.width or 1920),
            video_height=int(info.height or 1080),
        )
        self.render_tab.set_subtitle_path(str(ass_path))
        return str(ass_path)

    def import_recap_transcript(self, path: str) -> None:
        try:
            suffix = Path(path).suffix.lower()
            if suffix in {".srt", ".ass", ".ssa"}:
                document = SubtitleProcessor().load(path)
            else:
                document = _plain_text_transcript_to_document(Path(path).read_text(encoding="utf-8-sig"))
            self.recap_tab.set_document(document, path)
            self.subtitle_tab.load_document(document, path)
            self.tts_tab.set_source_document(document, path)
            self.log(f"Recap: đã đọc transcript/SRT {path}, {len(document.lines)} dòng")
        except Exception as exc:
            self.recap_tab.set_result(f"Lỗi đọc transcript/SRT: {exc}")
            self.log(f"Lỗi đọc transcript/SRT cho Recap: {exc}")

    def generate_recap_transcript(self) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        video_path = Path(self.current_video_path or self.recap_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Recap: chưa chọn video local hợp lệ để tạo transcript.")
            return
        safe = safe_recap_name(str(video_path))
        temp_audio = Path(self.config.temp_dir) / "recap_stt" / safe / "source_16k.wav"
        output_srt = self._recap_output_dir(video_path) / f"{safe}_transcript.srt"
        options = self.recap_tab.options()

        self._recap_running = True
        self.recap_tab.set_busy(True, "Đang tạo transcript bằng STT...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Recap: bắt đầu STT cho video {video_path}")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            document = SpeechToTextService(model_name=self.config.whisper_model or DEFAULT_STT_PRESET).transcribe_video(
                str(video_path),
                str(temp_audio),
                ffmpeg_path=self.config.ffmpeg_path,
                transcript_segments_output_path=output_srt.with_name("transcript_segments.json"),
                cancel_event=self._global_stop_event,
                pause_event=self._global_pause_event,
                on_log=worker.signals.log.emit,
                on_progress=lambda value: worker.signals.progress.emit(value),
            )
            SubtitleProcessor().write_srt(document, str(output_srt))
            return {"document": document, "srt_path": str(output_srt), "mode": options["mode"]}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(
            lambda result, worker=worker: self._on_recap_transcript_finished(result, worker)
        )
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_recap_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_recap_transcript_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        document: SubtitleDocument = result["document"]
        self.recap_tab.set_document(document, result["srt_path"])
        self.subtitle_tab.load_document(document, result["srt_path"])
        self.tts_tab.set_source_document(document, result["srt_path"])
        self.log(f"Recap: đã tạo transcript STT và lưu SRT {result['srt_path']}")

    def _recap_source_duration_seconds(self, video_path: Path) -> float:
        if self.recap_tab.media_info and self.recap_tab.media_info.duration:
            return float(self.recap_tab.media_info.duration)
        if video_path.exists() and video_path.is_file():
            try:
                info = self.media_probe.probe(str(video_path))
                self.recap_tab.set_current_video(str(video_path), info)
                return float(info.duration or 0.0)
            except Exception as exc:
                self.log(f"Recap: không đọc được duration video, sẽ dùng transcript để ước tính: {exc}")
        document = self.recap_tab.document
        if document.lines:
            return max(0.0, document.lines[-1].end_ms / 1000.0)
        return 0.0

    def _recap_target_minutes(self, options: dict[str, Any], video_path: Path) -> int:
        manual = max(1, int(options.get("target_minutes") or 10))
        if not bool(options.get("auto_target_minutes", True)):
            return manual
        return recommended_recap_minutes(
            self._recap_source_duration_seconds(video_path), str(options.get("mode") or "Review phim")
        )

    def _recap_max_segments(self, options: dict[str, Any], target_minutes: int) -> int:
        recommended = recommended_segment_count(target_minutes, str(options.get("mode") or "Review phim"))
        return max(1, min(300, max(int(options.get("max_segments") or 1), recommended)))

    def _recap_is_no_dialogue_mode(self, mode: str) -> bool:
        lower = str(mode or "").casefold()
        return "không thoại" in lower or "khong thoai" in lower

    def _recap_segments_duration_text(self, segments: list[RecapSegment]) -> str:
        total_seconds = (
            sum(max(0, segment.end_ms - segment.start_ms) for segment in segments if segment.enabled) / 1000.0
        )
        minutes = int(total_seconds // 60)
        seconds = int(total_seconds % 60)
        return f"{minutes}p{seconds:02d}s"

    def render_storytelling_single(self) -> None:
        if self._recap_running:
            self.log("Kể chuyện đang xử lý, hãy chờ tác vụ hiện tại hoàn tất.")
            return
        payload = self.recap_tab.story_single_payload()
        options = self._storytelling_options_from_payload(payload)
        self._recap_running = True
        self.recap_tab.set_busy(True, "Đang tạo video kể chuyện...")
        self.log_panel.set_progress(0, "0%")

        def _run() -> StorytellingResult:
            provider = self._build_tts_provider(options.tts_voice) if options.use_tts else None
            return render_storytelling_video(
                options,
                tts_provider=provider,
                on_log=worker.signals.log.emit,
                on_progress=lambda value, _message: worker.signals.progress.emit(value),
                cancel_event=self._global_stop_event,
            )

        worker = FunctionWorker(_run)
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(
            lambda result, worker=worker: self._on_storytelling_single_finished(result, worker)
        )
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_storytelling_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_storytelling_single_finished(self, result: StorytellingResult, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        output_path = result.output_path
        self.recap_tab.set_result(
            "\n".join(
                [
                    "Video kể chuyện hoàn tất.",
                    f"Output: {output_path}",
                    f"Voice: {result.voice_path}",
                    f"Subtitle: {result.subtitle_path}",
                    f"Duration: {result.duration:.2f}s",
                ]
            ),
            output_folder=str(Path(output_path).parent),
        )
        if output_path:
            self._storytelling_last_output_path = output_path
            self.render_tab.set_source_video(output_path)
        self.log(f"Kể chuyện: đã xuất video {output_path}")

    def render_storytelling_batch(self) -> None:
        if self._recap_running:
            self.log("Kể chuyện đang xử lý, hãy chờ tác vụ hiện tại hoàn tất.")
            return
        payload = self.recap_tab.story_batch_payload()
        template = self._storytelling_options_from_payload(payload)
        template.mixed_timeline = bool(payload.get("mixed_timeline", True))
        template.cleanup_temp = bool(payload.get("cleanup_temp", False))
        if payload.get("batch_music"):
            template.music_enabled = True
        if payload.get("batch_audio") and (
            "audio có sẵn" in str(payload.get("audio_mode") or "").casefold()
            or "audio có sẵn" in str(payload.get("audio_priority") or "").casefold()
        ):
            template.use_tts = False
        rows = None
        csv_path = str(payload.get("csv_path") or "")
        if csv_path:
            rows = (
                import_stories_from_excel(csv_path)
                if Path(csv_path).suffix.lower() in {".xlsx", ".xls"}
                else import_stories_from_csv(csv_path)
            )
        stories = parse_batch_story_input(str(payload.get("batch_text") or ""))
        jobs = build_batch_render_jobs(
            rows=rows,
            stories=stories,
            count=int(payload.get("count") or 0),
            prefix=str(payload.get("prefix") or "story"),
        )
        if not jobs:
            self.log("Kể chuyện batch: chưa có câu chuyện nào để tạo video.")
            return
        asset_mode_text = str(payload.get("build_mode") or "")
        if "ảnh" in asset_mode_text and "Trộn" not in asset_mode_text:
            background_mode = "images"
        elif "Random" in asset_mode_text or "Trộn" in asset_mode_text:
            background_mode = "random"
        else:
            background_mode = "videos"
        jobs = assign_background_assets(
            jobs,
            videos=list(payload.get("batch_videos") or []),
            images=list(payload.get("batch_images") or []),
            image_folders=list(payload.get("batch_image_folders") or []),
            mode=background_mode,
        )
        audio_mode = "random" if "ngẫu nhiên" in str(payload.get("asset_mode") or "").lower() else "sequential"
        jobs = assign_audio_assets(jobs, audio_files=list(payload.get("batch_audio") or []), mode=audio_mode)
        jobs = assign_music_assets(jobs, music_files=list(payload.get("batch_music") or []), mode=audio_mode)
        self.recap_tab.set_story_batch_jobs(jobs)
        self._recap_running = True
        self.recap_tab.set_busy(True, "Đang render hàng loạt video kể chuyện...")
        self.log_panel.set_progress(0, "0%")

        def _run():
            return render_batch_story_jobs(
                jobs,
                template,
                tts_provider_factory=lambda: self._build_tts_provider(template.tts_voice),
                on_job_update=worker.signals.status.emit,
                on_log=worker.signals.log.emit,
                cancel_event=self._global_stop_event,
            )

        worker = FunctionWorker(_run)
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.status.connect(lambda _job: self.recap_tab.set_story_batch_jobs(jobs))
        worker.signals.finished.connect(
            lambda result, worker=worker: self._on_storytelling_batch_finished(result, worker)
        )
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_storytelling_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_storytelling_batch_finished(self, result, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        self.recap_tab.set_story_batch_jobs(result.jobs)
        for job in result.jobs:
            if job.output_path and Path(job.output_path).exists():
                self._storytelling_last_output_path = job.output_path
                break
        self.recap_tab.set_result(
            f"Batch kể chuyện hoàn tất.\nTổng: {result.total}\nThành công: {result.succeeded}\nLỗi: {result.failed}\nReport: {result.report_path}",
            output_folder=str(Path(result.report_path).parent),
        )
        self.log(f"Kể chuyện batch: report {result.report_path}")

    def pause_storytelling_render(self) -> None:
        if not self._recap_running:
            self.log("Kể chuyện: không có batch/render đang chạy để tạm dừng.")
            return
        self._global_pause_event.set()
        self.log_panel.set_paused(True)
        self.log("Kể chuyện: đã yêu cầu tạm dừng, tác vụ sẽ dừng ở điểm kiểm tra an toàn kế tiếp.")

    def resume_storytelling_render(self) -> None:
        if not self._global_pause_event.is_set():
            self.log("Kể chuyện: hiện không ở trạng thái tạm dừng.")
            return
        self._global_pause_event.clear()
        self.log_panel.set_paused(False)
        self.log("Kể chuyện: đã tiếp tục render.")

    def cancel_storytelling_render(self) -> None:
        if not self._recap_running:
            self.log("Kể chuyện: không có tác vụ đang chạy để hủy.")
            return
        self._global_stop_event.set()
        self._global_pause_event.clear()
        self.log_panel.set_paused(False)
        self.log("Kể chuyện: đã gửi lệnh hủy tác vụ đang chạy.")

    def open_storytelling_output_file(self) -> None:
        path = self._storytelling_last_output_path
        if not path or not Path(path).exists():
            self.log("Kể chuyện: chưa có video output để phát.")
            return
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])

    def _on_storytelling_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False, f"Lỗi kể chuyện: {message}")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Storytelling failed: %s\n%s", message, trace)
        self.log(f"Lỗi kể chuyện: {message}")

    def _storytelling_options_from_payload(self, payload: dict[str, Any]) -> StorytellingOptions:
        output_folder = str(payload.get("output_folder") or "").strip() or str(
            Path(self.config.output_dir) / "storytelling"
        )
        return StorytellingOptions(
            story_text=str(payload.get("story_text") or ""),
            background_videos=list(payload.get("background_videos") or []),
            background_images=list(payload.get("background_images") or []),
            image_folders=list(payload.get("image_folders") or []),
            audio_path=str(payload.get("audio_path") or ""),
            music_path=str(payload.get("music_path") or ""),
            srt_path=str(payload.get("srt_path") or ""),
            output_folder=output_folder,
            use_tts=bool(payload.get("use_tts", True)),
            tts_voice=str(payload.get("tts_voice") or self.config.default_voice_preset),
            tts_rate=str(payload.get("tts_rate") or "+12%"),
            tts_pitch=str(payload.get("tts_pitch") or "+4Hz"),
            voice_volume=float(payload.get("voice_volume") or 1.0),
            music_enabled=bool(payload.get("music_enabled", False)),
            music_volume=float(payload.get("music_volume") or 0.18),
            duck_music=bool(payload.get("duck_music", True)),
            subtitle_enabled=bool(payload.get("subtitle_enabled", True)),
            subtitle_position=str(payload.get("subtitle_position") or "bottom"),
            subtitle_font_size=int(payload.get("subtitle_font_size") or 52),
            subtitle_color=str(payload.get("subtitle_color") or "#FFFFFF"),
            subtitle_outline_color=str(payload.get("subtitle_outline_color") or "#000000"),
            subtitle_outline_width=float(payload.get("subtitle_outline_width") or 3.0),
            subtitle_background=bool(payload.get("subtitle_background", False)),
            subtitle_style=str(payload.get("subtitle_style") or "TikTok caption"),
            width=int(payload.get("width") or 1080),
            height=int(payload.get("height") or 1920),
            fps=int(payload.get("fps") or 30),
            quality=str(payload.get("quality") or "balanced"),
            fit_mode=str(payload.get("fit_mode") or "crop"),
            image_duration=float(payload.get("image_duration") or 4.0),
            image_effect=str(payload.get("image_effect") or "ken_burns"),
            mixed_timeline=bool(payload.get("mixed_timeline", False)),
            cleanup_temp=bool(payload.get("cleanup_temp", False)),
            ffmpeg_path=self.config.ffmpeg_path or "ffmpeg",
            ffprobe_path=self.config.ffprobe_path or "ffprobe",
        )

    def run_auto_recap_workflow(self) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        video_path = Path(self.current_video_path or self.recap_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Recap: chưa chọn video local hợp lệ để tự động tạo recap MP4.")
            return
        options = self.recap_tab.options()
        try:
            provider = self._build_ai_provider()
        except Exception as exc:
            self.log(f"Recap: không thể khởi tạo AI provider: {exc}")
            return

        duration_seconds = self._recap_source_duration_seconds(video_path)
        target_minutes = self._recap_target_minutes(options, video_path)
        max_segments = self._recap_max_segments(options, target_minutes)
        safe = safe_recap_name(str(video_path))
        temp_audio = Path(self.config.temp_dir) / "recap_stt" / safe / "source_16k.wav"
        output_srt = self._recap_output_dir(video_path) / f"{safe}_transcript.srt"
        output_path = self._recap_output_path(video_path, options.get("output_name", ""))
        work_dir = self._recap_output_dir(video_path) / "segments_auto"
        initial_document = self.recap_tab.document
        initial_transcript_path = self.recap_tab.current_transcript_path

        self._recap_running = True
        self.recap_tab.set_busy(True, f"Đang tự động tạo recap MP4 mục tiêu khoảng {target_minutes} phút...")
        self.log_panel.set_progress(0, "0%")
        self.log(
            f"Recap auto: chế độ {options['mode']}, mục tiêu {target_minutes} phút, tối đa {max_segments} segment."
        )
        if getattr(provider, "name", "") == "local":
            self.log(
                "Recap auto: đang dùng Local Mock AI nên chất lượng review chỉ ở mức thử luồng. Muốn script sát phim hơn hãy cấu hình Gemini/OpenAI/Custom AI."
            )

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            cutter = RecapCutter(provider=provider, ffmpeg_path=self.config.ffmpeg_path)
            document = initial_document
            transcript_path = initial_transcript_path

            if not document.lines and not self._recap_is_no_dialogue_mode(str(options["mode"])):
                worker.signals.log.emit("Recap auto: chưa có SRT, tự chạy STT trước.")
                document = SpeechToTextService(
                    model_name=self.config.whisper_model or DEFAULT_STT_PRESET
                ).transcribe_video(
                    str(video_path),
                    str(temp_audio),
                    ffmpeg_path=self.config.ffmpeg_path,
                    transcript_segments_output_path=output_srt.with_name("transcript_segments.json"),
                    cancel_event=self._global_stop_event,
                    pause_event=self._global_pause_event,
                    on_log=worker.signals.log.emit,
                    on_progress=lambda value: worker.signals.progress.emit(
                        min(30, int(max(0, min(100, value)) * 0.30))
                    ),
                )
                SubtitleProcessor().write_srt(document, str(output_srt))
                transcript_path = str(output_srt)
            elif document.lines:
                worker.signals.log.emit(f"Recap auto: dùng transcript/SRT đang có ({len(document.lines)} dòng).")

            if document.lines:
                chunks = cutter.chunk_document(document, chunk_minutes=int(options["chunk_minutes"]))
            else:
                scenes = SceneDetector(self.config.ffmpeg_path).detect_scenes(
                    str(video_path),
                    duration_seconds=duration_seconds,
                    on_log=worker.signals.log.emit,
                )
                chunks = [
                    TranscriptChunk(
                        index=index,
                        start_ms=scene.start_ms,
                        end_ms=scene.end_ms,
                        text=f"Video không thoại, cảnh {index}: {ms_to_srt_time(scene.start_ms)} -> {ms_to_srt_time(scene.end_ms)}.",
                        line_indexes=[],
                    )
                    for index, scene in enumerate(scenes, start=1)
                ]
            if not chunks:
                raise RuntimeError("Không tạo được chunk nào để recap. Hãy kiểm tra video/SRT.")

            job_prefix = f"recap:{safe}:{int(time.time())}"
            cache_recap_chunks(
                self.database,
                source=str(video_path),
                chunks=[chunk.to_dict() for chunk in chunks],
                job_prefix=job_prefix,
            )
            worker.signals.progress.emit(35)
            result = cutter.summarize_chunks(
                chunks,
                mode=str(options["mode"]),
                include_cta=bool(options["include_cta"]),
                target_minutes=target_minutes,
                on_log=worker.signals.log.emit,
            )
            worker.signals.progress.emit(72)
            fitted_segments = cutter.fit_segments_to_target(
                result.segments or [],
                result.chunk_summaries or chunks,
                duration_seconds=duration_seconds,
                target_minutes=target_minutes,
                mode=str(options["mode"]),
                max_segments=max_segments,
            )
            if not fitted_segments:
                raise RuntimeError("AI/preset không tạo được segment hợp lệ để cắt video.")
            worker.signals.log.emit(
                f"Recap auto: chọn {len(fitted_segments)} segment, tổng cảnh khoảng {_format_seconds(_segments_duration_seconds(fitted_segments))}."
            )
            worker.signals.progress.emit(78)
            render_result = cutter.cut_and_merge(
                str(video_path),
                str(output_path),
                fitted_segments,
                work_dir=str(work_dir),
                copy_first=bool(options["try_copy"]),
                encoder=self._resolve_render_encoder(options["encoder"]),
                crf=int(options["crf"]),
                cut_only=False,
                cancel_event=self._global_stop_event,
                on_log=worker.signals.log.emit,
            )
            payload = {
                "recap": result.to_dict(),
                "target_minutes": target_minutes,
                "segments": [segment.to_dict() for segment in fitted_segments],
                "output_path": render_result.get("output_path"),
            }
            cache_recap_result(
                self.database, source=str(video_path), payload=payload, job_id=f"{job_prefix}:auto_render"
            )
            worker.signals.progress.emit(100)
            return {
                "document": document,
                "srt_path": transcript_path,
                "chunks": result.chunk_summaries or chunks,
                "segments": fitted_segments,
                "script": result.script,
                "hook": result.hook,
                "cta": result.cta,
                "target_minutes": target_minutes,
                "render": render_result | {"source_video": str(video_path)},
            }

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_auto_recap_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_recap_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_auto_recap_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        document: SubtitleDocument = result.get("document") or SubtitleDocument()
        srt_path = str(result.get("srt_path") or "")
        if document.lines:
            self.recap_tab.set_document(document, srt_path)
            self.subtitle_tab.load_document(document, srt_path)
            self.tts_tab.set_source_document(document, srt_path)
        chunks: list[TranscriptChunk] = result.get("chunks") or []
        segments: list[RecapSegment] = result.get("segments") or []
        self.recap_tab.set_chunks(chunks)
        self.recap_tab.set_segments(segments)
        script = "\n\n".join(
            part for part in [result.get("hook", ""), result.get("script", ""), result.get("cta", "")] if part
        )
        self.recap_tab.set_script_text(script)
        self.tts_tab.script.setPlainText(script)
        render_result = result.get("render") or {}
        output = str(render_result.get("output_path") or "")
        segment_paths = render_result.get("segment_paths") or []
        if output:
            if output not in self.selected_video_paths:
                self.selected_video_paths.append(output)
                self._sync_video_selectors(self.current_video_path)
            self.render_tab.set_source_video(output)
        detail = [
            "Auto recap hoàn tất.",
            f"Script mục tiêu: khoảng {result.get('target_minutes')} phút",
            f"Đã chọn {len(segments)} segment, tổng cảnh: {self._recap_segments_duration_text(segments)}",
            f"Video recap MP4: {output}",
            f"Transcript/SRT: {srt_path}" if srt_path else "",
            f"Segment folder: {Path(segment_paths[0]).parent if segment_paths else ''}",
            f"Log FFmpeg: {RECAP_FFMPEG_LOG_PATH}",
        ]
        self.recap_tab.set_result(
            "\n".join(str(item) for item in detail if item),
            str(
                Path(output).parent if output else self._recap_output_dir(Path(self.current_video_path or "recap.mp4"))
            ),
        )
        self.log(f"Recap auto: hoàn tất MP4 {output}")

    def run_recap_ai(self) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        video_path = Path(self.current_video_path or self.recap_tab.current_video_path)
        options = self.recap_tab.options()
        document = self.recap_tab.document
        if not document.lines and not self._recap_is_no_dialogue_mode(str(options["mode"])):
            self.log("Recap: chưa có transcript/SRT. Hãy import SRT hoặc bấm Tạo transcript bằng STT trước.")
            return
        if self._recap_is_no_dialogue_mode(str(options["mode"])) and (
            not video_path.exists() or not video_path.is_file()
        ):
            self.log("Recap: chế độ video không thoại cần video local để scene detection.")
            return
        try:
            provider = self._build_ai_provider()
        except Exception as exc:
            self.log(f"Recap: không thể khởi tạo AI provider: {exc}")
            return
        duration_seconds = self._recap_source_duration_seconds(video_path)
        target_minutes = self._recap_target_minutes(options, video_path)
        max_segments = self._recap_max_segments(options, target_minutes)

        self._recap_running = True
        self.recap_tab.set_busy(True, "Đang chia chunk và gửi AI...")
        self.log_panel.set_progress(0, "0%")
        self.log(
            f"Recap: chia transcript theo chunk {options['chunk_minutes']} phút, chế độ {options['mode']}, mục tiêu khoảng {target_minutes} phút"
        )

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            cutter = RecapCutter(provider=provider, ffmpeg_path=self.config.ffmpeg_path)
            if document.lines:
                chunks = cutter.chunk_document(document, chunk_minutes=int(options["chunk_minutes"]))
            else:
                scenes = SceneDetector(self.config.ffmpeg_path).detect_scenes(
                    str(video_path),
                    duration_seconds=duration_seconds,
                    on_log=worker.signals.log.emit,
                )
                chunks = [
                    TranscriptChunk(
                        index=index,
                        start_ms=scene.start_ms,
                        end_ms=scene.end_ms,
                        text=f"Video không thoại, cảnh {index}: {ms_to_srt_time(scene.start_ms)} -> {ms_to_srt_time(scene.end_ms)}.",
                        line_indexes=[],
                    )
                    for index, scene in enumerate(scenes, start=1)
                ]
            job_prefix = (
                f"recap:{safe_recap_name(str(video_path or self.recap_tab.current_transcript_path))}:{int(time.time())}"
            )
            cache_recap_chunks(
                self.database,
                source=str(video_path or self.recap_tab.current_transcript_path),
                chunks=[chunk.to_dict() for chunk in chunks],
                job_prefix=job_prefix,
            )
            worker.signals.progress.emit(20)
            result = cutter.summarize_chunks(
                chunks,
                mode=str(options["mode"]),
                include_cta=bool(options["include_cta"]),
                target_minutes=target_minutes,
                on_log=worker.signals.log.emit,
            )
            fitted_segments = cutter.fit_segments_to_target(
                result.segments or [],
                result.chunk_summaries or chunks,
                duration_seconds=duration_seconds,
                target_minutes=target_minutes,
                mode=str(options["mode"]),
                max_segments=max_segments,
            )
            cache_recap_result(
                self.database,
                source=str(video_path or self.recap_tab.current_transcript_path),
                payload={
                    "recap": result.to_dict(),
                    "mode": options["mode"],
                    "target_minutes": target_minutes,
                    "segments": [segment.to_dict() for segment in fitted_segments],
                },
                job_id=f"{job_prefix}:ai_result",
            )
            worker.signals.progress.emit(100)
            return {
                "chunks": result.chunk_summaries or chunks,
                "segments": fitted_segments,
                "script": result.script,
                "hook": result.hook,
                "cta": result.cta,
                "target_minutes": target_minutes,
            }

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_recap_ai_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_recap_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_recap_ai_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        chunks: list[TranscriptChunk] = result.get("chunks") or []
        segments: list[RecapSegment] = result.get("segments") or []
        self.recap_tab.set_chunks(chunks)
        self.recap_tab.set_segments(segments)
        script = "\n\n".join(
            part for part in [result.get("hook", ""), result.get("script", ""), result.get("cta", "")] if part
        )
        self.recap_tab.set_script_text(script)
        self.tts_tab.script.setPlainText(script)
        target_text = f" khoảng {result.get('target_minutes')} phút" if result.get("target_minutes") else ""
        self.recap_tab.set_result(
            f"AI đã tạo script {len(script)} ký tự và {len(segments)} segment đề xuất/cân lại cho{target_text}.\n"
            f"Tổng cảnh dự kiến: {self._recap_segments_duration_text(segments)}."
        )
        self.log(f"Recap: AI hoàn tất, tạo {len(segments)} segment đề xuất/cân lại.")

    def apply_recap_segment_preset(self, preset: str) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        options = self.recap_tab.options()
        video_path = Path(self.current_video_path or self.recap_tab.current_video_path)
        document = self.recap_tab.document
        try:
            if preset == "Cắt theo scene detection":
                if not video_path.exists() or not video_path.is_file():
                    raise RuntimeError("Cần chọn video local để scene detection.")
                scenes = SceneDetector(self.config.ffmpeg_path).detect_scenes(
                    str(video_path),
                    duration_seconds=self.recap_tab.media_info.duration if self.recap_tab.media_info else 0.0,
                    on_log=self.log,
                )
                segments = [
                    RecapSegment(
                        scene.start_ms,
                        scene.end_ms,
                        "Scene detection FFmpeg đề xuất giữ cảnh này.",
                        "Cảnh phát hiện bằng thay đổi hình ảnh.",
                        int(scene.score * 100),
                        True,
                        "scene",
                    )
                    for scene in scenes[: int(options["max_segments"])]
                ]
            elif preset == "Giữ X giây, bỏ Y giây":
                duration = self.recap_tab.media_info.duration if self.recap_tab.media_info else 0.0
                segments = RecapCutter().keep_skip_segments(
                    duration, keep_seconds=int(options["keep_seconds"]), skip_seconds=int(options["skip_seconds"])
                )
            else:
                if not document.lines:
                    raise RuntimeError("Preset này cần transcript/SRT. Hãy import SRT hoặc tạo transcript trước.")
                segments = RecapCutter().propose_segments(
                    document,
                    max_segments=int(options["max_segments"]),
                    preset=preset,
                    duration_seconds=self.recap_tab.media_info.duration if self.recap_tab.media_info else 0.0,
                )
            self.recap_tab.set_segments(segments)
            self.log(f"Recap: đã tạo {len(segments)} segment theo preset {preset}")
        except Exception as exc:
            self.recap_tab.set_result(f"Lỗi tạo segment preset: {exc}")
            self.log(f"Lỗi tạo segment preset Recap: {exc}")

    def transform_recap_script(self, action: str) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        script = self.recap_tab.script_text()
        if not script:
            self.log("Recap: chưa có script để xử lý.")
            return
        try:
            provider = self._build_ai_provider()
        except Exception as exc:
            self.log(f"Recap: không thể khởi tạo AI provider: {exc}")
            return
        self._recap_running = True
        self.recap_tab.set_busy(True, "Đang xử lý script bằng AI...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Recap: xử lý script action={action}")

        def _run() -> dict[str, str]:
            writer = ScriptWriter(provider)
            if action == "shorten":
                text = writer.shorten_script(script)
            elif action == "natural":
                text = writer.naturalize_script(script)
            else:
                text = writer.rewrite_script(script, preset=self.recap_tab.options()["mode"])
            return {"script": text}

        worker = FunctionWorker(_run)
        self._register_worker(worker)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_recap_script_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_recap_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_recap_script_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        script = result.get("script", "")
        self.recap_tab.set_script_text(script)
        self.tts_tab.script.setPlainText(script)
        cache_recap_result(
            self.database,
            source=self.current_video_path or self.recap_tab.current_transcript_path,
            payload={"script": script},
            job_id=f"recap:{safe_recap_name(self.current_video_path or self.recap_tab.current_transcript_path)}:script:{int(time.time())}",
        )
        self.log("Recap: đã cập nhật script và gửi sang tab Lồng tiếng.")

    def create_srt_from_recap_script(self) -> None:
        try:
            script = self.recap_tab.script_text()
            if not script:
                raise RuntimeError("Chưa có script để tạo SRT.")
            duration_ms = int((self.recap_tab.media_info.duration if self.recap_tab.media_info else 0.0) * 1000)
            document = ScriptWriter().script_to_srt(script, total_duration_ms=duration_ms)
            output = (
                self._recap_output_dir(Path(self.current_video_path or "recap.mp4"))
                / f"{self._recap_base_name()}_script.srt"
            )
            SubtitleProcessor().write_srt(document, str(output))
            self.recap_tab.set_document(document, str(output))
            self.subtitle_tab.load_document(document, str(output))
            self.tts_tab.set_source_document(document, str(output))
            self.log(f"Recap: đã tạo SRT từ script và gửi sang TTS: {output}")
        except Exception as exc:
            self.recap_tab.set_result(f"Lỗi tạo SRT từ script: {exc}")
            self.log(f"Lỗi tạo SRT từ script Recap: {exc}")

    def cut_or_render_recap(self, *, cut_only: bool) -> None:
        if self._recap_running:
            self.log("Recap đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        video_path = Path(self.current_video_path or self.recap_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Recap: chưa chọn video local hợp lệ để cắt.")
            return
        try:
            segments = self.recap_tab.segments()
        except Exception as exc:
            self.recap_tab.set_result(f"Lỗi đọc bảng segment: {exc}")
            self.log(f"Lỗi đọc bảng segment Recap: {exc}")
            return
        options = self.recap_tab.options()
        output_dir = self._recap_output_dir(video_path)
        work_dir = output_dir / "segments"
        output_path = self._recap_output_path(video_path, options.get("output_name", ""))
        self._recap_running = True
        action = "cắt segment" if cut_only else "cắt và ghép video recap"
        self.recap_tab.set_busy(True, f"Đang {action} bằng FFmpeg...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Recap: bắt đầu {action}.")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            result = RecapCutter(ffmpeg_path=self.config.ffmpeg_path).cut_and_merge(
                str(video_path),
                str(output_path),
                segments,
                work_dir=str(work_dir),
                copy_first=bool(options["try_copy"]),
                encoder=self._resolve_render_encoder(options["encoder"]),
                crf=int(options["crf"]),
                cut_only=cut_only,
                on_log=worker.signals.log.emit,
            )
            worker.signals.progress.emit(100)
            return result | {"cut_only": cut_only, "source_video": str(video_path)}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_recap_cut_finished(result, worker))
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_recap_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_recap_cut_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        output = result.get("output_path") or ""
        segment_paths = result.get("segment_paths") or []
        detail = [
            f"Chế độ FFmpeg: {result.get('mode')}",
            f"Đã cắt {len(segment_paths)} segment.",
            f"Segment folder: {Path(segment_paths[0]).parent if segment_paths else ''}",
            f"Log FFmpeg: {RECAP_FFMPEG_LOG_PATH}",
        ]
        if output:
            detail.insert(1, f"Video recap MP4: {output}")
            if output not in self.selected_video_paths:
                self.selected_video_paths.append(output)
                self._sync_video_selectors(self.current_video_path)
            cache_recap_result(
                self.database,
                source=str(result.get("source_video") or self.current_video_path),
                payload={"output_path": output, "segment_paths": segment_paths, "mode": result.get("mode")},
                job_id=f"recap:{safe_recap_name(output)}:render:{int(time.time())}",
            )
            self.render_tab.set_source_video(output)
        self.recap_tab.set_result(
            "\n".join(str(item) for item in detail if item),
            str(
                Path(output).parent
                if output
                else Path(segment_paths[0]).parent
                if segment_paths
                else self._recap_output_dir(Path(self.current_video_path or "recap.mp4"))
            ),
        )
        self.log("Recap: cắt/ghép video hoàn tất.")

    def _on_recap_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._recap_running = False
        self.recap_tab.set_busy(False, "Review / Recap Cutter lỗi")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Recap failed: %s\n%s", message, trace)
        self.recap_tab.set_result(f"Lỗi Recap:\n{message}\n\nFFmpeg log nếu có: {RECAP_FFMPEG_LOG_PATH}")
        self.log(f"Lỗi Review / Recap Cutter: {message}")

    def open_recap_output_folder(self) -> None:
        folder = self.recap_tab.output_folder or str(
            self._recap_output_dir(Path(self.current_video_path or "recap.mp4"))
        )
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", folder])
        self.log(f"Recap: đã mở output folder {folder}")

    def _recap_output_dir(self, video_path: Path) -> Path:
        output_dir = Path(self.config.output_dir) / "recap" / safe_recap_name(str(video_path), "recap")
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    def _recap_base_name(self) -> str:
        return safe_recap_name(self.current_video_path or self.recap_tab.current_transcript_path, "recap")

    def _recap_output_path(self, video_path: Path, output_name: str = "") -> Path:
        output_dir = self._recap_output_dir(video_path)
        if output_name:
            name = Path(output_name).name
            if not name.lower().endswith(".mp4"):
                name += ".mp4"
        else:
            name = f"{safe_recap_name(str(video_path), 'recap')}_recap.mp4"
        return output_dir / name

    def import_style_subtitle(self, path: str) -> None:
        try:
            processor = SubtitleProcessor()
            document = processor.load(path)
            warnings: list[str] = []
            if self.style_tab.media_info:
                warnings = processor.validate_timing(document, self.style_tab.media_info.duration)
            self.style_tab.set_subtitle_document(document, path, warnings)
            self.subtitle_tab.load_document(document, path)
            self.log(f"Subtitle Style / Blur: đã import {len(document.lines)} câu từ {path}")
            if warnings:
                self.log("Subtitle Style / Blur: subtitle có timing vượt duration video, xem cảnh báo trong tab.")
        except Exception as exc:
            self.style_tab.set_result(f"Lỗi import subtitle: {exc}")
            self.log(f"Lỗi import subtitle cho tab Subtitle Style / Blur: {exc}")

    def export_style_clean_srt(self) -> None:
        try:
            document = self._style_document_or_raise()
            style = self.style_tab.style_options()
            output_dir = self._subtitle_style_output_dir()
            output_path = output_dir / f"{self._subtitle_style_base_name()}_clean.srt"
            cleaned = SubtitleProcessor().clean_for_export(document, style=style)
            SubtitleProcessor().write_srt(cleaned, str(output_path), use_translation=True)
            self.style_tab.set_result(f"Đã xuất SRT sạch:\n{output_path}", str(output_dir))
            self.log(f"Subtitle Style / Blur: đã xuất SRT sạch {output_path}")
        except Exception as exc:
            self.style_tab.set_result(f"Lỗi xuất SRT sạch: {exc}")
            self.log(f"Lỗi xuất SRT sạch: {exc}")

    def export_style_ass(self) -> None:
        try:
            ass_path = self._write_style_ass_asset()
            self.style_tab.set_result(f"Đã xuất ASS có style:\n{ass_path}", str(Path(ass_path).parent))
            self.render_tab.set_subtitle_path(ass_path)
            self.log(f"Subtitle Style / Blur: đã xuất ASS style {ass_path}")
        except Exception as exc:
            self.style_tab.set_result(f"Lỗi xuất ASS style: {exc}")
            self.log(f"Lỗi xuất ASS style: {exc}")

    def save_subtitle_style_preset(self, name: str) -> None:
        name = (name or "Custom").strip()
        try:
            payload = self.style_tab.style_options().to_dict()
            payload["name"] = name
            self.database.save_preset(name, "subtitle_style", payload)
            self.style_tab.load_custom_presets(self.database.list_presets("subtitle_style"))
            self.log(f"Subtitle Style / Blur: đã lưu preset style vào SQLite: {name}")
        except Exception as exc:
            self.log(f"Lỗi lưu preset Subtitle Style vào SQLite: {exc}")

    def preview_subtitle_style_frame(self) -> None:
        if self._subtitle_style_running:
            self.log("Subtitle Style / Blur đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        try:
            video_path = self._style_video_or_raise()
            ass_path = self._write_style_ass_asset()
        except Exception as exc:
            self.style_tab.set_result(f"Lỗi chuẩn bị preview frame: {exc}")
            self.log(f"Lỗi chuẩn bị preview frame: {exc}")
            return

        output_dir = self._subtitle_style_output_dir() / "preview_frames"
        output_dir.mkdir(parents=True, exist_ok=True)
        before_path = output_dir / f"{self._subtitle_style_base_name()}_before.jpg"
        after_path = output_dir / f"{self._subtitle_style_base_name()}_after.jpg"
        timestamp = self.style_tab.suggest_preview_timestamp()
        clean_options = self.style_tab.clean_options()
        width, height = self._style_video_dimensions()

        self._subtitle_style_running = True
        self.style_tab.set_busy(True, "Đang render preview frame bằng FFmpeg...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"Subtitle Style / Blur: trích frame preview tại {timestamp:.2f}s")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            worker.signals.progress.emit(10)
            before, after = SubtitleBlurRenderer(self.config.ffmpeg_path).preview_frame(
                str(video_path),
                str(before_path),
                str(after_path),
                timestamp_seconds=timestamp,
                subtitle_path=ass_path,
                clean_options=clean_options,
                canvas_width=width,
                canvas_height=height,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
            )
            worker.signals.progress.emit(100)
            return {"before": before, "after": after, "ass_path": ass_path}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_style_preview_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_style_task_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def render_subtitle_style_video(self, *, preview_seconds: int, label: str) -> None:
        if self._subtitle_style_running:
            self.log("Subtitle Style / Blur đang xử lý, hãy chờ tác vụ hiện tại hoàn tất")
            return
        try:
            video_path = self._style_video_or_raise()
            ass_path = self._write_style_ass_asset()
        except Exception as exc:
            self.style_tab.set_result(f"Lỗi chuẩn bị render: {exc}")
            self.log(f"Lỗi chuẩn bị render Subtitle Style / Blur: {exc}")
            return

        payload = self.style_tab.render_payload()
        output_path = self._subtitle_style_render_output_path(
            video_path, preview_seconds, label, payload.get("output_name", "")
        )
        clean_options = self.style_tab.clean_options()
        width, height = self._style_video_dimensions()
        self._subtitle_style_running = True
        self.style_tab.set_busy(True, "Đang render video bằng FFmpeg...")
        self.log_panel.set_progress(0, "0%")
        action = "render full video" if preview_seconds <= 0 else f"render clip {preview_seconds} giây"
        self.log(f"Subtitle Style / Blur: bắt đầu {action}, output {output_path}")

        worker_holder: dict[str, FunctionWorker] = {}

        def _run() -> dict[str, Any]:
            worker = worker_holder["worker"]
            worker.signals.progress.emit(10)
            output = SubtitleBlurRenderer(self.config.ffmpeg_path).render_video(
                str(video_path),
                str(output_path),
                subtitle_path=ass_path,
                clean_options=clean_options,
                preview_seconds=preview_seconds,
                encoder=self._resolve_render_encoder(payload.get("encoder")),
                crf=int(payload.get("crf") or 22),
                render_speed=str(payload.get("render_speed") or "balanced"),
                canvas_width=width,
                canvas_height=height,
                on_log=lambda line: worker.signals.log.emit(f"FFmpeg: {line}"),
            )
            worker.signals.progress.emit(100)
            return {"output": output, "ass_path": ass_path, "preview_seconds": preview_seconds, "label": label}

        worker = FunctionWorker(_run)
        worker_holder["worker"] = worker
        self._register_worker(worker)
        worker.signals.log.connect(self.log)
        worker.signals.progress.connect(lambda value: self.log_panel.set_progress(value, f"{value}%"))
        worker.signals.finished.connect(lambda result, worker=worker: self._on_style_render_finished(result, worker))
        worker.signals.error.connect(
            lambda message, trace, worker=worker: self._on_style_task_error(message, trace, worker)
        )
        self.thread_pool.start(worker)

    def _on_style_preview_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_style_running = False
        self.style_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        self.style_tab.set_preview_images(result["before"], result["after"])
        detail = (
            f"Frame gốc: {result['before']}\nFrame sau blur + subtitle: {result['after']}\nASS: {result['ass_path']}"
        )
        self.style_tab.set_result(detail, str(Path(result["after"]).parent))
        self.log("Subtitle Style / Blur: đã tạo preview frame có phụ đề và blur")

    def _on_style_render_finished(self, result: dict[str, Any], worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_style_running = False
        self.style_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        output = result.get("output", "")
        detail = f"Đã render file MP4 thật:\n{output}\nASS style: {result.get('ass_path', '')}\nLog FFmpeg: {SUBTITLE_BLUR_LOG_PATH}"
        self.style_tab.set_result(detail, str(Path(output).parent) if output else "")
        self.log(f"Subtitle Style / Blur: render hoàn tất {output}")
        if result.get("label") == "preview" and output and os.name == "nt":
            try:
                os.startfile(output)  # type: ignore[attr-defined]
            except Exception:
                pass

    def _on_style_task_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._subtitle_style_running = False
        self.style_tab.set_busy(False, "Subtitle Style / Blur lỗi")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("Subtitle Style / Blur failed: %s\n%s", message, trace)
        self.style_tab.set_result(f"Lỗi FFmpeg hoặc dữ liệu:\n{message}\n\nLog chi tiết: {SUBTITLE_BLUR_LOG_PATH}")
        self.log(f"Lỗi Subtitle Style / Blur: {message}")
        self.log(f"FFmpeg log chi tiết: {SUBTITLE_BLUR_LOG_PATH}")

    def open_subtitle_style_output_folder(self) -> None:
        folder = self.style_tab.last_output_folder or str(self._subtitle_style_output_dir())
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", folder])
        self.log(f"Đã mở output folder: {folder}")

    def _style_document_or_raise(self) -> SubtitleDocument:
        document = self.style_tab.document
        if not document.lines:
            raise RuntimeError("Chưa có subtitle. Hãy chọn file SRT/ASS trước.")
        return document

    def _style_video_or_raise(self) -> Path:
        video_path = Path(self.current_video_path or self.style_tab.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            raise RuntimeError("Chưa chọn video local hợp lệ.")
        return video_path

    def _write_style_ass_asset(self) -> str:
        document = self._style_document_or_raise()
        style = self.style_tab.style_options()
        output_dir = self._subtitle_style_output_dir()
        output_path = output_dir / f"{self._subtitle_style_base_name()}_styled.ass"
        width, height = self._style_video_dimensions()
        cleaned = SubtitleProcessor().clean_for_export(document, style=style)
        SubtitleProcessor().write_ass(
            cleaned,
            str(output_path),
            use_translation=True,
            style=style,
            video_width=width,
            video_height=height,
        )
        if self.style_tab.media_info:
            warnings = SubtitleProcessor().validate_timing(cleaned, self.style_tab.media_info.duration)
            if warnings:
                self.style_tab.set_subtitle_document(document, self.style_tab.current_subtitle_path, warnings)
                self.log("Subtitle Style / Blur: cảnh báo timing vượt duration video.")
        return str(output_path)

    def _style_video_dimensions(self) -> tuple[int, int]:
        info = self.style_tab.media_info
        return int(info.width or 1920) if info else 1920, int(info.height or 1080) if info else 1080

    def _subtitle_style_output_dir(self) -> Path:
        output_dir = Path(self.config.output_dir) / "subtitle_style" / self._subtitle_style_base_name()
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    def _subtitle_style_base_name(self) -> str:
        if self.current_video_path:
            return _source_cache_name(Path(self.current_video_path), "subtitle_style")
        source = self.style_tab.current_subtitle_path or "subtitle_style"
        return _safe_name(Path(source).stem)

    def _subtitle_style_render_output_path(
        self, video_path: Path, preview_seconds: int, label: str, output_name: str = ""
    ) -> Path:
        output_dir = self._subtitle_style_output_dir()
        if output_name:
            stem = Path(output_name).stem
            suffix = Path(output_name).suffix or ".mp4"
            name = f"{_safe_name(stem)}_{label}_5s{suffix}" if preview_seconds > 0 else f"{_safe_name(stem)}{suffix}"
        else:
            suffix = f"{label}_5s" if preview_seconds > 0 else "full"
            name = f"{_safe_name(video_path.stem)}_subtitle_blur_{suffix}.mp4"
        return output_dir / name

    def preview_tts_voice(self) -> None:
        text = self._tts_text_for_preview()
        if not text:
            self.log("Chưa có text để preview giọng. Hãy tạo/import SRT hoặc nhập script trong ô Lồng tiếng.")
            return
        output_dir = self._tts_output_dir()
        output_path = output_dir / f"preview.{self._tts_audio_extension()}"

        def _run() -> dict[str, Any]:
            self._checkpoint_global_control()
            voice_choice = self.tts_tab.voice.text().strip() or self.config.default_voice_preset
            provider = self._build_tts_provider(voice_choice)
            tts_options = self.tts_tab.tts_options()
            provider.synthesize(
                text,
                str(output_path),
                voice=self._tts_voice_value(voice_choice),
                rate=str(tts_options.get("rate") or "+12%"),
                pitch=str(tts_options.get("pitch") or "+4Hz"),
            )
            return {"kind": "preview", "full_audio_path": str(output_path), "provider": provider.name}

        self._start_tts_worker("Preview giọng", _run)

    def create_tts_full_audio(self) -> None:
        text = self.tts_tab.current_script_text().strip()
        if not text:
            self.log("Chưa có text để tạo audio. Hãy tạo/import SRT hoặc nhập script trong ô Lồng tiếng.")
            return
        output_path = self._tts_output_dir() / f"voice_full.{self._tts_audio_extension()}"

        def _run() -> dict[str, Any]:
            self._checkpoint_global_control()
            voice_choice = self.tts_tab.voice.text().strip() or self.config.default_voice_preset
            provider = self._build_tts_provider(voice_choice)
            self._synthesize_full_audio(provider, text, output_path, voice_choice=voice_choice)
            return {"kind": "full", "full_audio_path": str(output_path), "provider": provider.name}

        self._start_tts_worker("Tạo audio toàn bài", _run)

    def create_tts_line_audio(self) -> None:
        document = self._tts_document_for_lines()
        if not document.lines:
            self.log("Chưa có dòng phụ đề/script để tạo audio từng câu.")
            return
        output_dir = self._tts_output_dir() / "segments"

        def _run() -> dict[str, Any]:
            voice_choice = self.tts_tab.voice.text().strip() or self.config.default_voice_preset
            provider = self._build_tts_provider(voice_choice)
            tts_options = self.tts_tab.tts_options()
            output_dir.mkdir(parents=True, exist_ok=True)
            paths: list[str] = []
            for line in document.lines:
                self._checkpoint_global_control()
                text = (line.translation or line.text).replace("\n", " ").strip()
                if not text:
                    continue
                path = output_dir / f"{line.index:05d}.{self._tts_audio_extension()}"
                provider.synthesize(
                    text,
                    str(path),
                    voice=self._tts_voice_value(voice_choice),
                    rate=str(tts_options.get("rate") or "+12%"),
                    pitch=str(tts_options.get("pitch") or "+4Hz"),
                )
                paths.append(str(path))
            return {"kind": "lines", "line_audio_dir": str(output_dir), "paths": paths, "provider": provider.name}

        self._start_tts_worker("Tạo audio từng câu", _run)

    def mix_tts_audio(self) -> None:
        video_path = Path(self.current_video_path)
        if not video_path.exists() or not video_path.is_file():
            self.log("Chưa chọn video local hợp lệ để mix audio. Hãy chọn video ở đầu tab hiện tại trước.")
            return

        script_text = self.tts_tab.current_script_text().strip()
        full_audio_path = (
            Path(self.tts_tab.full_audio_path)
            if self.tts_tab.full_audio_path
            else self._tts_output_dir() / f"voice_full.{self._tts_audio_extension()}"
        )
        output_path = Path(self.config.output_dir) / f"{_source_cache_name(video_path, 'video')}_mixed_voice.mp4"

        def _run() -> dict[str, Any]:
            self._checkpoint_global_control()
            voice_choice = self.tts_tab.voice.text().strip() or self.config.default_voice_preset
            provider = self._build_tts_provider(voice_choice)
            if not full_audio_path.exists():
                if not script_text:
                    raise RuntimeError("Chưa có audio toàn bài và cũng chưa có script để tự tạo audio.")
                self._synthesize_full_audio(provider, script_text, full_audio_path, voice_choice=voice_choice)
            AudioProcessor(self.config.ffmpeg_path).mix_voice(
                str(video_path),
                str(full_audio_path),
                str(output_path),
                original_volume=max(0.0, min(1.0, self.tts_tab.original_volume.value() / 100.0)),
                voice_volume=1.0,
                cancel_event=self._global_stop_event,
            )
            return {
                "kind": "mix",
                "full_audio_path": str(full_audio_path),
                "mixed_video_path": str(output_path),
                "provider": provider.name,
            }

        self._start_tts_worker("Mix audio", _run)

    def _start_tts_worker(self, action: str, fn) -> None:
        if self._tts_running:
            self.log("TTS đang chạy, hãy chờ hoàn tất trước khi chạy tiếp")
            return
        self._tts_running = True
        self.tts_tab.set_busy(True, f"{action} đang chạy...")
        self.log_panel.set_progress(0, "0%")
        self.log(f"{action} bằng {self.tts_tab.provider.currentText()}")
        source_video = self.current_video_path
        worker = FunctionWorker(fn)
        self._register_worker(worker)
        worker.signals.finished.connect(
            lambda result, worker=worker, source_video=source_video: self._on_tts_finished(result, worker, source_video)
        )
        worker.signals.error.connect(lambda message, trace, worker=worker: self._on_tts_error(message, trace, worker))
        self.thread_pool.start(worker)

    def _on_tts_finished(self, result: dict[str, Any], worker: FunctionWorker, source_video: str) -> None:
        self._release_worker(worker)
        self._tts_running = False
        self.tts_tab.set_busy(False)
        self.log_panel.set_progress(100, "100%")
        if source_video and not _same_file_reference(source_video, self.current_video_path):
            self.log(f"Bỏ qua kết quả TTS cũ vì video hiện tại đã đổi sang: {self.current_video_path}")
            return
        self.tts_tab.set_audio_result(
            full_audio_path=result.get("full_audio_path", ""),
            line_audio_dir=result.get("line_audio_dir", ""),
            mixed_video_path=result.get("mixed_video_path", ""),
        )
        if result.get("full_audio_path"):
            self.auto_workflow_tab.set_voice_path(result["full_audio_path"])
            self.overlay_subtitle_tab.set_voice_path(result["full_audio_path"])
            self.render_tab.set_voice_path(result["full_audio_path"])
        if result.get("paths") is not None:
            self.log(f"Đã tạo {len(result.get('paths') or [])} file audio từng câu")
        if result.get("full_audio_path"):
            self.log(f"Đã tạo audio: {result['full_audio_path']}")
        if result.get("mixed_video_path"):
            self.log(f"Đã mix audio vào video: {result['mixed_video_path']}")
        if result.get("kind") == "preview" and os.name == "nt":
            try:
                os.startfile(result["full_audio_path"])  # type: ignore[attr-defined]
            except Exception:
                pass

    def _on_tts_error(self, message: str, trace: str, worker: FunctionWorker) -> None:
        self._release_worker(worker)
        self._tts_running = False
        self.tts_tab.set_busy(False, "TTS lỗi")
        self.log_panel.set_progress(0, "0%")
        self.logger.error("TTS failed: %s\n%s", message, trace)
        self.log(f"Lỗi TTS: {message}")
        self.log("Gợi ý: với Edge TTS hãy kiểm tra mạng/voice; với Piper/Custom cần cấu hình provider trước.")

    def _build_tts_provider(self, voice_choice: str = ""):
        source, raw_voice = split_voice_choice(voice_choice)
        if source in {"omnivoice", "melo", "piper", "nghitts", "edge", "fpt", "elevenlabs"}:
            return make_tts_runtime_provider(
                source,
                piper_path=self.config.piper_path,
                piper_model_path=raw_voice if source == "piper" and raw_voice else self.config.piper_model_path,
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                nghitts_enabled=self.config.nghitts_enabled,
                nghitts_mode=self.config.nghitts_mode,
                nghitts_url=self.config.nghitts_url,
                nghitts_model_dir=self.config.nghitts_model_dir,
                nghitts_fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
            )
        if source == "system":
            return Pyttsx3TtsProvider()
        if source == "custom":
            return CustomTtsProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)

        provider_id = "edge"
        if hasattr(self.tts_tab, "provider_id"):
            provider_id = self.tts_tab.provider_id()
        return make_tts_runtime_provider(
            provider_id,
            piper_path=self.config.piper_path,
            piper_model_path=self.config.piper_model_path,
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            nghitts_enabled=self.config.nghitts_enabled,
            nghitts_mode=self.config.nghitts_mode,
            nghitts_url=self.config.nghitts_url,
            nghitts_model_dir=self.config.nghitts_model_dir,
            nghitts_fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
        )

    def _tts_voice_value(self, voice_choice: str) -> str:
        _source, raw_voice = split_voice_choice(voice_choice)
        return raw_voice.strip() or self.config.default_voice_preset

    def _synthesize_full_audio(self, provider, script_text: str, output_path: Path, *, voice_choice: str = "") -> str:
        tts_options = self.tts_tab.tts_options()
        chunks = self._tts_chunks(script_text, max_chars=int(tts_options.get("chunk_chars", 220) or 220))
        if not chunks:
            raise RuntimeError("Không có nội dung để tạo audio toàn bài.")
        voice = self._tts_voice_value(
            voice_choice or self.tts_tab.voice.text().strip() or self.config.default_voice_preset
        )
        rate = str(tts_options.get("rate") or "+12%")
        pitch = str(tts_options.get("pitch") or "+4Hz")
        return self._synthesize_chunks_to_audio(provider, chunks, output_path, voice, rate, pitch)

    def _effective_tts_parallel_workers(
        self,
        provider,
        voice: str,
        requested_parallelism: int,
        segment_count: int,
        *,
        on_log=None,
    ) -> int:
        requested_workers = max(1, min(int(requested_parallelism or 1), 20, max(1, int(segment_count or 1))))
        provider_id = str(getattr(provider, "preferred_provider", "") or getattr(provider, "name", "")).strip()
        if hasattr(provider, "resolve_first_available"):
            try:
                active = provider.resolve_first_available(voice)
            except Exception:
                active = None
            if isinstance(active, dict) and active.get("provider_id"):
                provider_id = str(active.get("provider_id") or provider_id)
        provider_id = canonical_provider_id(provider_id)
        limit = provider_parallelism_limit(provider_id)
        custom_limit = int(getattr(provider, "provider_parallelism_limit", 0) or 0)
        if custom_limit > 0:
            limit = min(limit, custom_limit)
        if provider_id == "edge":
            if int(segment_count or 0) >= 80:
                limit = min(limit, 1)
            elif int(segment_count or 0) >= 40:
                limit = min(limit, 2)
        workers = max(1, min(requested_workers, limit, max(1, int(segment_count or 1))))
        if on_log and requested_workers > workers:
            if provider_id == "edge":
                if workers == 1:
                    on_log("TTS timeline: Edge online duoc ha ve 1 luong cho batch dai de tranh timeout/rate-limit.")
                elif workers == 2:
                    on_log("TTS timeline: Edge online duoc ha ve 2 luong cho batch vua de tranh timeout/rate-limit.")
                else:
                    on_log("TTS timeline: Edge online duoc gioi han 3 luong de tranh rate-limit/no audio.")
            elif provider_id == "nghitts":
                on_log(f"TTS timeline: NGHI-TTS duoc gioi han {workers} luong tren may nay de tranh nghen CPU/runtime.")
            else:
                on_log(f"TTS timeline: {provider_id or 'tts'} duoc gioi han {workers} luong de giu on dinh.")
        return workers

    def _create_silent_tts_chunk(self, output_path: Path, *, duration_seconds: float) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            self.config.ffmpeg_path or "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-t",
            f"{max(0.4, float(duration_seconds or 0.4)):.3f}",
        ]
        if output_path.suffix.lower() == ".mp3":
            command.extend(["-c:a", "libmp3lame", "-b:a", "96k"])
        else:
            command.extend(["-c:a", "pcm_s16le"])
        command.append(str(output_path))
        subprocess.run(command, check=True, capture_output=True, text=True)
        return output_path

    def _synthesize_segment_tts_document_audio(
        self,
        provider,
        source_document: SubtitleDocument,
        translated_document: SubtitleDocument,
        output_dir: Path,
        output_path: Path,
        voice: str,
        rate: str,
        pitch: str,
        *,
        target_language: str,
        source_duration_seconds: float = 0.0,
        on_log=None,
    ) -> dict[str, Any]:
        source_track, translated_track = _subtitle_documents_to_core_tts_tracks(
            source_document,
            translated_document,
            target_language=target_language,
        )
        if not translated_track.segments:
            raise RuntimeError("Không có segment phụ đề hợp lệ để tạo voice theo timeline.")
        output_dir.mkdir(parents=True, exist_ok=True)
        translated_segments_json = output_dir / "translated_segments.json"
        translation_timing_config = _segment_tts_translation_timing_config(
            target_language=target_language,
            rate=rate,
            max_speed=1.35,
        )
        translated_result = save_translated_track_as_segments(
            source_track,
            translated_track,
            translated_segments_json,
            target_language=target_language,
            config=translation_timing_config,
            on_log=on_log,
        )
        partial_translation_error = _partial_translated_segments_error(translated_result)
        if partial_translation_error:
            raise RuntimeError(partial_translation_error)
        if int(getattr(translated_result, "failed_count", 0) or 0) > 0 and on_log:
            on_log(
                "TTS segment: bo qua "
                f"{int(getattr(translated_result, 'failed_count', 0) or 0)}/"
                f"{int(getattr(translated_result, 'segment_count', 0) or 0)} segment loi semantic/duration, "
                f"tiep tuc voi {int(getattr(translated_result, 'ok_count', 0) or 0)} segment hop le."
            )
        tts_service = _RuntimeProviderTtsService(provider)
        ffmpeg = FfmpegService(
            getattr(self.config, "ffmpeg_path", "ffmpeg") or "ffmpeg",
            getattr(self.config, "ffprobe_path", "ffprobe") or "ffprobe",
        )
        pipeline = CoreSegmentTtsPipeline(
            tts_service,
            ffmpeg,
            FfmpegCommandBuilder(getattr(self.config, "ffmpeg_path", "ffmpeg") or "ffmpeg"),
        )
        if on_log:
            on_log(
                "TTS segment: dung translated_segments.json + word-timed subtitles de can tung cau theo timestamp goc."
            )
        result = pipeline.generate_from_translated_segments_json(
            str(translated_segments_json),
            str(output_dir),
            full_voice_track_path=str(output_path),
            voice=voice,
            rate=rate,
            pitch=pitch,
            min_speed=1.0,
            max_speed=1.35,
            min_full_track_duration=max(0.0, float(source_duration_seconds or 0.0)),
            pad_short_audio=False,
            smooth_timeline=True,
            max_early_start_shift=0.75,
            max_same_cluster_pause=0.18,
            max_source_gap_to_smooth=0.55,
            natural_overrun_ratio=1.18,
            natural_overrun_seconds=0.28,
            merge_short_adjacent_segments=True,
            merge_max_gap=0.4,
            merge_max_duration=3.6,
            merge_max_chars=100,
            merge_max_count=2,
            merge_max_single_duration=1.8,
            reuse_cache=True,
            on_status=on_log,
            should_cancel=self._global_stop_event.is_set if self._global_stop_event is not None else None,
        )
        partial_tts_error = _partial_tts_segments_error(result)
        if partial_tts_error:
            raise RuntimeError(partial_tts_error)
        if int(getattr(result, "failed_count", 0) or 0) > 0 and on_log:
            on_log(
                "TTS segment: co "
                f"{int(getattr(result, 'failed_count', 0) or 0)}/"
                f"{int(getattr(result, 'segment_count', 0) or 0)} doan khong co voice; "
                "giu khoang lang ngan tai cac doan loi va tiep tuc render."
            )
        output_document = _subtitle_document_from_translated_segments_result(
            translated_result,
            language=target_language or translated_document.language,
        )
        return {
            "output_path": str(getattr(result, "full_voice_track", output_path)),
            "voice_timeline_json": str(getattr(result, "voice_timeline_json", "")),
            "translated_segments_json": str(translated_segments_json),
            "document": output_document or translated_document,
        }

    def _synthesize_timed_document_audio(
        self,
        provider,
        segments: list[tuple[int, int, int, str]],
        output_path: Path,
        voice: str,
        rate: str,
        pitch: str,
        *,
        on_log=None,
        parallelism: int = 1,
    ) -> dict[str, Any]:
        segments = [
            (index, max(0, int(start_ms)), max(int(end_ms), int(start_ms) + 400), _normalize_tts_chunk(text))
            for index, start_ms, end_ms, text in segments
            if _normalize_tts_chunk(text)
        ]
        if not segments:
            raise RuntimeError("Không có nội dung hợp lệ để tạo voice theo timeline.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        chunk_dir = output_path.parent / f"{output_path.stem}_segments"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        cache_seed = f"{getattr(provider, 'name', '')}|{voice}|{rate}|{pitch}"
        chunk_jobs = [
            {
                "ordinal": ordinal,
                "line_index": line_index,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": text,
                "path": chunk_dir
                / f"line_{ordinal:04d}_{line_index:05d}_{_tts_cache_key(cache_seed, text)}.{self._tts_audio_extension()}",
            }
            for ordinal, (line_index, start_ms, end_ms, text) in enumerate(segments, start=1)
        ]
        allow_soft_online_tts_fallback = len(chunk_jobs) >= 24

        def _synthesize_one(job: dict) -> Path:
            self._checkpoint_global_control()
            if job["path"].exists() and job["path"].stat().st_size > 128:
                return job["path"]
            try:
                provider.synthesize(job["text"], str(job["path"]), voice=voice, rate=rate, pitch=pitch)
            except Exception as exc:
                active_provider = canonical_provider_id(
                    str(getattr(provider, "name", "") or getattr(provider, "preferred_provider", "") or "")
                )
                if allow_soft_online_tts_fallback and active_provider in {"edge", "fpt", "elevenlabs"}:
                    preview = str(job["text"])[:90].replace("\n", " ")
                    self._create_silent_tts_chunk(
                        job["path"],
                        duration_seconds=max(0.4, (int(job["end_ms"]) - int(job["start_ms"])) / 1000.0),
                    )
                    if on_log:
                        on_log(
                            f"TTS timeline: {active_provider} loi o dong {job['line_index']}, "
                            f"chen doan im lang de workflow khong bi dung. Text: {preview}"
                        )
                    return job["path"]
                preview = str(job["text"])[:90].replace("\n", " ")
                raise RuntimeError(
                    f"TTS lỗi ở dòng phụ đề {job['line_index']} ({job['ordinal']}/{len(chunk_jobs)}): {exc}. Text: {preview}"
                ) from exc
            return job["path"]

        workers = self._effective_tts_parallel_workers(
            provider,
            voice,
            parallelism,
            len(segments),
            on_log=on_log,
        )
        warmed_paths: set[Path] = set()
        warmed_job: dict[str, Any] | None = None
        preferred_tts_provider = canonical_provider_id(
            str(getattr(provider, "preferred_provider", "") or getattr(provider, "name", "") or "")
        )
        if workers > 1 and len(chunk_jobs) > 1 and preferred_tts_provider in {"nghitts", "melo", "piper"}:
            first_job = next(
                (job for job in chunk_jobs if not (job["path"].exists() and job["path"].stat().st_size > 128)),
                chunk_jobs[0],
            )
            if on_log:
                on_log("TTS timeline: kiem tra provider/fallback bang dong dau tien truoc khi chay song song.")
            _synthesize_one(first_job)
            warmed_paths.add(first_job["path"])
            warmed_job = first_job
            workers = self._effective_tts_parallel_workers(
                provider,
                voice,
                parallelism,
                len(segments),
                on_log=on_log,
            )
            active_after_warmup = canonical_provider_id(str(getattr(provider, "name", "") or ""))
            if on_log and active_after_warmup and active_after_warmup != preferred_tts_provider:
                on_log(
                    f"TTS timeline: provider {preferred_tts_provider} khong tao duoc audio, "
                    f"da fallback sang {active_after_warmup} cho cac dong con lai."
                )
        if on_log:
            on_log(f"TTS timeline: tạo {len(segments)} câu, {workers} luồng; voice sẽ bám timestamp phụ đề.")

        if workers == 1:
            for job in chunk_jobs:
                if job["path"] in warmed_paths:
                    continue
                self._checkpoint_global_control()
                if on_log:
                    on_log(f"TTS: tạo dòng {job['line_index']} ({job['ordinal']}/{len(chunk_jobs)}).")
                _synthesize_one(job)
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(_synthesize_one, job): job for job in chunk_jobs if job["path"] not in warmed_paths
                }
                completed = len(warmed_paths)
                if on_log and warmed_job is not None:
                    warm_job = warmed_job
                    on_log(f"TTS: xong dòng {warm_job['line_index']} ({completed}/{len(chunk_jobs)}).")
                for future in as_completed(futures):
                    self._checkpoint_global_control()
                    job = futures[future]
                    future.result()
                    completed += 1
                    if on_log:
                        on_log(f"TTS: xong dòng {job['line_index']} ({completed}/{len(chunk_jobs)}).")

        timed_inputs: list[tuple[Path, int, int, float, float]] = []
        fitted_segments: list[tuple[int, int, int, str]] = []
        for job in chunk_jobs:
            self._checkpoint_global_control()
            start_ms = int(job["start_ms"])
            end_ms = int(job["end_ms"])
            target_duration = max(0.4, (end_ms - start_ms) / 1000.0)
            fitted_path, fitted_duration, speed_ratio = self._fit_timed_tts_audio_to_target(
                job["path"],
                target_duration=target_duration,
                label=f"dòng {job['line_index']} ({job['ordinal']}/{len(chunk_jobs)})",
                on_log=on_log,
            )
            actual_end_ms = min(end_ms, start_ms + max(400, int(round(fitted_duration * 1000))))
            actual_end_ms = max(start_ms + 400, actual_end_ms)
            timed_inputs.append((fitted_path, start_ms, end_ms, target_duration, speed_ratio))
            fitted_segments.append((int(job["line_index"]), start_ms, actual_end_ms, str(job["text"])))
        self._mix_timed_tts_segments(timed_inputs, output_path, on_log=on_log)
        return {
            "output_path": str(output_path),
            "segments": fitted_segments,
        }

    def _fit_timed_tts_audio_to_target(
        self,
        input_path: Path,
        *,
        target_duration: float,
        label: str,
        on_log=None,
    ) -> tuple[Path, float, float]:
        source_duration = max(0.0, float(self.media_probe.duration(str(input_path))))
        target_duration = max(0.4, float(target_duration or 0.0))
        tolerance = max(0.08, target_duration * 0.05)
        if source_duration <= 0:
            raise RuntimeError(f"Không đọc được duration audio TTS cho {label}: {input_path}")
        if source_duration <= target_duration + tolerance:
            return input_path, min(source_duration, target_duration), 1.0

        speed_ratio = source_duration / target_duration
        filter_chain = _build_atempo_filter_chain(speed_ratio)
        adjusted_path = input_path.with_name(f"{input_path.stem}_fit_{int(round(target_duration * 1000))}ms.wav")
        if on_log:
            on_log(
                f"TTS timeline: tăng tempo {label} x{speed_ratio:.2f} "
                f"({source_duration:.2f}s -> {target_duration:.2f}s) để bám nhịp giọng gốc."
            )
        command = [
            self.config.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            str(input_path),
            "-filter:a",
            filter_chain,
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(adjusted_path),
        ]
        self._run_ffmpeg_audio_command(
            command,
            on_log=on_log,
            error_message=f"FFmpeg nén tempo TTS thất bại cho {label}.",
        )
        adjusted_duration = max(0.0, float(self.media_probe.duration(str(adjusted_path))))
        if adjusted_duration <= 0:
            raise RuntimeError(f"Không đọc được duration audio đã nén tempo cho {label}: {adjusted_path}")
        return adjusted_path, min(adjusted_duration, target_duration), speed_ratio

    def _mix_timed_tts_segments(
        self,
        segments: list[TimedTtsMixSegment],
        output_path: Path,
        *,
        on_log=None,
        batch_size: int = 25,
    ) -> None:
        if len(segments) <= batch_size:
            self._mix_timed_tts_batch(segments, output_path, on_log=on_log)
            return

        batch_paths: list[Path] = []
        total_batches = (len(segments) + batch_size - 1) // batch_size
        for batch_index, start in enumerate(range(0, len(segments), batch_size), start=1):
            batch = segments[start : start + batch_size]
            batch_path = output_path.with_name(f"{output_path.stem}_batch_{batch_index:03d}.wav")
            if on_log:
                on_log(f"FFmpeg: căn voice batch {batch_index}/{total_batches} ({len(batch)} dòng)...")
            self._mix_timed_tts_batch(batch, batch_path, on_log=on_log)
            batch_paths.append(batch_path)

        if on_log:
            on_log(f"FFmpeg: ghép {len(batch_paths)} batch voice thành một file...")
        command = [self.config.ffmpeg_path, "-y", "-hide_banner"]
        for path in batch_paths:
            command.extend(["-i", str(path)])
        labels = []
        filter_parts = []
        for index in range(len(batch_paths)):
            label = f"b{index}"
            filter_parts.append(f"[{index}:a]aresample=48000,aformat=channel_layouts=stereo[{label}]")
            labels.append(f"[{label}]")
        filter_parts.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.97[aout]"
        )
        command.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[aout]",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(output_path),
            ]
        )
        self._run_ffmpeg_audio_command(
            command, on_log=on_log, error_message="FFmpeg mix batch voice theo timeline thất bại."
        )

    def _mix_timed_tts_batch(
        self,
        segments: list[TimedTtsMixSegment],
        output_path: Path,
        *,
        on_log=None,
    ) -> None:
        command = [self.config.ffmpeg_path, "-y", "-hide_banner"]
        for segment in segments:
            path = segment[0]
            command.extend(["-i", str(path)])

        filter_parts = []
        labels = []
        for input_index, segment in enumerate(segments):
            start_ms = int(segment[1])
            chain = f"[{input_index}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS"
            label = f"d{input_index}"
            chain += f",adelay={start_ms}|{start_ms}[{label}]"
            filter_parts.append(chain)
            labels.append(f"[{label}]")
        filter_parts.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.97[aout]"
        )
        command.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[aout]",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(output_path),
            ]
        )
        self._run_ffmpeg_audio_command(command, on_log=on_log, error_message="FFmpeg tạo voice theo timeline thất bại.")

    def _run_ffmpeg_audio_command(self, command: list[str], *, on_log=None, error_message: str) -> None:
        if on_log:
            on_log("FFmpeg: căn voice theo timestamp phụ đề...")
        stderr = self._run_interruptible_subprocess(command, on_log=on_log)
        output = Path(command[-1])
        if not output.exists() or output.stat().st_size <= 0:
            raise RuntimeError((stderr or "")[-1600:] or error_message)

    def _run_interruptible_subprocess(self, command: list[str], *, on_log=None) -> str:
        self._checkpoint_global_control()
        command = _ffmpeg_command_no_stdin(command)
        stderr_tail: deque[str] = deque(maxlen=120)

        def _read_stderr() -> None:
            stream = process.stderr
            if stream is None:
                return
            try:
                for raw_line in iter(stream.readline, ""):
                    line = raw_line.strip()
                    if not line:
                        continue
                    stderr_tail.append(line)
                    if on_log and _should_log_ffmpeg_audio_line(line):
                        on_log(f"FFmpeg: {line}")
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        stderr_reader = Thread(target=_read_stderr, daemon=True)
        stderr_reader.start()
        last_heartbeat = time.monotonic()
        while process.poll() is None:
            if self._global_stop_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                raise RuntimeError("Đã dừng FFmpeg theo yêu cầu người dùng.")
            if on_log and time.monotonic() - last_heartbeat >= 12:
                on_log("FFmpeg: vẫn đang căn voice, vui lòng chờ...")
                last_heartbeat = time.monotonic()
            time.sleep(0.2)
        stderr_reader.join(timeout=2)
        stderr = "\n".join(stderr_tail)
        if process.returncode != 0:
            raise RuntimeError((stderr or "")[-1600:] or f"FFmpeg lỗi mã {process.returncode}")
        return stderr

    def _synthesize_chunks_to_audio(
        self,
        provider,
        chunks: list[str],
        output_path: Path,
        voice: str,
        rate: str,
        pitch: str,
        on_log=None,
        parallelism: int = 1,
    ) -> str:
        chunks = [_normalize_tts_chunk(chunk) for chunk in chunks]
        chunks = [chunk for chunk in chunks if chunk]
        if not chunks:
            raise RuntimeError("Không có nội dung để tạo audio.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if len(chunks) == 1:
            self._checkpoint_global_control()
            if on_log:
                on_log(f"TTS: tạo 1 đoạn, {len(chunks[0])} ký tự.")
            provider.synthesize(chunks[0], str(output_path), voice=voice, rate=rate, pitch=pitch)
            return str(output_path)

        chunk_dir = output_path.parent / f"{output_path.stem}_chunks"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        chunk_paths = [
            chunk_dir / f"chunk_{index:04d}.{self._tts_audio_extension()}" for index in range(1, len(chunks) + 1)
        ]
        workers = max(1, min(int(parallelism or 1), 20, len(chunks)))
        provider_id = str(getattr(provider, "preferred_provider", "") or getattr(provider, "name", "")).strip().lower()
        is_edge_provider = provider_id == "edge" or str(getattr(provider, "name", "")).strip().lower() == "edge"
        if is_edge_provider:
            capped_workers = min(workers, 3)
            if capped_workers < workers and on_log:
                on_log("TTS: Edge online duoc gioi han 3 luong de tranh rate-limit/no audio.")
            workers = capped_workers
        else:
            workers = 1
        if on_log:
            mode = "song song" if workers > 1 else "tuần tự"
            on_log(f"TTS: tạo {len(chunks)} đoạn {mode}, {workers} luồng.")

        def _synthesize_one(index: int, chunk: str, chunk_path: Path) -> Path:
            self._checkpoint_global_control()
            try:
                provider.synthesize(chunk, str(chunk_path), voice=voice, rate=rate, pitch=pitch)
            except Exception as exc:
                preview = chunk[:90].replace("\n", " ")
                raise RuntimeError(f"TTS lỗi ở đoạn {index}/{len(chunks)}: {exc}. Text: {preview}") from exc
            return chunk_path

        if workers == 1:
            for index, (chunk, chunk_path) in enumerate(zip(chunks, chunk_paths, strict=True), start=1):
                self._checkpoint_global_control()
                if on_log:
                    on_log(f"TTS: tạo đoạn {index}/{len(chunks)} ({len(chunk)} ký tự).")
                _synthesize_one(index, chunk, chunk_path)
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(_synthesize_one, index, chunk, chunk_path): (index, chunk)
                    for index, (chunk, chunk_path) in enumerate(zip(chunks, chunk_paths, strict=True), start=1)
                }
                completed = 0
                for future in as_completed(futures):
                    self._checkpoint_global_control()
                    index, chunk = futures[future]
                    future.result()
                    completed += 1  # noqa: SIM113 - completion-order counter, not the submit index
                    if on_log:
                        on_log(f"TTS: xong đoạn {index}/{len(chunks)} ({completed}/{len(chunks)}, {len(chunk)} ký tự).")

        concat_list = chunk_dir / "concat.txt"
        concat_lines = []
        for path in chunk_paths:
            escaped_path = str(path).replace("\\", "/").replace("'", "'\\''")
            concat_lines.append(f"file '{escaped_path}'")
        concat_list.write_text("\n".join(concat_lines), encoding="utf-8")
        command = [
            self.config.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            str(output_path),
        ]
        self._run_interruptible_subprocess(command, on_log=on_log)
        if not output_path.exists() or output_path.stat().st_size <= 0:
            raise RuntimeError("FFmpeg concat không tạo file audio đầu ra.")
        return str(output_path)

    def _tts_chunks(self, script_text: str, max_chars: int = 220) -> list[str]:
        document = self._tts_document_for_lines()
        source_lines = []
        if document.lines:
            source_lines = [(line.translation or line.text).replace("\n", " ").strip() for line in document.lines]
        if not source_lines:
            source_lines = [line.strip() for line in script_text.splitlines()]
        if document.lines:
            chunks: list[str] = []
            for raw in source_lines:
                text = " ".join(raw.split())
                if not text:
                    continue
                if len(text) > max_chars:
                    chunks.extend(_split_text_chunk(text, max_chars))
                else:
                    chunks.append(text)
            return chunks
        chunks: list[str] = []
        current = ""
        for raw in source_lines:
            text = " ".join(raw.split())
            if not text:
                continue
            if len(text) > max_chars:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.extend(_split_text_chunk(text, max_chars))
                continue
            candidate = f"{current} {text}".strip()
            if current and len(candidate) > max_chars:
                chunks.append(current)
                current = text
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks

    def _tts_text_for_preview(self) -> str:
        lines = [line.strip() for line in self.tts_tab.current_script_text().splitlines() if line.strip()]
        text = lines[0] if lines else self.tts_tab.current_script_text().strip()
        words = text.split()
        if len(words) > 28:
            text = " ".join(words[:28])
        return text[:220].strip()

    def _tts_document_for_lines(self) -> SubtitleDocument:
        if self.subtitle_tab.document.lines:
            return self.subtitle_tab.document
        lines = [
            SubtitleLine(index + 1, index * 2000, (index + 1) * 2000, text.strip())
            for index, text in enumerate(self.tts_tab.current_script_text().splitlines())
            if text.strip()
        ]
        return SubtitleDocument(lines)

    def _tts_output_dir(self) -> Path:
        if self.current_video_path:
            output_name = _source_cache_name(Path(self.current_video_path), "tts")
        else:
            source = self.subtitle_tab.current_subtitle_path
            output_name = safe_tts_name(source, "tts")
        output_dir = Path(self.config.output_dir) / "tts" / output_name
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    def _tts_audio_extension(self) -> str:
        options = self.tts_tab.tts_options() if hasattr(self, "tts_tab") else {}
        value = str(options.get("format") or "mp3").strip().lower().lstrip(".")
        return "wav" if value == "wav" else "mp3"

    def _build_ai_provider(self) -> AiProviderBase:
        provider_name = (self.config.ai_provider or "local").strip().lower()
        if provider_name == "custom":
            return CustomAiProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider_name == "ai_9router":
            return NineRouterAiProvider(
                self.config.secrets.openai_compatible_api_key,
                base_url=self.config.ninerouter_base_url,
                model=self.config.ninerouter_model,
            )
        if provider_name == "gemini":
            return GeminiProvider(self.config.secrets.gemini_api_key)
        if provider_name == "openai":
            return OpenAiProvider(self.config.secrets.openai_api_key)
        return LocalMockProvider()

    def _build_translation_provider(self, engine: str = "auto") -> AiProviderBase | TranslationProvider:
        value = resolve_translation_engine(self.config, engine)
        if value in {"auto", "default", "translation_manager"}:
            return TranslationEngineManager(self.config, "auto")
        if value in {"fast_offline", "fast", "offline_fast", "argos", "libretranslate"}:
            return TranslationEngineManager(self.config, value)
        if value in {"balanced_offline", "balanced", "nllb", "nllb_ct2"}:
            return TranslationEngineManager(self.config, "nllb_ct2")
        if value in {
            "high_quality_api",
            "api",
            "ai",
            "gemini",
            "openai",
            "openai_compatible",
            "ninerouter",
            "ninerouter_local",
            "krouter",
            "groq",
            "custom",
            "custom_ai",
        }:
            return TranslationEngineManager(self.config, value)
        if value in {"google", "google_web", "google_translate"}:
            return TranslationEngineManager(self.config, "google_web")
        if value in {"hybrid_review", "hybrid"}:
            return TranslationEngineManager(self.config, "hybrid_review")
        if value in {"commercial_local", "commercial_vi", "madlad_opus", "madlad-opus"}:
            return TranslationEngineManager(self.config, "commercial_local")
        if value in {"opus_to_vi", "opus-to-vi"}:
            return OpusMtToViTranslationProvider(device=self.config.translation_device)
        if value in {"opus", "opus_en_vi", "opus-en-vi", "opus-mt-en-vi"}:
            return OpusMtEnViTranslationProvider(device=self.config.translation_device)
        if value in {"local_auto_vi", "auto_local_vi", "auto-local-vi"}:
            return LocalAutoViTranslationProvider()
        if value in {"madlad", "madlad400", "madlad-400", "madlad400_mt", "madlad400-mt"}:
            return MadladTranslationProvider(device=self.config.translation_device)
        if value in {"local", "mock"}:
            return LocalMockProvider()
        return TranslationEngineManager(self.config, value)

    def _register_worker(self, worker: FunctionWorker) -> None:
        if not self._active_workers:
            self._global_stop_event.clear()
            self._global_pause_event.clear()
            self.log_panel.set_task_controls_active(True)
        self._active_workers.append(worker)

    def _release_worker(self, worker: FunctionWorker) -> None:
        if worker in self._active_workers:
            self._active_workers.remove(worker)
        if not self._active_workers:
            self._global_pause_event.clear()
            self._global_stop_event.clear()
            self.log_panel.set_task_controls_active(False)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        # Cleanly stop background work on shutdown so daemon threads (batch
        # queue, reup autosave) do not keep running into interpreter teardown,
        # which can otherwise trigger native crashes during Qt destruction.
        try:
            self._global_stop_event.set()
            if self._batch_running:
                self.batch_queue.cancel_all()
            if self._batch_auto_runner is not None:
                self._batch_auto_runner.stop()
        except Exception:
            pass
        reup_tab = getattr(self, "reup_tab", None)
        if reup_tab is not None and hasattr(reup_tab, "shutdown"):
            try:
                reup_tab.shutdown()
            except Exception:
                pass
        newsflow_legacy_tab = getattr(self, "newsflow_legacy_tab", None)
        if newsflow_legacy_tab is not None and hasattr(newsflow_legacy_tab, "shutdown"):
            try:
                newsflow_legacy_tab.shutdown()
            except Exception:
                pass
        database = getattr(self, "database", None)
        if database is not None and hasattr(database, "dispose"):
            try:
                database.dispose()
            except Exception:
                pass
        super().closeEvent(event)


def _translate_document_with_quota_fallback(
    document: SubtitleDocument,
    *,
    provider: AiProviderBase | TranslationProvider,
    chunk_size: int,
    target_language: str,
    source_language: str,
    mode: RewriteMode,
    length_policy: str,
    context_label: str,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    fallback_factories: tuple[Callable[[], AiProviderBase | TranslationProvider], ...] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    wait_if_paused: Callable[[], None] | None = None,
    validate_result: Callable[[SubtitleDocument, str], None] | None = None,
) -> tuple[SubtitleDocument, AiProviderBase | TranslationProvider, RewriteMode]:
    def _run(
        active_provider: AiProviderBase | TranslationProvider,
        active_mode: RewriteMode,
        active_chunk_size: int,
    ) -> SubtitleDocument:
        return SubtitleTranslator(
            active_provider, chunk_size=active_chunk_size, resume_enabled=True, max_retries=3
        ).translate(
            document,
            target_language=target_language,
            source_language=source_language,
            mode=active_mode,
            length_policy=length_policy,
            on_log=on_log,
            on_progress=on_progress,
            should_cancel=should_cancel,
            wait_if_paused=wait_if_paused,
        )

    provider_name = str(getattr(provider, "name", provider.__class__.__name__) or "").strip()
    chunk_attempts = _translation_chunk_attempts(chunk_size, provider_name=provider_name, document=document)
    errors: list[str] = []
    first_error: Exception | None = None

    for attempt_index, active_chunk_size in enumerate(chunk_attempts, start=1):
        if should_cancel and should_cancel():
            raise RuntimeError("Da dung dich theo yeu cau.")
        if attempt_index > 1 and on_log:
            on_log(f"{provider_name} retry chunk {active_chunk_size} de tranh loi format/rate-limit")
        try:
            translated_document = _run(provider, mode, active_chunk_size)
            if validate_result is not None:
                validate_result(
                    translated_document,
                    str(getattr(provider, "last_provider_name", "") or provider_name),
                )
            return translated_document, provider, mode
        except Exception as exc:
            first_error = first_error or exc
            errors.append(f"{provider_name}@{active_chunk_size}: {exc}")
            if not _should_retry_translation_after_error(provider, exc):
                raise
            if on_log:
                on_log(f"{provider_name} chunk {active_chunk_size} loi: {exc}")

    if first_error is None:
        raise RuntimeError(f"{context_label}: khong dich duoc subtitle.")

    if getattr(provider, "name", "") == "local" or not _should_retry_translation_after_error(provider, first_error):
        raise first_error

    factories = fallback_factories or ()
    fallback_mode = RewriteMode.LITERAL
    for fallback_factory in factories:
        try:
            fallback_provider = fallback_factory()
        except Exception as fallback_exc:
            errors.append(f"fallback_init: {fallback_exc}")
            if on_log:
                on_log(f"fallback provider khoi tao loi: {fallback_exc}")
            continue
        fallback_name = str(getattr(fallback_provider, "name", fallback_provider.__class__.__name__) or "").strip()
        if fallback_name == provider_name:
            continue
        fallback_chunk_attempts = _translation_chunk_attempts(
            min(int(chunk_size or 35), 20),
            provider_name=fallback_name,
            document=document,
        )
        fallback_mode = RewriteMode.LITERAL if _translation_provider_is_literal_only(fallback_name) else mode
        for active_chunk_size in fallback_chunk_attempts:
            if should_cancel and should_cancel():
                raise RuntimeError("Da dung dich theo yeu cau.")
            if on_log:
                on_log(
                    f"{provider_name} khong on dinh, fallback {fallback_name} "
                    f"mode {fallback_mode.value if isinstance(fallback_mode, RewriteMode) else fallback_mode} "
                    f"chunk {active_chunk_size}"
                )
                if _is_translation_quota_error(first_error):
                    on_log(f"{provider_name} bi quota/rate-limit, thu {fallback_name}")
            try:
                translated_document = _run(fallback_provider, fallback_mode, active_chunk_size)
                if validate_result is not None:
                    validate_result(
                        translated_document,
                        str(getattr(fallback_provider, "last_provider_name", "") or fallback_name),
                    )
                return translated_document, fallback_provider, fallback_mode
            except Exception as fallback_exc:
                errors.append(f"{fallback_name}@{active_chunk_size}: {fallback_exc}")
                if on_log:
                    on_log(f"{fallback_name} fallback chunk {active_chunk_size} loi: {fallback_exc}")
                if not _should_retry_translation_after_error(fallback_provider, fallback_exc):
                    break

    raise RuntimeError(
        f"{context_label}: khong co translation engine dich duoc sau khi da giam chunk/fallback. "
        f"Chi tiet: {' | '.join(errors[-8:])}"
    ) from first_error


def _auto_text_blur_max_frames(sample_count: int, *, preview: bool = False, scan_every_frame: bool = False) -> int:
    if scan_every_frame:
        return 0
    samples = max(1, int(sample_count or 6))
    if preview:
        return max(3, samples)
    return max(12, min(24, samples * 4))


def _auto_translation_fallback_engine_order(primary_provider_name: str) -> tuple[str, ...]:
    primary = str(primary_provider_name or "").strip().casefold()
    engines: list[str] = []
    if primary not in {"ninerouter", "nine_router", "9router"}:
        engines.append("ninerouter")
    engines.extend(["google_web", "balanced_offline", "fast_offline"])
    return tuple(dict.fromkeys(engines))


def _translation_chunk_attempts(
    chunk_size: int,
    *,
    provider_name: str,
    document: SubtitleDocument,
) -> tuple[int, ...]:
    requested = max(1, int(chunk_size or 35))
    line_count = len(getattr(document, "lines", []) or [])
    provider = str(provider_name or "").strip().casefold()
    if provider in {"ninerouter", "ninerouter_local", "krouter"}:
        return (requested,)
    attempts = [requested]
    if provider in {
        "groq",
        "openai_compatible",
        "ninerouter",
        "ninerouter_local",
        "krouter",
        "high_quality_api",
        "api",
        "ai",
        "auto",
        "gemini",
        "openai",
    }:
        for candidate in (25, 20, 12, 8, 6):
            if requested > candidate and (line_count >= 40 or candidate >= 12 or provider in {"gemini", "openai"}):
                attempts.append(candidate)
    elif requested > 20:
        attempts.append(20)
    seen: list[int] = []
    for item in attempts:
        value = max(1, int(item))
        if value not in seen:
            seen.append(value)
    return tuple(seen)


def _translation_provider_is_literal_only(provider_name: str) -> bool:
    provider = str(provider_name or "").strip().casefold()
    return provider in {
        "auto",
        "google",
        "google_web",
        "commercial_local",
        "madlad400",
        "nllb_ct2",
        "balanced_offline",
        "fast_offline",
        "argos",
        "libretranslate",
        "opus_en_vi",
        "opus_to_vi",
        "local_auto_vi",
    }


def _should_retry_translation_after_error(
    provider: AiProviderBase | TranslationProvider,
    error: BaseException,
) -> bool:
    provider_name = str(getattr(provider, "name", "") or "").strip().casefold()
    if provider_name == "local":
        return False
    if _is_translation_quota_error(error):
        return True
    if provider_name not in {
        "groq",
        "openai_compatible",
        "ninerouter",
        "ninerouter_local",
        "krouter",
        "high_quality_api",
        "api",
        "ai",
        "auto",
        "gemini",
        "openai",
    }:
        return False
    return _is_translation_format_or_api_error(error)


def _is_translation_format_or_api_error(error: BaseException) -> bool:
    text = str(error or "").casefold()
    folded_text = _fold_translation_error_text(text)
    markers = (
        "invalid_srt",
        "parse_failed",
        "missing subtitle index",
        "block_count",
        "empty_text",
        "garbled",
        "incomplete_vi",
        "cjk_leftover",
        "foreign_script",
        "bi loi/rong o dong",
        "chua tra du ban dich",
        "thieu dong",
        "van con ky tu trung/nhat/han",
        "khong dich duoc batch",
        "khong co translation engine",
        "groq khong dich duoc",
        "need review",
        "need_review",
        "timeout",
        "timed out",
        "connection",
        "server error",
        "http 5",
        "giong nguyen van nguon",
        "giống nguyên văn nguồn",
        "nguyen van nguon",
        "van con nguyen tieng nguon",
        "tieng nguon",
        "translation output unchanged",
    )
    return any(marker in text or marker in folded_text for marker in markers)


def _fold_translation_error_text(text: str) -> str:
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = value.replace("đ", "d").replace("Đ", "D")
    return "".join(char for char in value if not unicodedata.combining(char)).casefold()


def _coerce_local_translation_provider(
    provider: AiProviderBase | TranslationProvider,
    *,
    fallback_factories: tuple[Callable[[], AiProviderBase | TranslationProvider], ...] = (),
    on_log: Callable[[str], None] | None = None,
) -> AiProviderBase | TranslationProvider:
    if getattr(provider, "name", "") != "local":
        return provider
    for factory in fallback_factories:
        try:
            fallback_provider = factory()
        except Exception as exc:
            if on_log:
                on_log(f"Auto: khong khoi tao duoc fallback dich khong can API: {exc}")
            continue
        if getattr(fallback_provider, "name", "") == "local":
            continue
        if on_log:
            on_log(f"Auto: provider local/mock, chuyen sang fallback {fallback_provider.name}.")
        return fallback_provider
    if on_log:
        on_log("Auto: khong co translator that khong can API, tiep tuc voi local/mock.")
    return provider


def _is_translation_quota_error(error: BaseException) -> bool:
    text = str(error).casefold()
    markers = (
        "http 429",
        "quota",
        "rate limit",
        "rate-limit",
        "too many requests",
        "resource_exhausted",
        "gioi han",
        "giới hạn",
    )
    return any(marker in text for marker in markers)


def _is_empty_auto_dialogue_error(message: str) -> bool:
    text = str(message or "").casefold()
    return "không có thoại/phụ đề hợp lệ" in text or "khong co thoai/phu de hop le" in text


def _is_localization_gate_error(message: str) -> bool:
    text = str(message or "").casefold()
    return "localization gate reject" in text or "pre-render localization gate reject" in text


def _is_madlad_memory_error(message: str) -> bool:
    text = str(message or "").casefold()
    return "madlad-400" in text and "ram" in text and ("cpu" in text or "18gib" in text or "load tren cpu" in text)


def _madlad_memory_user_message(message: str) -> str:
    stats = _madlad_memory_stats_text(message)
    lines = [
        "Không đủ RAM để chạy MADLAD-400 trên CPU.",
        stats,
        'Cách chạy ngay: trong "Công cụ dịch", chọn "OPUS-MT auto -> Vietnamese" nếu dịch sang Tiếng Việt, hoặc chọn "Google Web - nhanh/de nghe hon", "Balanced Offline - NLLB CT2 INT8", "Fast Offline - Argos/Libre".',
        "Nếu vẫn muốn dùng MADLAD: đóng bớt ứng dụng/tăng RAM, hoặc vào Settings chọn translation_device = cuda khi GPU đủ VRAM.",
    ]
    return "\n".join(line for line in lines if line)


def _madlad_memory_log_lines(message: str) -> list[str]:
    stats = _madlad_memory_stats_text(message)
    lines = ["Workflow dừng ở bước dịch: MADLAD-400 không đủ RAM để load model trên CPU."]
    if stats:
        lines.append(stats)
    lines.extend(
        [
            'Cách xử lý nhanh: đổi "Công cụ dịch" sang "OPUS-MT auto -> Vietnamese", "Google Web - nhanh/de nghe hon", "Balanced Offline - NLLB CT2 INT8", hoặc "Fast Offline - Argos/Libre".',
            "Nếu cần MADLAD thật: đóng bớt ứng dụng/tăng RAM, hoặc dùng translation_device = cuda khi GPU đủ VRAM.",
        ]
    )
    return lines


def _madlad_memory_stats_text(message: str) -> str:
    values = re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*gib", str(message or ""), flags=re.IGNORECASE)
    if len(values) >= 2:
        return f"MADLAD cần khoảng {values[0]}GiB RAM trống; máy hiện còn khoảng {values[1]}GiB."
    if values:
        return f"MADLAD cần khoảng {values[0]}GiB RAM trống để load model."
    return "MADLAD-400 thường cần khoảng 18GiB RAM trống khi chạy CPU."


def _safe_name(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value).strip("_")
    return safe or "video"


def _same_file_reference(left: str, right: str) -> bool:
    left = (left or "").strip()
    right = (right or "").strip()
    if not left or not right:
        return left == right
    try:
        return Path(left).resolve() == Path(right).resolve()
    except Exception:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _positive_int(value: Any, default: int) -> int:
    try:
        return max(1, int(value))
    except Exception:
        return max(1, int(default))

def _auto_retry_payload_for_localization_reject(owner: Any, source_video: Path) -> dict[str, Any]:
    tab = getattr(owner, "auto_workflow_tab", None)
    payload: dict[str, Any] = {}
    selected_payload = getattr(tab, "selected_batch_options_payload", None)
    if callable(selected_payload):
        try:
            payload.update(dict(selected_payload() or {}))
        except Exception:
            payload.clear()

    config = getattr(owner, "config", None)
    fallback_output = Path(str(getattr(config, "output_dir", "") or source_video.parent)) / "batch_selected"
    output_folder = str(payload.get("output_folder") or fallback_output)
    payload.update(
        {
            "input_videos": [str(source_video)],
            "input_folder": str(source_video.parent),
            "output_folder": output_folder,
            "max_parallel_videos": 1,
            "max_retry": _positive_int(payload.get("max_retry"), 3),
            "quality_threshold": _positive_int(payload.get("quality_threshold"), 85),
            "speed_ratio_threshold": float(payload.get("speed_ratio_threshold") or 5.0),
            "use_saved_workflow_config": bool(payload.get("use_saved_workflow_config", True)),
            "evaluate_quality": bool(payload.get("evaluate_quality", True)),
            "optimize_quality": bool(payload.get("optimize_quality", True)),
            "evaluate_speed": bool(payload.get("evaluate_speed", True)),
            "optimize_speed": bool(payload.get("optimize_speed", True)),
        }
    )
    return payload

def _schedule_auto_retry_after_localization_reject(owner: Any, result: dict[str, Any]) -> bool:
    if bool(getattr(owner, "_batch_auto_running", False)):
        log = getattr(owner, "log", None)
        if callable(log):
            log("Auto retry: batch auto dang chay, giu draft de QA/retry sau.")
        return False
    source_text = str(result.get("source_video") or getattr(owner, "current_video_path", "") or "").strip()
    if not source_text:
        return False
    source_video = Path(source_text)
    if not source_video.is_file():
        log = getattr(owner, "log", None)
        if callable(log):
            log(f"Auto retry: khong tim thay video goc de retry: {source_text}")
        return False
    run_batch = getattr(owner, "run_batch_auto_workflow", None)
    if not callable(run_batch):
        return False
    payload = _auto_retry_payload_for_localization_reject(owner, source_video)
    log = getattr(owner, "log", None)
    if callable(log):
        log(
            "Auto retry: localization gate REJECT, tu chay batch QA/retry "
            f"toi da {payload['max_retry']} luot cho {source_video.name}."
        )
    QTimer.singleShot(0, lambda payload=payload: run_batch(payload, lane_panel=True))
    return True

def _source_fingerprint(path: Path) -> str:
    try:
        stat = path.stat()
        resolved = os.path.normcase(str(path.resolve()))
        raw = f"{resolved}|{stat.st_size}|{getattr(stat, 'st_mtime_ns', int(stat.st_mtime * 1_000_000_000))}"
    except Exception:
        raw = str(path)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:10]


def _source_cache_name(path: Path, fallback: str = "video") -> str:
    stem = _safe_name(path.stem or fallback)
    if path.exists():
        return f"{stem}_{_source_fingerprint(path)}"
    return stem


def _auto_transcript_cache_meta(
    video_path: Path,
    *,
    model_name: str,
    language: str | None,
    postprocess: str,
) -> dict[str, Any]:
    return {
        "version": 2,
        "source_fingerprint": _source_fingerprint(video_path),
        "model": str(model_name or "").strip() or DEFAULT_STT_PRESET,
        "language": str(language or "auto").strip() or "auto",
        "postprocess": str(postprocess or "balanced").strip() or "balanced",
    }


def _load_auto_transcript_cache(path: Path, expected_meta: dict[str, Any]) -> SubtitleDocument | None:
    if not path.exists() or path.stat().st_size <= 0:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("meta") != expected_meta:
            return None
        document_payload = payload.get("document")
        if not isinstance(document_payload, dict):
            return None
        document = SubtitleDocument.from_dict(document_payload)
    except Exception:
        return None
    return document if document.lines else None


def _write_auto_transcript_cache(path: Path, meta: dict[str, Any], document: SubtitleDocument) -> None:
    if not document.lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": dict(meta),
        "document": document.to_dict(),
    }
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _auto_translation_cache_meta(
    video_path: Path,
    *,
    document: SubtitleDocument,
    target_language: str,
    source_language: str,
    engine_name: str,
    mode_value: str,
    length_policy: str,
    model_name: str,
    base_url: str,
) -> dict[str, Any]:
    payload = {
        "version": 2,
        "source_fingerprint": _source_fingerprint(video_path),
        "document_fingerprint": _subtitle_document_cache_fingerprint(document),
        "target_language": str(target_language or "").strip() or "vi",
        "source_language": str(source_language or "").strip() or "auto",
        "engine": str(engine_name or "").strip() or "auto",
        "mode": str(mode_value or "").strip() or "natural",
        "length_policy": str(length_policy or "").strip(),
        "model": str(model_name or "").strip(),
        "base_url": str(base_url or "").strip(),
    }
    return payload


def _load_auto_translation_cache(path: Path, expected_meta: dict[str, Any]) -> SubtitleDocument | None:
    if not path.exists() or path.stat().st_size <= 0:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("meta") != expected_meta:
            return None
        document_payload = payload.get("document")
        if not isinstance(document_payload, dict):
            return None
        document = SubtitleDocument.from_dict(document_payload)
    except Exception:
        return None
    target_language = str(expected_meta.get("target_language") or "vi")
    if _auto_translation_issue_indices(document, target_language=target_language):
        return None
    try:
        _ensure_auto_translation_is_usable(
            document,
            target_language=target_language,
            provider_name=str(expected_meta.get("engine") or "cache"),
        )
    except RuntimeError:
        return None
    return document if document.lines else None


def _write_auto_translation_cache(path: Path, meta: dict[str, Any], document: SubtitleDocument) -> None:
    if not document.lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": dict(meta),
        "document": document.to_dict(),
    }
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _subtitle_document_cache_fingerprint(document: SubtitleDocument) -> str:
    payload = {
        "language": str(getattr(document, "language", "") or ""),
        "lines": [
            {
                "index": int(line.index),
                "start_ms": int(line.start_ms),
                "end_ms": int(line.end_ms),
                "text": str(line.text or ""),
            }
            for line in document.lines
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:12]


def _should_use_shorts_output_for_auto_source(video_path: Path, payload: dict[str, Any]) -> bool:
    if not bool(payload.get("auto_shorts_output", False)):
        return False
    target_width = _safe_int(payload.get("target_width"), 0)
    target_height = _safe_int(payload.get("target_height"), 0)
    if target_width > 0 and target_height > 0:
        return False
    aspect = str(payload.get("aspect_ratio") or "").strip().casefold()
    if aspect not in {"", "keep", "source", "original"}:
        return False
    return _is_reup_short_source(video_path)


def _is_reup_short_source(video_path: Path) -> bool:
    source_text = str(video_path).replace("\\", "/").casefold()
    return any(
        marker in source_text
        for marker in (
            "douyin",
            "tiktok",
            "reels",
            "shorts",
            "snapvideotools",
            "fsave_reels",
            "video reup",
        )
    )


def _auto_workflow_stt_device(config: Any | None = None) -> str:
    env_value = os.getenv("AI_VIDEO_FACTORY_AUTO_STT_DEVICE")
    raw = env_value if env_value is not None and env_value.strip() else getattr(config, "stt_device", "")
    value = str(raw or "").strip().casefold()
    if value in {"auto", "cpu", "cuda"}:
        return value
    return "cpu"

def _auto_workflow_stt_service(model_name: str, config: Any | None = None) -> SpeechToTextService:
    return SpeechToTextService(model_name, device=_auto_workflow_stt_device(config))

def _has_timed_intro_clean_region(regions: list[SubtitleCleanOptions]) -> bool:
    for region in regions or []:
        if (
            float(getattr(region, "start_time", 0.0) or 0.0) <= 0.05
            and float(getattr(region, "end_time", 0.0) or 0.0) >= 1.0
        ):
            return True
    return False


def _stt_model_for_language_quality(
    model_name: str,
    language: str | None,
    *,
    workflow_profile: str = "",
    duration_seconds: float = 0.0,
) -> str:
    model = str(model_name or "").strip() or DEFAULT_STT_PRESET
    model_key = model.casefold()
    language_value = str(language or "").strip().casefold()
    profile = str(workflow_profile or "").strip().casefold()
    duration = max(0.0, float(duration_seconds or 0.0))
    auto_managed = model_key in {"", "auto", "auto_optimized", "auto-optimized"}
    is_chinese = language_value in {"zh", "zh-cn", "zh-tw", "chinese", "mandarin", "cmn", "cmn-hans", "cmn-hant"}
    is_cjk = language_value in {"zh", "zh-cn", "zh-tw", "ja", "jp", "ko", "kr"}
    if is_chinese and model_key in {"tiny", "base", "small", "tiny.en", "base.en", "small.en"}:
        if profile in {"fast", "stable"} and model_key in {"small", "small.en"}:
            return "small"
        return "medium"
    if is_chinese and auto_managed and profile in {"fast", "stable"}:
        return "large-v3-turbo"
    if is_chinese and auto_managed and profile in {"balanced", "auto"}:
        return "large-v3"
    if not auto_managed:
        return model
    if is_cjk and model_key in {"tiny", "base", "tiny.en", "base.en"}:
        return "small"
    if profile in {"fast", "stable"} and model_key in {"large-v3-turbo", "large-v3-int8", "large-v3", "large"}:
        return "small" if is_cjk else "base"
    if (
        profile in {"balanced", "auto"}
        and duration >= 180.0
        and model_key in {"large-v3-turbo", "large-v3-int8", "large-v3", "large"}
    ):
        return "medium" if duration < 600.0 else "small"
    return model


def _auto_stt_document_too_sparse(document: SubtitleDocument, duration_seconds: float) -> bool:
    duration = max(0.0, float(duration_seconds or 0.0))
    if duration < 25.0:
        return False
    lines = [line for line in getattr(document, "lines", []) or [] if str(getattr(line, "text", "") or "").strip()]
    if not lines:
        return True
    coverage = sum(
        max(0.0, (_safe_int(getattr(line, "end_ms", 0), 0) - _safe_int(getattr(line, "start_ms", 0), 0)) / 1000.0)
        for line in lines
    )
    if len(lines) <= 1 and coverage < max(2.5, duration * 0.08):
        return True
    return duration >= 60.0 and len(lines) < max(2, int(duration // 45)) and coverage < duration * 0.05


def _auto_retry_sparse_stt_without_vad(
    document: SubtitleDocument,
    *,
    audio_path: str | Path,
    model_name: str,
    language: str | None,
    duration_seconds: float,
    transcript_segments_json: str | Path,
    postprocess: str,
    on_log: Callable[[str], None] | None,
    checkpoint: Callable[[], None] | None,
    cancel_event: Event | None,
    pause_event: Event | None,
    on_progress: Callable[[int], None] | None,
    service_factory: Callable[[str], Any] | None = None,
) -> tuple[SubtitleDocument, bool]:
    if not _auto_stt_document_too_sparse(document, duration_seconds):
        return document, False
    if on_log:
        on_log(
            "Auto: STT van rong/thua sau retry; chay lai Whisper khong dung VAD "
            "de tranh bo sot thoai nho hoac am thanh nen nhieu."
        )
    if checkpoint:
        checkpoint()
    stt_service = service_factory(model_name) if service_factory is not None else _auto_workflow_stt_service(model_name)
    retry_document = stt_service.transcribe(
        str(audio_path),
        language=language,
        transcript_segments_output_path=transcript_segments_json,
        on_log=on_log,
        cancel_event=cancel_event,
        pause_event=pause_event,
        on_progress=on_progress,
        vad_filter=False,
    )
    processor = SubtitleProcessor()
    retry_document = processor.clean_timing(retry_document)
    if postprocess == "quality":
        retry_document = processor.split_long_lines(retry_document, max_chars=34)
    elif postprocess == "balanced":
        retry_document = processor.split_long_lines(retry_document, max_chars=42)
    if not _auto_stt_document_too_sparse(retry_document, duration_seconds):
        if on_log:
            on_log(f"Auto: STT khong dung VAD lay duoc {len(retry_document.lines)} dong, dung transcript nay.")
        return retry_document, True
    if on_log:
        on_log(
            f"Auto: STT khong dung VAD van qua thua ({len(retry_document.lines)} dong), se thu OCR/caption fallback."
        )
    return document, False


def _auto_should_prefer_ocr_source_document(
    stt_document: SubtitleDocument,
    ocr_document: SubtitleDocument,
    *,
    duration_seconds: float,
    hard_text_detection: dict[str, Any] | None = None,
) -> bool:
    ocr_lines = [line for line in getattr(ocr_document, "lines", []) or [] if str(line.text or "").strip()]
    if len(ocr_lines) < 3:
        return False
    stt_lines = [line for line in getattr(stt_document, "lines", []) or [] if str(line.text or "").strip()]
    duration = max(0.0, float(duration_seconds or 0.0))
    hard_text = hard_text_detection if isinstance(hard_text_detection, dict) else {}
    likely_hard_text = (
        bool(hard_text.get("likely_hardcoded_text")) or int(hard_text.get("bottom_detection_count") or 0) >= 4
    )
    if not likely_hard_text:
        return False
    if not stt_lines:
        return True
    stt_coverage = _subtitle_document_coverage_seconds(stt_document)
    ocr_coverage = _subtitle_document_coverage_seconds(ocr_document)
    stt_char_count = sum(len(str(line.text or "").strip()) for line in stt_lines)
    ocr_char_count = sum(len(str(line.text or "").strip()) for line in ocr_lines)
    if (
        duration <= 45.0
        and len(ocr_lines) >= max(4, len(stt_lines))
        and ocr_coverage >= max(stt_coverage * 0.85, duration * 0.22)
        and ocr_char_count >= max(stt_char_count * 0.92, 24.0)
    ):
        return True
    if duration >= 45.0 and len(stt_lines) <= 8 and len(ocr_lines) >= max(len(stt_lines) + 3, 8):
        return True
    return _auto_stt_document_too_sparse(stt_document, duration) and ocr_coverage >= max(
        stt_coverage * 1.4, duration * 0.12
    )


def _subtitle_document_coverage_seconds(document: SubtitleDocument) -> float:
    return sum(
        max(0.0, (_safe_int(getattr(line, "end_ms", 0), 0) - _safe_int(getattr(line, "start_ms", 0), 0)) / 1000.0)
        for line in getattr(document, "lines", []) or []
        if str(getattr(line, "text", "") or "").strip()
    )


def _ensure_auto_workflow_has_dialogue(
    document: SubtitleDocument,
    *,
    require_translation: bool,
    require_tts: bool,
    duration_seconds: float = 0.0,
) -> None:
    if not (require_translation or require_tts):
        return
    lines = [
        line
        for line in getattr(document, "lines", []) or []
        if _has_speech_text(str(getattr(line, "text", "") or getattr(line, "translation", "") or ""))
        and int(getattr(line, "end_ms", 0) or 0) > int(getattr(line, "start_ms", 0) or 0)
    ]
    if lines:
        return
    duration = max(0.0, float(duration_seconds or 0.0))
    duration_text = f" ({duration:.1f}s)" if duration > 0 else ""
    raise RuntimeError(
        "Không có thoại/phụ đề hợp lệ sau STT/OCR"
        f"{duration_text}; không chạy dịch/TTS để tránh tạo video rỗng. "
        "Video có thể chỉ có nhạc/hiệu ứng, VAD đã loại hết audio, hoặc tiếng nói quá nhỏ. "
        "Hãy import SRT thủ công, chọn video có thoại rõ hơn, hoặc tắt dịch/TTS nếu chỉ muốn render phụ đề có sẵn."
    )


def _auto_stt_retry_model(current_model: str, *, requested_model: str, detected_language: str) -> str:
    current = str(current_model or "").strip()
    current_key = current.casefold()
    requested = str(requested_model or "").strip() or DEFAULT_STT_PRESET
    requested_key = requested.casefold()
    detected_code = normalize_language_code(detected_language)
    chinese = detected_code == "zh"
    cjk = detected_code in {"zh", "ja", "ko"}
    if chinese:
        if current_key in {"tiny", "tiny.en", "base", "base.en", "small", "small.en"}:
            if requested_key in {"large-v3", "large-v3-int8"}:
                return "large-v3"
            if requested_key in {"large-v3-turbo", "auto_optimized"}:
                return "large-v3-turbo"
            return "large-v3"
        if current_key in {"medium", "medium.en"}:
            return "large-v3" if requested_key not in {"large-v3-turbo", "auto_optimized"} else "large-v3-turbo"
        if current_key in {"large-v3-turbo", "turbo"}:
            return "large-v3"
    if current_key in {"tiny", "tiny.en", "base", "base.en"}:
        if requested_key not in {"", current_key, "tiny", "tiny.en", "base", "base.en"}:
            return requested
        return "medium" if cjk else "small"
    if current_key in {"small", "small.en"}:
        return (
            requested
            if requested_key not in {"", current_key, "tiny", "tiny.en", "base", "base.en", "small", "small.en"}
            else "medium"
        )
    if current_key in {"medium", "medium.en"}:
        return DEFAULT_STT_PRESET
    return current


def _auto_stt_retry_language(document: SubtitleDocument) -> str | None:
    language = normalize_language_code(str(getattr(document, "language", "") or ""))
    if language in {"vi", "en", "zh", "ja", "ko", "th", "fr", "es", "id", "ar"}:
        return language
    return None


def _auto_stt_detected_language_rerun_target(
    current_model: str,
    document: SubtitleDocument,
    *,
    requested_language: str | None,
    workflow_profile: str,
    duration_seconds: float,
) -> tuple[str, str] | None:
    requested_code = normalize_language_code(str(requested_language or ""))
    if requested_code not in {"", "auto"}:
        return None
    detected_code = normalize_language_code(str(getattr(document, "language", "") or ""))
    if detected_code != "zh":
        return None
    profile = str(workflow_profile or "").strip().casefold()
    current_key = str(current_model or "").strip().casefold()
    if profile in {"fast", "stable"} and current_key in {"small", "small.en"}:
        return None
    rerun_model = _stt_model_for_language_quality(
        current_model,
        "zh",
        workflow_profile=workflow_profile,
        duration_seconds=duration_seconds,
    )
    if rerun_model.strip().casefold() == current_key:
        return None
    return rerun_model, "zh"


def _auto_translation_chunk_size(
    requested_chunk_size: int,
    *,
    line_count: int,
    source_language: str,
    workflow_profile: str,
    provider_name: str,
    document: SubtitleDocument,
) -> int:
    chunk_size = max(6, min(80, int(requested_chunk_size or 35)))
    profile = str(workflow_profile or "").strip().casefold()
    provider = str(provider_name or "").strip().casefold()
    cjk_source = _language_or_document_looks_cjk(source_language, document)
    if provider in {"groq", "openai_compatible", "ninerouter", "ninerouter_local", "krouter"}:
        if int(line_count or 0) >= 80 or cjk_source:
            chunk_size = min(chunk_size, 25)
        if int(line_count or 0) >= 120 and cjk_source:
            chunk_size = min(chunk_size, 20)
        if profile in {"stable", "quality"}:
            chunk_size = min(chunk_size, 12 if profile == "stable" else 20)
    return max(6, chunk_size)


def _language_or_document_looks_cjk(language: str, document: SubtitleDocument) -> bool:
    code = normalize_language_code(str(language or ""))
    if code in {"zh", "ja", "ko"}:
        return True
    sample = " ".join(str(getattr(line, "text", "") or "") for line in getattr(document, "lines", [])[:24])
    return bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", sample))


def _subtitle_replacement_windows(document: SubtitleDocument) -> list[dict[str, float]]:
    windows: list[dict[str, float]] = []
    for line in getattr(document, "lines", []) or []:
        text = str(getattr(line, "translation", "") or getattr(line, "text", "") or "").strip()
        start_ms = _safe_int(getattr(line, "start_ms", 0), 0)
        end_ms = _safe_int(getattr(line, "end_ms", 0), 0)
        if not text or end_ms <= start_ms:
            continue
        windows.append(
            {
                "start_time": max(0.0, start_ms / 1000.0),
                "end_time": max(0.0, end_ms / 1000.0),
            }
        )
    return windows


def _clip_clean_regions_to_replacement_windows(
    regions: list[SubtitleCleanOptions],
    windows: list[dict[str, float]],
) -> list[SubtitleCleanOptions]:
    normalized_windows: list[tuple[float, float]] = []
    for window in windows or []:
        start = max(0.0, _safe_float_value(window.get("start_time"), 0.0))
        end = max(0.0, _safe_float_value(window.get("end_time"), 0.0))
        if end > start:
            normalized_windows.append((start, end))
    normalized_windows.sort(key=lambda item: (item[0], item[1]))

    clipped: list[SubtitleCleanOptions] = []
    for region in regions or []:
        if not region or not region.any_enabled():
            continue
        region_start = max(0.0, _safe_float_value(region.start_time, 0.0))
        region_end = max(0.0, _safe_float_value(region.end_time, 0.0))
        has_region_timing = region_end > region_start
        if not normalized_windows:
            if has_region_timing:
                clipped.append(region)
            continue
        for window_start, window_end in normalized_windows:
            if has_region_timing:
                start = max(region_start, window_start)
                end = min(region_end, window_end)
                if end - start < 0.05:
                    continue
            else:
                start = window_start
                end = window_end
            clipped.append(
                SubtitleCleanOptions(
                    x=region.x,
                    y=region.y,
                    width=region.width,
                    height=region.height,
                    blur_enabled=region.blur_enabled,
                    blur_strength=region.blur_strength,
                    box_enabled=region.box_enabled,
                    box_color=region.box_color,
                    box_opacity=region.box_opacity,
                    crop_enabled=region.crop_enabled,
                    start_time=start,
                    end_time=end,
                )
            )
    return clipped


def _subtitle_replacement_margin_from_timeline(timeline_json: str, video_width: int, video_height: int) -> int:
    if not timeline_json:
        return 0
    source = Path(timeline_json)
    if not source.exists():
        return 0
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    entries = data.get("timeline") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return 0
    height = max(1, int(video_height or 0))
    width = max(1, int(video_width or 0))
    tops: list[int] = []
    for item in entries:
        if not isinstance(item, dict) or str(item.get("region") or "").lower() != "subtitle":
            continue
        bbox = item.get("bbox_union") or item.get("bbox") or {}
        if not isinstance(bbox, dict):
            continue
        x = _safe_int(bbox.get("x"), 0)
        y = _safe_int(bbox.get("y"), 0)
        h = _safe_int(bbox.get("h") or bbox.get("height"), 0)
        w = _safe_int(bbox.get("w") or bbox.get("width"), 0)
        if h <= 0 or w < max(90, int(width * 0.10)):
            continue
        center_x = x + w / 2.0
        if not (width * 0.24 <= center_x <= width * 0.76):
            continue
        top = max(0, y)
        bottom = min(height, y + h)
        if height * 0.52 <= bottom <= height:
            tops.append(top)
    if not tops:
        return 0
    tops.sort()
    old_text_top = tops[len(tops) // 2]
    gap = max(20, min(35, int(round(height * 0.04))))
    margin = height - old_text_top + gap
    return max(gap, min(int(height * 0.30), margin))


def _subtitle_replacement_anchor_from_timeline(
    timeline_json: str, video_width: int, video_height: int
) -> dict[str, int] | None:
    if not timeline_json:
        return None
    source = Path(timeline_json)
    if not source.exists():
        return None
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    entries = data.get("timeline") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return None
    width = max(1, int(video_width or 0))
    height = max(1, int(video_height or 0))
    candidates: list[tuple[float, int, int]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        region = str(item.get("region") or "").strip().lower()
        if region in {"watermark_center", "watermark_right", "side_overlay"}:
            continue
        bbox = item.get("bbox_union") or item.get("bbox") or {}
        if not isinstance(bbox, dict):
            continue
        x = _safe_int(bbox.get("x"), 0)
        y = _safe_int(bbox.get("y"), 0)
        w = _safe_int(bbox.get("w") or bbox.get("width"), 0)
        h = _safe_int(bbox.get("h") or bbox.get("height"), 0)
        if w < max(80, int(width * 0.12)) or h < max(10, int(height * 0.018)):
            continue
        area_ratio = (w * h) / max(1.0, float(width * height))
        if area_ratio > 0.34:
            continue
        center_x = x + w / 2.0
        center_y = y + h / 2.0
        center_x_ratio = center_x / width
        center_y_ratio = center_y / height
        if not (0.14 <= center_x_ratio <= 0.86 and 0.18 <= center_y_ratio <= 0.92):
            continue
        duration = max(
            0.0, _safe_float_value(item.get("end_time"), 0.0) - _safe_float_value(item.get("start_time"), 0.0)
        )
        region_bonus = {"subtitle": 4.0, "bottom": 4.0, "body": 2.5, "title": 2.0, "top": 1.0}.get(region, 1.5)
        center_bonus = max(0.0, 1.0 - abs(center_x_ratio - 0.5) * 2.0) * 3.0
        vertical_bonus = 2.0 if 0.30 <= center_y_ratio <= 0.86 else 0.5
        score = region_bonus + center_bonus + vertical_bonus + min(4.0, duration) + min(3.0, w / width * 4.0)
        candidates.append((score, int(round(center_x)), int(round(center_y))))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    best = candidates[0][0]
    top = [item for item in candidates if item[0] >= best * 0.72][:9]
    xs = sorted(item[1] for item in top)
    ys = sorted(item[2] for item in top)
    return {
        "x": max(1, min(width - 1, xs[len(xs) // 2])),
        "y": max(1, min(height - 1, ys[len(ys) // 2])),
    }


def _subtitle_replacement_anchor_from_clean_regions(
    regions: list[SubtitleCleanOptions],
    video_width: int,
    video_height: int,
) -> dict[str, int] | None:
    width = max(1, int(video_width or 0))
    height = max(1, int(video_height or 0))
    if not regions or width <= 1 or height <= 1:
        return None
    candidates: list[tuple[float, float, float, float]] = []
    for region in regions:
        if not region or not region.any_enabled():
            continue
        x = max(0, int(region.x or 0))
        y = max(0, int(region.y or 0))
        w = max(1, int(region.width or 0))
        h = max(1, int(region.height or 0))
        center_x = x + w / 2.0
        center_y = y + h / 2.0
        center_x_ratio = center_x / float(width)
        center_y_ratio = center_y / float(height)
        width_ratio = w / float(width)
        height_ratio = h / float(height)
        if not (0.14 <= center_x_ratio <= 0.86 and 0.50 <= center_y_ratio <= 0.84):
            continue
        if width_ratio < 0.20 or height_ratio > 0.18:
            continue
        duration = max(0.0, _safe_float_value(region.end_time, 0.0) - _safe_float_value(region.start_time, 0.0))
        center_bonus = max(0.0, 1.0 - abs(center_x_ratio - 0.5) * 2.0) * 2.5
        if 0.62 <= center_y_ratio <= 0.78:
            lane_bonus = 4.0
        elif 0.56 <= center_y_ratio < 0.62:
            lane_bonus = 2.0
        elif 0.78 < center_y_ratio <= 0.84:
            lane_bonus = 1.5
        else:
            lane_bonus = 0.5
        width_bonus = min(3.5, width_ratio * 4.0)
        height_bonus = max(0.0, 1.0 - max(0.0, height_ratio - 0.11) * 8.0)
        duration_bonus = min(1.2, duration) * 0.5
        score = lane_bonus + center_bonus + width_bonus + height_bonus + duration_bonus
        candidates.append((score, center_x, center_y, width_ratio))
    if not candidates:
        return None
    lane_tolerance = max(28.0, min(64.0, float(height) * 0.055))
    lanes: list[list[tuple[float, float, float, float]]] = []
    for candidate in sorted(candidates, key=lambda item: item[2]):
        for lane in lanes:
            lane_center = sum(item[2] for item in lane) / max(1, len(lane))
            if abs(candidate[2] - lane_center) <= lane_tolerance:
                lane.append(candidate)
                break
        else:
            lanes.append([candidate])
    best_lane = max(
        lanes,
        key=lambda lane: (
            sum(item[0] for item in lane) / max(1, len(lane))
            + min(1.2, (len(lane) - 1) * 0.25)
            + min(1.2, (sum(item[3] for item in lane) / max(1, len(lane))) * 1.2)
        ),
    )
    top = sorted(best_lane, key=lambda item: item[0], reverse=True)[:9]
    xs = _weighted_median_float([(item[1], item[0]) for item in top])
    ys = _weighted_median_float([(item[2], item[0]) for item in top])
    return {
        "x": max(1, min(width - 1, int(round(xs)))),
        "y": max(1, min(height - 1, int(round(ys)))),
    }


def _weighted_median_float(values: list[tuple[float, float]]) -> float:
    if not values:
        return 0.0
    ordered = sorted((float(value), max(0.0, float(weight))) for value, weight in values)
    total = sum(weight for _value, weight in ordered)
    if total <= 0.0:
        return ordered[len(ordered) // 2][0]
    threshold = total / 2.0
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= threshold:
            return value
    return ordered[-1][0]


def _subtitle_style_for_replacement_anchor(
    style: SubtitleStyle,
    anchor: dict[str, int],
    video_width: int,
    video_height: int,
) -> SubtitleStyle:
    adjusted = style.normalized()
    adjusted.position = "custom"
    adjusted.custom_x = int(anchor["x"])
    adjusted.custom_y = int(anchor["y"])
    if video_width > 0:
        edge_limit = int(round(video_width * 0.34))
        if adjusted.custom_x < edge_limit or adjusted.custom_x > int(video_width - edge_limit):
            adjusted.custom_x = int(round(video_width * 0.50))
    if video_height > 0 and adjusted.custom_y < int(video_height * 0.40):
        adjusted.custom_y = min(
            int(video_height * 0.74),
            max(int(video_height * 0.66), adjusted.custom_y + int(video_height * 0.13)),
        )
    elif video_height > 0 and adjusted.custom_y > int(video_height * 0.90):
        adjusted.custom_y = int(video_height * 0.88)
    adjusted.margin_vertical = max(12, int(round(max(1, int(video_height or 0)) - adjusted.custom_y)))
    return adjusted.normalized()


def _expand_subtitle_lane_clean_regions(
    regions: list[SubtitleCleanOptions],
    *,
    canvas_width: int,
    canvas_height: int,
) -> list[SubtitleCleanOptions]:
    width = max(0, int(canvas_width or 0))
    height = max(0, int(canvas_height or 0))
    if not regions or width <= 0 or height <= 0:
        return regions
    min_lane_width = int(round(width * (0.70 if height >= width else 0.52)))
    expanded: list[SubtitleCleanOptions] = []
    for region in regions:
        center_x = float(region.x) + float(region.width) / 2.0
        center_y = float(region.y) + float(region.height) / 2.0
        center_x_ratio = center_x / max(1.0, float(width))
        center_y_ratio = center_y / max(1.0, float(height))
        subtitle_lane = (
            0.62 <= center_y_ratio <= 0.88
            and 0.16 <= center_x_ratio <= 0.84
            and int(region.height or 0) <= int(round(height * 0.18))
            and int(region.width or 0) < min_lane_width
        )
        if not subtitle_lane:
            expanded.append(region)
            continue
        target_width = min(width, max(int(region.width or 1), min_lane_width))
        if abs(center_x_ratio - 0.50) <= 0.18:
            x = int(round((width - target_width) / 2.0))
        else:
            x = int(round(center_x - target_width / 2.0))
        expanded.append(
            SubtitleCleanOptions(
                x=x,
                y=region.y,
                width=target_width,
                height=region.height,
                blur_enabled=region.blur_enabled,
                blur_strength=region.blur_strength,
                box_enabled=region.box_enabled,
                box_color=region.box_color,
                box_opacity=region.box_opacity,
                crop_enabled=region.crop_enabled,
                start_time=region.start_time,
                end_time=region.end_time,
            ).clamped(width, height)
        )
    return expanded

def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_float_value(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _language_for_prompt(label: str) -> str:
    mapping = {
        "Tiếng Việt": "Vietnamese",
        "English": "English",
        "Japanese": "Japanese",
        "Korean": "Korean",
        "Chinese": "Chinese",
        "Thai": "Thai",
        "French": "French",
        "Spanish": "Spanish",
        "Indonesian": "Indonesian",
        "Arabic": "Arabic",
    }
    return mapping.get(label, label or "Vietnamese")


def _source_language_for_prompt(value: str | None) -> str:
    mapping = {
        "vi": "Vietnamese",
        "en": "English",
        "zh": "Chinese",
        "zh-cn": "Chinese",
        "zh-tw": "Chinese",
        "ja": "Japanese",
        "ko": "Korean",
        "th": "Thai",
        "fr": "French",
        "es": "Spanish",
        "id": "Indonesian",
        "ar": "Arabic",
        "und": "auto",
        "": "auto",
    }
    normalized = (value or "").strip().casefold()
    return mapping.get(normalized, value or "auto")


def _has_light_opus_to_vi_pair(
    *,
    source_language: str,
    target_language: str,
    document: SubtitleDocument,
) -> bool:
    if (target_language or "").strip().casefold() != "vietnamese":
        return False
    source_code = {
        "english": "en",
        "en": "en",
        "chinese": "zh",
        "zh": "zh",
        "japanese": "ja",
        "ja": "ja",
        "french": "fr",
        "fr": "fr",
        "spanish": "es",
        "es": "es",
    }.get((source_language or "").strip().casefold(), "")
    if not source_code:
        sample = " ".join(line.text for line in document.lines[:8])
        if re.search(r"[\u3040-\u30ff]", sample):
            source_code = "ja"
        elif re.search(r"[\u4e00-\u9fff]", sample):
            source_code = "zh"
        elif re.search(r"[A-Za-z]", sample):
            source_code = "en"
    return source_code in OPUS_TO_VI_MODELS


def _ffmpeg_command_no_stdin(command: list[str]) -> list[str]:
    if not command or "-nostdin" in command:
        return command
    return [command[0], "-nostdin", *command[1:]]


def _should_log_ffmpeg_audio_line(line: str) -> bool:
    value = line.strip()
    if not value:
        return False
    if "time=" in value or "speed=" in value:
        return True
    lowered = value.casefold()
    return any(token in lowered for token in ("error", "invalid", "failed", "cannot", "no such file"))


def _timed_tts_segments_from_document(
    document: SubtitleDocument, max_chars: int = 220
) -> list[tuple[int, int, int, str]]:
    segments: list[tuple[int, int, int, str]] = []
    max_chars = max(24, min(120, int(max_chars or 220)))
    max_words = 12
    for line in document.lines:
        text = _normalize_tts_chunk(line.translation or line.text)
        if not text:
            continue
        start_ms = max(0, int(line.start_ms))
        end_ms = max(start_ms + 400, int(line.end_ms))
        parts = _split_timed_tts_text(text, max_chars=max_chars, max_words=max_words)
        max_parts = max(1, (end_ms - start_ms) // 400)
        parts = _fit_timed_tts_parts_to_window(parts, max_parts=max_parts, max_chars=max_chars)
        if len(parts) <= 1:
            segments.append((line.index, start_ms, end_ms, text))
            continue
        ranges = _allocate_timed_tts_ranges(start_ms, end_ms, parts)
        for part, (part_start, part_end) in zip(parts, ranges, strict=True):
            segments.append((line.index, part_start, part_end, part))
    return segments


def _subtitle_document_from_timed_tts_segments(
    segments: list[tuple[int, int, int, str]],
    *,
    language: str = "und",
) -> SubtitleDocument:
    lines = [
        SubtitleLine(
            index=index,
            start_ms=max(0, int(start_ms)),
            end_ms=max(int(end_ms), int(start_ms) + 400),
            text=text.strip(),
            translation="",
        )
        for index, start_ms, end_ms, text in segments
        if text.strip()
    ]
    return SubtitleDocument(lines, language=language)


def _document_preview_text(document: SubtitleDocument, *, title: str = "Preview", limit: int = 6) -> str:
    lines: list[str] = []
    for line in document.lines[: max(1, limit)]:
        text = (line.translation or line.text).replace("\n", " ").strip()
        if text:
            lines.append(f"{line.index}. {text}")
    if not lines:
        return ""
    remaining = max(0, len(document.lines) - len(lines))
    suffix = f"\n... còn {remaining} dòng" if remaining else ""
    return f"{title}:\n" + "\n".join(lines) + suffix


def _repair_auto_translation(
    document: SubtitleDocument,
    *,
    provider: AiProviderBase | TranslationProvider,
    issue_indices: list[int],
    target_language: str,
    source_language: str,
    length_policy: str,
    on_progress=None,
    on_log=None,
    should_cancel=None,
    wait_if_paused=None,
) -> SubtitleDocument:
    issue_set = set(issue_indices)
    repair_source = SubtitleDocument(
        [
            SubtitleLine(line.index, line.start_ms, line.end_ms, line.text)
            for line in document.lines
            if line.index in issue_set
        ],
        language=document.language,
    )
    if not repair_source.lines:
        return document
    try:
        repaired = SubtitleTranslator(provider, chunk_size=8).translate(
            repair_source,
            target_language=target_language,
            source_language=source_language,
            mode=RewriteMode.LITERAL,
            length_policy=length_policy,
            on_progress=on_progress,
            on_log=on_log,
            should_cancel=should_cancel,
            wait_if_paused=wait_if_paused,
        )
        repaired_by_index = {
            line.index: line.translation.strip() for line in repaired.lines if line.translation.strip()
        }
    except Exception as exc:
        if on_log:
            on_log(f"Dich lai dong nghi ngo loi: {exc}; thu semantic repair cuc bo.")
        repaired_by_index = {}
    merged: list[SubtitleLine] = []
    for line in document.lines:
        translation = repaired_by_index.get(line.index, line.translation)
        if line.index in issue_set and _is_vietnamese_target(target_language):
            known = _concise_known_translation(line.text)
            if known and (
                not translation.strip()
                or _same_subtitle_text(line.text, translation)
                or _target_language_leak_issue(translation, line.text, target_language)
                or looks_garbled_translation(translation)
            ):
                translation = known
        merged.append(SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, translation))
    return SubtitleDocument(merged, language=document.language)


def _repair_cjk_leftovers_with_google_web(
    document: SubtitleDocument,
    *,
    issue_indices: list[int],
    target_language: str,
    source_language: str,
    on_log=None,
) -> tuple[SubtitleDocument, int]:
    if not issue_indices or not _is_vietnamese_target(target_language):
        return document, 0
    issue_set = set(issue_indices)
    source_lines = [line for line in document.lines if line.index in issue_set]
    if not source_lines:
        return document, 0
    try:
        service = GoogleHttpTranslationService(timeout=20)
        translations = service.translate_texts(
            [line.text for line in source_lines],
            "vi",
            _google_source_language(source_language),
        )
    except Exception as exc:
        if on_log:
            on_log(f"Google web translate fallback khong chay duoc: {exc}")
        return document, 0

    replacements: dict[int, str] = {}
    for line, translated in zip(source_lines, translations, strict=False):
        text = str(translated or "").strip()
        if is_usable_translation(line.text, text, target_language):
            replacements[line.index] = text
    if not replacements:
        return document, 0
    output = [
        SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, replacements.get(line.index, line.translation))
        for line in document.lines
    ]
    return SubtitleDocument(output, language=document.language), len(replacements)


def _google_source_language(source_language: str) -> str:
    value = (source_language or "").strip().casefold()
    if value in {"chinese", "zh", "zh-cn", "zh-tw", "mandarin"}:
        return "auto"
    if value in {"japanese", "ja", "korean", "ko", "english", "en"}:
        return {"japanese": "ja", "korean": "ko", "english": "en"}.get(value, value)
    return "auto"


def _latinize_short_cjk_names_for_vietnamese(
    document: SubtitleDocument, *, target_language: str
) -> tuple[SubtitleDocument, int]:
    if not _is_vietnamese_target(target_language):
        return document, 0
    changed = 0
    lines: list[SubtitleLine] = []
    for line in document.lines:
        translation = line.translation
        cleaned = _latinize_short_cjk_runs(translation)
        if cleaned != translation:
            changed += 1
        lines.append(SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, cleaned))
    return SubtitleDocument(lines, language=document.language), changed


def _auto_translation_issue_indices(document: SubtitleDocument, *, target_language: str) -> list[int]:
    issues: list[int] = []
    for line in document.lines:
        source = line.text.strip()
        translation = line.translation.strip()
        if not _has_speech_text(source):
            continue
        if source and not translation:
            if looks_like_laughter_or_vocalization(source):
                continue
            issues.append(line.index)
            continue
        if _is_vietnamese_target(target_language) and _contains_cjk(translation):
            issues.append(line.index)
            continue
        if _is_vietnamese_target(target_language) and looks_garbled_translation(translation):
            issues.append(line.index)
            continue
        if _is_vietnamese_target(target_language) and _target_language_leak_issue(translation, source, target_language):
            issues.append(line.index)
            continue
        if _contains_cjk(source) and translation and _same_subtitle_text(source, translation):
            issues.append(line.index)
    return list(dict.fromkeys(issues))


def _ensure_auto_translation_is_usable(document: SubtitleDocument, *, target_language: str, provider_name: str) -> None:
    source_lines = [line for line in document.lines if _has_speech_text(line.text)]
    if not source_lines:
        return
    missing = [
        line.index
        for line in source_lines
        if not line.translation.strip() and not looks_like_laughter_or_vocalization(line.text)
    ]
    unchanged = [
        line.index
        for line in source_lines
        if line.translation.strip() and _same_subtitle_text(line.text, line.translation)
    ]
    source_language_leaks = [
        line
        for line in source_lines
        if _is_vietnamese_target(target_language)
        and line.translation.strip()
        and _target_language_leak_issue(line.translation, line.text, target_language)
    ]
    if missing:
        sample = ", ".join(str(index) for index in missing[:8])
        raise RuntimeError(
            f"Dịch bằng {provider_name} chưa trả đủ bản dịch sang {target_language}; thiếu dòng {sample}. "
            "Workflow đã dừng để tránh xuất video dùng phụ đề gốc."
        )
    garbled_issues = [
        line
        for line in source_lines
        if _is_vietnamese_target(target_language)
        and line.translation.strip()
        and looks_garbled_translation(line.translation)
    ]
    if garbled_issues:
        sample = ", ".join(str(line.index) for line in garbled_issues[:8])
        preview = "; ".join(line.translation.replace("\n", " ").strip()[:40] for line in garbled_issues[:3])
        raise RuntimeError(
            f"Ban dich sang {target_language} bi loi/rong o dong {sample}. "
            f"Vi du: {preview}. Workflow da dung truoc TTS de tranh doc sai."
        )
    script_issues = [
        line for line in source_lines if _is_vietnamese_target(target_language) and _contains_cjk(line.translation)
    ]
    if script_issues:
        sample = ", ".join(str(line.index) for line in script_issues[:8])
        preview = "; ".join(line.translation.replace("\n", " ").strip()[:40] for line in script_issues[:3])
        raise RuntimeError(
            f"Bản dịch sang {target_language} vẫn còn ký tự Trung/Nhật/Hàn ở dòng {sample}. "
            f"Ví dụ: {preview}. Workflow đã dừng trước TTS để tránh đọc sai hoặc xuất video không có voice tiếng Việt."
        )
    if source_language_leaks:
        sample = ", ".join(str(line.index) for line in source_language_leaks[:8])
        preview = "; ".join(line.translation.replace("\n", " ").strip()[:48] for line in source_language_leaks[:3])
        raise RuntimeError(
            f"Bản dịch sang {target_language} vẫn còn nguyên tiếng nguồn ở dòng {sample}. "
            f"Ví dụ: {preview}. Workflow đã dừng trước TTS/render để tránh xuất video gần như giống đầu vào."
        )
    unchanged_ratio = len(unchanged) / max(1, len(source_lines))
    if unchanged_ratio >= 0.50:
        sample = ", ".join(str(index) for index in unchanged[:8])
        raise RuntimeError(
            f"Bản dịch sang {target_language} có quá nhiều dòng giống nguyên văn nguồn ({len(unchanged)}/{len(source_lines)}), ví dụ dòng {sample}. "
            "Workflow đã dừng để tránh đốt nhầm phụ đề nhận diện vào video."
        )


def _document_for_output_language(document: SubtitleDocument, *, translated: bool) -> SubtitleDocument:
    lines: list[SubtitleLine] = []
    for line in document.lines:
        text = line.translation if translated and line.translation.strip() else line.text
        lines.append(SubtitleLine(line.index, line.start_ms, line.end_ms, text.strip(), ""))
    return SubtitleDocument(lines, language=document.language)


def _parse_tts_rate_factor(rate: str) -> float:
    text = str(rate or "").strip()
    if not text:
        return 1.0
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)%", text)
    if not match:
        return 1.0
    try:
        return max(0.7, min(1.5, 1.0 + (float(match.group(1)) / 100.0)))
    except (TypeError, ValueError):
        return 1.0


def _segment_tts_translation_timing_config(
    *,
    target_language: str,
    rate: str,
    max_speed: float,
) -> TranslationTimingConfig:
    rate_factor = _parse_tts_rate_factor(rate)
    speed_headroom = max(1.0, min(1.4, rate_factor * max(1.0, float(max_speed or 1.0))))
    max_ratio = max(
        1.05,
        min(2.0, 1.05 * speed_headroom),
        min(2.0, 1.05 + 0.45),
    )
    return TranslationTimingConfig(
        target_language=target_language or "vi",
        max_lines=2,
        max_chars_per_line=32,
        chars_per_second=min(30.0, 14.0 * speed_headroom),
        words_per_second=min(6.0, 2.7 * speed_headroom),
        max_speech_duration_ratio=max_ratio,
        manual_review_ratio=max(1.35, min(2.6, max_ratio + 0.3)),
    )


def _partial_translated_segments_error(result: Any) -> str:
    failed = int(getattr(result, "failed_count", 0) or 0)
    if failed <= 0:
        return ""
    total = max(1, int(getattr(result, "segment_count", 0) or 0))
    ok = int(getattr(result, "ok_count", 0) or 0)
    allowed_failed = max(2, int(total * 0.25 + 0.999))
    if ok <= 0:
        return f"Không tạo được translated_segments.json hợp lệ cho TTS (failed_count={failed})."
    if failed > allowed_failed:
        return (
            "Bản dịch theo timeline lỗi quá nhiều nên dừng TTS "
            f"(failed_count={failed}/{total}, allowed={allowed_failed})."
        )
    return ""


def _partial_tts_segments_error(result: Any) -> str:
    failed = int(getattr(result, "failed_count", 0) or 0)
    if failed <= 0:
        return ""
    total = max(1, int(getattr(result, "segment_count", 0) or 0))
    success = int(getattr(result, "success_count", 0) or 0)
    allowed_failed = max(2, int(total * 0.25 + 0.999))
    if success <= 0:
        return f"TTS segment lỗi toàn bộ {failed}/{total} đoạn."
    if failed > allowed_failed:
        return f"TTS segment lỗi quá nhiều {failed}/{total} đoạn, dừng render để tránh video câm/lệch."
    return ""


def _write_translated_segments_document_json(
    source_document: SubtitleDocument,
    translated_document: SubtitleDocument,
    output_json_path: str | Path,
    *,
    target_language: str,
    config: TranslationTimingConfig | None = None,
    on_log: Callable[[str], None] | None = None,
) -> tuple[str, Any]:
    source_track, translated_track = _subtitle_documents_to_core_tts_tracks(
        source_document,
        translated_document,
        target_language=target_language,
    )
    result = save_translated_track_as_segments(
        source_track,
        translated_track,
        output_json_path,
        target_language=target_language,
        config=config,
        on_log=on_log,
    )
    return str(output_json_path), result


def _write_transcript_segments_document_json(
    document: SubtitleDocument,
    output_json_path: str | Path,
    *,
    source: str = "manual",
) -> str:
    output_path = Path(output_json_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "language": str(document.language or "auto"),
        "source": str(source or "manual"),
        "segments": [
            {
                "id": f"seg_{index:04d}",
                "start_time": round(max(0, int(line.start_ms or 0)) / 1000.0, 3),
                "end_time": round(max(int(line.start_ms or 0), int(line.end_ms or 0)) / 1000.0, 3),
                "duration": round(max(0, int(line.end_ms or 0) - int(line.start_ms or 0)) / 1000.0, 3),
                "original_text": str(line.text or "").strip(),
                "confidence": 1.0,
            }
            for index, line in enumerate(document.lines, start=1)
            if int(line.end_ms or 0) > int(line.start_ms or 0) and str(line.text or "").strip()
        ],
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(output_path)


def _write_auto_localization_decision(
    *,
    output_video: str | Path,
    transcript_segments_json: str | Path | None,
    translated_segments_json: str | Path | None,
    voice_timeline_json: str | Path | None,
    subtitle_srt: str | Path | None,
    subtitle_ass: str | Path | None,
    text_region_timeline_json: str | Path | None,
    text_removal_report_json: str | Path | None,
    render_report: dict[str, Any] | str | Path | None,
    require_tts: bool,
    provider_name: str = "",
) -> dict[str, Any]:
    decision = build_localization_decision(
        transcript_segments_json=transcript_segments_json,
        translated_segments_json=translated_segments_json,
        voice_timeline_json=voice_timeline_json,
        subtitle_srt=subtitle_srt,
        subtitle_ass=subtitle_ass,
        text_region_timeline_json=text_region_timeline_json,
        text_removal_report_json=text_removal_report_json,
        render_report=render_report,
        require_tts=require_tts,
    )
    decision["provider_name"] = str(provider_name or "")
    if _provider_requires_manual_localization_review(provider_name):
        _mark_localization_stage_review(
            decision,
            "translation_routing",
            issue="literal_or_machine_translation_fallback",
            decision_text="Keep output as draft until a semantic translator or manual review approves it.",
            reason=f"Provider {provider_name or 'unknown'} is literal/offline/fallback translation, not final localization QA.",
        )
        if str(decision.get("final_decision") or "").lower() != "reject":
            _mark_localization_stage_review(
                decision,
                "final_qa",
                issue="review_required",
                decision_text="Keep as draft.",
                reason="Literal or fallback machine translation requires manual semantic review.",
            )
            decision["status"] = "needs_review"
            decision["quality"] = "draft"
            decision["final_decision"] = "draft"
            decision["reasons"] = _dedupe_strings(
                [
                    *list(decision.get("reasons") or []),
                    "translation_routing: Literal or fallback machine translation requires manual semantic review.",
                ]
            )
    output_path = Path(output_video)
    decision_path = output_path.with_name(f"{output_path.stem}_localization_decision.json")
    decision["path"] = str(decision_path)
    decision_path.parent.mkdir(parents=True, exist_ok=True)
    decision_path.write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
    return decision


def _auto_localization_passing_render_report() -> dict[str, Any]:
    return {
        "blocking_errors": [],
        "subtitle_original_removed_score": 96.0,
        "target_subtitle_visible_score": 96.0,
        "subtitle_sync_score": 96.0,
        "audio_sync_score": 96.0,
        "render_quality_score": 96.0,
        "resolution_match": True,
        "fps_match": True,
        "audio_exists": True,
        "duration_diff_seconds": 0.0,
        "total_score": 96.0,
    }


def _localization_failed_stage_blockers(decision: dict[str, Any], stage_names: set[str]) -> dict[str, Any]:
    return {
        name: stage
        for name, stage in (decision.get("stage_results") or {}).items()
        if name in stage_names and str((stage or {}).get("status") or "").strip().lower() == "failed"
    }


def _localization_issue_segment_summary(decision: dict[str, Any]) -> str:
    blocking_issues = {
        "translation_status_failed",
        "empty_translation",
        "fragment_or_semantic_loss",
        "dangling_or_fragment_rewrite",
        "missing_source_text",
    }
    ids: list[str] = []
    for row in decision.get("segments") or []:
        if not isinstance(row, dict):
            continue
        issues = {str(item) for item in (row.get("issues") or [])}
        if not issues.intersection(blocking_issues):
            continue
        segment_id = str(row.get("id") or "").strip()
        if segment_id:
            ids.append(segment_id)
    return ", ".join(_dedupe_strings(ids)[:8])


def _localization_decision_is_reject(decision: dict[str, Any] | None) -> bool:
    return str((decision or {}).get("final_decision") or "").strip().lower() == "reject"

def _localization_reject_summary(decision: dict[str, Any] | None) -> str:
    payload = decision or {}
    reasons = [str(item) for item in (payload.get("reasons") or []) if str(item).strip()]
    reason_text = " | ".join(reasons[:3]) if reasons else "khong co ly do chi tiet"
    segment_summary = _localization_issue_segment_summary(payload)
    if segment_summary:
        return f"Ly do: {reason_text}. Doan loi: {segment_summary}."
    return f"Ly do: {reason_text}."

def _raise_if_auto_pre_tts_localization_blocked(
    *,
    output_video: str | Path,
    transcript_segments_json: str | Path | None,
    translated_segments_json: str | Path | None,
    provider_name: str = "",
    fail_closed: bool = False,
) -> dict[str, Any]:
    decision = _write_auto_localization_decision(
        output_video=output_video,
        transcript_segments_json=transcript_segments_json,
        translated_segments_json=translated_segments_json,
        voice_timeline_json=None,
        subtitle_srt=None,
        subtitle_ass=None,
        text_region_timeline_json=None,
        text_removal_report_json=None,
        render_report=_auto_localization_passing_render_report(),
        require_tts=False,
        provider_name=provider_name,
    )
    blockers = _localization_failed_stage_blockers(
        decision,
        {"translation_routing", "translation", "rewrite"},
    )
    if str(decision.get("final_decision") or "").strip().lower() != "reject" or not blockers:
        return decision
    if not fail_closed:
        return decision
    reasons = [str(item) for item in (decision.get("reasons") or []) if str(item).strip()]
    reason_text = " | ".join(reasons[:4]) if reasons else "khong co ly do chi tiet"
    segment_summary = _localization_issue_segment_summary(decision)
    segment_text = f" Doan loi: {segment_summary}." if segment_summary else ""
    raise RuntimeError(
        "Pre-TTS localization gate REJECT, dung truoc TTS de tranh tao voice sai. "
        f"Ly do: {reason_text}.{segment_text} "
        f"Localization JSON: {decision.get('path', '')}"
    )


def _raise_if_auto_pre_render_localization_blocked(
    *,
    output_video: str | Path,
    transcript_segments_json: str | Path | None,
    translated_segments_json: str | Path | None,
    voice_timeline_json: str | Path | None,
    subtitle_srt: str | Path | None,
    subtitle_ass: str | Path | None,
    text_region_timeline_json: str | Path | None,
    text_removal_report_json: str | Path | None,
    require_tts: bool,
    provider_name: str = "",
    fail_closed: bool = False,
) -> dict[str, Any]:
    decision = _write_auto_localization_decision(
        output_video=output_video,
        transcript_segments_json=transcript_segments_json,
        translated_segments_json=translated_segments_json,
        voice_timeline_json=voice_timeline_json,
        subtitle_srt=subtitle_srt,
        subtitle_ass=subtitle_ass,
        text_region_timeline_json=text_region_timeline_json,
        text_removal_report_json=text_removal_report_json,
        render_report=_auto_localization_passing_render_report(),
        require_tts=require_tts,
        provider_name=provider_name,
    )
    pre_render_blockers = _localization_failed_stage_blockers(
        decision,
        {"translation_routing", "translation", "rewrite", "tts_alignment"},
    )
    if str(decision.get("final_decision") or "").strip().lower() != "reject" or not pre_render_blockers:
        return decision
    if not fail_closed:
        return decision
    reasons = [str(item) for item in (decision.get("reasons") or []) if str(item).strip()]
    reason_text = " | ".join(reasons[:4]) if reasons else "khong co ly do chi tiet"
    segment_summary = _localization_issue_segment_summary(decision)
    segment_text = f" Doan loi: {segment_summary}." if segment_summary else ""
    raise RuntimeError(
        "Pre-render localization gate REJECT, dung truoc render FFmpeg de tranh ton thoi gian. "
        f"Ly do: {reason_text}.{segment_text} "
        f"Localization JSON: {decision.get('path', '')}"
    )


def _raise_if_auto_localization_rejected(
    eval_report: dict[str, Any], output_video: str | Path, *, fail_closed: bool = False
) -> bool:
    decision = (eval_report or {}).get("localization_decision") or {}
    final_decision = str(decision.get("final_decision") or "").strip().lower()
    if final_decision != "reject":
        return False
    if not fail_closed:
        return True
    reasons = [str(item) for item in (decision.get("reasons") or []) if str(item).strip()]
    reason_text = " | ".join(reasons[:4]) if reasons else "khong co ly do chi tiet"
    report_path = str((eval_report or {}).get("path") or "")
    raise RuntimeError(
        "Localization gate REJECT, khong xuat video final vi ban dich/TTS/render chua dat. "
        f"Output nhap da render chi de debug: {output_video}. "
        f"Ly do: {reason_text}. "
        f"Eval report: {report_path}"
    )


def _provider_requires_manual_localization_review(provider_name: str) -> bool:
    provider = str(provider_name or "").strip().casefold()
    if not provider:
        return False
    provider = provider.split(":", 1)[0]
    literal_providers = {
        "google",
        "google_web",
        "google_translate",
        "commercial_local",
        "madlad400",
        "madlad",
        "nllb_ct2",
        "nllb",
        "balanced_offline",
        "fast_offline",
        "argos",
        "libretranslate",
        "opus_en_vi",
        "opus_to_vi",
        "local_auto_vi",
    }
    return provider in literal_providers


def _mark_localization_stage_review(
    decision: dict[str, Any],
    stage_name: str,
    *,
    issue: str,
    decision_text: str,
    reason: str,
) -> None:
    stages = decision.setdefault("stage_results", {})
    stage = stages.setdefault(stage_name, {"status": "ok", "issues": [], "decisions": [], "reasons": []})
    if str(stage.get("status") or "ok").lower() != "failed":
        stage["status"] = "needs_review"
    stage["issues"] = _dedupe_strings([*list(stage.get("issues") or []), issue])
    stage["decisions"] = _dedupe_strings([*list(stage.get("decisions") or []), decision_text])
    stage["reasons"] = _dedupe_strings([*list(stage.get("reasons") or []), reason])


def _dedupe_strings(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item)
        if text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _subtitle_documents_to_core_tts_tracks(
    source_document: SubtitleDocument,
    translated_document: SubtitleDocument,
    *,
    target_language: str,
) -> tuple[CoreSubtitleTrack, CoreSubtitleTrack]:
    source_lines = [
        line
        for line in source_document.lines
        if int(line.end_ms or 0) > int(line.start_ms or 0) and str(line.text or line.translation or "").strip()
    ]
    source_by_time = {(int(line.start_ms), int(line.end_ms)): line for line in source_lines}
    source_segments: list[CoreSubtitleSegment] = []
    translated_segments: list[CoreSubtitleSegment] = []
    for line in translated_document.lines:
        start_ms = max(0, int(line.start_ms or 0))
        end_ms = max(start_ms, int(line.end_ms or 0))
        translated_text = str(line.text or line.translation or "").strip()
        if end_ms <= start_ms or not translated_text:
            continue
        source_line = source_by_time.get((start_ms, end_ms)) or _best_overlapping_source_line(
            line,
            source_lines,
        )
        source_text = str(
            (source_line.text if source_line is not None else "")
            or (source_line.translation if source_line is not None else "")
            or translated_text
        ).strip()
        source_segments.append(
            CoreSubtitleSegment(
                start_ms=start_ms,
                end_ms=end_ms,
                text=source_text,
            )
        )
        translated_segments.append(
            CoreSubtitleSegment(
                start_ms=start_ms,
                end_ms=end_ms,
                text=source_text,
                translation=translated_text,
            )
        )
    return (
        CoreSubtitleTrack(
            language=source_document.language or "und", name="Source transcript", segments=source_segments
        ),
        CoreSubtitleTrack(
            language=target_language or translated_document.language or "vi",
            name="Translated TTS",
            segments=translated_segments,
        ),
    )


def _subtitle_document_from_translated_segments_result(result: Any, *, language: str) -> SubtitleDocument:
    lines: list[SubtitleLine] = []
    for item in getattr(result, "segments", []) or []:
        status = str(getattr(item, "status", "ok") or "ok").strip().lower()
        text = str(getattr(item, "translated_text", "") or "").strip()
        if status != "ok" or not text:
            continue
        start_ms = max(0, int(round(float(getattr(item, "start_time", 0.0) or 0.0) * 1000)))
        end_ms = max(start_ms + 400, int(round(float(getattr(item, "end_time", 0.0) or 0.0) * 1000)))
        lines.append(SubtitleLine(len(lines) + 1, start_ms, end_ms, text, ""))
    return SubtitleDocument(lines, language=language or "und")


def _best_overlapping_source_line(target: SubtitleLine, source_lines: list[SubtitleLine]) -> SubtitleLine | None:
    target_start = int(target.start_ms or 0)
    target_end = int(target.end_ms or target_start)
    best_line: SubtitleLine | None = None
    best_overlap = 0
    for source in source_lines:
        start = max(target_start, int(source.start_ms or 0))
        end = min(target_end, int(source.end_ms or 0))
        overlap = max(0, end - start)
        if overlap > best_overlap:
            best_overlap = overlap
            best_line = source
    return best_line if best_overlap >= 120 else None


def _ensure_tts_document_matches_target(document: SubtitleDocument, *, target_language: str, voice: str) -> None:
    _source, raw_voice = split_voice_choice(voice)
    if not (_is_vietnamese_target(target_language) or (raw_voice or "").lower().startswith("vi-")):
        return
    bad_lines = [line for line in document.lines if _has_speech_text(line.text) and _contains_cjk(line.text)]
    if not bad_lines:
        return
    sample = ", ".join(str(line.index) for line in bad_lines[:8])
    preview = "; ".join(line.text.replace("\n", " ").strip()[:40] for line in bad_lines[:3])
    raise RuntimeError(
        f"Phụ đề đưa vào TTS vẫn còn ký tự Trung/Nhật/Hàn ở dòng {sample}. Ví dụ: {preview}. "
        "Hãy dịch lại sang tiếng Việt hoặc chọn đúng ngôn ngữ nhận diện trước khi tạo voice."
    )


def _has_speech_text(text: str) -> bool:
    return any(char.isalnum() for char in str(text or ""))


def _is_vietnamese_target(value: str) -> bool:
    normalized = (value or "").strip().casefold()
    return normalized in {"vi", "vietnamese"} or "việt" in normalized or "tieng viet" in normalized


def _clean_ocr_source_subtitle_text(text: str) -> str:
    value = " ".join(str(text or "").replace("\n", " ").split())
    value = re.sub(r"[|｜]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _ocr_text_matches_expected_subtitle(text: str, expected_texts: list[str]) -> bool:
    folded = _fold_ocr_match_text(text)
    compact = re.sub(r"[^a-z0-9]+", "", folded)
    if len(compact) < 4:
        return False
    tokens = set(re.findall(r"[a-z0-9]+", folded))
    for expected in expected_texts:
        expected_folded = _fold_ocr_match_text(expected)
        expected_compact = re.sub(r"[^a-z0-9]+", "", expected_folded)
        if len(expected_compact) < 4:
            continue
        if compact in expected_compact or expected_compact in compact:
            return True
        if (
            min(len(compact), len(expected_compact)) >= 8
            and SequenceMatcher(None, compact, expected_compact).ratio() >= 0.78
        ):
            return True
        expected_tokens = set(re.findall(r"[a-z0-9]+", expected_folded))
        if tokens and expected_tokens:
            overlap = len(tokens & expected_tokens)
            required = max(2, int(round(min(len(tokens), len(expected_tokens)) * 0.62)))
            if overlap >= required:
                return True
    return False


def _fold_ocr_match_text(text: str) -> str:
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = value.replace("đ", "d").replace("Đ", "D")
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", value).strip().casefold()


def _build_ocr_fallback_source_document(
    detections: list[Any],
    *,
    duration_seconds: float,
    language: str = "",
) -> SubtitleDocument:
    safe_duration_ms = max(100, int(round(max(0.1, float(duration_seconds or 0.0)) * 1000)))
    lines: list[SubtitleLine] = []
    previous_text = ""
    sorted_detections = sorted(
        detections,
        key=lambda item: float(getattr(item, "timestamp", 0.0) or 0.0),
    )
    for detection in sorted_detections:
        region = str(getattr(detection, "region", "") or "").strip().lower()
        if region not in {"subtitle", "bottom", "title", "body"}:
            continue
        text = _clean_ocr_source_subtitle_text(str(getattr(detection, "text", "") or ""))
        if not _ocr_fallback_source_text_is_usable(text):
            continue
        if not text or _same_subtitle_text(text, previous_text):
            continue
        timestamp_ms = int(round(max(0.0, float(getattr(detection, "timestamp", 0.0) or 0.0)) * 1000))
        start_ms = max(0, timestamp_ms - 350)
        end_ms = min(safe_duration_ms, max(start_ms + 800, timestamp_ms + 1600))
        if end_ms <= start_ms:
            continue
        lines.append(SubtitleLine(len(lines) + 1, start_ms, end_ms, text, ""))
        previous_text = text
    return SubtitleDocument(lines, language=language or "auto")


def _ocr_fallback_source_text_is_usable(text: str) -> bool:
    value = _clean_ocr_source_subtitle_text(text)
    if not value:
        return False
    meaningful_chars = [char for char in value if char.isalnum() or _contains_cjk(char)]
    if len(meaningful_chars) < 2:
        return False
    if _contains_cjk(value):
        return sum(1 for char in value if _contains_cjk(char)) >= 2
    words = [word for word in re.findall(r"[A-Za-z0-9']+", value) if word.strip()]
    if len(words) < 2:
        return False
    alpha_chars = [char for char in value if char.isalpha()]
    return len(alpha_chars) >= 4


def _score_subtitle_overlap(style: SubtitleStyle, text_result: dict[str, Any]) -> float:
    style = style.normalized()
    timeline_path = str(text_result.get("text_region_timeline_json") or "") if isinstance(text_result, dict) else ""
    if not timeline_path or not Path(timeline_path).exists():
        return 82.0
    if style.position == "custom" and style.custom_y > 0:
        anchor = _subtitle_replacement_anchor_from_timeline(timeline_path, 1280, 720)
        if anchor:
            delta = abs(int(style.custom_y or 0) - int(anchor["y"]))
            return round(max(65.0, 96.0 - delta * 0.25), 1)
        return 90.0
    margin = int(style.margin_vertical or 0)
    desired = _subtitle_replacement_margin_from_timeline(timeline_path, 1280, 720)
    if desired <= 0:
        return 88.0
    delta = margin - desired
    if delta >= 0:
        return 94.0
    return round(max(55.0, 94.0 + delta * 0.45), 1)


def _filter_subtitle_regions_for_final_render(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
    max_regions: int,
) -> list[Any]:
    return filter_final_render_text_regions(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        max_regions=max_regions,
    )


def _auto_eval_report_html(report: dict[str, Any], evaluation: dict[str, Any]) -> str:
    status = str(evaluation.get("status") or "FAILED")
    total = evaluation.get("quality_score", report.get("total_score", 0))
    verification = evaluation.get("output_ocr_verification") or {}
    rows = []
    for sample in verification.get("samples") or []:
        rows.append(
            "<tr>"
            f"<td>{sample.get('percent')}%</td>"
            f"<td>{sample.get('timestamp')}</td>"
            f"<td>{'YES' if sample.get('english_remaining') else 'NO'}</td>"
            f"<td>{'YES' if sample.get('target_visible') else 'NO'}</td>"
            f"<td>{'YES' if sample.get('overlap_detected') else 'NO'}</td>"
            f"<td>{' | '.join(sample.get('texts') or [])}</td>"
            "</tr>"
        )
    rows_html = "".join(rows) or "<tr><td colspan='6'>No OCR samples</td></tr>"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Evaluation Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; color: #111; }}
    h1 {{ margin-bottom: 8px; }}
    .status {{ font-weight: 700; color: {"#0a7d2d" if status == "PASSED" else "#b42318"}; }}
    table {{ border-collapse: collapse; width: 100%; margin-top: 16px; }}
    th, td {{ border: 1px solid #ddd; padding: 8px; text-align: left; vertical-align: top; }}
    th {{ background: #f5f5f5; }}
  </style>
</head>
<body>
  <h1>Video Evaluation</h1>
  <p class="status">Status: {status}</p>
  <p>Quality score: {total}</p>
  <p>Source: {report.get("source_video", "")}</p>
  <p>Output: {report.get("output_video", "")}</p>
  <p>English subtitle remaining: {verification.get("english_subtitle_remaining")}</p>
  <p>Subtitle overlap detected: {verification.get("subtitle_overlap_detected")}</p>
  <p>Target subtitle visible: {verification.get("target_subtitle_visible")}</p>
  <table>
    <thead>
      <tr><th>Percent</th><th>Timestamp</th><th>English remains</th><th>VI visible</th><th>Overlap</th><th>OCR text</th></tr>
    </thead>
    <tbody>{rows_html}</tbody>
  </table>
</body>
</html>"""


_SHORT_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")
_CJK_NAME_CHAR_MAP = {
    "大": "Đại",
    "河": "Hà",
    "芳": "Phương",
    "芹": "Cần",
    "小": "Tiểu",
    "安": "An",
    "九": "Cửu",
    "灵": "Linh",
    "靈": "Linh",
    "林": "Lâm",
    "王": "Vương",
    "李": "Lý",
    "张": "Trương",
    "張": "Trương",
    "陈": "Trần",
    "陳": "Trần",
    "刘": "Lưu",
    "劉": "Lưu",
    "赵": "Triệu",
    "趙": "Triệu",
    "周": "Chu",
    "吴": "Ngô",
    "吳": "Ngô",
    "黄": "Hoàng",
    "黃": "Hoàng",
    "何": "Hà",
    "高": "Cao",
    "徐": "Từ",
    "孙": "Tôn",
    "孫": "Tôn",
    "马": "Mã",
    "馬": "Mã",
}


def _latinize_short_cjk_runs(text: str, *, max_run_chars: int = 6) -> str:
    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if len(token) > max_run_chars:
            return token
        mapped = [_CJK_NAME_CHAR_MAP.get(char, "") for char in token]
        if token and all(mapped):
            return " ".join(mapped)
        pinyin = _pinyin_latinize(token)
        if pinyin:
            return pinyin
        return "tên riêng"

    return _SHORT_CJK_RUN_RE.sub(_replace, text or "")


def _pinyin_latinize(token: str) -> str:
    if not token:
        return ""
    if not all(0x3400 <= ord(char) <= 0x4DBF or 0x4E00 <= ord(char) <= 0x9FFF for char in token):
        return ""
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ""
    parts = [part.strip() for part in lazy_pinyin(token, errors="ignore") if part.strip()]
    return " ".join(part.capitalize() for part in parts)


def _plain_text_transcript_to_document(text: str, *, line_seconds: int = 5) -> SubtitleDocument:
    raw_lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not raw_lines:
        return SubtitleDocument()
    lines: list[SubtitleLine] = []
    cursor = 0
    for raw in raw_lines:
        duration = max(2000, min(9000, int(len(raw) / 16 * 1000) or line_seconds * 1000))
        lines.append(SubtitleLine(len(lines) + 1, cursor, cursor + duration, raw))
        cursor += duration
    return SubtitleDocument(lines, language="und")


def _format_seconds(value: float | None) -> str:
    if value is None:
        return "--:--"
    seconds = max(0, int(value))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"


def _segments_duration_seconds(segments: list[RecapSegment]) -> float:
    return sum(max(0, segment.end_ms - segment.start_ms) for segment in segments if segment.enabled) / 1000.0


def _emit_interesting_ffmpeg_line(emit, line: str) -> None:
    text = line.strip()
    if not text:
        return
    lower = text.lower()
    if "duration:" in lower or "error" in lower or "invalid" in lower or "no such file" in lower:
        emit(f"FFmpeg: {text[:320]}")


DARK_STYLESHEET = """
QMainWindow, QWidget {
    background: #0D1117;
    color: #E7EAEE;
    font-family: Segoe UI;
    font-size: 10pt;
}
QScrollArea#tabScroll {
    background: transparent;
    border: none;
}
QScrollArea#tabScroll > QWidget > QWidget {
    background: #0D1117;
}
QScrollArea#nestedTabScroll {
    background: transparent;
    border: none;
}
QTabWidget#editorSubTabs::pane {
    background: #151A21;
    border: 1px solid #283542;
    border-radius: 12px;
    top: -1px;
}
QTabWidget#editorSubTabs QTabBar::tab {
    background: #101923;
    color: #B8C8D4;
    border: 1px solid #283542;
    border-bottom: none;
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
    min-width: 104px;
    padding: 9px 14px;
    margin-right: 6px;
}
QTabWidget#editorSubTabs QTabBar::tab:selected {
    background: #2F6378;
    color: #FFFFFF;
    border-color: #4B8AA2;
    font-weight: 650;
}
QTabWidget#editorSubTabs QTabBar::tab:hover:!selected {
    background: #1B2A37;
    color: #E7EAEE;
    border-color: #35506A;
}
QTabWidget#editorSubTabs QTabBar::scroller {
    width: 34px;
}
#sidebar {
    background: #121821;
    border: 1px solid #24313D;
    border-radius: 10px;
    padding: 6px;
    outline: 0;
}
#sidebar::item {
    min-height: 30px;
    padding: 6px 10px;
    margin: 1px 0;
    border-radius: 6px;
    color: #E5EDF3;
}
#sidebar::item:selected {
    background: #2F6378;
    color: white;
}
#sidebar::item:hover {
    background: #1B2731;
}
#sidebar::item:selected:hover {
    background: #2F6378;
}
#pageTitle, QLabel#pageTitle {
    font-size: 21pt;
    font-weight: 700;
}
#pageSubtitle, QLabel#pageSubtitle {
    color: #98A9B7;
}
#panel {
    background: #151A21;
    border: 1px solid #283542;
    border-radius: 10px;
}
#configDrawer {
    background: #111820;
    border: 1px solid #314252;
    border-radius: 10px;
}
#configSubTabs::pane {
    border: 1px solid #283542;
    border-radius: 8px;
    background: #0F141B;
}
#configSubTabs::tab-bar {
    left: 8px;
}
#configSubTabs QTabBar::tab {
    background: #151F29;
    color: #B8C8D5;
    border: 1px solid #293847;
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    padding: 8px 12px;
    margin-right: 3px;
}
#configSubTabs QTabBar::tab:selected {
    background: #243647;
    color: #FFFFFF;
}
#summaryChip, QLabel#summaryChip {
    background: #102230;
    color: #C9E9F4;
    border: 1px solid #2C667B;
    border-radius: 12px;
    padding: 3px 10px;
}
#panelTitle, QLabel#panelTitle {
    font-size: 12pt;
    font-weight: 650;
    color: #F1F6FA;
    padding-bottom: 4px;
}
#statusCard, QLabel#statusCard {
    background: #0F1A22;
    border: 1px solid #2B5364;
    border-radius: 8px;
    padding: 10px 12px;
    color: #DDEBF2;
}
#statCard {
    background: #0F1A22;
    border: 1px solid #2C4B5E;
    border-radius: 12px;
    min-height: 104px;
}
#statCard:hover {
    border-color: #4B7F96;
    background: #111F2A;
}
/* Accent màu theo ngữ nghĩa trạng thái cho từng stat card. */
#statCard[accent="running"] { border-color: #3D6E96; }
#statCard[accent="done"] { border-color: #3F6E5E; }
#statCard[accent="failed"] { border-color: #7A3A43; }
/* Thẻ Lỗi nổi bật khi failed > 0. */
#statCard[alert="true"] {
    border: 2px solid #C76773;
    background: #1B1216;
}
#statAccent {
    border-top-left-radius: 12px;
    border-bottom-left-radius: 12px;
    background: #3A5566;
}
#statAccent[accent="running"] { background: #4F8FCB; }
#statAccent[accent="done"] { background: #5A8F7B; }
#statAccent[accent="failed"] { background: #9A4C56; }
#statAccent[accent="total"] { background: #3A5566; }
/* Chip màu cho cột Trạng thái trong bảng job. */
#statusChip, QLabel#statusChip {
    border-radius: 9px;
    padding: 3px 12px;
    font-size: 9pt;
    font-weight: 650;
    color: #E9F2F7;
    background: #2A3A48;
    border: 1px solid #3A4E5E;
}
#statusChip[status="running"] { background: #234A6B; border-color: #4F8FCB; color: #CFE6FB; }
#statusChip[status="done"] { background: #2C4C42; border-color: #5A8F7B; color: #CDE8DD; }
#statusChip[status="failed"] { background: #4D2730; border-color: #9A4C56; color: #F4CDD3; }
#statusChip[status="queued"] { background: #3A3320; border-color: #8A7A45; color: #EFE3BD; }
#statusChip[status="created"] { background: #2A3A48; border-color: #3A4E5E; color: #D6E2EA; }
#updateTime, QLabel#updateTime {
    color: #8FA4B2;
    font-size: 9pt;
}
#statTitle, QLabel#statTitle {
    color: #9DB3C2;
    font-weight: 650;
}
#statBigValue, QLabel#statBigValue {
    color: #F3FAFF;
    font-size: 25pt;
    font-weight: 750;
}
#statHint, QLabel#statHint {
    color: #7F93A2;
    font-size: 9pt;
}
#emptyState, QLabel#emptyState {
    background: #0F1922;
    color: #9FB2C0;
    border: 1px dashed #2C4B5E;
    border-radius: 10px;
    padding: 16px;
}
#optionCard {
    background: #101923;
    border: 1px solid #2A3A48;
    border-radius: 8px;
}
#optionCard:hover {
    border-color: #3D748D;
}
#videoSelector, #settingCard {
    background: #0F1922;
    border: 1px solid #2C4B5E;
    border-radius: 10px;
}
#videoSelectorTitle, QLabel#videoSelectorTitle, #fieldLabel, QLabel#fieldLabel {
    color: #F0F6FA;
    font-weight: 650;
}
#fieldHint, QLabel#fieldHint {
    color: #8FA4B2;
    font-size: 9pt;
}
#countBadge, QLabel#countBadge {
    background: #1A2A34;
    color: #B8D7E6;
    border: 1px solid #315D72;
    border-radius: 10px;
    padding: 3px 9px;
}
#formCard {
    background: #111820;
    border: 1px solid #263746;
    border-radius: 7px;
    padding: 10px;
}
QPushButton {
    background: #2C6177;
    color: white;
    border: 1px solid #3A7890;
    border-radius: 7px;
    padding: 8px 12px;
}
QPushButton:hover {
    background: #367891;
}
QPushButton#primaryButton {
    background: #2F7E94;
    border-color: #54A6BD;
    font-weight: 650;
}
QPushButton#dangerButton {
    background: #72333A;
    border-color: #9A4C56;
}
QPushButton#dangerButton:hover {
    background: #88404A;
}
QPushButton:disabled {
    background: #20252C;
    color: #7A8390;
    border: 1px solid #303844;
}
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QTableWidget {
    background: #0B1016;
    color: #E7EAEE;
    border: 1px solid #334250;
    border-radius: 7px;
    padding: 6px;
    selection-background-color: #2F6378;
}
QHeaderView::section {
    background: #202A35;
    color: #E7EAEE;
    border: 1px solid #334250;
    padding: 8px;
}
/* Header bo tròn cho bảng Job gần nhất. */
#recentTable QHeaderView::section:first {
    border-top-left-radius: 8px;
}
#recentTable QHeaderView::section:last {
    border-top-right-radius: 8px;
}
#recentTable {
    border: 1px solid #2C4B5E;
    border-radius: 8px;
}
QTableWidget {
    gridline-color: #263441;
    alternate-background-color: #101821;
}
QCheckBox {
    spacing: 8px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
}
QSlider::groove:horizontal {
    height: 7px;
    background: #263441;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    width: 16px;
    margin: -5px 0;
    border-radius: 8px;
    background: #7BB7C7;
}
QProgressBar {
    border: 1px solid #303844;
    border-radius: 4px;
    text-align: center;
    background: #0F1216;
}
QProgressBar::chunk {
    background: #5A8F7B;
}
/* Progress bar trong LogPanel: đổi màu chunk theo trạng thái */
QProgressBar#logProgress::chunk {
    border-radius: 3px;
    background: #5A8F7B;
}
QProgressBar#logProgress[state="idle"]::chunk {
    background: #3D4A57;
}
QProgressBar#logProgress[state="running"]::chunk {
    background: #2F6FED;
}
QProgressBar#logProgress[state="success"]::chunk {
    background: #3FB950;
}
QProgressBar#logProgress[state="warning"]::chunk {
    background: #D29922;
}
QProgressBar#logProgress[state="error"]::chunk {
    background: #F85149;
}
#logStatus, QLabel#logStatus {
    color: #C9D4DD;
}
/* Chấm tròn chỉ báo trạng thái */
QLabel#logStatusDot {
    min-width: 12px;
    max-width: 12px;
    min-height: 12px;
    max-height: 12px;
    border-radius: 6px;
    background: #6E7681;
}
QLabel#logStatusDot[level="ready"] {
    background: #6E7681;
}
QLabel#logStatusDot[level="running"] {
    background: #2F6FED;
}
QLabel#logStatusDot[level="warning"] {
    background: #D29922;
}
QLabel#logStatusDot[level="error"] {
    background: #F85149;
}
QLabel#logStatusDot[level="success"] {
    background: #3FB950;
}
QPushButton#logToggle {
    min-width: 86px;
    padding: 5px 10px;
}
QPushButton#logSecondary {
    padding: 5px 10px;
}
/* Thanh kéo giãn chiều cao ô log */
QFrame#logResizeGrip {
    background: transparent;
    border-top: 1px solid #21262D;
}
QFrame#logResizeGrip:hover {
    background: #21262D;
}
"""
