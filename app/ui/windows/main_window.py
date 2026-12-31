from __future__ import annotations

import json
import logging
from os import cpu_count
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config.logging_config import setup_logging
from app.config.secrets import get_env_secret, set_env_secret
from app.config.settings import AppSettings
from app.core.models.media import MediaMetadata
from app.core.models.project import Project
from app.core.models.render import RenderConfig
from app.core.models.subtitle import SubtitleTrack
from app.core.pipelines.subtitle_pipeline import SubtitlePipeline
from app.core.pipelines.tts_pipeline import TtsPipeline
from app.core.providers.import_provider import LocalImportProvider, UrlImportProvider
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder, format_command, resolve_canvas_size
from app.core.render.render_pipeline import RenderPipeline, RenderResult
from app.core.services.asr_service import FasterWhisperAsrService
from app.core.services.auto_pipeline_service import (
    PIPELINE_STEPS,
    AutoPipelineOptions,
    AutoPipelineResult,
    AutoPipelineService,
)
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.import_service import ImportProviderService
from app.core.services.subtitle_service import SubtitleService
from app.core.services.translation_service import (
    GROQ_API_KEY_ENV,
    KROUTER_API_KEY_ENV,
    KROUTER_DEFAULT_BASE_URL,
    KROUTER_DEFAULT_MODEL,
    KROUTER_MODEL_CHOICES,
    AiTranslationConfig,
    make_translation_service,
)
from app.core.services.tts_service import make_tts_service
from app.core.validators.system_validator import SystemValidator
from app.core.workers.render_queue import RenderJob, RenderQueue
from app.core.workers.worker import FunctionWorker
from app.storage.project_store import ProjectStore
from app.ui.dialogs.toast import ToastLabel
from app.ui.voice_presets import VoicePresetComboBox
from app.ui.widgets.log_panel import LogPanel
from app.ui.widgets.sidebar import SECTIONS, SidebarWidget
from app.ui.widgets.subtitle_editor import SubtitleEditorWidget
from app.ui.widgets.video_preview import VideoPreviewWidget


class _LogBridge(QObject):
    line = Signal(str)


UNTITLED_PROJECT_NAME = "Dự án chưa đặt tên"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ReviewPhim Studio")
        self.resize(1440, 900)
        self.setMinimumSize(1080, 620)
        self.setAcceptDrops(True)

        self.settings = AppSettings.load()
        self.thread_pool = QThreadPool.globalInstance()
        self.project_store = ProjectStore()
        self.project = Project()
        self.active_subtitle_key = "original"
        self.import_running = False
        self._import_request_id = 0
        self._active_import_worker: FunctionWorker | None = None
        self.asr_running = False
        self.asr_cancel_requested = False
        self.auto_pipeline_running = False
        self.auto_pipeline_cancel_event = Event()
        self.auto_pipeline_pause_event = Event()
        self.last_auto_output_path = ""
        self.subtitle_service = SubtitleService()
        self.translation_service = self._make_translation_service_from_settings()

        self.ffmpeg = FfmpegService(self.settings.ffmpeg_path, self.settings.ffprobe_path)
        self.builder = FfmpegCommandBuilder(self.settings.ffmpeg_path)
        self.import_service = ImportProviderService([LocalImportProvider(self.ffmpeg), UrlImportProvider()])
        self.render_pipeline = RenderPipeline(self.ffmpeg, self.builder)
        self.render_queue = RenderQueue(self.render_pipeline, self.thread_pool)

        self.log_bridge = _LogBridge()
        self.log_panel = LogPanel()
        self.log_bridge.line.connect(self.log_panel.append_log)
        self.logger = setup_logging(self.log_bridge.line.emit)
        self.toast = ToastLabel(self)

        self.sidebar = SidebarWidget()
        self.preview = VideoPreviewWidget()
        self.subtitle_editor = SubtitleEditorWidget()
        self.panels = QStackedWidget()
        self.section_to_index = {key: index for index, (key, _label, _icon) in enumerate(SECTIONS)}

        self._build_ui()
        self._connect_signals()
        self._refresh_project_panel()
        self._refresh_command_preview()
        self._setup_autosave()
        self._prompt_recover_recent_project()
        logging.getLogger(__name__).info("Ứng dụng đã khởi động")

    def _build_ui(self) -> None:
        center_widget = QWidget()
        center_layout = QVBoxLayout(center_widget)
        center_layout.setContentsMargins(8, 0, 8, 0)
        center_layout.setSpacing(10)
        self.preview.setMinimumHeight(240)
        self.subtitle_editor.setMinimumHeight(180)
        self.center_splitter = QSplitter(Qt.Orientation.Vertical)
        self.center_splitter.setChildrenCollapsible(False)
        self.center_splitter.addWidget(self.preview)
        self.center_splitter.addWidget(self.subtitle_editor)
        self.center_splitter.setStretchFactor(0, 5)
        self.center_splitter.setStretchFactor(1, 3)
        self.center_splitter.setSizes([560, 300])
        center_layout.addWidget(self.center_splitter, 1)

        self._build_panels()

        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setHandleWidth(8)
        self.content_splitter.addWidget(self.sidebar)
        self.content_splitter.addWidget(center_widget)
        self.content_splitter.addWidget(self.panels)
        self.content_splitter.setStretchFactor(0, 0)
        self.content_splitter.setStretchFactor(1, 5)
        self.content_splitter.setStretchFactor(2, 3)
        self.content_splitter.setSizes([170, 920, 520])
        self.panels.setMinimumWidth(470)

        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(8)
        root_layout.addWidget(self.content_splitter, 1)
        root_layout.addWidget(self.log_panel, 0)
        self.setCentralWidget(root)

    def _build_panels(self) -> None:
        self.panels.addWidget(self._project_panel())
        self.panels.addWidget(self._import_panel())
        self.panels.addWidget(self._subtitle_panel())
        self.panels.addWidget(self._translation_panel())
        self.panels.addWidget(self._voice_panel())
        self.panels.addWidget(self._audio_panel())
        self.panels.addWidget(self._effects_panel())
        self.panels.addWidget(self._render_panel())
        self.panels.addWidget(self._settings_panel())

    def _panel(self, title: str) -> tuple[QWidget, QVBoxLayout]:
        panel_scroll = QScrollArea()
        panel_scroll.setWidgetResizable(True)
        panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        panel_scroll.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        panel = QWidget()
        panel.setObjectName("panelContent")
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 6, 8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(14)
        header = QLabel(title)
        header.setStyleSheet("font-size: 14pt; font-weight: 600; margin-bottom: 2px;")
        layout.addWidget(header)
        panel_scroll.setWidget(panel)
        return panel_scroll, layout

    def _form_layout(self) -> QFormLayout:
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        form.setContentsMargins(0, 4, 0, 4)
        return form

    def _project_panel(self) -> QWidget:
        panel, layout = self._panel("Dự án")
        self.project_name_input = QLineEdit()
        self.project_name_input.setPlaceholderText("Nhập tên dự án")
        self.project_name_input.setClearButtonEnabled(True)
        self.project_name_input.editingFinished.connect(self._on_project_name_edited)
        self.project_title = QLabel("")
        self.project_path_label = QLabel("")
        self.project_title.setWordWrap(True)
        self.project_path_label.setWordWrap(True)
        form = self._form_layout()
        form.addRow("Tên dự án", self.project_name_input)
        layout.addLayout(form)
        layout.addWidget(self.project_title)
        layout.addWidget(self.project_path_label)
        primary_actions = QHBoxLayout()
        primary_actions.setSpacing(10)
        secondary_actions = QHBoxLayout()
        secondary_actions.setSpacing(10)
        for label, handler, row in [
            ("Tạo mới", self.new_project, primary_actions),
            ("Mở file", self.open_project_dialog, primary_actions),
            ("Lưu", self.save_project, secondary_actions),
            ("Lưu thành", self.save_project_as_dialog, secondary_actions),
        ]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            row.addWidget(button)
        layout.addLayout(primary_actions)
        layout.addLayout(secondary_actions)
        self.recent_projects_box = QComboBox()
        self.recent_projects_box.currentIndexChanged.connect(self._update_recent_project_details)
        self.recent_project_detail_label = QLabel("")
        self.recent_project_detail_label.setWordWrap(True)
        self.open_recent_button = QPushButton("Mở dự án gần đây")
        self.open_recent_button.clicked.connect(self.open_recent_project)
        layout.addWidget(QLabel("Dự án gần đây"))
        layout.addWidget(self.recent_projects_box)
        layout.addWidget(self.recent_project_detail_label)
        layout.addWidget(self.open_recent_button)
        return panel

    def _import_panel(self) -> QWidget:
        panel, layout = self._panel("Nhập video")
        self.local_import_button = QPushButton("Chọn file trong máy")
        self.local_import_button.clicked.connect(self.import_local_dialog)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://nguon-ban-co-quyen-xu-ly")
        self.url_import_button = QPushButton("Nhập bằng bộ nhập URL")
        self.url_import_button.clicked.connect(lambda: self.import_video(self.url_input.text().strip()))
        self.metadata_view = QTextEdit()
        self.metadata_view.setReadOnly(True)
        self.metadata_view.setMinimumHeight(120)
        self.metadata_view.setMaximumHeight(220)
        self.thumbnail_button = QPushButton("Tạo ảnh thu nhỏ timeline")
        self.thumbnail_button.clicked.connect(self.create_thumbnail_sheet)
        auto_group = self._auto_pipeline_group()
        layout.addWidget(self.local_import_button)
        hint_label = QLabel("Bạn cũng có thể kéo thả video trong máy vào cửa sổ.")
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)
        layout.addWidget(self.url_input)
        layout.addWidget(self.url_import_button)
        layout.addWidget(self.thumbnail_button)
        layout.addWidget(auto_group)
        layout.addWidget(QLabel("Thông tin video"))
        layout.addWidget(self.metadata_view)
        return panel

    def _auto_pipeline_group(self) -> QGroupBox:
        group = QGroupBox("Xử lý tự động")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.setSpacing(12)
        form = self._form_layout()
        self.auto_mode_box = QComboBox()
        for label, value in [
            ("Auto đầy đủ", "auto_full"),
            ("Chỉ tạo phụ đề", "subtitle_only"),
            ("Chỉ dịch", "translate_only"),
            ("Chỉ tạo voice", "voice_only"),
            ("Chỉ ghép audio", "audio_only"),
            ("Full export", "full_export"),
        ]:
            self.auto_mode_box.addItem(label, value)
        self.auto_mode_box.setMinimumHeight(36)
        self.auto_mode_box.currentIndexChanged.connect(self._apply_auto_mode_defaults)
        form.addRow("Chế độ", self.auto_mode_box)
        self.auto_speed_box = QComboBox()
        for label, value in [
            ("Theo tab Giọng đọc", "follow_voice"),
            ("Tăng tốc vừa", "boost"),
            ("Nhanh giới hạn", "max"),
        ]:
            self.auto_speed_box.addItem(label, value)
        self.auto_speed_box.setMinimumHeight(36)
        self.auto_speed_box.setCurrentIndex(1)
        form.addRow("Tăng tốc", self.auto_speed_box)
        layout.addLayout(form)
        self.auto_speed_hint_label = QLabel("")
        self.auto_speed_hint_label.setWordWrap(True)
        layout.addWidget(self.auto_speed_hint_label)

        quick_group = QGroupBox("Tùy chọn nhanh")
        quick_layout = QVBoxLayout(quick_group)
        quick_layout.setContentsMargins(12, 12, 12, 10)
        quick_layout.setSpacing(10)
        quick_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.auto_asr_check = QCheckBox("Tự nhận diện lời thoại")
        self.auto_translate_check = QCheckBox("Tự dịch sang tiếng Việt")
        self.auto_tts_check = QCheckBox("Tự tạo giọng đọc tiếng Việt")
        self.auto_audio_check = QCheckBox("Tắt / giảm giọng nói gốc")
        self.auto_mask_old_subtitle_check = QCheckBox("Che phụ đề cũ")
        self.auto_burn_subtitle_check = QCheckBox("Đè phụ đề mới lên video")
        self.auto_export_check = QCheckBox("Xuất video cuối tự động")
        for check in [
            self.auto_asr_check,
            self.auto_translate_check,
            self.auto_tts_check,
            self.auto_audio_check,
            self.auto_mask_old_subtitle_check,
            self.auto_burn_subtitle_check,
            self.auto_export_check,
        ]:
            check.setMinimumHeight(26)
            quick_layout.addWidget(check)
        layout.addWidget(quick_group)

        self.auto_pipeline_button = QPushButton("Xử lý tự động")
        self.auto_pipeline_button.setToolTip("1 chạm tạo bản tiếng Việt theo cấu hình hiện tại")
        self.auto_pipeline_button.setMinimumHeight(46)
        self.auto_pipeline_button.setStyleSheet("font-size: 11pt; font-weight: 700;")
        self.auto_pipeline_button.clicked.connect(self.run_auto_pipeline)
        self.cancel_auto_pipeline_button = QPushButton("Hủy xử lý")
        self.cancel_auto_pipeline_button.setEnabled(False)
        self.cancel_auto_pipeline_button.clicked.connect(self.cancel_auto_pipeline)
        self.pause_auto_pipeline_button = QPushButton("Tạm dừng")
        self.pause_auto_pipeline_button.setEnabled(False)
        self.pause_auto_pipeline_button.clicked.connect(self.toggle_auto_pipeline_pause)
        self.open_auto_output_folder_button = QPushButton("Mở thư mục output")
        self.open_auto_output_folder_button.clicked.connect(self.open_output_folder)
        self.open_auto_output_folder_button.setEnabled(False)
        layout.addWidget(self.auto_pipeline_button)
        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        button_row.addWidget(self.cancel_auto_pipeline_button, 1)
        button_row.addWidget(self.pause_auto_pipeline_button, 1)
        button_row.addWidget(self.open_auto_output_folder_button, 1)
        layout.addLayout(button_row)

        self.auto_progress_label = QLabel("Chưa chạy")
        self.auto_progress_label.setWordWrap(True)
        self.auto_progress_label.setMinimumHeight(36)
        self.auto_total_progress = QProgressBar()
        self.auto_total_progress.setRange(0, 100)
        self.auto_step_progress = QProgressBar()
        self.auto_step_progress.setRange(0, 100)
        layout.addWidget(QLabel("Tiến trình tổng"))
        layout.addWidget(self.auto_progress_label)
        layout.addWidget(self.auto_total_progress)
        layout.addWidget(QLabel("Tiến trình bước hiện tại"))
        layout.addWidget(self.auto_step_progress)

        self.auto_status_table = QTableWidget(len(PIPELINE_STEPS), 3)
        self.auto_status_table.setHorizontalHeaderLabels(["Bước", "Trạng thái", "Chi tiết"])
        self.auto_status_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.auto_status_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.auto_status_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.auto_status_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.auto_status_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.auto_status_table.verticalHeader().setVisible(False)
        self.auto_status_table.verticalHeader().setDefaultSectionSize(34)
        self.auto_status_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.auto_status_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.auto_status_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.auto_status_table.horizontalHeader().setMinimumSectionSize(82)
        self.auto_status_table.setWordWrap(True)
        self.auto_status_table.setAlternatingRowColors(True)
        self.auto_status_table.setMinimumHeight(230)
        self.auto_status_table.setMaximumHeight(320)
        layout.addWidget(QLabel("Bảng trạng thái pipeline"))
        layout.addWidget(self.auto_status_table)
        self._reset_auto_pipeline_ui()
        self._apply_auto_mode_defaults()
        return group

    def _effective_auto_tts_settings(self) -> tuple[int, int]:
        base_parallelism = (
            self.tts_parallelism_input.value()
            if hasattr(self, "tts_parallelism_input")
            else max(1, self.settings.tts_parallelism)
        )
        base_batch_lines = (
            self.tts_batch_lines_input.value()
            if hasattr(self, "tts_batch_lines_input")
            else max(1, self.settings.tts_batch_lines)
        )
        profile = self.auto_speed_box.currentData() if hasattr(self, "auto_speed_box") else "follow_voice"
        cpu_threads = max(2, cpu_count() or 4)
        if profile == "boost":
            return min(5, max(base_parallelism, min(cpu_threads, 5))), min(4, max(base_batch_lines, 3))
        if profile == "max":
            return min(10, max(base_parallelism, min(cpu_threads, 10))), min(4, max(base_batch_lines, 4))
        return base_parallelism, base_batch_lines

    def _apply_auto_speed_profile(self) -> None:
        if not hasattr(self, "auto_speed_hint_label"):
            return
        parallelism, batch_lines = self._effective_auto_tts_settings()
        provider = (
            self.tts_provider_box.currentText()
            if hasattr(self, "tts_provider_box")
            else (self.settings.tts_provider or "melo")
        )
        batch_note = (
            "" if provider in {"melo", "edge", "edge-tts"} else " Nhà cung cấp hiện tại sẽ tự về 1 dòng/lô để ổn định."
        )
        self.auto_speed_hint_label.setText(
            f"Tự động sẽ ưu tiên TTS {parallelism} luồng, {batch_lines} dòng mỗi lô.{batch_note}"
        )

    def _apply_auto_mode_defaults(self) -> None:
        mode = self.auto_mode_box.currentData() or "auto_full"
        defaults = {
            "auto_full": (True, True, True, True, False, True, True),
            "subtitle_only": (True, False, False, False, False, True, False),
            "translate_only": (True, True, False, False, False, True, False),
            "voice_only": (True, True, True, True, False, False, False),
            "audio_only": (True, True, True, True, False, False, True),
            "full_export": (True, True, True, True, False, True, True),
        }
        (
            asr_enabled,
            translate_enabled,
            tts_enabled,
            audio_enabled,
            mask_enabled,
            burn_enabled,
            export_enabled,
        ) = defaults.get(mode, defaults["auto_full"])
        self.auto_asr_check.setChecked(asr_enabled)
        self.auto_translate_check.setChecked(translate_enabled)
        self.auto_tts_check.setChecked(tts_enabled)
        self.auto_audio_check.setChecked(audio_enabled)
        self.auto_mask_old_subtitle_check.setChecked(mask_enabled)
        self.auto_burn_subtitle_check.setChecked(burn_enabled)
        self.auto_export_check.setChecked(export_enabled)

    def _reset_auto_pipeline_ui(self) -> None:
        self.auto_progress_label.setText("Chưa chạy")
        self.auto_total_progress.setValue(0)
        self.auto_total_progress.setFormat("%p%")
        self.auto_step_progress.setValue(0)
        self.auto_step_progress.setFormat("%p%")
        for row, (_key, label) in enumerate(PIPELINE_STEPS):
            label_item = QTableWidgetItem(label)
            label_item.setToolTip(label)
            status_item = QTableWidgetItem("Chờ")
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            detail_item = QTableWidgetItem("")
            self.auto_status_table.setItem(row, 0, label_item)
            self.auto_status_table.setItem(row, 1, status_item)
            self.auto_status_table.setItem(row, 2, detail_item)
        self.auto_status_table.resizeRowsToContents()

    def _auto_options_from_ui(self) -> AutoPipelineOptions:
        effective_parallelism, effective_batch_lines = self._effective_auto_tts_settings()
        return AutoPipelineOptions(
            mode=self.auto_mode_box.currentData() or "auto_full",
            run_asr=self.auto_asr_check.isChecked(),
            run_translation=self.auto_translate_check.isChecked(),
            run_tts=self.auto_tts_check.isChecked(),
            process_original_audio=self.auto_audio_check.isChecked(),
            mask_old_subtitles=self.auto_mask_old_subtitle_check.isChecked(),
            burn_new_subtitles=self.auto_burn_subtitle_check.isChecked(),
            export_video=self.auto_export_check.isChecked(),
            reuse_cache=self.tts_reuse_cache_check.isChecked(),
            asr_language=self.asr_language_box.currentData() or None,
            source_language=self.source_language_box.currentData() or None,
            target_language=self.target_language.currentText() or "vi",
            voice=self.voice_input.text().strip() or "vi-VN-NamMinhNeural",
            tts_rate=self.tts_rate_input.text().strip() or "+12%",
            tts_pitch=self.tts_pitch_input.text().strip() or "+4Hz",
            tts_parallelism=effective_parallelism,
            tts_batch_lines=effective_batch_lines,
        )

    def _set_auto_pipeline_state(self, running: bool) -> None:
        self.auto_pipeline_running = running
        self.auto_pipeline_button.setEnabled(not running)
        self.cancel_auto_pipeline_button.setEnabled(running)
        self.pause_auto_pipeline_button.setEnabled(running)
        if not running:
            self.auto_pipeline_pause_event.clear()
            self.pause_auto_pipeline_button.setText("Tạm dừng")

    def _format_eta_text(self, eta_seconds: int | None) -> str:
        if eta_seconds is None or eta_seconds <= 0:
            return ""
        minutes, seconds = divmod(int(eta_seconds), 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f" | ETA {hours:02}:{minutes:02}:{seconds:02}"
        return f" | ETA {minutes:02}:{seconds:02}"

    def _update_auto_pipeline_status_table(self, steps: dict[str, dict[str, object]]) -> None:
        status_map = {
            "pending": "Chờ",
            "running": "Đang chạy",
            "done": "Xong",
            "skipped": "Bỏ qua",
            "failed": "Lỗi",
        }
        for row, (key, _label) in enumerate(PIPELINE_STEPS):
            state = steps.get(key) or {}
            status = status_map.get(str(state.get("status") or "pending"), "Chờ")
            detail = str(state.get("detail") or "")
            progress = int(state.get("progress") or 0)
            duration = state.get("duration_seconds")
            if duration is not None:
                status_item = QTableWidgetItem(f"{status} ({progress}%) · {float(duration):.1f}s")
            else:
                status_item = QTableWidgetItem(f"{status} ({progress}%)")
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            detail_item = QTableWidgetItem(detail)
            detail_item.setToolTip(detail)
            self.auto_status_table.setItem(row, 1, status_item)
            self.auto_status_table.setItem(row, 2, detail_item)
        self.auto_status_table.resizeRowsToContents()

    def _on_auto_pipeline_status(self, event: dict[str, object]) -> None:
        # Bỏ qua các event có cấu trúc phụ (cache/metrics) để không reset thanh tiến độ.
        event_type = str(event.get("type") or "")
        if event_type in {"cache", "metrics"}:
            if event_type == "metrics":
                total = event.get("total_seconds")
                if total is not None:
                    self.log_panel.set_status(f"Hoàn tất đo lường: tổng {total}s")
            return
        overall_percent = int(event.get("overall_percent") or 0)
        step_percent = int(event.get("step_percent") or 0)
        detail = str(event.get("detail") or "")
        step_key = str(event.get("step") or "")
        steps = event.get("steps") or {}
        eta_text = self._format_eta_text(
            event.get("eta_seconds") if isinstance(event.get("eta_seconds"), int) else None
        )
        step_label = next((label for key, label in PIPELINE_STEPS if key == step_key), step_key)
        status_text = f"{step_label}: {detail} ({overall_percent}%)" if detail else f"{step_label} ({overall_percent}%)"
        self.auto_progress_label.setText(status_text + eta_text)
        self.auto_total_progress.setValue(max(0, min(100, overall_percent)))
        self.auto_total_progress.setFormat(f"{overall_percent}%")
        self.auto_step_progress.setValue(max(0, min(100, step_percent)))
        self.auto_step_progress.setFormat(f"{step_percent}%")
        if isinstance(steps, dict):
            self._update_auto_pipeline_status_table(steps)
        self.log_panel.set_status(status_text)
        self.log_panel.set_progress(overall_percent, f"{overall_percent}%")

    def run_auto_pipeline(self) -> None:
        if self.auto_pipeline_running:
            self.toast.show_message("Pipeline tự động đang chạy")
            return
        if not self.project.source_video:
            self.toast.show_message("Hãy nhập video trước")
            return
        self._forms_to_project()
        self.settings.asr_model = self.asr_model_box.currentText() or "small"
        self.settings.translation_provider = self.translation_provider_box.currentData() or "google"
        self.settings.tts_provider = self.tts_provider_box.currentText() or "melo"
        self.settings.tts_parallelism = self.tts_parallelism_input.value()
        self.settings.tts_batch_lines = self.tts_batch_lines_input.value()
        self.settings.tts_reuse_cache = self.tts_reuse_cache_check.isChecked()
        self._save_ai_translation_settings_from_ui()
        self.settings.save()
        self.translation_service = self._make_translation_service_from_settings()
        self.auto_pipeline_cancel_event = Event()
        self.auto_pipeline_pause_event = Event()
        self._reset_auto_pipeline_ui()
        self._set_auto_pipeline_state(True)
        self._set_busy("Đang chạy pipeline tự động 1 chạm")
        self.log_panel.set_progress(0, "0%")
        project_snapshot = Project.from_dict(self.project.to_dict())
        project_snapshot.project_path = self.project.project_path
        options = self._auto_options_from_ui()
        worker_holder: dict[str, FunctionWorker] = {}

        def _run_auto() -> AutoPipelineResult:
            service = AutoPipelineService(self.settings, self.ffmpeg, self.builder, self.render_pipeline)
            return service.run_full_auto_pipeline(
                project_snapshot,
                options,
                on_event=worker_holder["worker"].signals.status.emit,
                on_log=worker_holder["worker"].signals.log.emit,
                cancel_event=self.auto_pipeline_cancel_event,
                pause_event=self.auto_pipeline_pause_event,
            )

        worker = FunctionWorker(_run_auto)
        worker_holder["worker"] = worker
        worker.signals.status.connect(self._on_auto_pipeline_status)
        worker.signals.log.connect(self.log_bridge.line.emit)
        worker.signals.finished.connect(self._on_auto_pipeline_finished)
        worker.signals.error.connect(self._on_auto_pipeline_error)
        self.thread_pool.start(worker)

    def cancel_auto_pipeline(self) -> None:
        if not self.auto_pipeline_running:
            return
        self.auto_pipeline_cancel_event.set()
        self.auto_pipeline_pause_event.clear()
        self.cancel_auto_pipeline_button.setEnabled(False)
        self.pause_auto_pipeline_button.setEnabled(False)
        self.auto_progress_label.setText("Đang gửi yêu cầu hủy pipeline...")
        self.log_panel.set_status("Đang hủy pipeline tự động...")

    def toggle_auto_pipeline_pause(self) -> None:
        if not self.auto_pipeline_running:
            return
        if self.auto_pipeline_pause_event.is_set():
            self.auto_pipeline_pause_event.clear()
            self.pause_auto_pipeline_button.setText("Tạm dừng")
            self.log_panel.set_status("Tiếp tục pipeline tự động")
        else:
            self.auto_pipeline_pause_event.set()
            self.pause_auto_pipeline_button.setText("Tiếp tục")
            self.log_panel.set_status("Đã tạm dừng pipeline tự động")

    def _on_auto_pipeline_finished(self, result: AutoPipelineResult) -> None:
        self.project = result.project
        self.last_auto_output_path = result.output_path
        self.open_auto_output_folder_button.setEnabled(bool(result.output_path))
        if self.project.source_video:
            self.preview.load(self.project.source_video)
        self.active_subtitle_key = "translated" if "translated" in self.project.subtitles else "original"
        track = self.project.subtitles.get(self.active_subtitle_key) or SubtitleTrack()
        self.subtitle_editor.load_track(track)
        self._metadata_to_view(self.project.metadata)
        self._project_to_forms()
        self._refresh_project_panel()
        self._refresh_command_preview()
        self._set_auto_pipeline_state(False)
        self._set_ready("Pipeline tự động hoàn tất")
        self.auto_total_progress.setValue(100)
        self.auto_step_progress.setValue(100)
        self.log_panel.set_progress(100, "100%")
        self.autosave_project()
        self.toast.show_message("Đã xử lý tự động xong")

    def _on_auto_pipeline_error(self, message: str, trace: str) -> None:
        self._set_auto_pipeline_state(False)
        self._show_error(message, trace)

    def open_output_folder(self) -> None:
        target = self.last_auto_output_path or self.output_path_input.text().strip() or self.settings.output_dir
        folder = Path(target)
        if folder.is_file():
            folder = folder.parent
        if not folder.exists():
            folder = Path(self.settings.output_dir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def apply_bottom_subtitle_mask_preset(self) -> None:
        width = self.project.metadata.width if self.project.metadata and self.project.metadata.width else 1920
        height = self.project.metadata.height if self.project.metadata and self.project.metadata.height else 1080
        self.old_subtitle_mask_x.setValue(0)
        self.old_subtitle_mask_w.setValue(int(width))
        mask_height = max(48, round(height * 0.18))
        self.old_subtitle_mask_h.setValue(mask_height)
        self.old_subtitle_mask_y.setValue(max(int(height) - mask_height, 0))
        if self.old_subtitle_mask_mode.currentData() == "off":
            self._set_combo_current_data(self.old_subtitle_mask_mode, "blur")
        self.auto_mask_old_subtitle_check.setChecked(True)
        self._refresh_command_preview()

    def _subtitle_panel(self) -> QWidget:
        panel, layout = self._panel("Phụ đề / Nhận diện lời nói")
        asr_form = self._form_layout()
        self.asr_model_box = QComboBox()
        self.asr_model_box.addItems(["base", "small", "medium"])
        asr_model = self.settings.asr_model if self.settings.asr_model in {"base", "small", "medium"} else "small"
        self._set_combo_current_text(self.asr_model_box, asr_model)
        self.asr_language_box = QComboBox()
        for label, value in [
            ("Tự động", ""),
            ("Tiếng Trung", "zh"),
            ("Tiếng Việt", "vi"),
            ("Tiếng Anh", "en"),
            ("Tiếng Nhật", "ja"),
            ("Tiếng Hàn", "ko"),
        ]:
            self.asr_language_box.addItem(label, value)
        asr_form.addRow("Model ASR", self.asr_model_box)
        asr_form.addRow("Ngôn ngữ nguồn", self.asr_language_box)
        layout.addLayout(asr_form)
        subtitle_style_form = self._form_layout()
        self.subtitle_font_input = QLineEdit("Arial")
        self.subtitle_font_size_input = QSpinBox()
        self.subtitle_font_size_input.setRange(0, 120)
        self.subtitle_font_size_input.setSpecialValueText("Tự động")
        self.subtitle_outline_input = QDoubleSpinBox()
        self.subtitle_outline_input.setRange(0, 12)
        self.subtitle_outline_input.setSingleStep(0.2)
        self.subtitle_shadow_input = QDoubleSpinBox()
        self.subtitle_shadow_input.setRange(0, 8)
        self.subtitle_shadow_input.setSingleStep(0.2)
        self.subtitle_margin_bottom_input = QSpinBox()
        self.subtitle_margin_bottom_input.setRange(0, 500)
        self.subtitle_margin_bottom_input.setSpecialValueText("Tự động")
        self.subtitle_position_mode = QComboBox()
        self.subtitle_position_mode.addItems(["bottom", "center-bottom", "custom"])
        self.subtitle_custom_y_input = QSpinBox()
        self.subtitle_custom_y_input.setRange(0, 4000)
        self.subtitle_custom_y_input.setSpecialValueText("Tự động")
        subtitle_style_form.addRow("Font subtitle", self.subtitle_font_input)
        subtitle_style_form.addRow("Cỡ chữ", self.subtitle_font_size_input)
        subtitle_style_form.addRow("Viền chữ", self.subtitle_outline_input)
        subtitle_style_form.addRow("Bóng chữ", self.subtitle_shadow_input)
        subtitle_style_form.addRow("Lề dưới", self.subtitle_margin_bottom_input)
        subtitle_style_form.addRow("Vị trí subtitle", self.subtitle_position_mode)
        subtitle_style_form.addRow("Y custom", self.subtitle_custom_y_input)
        layout.addLayout(subtitle_style_form)
        self.run_asr_button = QPushButton("Chạy nhận diện lời nói trên máy")
        self.run_asr_button.clicked.connect(self.run_asr)
        self.cancel_asr_button = QPushButton("Dừng nhận diện")
        self.cancel_asr_button.setEnabled(False)
        self.cancel_asr_button.clicked.connect(self.cancel_asr)
        import_srt = QPushButton("Nhập SRT/ASS")
        import_srt.clicked.connect(self.import_subtitle_dialog)
        export_srt = QPushButton("Xuất SRT gốc")
        export_srt.clicked.connect(lambda: self.export_subtitle_dialog(use_translation=False))
        export_translated = QPushButton("Xuất SRT đã dịch")
        export_translated.clicked.connect(lambda: self.export_subtitle_dialog(use_translation=True))
        overlay_translated = QPushButton("Đè phụ đề đã dịch lên chữ cũ")
        overlay_translated.clicked.connect(self.create_overlay_subtitle)
        shift_minus = QPushButton("Lùi thời gian -500 ms")
        shift_minus.clicked.connect(lambda: self.shift_subtitles(-500))
        shift_plus = QPushButton("Tăng thời gian +500 ms")
        shift_plus.clicked.connect(lambda: self.shift_subtitles(500))
        split = QPushButton("Tách tại vị trí phát")
        split.clicked.connect(self.split_current_subtitle)
        merge = QPushButton("Gộp dòng chọn với dòng kế tiếp")
        merge.clicked.connect(self.merge_current_subtitle)
        self.style_preview = QLabel(
            "Xem trước style: xuất ASS/SRT giữ nội dung và thời gian; dữ liệu style được lưu trong JSON dự án."
        )
        self.style_preview.setWordWrap(True)
        for widget in [
            self.run_asr_button,
            self.cancel_asr_button,
            import_srt,
            export_srt,
            export_translated,
            overlay_translated,
            shift_minus,
            shift_plus,
            split,
            merge,
            self.style_preview,
        ]:
            layout.addWidget(widget)
        return panel

    def _translation_panel(self) -> QWidget:
        panel, layout = self._panel("Dịch phụ đề")
        form = self._form_layout()
        self.translation_provider_box = QComboBox()
        self.translation_provider_box.addItem("Google miễn phí (cần mạng)", "google")
        self.translation_provider_box.addItem("Groq API", "groq")
        self.translation_provider_box.addItem("AI KRouter / MMOStore", "krouter")
        self.translation_provider_box.addItem("Giả lập offline", "mock")
        self._set_combo_current_data(
            self.translation_provider_box,
            self.settings.translation_provider or "google",
        )
        self.source_language_box = QComboBox()
        for label, value in [
            ("Tự động", ""),
            ("Tiếng Trung", "zh-CN"),
            ("Tiếng Việt", "vi"),
            ("Tiếng Anh", "en"),
            ("Tiếng Nhật", "ja"),
            ("Tiếng Hàn", "ko"),
        ]:
            self.source_language_box.addItem(label, value)
        self.target_language = QComboBox()
        self.target_language.addItems(["vi", "en", "ja", "ko", "zh", "fr", "de", "es"])
        self.detected_language_label = QLabel("Đầu vào: chưa xác định")
        form.addRow("Bộ dịch", self.translation_provider_box)
        form.addRow("Ngôn ngữ nguồn", self.source_language_box)
        form.addRow("Ngôn ngữ đích", self.target_language)
        form.addRow("Đã nhận diện", self.detected_language_label)
        layout.addLayout(form)

        ai_group = QGroupBox("AI Translation")
        ai_layout = QVBoxLayout(ai_group)
        ai_layout.setContentsMargins(12, 14, 12, 12)
        ai_layout.setSpacing(10)
        ai_form = self._form_layout()
        self.ai_api_key_input = QLineEdit(get_env_secret(GROQ_API_KEY_ENV) or get_env_secret(KROUTER_API_KEY_ENV))
        self.ai_api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_api_key_input.setPlaceholderText("Groq/KRouter API key")
        self.ai_base_url_input = QLineEdit(self.settings.ai_translation_base_url or KROUTER_DEFAULT_BASE_URL)
        self.ai_model_box = QComboBox()
        self.ai_model_box.setEditable(True)
        self.ai_model_box.addItems(KROUTER_MODEL_CHOICES)
        self._set_combo_current_text(self.ai_model_box, self.settings.ai_translation_model or KROUTER_DEFAULT_MODEL)
        self.ai_chunk_size_input = QSpinBox()
        self.ai_chunk_size_input.setRange(20, 40)
        self.ai_chunk_size_input.setValue(max(20, min(40, self.settings.ai_translation_chunk_size)))
        self.ai_overlap_input = QSpinBox()
        self.ai_overlap_input.setRange(3, 5)
        self.ai_overlap_input.setValue(max(3, min(5, self.settings.ai_translation_overlap)))
        self.ai_quality_check = QCheckBox("AI Quality Check")
        self.ai_quality_check.setChecked(self.settings.ai_translation_quality_check)
        self.ai_glossary_input = QTextEdit()
        self.ai_glossary_input.setPlaceholderText("original => Vietnamese\nCharacter Name => Tên nhân vật")
        self.ai_glossary_input.setPlainText(self.settings.ai_translation_glossary)
        self.ai_glossary_input.setMinimumHeight(90)
        self.ai_glossary_input.setMaximumHeight(150)
        ai_form.addRow("API Key", self.ai_api_key_input)
        ai_form.addRow("Base URL", self.ai_base_url_input)
        ai_form.addRow("Model", self.ai_model_box)
        ai_form.addRow("Chunk", self.ai_chunk_size_input)
        ai_form.addRow("Overlap", self.ai_overlap_input)
        ai_form.addRow("", self.ai_quality_check)
        ai_layout.addLayout(ai_form)
        ai_layout.addWidget(QLabel("Glossary"))
        ai_layout.addWidget(self.ai_glossary_input)
        ai_buttons = QHBoxLayout()
        self.ai_test_api_button = QPushButton("Test API Key / Check Usage")
        self.ai_test_api_button.clicked.connect(self.test_ai_translation_api)
        self.ai_test_translate_button = QPushButton("Test dịch 1 đoạn mẫu")
        self.ai_test_translate_button.clicked.connect(self.test_ai_translation_sample)
        ai_buttons.addWidget(self.ai_test_api_button)
        ai_buttons.addWidget(self.ai_test_translate_button)
        ai_layout.addLayout(ai_buttons)
        self.ai_test_result_label = QLabel("")
        self.ai_test_result_label.setWordWrap(True)
        ai_layout.addWidget(self.ai_test_result_label)
        layout.addWidget(ai_group)

        self.translation_progress_label = QLabel("Tiến trình dịch: chưa chạy")
        self.translation_progress_label.setWordWrap(True)
        translate_button = QPushButton("Dịch hàng loạt phụ đề")
        translate_button.clicked.connect(self.translate_subtitles)
        layout.addWidget(self.translation_progress_label)
        layout.addWidget(translate_button)
        return panel

    def _voice_panel(self) -> QWidget:
        panel, layout = self._panel("Lồng tiếng / TTS")
        form = self._form_layout()
        self.tts_provider_box = QComboBox()
        self.tts_provider_box.addItems(["omnivoice", "melo", "piper", "edge", "fpt", "elevenlabs", "pyttsx3", "silent"])
        self._set_combo_current_text(self.tts_provider_box, self.settings.tts_provider or "melo")
        self.voice_input = VoicePresetComboBox("edge:vi-VN-NamMinhNeural")
        self.tts_rate_input = QLineEdit("+12%")
        self.tts_pitch_input = QLineEdit("+4Hz")
        self.tts_parallelism_input = QSpinBox()
        self.tts_parallelism_input.setRange(1, 20)
        self.tts_parallelism_input.setValue(max(1, min(20, self.settings.tts_parallelism)))
        self.tts_batch_lines_input = QSpinBox()
        self.tts_batch_lines_input.setRange(1, 12)
        self.tts_batch_lines_input.setValue(max(1, min(12, self.settings.tts_batch_lines)))
        self.tts_reuse_cache_check = QCheckBox("Dùng lại cache giọng đọc")
        self.tts_reuse_cache_check.setChecked(self.settings.tts_reuse_cache)
        form.addRow("Nhà cung cấp", self.tts_provider_box)
        form.addRow("Giọng", self.voice_input)
        form.addRow("Tốc độ", self.tts_rate_input)
        form.addRow("Cao độ", self.tts_pitch_input)
        form.addRow("Luồng TTS", self.tts_parallelism_input)
        form.addRow("Số dòng mỗi lô", self.tts_batch_lines_input)
        form.addRow("", self.tts_reuse_cache_check)
        layout.addLayout(form)
        self.tts_progress_label = QLabel("Tiến trình tạo giọng: chưa chạy")
        self.tts_progress_label.setWordWrap(True)
        synthesize = QPushButton("Tạo âm thanh từng đoạn")
        synthesize.clicked.connect(self.generate_tts)
        layout.addWidget(self.tts_progress_label)
        layout.addWidget(synthesize)
        return panel

    def _audio_panel(self) -> QWidget:
        panel, layout = self._panel("Trộn âm thanh")
        form = self._form_layout()
        self.original_gain = QDoubleSpinBox()
        self.original_gain.setRange(0, 2)
        self.original_gain.setSingleStep(0.05)
        self.original_gain.setValue(1.0)
        self.dub_gain = QDoubleSpinBox()
        self.dub_gain.setRange(0, 2)
        self.dub_gain.setSingleStep(0.05)
        self.dub_gain.setValue(1.0)
        self.bgm_gain = QDoubleSpinBox()
        self.bgm_gain.setRange(0, 2)
        self.bgm_gain.setSingleStep(0.05)
        self.bgm_gain.setValue(0.25)
        self.dub_offset = QSpinBox()
        self.dub_offset.setRange(-600000, 600000)
        self.dub_offset.setSuffix(" ms")
        self.normalize_audio = QCheckBox("Chuẩn hóa loudness")
        self.amix_normalize = QCheckBox("Chuẩn hóa trong amix")
        self.mute_original_audio = QCheckBox("Tắt audio gốc")
        self.duck_original_audio = QCheckBox("Tự giảm audio gốc khi có dub")
        self.duck_original_audio.setChecked(True)
        self.dub_path_input = QLineEdit()
        self.bgm_path_input = QLineEdit()
        form.addRow("Âm lượng gốc", self.original_gain)
        form.addRow("Âm lượng lồng tiếng", self.dub_gain)
        form.addRow("Âm lượng nhạc nền", self.bgm_gain)
        form.addRow("Lệch lồng tiếng", self.dub_offset)
        form.addRow("File lồng tiếng", self.dub_path_input)
        form.addRow("File nhạc nền", self.bgm_path_input)
        form.addRow("", self.normalize_audio)
        form.addRow("", self.amix_normalize)
        form.addRow("", self.mute_original_audio)
        form.addRow("", self.duck_original_audio)
        layout.addLayout(form)
        choose_dub = QPushButton("Chọn file lồng tiếng")
        choose_dub.clicked.connect(lambda: self._choose_file_into(self.dub_path_input, "Âm thanh (*.wav *.mp3 *.m4a)"))
        use_generated_dub = QPushButton("Dùng file lồng tiếng đã tạo")
        use_generated_dub.clicked.connect(self.use_generated_dub_as_default)
        save_dub_default = QPushButton("Lưu file lồng tiếng hiện tại làm mặc định")
        save_dub_default.clicked.connect(self.save_current_dub_as_default)
        vietnamese_dub_mode = QPushButton("Chỉ dùng giọng Việt khi xuất")
        vietnamese_dub_mode.clicked.connect(self.use_vietnamese_dub_audio_mode)
        choose_bgm = QPushButton("Chọn file nhạc nền")
        choose_bgm.clicked.connect(lambda: self._choose_file_into(self.bgm_path_input, "Âm thanh (*.wav *.mp3 *.m4a)"))
        layout.addWidget(choose_dub)
        layout.addWidget(use_generated_dub)
        layout.addWidget(save_dub_default)
        layout.addWidget(vietnamese_dub_mode)
        layout.addWidget(choose_bgm)
        return panel

    def _effects_panel(self) -> QWidget:
        panel, layout = self._panel("Hiệu ứng video")
        form = self._form_layout()
        self.aspect_box = QComboBox()
        for label, value in [("Gốc", "source"), ("16:9", "16:9"), ("9:16", "9:16"), ("1:1", "1:1")]:
            self.aspect_box.addItem(label, value)
        self.crop_input = QLineEdit()
        self.crop_input.setPlaceholderText("w:h:x:y")
        self.scale_w = QSpinBox()
        self.scale_w.setRange(0, 7680)
        self.scale_h = QSpinBox()
        self.scale_h.setRange(0, 4320)
        self.flip_check = QCheckBox("Lật ngang")
        self.blur_check = QCheckBox("Làm mờ nền khi đổi tỷ lệ khung hình")
        self.subtitle_region_blur_check = QCheckBox("Làm mờ nhẹ vùng chữ gốc")
        self.subtitle_region_blur_strength_input = QSpinBox()
        self.subtitle_region_blur_strength_input.setRange(1, 20)
        self.subtitle_region_blur_strength_input.setValue(6)
        self.old_subtitle_mask_mode = QComboBox()
        for label, value in [
            ("Tắt", "off"),
            ("Che bằng hộp", "box"),
            ("Làm mờ vùng", "blur"),
            ("Crop + pad vùng dưới", "crop-pad"),
        ]:
            self.old_subtitle_mask_mode.addItem(label, value)
        self.old_subtitle_mask_x = QSpinBox()
        self.old_subtitle_mask_y = QSpinBox()
        self.old_subtitle_mask_w = QSpinBox()
        self.old_subtitle_mask_h = QSpinBox()
        for control in [
            self.old_subtitle_mask_x,
            self.old_subtitle_mask_y,
            self.old_subtitle_mask_w,
            self.old_subtitle_mask_h,
        ]:
            control.setRange(0, 8000)
        self.old_subtitle_mask_blur = QSpinBox()
        self.old_subtitle_mask_blur.setRange(1, 40)
        self.old_subtitle_mask_blur.setValue(10)
        self.watermark_input = QLineEdit()
        mask_preset = QPushButton("Preset che vùng phụ đề dưới")
        mask_preset.clicked.connect(self.apply_bottom_subtitle_mask_preset)
        choose_watermark = QPushButton("Chọn logo/watermark")
        choose_watermark.clicked.connect(
            lambda: self._choose_file_into(self.watermark_input, "Ảnh (*.png *.jpg *.jpeg)")
        )
        form.addRow("Tỷ lệ", self.aspect_box)
        form.addRow("Cắt khung", self.crop_input)
        form.addRow("Chiều rộng sau scale", self.scale_w)
        form.addRow("Chiều cao sau scale", self.scale_h)
        form.addRow("", self.flip_check)
        form.addRow("", self.blur_check)
        form.addRow("", self.subtitle_region_blur_check)
        form.addRow("Độ mờ chữ gốc", self.subtitle_region_blur_strength_input)
        form.addRow("Che phụ đề cũ", self.old_subtitle_mask_mode)
        form.addRow("Mask X", self.old_subtitle_mask_x)
        form.addRow("Mask Y", self.old_subtitle_mask_y)
        form.addRow("Mask width", self.old_subtitle_mask_w)
        form.addRow("Mask height", self.old_subtitle_mask_h)
        form.addRow("Độ mờ mask", self.old_subtitle_mask_blur)
        form.addRow("Logo/watermark", self.watermark_input)
        layout.addLayout(form)
        layout.addWidget(choose_watermark)
        layout.addWidget(mask_preset)
        refresh = QPushButton("Xem trước lệnh ffmpeg")
        refresh.clicked.connect(self._refresh_command_preview)
        layout.addWidget(refresh)
        return panel

    def _render_panel(self) -> QWidget:
        panel, layout = self._panel("Xuất video")
        form = self._form_layout()
        self.output_path_input = QLineEdit()
        self.encoder_box = QComboBox()
        self.encoder_box.addItems(["libx264"])
        self.gpu_check = QCheckBox("Dùng bộ mã hóa GPU khi đã cấu hình")
        self.burn_subtitles = QCheckBox("Gắn cứng phụ đề vào video")
        self.preview_seconds_input = QSpinBox()
        self.preview_seconds_input.setRange(5, 180)
        self.preview_seconds_input.setValue(30)
        self.use_timeline_range = QCheckBox("Chỉ xuất đoạn In/Out khi đã đánh dấu")
        self.timeline_info_label = QLabel("In/Out: chưa chọn")
        self.command_preview = QTextEdit()
        self.command_preview.setReadOnly(True)
        form.addRow("File xuất", self.output_path_input)
        form.addRow("Bộ mã hóa", self.encoder_box)
        form.addRow("", self.gpu_check)
        form.addRow("", self.burn_subtitles)
        form.addRow("Preview (giây)", self.preview_seconds_input)
        form.addRow("", self.use_timeline_range)
        form.addRow("Timeline", self.timeline_info_label)
        layout.addLayout(form)
        choose_output = QPushButton("Chọn file xuất")
        choose_output.clicked.connect(self.choose_output_dialog)
        preview = QPushButton("Xuất bản xem thử")
        preview.clicked.connect(lambda: self.enqueue_render("preview"))
        final = QPushButton("Xuất bản cuối")
        final.clicked.connect(lambda: self.enqueue_render("final"))
        cancel = QPushButton("Hủy hàng đợi")
        cancel.clicked.connect(self.render_queue.cancel)
        layout.addWidget(choose_output)
        layout.addWidget(preview)
        layout.addWidget(final)
        layout.addWidget(cancel)
        layout.addWidget(QLabel("Lệnh ffmpeg"))
        layout.addWidget(self.command_preview)
        return panel

    def _settings_panel(self) -> QWidget:
        panel, layout = self._panel("Cấu hình / Tự kiểm tra")
        form = self._form_layout()
        self.ffmpeg_input = QLineEdit(self.settings.ffmpeg_path)
        self.ffprobe_input = QLineEdit(self.settings.ffprobe_path)
        self.output_dir_input = QLineEdit(self.settings.output_dir)
        self.cache_dir_input = QLineEdit(self.settings.cache_dir)
        self.asr_model_input = QComboBox()
        self.asr_model_input.addItems(["base", "small", "medium"])
        asr_model = self.settings.asr_model if self.settings.asr_model in {"base", "small", "medium"} else "small"
        self._set_combo_current_text(self.asr_model_input, asr_model)
        self.ui_language_box = QComboBox()
        self.ui_language_box.addItems(["vi", "en"])
        self.ui_language_box.setCurrentText(self.settings.ui_language)
        form.addRow("ffmpeg", self.ffmpeg_input)
        form.addRow("ffprobe", self.ffprobe_input)
        form.addRow("Thư mục xuất", self.output_dir_input)
        form.addRow("Thư mục cache", self.cache_dir_input)
        form.addRow("Model nhận diện lời nói", self.asr_model_input)
        form.addRow("Ngôn ngữ giao diện", self.ui_language_box)
        layout.addLayout(form)
        save_settings = QPushButton("Lưu cấu hình")
        save_settings.clicked.connect(self.save_settings)
        reset_settings = QPushButton("Đặt lại cấu hình")
        reset_settings.clicked.connect(self.reset_settings)
        self.self_test_table = QTableWidget(0, 3)
        self.self_test_table.setHorizontalHeaderLabels(["Hạng mục", "Đạt", "Thông báo"])
        run_self_test = QPushButton("Chạy tự kiểm tra")
        run_self_test.clicked.connect(self.run_self_test)
        layout.addWidget(save_settings)
        layout.addWidget(reset_settings)
        layout.addWidget(run_self_test)
        layout.addWidget(self.self_test_table)
        return panel

    def _connect_signals(self) -> None:
        self.sidebar.section_changed.connect(self._select_section)
        self.preview.position_changed.connect(self.subtitle_editor.highlight_position)
        self.preview.capture_requested.connect(self.capture_frame)
        self.preview.in_out_changed.connect(self._on_in_out_changed)
        self.subtitle_editor.seek_requested.connect(self.preview.set_position)
        self.subtitle_editor.track_changed.connect(self._on_editor_track_changed)
        self.render_queue.job_started.connect(self._on_render_started)
        self.render_queue.job_finished.connect(self._on_render_finished)
        self.render_queue.job_failed.connect(self._on_worker_error)
        self.render_queue.job_progress.connect(self._on_render_progress)
        self.render_queue.log.connect(self.log_bridge.line.emit)
        self.auto_speed_box.currentIndexChanged.connect(self._apply_auto_speed_profile)
        self.tts_provider_box.currentIndexChanged.connect(self._apply_auto_speed_profile)
        self.tts_parallelism_input.valueChanged.connect(self._apply_auto_speed_profile)
        self.tts_batch_lines_input.valueChanged.connect(self._apply_auto_speed_profile)
        self._apply_auto_speed_profile()

    def _setup_autosave(self) -> None:
        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self.autosave_project)
        self.autosave_timer.start(max(10, self.settings.autosave_seconds) * 1000)

    def _prompt_recover_recent_project(self) -> None:
        if not self.settings.recent_projects:
            return
        candidate = self.settings.recent_projects[0]
        if not candidate or not Path(candidate).exists() or not self.project_store.has_newer_autosave(candidate):
            return
        answer = QMessageBox.question(
            self,
            "Khôi phục autosave",
            "Phát hiện bản autosave mới hơn file dự án gần nhất. Khôi phục ngay bây giờ?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._discard_pending_import_result()
            self.project = self.project_store.load_with_recovery(candidate)
            if self.project.source_video:
                self.preview.load(self.project.source_video)
            self.active_subtitle_key = "translated" if "translated" in self.project.subtitles else "original"
            track = self.project.subtitles.get(self.active_subtitle_key) or SubtitleTrack()
            self.subtitle_editor.load_track(track)
            self._metadata_to_view(self.project.metadata)
            self._project_to_forms()
            self._refresh_project_panel()
            self._refresh_command_preview()
            self.toast.show_message("Đã khôi phục từ autosave")
        except Exception as exc:
            self._show_error(str(exc))

    def _select_section(self, key: str) -> None:
        self.panels.setCurrentIndex(self.section_to_index[key])

    def _set_busy(self, message: str) -> None:
        self.log_panel.set_status(message)
        self.log_panel.set_busy(True)

    def _set_ready(self, message: str = "Sẵn sàng") -> None:
        self.log_panel.set_status(message)
        self.log_panel.set_busy(False)

    def _show_error(self, message: str, trace: str = "") -> None:
        if trace:
            logging.getLogger(__name__).error("%s\n%s", message, trace)
        else:
            logging.getLogger(__name__).error(message)
        self.toast.show_message(message)
        self._set_ready("Lỗi")

    def _discard_pending_import_result(self) -> None:
        if not self.import_running:
            return
        self._import_request_id += 1
        self._active_import_worker = None
        self._set_import_state(False)

    def _normalize_project_name(self, value: str) -> str:
        return " ".join(value.split())

    def _has_custom_project_name(self, value: str) -> bool:
        normalized = self._normalize_project_name(value)
        return bool(normalized) and normalized.casefold() != UNTITLED_PROJECT_NAME.casefold()

    def _sync_project_name_from_input(self, *, require_named: bool = False) -> bool:
        raw_name = (
            self._normalize_project_name(self.project_name_input.text()) if hasattr(self, "project_name_input") else ""
        )
        self.project.name = raw_name or UNTITLED_PROJECT_NAME
        if hasattr(self, "project_name_input") and self.project_name_input.text() != self.project.name:
            self.project_name_input.setText(self.project.name)
        if require_named and not self._has_custom_project_name(self.project.name):
            self.toast.show_message("Hãy đặt tên dự án trước khi lưu")
            self.project_name_input.setFocus()
            self.project_name_input.selectAll()
            return False
        return True

    def _on_project_name_edited(self) -> None:
        previous_name = self.project.name
        current_output = self.output_path_input.text().strip() if hasattr(self, "output_path_input") else ""
        should_update_output = current_output in {
            "",
            self._default_output_path("final", project_name=previous_name),
            self._default_output_path("preview", project_name=previous_name),
        }
        self._sync_project_name_from_input()
        if should_update_output and hasattr(self, "output_path_input"):
            self.output_path_input.setText(self._default_output_path("final"))
        self._refresh_project_panel()
        self._refresh_command_preview()

    def _on_render_started(self, path: str) -> None:
        self._set_busy(f"Đang xuất video {Path(path).name}")
        self.log_panel.set_progress(0, "0%")

    def _on_render_progress(self, value: int, status: str) -> None:
        self.log_panel.set_status(status)
        self.log_panel.set_progress(value, f"{value}%")

    def new_project(self) -> None:
        self._discard_pending_import_result()
        project_name = (
            self._normalize_project_name(self.project_name_input.text()) if hasattr(self, "project_name_input") else ""
        )
        self.project = Project(name=project_name or UNTITLED_PROJECT_NAME)
        self.active_subtitle_key = "original"
        self.subtitle_editor.load_track(SubtitleTrack())
        self.preview.player.stop()
        self.metadata_view.clear()
        self._refresh_project_panel()
        self._refresh_command_preview()
        self.project_name_input.setFocus()
        self.project_name_input.selectAll()
        message = (
            "Đã tạo dự án mới"
            if self._has_custom_project_name(self.project.name)
            else "Đã tạo dự án mới, hãy đặt tên rồi lưu"
        )
        self.toast.show_message(message)

    def open_project_dialog(self) -> None:
        start_dir = Path(self.project.project_path).parent if self.project.project_path else self.project_store.base_dir
        path, _ = QFileDialog.getOpenFileName(self, "Mở dự án", str(start_dir), "ReviewPhim (*.json *.reviewphim.json)")
        if path:
            self.open_project(path)

    def open_recent_project(self) -> None:
        path = self.recent_projects_box.currentData()
        if path:
            self.open_project(path)

    def open_project(self, path: str) -> None:
        try:
            self._discard_pending_import_result()
            self.project = self.project_store.load_with_recovery(path)
            if self.project.source_video:
                self.preview.load(self.project.source_video)
            self.active_subtitle_key = "translated" if "translated" in self.project.subtitles else "original"
            track = self.project.subtitles.get(self.active_subtitle_key) or SubtitleTrack()
            self.subtitle_editor.load_track(track)
            self._metadata_to_view(self.project.metadata)
            self._project_to_forms()
            self._remember_project(path)
            self._refresh_project_panel()
            self._refresh_command_preview()
            self.toast.show_message("Đã mở dự án")
        except Exception as exc:
            self._show_error(str(exc))

    def save_project(self) -> None:
        try:
            if not self._sync_project_name_from_input(require_named=True):
                return
            self._forms_to_project()
            path = self.project_store.autosave(self.project)
            self._remember_project(str(path))
            self._refresh_project_panel()
            self.toast.show_message("Đã lưu dự án")
        except Exception as exc:
            self._show_error(str(exc))

    def save_project_as_dialog(self) -> None:
        if not self._sync_project_name_from_input(require_named=True):
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu dự án thành",
            str(self.project_store.default_path(self.project)),
            "ReviewPhim (*.reviewphim.json)",
        )
        if path:
            try:
                self._forms_to_project()
                saved = self.project_store.save(self.project, path)
                self._remember_project(str(saved))
                self._refresh_project_panel()
                self.toast.show_message("Đã lưu dự án thành file mới")
            except Exception as exc:
                self._show_error(str(exc))

    def autosave_project(self) -> None:
        if self.import_running or self.asr_running or self.auto_pipeline_running:
            return
        try:
            self._forms_to_project()
            if not self._has_project_content():
                return
            path = self.project_store.save(self.project)
            logging.getLogger(__name__).info("Đã tự động lưu dự án vào %s", path)
        except Exception:
            logging.getLogger(__name__).exception("Tự động lưu thất bại")

    def import_local_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn video",
            str(Path.home()),
            "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;Tất cả file (*.*)",
        )
        if path:
            self.import_video(path)

    def import_video(self, source: str) -> None:
        source = (source or "").strip()
        if not source:
            self.toast.show_message("Hãy chọn video trong máy trước")
            return
        if self.import_running:
            self.toast.show_message("Đang đọc thông tin video, hãy chờ hoàn tất")
            return
        self._import_request_id += 1
        request_id = self._import_request_id
        self._set_import_state(True, source)
        worker = FunctionWorker(self.import_service.import_source, source)
        self._active_import_worker = worker
        worker.signals.finished.connect(
            lambda metadata, request_id=request_id: self._on_import_finished(metadata, request_id=request_id)
        )
        worker.signals.error.connect(
            lambda message, trace, request_id=request_id: self._on_import_error(message, trace, request_id=request_id)
        )
        self.thread_pool.start(worker)

    def _set_import_state(self, running: bool, source: str = "") -> None:
        self.import_running = running
        for widget_name in ("local_import_button", "url_import_button", "url_input", "thumbnail_button"):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                widget.setEnabled(not running)
        if running:
            source_label = Path(source).name or source
            self._set_busy(f"Đang đọc thông tin video: {source_label}")
            if hasattr(self, "metadata_view"):
                self.metadata_view.setText(f"Đang đọc metadata bằng ffprobe...\n{source}")

    def _on_import_finished(self, metadata: MediaMetadata, *, request_id: int | None = None) -> None:
        if request_id is not None and request_id != self._import_request_id:
            return
        self._set_import_state(False)
        self._active_import_worker = None
        self.project.set_media(metadata)
        self._metadata_to_view(metadata)
        self._refresh_project_panel()
        self._refresh_command_preview()
        self.autosave_project()
        self._set_ready("Đã nhập video")
        QTimer.singleShot(0, lambda path=metadata.path: self.preview.load(path))
        self.toast.show_message("Đã nhập video")

    def _on_import_error(self, message: str, trace: str = "", *, request_id: int | None = None) -> None:
        if request_id is not None and request_id != self._import_request_id:
            return
        self._set_import_state(False)
        self._active_import_worker = None
        if hasattr(self, "metadata_view"):
            self.metadata_view.setText(f"Không nhập được video.\n{message}")
        self._show_error(message, trace)

    def _metadata_to_view(self, metadata: MediaMetadata | None) -> None:
        if not metadata:
            self.metadata_view.clear()
            return
        audio = ", ".join(
            f"#{item.index} {item.codec or '?'} {item.language or ''}" for item in metadata.audio_streams or []
        )
        subtitles = ", ".join(
            f"#{item.index} {item.codec or '?'} {item.language or ''}" for item in metadata.subtitle_streams or []
        )
        self.metadata_view.setText(
            "\n".join(
                [
                    f"Đường dẫn: {metadata.path}",
                    f"Thời lượng: {metadata.duration:.2f}s",
                    f"Độ phân giải: {metadata.width or '?'}x{metadata.height or '?'}",
                    f"FPS: {metadata.fps or '?'}",
                    f"Định dạng: {metadata.format_name or '?'}",
                    f"Luồng âm thanh: {audio or 'không có'}",
                    f"Luồng phụ đề: {subtitles or 'không có'}",
                ]
            )
        )

    def create_thumbnail_sheet(self) -> None:
        if not self.project.source_video:
            self.toast.show_message("Hãy nhập video trước")
            return
        output = Path(self.settings.cache_dir) / "timeline_thumbnail.jpg"
        command = self.builder.build_thumbnail_sheet(self.project.source_video, str(output))
        self._run_command_worker(command, f"Ảnh thu nhỏ: {output}")

    def capture_frame(self, position_ms: int) -> None:
        if not self.project.source_video:
            self.toast.show_message("Hãy nhập video trước")
            return
        output = Path(self.settings.cache_dir) / f"frame_{position_ms}.png"
        command = self.builder.build_capture_frame(self.project.source_video, str(output), position_ms)
        self._run_command_worker(command, f"Đã chụp khung hình: {output}")

    def run_asr(self) -> None:
        if not self.project.source_video:
            self.toast.show_message("Hãy nhập video trước")
            return
        if self.asr_running:
            self.toast.show_message("Nhận diện lời nói đang chạy")
            return
        model_name = self.asr_model_box.currentText() or "small"
        language = self.asr_language_box.currentData() or None
        self.settings.asr_model = model_name
        self._set_combo_current_text(self.asr_model_input, model_name)
        self.settings.save()
        self.asr_running = True
        self.asr_cancel_requested = False
        self.run_asr_button.setEnabled(False)
        self.cancel_asr_button.setEnabled(True)
        self._set_busy(f"Đang nhận diện lời nói bằng model {model_name}")
        self.log_panel.progress.setRange(0, 100)
        self.log_panel.progress.setValue(0)
        pipeline = SubtitlePipeline(
            self.ffmpeg,
            self.builder,
            FasterWhisperAsrService(model_name, self.settings.asr_device),
            self.settings.cache_dir,
        )
        duration = self.project.metadata.duration if self.project.metadata else None

        worker_holder: dict[str, FunctionWorker] = {}

        def _run_asr() -> SubtitleTrack:
            return pipeline.transcribe_video(
                self.project.source_video,
                language=language,
                duration_seconds=duration,
                on_progress=worker_holder["worker"].signals.progress.emit,
                should_cancel=lambda: self.asr_cancel_requested,
            )

        worker = FunctionWorker(_run_asr)
        worker_holder["worker"] = worker
        worker.signals.finished.connect(self._on_asr_finished)
        worker.signals.error.connect(self._on_asr_error)
        worker.signals.progress.connect(self._on_asr_progress)
        self.thread_pool.start(worker)

    def _on_asr_finished(self, track: SubtitleTrack) -> None:
        if self.asr_cancel_requested:
            self._finish_asr_state("Đã dừng nhận diện lời nói")
            return
        self.project.subtitles["original"] = track
        self.active_subtitle_key = "original"
        self.subtitle_editor.load_track(track)
        self._finish_asr_state("Nhận diện lời nói hoàn tất")
        self.autosave_project()
        self.toast.show_message("Đã tạo phụ đề")

    def _on_asr_error(self, message: str, trace: str) -> None:
        self._finish_asr_state("Lỗi nhận diện lời nói")
        self._show_error(message, trace)

    def _on_asr_progress(self, value: int) -> None:
        if self.asr_running:
            self.log_panel.progress.setRange(0, 100)
            self.log_panel.progress.setValue(max(0, min(100, value)))

    def cancel_asr(self) -> None:
        if not self.asr_running:
            return
        self.asr_cancel_requested = True
        self.cancel_asr_button.setEnabled(False)
        self.log_panel.set_status("Đang dừng nhận diện lời nói...")
        self.toast.show_message("Đang dừng nhận diện lời nói")

    def _finish_asr_state(self, status: str) -> None:
        self.asr_running = False
        self.asr_cancel_requested = False
        self.run_asr_button.setEnabled(True)
        self.cancel_asr_button.setEnabled(False)
        self._set_ready(status)

    def import_subtitle_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Nhập phụ đề", str(Path.home()), "Phụ đề (*.srt *.vtt *.json *.ass)"
        )
        if not path:
            return
        try:
            track = self.subtitle_service.import_file(path, name="Đã nhập")
            self.project.subtitles["original"] = track
            self.active_subtitle_key = "original"
            self.subtitle_editor.load_track(track)
            self.autosave_project()
            self.toast.show_message("Đã nhập phụ đề")
        except Exception as exc:
            self._show_error(str(exc))

    def export_subtitle_dialog(self, *, use_translation: bool) -> None:
        track = self.subtitle_editor.to_track()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Xuất phụ đề",
            str(Path(self.settings.output_dir) / "subtitle.srt"),
            "Phụ đề (*.srt *.vtt *.json *.ass)",
        )
        if not path:
            return
        try:
            self.subtitle_service.export_file(track, path, use_translation=use_translation)
            self.toast.show_message("Đã xuất phụ đề")
        except Exception as exc:
            self._show_error(str(exc))

    def create_overlay_subtitle(self) -> None:
        track = self.project.subtitles.get("translated") or self.subtitle_editor.to_track()
        if not track.segments:
            self.toast.show_message("Chưa có phụ đề đã dịch để đè lên video")
            return
        width = self.project.metadata.width if self.project.metadata else 1920
        height = self.project.metadata.height if self.project.metadata else 1080
        output_path = Path(self.settings.cache_dir) / "translated_overlay_cover.ass"
        try:
            self.subtitle_service.export_overlay_ass(
                track,
                str(output_path),
                use_translation=True,
                video_width=width or 1920,
                video_height=height or 1080,
            )
            self.project.render_config.subtitle_path = str(output_path)
            self.project.render_config.burn_subtitles = True
            self.burn_subtitles.setChecked(True)
            self._refresh_command_preview()
            self.autosave_project()
            self.toast.show_message("Đã tạo phụ đề đè chữ cũ và bật gắn cứng phụ đề")
        except Exception as exc:
            self._show_error(str(exc))

    def shift_subtitles(self, delta_ms: int) -> None:
        try:
            track = self.subtitle_service.shift_track(self.subtitle_editor.to_track(), delta_ms)
            self.project.subtitles[self.active_subtitle_key] = track
            self.subtitle_editor.load_track(track)
            self.autosave_project()
        except Exception as exc:
            self._show_error(str(exc))

    def split_current_subtitle(self) -> None:
        try:
            track = self.subtitle_service.split_segment(
                self.subtitle_editor.to_track(),
                self.subtitle_editor.current_index(),
                self.preview.player.position(),
            )
            self.project.subtitles[self.active_subtitle_key] = track
            self.subtitle_editor.load_track(track)
            self.autosave_project()
        except Exception as exc:
            self._show_error(str(exc))

    def merge_current_subtitle(self) -> None:
        try:
            track = self.subtitle_service.merge_segments(
                self.subtitle_editor.to_track(), self.subtitle_editor.current_index()
            )
            self.project.subtitles[self.active_subtitle_key] = track
            self.subtitle_editor.load_track(track)
            self.autosave_project()
        except Exception as exc:
            self._show_error(str(exc))

    def translate_subtitles(self) -> None:
        original = self.project.subtitles.get("original") or self.subtitle_editor.to_track()
        if not original.segments:
            self.toast.show_message("Không có dòng phụ đề để dịch")
            return
        provider_name = self.translation_provider_box.currentData() or "google"
        self.settings.translation_provider = provider_name
        self._save_ai_translation_settings_from_ui()
        self.settings.save()
        self.translation_service = self._make_translation_service_from_settings()
        manual_source = self.source_language_box.currentData() or None
        source = manual_source or self.translation_service.detect_language(
            " ".join(segment.text for segment in original.segments[:5])
        )
        self.detected_language_label.setText(f"Đầu vào: {source}")
        target = self.target_language.currentText()
        service = self.translation_service
        total_segments = len(original.segments)
        self._set_busy(f"Đang dịch phụ đề bằng {self.translation_provider_box.currentText()}")
        self.log_panel.progress.setRange(0, 100)
        self.log_panel.progress.setValue(0)
        self._set_translation_progress_status(f"Dịch 0/{total_segments} dòng (0%) - 0.00 dòng/giây")
        worker_holder: dict[str, FunctionWorker] = {}

        def _run_translation() -> SubtitleTrack:
            return service.translate_track(
                original,
                target,
                source_language=source,
                on_progress=lambda completed, total, elapsed: self._emit_translation_progress(
                    worker_holder["worker"], completed, total, elapsed
                ),
                on_log=worker_holder["worker"].signals.log.emit,
            )

        worker = FunctionWorker(_run_translation)
        worker_holder["worker"] = worker
        worker.signals.finished.connect(self._on_translation_finished)
        worker.signals.error.connect(self._show_error)
        worker.signals.progress.connect(self._on_translation_progress)
        worker.signals.log.connect(self._set_translation_progress_status)
        worker.signals.log.connect(self.log_bridge.line.emit)
        self.thread_pool.start(worker)

    def _emit_translation_progress(
        self,
        worker: FunctionWorker,
        completed: int,
        total: int,
        elapsed_seconds: float,
    ) -> None:
        percent = int((completed / total) * 100) if total else 100
        speed = completed / elapsed_seconds if completed and elapsed_seconds > 0 else 0.0
        worker.signals.progress.emit(max(0, min(100, percent)))
        worker.signals.log.emit(f"Dịch {completed}/{total} dòng ({percent}%) - {speed:.2f} dòng/giây")

    def _on_translation_progress(self, value: int) -> None:
        self.log_panel.progress.setRange(0, 100)
        self.log_panel.progress.setValue(max(0, min(100, value)))

    def _set_translation_progress_status(self, text: str) -> None:
        self.log_panel.set_status(text)
        self.translation_progress_label.setText(text)

    def _save_ai_translation_settings_from_ui(self) -> None:
        if not hasattr(self, "ai_base_url_input"):
            return
        self.settings.ai_translation_base_url = self.ai_base_url_input.text().strip() or KROUTER_DEFAULT_BASE_URL
        self.settings.ai_translation_model = self.ai_model_box.currentText().strip() or KROUTER_DEFAULT_MODEL
        self.settings.ai_translation_glossary = self.ai_glossary_input.toPlainText().strip()
        self.settings.ai_translation_chunk_size = self.ai_chunk_size_input.value()
        self.settings.ai_translation_overlap = self.ai_overlap_input.value()
        self.settings.ai_translation_quality_check = self.ai_quality_check.isChecked()
        api_key = self.ai_api_key_input.text().strip()
        if api_key:
            if "groq.com" in self.settings.ai_translation_base_url.lower():
                set_env_secret(GROQ_API_KEY_ENV, api_key)
            else:
                set_env_secret(KROUTER_API_KEY_ENV, api_key)

    def _ai_translation_config_from_ui(self) -> AiTranslationConfig:
        self._save_ai_translation_settings_from_ui()
        return AiTranslationConfig.from_settings(
            self.settings,
            api_key=get_env_secret(GROQ_API_KEY_ENV) or get_env_secret(KROUTER_API_KEY_ENV),
            cache_dir=self.settings.cache_dir,
        )

    def _make_translation_service_from_settings(self):
        return make_translation_service(
            self.settings.translation_provider,
            self._ai_translation_config_from_ui()
            if hasattr(self, "ai_base_url_input")
            else AiTranslationConfig.from_settings(
                self.settings,
                api_key=get_env_secret(GROQ_API_KEY_ENV) or get_env_secret(KROUTER_API_KEY_ENV),
                cache_dir=self.settings.cache_dir,
            ),
        )

    def test_ai_translation_api(self) -> None:
        self._save_ai_translation_settings_from_ui()
        service = make_translation_service(
            self.settings.translation_provider or "groq", self._ai_translation_config_from_ui()
        )
        if not hasattr(service, "check_usage"):
            return
        self.ai_test_result_label.setText("Đang kiểm tra API...")
        self.ai_test_api_button.setEnabled(False)

        def _run_check():
            return service.check_usage()

        worker = FunctionWorker(_run_check)
        worker.signals.finished.connect(self._on_ai_api_test_finished)
        worker.signals.error.connect(self._on_ai_api_test_error)
        self.thread_pool.start(worker)

    def _on_ai_api_test_finished(self, result: object) -> None:
        self.ai_test_api_button.setEnabled(True)
        self.settings.save()
        data = result if isinstance(result, dict) else {}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage_text = json.dumps(usage, ensure_ascii=False) if usage else "usage endpoint không khả dụng"
        self.ai_test_result_label.setText(
            f"API OK | models={data.get('model_count', '?')} | model={data.get('model', '')} | {usage_text}"
        )

    def _on_ai_api_test_error(self, message: str, trace: str = "") -> None:
        del trace
        self.ai_test_api_button.setEnabled(True)
        self.ai_test_result_label.setText(f"Lỗi API: {message}")
        self._show_error(message)

    def test_ai_translation_sample(self) -> None:
        self._save_ai_translation_settings_from_ui()
        service = make_translation_service("krouter", self._ai_translation_config_from_ui())
        if not hasattr(service, "test_translate_sample"):
            return
        self.ai_test_result_label.setText("Đang test dịch mẫu...")
        self.ai_test_translate_button.setEnabled(False)

        def _run_sample():
            return service.test_translate_sample()

        worker = FunctionWorker(_run_sample)
        worker.signals.finished.connect(self._on_ai_translate_test_finished)
        worker.signals.error.connect(self._on_ai_translate_test_error)
        self.thread_pool.start(worker)

    def _on_ai_translate_test_finished(self, result: object) -> None:
        self.ai_test_translate_button.setEnabled(True)
        self.settings.save()
        self.ai_test_result_label.setText(f"Dịch mẫu: {result}")

    def _on_ai_translate_test_error(self, message: str, trace: str = "") -> None:
        del trace
        self.ai_test_translate_button.setEnabled(True)
        self.ai_test_result_label.setText(f"Lỗi dịch mẫu: {message}")
        self._show_error(message)

    def _on_translation_finished(self, track: SubtitleTrack) -> None:
        self.project.subtitles["translated"] = track
        self.active_subtitle_key = "translated"
        self.subtitle_editor.load_track(track)
        self._set_ready("Dịch hoàn tất")
        self.log_panel.progress.setValue(100)
        self.translation_progress_label.setText(f"Dịch hoàn tất: {len(track.segments)} dòng")
        self.autosave_project()
        self.toast.show_message("Dịch hoàn tất")

    def generate_tts(self) -> None:
        track = (
            self.project.subtitles.get("translated")
            or self.project.subtitles.get("original")
            or self.subtitle_editor.to_track()
        )
        if not track.segments:
            self.toast.show_message("Không có dòng phụ đề để tạo giọng đọc")
            return
        output_dir = Path(self.settings.cache_dir) / "tts_segments"
        provider_name = self.tts_provider_box.currentText()
        self.settings.tts_provider = provider_name
        self.settings.tts_parallelism = self.tts_parallelism_input.value()
        self.settings.tts_batch_lines = self.tts_batch_lines_input.value()
        self.settings.tts_reuse_cache = self.tts_reuse_cache_check.isChecked()
        self.settings.save()
        provider = make_tts_service(provider_name)
        merged_output = Path(self.settings.cache_dir) / "tts_dub.wav"
        pipeline = TtsPipeline(provider, self.ffmpeg, self.builder)
        total_segments = len(track.segments)
        batch_lines = self.tts_batch_lines_input.value() if provider_name in {"melo", "edge", "edge-tts"} else 1
        self._set_busy(f"Đang tạo giọng đọc bằng {provider_name}")
        self.log_panel.progress.setRange(0, 100)
        self.log_panel.progress.setValue(0)
        if batch_lines > 1:
            self._set_tts_progress_status(
                f"Tạo giọng nhanh: đang gộp {total_segments} dòng thành các lô {batch_lines} dòng"
            )
        else:
            self._set_tts_progress_status(f"Tạo giọng 0/{total_segments} đoạn (0%) - 0.00 đoạn/giây")
        worker_holder: dict[str, FunctionWorker] = {}

        def _emit_tts_status(status: str) -> None:
            worker_holder["worker"].signals.progress.emit(99)
            worker_holder["worker"].signals.log.emit(status)

        def _run_tts() -> dict[str, object]:
            return pipeline.generate_timeline_dub(
                track,
                str(output_dir),
                str(merged_output),
                voice=self.voice_input.text(),
                rate=self.tts_rate_input.text(),
                pitch=self.tts_pitch_input.text(),
                use_translation=True,
                parallelism=self.tts_parallelism_input.value(),
                reuse_cache=self.tts_reuse_cache_check.isChecked(),
                batch_lines=batch_lines,
                on_tts_progress=lambda completed, total, elapsed: self._emit_tts_progress(
                    worker_holder["worker"], completed, total, elapsed
                ),
                on_status=_emit_tts_status,
            )

        worker = FunctionWorker(_run_tts)
        worker_holder["worker"] = worker
        worker.signals.finished.connect(self._on_tts_finished)
        worker.signals.error.connect(self._show_error)
        worker.signals.progress.connect(self._on_tts_progress)
        worker.signals.log.connect(self._set_tts_progress_status)
        self.thread_pool.start(worker)

    def _emit_tts_progress(
        self,
        worker: FunctionWorker,
        completed: int,
        total: int,
        elapsed_seconds: float,
    ) -> None:
        percent = int((completed / total) * 100) if total else 100
        speed = completed / elapsed_seconds if completed and elapsed_seconds > 0 else 0.0
        worker.signals.progress.emit(max(0, min(100, percent)))
        worker.signals.log.emit(f"Tạo giọng {completed}/{total} lô audio ({percent}%) - {speed:.2f} lô/giây")

    def _on_tts_progress(self, value: int) -> None:
        self.log_panel.progress.setRange(0, 100)
        self.log_panel.progress.setValue(max(0, min(100, value)))

    def _set_tts_progress_status(self, text: str) -> None:
        self.log_panel.set_status(text)
        self.tts_progress_label.setText(text)

    def _on_tts_finished(self, result: dict[str, object]) -> None:
        paths = result.get("segments") or []
        source_segments = int(result.get("source_segments") or len(paths))
        tts_units = int(result.get("tts_units") or len(paths))
        merged = str(result.get("merged") or "")
        if merged:
            self.dub_path_input.setText(merged)
            self.project.audio_mix.dub_path = merged
            self.settings.default_dub_path = merged
            self.settings.save()
        self._set_ready("Tạo giọng đọc hoàn tất")
        self.log_panel.progress.setValue(100)
        self.tts_progress_label.setText(f"Tạo giọng hoàn tất: {tts_units} lô audio cho {source_segments} dòng")
        self.autosave_project()
        self.toast.show_message(f"Đã tạo {tts_units} lô âm thanh và file lồng tiếng đã ghép")

    def choose_output_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Video xuất", str(Path(self.settings.output_dir) / "output.mp4"), "Video (*.mp4 *.mov *.mkv)"
        )
        if path:
            self.output_path_input.setText(path)
            self._refresh_command_preview()

    def enqueue_render(self, quality: str) -> None:
        if not self.project.source_video:
            self.toast.show_message("Hãy nhập video trước")
            return
        self._forms_to_project()
        output_path = self._resolve_output_path(quality)
        render = self._build_render_config(quality, output_path)
        render.subtitle_path = self._ensure_render_subtitle_asset(render)
        if quality == "final":
            self.project.render_config = render
            self.output_path_input.setText(output_path)
        self.render_queue.add_job(
            RenderJob(
                input_path=self.project.source_video,
                output_path=output_path,
                transform=self.project.video_transform,
                audio=self.project.audio_mix,
                render=render,
            )
        )
        self._refresh_command_preview()

    def _on_render_finished(self, result: RenderResult) -> None:
        self._set_ready(f"Xuất video hoàn tất: {result.output_path}")
        self.log_panel.set_progress(100, "100%")
        self.toast.show_message("Xuất video hoàn tất")

    def _run_command_worker(self, command: list[str], success_message: str) -> None:
        self._set_busy("Đang chạy ffmpeg")
        worker = FunctionWorker(self.ffmpeg.run_command, command, on_stderr=self.log_bridge.line.emit)
        worker.signals.finished.connect(lambda _result: self._on_simple_command_finished(success_message))
        worker.signals.error.connect(self._show_error)
        self.thread_pool.start(worker)

    def _on_simple_command_finished(self, message: str) -> None:
        self._set_ready(message)
        self.toast.show_message(message)

    def save_settings(self) -> None:
        self.settings.ffmpeg_path = self.ffmpeg_input.text().strip() or "ffmpeg"
        self.settings.ffprobe_path = self.ffprobe_input.text().strip() or "ffprobe"
        self.settings.output_dir = self.output_dir_input.text().strip()
        self.settings.cache_dir = self.cache_dir_input.text().strip()
        self.settings.asr_model = self.asr_model_input.currentText() or "small"
        self._set_combo_current_text(self.asr_model_box, self.settings.asr_model)
        self.settings.ui_language = self.ui_language_box.currentText()
        if hasattr(self, "translation_provider_box"):
            self.settings.translation_provider = self.translation_provider_box.currentData() or "google"
            self._save_ai_translation_settings_from_ui()
        if hasattr(self, "tts_provider_box"):
            self.settings.tts_provider = self.tts_provider_box.currentText() or "melo"
            self.settings.tts_parallelism = self.tts_parallelism_input.value()
            self.settings.tts_batch_lines = self.tts_batch_lines_input.value()
            self.settings.tts_reuse_cache = self.tts_reuse_cache_check.isChecked()
        self.settings.save()
        self.translation_service = self._make_translation_service_from_settings()
        self.ffmpeg = FfmpegService(self.settings.ffmpeg_path, self.settings.ffprobe_path)
        self.builder = FfmpegCommandBuilder(self.settings.ffmpeg_path)
        self.import_service = ImportProviderService([LocalImportProvider(self.ffmpeg), UrlImportProvider()])
        self.render_pipeline = RenderPipeline(self.ffmpeg, self.builder)
        self.render_queue = RenderQueue(self.render_pipeline, self.thread_pool)
        self.render_queue.job_started.connect(self._on_render_started)
        self.render_queue.job_finished.connect(self._on_render_finished)
        self.render_queue.job_failed.connect(self._on_worker_error)
        self.render_queue.job_progress.connect(self._on_render_progress)
        self.render_queue.log.connect(self.log_bridge.line.emit)
        self.toast.show_message("Đã lưu cấu hình")

    def reset_settings(self) -> None:
        self.settings = AppSettings()
        self.settings.save()
        self.ffmpeg_input.setText(self.settings.ffmpeg_path)
        self.ffprobe_input.setText(self.settings.ffprobe_path)
        self.output_dir_input.setText(self.settings.output_dir)
        self.cache_dir_input.setText(self.settings.cache_dir)
        self._set_combo_current_text(self.asr_model_input, self.settings.asr_model)
        self._set_combo_current_text(self.asr_model_box, self.settings.asr_model)
        if hasattr(self, "tts_provider_box"):
            self._set_combo_current_text(self.tts_provider_box, self.settings.tts_provider)
            self.tts_parallelism_input.setValue(self.settings.tts_parallelism)
            self.tts_batch_lines_input.setValue(self.settings.tts_batch_lines)
            self.tts_reuse_cache_check.setChecked(self.settings.tts_reuse_cache)
        if hasattr(self, "translation_provider_box"):
            self._set_combo_current_data(self.translation_provider_box, self.settings.translation_provider)
            self.ai_base_url_input.setText(self.settings.ai_translation_base_url)
            self._set_combo_current_text(self.ai_model_box, self.settings.ai_translation_model)
            self.ai_glossary_input.setPlainText(self.settings.ai_translation_glossary)
            self.ai_chunk_size_input.setValue(self.settings.ai_translation_chunk_size)
            self.ai_overlap_input.setValue(self.settings.ai_translation_overlap)
            self.ai_quality_check.setChecked(self.settings.ai_translation_quality_check)
        self.translation_service = self._make_translation_service_from_settings()
        self.toast.show_message("Đã đặt lại cấu hình")

    def run_self_test(self) -> None:
        self.save_settings()
        results = SystemValidator(self.settings).run()
        self.self_test_table.setRowCount(len(results))
        for row, result in enumerate(results):
            self.self_test_table.setItem(row, 0, QTableWidgetItem(result.name))
            self.self_test_table.setItem(row, 1, QTableWidgetItem("có" if result.ok else "không"))
            self.self_test_table.setItem(row, 2, QTableWidgetItem(result.message))
        self.self_test_table.resizeColumnsToContents()
        self.toast.show_message("Tự kiểm tra hoàn tất")

    def _choose_file_into(self, line_edit: QLineEdit, file_filter: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn file", str(Path.home()), file_filter)
        if path:
            line_edit.setText(path)
            self._refresh_command_preview()

    def use_generated_dub_as_default(self) -> None:
        dub_path = self._best_existing_dub_path()
        if not dub_path:
            self.toast.show_message("Chưa tìm thấy file lồng tiếng đã tạo")
            return
        self._apply_dub_path(dub_path, save_default=True)
        self.toast.show_message("Đã dùng file lồng tiếng đã tạo làm mặc định")

    def save_current_dub_as_default(self) -> None:
        dub_path = self.dub_path_input.text().strip()
        if not dub_path:
            self.toast.show_message("Chưa có file lồng tiếng để lưu mặc định")
            return
        if not Path(dub_path).exists():
            self.toast.show_message("File lồng tiếng hiện tại không tồn tại")
            return
        self._apply_dub_path(dub_path, save_default=True)
        self.toast.show_message("Đã lưu file lồng tiếng hiện tại làm mặc định")

    def use_vietnamese_dub_audio_mode(self) -> None:
        dub_path = self.dub_path_input.text().strip() or self._best_existing_dub_path()
        if dub_path:
            self._apply_dub_path(dub_path, save_default=True)
        self.original_gain.setValue(0.0)
        self.dub_gain.setValue(1.0)
        self.bgm_gain.setValue(0.0 if not self.bgm_path_input.text().strip() else self.bgm_gain.value())
        self._forms_to_project()
        self._refresh_command_preview()
        self.autosave_project()
        self.toast.show_message("Đã tắt tiếng gốc và dùng giọng Việt để xuất video")

    def _apply_dub_path(self, dub_path: str, *, save_default: bool = False) -> None:
        self.dub_path_input.setText(dub_path)
        self.project.audio_mix.dub_path = dub_path
        if save_default:
            self.settings.default_dub_path = dub_path
            self.settings.save()
        self._refresh_command_preview()
        self.autosave_project()

    def _best_existing_dub_path(self) -> str:
        candidates = [
            self.settings.default_dub_path,
            str(Path(self.settings.cache_dir) / "tts_dub.wav"),
        ]
        for path in candidates:
            if path and Path(path).exists():
                return path
        cache_dir = Path(self.settings.cache_dir)
        if cache_dir.exists():
            generated_files = sorted(
                cache_dir.glob("tts_dub*.wav"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            if generated_files:
                return str(generated_files[0])
        return ""

    def _forms_to_project(self) -> None:
        self._sync_project_name_from_input()
        self.project.video_transform.aspect_preset = self.aspect_box.currentData()  # type: ignore[assignment]
        self.project.video_transform.crop = self.crop_input.text().strip()
        self.project.video_transform.scale_width = self.scale_w.value() or None
        self.project.video_transform.scale_height = self.scale_h.value() or None
        self.project.video_transform.flip_horizontal = self.flip_check.isChecked()
        self.project.video_transform.blur_background = self.blur_check.isChecked()
        self.project.video_transform.watermark_path = self.watermark_input.text().strip()
        self.project.audio_mix.original_audio_volume = self.original_gain.value()
        self.project.audio_mix.dub_audio_volume = self.dub_gain.value()
        self.project.audio_mix.background_music_volume = self.bgm_gain.value()
        self.project.audio_mix.dub_offset_ms = self.dub_offset.value()
        self.project.audio_mix.normalize_loudness = self.normalize_audio.isChecked()
        self.project.audio_mix.amix_normalize = self.amix_normalize.isChecked()
        self.project.audio_mix.mute_original_audio = self.mute_original_audio.isChecked()
        self.project.audio_mix.duck_original_audio_when_dub = self.duck_original_audio.isChecked()
        self.project.audio_mix.dub_path = self.dub_path_input.text().strip()
        self.project.audio_mix.bgm_path = self.bgm_path_input.text().strip()
        self.project.render_config.output_path = self.output_path_input.text().strip()
        self.project.render_config.quality = "final"
        self.project.render_config.encoder = self.encoder_box.currentText()
        self.project.render_config.use_gpu = (
            self.gpu_check.isChecked() and self.encoder_box.currentText() == "h264_nvenc"
        )
        self.project.render_config.burn_subtitles = self.burn_subtitles.isChecked()
        self.project.render_config.preview_seconds = self.preview_seconds_input.value()
        self.project.render_config.use_timeline_range = self.use_timeline_range.isChecked()
        self.project.render_config.clip_start_ms = int(self.project.timeline.get("in_ms") or 0)
        self.project.render_config.clip_end_ms = self.project.timeline.get("out_ms")
        self.project.render_config.subtitle_font = self.subtitle_font_input.text().strip() or "Arial"
        self.project.render_config.subtitle_font_size = self.subtitle_font_size_input.value()
        self.project.render_config.subtitle_outline = self.subtitle_outline_input.value() or 2.8
        self.project.render_config.subtitle_shadow = self.subtitle_shadow_input.value() or 1.0
        self.project.render_config.subtitle_margin_bottom = self.subtitle_margin_bottom_input.value()
        self.project.render_config.subtitle_position_mode = self.subtitle_position_mode.currentText()  # type: ignore[assignment]
        custom_y = self.subtitle_custom_y_input.value()
        self.project.render_config.subtitle_custom_y = custom_y if custom_y > 0 else None
        self.project.render_config.subtitle_region_blur_enabled = self.subtitle_region_blur_check.isChecked()
        self.project.render_config.subtitle_region_blur_strength = self.subtitle_region_blur_strength_input.value()
        self.project.render_config.old_subtitle_mask_mode = self.old_subtitle_mask_mode.currentData() or "off"
        self.project.render_config.old_subtitle_mask_enabled = (
            self.project.render_config.old_subtitle_mask_mode != "off"
        )
        self.project.render_config.old_subtitle_mask_x = self.old_subtitle_mask_x.value()
        self.project.render_config.old_subtitle_mask_y = self.old_subtitle_mask_y.value()
        self.project.render_config.old_subtitle_mask_width = self.old_subtitle_mask_w.value()
        self.project.render_config.old_subtitle_mask_height = self.old_subtitle_mask_h.value()
        self.project.render_config.old_subtitle_mask_blur_strength = self.old_subtitle_mask_blur.value()
        if not 40 <= int(self.project.render_config.subtitle_box_opacity or 0) <= 120:
            self.project.render_config.subtitle_box_opacity = 88
        track = self.subtitle_editor.to_track()
        if track.segments:
            self.project.subtitles[self.active_subtitle_key] = track
        elif self.active_subtitle_key in self.project.subtitles:
            self.project.subtitles.pop(self.active_subtitle_key, None)

    def _has_project_content(self) -> bool:
        return bool(
            self.project.source_video
            or self.project.metadata
            or any(track.segments for track in self.project.subtitles.values())
        )

    def _project_to_forms(self) -> None:
        transform = self.project.video_transform
        for index in range(self.aspect_box.count()):
            if self.aspect_box.itemData(index) == transform.aspect_preset:
                self.aspect_box.setCurrentIndex(index)
                break
        self.crop_input.setText(transform.crop)
        self.scale_w.setValue(transform.scale_width or 0)
        self.scale_h.setValue(transform.scale_height or 0)
        self.flip_check.setChecked(transform.flip_horizontal)
        self.blur_check.setChecked(transform.blur_background)
        self.watermark_input.setText(transform.watermark_path)
        audio = self.project.audio_mix
        self.original_gain.setValue(audio.original_audio_volume)
        self.dub_gain.setValue(audio.dub_audio_volume)
        self.bgm_gain.setValue(audio.background_music_volume)
        self.dub_offset.setValue(audio.dub_offset_ms)
        self.normalize_audio.setChecked(audio.normalize_loudness)
        self.amix_normalize.setChecked(audio.amix_normalize)
        self.mute_original_audio.setChecked(audio.mute_original_audio)
        self.duck_original_audio.setChecked(audio.duck_original_audio_when_dub)
        self.dub_path_input.setText(audio.dub_path or self._best_existing_dub_path())
        self.bgm_path_input.setText(audio.bgm_path)
        render = self.project.render_config
        self.output_path_input.setText(render.output_path)
        self.encoder_box.setCurrentText(render.encoder)
        self.gpu_check.setChecked(render.use_gpu and render.encoder == "h264_nvenc")
        self.burn_subtitles.setChecked(render.burn_subtitles)
        self.preview_seconds_input.setValue(max(5, int(render.preview_seconds or 30)))
        self.use_timeline_range.setChecked(render.use_timeline_range)
        self.subtitle_font_input.setText(render.subtitle_font or "Arial")
        self.subtitle_font_size_input.setValue(max(0, int(render.subtitle_font_size or 0)))
        self.subtitle_outline_input.setValue(render.subtitle_outline or 2.8)
        self.subtitle_shadow_input.setValue(render.subtitle_shadow or 1.0)
        self.subtitle_margin_bottom_input.setValue(max(0, int(render.subtitle_margin_bottom or 0)))
        self._set_combo_current_text(self.subtitle_position_mode, render.subtitle_position_mode)
        self.subtitle_custom_y_input.setValue(max(0, int(render.subtitle_custom_y or 0)))
        self.subtitle_region_blur_check.setChecked(render.subtitle_region_blur_enabled)
        self.subtitle_region_blur_strength_input.setValue(max(1, int(render.subtitle_region_blur_strength or 6)))
        self._set_combo_current_data(self.old_subtitle_mask_mode, render.old_subtitle_mask_mode)
        self.old_subtitle_mask_x.setValue(max(0, int(render.old_subtitle_mask_x or 0)))
        self.old_subtitle_mask_y.setValue(max(0, int(render.old_subtitle_mask_y or 0)))
        self.old_subtitle_mask_w.setValue(max(0, int(render.old_subtitle_mask_width or 0)))
        self.old_subtitle_mask_h.setValue(max(0, int(render.old_subtitle_mask_height or 0)))
        self.old_subtitle_mask_blur.setValue(max(1, int(render.old_subtitle_mask_blur_strength or 10)))
        self.preview.in_ms = int(self.project.timeline.get("in_ms") or 0)
        self.preview.out_ms = self.project.timeline.get("out_ms")
        self._update_timeline_info()

    def _set_combo_current_text(self, combo: QComboBox, value: str) -> None:
        index = combo.findText(value)
        if index < 0:
            combo.addItem(value)
            index = combo.findText(value)
        combo.setCurrentIndex(index)

    def _set_combo_current_data(self, combo: QComboBox, value: str) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) == value:
                combo.setCurrentIndex(index)
                return

    def _refresh_project_panel(self) -> None:
        project_name = self._normalize_project_name(self.project.name) or UNTITLED_PROJECT_NAME
        self.project.name = project_name
        if self.project_name_input.text() != project_name:
            self.project_name_input.setText(project_name)
        self.project_title.setText(f"Tên hiện tại: {project_name}")
        if self.project.project_path:
            self.project_path_label.setText(f"Đường dẫn: {self.project.project_path}")
        else:
            self.project_path_label.setText(
                "Đường dẫn: chưa lưu. File dự án sẽ được tạo theo tên dự án khi bạn bấm Lưu."
            )
        self._refresh_recent_projects_box()

    def _refresh_recent_projects_box(self) -> None:
        if not hasattr(self, "recent_projects_box"):
            return
        previous_path = self.recent_projects_box.currentData()
        valid_paths = [path for path in self.settings.recent_projects if Path(path).exists()]
        if valid_paths != self.settings.recent_projects:
            self.settings.recent_projects = valid_paths
            self.settings.save()
        self.recent_projects_box.blockSignals(True)
        self.recent_projects_box.clear()
        for path in valid_paths:
            label = self._recent_project_label(path)
            self.recent_projects_box.addItem(label, path)
            index = self.recent_projects_box.count() - 1
            self.recent_projects_box.setItemData(index, path, Qt.ItemDataRole.ToolTipRole)
        self.recent_projects_box.blockSignals(False)
        has_recent = bool(valid_paths)
        self.recent_projects_box.setEnabled(has_recent)
        self.open_recent_button.setEnabled(has_recent)
        if has_recent:
            selected_path = previous_path if previous_path in valid_paths else valid_paths[0]
            selected_index = valid_paths.index(selected_path)
            self.recent_projects_box.setCurrentIndex(selected_index)
        self._update_recent_project_details()

    def _recent_project_label(self, path: str) -> str:
        target = Path(path)
        file_label = target.name.removesuffix(".reviewphim.json").removesuffix(".json")
        project_name = ""
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            project_name = self._normalize_project_name(str(payload.get("name") or ""))
        except Exception:
            project_name = ""
        if not project_name:
            project_name = file_label
        return f"{project_name} • {target.name}"

    def _update_recent_project_details(self) -> None:
        if not hasattr(self, "recent_project_detail_label"):
            return
        path = self.recent_projects_box.currentData() if self.recent_projects_box.count() else ""
        if not path:
            self.recent_project_detail_label.setText("Chưa có dự án gần đây.")
            return
        current_marker = " (đang mở)" if str(path) == self.project.project_path else ""
        self.recent_project_detail_label.setText(f"{path}{current_marker}")

    def _refresh_command_preview(self) -> None:
        if not hasattr(self, "command_preview"):
            return
        try:
            self._forms_to_project()
            input_path = self.project.source_video or "input.mp4"
            output_path = self.output_path_input.text().strip() or self._default_output_path("final")
            render = self._build_render_config("final", output_path)
            render.subtitle_path = self._ensure_render_subtitle_asset(render)
            command = self.render_pipeline.build_command(
                input_path,
                output_path,
                self.project.video_transform,
                self.project.audio_mix,
                render,
            )
            self.preview.set_subtitle_track(self._subtitle_track_for_render(), render)
            self._update_timeline_info()
            self.command_preview.setText(format_command(command))
        except Exception as exc:
            self.command_preview.setText(f"Không thể dựng lệnh: {exc}")

    def _default_output_path(self, quality: str, project_name: str | None = None) -> str:
        base_name = self._normalize_project_name(project_name or self.project.name) or UNTITLED_PROJECT_NAME
        return str(Path(self.settings.output_dir) / f"{base_name}_{quality}.mp4")

    def _resolve_output_path(self, quality: str) -> str:
        current = self.output_path_input.text().strip()
        if quality == "preview":
            return self._default_output_path("preview")
        if not current or current.endswith("_preview.mp4"):
            return self._default_output_path("final")
        return current

    def _build_render_config(self, quality: str, output_path: str) -> RenderConfig:
        base = self.project.render_config
        render = RenderConfig.preview(output_path) if quality == "preview" else RenderConfig.final(output_path)
        render.encoder = self.encoder_box.currentText()
        render.use_gpu = self.gpu_check.isChecked() and self.encoder_box.currentText() == "h264_nvenc"
        render.burn_subtitles = self.burn_subtitles.isChecked()
        render.preview_seconds = self.preview_seconds_input.value()
        render.use_timeline_range = self.use_timeline_range.isChecked()
        render.clip_start_ms = int(self.project.timeline.get("in_ms") or 0)
        render.clip_end_ms = self.project.timeline.get("out_ms")
        if self.project.metadata and self.project.metadata.duration:
            render.expected_output_duration_ms = int(float(self.project.metadata.duration) * 1000)
        render.subtitle_font = self.subtitle_font_input.text().strip() or base.subtitle_font or "Arial"
        render.subtitle_font_size = self.subtitle_font_size_input.value()
        render.subtitle_outline = self.subtitle_outline_input.value() or 2.8
        render.subtitle_shadow = self.subtitle_shadow_input.value() or 1.0
        render.subtitle_margin_bottom = self.subtitle_margin_bottom_input.value()
        render.subtitle_position_mode = self.subtitle_position_mode.currentText()  # type: ignore[assignment]
        render.subtitle_custom_y = self.subtitle_custom_y_input.value() or None
        render.subtitle_background_box = True
        render.subtitle_box_opacity = (
            base.subtitle_box_opacity if 40 <= int(base.subtitle_box_opacity or 0) <= 120 else 88
        )
        render.subtitle_region_blur_enabled = self.subtitle_region_blur_check.isChecked()
        render.subtitle_region_blur_strength = self.subtitle_region_blur_strength_input.value()
        render.old_subtitle_mask_mode = self.old_subtitle_mask_mode.currentData() or "off"
        render.old_subtitle_mask_enabled = render.old_subtitle_mask_mode != "off"
        render.old_subtitle_mask_x = self.old_subtitle_mask_x.value()
        render.old_subtitle_mask_y = self.old_subtitle_mask_y.value()
        render.old_subtitle_mask_width = self.old_subtitle_mask_w.value()
        render.old_subtitle_mask_height = self.old_subtitle_mask_h.value()
        render.old_subtitle_mask_blur_strength = self.old_subtitle_mask_blur.value()
        canvas_w, canvas_h = resolve_canvas_size(
            self.project.video_transform,
            source_width=self.project.metadata.width if self.project.metadata else None,
            source_height=self.project.metadata.height if self.project.metadata else None,
        )
        render.subtitle_canvas_width = canvas_w
        render.subtitle_canvas_height = canvas_h
        return render

    def _subtitle_track_for_render(self) -> SubtitleTrack:
        return (
            self.project.subtitles.get("translated")
            or self.project.subtitles.get(self.active_subtitle_key)
            or self.subtitle_editor.to_track()
        )

    def _ensure_render_subtitle_asset(self, render: RenderConfig) -> str:
        if not render.burn_subtitles:
            return ""
        track = self._subtitle_track_for_render()
        if not track.segments:
            return ""
        canvas_w, canvas_h = resolve_canvas_size(
            self.project.video_transform,
            source_width=self.project.metadata.width if self.project.metadata else None,
            source_height=self.project.metadata.height if self.project.metadata else None,
        )
        render.subtitle_canvas_width = canvas_w
        render.subtitle_canvas_height = canvas_h
        render.subtitle_region_blur_expr = (
            self._build_subtitle_blur_expression(track) if render.subtitle_region_blur_enabled else ""
        )
        output_path = Path(self.settings.cache_dir) / "render_subtitles.ass"
        stats = self.subtitle_service.describe_track(track)
        logging.getLogger(__name__).info(
            "Subtitle debug: count=%s first=%s last=%s target=%sx%s style=%s blur_enabled=%s blur_strength=%s",
            stats["count"],
            stats["first_start_ms"],
            stats["last_end_ms"],
            canvas_w,
            canvas_h,
            {
                "font": render.subtitle_font,
                "font_size": render.subtitle_font_size,
                "outline": render.subtitle_outline,
                "shadow": render.subtitle_shadow,
                "margin_bottom": render.subtitle_margin_bottom,
                "position_mode": render.subtitle_position_mode,
                "custom_y": render.subtitle_custom_y,
            },
            render.subtitle_region_blur_enabled,
            render.subtitle_region_blur_strength,
        )
        self.subtitle_service.export_overlay_ass(
            track,
            str(output_path),
            use_translation=True,
            video_width=canvas_w,
            video_height=canvas_h,
            render=render,
        )
        return str(output_path)

    def _build_subtitle_blur_expression(self, track: SubtitleTrack) -> str:
        return self.subtitle_service.build_visibility_expression(track)

    def _update_timeline_info(self) -> None:
        if not hasattr(self, "timeline_info_label"):
            return
        in_ms = int(self.project.timeline.get("in_ms") or 0)
        out_ms = self.project.timeline.get("out_ms")
        self.timeline_info_label.setText(f"In/Out: {in_ms} ms -> {out_ms if out_ms is not None else 'hết video'}")

    def _remember_project(self, path: str) -> None:
        self.settings.update_recent_project(path)
        self.settings.save()
        self._refresh_project_panel()

    def _on_editor_track_changed(self, track: SubtitleTrack) -> None:
        self.project.subtitles[self.active_subtitle_key] = track
        self.preview.set_subtitle_track(track, self.project.render_config)
        self._refresh_command_preview()

    def _on_in_out_changed(self, in_ms: int, out_ms: int | None) -> None:
        self.project.timeline = {"in_ms": in_ms, "out_ms": out_ms}
        self._update_timeline_info()
        self._refresh_command_preview()

    def _on_worker_error(self, message: str) -> None:
        self._show_error(message)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt API
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path:
                self.import_video(path)
                return

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.autosave_project()
        event.accept()
