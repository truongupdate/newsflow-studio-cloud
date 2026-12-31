"""Settings page.

File: app/ui/pages/settings.py
Purpose: Let the operator view and edit user-tunable settings persisted in the
    SQLite ``settings`` table via :class:`~app.core.settings.SettingsManager`.
    Settings are grouped into scannable cards: General (language), Pipeline
    (viral/quality thresholds and crawl interval), AI Models (active
    provider, per-provider API key + model, temperature, and a live "Test"
    connectivity check), Auto Content (auto-generate, default length, image
    source), and Appearance (dark/light theme). Values load lazily on first show
    and save on a background worker so the UI never blocks.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
    QDialog,
    QPlainTextEdit,
)

from app.core.voice_clone_store import VoiceCloneStore
from app_newsflow_legacy.core.constants import (
    AI_ROUTER_MODELS,
    AI_STUDIO_PROVIDERS,
    DEFAULT_AI_9ROUTER_BASE_URL,
    DEFAULT_AI_9ROUTER_MODEL,
    DEFAULT_AI_ROUTER_BASE_URL,
    DEFAULT_AI_ROUTER_MODEL,
    DEFAULT_AI_PROVIDER,
    DEFAULT_AI_TEMPERATURE,
    DEFAULT_AUTO_GENERATE,
    DEFAULT_CONTENT_DURATION,
    DEFAULT_CRAWL_INTERVAL_MINUTES,
    DEFAULT_IMAGE_SOURCE,
    DEFAULT_QUALITY_THRESHOLD,
    DEFAULT_VIRAL_THRESHOLD,
    GEMINI_MODELS,
    IMAGE_SOURCE_OPTIONS,
    OLLAMA_MODELS,
    OPENAI_MODELS,
    SETTINGS_KEY_AI_9ROUTER_BASE_URL,
    SETTINGS_KEY_AI_9ROUTER_KEY,
    SETTINGS_KEY_AI_9ROUTER_MODEL,
    SETTINGS_KEY_AI_GEMINI_KEY,
    SETTINGS_KEY_AI_GEMINI_KEY_LIST,
    SETTINGS_KEY_AI_GEMINI_KEY_MODE,
    SETTINGS_KEY_AI_GEMINI_MODEL,
    SETTINGS_KEY_AI_OLLAMA_BASE_URL,
    SETTINGS_KEY_AI_OLLAMA_ENABLED,
    SETTINGS_KEY_AI_OLLAMA_MODEL,
    SETTINGS_KEY_AI_OPENAI_KEY,
    SETTINGS_KEY_AI_OPENAI_MODEL,
    SETTINGS_KEY_AI_PROVIDER,
    SETTINGS_KEY_AI_ROUTER_BASE_URL,
    SETTINGS_KEY_AI_ROUTER_KEY,
    SETTINGS_KEY_AI_ROUTER_MODEL,
    SETTINGS_KEY_AI_TEMPERATURE,
    SETTINGS_KEY_AUTO_GENERATE,
    SETTINGS_KEY_DEFAULT_DURATION,
    SETTINGS_KEY_IMAGE_SOURCE,
    THEME_DARK,
    THEME_LIGHT,
    AIProviderType,
    ScriptDuration,
)
from app_newsflow_legacy.core.i18n import LANGUAGE_NAMES, SUPPORTED_LANGUAGES, tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.core.settings import SettingsManager
from app_newsflow_legacy.ui.i18n.controller import I18nController
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.theme.controller import ThemeController
from app.core.config import AppConfig
from app.services.auto_publish.settings_store import AutoPublishSettingsStore, AutoPublishSettings
from app.providers.tts_factory import make_single_provider, provider_output_extension
from app.ui.voice_presets import build_voice_choices

logger = get_logger(__name__)

# Settings keys persisted to the settings table.
KEY_VIRAL_THRESHOLD = "pipeline.viral_threshold"
KEY_QUALITY_THRESHOLD = "pipeline.quality_threshold"
KEY_CRAWL_INTERVAL = "crawler.interval_minutes"
# Default OpenAI/Gemini model names suggested when no value is persisted yet.
_DEFAULT_OPENAI_MODEL = OPENAI_MODELS[0]
_DEFAULT_GEMINI_MODEL = GEMINI_MODELS[0]
_DEFAULT_OLLAMA_MODEL = OLLAMA_MODELS[0]
_DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"

# Display labels for the script-duration choices in the Auto Content section.
_DURATION_LABEL_KEYS: dict[str, str] = {
    ScriptDuration.SHORT_15.value: "ai_studio.duration_15",
    ScriptDuration.MEDIUM_30.value: "ai_studio.duration_30",
    ScriptDuration.LONG_60.value: "ai_studio.duration_60",
    ScriptDuration.LONG_90.value: "ai_studio.duration_90",
    ScriptDuration.LONG_120.value: "ai_studio.duration_120",
    ScriptDuration.LONG_150.value: "ai_studio.duration_150",
}

# Display label keys for the image-source strategies.
_IMAGE_SOURCE_LABEL_KEYS: dict[str, str] = {
    "article_then_stock": "settings.image_source_article_then_stock",
    "article_only": "settings.image_source_article_only",
    "stock_only": "settings.image_source_stock_only",
}

# Keep Settings "Test model" responsive even when a router or cloud API
# accepts a connection but never returns a completion.
_MODEL_TEST_TIMEOUT_SECONDS = 12.0

VOICE_TEST_PROVIDER_CHOICES: tuple[tuple[str, str], ...] = (
    ("NGHI-TTS (Local)", "nghitts"),
    ("OmniVoice clone/custom", "omnivoice"),
    ("Edge TTS", "edge"),
    ("FPT.AI", "fpt"),
    ("ElevenLabs", "elevenlabs"),
    ("MeloTTS Vietnamese", "melo"),
    ("Piper TTS", "piper"),
)
_LOCAL_MODEL_TEST_TIMEOUT_SECONDS = 180.0


def _model_test_timeout_seconds(provider: str) -> float:
    """Return the Settings test timeout for the selected provider."""
    if provider in {
        AIProviderType.AI_9ROUTER.value,
        AIProviderType.AI_ROUTER.value,
        AIProviderType.OLLAMA.value,
    }:
        return _LOCAL_MODEL_TEST_TIMEOUT_SECONDS
    return _MODEL_TEST_TIMEOUT_SECONDS


class GeminiKeyListDialog(QDialog):
    """Dialog to input multiple Gemini API keys."""

    def __init__(self, initial_keys: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Danh sách API Key Gemini")
        self.resize(400, 300)
        
        layout = QVBoxLayout(self)
        
        label = QLabel("Nhập các API Key (mỗi key một dòng):")
        layout.addWidget(label)
        
        self.text_edit = QPlainTextEdit()
        # Convert comma-separated initial keys to newline-separated
        keys = [k.strip() for k in initial_keys.split(",") if k.strip()]
        self.text_edit.setPlainText("\n".join(keys))
        layout.addWidget(self.text_edit)
        
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        
        save_btn = QPushButton("Lưu")
        save_btn.clicked.connect(self.accept)
        btn_layout.addWidget(save_btn)
        
        cancel_btn = QPushButton("Hủy")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)
        
        layout.addLayout(btn_layout)
        
    def get_keys(self) -> str:
        text = self.text_edit.toPlainText()
        keys = [line.strip() for line in text.split("\n") if line.strip()]
        return ",".join(keys)


class SettingsPage(BasePage):
    """Page for viewing and editing persisted application settings.

    Constructed with optional :class:`SettingsManager` and
    :class:`ThemeController`. When the settings manager is absent the editors
    render with defaults but saving is disabled (placeholder-friendly for early
    bring-up and tests). The theme toggle works whenever a controller is
    attached, independently of the settings manager.
    """

    #: Emitted with a status message suitable for a toast.
    status_message = Signal(str)
    #: Emitted with persisted values after an explicit successful save.
    settings_saved = Signal(dict)

    def __init__(
        self,
        *,
        settings_manager: SettingsManager | None = None,
        theme_controller: ThemeController | None = None,
        i18n_controller: I18nController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the settings page.

        Args:
            settings_manager: Persists/loads tunable settings; optional.
            theme_controller: Controls and persists the active theme; optional.
            i18n_controller: Controls and persists the active language; optional.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self._settings = settings_manager
        self._theme = theme_controller
        self._i18n = i18n_controller
        self._voice_service: Any | None = None
        self._voice_preview_player: Any | None = None
        self._voice_preview_audio: Any | None = None
        self._voice_test_running = False
        self._voice_test_sample_text = ""
        self._workers: list[Any] = []
        self._build_ui()

    # --- Construction --------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct the scrollable, card-sectioned settings layout."""
        self._heading = QLabel(tr("settings.title"))
        heading_font = self._heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 6)
        heading_font.setBold(True)
        self._heading.setFont(heading_font)
        self.content_layout.addWidget(self._heading)

        self._subtitle = QLabel(tr("settings.subtitle"))
        self._subtitle.setObjectName("Muted")
        self._subtitle.setWordWrap(True)
        self.content_layout.addWidget(self._subtitle)

        self._build_action_row()

        # A scroll area keeps every section reachable on small windows.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        host = QWidget()
        self._sections = QVBoxLayout(host)
        self._sections.setContentsMargins(0, 0, 0, 0)
        self._sections.setSpacing(16)
        scroll.setWidget(host)
        self.content_layout.addWidget(scroll, 1)

        self._build_general_section()
        self._build_render_section()
        self._build_pipeline_section()
        self._build_ai_section()
        self._build_voice_test_section()
        self._build_content_section()
        self._build_appearance_section()
        self._sections.addStretch(1)

        self._set_actions_enabled(self._settings is not None)

    def _add_card(self, title_key: str) -> tuple[QLabel, QFormLayout]:
        """Add a titled card section and return its (title label, form layout).

        Args:
            title_key: i18n key for the section title.

        Returns:
            A tuple of the section title label and the card's form layout.
        """
        card = QFrame()
        card.setObjectName("Card")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(18, 16, 18, 18)
        outer.setSpacing(12)

        title = QLabel(tr(title_key))
        title.setObjectName("CardTitle")
        outer.addWidget(title)

        form = QFormLayout()
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        outer.addLayout(form)

        self._sections.addWidget(card)
        return title, form

    def _field_label(self, text: str) -> QLabel:
        """Build a left-aligned, readable field label for a form row.

        Args:
            text: The label text.

        Returns:
            The configured label.
        """
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _build_general_section(self) -> None:
        """Build the General card (language)."""
        self._lbl_general, form = self._add_card("settings.section_general")

        self.language_combo = QComboBox()
        for code in SUPPORTED_LANGUAGES:
            self.language_combo.addItem(LANGUAGE_NAMES.get(code, code.upper()), code)
        self._sync_language_combo()
        self.language_combo.setEnabled(self._i18n is not None)
        self.language_combo.currentIndexChanged.connect(self._on_language_selected)
        self._lbl_language = self._field_label(tr("settings.language"))
        form.addRow(self._lbl_language, self.language_combo)

        self.browser_mode_combo = QComboBox()
        self.browser_mode_combo.addItem("Chrome", "chrome")
        self.browser_mode_combo.addItem("CloakBrowser (Anti-detect)", "cloak")
        self.browser_mode_combo.addItem("GPM", "gpm")
        self._lbl_browser = self._field_label("Trình duyệt tự động:")
        form.addRow(self._lbl_browser, self.browser_mode_combo)


    def _build_render_section(self) -> None:
        """Build the Render config section."""
        self._lbl_render, form = self._add_card("Cấu hình Render Video (Đăng Tự Động)")
        
        self.render_codec = QComboBox()
        self.render_codec.addItems(["libx264 (H.264)", "libx265 (H.265)", "h264_nvenc (NVENC)", "h264_qsv (QSV)", "h264_amf (AMF)"])
        self._lbl_render_codec = self._field_label("Bộ mã hóa (Codec):")
        form.addRow(self._lbl_render_codec, self.render_codec)

        self.render_concurrent = QSpinBox()
        self.render_concurrent.setRange(1, 10)
        self.render_concurrent.setValue(2)
        self._lbl_render_concurrent = self._field_label("Số luồng song song:")
        form.addRow(self._lbl_render_concurrent, self.render_concurrent)

    def _build_pipeline_section(self) -> None:
        """Build the Pipeline card (thresholds + intervals)."""
        self._lbl_pipeline, form = self._add_card("settings.section_pipeline")

        self.viral_threshold = QSpinBox()
        self.viral_threshold.setRange(0, 100)
        self.viral_threshold.setValue(DEFAULT_VIRAL_THRESHOLD)
        self._lbl_viral = self._field_label(tr("settings.viral_threshold"))
        form.addRow(self._lbl_viral, self.viral_threshold)

        self.quality_threshold = QDoubleSpinBox()
        self.quality_threshold.setRange(0.0, 1.0)
        self.quality_threshold.setSingleStep(0.05)
        self.quality_threshold.setDecimals(2)
        self.quality_threshold.setValue(DEFAULT_QUALITY_THRESHOLD)
        self._lbl_quality = self._field_label(tr("settings.quality_threshold"))
        form.addRow(self._lbl_quality, self.quality_threshold)

        self.crawl_interval = QSpinBox()
        self.crawl_interval.setRange(1, 1440)
        self.crawl_interval.setValue(DEFAULT_CRAWL_INTERVAL_MINUTES)
        self.crawl_interval.setSuffix(tr("settings.suffix_min"))
        self._lbl_crawl = self._field_label(tr("settings.crawl_interval"))
        form.addRow(self._lbl_crawl, self.crawl_interval)



    def _build_ai_section(self) -> None:
        """Build the AI Models card (provider, keys, models, temperature, test)."""
        self._lbl_ai_group, form = self._add_card("settings.ai_models")

        self.ai_provider = QComboBox()
        for provider in AI_STUDIO_PROVIDERS:
            self.ai_provider.addItem(AIProviderType(provider).label, provider)
        self._select_combo_data(self.ai_provider, DEFAULT_AI_PROVIDER)
        self.ai_provider.currentIndexChanged.connect(self._on_provider_changed)
        self._lbl_ai_provider = self._field_label(tr("settings.ai_provider"))
        form.addRow(self._lbl_ai_provider, self.ai_provider)

        # OpenAI: API key (masked, show/hide) + model.
        self.openai_key = self._make_secret_field(tr("settings.api_key_placeholder"))
        self._lbl_openai_key = self._field_label(tr("settings.openai_key"))
        form.addRow(self._lbl_openai_key, self.openai_key)

        self.openai_model = QComboBox()
        self.openai_model.addItems(list(OPENAI_MODELS))
        self._select_combo_text(self.openai_model, _DEFAULT_OPENAI_MODEL)
        self._lbl_openai_model = self._field_label(tr("settings.openai_model"))
        form.addRow(self._lbl_openai_model, self.openai_model)

        # Gemini: API key (masked, show/hide) + model.
        self.gemini_key = self._make_secret_field(tr("settings.api_key_placeholder"))
        self.gemini_key_list = QLineEdit()
        self.gemini_key_list.setVisible(False)
        self.btn_gemini_key_list = QPushButton("Nhập danh sách API Key")
        self.btn_gemini_key_list.clicked.connect(self._open_gemini_key_list_dialog)
        
        self.gemini_key_mode = QComboBox()
        self.gemini_key_mode.addItems(["Lần lượt", "Ngẫu nhiên"])
        self.gemini_key_mode.setToolTip("Chế độ chọn API Key từ danh sách")

        gemini_key_layout = QHBoxLayout()
        gemini_key_layout.setContentsMargins(0, 0, 0, 0)
        gemini_key_layout.addWidget(self.gemini_key)
        gemini_key_layout.addWidget(self.btn_gemini_key_list)
        gemini_key_layout.addWidget(self.gemini_key_mode)

        gemini_key_widget = QWidget()
        gemini_key_widget.setLayout(gemini_key_layout)

        self._lbl_gemini_key = self._field_label(tr("settings.gemini_key"))
        form.addRow(self._lbl_gemini_key, gemini_key_widget)

        self.gemini_model = QComboBox()
        self.gemini_model.addItems(list(GEMINI_MODELS))
        self._select_combo_text(self.gemini_model, _DEFAULT_GEMINI_MODEL)
        self._lbl_gemini_model = self._field_label(tr("settings.gemini_model"))
        form.addRow(self._lbl_gemini_model, self.gemini_model)

        # AI 9router: public base URL + API key (masked) + model.
        self.ai_9router_base_url = QLineEdit()
        self.ai_9router_base_url.setPlaceholderText(DEFAULT_AI_9ROUTER_BASE_URL)
        self.ai_9router_base_url.setText(DEFAULT_AI_9ROUTER_BASE_URL)
        self._lbl_ai_9router_base_url = self._field_label(tr("settings.ai_9router_base_url"))
        form.addRow(self._lbl_ai_9router_base_url, self.ai_9router_base_url)

        self.ai_9router_key = self._make_secret_field(tr("settings.api_key_placeholder"))
        self._lbl_ai_9router_key = self._field_label(tr("settings.ai_9router_key"))
        form.addRow(self._lbl_ai_9router_key, self.ai_9router_key)

        self.ai_9router_model = QComboBox()
        self.ai_9router_model.addItems(list(AI_ROUTER_MODELS))
        self._select_combo_text(self.ai_9router_model, DEFAULT_AI_9ROUTER_MODEL)
        self._lbl_ai_9router_model = self._field_label(tr("settings.ai_9router_model"))
        form.addRow(self._lbl_ai_9router_model, self.ai_9router_model)

        # Local AI Router: local OpenAI-compatible endpoint + optional API key.
        self.ai_router_base_url = QLineEdit()
        self.ai_router_base_url.setPlaceholderText(DEFAULT_AI_ROUTER_BASE_URL)
        self.ai_router_base_url.setText(DEFAULT_AI_ROUTER_BASE_URL)
        self._lbl_ai_router_base_url = self._field_label(tr("settings.ai_router_base_url"))
        form.addRow(self._lbl_ai_router_base_url, self.ai_router_base_url)

        self.ai_router_key = self._make_secret_field(tr("settings.api_key_placeholder"))
        self._lbl_ai_router_key = self._field_label(tr("settings.ai_router_key"))
        form.addRow(self._lbl_ai_router_key, self.ai_router_key)

        self.ai_router_model = QComboBox()
        self.ai_router_model.addItems(list(AI_ROUTER_MODELS))
        self._select_combo_text(self.ai_router_model, DEFAULT_AI_ROUTER_MODEL)
        self._lbl_ai_router_model = self._field_label(tr("settings.ai_router_model"))
        form.addRow(self._lbl_ai_router_model, self.ai_router_model)

        # Ollama: local OpenAI-compatible endpoint + model (keyless).
        self.ollama_base_url = QLineEdit()
        self.ollama_base_url.setPlaceholderText(_DEFAULT_OLLAMA_BASE_URL)
        self.ollama_base_url.setText(_DEFAULT_OLLAMA_BASE_URL)
        self._lbl_ollama_base_url = self._field_label(tr("settings.ollama_base_url"))
        form.addRow(self._lbl_ollama_base_url, self.ollama_base_url)

        self.ollama_model = QComboBox()
        self.ollama_model.addItems(list(OLLAMA_MODELS))
        self._select_combo_text(self.ollama_model, _DEFAULT_OLLAMA_MODEL)
        self._lbl_ollama_model = self._field_label(tr("settings.ollama_model"))
        form.addRow(self._lbl_ollama_model, self.ollama_model)

        self.ai_temperature = QDoubleSpinBox()
        self.ai_temperature.setRange(0.0, 2.0)
        self.ai_temperature.setSingleStep(0.1)
        self.ai_temperature.setDecimals(2)
        self.ai_temperature.setValue(DEFAULT_AI_TEMPERATURE)
        self._lbl_ai_temperature = self._field_label(tr("settings.ai_temperature"))
        form.addRow(self._lbl_ai_temperature, self.ai_temperature)

        # Test row: a button that pings the active provider + a result label.
        test_row = QHBoxLayout()
        self.test_button = QPushButton(tr("settings.test_model"))
        self.test_button.setObjectName("Ghost")
        self.test_button.clicked.connect(self.test_model)
        test_row.addWidget(self.test_button)
        self.test_result = QLabel("")
        self.test_result.setObjectName("Muted")
        self.test_result.setWordWrap(True)
        test_row.addWidget(self.test_result, 1)
        self._lbl_test = self._field_label(tr("settings.test_label"))
        form.addRow(self._lbl_test, test_row)

    def _build_voice_test_section(self) -> None:
        """Build the TTS voice preview card."""
        self._lbl_voice_test_group, form = self._add_card("settings.voice_test_title")

        self.voice_test_provider = QComboBox()
        for label, value in VOICE_TEST_PROVIDER_CHOICES:
            self.voice_test_provider.addItem(label, value)
        self.voice_test_provider.currentIndexChanged.connect(
            lambda _index: self._populate_voice_test_voices()
        )
        self._lbl_voice_test_provider = self._field_label(
            tr("settings.voice_test_provider")
        )
        form.addRow(self._lbl_voice_test_provider, self.voice_test_provider)

        self.voice_test_voice = QComboBox()
        self.voice_test_voice.currentIndexChanged.connect(
            lambda _index: self._update_voice_test_enabled()
        )
        self._lbl_voice_test_voice = self._field_label(tr("settings.voice_test_voice"))
        form.addRow(self._lbl_voice_test_voice, self.voice_test_voice)

        self.voice_clone_name = QLineEdit()
        self.voice_clone_name.setClearButtonEnabled(True)
        self.voice_clone_name.setPlaceholderText("Ten giong clone")
        self._lbl_voice_clone_name = self._field_label("Clone giong OmniVoice")
        form.addRow(self._lbl_voice_clone_name, self.voice_clone_name)

        clone_file_row = QHBoxLayout()
        self.voice_clone_audio = QLineEdit()
        self.voice_clone_audio.setClearButtonEnabled(True)
        self.voice_clone_audio.setPlaceholderText("File audio mau de clone")
        clone_file_row.addWidget(self.voice_clone_audio, 1)
        self.voice_clone_pick_button = QPushButton("Chon audio")
        self.voice_clone_pick_button.setObjectName("Ghost")
        self.voice_clone_pick_button.clicked.connect(self._choose_voice_clone_audio)
        clone_file_row.addWidget(self.voice_clone_pick_button)
        self.voice_clone_save_button = QPushButton("Luu clone")
        self.voice_clone_save_button.setObjectName("Ghost")
        self.voice_clone_save_button.clicked.connect(self.save_voice_clone_from_ui)
        clone_file_row.addWidget(self.voice_clone_save_button)
        self._lbl_voice_clone_audio = self._field_label("Audio mau")
        form.addRow(self._lbl_voice_clone_audio, clone_file_row)

        clone_manage_row = QHBoxLayout()
        self.voice_clone_profiles = QComboBox()
        clone_manage_row.addWidget(self.voice_clone_profiles, 1)
        self.voice_clone_select_button = QPushButton("Chon giong")
        self.voice_clone_select_button.setObjectName("Ghost")
        self.voice_clone_select_button.clicked.connect(self.select_saved_voice_clone)
        clone_manage_row.addWidget(self.voice_clone_select_button)
        self.voice_clone_delete_button = QPushButton("Xoa")
        self.voice_clone_delete_button.setObjectName("Ghost")
        self.voice_clone_delete_button.clicked.connect(self.delete_saved_voice_clone)
        clone_manage_row.addWidget(self.voice_clone_delete_button)
        self.voice_clone_refresh_button = QPushButton("Lam moi")
        self.voice_clone_refresh_button.setObjectName("Ghost")
        self.voice_clone_refresh_button.clicked.connect(self._reload_voice_clone_profiles)
        clone_manage_row.addWidget(self.voice_clone_refresh_button)
        self._lbl_voice_clone_profiles = self._field_label("Giong da luu")
        form.addRow(self._lbl_voice_clone_profiles, clone_manage_row)

        self.voice_test_text = QLineEdit()
        self.voice_test_text.setClearButtonEnabled(True)
        self.voice_test_text.setPlaceholderText(tr("settings.voice_test_placeholder"))
        self._voice_test_sample_text = tr("settings.voice_test_default_text")
        self.voice_test_text.setText(self._voice_test_sample_text)
        self.voice_test_text.textChanged.connect(
            lambda _text: self._update_voice_test_enabled()
        )
        self._lbl_voice_test_text = self._field_label(tr("settings.voice_test_text"))
        form.addRow(self._lbl_voice_test_text, self.voice_test_text)

        test_row = QHBoxLayout()
        self.voice_test_button = QPushButton(tr("settings.voice_test_button"))
        self.voice_test_button.setObjectName("Ghost")
        self.voice_test_button.clicked.connect(self.test_voice)
        test_row.addWidget(self.voice_test_button)
        self.voice_test_result = QLabel("")
        self.voice_test_result.setObjectName("Muted")
        self.voice_test_result.setWordWrap(True)
        test_row.addWidget(self.voice_test_result, 1)
        self._lbl_voice_test_action = self._field_label(tr("settings.voice_test_action"))
        form.addRow(self._lbl_voice_test_action, test_row)

        self._reload_voice_clone_profiles()
        self._update_voice_test_enabled()

    def _build_content_section(self) -> None:
        """Build the Auto Content card (auto-generate, length, image source)."""
        self._lbl_content_group, form = self._add_card("settings.auto_content")

        self.auto_generate = QCheckBox(tr("settings.auto_generate"))
        self.auto_generate.setChecked(DEFAULT_AUTO_GENERATE)
        self._lbl_auto_generate = self._field_label(tr("settings.auto_generate_label"))
        form.addRow(self._lbl_auto_generate, self.auto_generate)

        self.default_duration = QComboBox()
        for value, label_key in _DURATION_LABEL_KEYS.items():
            self.default_duration.addItem(tr(label_key), value)
        self._select_combo_data(self.default_duration, DEFAULT_CONTENT_DURATION)
        self._lbl_default_duration = self._field_label(tr("settings.default_duration"))
        form.addRow(self._lbl_default_duration, self.default_duration)

        self.image_source = QComboBox()
        for value in IMAGE_SOURCE_OPTIONS:
            self.image_source.addItem(tr(_IMAGE_SOURCE_LABEL_KEYS[value]), value)
        self._select_combo_data(self.image_source, DEFAULT_IMAGE_SOURCE)
        self._lbl_image_source = self._field_label(tr("settings.image_source"))
        form.addRow(self._lbl_image_source, self.image_source)

    def _build_appearance_section(self) -> None:
        """Build the Appearance card (theme)."""
        self._lbl_appearance, form = self._add_card("settings.section_appearance")

        self.dark_theme = QCheckBox(tr("settings.use_dark_theme"))
        is_dark = self._theme is None or self._theme.current_theme == THEME_DARK
        self.dark_theme.setChecked(is_dark)
        self.dark_theme.setEnabled(self._theme is not None)
        self.dark_theme.toggled.connect(self._on_theme_toggled)
        self._lbl_theme = self._field_label(tr("settings.theme"))
        form.addRow(self._lbl_theme, self.dark_theme)

    def _build_action_row(self) -> None:
        """Build the always-visible Save/Reload action row above the long form."""
        button_row = QHBoxLayout()
        self.save_button = QPushButton(tr("settings.save"))
        self.save_button.setObjectName("Primary")
        self.reload_button = QPushButton(tr("settings.reload"))
        button_row.addStretch(1)
        button_row.addWidget(self.reload_button)
        button_row.addWidget(self.save_button)
        self.content_layout.addLayout(button_row)

        self.save_button.clicked.connect(self.save)
        self.reload_button.clicked.connect(self.refresh)

    def _make_secret_field(self, placeholder: str) -> QLineEdit:
        """Create a masked API-key input with an inline show/hide toggle.

        Args:
            placeholder: Placeholder text shown when empty.

        Returns:
            The configured password line edit.
        """
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setPlaceholderText(placeholder)
        field.setClearButtonEnabled(True)
        # An inline action toggles visibility without leaving the field.
        action = field.addAction(
            _eye_icon(), QLineEdit.ActionPosition.TrailingPosition
        )
        action.setToolTip(tr("settings.toggle_visibility"))
        action.triggered.connect(lambda: _toggle_echo(field))
        return field

    @staticmethod
    def _select_combo_data(combo: QComboBox, data: object) -> None:
        """Select the combo entry whose data matches ``data`` (no-op if absent)."""
        index = combo.findData(data)
        if index >= 0:
            combo.setCurrentIndex(index)

    @staticmethod
    def _select_combo_text(combo: QComboBox, text: str) -> None:
        """Select a model by its text, adding it to the list when not present.

        The model combos are non-editable dropdowns, so a persisted value that
        is not in the curated list is appended once and then selected — the
        operator picks from the list rather than typing.

        Args:
            combo: The (non-editable) combo box.
            text: The model name to select.
        """
        value = (text or "").strip()
        if not value:
            return
        index = combo.findText(value)
        if index < 0:
            combo.addItem(value)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _set_actions_enabled(self, enabled: bool) -> None:
        """Enable or disable the save/reload actions.

        Args:
            enabled: Whether a settings manager is attached.
        """
        self.save_button.setEnabled(enabled)
        self.reload_button.setEnabled(enabled)

    # --- Service wiring ------------------------------------------------------

    def set_services(
        self,
        *,
        settings_manager: SettingsManager | None = None,
        theme_controller: ThemeController | None = None,
        i18n_controller: I18nController | None = None,
        voice_service: Any | None = None,
    ) -> None:
        """Attach settings, theme, language, and/or voice services.

        Args:
            settings_manager: Persists/loads tunable settings.
            theme_controller: Controls and persists the active theme.
            i18n_controller: Controls and persists the active language.
            voice_service: Generates short NGHI-TTS preview audio.
        """
        if settings_manager is not None:
            self._settings = settings_manager
        if theme_controller is not None:
            self._theme = theme_controller
            self.dark_theme.setEnabled(True)
            self.dark_theme.setChecked(self._theme.current_theme == THEME_DARK)
        if i18n_controller is not None:
            self._i18n = i18n_controller
            self.language_combo.setEnabled(True)
            self._sync_language_combo()
        if voice_service is not None:
            self.set_voice_service(voice_service)
        self._set_actions_enabled(self._settings is not None)
        if self.is_loaded:
            self.refresh()

    def set_voice_service(self, voice_service: Any | None) -> None:
        """Attach the voice preview service and refresh the voice dropdown."""
        self._voice_service = voice_service
        self._populate_voice_test_voices()

    def _populate_voice_test_voices(self) -> None:
        """Load selectable voices from the attached runtime voice service."""
        current = str(self.voice_test_voice.currentData() or "").strip()
        provider_code = self._voice_test_provider_code()
        self.voice_test_voice.blockSignals(True)
        self.voice_test_voice.clear()
        for voice_id, label in self._voice_test_voice_items(provider_code):
            self.voice_test_voice.addItem(label, voice_id)
        if current:
            index = self.voice_test_voice.findData(current)
            if index >= 0:
                self.voice_test_voice.setCurrentIndex(index)
        self.voice_test_voice.blockSignals(False)
        self._update_voice_test_enabled()

    def _choose_voice_clone_audio(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Chon audio mau de clone giong",
            str(Path.home()),
            "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)",
        )
        if path:
            self.voice_clone_audio.setText(path)
            if not self.voice_clone_name.text().strip():
                self.voice_clone_name.setText(Path(path).stem)

    def save_voice_clone_from_ui(self) -> str:
        """Import the selected sample audio as a reusable OmniVoice clone."""
        try:
            profile = VoiceCloneStore().import_audio_profile(
                self.voice_clone_audio.text().strip(),
                name=self.voice_clone_name.text().strip(),
                instruct="Vietnamese narrator, moderate pitch",
            )
        except Exception as exc:
            msg = f"Luu giong clone that bai: {exc}"
            self._set_voice_test_result(msg, ok=False)
            self.status_message.emit(msg)
            return ""

        voice_choice = profile.voice_choice
        self._reload_voice_clone_profiles(profile.profile_id)
        self._select_combo_data(self.voice_test_provider, "omnivoice")
        self._populate_voice_test_voices()
        self._select_voice_test_voice(voice_choice, f"[OmniVoice cloned] {profile.name}")
        self.voice_clone_name.setText(profile.name)
        self.voice_clone_audio.setText(profile.ref_audio)
        msg = f"Da luu giong clone: {profile.name}"
        self._set_voice_test_result(msg, ok=True)
        self.status_message.emit(msg)
        return voice_choice

    def _reload_voice_clone_profiles(self, selected_profile_id: str = "") -> None:
        if not hasattr(self, "voice_clone_profiles"):
            return
        current = selected_profile_id or str(self.voice_clone_profiles.currentData() or "")
        self.voice_clone_profiles.blockSignals(True)
        self.voice_clone_profiles.clear()
        for profile in VoiceCloneStore().list_profiles():
            label = profile.name
            audio_name = Path(profile.ref_audio).name
            if audio_name:
                label = f"{label} - {audio_name}"
            self.voice_clone_profiles.addItem(label, profile.profile_id)
        self.voice_clone_profiles.blockSignals(False)
        if current:
            index = self.voice_clone_profiles.findData(current)
            if index >= 0:
                self.voice_clone_profiles.setCurrentIndex(index)

    def select_saved_voice_clone(self) -> str:
        profile_id = str(self.voice_clone_profiles.currentData() or "").strip()
        if not profile_id:
            msg = "Chua co giong clone nao de chon."
            self._set_voice_test_result(msg, ok=False)
            self.status_message.emit(msg)
            return ""
        profile = VoiceCloneStore().get_profile(profile_id)
        if profile is None:
            msg = "Khong tim thay giong clone da luu."
            self._set_voice_test_result(msg, ok=False)
            self.status_message.emit(msg)
            self._reload_voice_clone_profiles()
            return ""
        self._select_combo_data(self.voice_test_provider, "omnivoice")
        self._populate_voice_test_voices()
        self._select_voice_test_voice(profile.voice_choice, f"[OmniVoice cloned] {profile.name}")
        self.voice_clone_name.setText(profile.name)
        self.voice_clone_audio.setText(profile.ref_audio)
        msg = f"Da chon giong clone: {profile.name}"
        self._set_voice_test_result(msg, ok=True)
        self.status_message.emit(msg)
        return profile.voice_choice

    def delete_saved_voice_clone(self) -> bool:
        profile_id = str(self.voice_clone_profiles.currentData() or "").strip()
        if not profile_id:
            msg = "Chua chon giong clone de xoa."
            self._set_voice_test_result(msg, ok=False)
            self.status_message.emit(msg)
            return False
        deleted = VoiceCloneStore().delete_profile(profile_id)
        self._reload_voice_clone_profiles()
        self._populate_voice_test_voices()
        if deleted:
            msg = f"Da xoa giong clone: {profile_id}"
            self._set_voice_test_result(msg, ok=True)
        else:
            msg = f"Khong tim thay giong clone: {profile_id}"
            self._set_voice_test_result(msg, ok=False)
        self.status_message.emit(msg)
        return deleted

    def _select_voice_test_voice(self, voice_id: str, label: str = "") -> None:
        voice = str(voice_id or "").strip()
        if not voice:
            return
        index = self.voice_test_voice.findData(voice)
        if index < 0:
            self.voice_test_voice.addItem(label or voice, voice)
            index = self.voice_test_voice.findData(voice)
        if index >= 0:
            self.voice_test_voice.setCurrentIndex(index)
        self._update_voice_test_enabled()

    def _voice_test_voice_items(self, provider_code: str = "") -> list[tuple[str, str]]:
        """Return unique ``(voice_id, label)`` entries for the preview combo."""
        provider = provider_code or self._voice_test_provider_code()
        if provider and provider != "nghitts":
            choices = build_voice_choices(provider=provider)
            if choices:
                return [(value, label) for label, value in choices]
            if provider == "omnivoice":
                return [("omnivoice:auto", "OmniVoice auto")]
            return []
        if self._voice_service is None:
            return []
        list_voices = getattr(self._voice_service, "list_voices", None)
        if not callable(list_voices):
            return []
        try:
            voices = list_voices()
        except Exception as exc:  # pragma: no cover - defensive runtime catalog
            logger.warning("Settings: voice catalog unavailable: %s", exc)
            return []

        items: list[tuple[str, str]] = []
        seen: set[str] = set()
        for voice in voices:
            voice_id = str(getattr(voice, "voice_id", voice) or "").strip()
            if not voice_id or voice_id in seen:
                continue
            name = str(getattr(voice, "name", "") or "").strip()
            items.append((voice_id, name or voice_id))
            seen.add(voice_id)
        return items

    def _voice_test_provider_code(self) -> str:
        """Return the selected TTS preview provider code."""
        provider = str(self.voice_test_provider.currentData() or "").strip()
        return provider or "nghitts"

    def _update_voice_test_enabled(self) -> None:
        """Keep voice preview controls enabled only when a test can run."""
        provider_code = self._voice_test_provider_code()
        has_service = provider_code != "nghitts" or self._voice_service is not None
        has_voice = self.voice_test_voice.currentData() is not None
        has_text = bool(self.voice_test_text.text().strip())
        self.voice_test_voice.setEnabled(has_service and self.voice_test_voice.count() > 0)
        self.voice_test_text.setEnabled(has_service)
        self.voice_test_button.setEnabled(
            has_service and has_voice and has_text and not self._voice_test_running
        )

    def on_first_show(self) -> None:
        """Lazily load persisted settings on first display (Req 15.7)."""
        self.refresh()

    # --- Load ----------------------------------------------------------------

    def refresh(self) -> None:
        """Reload editor values from the settings manager."""
        if self._settings is None:
            return
        logger.info("Settings: loading configuration...")
        worker = self._spawn(self._load_settings)
        worker.finished_ok.connect(self._apply_settings)
        worker.error.connect(self._emit_error)
        worker.start()

    async def _load_settings(self) -> dict[str, Any]:
        """Fetch the editable settings from the manager.

        Returns:
            A mapping of setting key to its current (or default) value.
        """
        assert self._settings is not None


        get = self._settings.get
        return {
            "browser.automation_mode": await get("browser.automation_mode", "chrome"),
            KEY_VIRAL_THRESHOLD: await get(KEY_VIRAL_THRESHOLD, DEFAULT_VIRAL_THRESHOLD),
            KEY_QUALITY_THRESHOLD: await get(
                KEY_QUALITY_THRESHOLD, DEFAULT_QUALITY_THRESHOLD
            ),
            KEY_CRAWL_INTERVAL: await get(
                KEY_CRAWL_INTERVAL, DEFAULT_CRAWL_INTERVAL_MINUTES
            ),
            SETTINGS_KEY_AI_PROVIDER: await get(
                SETTINGS_KEY_AI_PROVIDER, DEFAULT_AI_PROVIDER
            ),
            SETTINGS_KEY_AI_OPENAI_KEY: await get(SETTINGS_KEY_AI_OPENAI_KEY, ""),
            SETTINGS_KEY_AI_OPENAI_MODEL: await get(
                SETTINGS_KEY_AI_OPENAI_MODEL, _DEFAULT_OPENAI_MODEL
            ),
            SETTINGS_KEY_AI_GEMINI_KEY: await get(SETTINGS_KEY_AI_GEMINI_KEY, ""),
            SETTINGS_KEY_AI_GEMINI_KEY_LIST: await get(SETTINGS_KEY_AI_GEMINI_KEY_LIST, ""),
            SETTINGS_KEY_AI_GEMINI_KEY_MODE: await get(SETTINGS_KEY_AI_GEMINI_KEY_MODE, "Lần lượt"),
            SETTINGS_KEY_AI_GEMINI_MODEL: await get(
                SETTINGS_KEY_AI_GEMINI_MODEL, _DEFAULT_GEMINI_MODEL
            ),
            SETTINGS_KEY_AI_9ROUTER_KEY: await get(SETTINGS_KEY_AI_9ROUTER_KEY, ""),
            SETTINGS_KEY_AI_9ROUTER_MODEL: await get(
                SETTINGS_KEY_AI_9ROUTER_MODEL, DEFAULT_AI_9ROUTER_MODEL
            ),
            SETTINGS_KEY_AI_9ROUTER_BASE_URL: await get(
                SETTINGS_KEY_AI_9ROUTER_BASE_URL, DEFAULT_AI_9ROUTER_BASE_URL
            ),
            SETTINGS_KEY_AI_ROUTER_KEY: await get(SETTINGS_KEY_AI_ROUTER_KEY, ""),
            SETTINGS_KEY_AI_ROUTER_MODEL: await get(
                SETTINGS_KEY_AI_ROUTER_MODEL, DEFAULT_AI_ROUTER_MODEL
            ),
            SETTINGS_KEY_AI_ROUTER_BASE_URL: await get(
                SETTINGS_KEY_AI_ROUTER_BASE_URL, DEFAULT_AI_ROUTER_BASE_URL
            ),
            SETTINGS_KEY_AI_OLLAMA_ENABLED: await get(
                SETTINGS_KEY_AI_OLLAMA_ENABLED, False
            ),
            SETTINGS_KEY_AI_OLLAMA_BASE_URL: await get(
                SETTINGS_KEY_AI_OLLAMA_BASE_URL, _DEFAULT_OLLAMA_BASE_URL
            ),
            SETTINGS_KEY_AI_OLLAMA_MODEL: await get(
                SETTINGS_KEY_AI_OLLAMA_MODEL, _DEFAULT_OLLAMA_MODEL
            ),
            SETTINGS_KEY_AI_TEMPERATURE: await get(
                SETTINGS_KEY_AI_TEMPERATURE, DEFAULT_AI_TEMPERATURE
            ),
            SETTINGS_KEY_AUTO_GENERATE: await get(
                SETTINGS_KEY_AUTO_GENERATE, DEFAULT_AUTO_GENERATE
            ),
            SETTINGS_KEY_DEFAULT_DURATION: await get(
                SETTINGS_KEY_DEFAULT_DURATION, DEFAULT_CONTENT_DURATION
            ),
            SETTINGS_KEY_IMAGE_SOURCE: await get(
                SETTINGS_KEY_IMAGE_SOURCE, DEFAULT_IMAGE_SOURCE
            ),
        }

    def _apply_settings(self, values: object) -> None:
        """Apply loaded setting values to the editors.

        Tolerates partial payloads (missing keys fall back to the editor's
        current value), so older callers/tests that omit newer keys still work.

        Args:
            values: The mapping produced by :meth:`_load_settings`.
        """
        if not isinstance(values, dict):
            return

        def _get(key: str, default: Any) -> Any:
            return values.get(key, default)

        automation_mode = str(_get("browser.automation_mode", "chrome"))
        self._select_combo_data(self.browser_mode_combo, automation_mode)

        self.viral_threshold.setValue(int(_get(KEY_VIRAL_THRESHOLD, self.viral_threshold.value())))
        self.quality_threshold.setValue(
            float(_get(KEY_QUALITY_THRESHOLD, self.quality_threshold.value()))
        )
        self.crawl_interval.setValue(int(_get(KEY_CRAWL_INTERVAL, self.crawl_interval.value())))
        self._select_combo_data(
            self.ai_provider, str(_get(SETTINGS_KEY_AI_PROVIDER, self.selected_provider()))
        )
        self.openai_key.setText(str(_get(SETTINGS_KEY_AI_OPENAI_KEY, self.openai_key.text())))
        self._select_combo_text(
            self.openai_model,
            str(_get(SETTINGS_KEY_AI_OPENAI_MODEL, self.openai_model.currentText())),
        )
        self.gemini_key.setText(str(_get(SETTINGS_KEY_AI_GEMINI_KEY, self.gemini_key.text())))
        self.gemini_key_list.setText(str(_get(SETTINGS_KEY_AI_GEMINI_KEY_LIST, self.gemini_key_list.text())))
        self._select_combo_text(
            self.gemini_key_mode,
            str(_get(SETTINGS_KEY_AI_GEMINI_KEY_MODE, self.gemini_key_mode.currentText()))
        )
        self._select_combo_text(
            self.gemini_model,
            str(_get(SETTINGS_KEY_AI_GEMINI_MODEL, self.gemini_model.currentText())),
        )
        self.ai_9router_key.setText(
            str(_get(SETTINGS_KEY_AI_9ROUTER_KEY, self.ai_9router_key.text()))
        )
        self._select_combo_text(
            self.ai_9router_model,
            str(
                _get(
                    SETTINGS_KEY_AI_9ROUTER_MODEL,
                    self.ai_9router_model.currentText(),
                )
            ),
        )
        self.ai_9router_base_url.setText(
            str(
                _get(
                    SETTINGS_KEY_AI_9ROUTER_BASE_URL,
                    self.ai_9router_base_url.text(),
                )
            )
        )
        self.ai_router_key.setText(
            str(_get(SETTINGS_KEY_AI_ROUTER_KEY, self.ai_router_key.text()))
        )
        self._select_combo_text(
            self.ai_router_model,
            str(_get(SETTINGS_KEY_AI_ROUTER_MODEL, self.ai_router_model.currentText())),
        )
        self.ai_router_base_url.setText(
            str(_get(SETTINGS_KEY_AI_ROUTER_BASE_URL, self.ai_router_base_url.text()))
        )
        self.ollama_base_url.setText(
            str(_get(SETTINGS_KEY_AI_OLLAMA_BASE_URL, self.ollama_base_url.text()))
        )
        self._select_combo_text(
            self.ollama_model,
            str(_get(SETTINGS_KEY_AI_OLLAMA_MODEL, self.ollama_model.currentText())),
        )
        self.ai_temperature.setValue(
            float(_get(SETTINGS_KEY_AI_TEMPERATURE, self.ai_temperature.value()))
        )
        self.auto_generate.setChecked(
            bool(_get(SETTINGS_KEY_AUTO_GENERATE, self.auto_generate.isChecked()))
        )
        self._select_combo_data(
            self.default_duration,
            str(_get(SETTINGS_KEY_DEFAULT_DURATION, self.default_duration.currentData())),
        )
        self._select_combo_data(
            self.image_source,
            str(_get(SETTINGS_KEY_IMAGE_SOURCE, self.image_source.currentData())),
        )
        

        self._update_provider_visibility()

        # Render configs load
        try:
            store = AutoPublishSettingsStore(AppConfig.load())
            ap_dict = store.load().to_dict()
            codec_val = ap_dict.get("video", {}).get("codec", "libx264")
            for i in range(self.render_codec.count()):
                if self.render_codec.itemText(i).startswith(codec_val):
                    self.render_codec.setCurrentIndex(i)
                    break
            self.render_concurrent.setValue(int(ap_dict.get("schedule", {}).get("concurrent_jobs", 2)))
        except Exception as e:
            logger.error(f"Failed to load AutoPublishSettings: {e}")

        self.status_message.emit(tr("settings.settings_loaded"))

    # --- Save ----------------------------------------------------------------

    def save(self) -> None:
        """Persist the current editor values via a background worker."""
        if self._settings is None:
            self._emit_error(tr("settings.settings_unavailable"))
            return
        logger.info("Settings: saving configuration...")
        values = self.current_values()
        worker = self._spawn(lambda: self._save_settings(values))
        worker.finished_ok.connect(
            lambda _: self._on_settings_saved(values)
        )
        worker.error.connect(self._emit_error)
        worker.start()

    def _on_settings_saved(self, values: dict[str, Any]) -> None:
        """Report a successful settings save."""
        logger.info("Settings: configuration saved.")
        self.status_message.emit(tr("settings.settings_saved"))
        self.settings_saved.emit(dict(values))

    def current_values(self) -> dict[str, Any]:
        """Return the current editor values keyed by setting key.

        Returns:
            A mapping of setting key to the editor's current value.
        """
        return {
            "browser.automation_mode": str(self.browser_mode_combo.currentData()),
            KEY_VIRAL_THRESHOLD: self.viral_threshold.value(),
            KEY_QUALITY_THRESHOLD: round(self.quality_threshold.value(), 2),
            KEY_CRAWL_INTERVAL: self.crawl_interval.value(),
            SETTINGS_KEY_AI_PROVIDER: str(self.ai_provider.currentData()),
            SETTINGS_KEY_AI_OPENAI_KEY: self.openai_key.text().strip(),
            SETTINGS_KEY_AI_OPENAI_MODEL: self.openai_model.currentText().strip(),
            SETTINGS_KEY_AI_GEMINI_KEY: self.gemini_key.text().strip(),
            SETTINGS_KEY_AI_GEMINI_KEY_LIST: self.gemini_key_list.text().strip(),
            SETTINGS_KEY_AI_GEMINI_KEY_MODE: self.gemini_key_mode.currentText().strip(),
            SETTINGS_KEY_AI_GEMINI_MODEL: self.gemini_model.currentText().strip(),
            SETTINGS_KEY_AI_9ROUTER_KEY: self.ai_9router_key.text().strip(),
            SETTINGS_KEY_AI_9ROUTER_MODEL: self.ai_9router_model.currentText().strip(),
            SETTINGS_KEY_AI_9ROUTER_BASE_URL: self.ai_9router_base_url.text().strip(),
            SETTINGS_KEY_AI_ROUTER_KEY: self.ai_router_key.text().strip(),
            SETTINGS_KEY_AI_ROUTER_MODEL: self.ai_router_model.currentText().strip(),
            SETTINGS_KEY_AI_ROUTER_BASE_URL: self.ai_router_base_url.text().strip(),
            SETTINGS_KEY_AI_OLLAMA_ENABLED: self.selected_provider()
            == AIProviderType.OLLAMA.value,
            SETTINGS_KEY_AI_OLLAMA_BASE_URL: self.ollama_base_url.text().strip(),
            SETTINGS_KEY_AI_OLLAMA_MODEL: self.ollama_model.currentText().strip(),
            SETTINGS_KEY_AI_TEMPERATURE: round(self.ai_temperature.value(), 2),
            SETTINGS_KEY_AUTO_GENERATE: self.auto_generate.isChecked(),
            SETTINGS_KEY_DEFAULT_DURATION: str(self.default_duration.currentData()),
            SETTINGS_KEY_IMAGE_SOURCE: str(self.image_source.currentData()),
        }

    async def _save_settings(self, values: dict[str, Any]) -> None:
        """Persist each editable setting.

        Args:
            values: Mapping of setting key to value to persist.
        """
        assert self._settings is not None

        # Render configs save
        try:
            store = AutoPublishSettingsStore(AppConfig.load())
            ap_dict = store.load().to_dict()
            if "video" not in ap_dict: ap_dict["video"] = {}
            if "schedule" not in ap_dict: ap_dict["schedule"] = {}
            
            codec_label = self.render_codec.currentText()
            ap_dict["video"]["codec"] = codec_label.split(" ")[0]
            ap_dict["schedule"]["concurrent_jobs"] = self.render_concurrent.value()
            
            store.save(AutoPublishSettings.from_dict(ap_dict))
        except Exception as e:
            logger.error(f"Failed to save AutoPublishSettings: {e}")


        for key, value in values.items():
            await self._settings.set(key, value)

    # --- Test connectivity ---------------------------------------------------

    def selected_provider(self) -> str:
        """Return the active provider key currently selected."""
        data = self.ai_provider.currentData()
        return str(data) if data is not None else DEFAULT_AI_PROVIDER

    def test_model(self) -> None:
        """Send a tiny prompt to the active provider to verify it responds.

        Builds a single-provider registry from the in-editor key/model (so the
        operator can test before saving) and pings it on a background worker.
        """
        provider = self.selected_provider()
        base_url = ""
        if provider == AIProviderType.GEMINI.value:
            api_key = self.gemini_key.text().strip()
            model = self.gemini_model.currentText().strip()
        elif provider == AIProviderType.AI_9ROUTER.value:
            api_key = self.ai_9router_key.text().strip()
            model = self.ai_9router_model.currentText().strip()
            base_url = self.ai_9router_base_url.text().strip()
        elif provider == AIProviderType.AI_ROUTER.value:
            api_key = self.ai_router_key.text().strip()
            model = self.ai_router_model.currentText().strip()
            base_url = self.ai_router_base_url.text().strip()
        elif provider == AIProviderType.OLLAMA.value:
            api_key = ""
            model = self.ollama_model.currentText().strip()
            base_url = self.ollama_base_url.text().strip()
        else:
            api_key = self.openai_key.text().strip()
            model = self.openai_model.currentText().strip()

        provider_type = AIProviderType(provider)
        if provider_type.needs_api_key and not api_key:
            logger.warning(
                "Settings: model test skipped provider=%s model=%s: missing API key.",
                provider,
                model,
            )
            self._set_test_result(tr("settings.test_no_key"), ok=False)
            return

        temperature = round(self.ai_temperature.value(), 2)
        timeout_seconds = _model_test_timeout_seconds(provider)
        logger.info(
            "Settings: testing AI model provider=%s model=%s base_url=%s timeout=%gs.",
            provider,
            model,
            base_url or "-",
            timeout_seconds,
        )
        self.test_button.setEnabled(False)
        self._set_test_result(tr("settings.test_running"), ok=None)
        worker = self._spawn(
            lambda: _ping(
                provider,
                api_key,
                model,
                temperature,
                base_url=base_url,
                timeout_seconds=timeout_seconds,
            )
        )
        worker.finished_ok.connect(self._on_test_ok)
        worker.error.connect(self._on_test_error)
        worker.finished.connect(lambda: self.test_button.setEnabled(True))
        worker.start()

    def _on_test_ok(self, reply: object) -> None:
        """Show a success result for the connectivity test."""
        logger.info("Settings: AI model test succeeded: %s", reply)
        self.test_button.setEnabled(True)
        msg = tr("settings.test_ok", reply=str(reply))
        self._set_test_result(msg, ok=True)
        self.status_message.emit(msg)

    def _on_test_error(self, message: str) -> None:
        """Show a failure result for the connectivity test."""
        logger.warning("Settings: AI model test failed: %s", message)
        self.test_button.setEnabled(True)
        msg = tr("settings.test_failed", error=message)
        self._set_test_result(msg, ok=False)
        self.status_message.emit(msg)

    def _set_test_result(self, text: str, *, ok: bool | None) -> None:
        """Render the test result with a semantic object name (Success/Error).

        Args:
            text: The message to show.
            ok: True for success, False for failure, None for in-progress.
        """
        self.test_result.setText(text)
        name = "Muted" if ok is None else ("Success" if ok else "Error")
        self.test_result.setObjectName(name)
        # Re-polish so the stylesheet picks up the new object name.
        self.test_result.style().unpolish(self.test_result)
        self.test_result.style().polish(self.test_result)

    # --- Voice preview ------------------------------------------------------

    def test_voice(self) -> None:
        """Generate and play a short preview for the selected TTS provider."""
        provider_code = self._voice_test_provider_code()
        if provider_code == "nghitts" and self._voice_service is None:
            self._set_voice_test_result(tr("settings.voice_test_no_service"), ok=False)
            return

        text = self.voice_test_text.text().strip()
        if not text:
            self._set_voice_test_result(tr("settings.voice_test_empty_text"), ok=False)
            return

        voice_id = str(self.voice_test_voice.currentData() or "").strip()
        if not voice_id:
            self._set_voice_test_result(tr("settings.voice_test_no_voice"), ok=False)
            return

        logger.info(
            "Settings: testing voice preview provider=%s voice=%s.",
            provider_code,
            voice_id,
        )
        self._voice_test_running = True
        self._update_voice_test_enabled()
        self._set_voice_test_result(tr("settings.voice_test_running"), ok=None)
        worker = self._spawn(
            lambda: self._run_voice_preview(
                text,
                voice_id,
                provider_code=provider_code,
            )
        )
        worker.finished_ok.connect(self._on_voice_test_ok)
        worker.error.connect(self._on_voice_test_error)
        worker.finished.connect(self._finish_voice_test)
        worker.start()

    async def _run_voice_preview(
        self,
        text: str,
        voice_id: str,
        *,
        provider_code: str = "nghitts",
    ) -> Path:
        """Ask the attached voice service to synthesize a temporary preview."""
        provider = (provider_code or "nghitts").strip()
        temp_dir = Path(tempfile.gettempdir()) / "newsflow_voice_preview"
        temp_dir.mkdir(parents=True, exist_ok=True)
        if provider == "nghitts":
            if self._voice_service is None:
                raise RuntimeError(tr("settings.voice_test_no_service"))
            preview = getattr(self._voice_service, "preview", None)
            if not callable(preview):
                raise RuntimeError(tr("settings.voice_test_no_service"))
            result = preview(text=text, voice_id=voice_id, temp_dir=temp_dir)
            if hasattr(result, "__await__"):
                result = await result
            return Path(result)

        ext = provider_output_extension(provider).lstrip(".") or "mp3"
        digest = hashlib.sha1(
            f"{provider}|{voice_id}|{text}".encode("utf-8")
        ).hexdigest()[:12]
        output_path = temp_dir / f"preview_{digest}.{ext}"
        started = time.perf_counter()
        logger.info(
            "Settings: voice preview synth start provider=%s voice=%s chars=%d output=%s",
            provider,
            voice_id,
            len(text),
            output_path,
        )
        tts_provider = make_single_provider(provider)
        result = tts_provider.synthesize(
            text,
            str(output_path),
            voice=voice_id,
            preview=True,
        )
        if hasattr(result, "__await__"):
            result = await result
        preview_path = Path(result)
        elapsed = time.perf_counter() - started
        size = preview_path.stat().st_size if preview_path.exists() else 0
        logger.info(
            "Settings: voice preview synth done provider=%s voice=%s elapsed=%.2fs size=%d output=%s",
            provider,
            voice_id,
            elapsed,
            size,
            preview_path,
        )
        return preview_path

    def _on_voice_test_ok(self, path: object) -> None:
        """Play the generated preview and show the result message."""
        preview_path = Path(path)
        try:
            played = self._play_voice_preview(preview_path)
        except Exception as exc:  # pragma: no cover - defensive multimedia fallback
            logger.warning("Settings: voice preview playback failed: %s", exc)
            msg = tr(
                "settings.voice_test_play_failed",
                path=str(preview_path),
                error=str(exc),
            )
            self._set_voice_test_result(msg, ok=False)
            self.status_message.emit(msg)
            return

        if played:
            msg = tr("settings.voice_test_ok")
        else:
            msg = tr("settings.voice_test_saved", path=str(preview_path))
        self._set_voice_test_result(msg, ok=True)
        self.status_message.emit(msg)

    def _on_voice_test_error(self, message: str) -> None:
        """Show a failed voice-preview result."""
        logger.warning("Settings: voice preview failed: %s", message)
        msg = tr("settings.voice_test_failed", error=message)
        self._set_voice_test_result(msg, ok=False)
        self.status_message.emit(msg)

    def _finish_voice_test(self) -> None:
        """Mark the voice preview worker as done and restore the button."""
        self._voice_test_running = False
        self._update_voice_test_enabled()

    def _play_voice_preview(self, path: Path) -> bool:
        """Play a local preview MP3 with Qt Multimedia, falling back to OS open."""
        local_path = Path(path)
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

            audio = QAudioOutput(self)
            player = QMediaPlayer(self)
            player.setAudioOutput(audio)
            audio.setVolume(1.0)
            player.setSource(QUrl.fromLocalFile(str(local_path)))
            self._voice_preview_audio = audio
            self._voice_preview_player = player
            player.play()
            return True
        except Exception as exc:  # pragma: no cover - depends on Qt multimedia
            logger.warning("Settings: Qt audio preview unavailable: %s", exc)

        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(local_path))))
        except Exception as exc:  # pragma: no cover - platform fallback
            logger.warning("Settings: OS audio preview open failed: %s", exc)
            return False

    def _set_voice_test_result(self, text: str, *, ok: bool | None) -> None:
        """Render the voice preview result with semantic styling."""
        self.voice_test_result.setText(text)
        name = "Muted" if ok is None else ("Success" if ok else "Error")
        self.voice_test_result.setObjectName(name)
        self.voice_test_result.style().unpolish(self.voice_test_result)
        self.voice_test_result.style().polish(self.voice_test_result)

    # --- Provider visibility -------------------------------------------------

    def _on_provider_changed(self, _index: int) -> None:
        """Update which provider's key/model rows are emphasized + clear test."""
        

        self._update_provider_visibility()

        # Render configs load
        try:
            store = AutoPublishSettingsStore(AppConfig.load())
            ap_dict = store.load().to_dict()
            codec_val = ap_dict.get("video", {}).get("codec", "libx264")
            for i in range(self.render_codec.count()):
                if self.render_codec.itemText(i).startswith(codec_val):
                    self.render_codec.setCurrentIndex(i)
                    break
            self.render_concurrent.setValue(int(ap_dict.get("schedule", {}).get("concurrent_jobs", 2)))
        except Exception as e:
            logger.error(f"Failed to load AutoPublishSettings: {e}")

        self._set_test_result("", ok=None)

    def _open_gemini_key_list_dialog(self) -> None:
        dialog = GeminiKeyListDialog(self.gemini_key_list.text(), self)
        if dialog.exec() == QDialog.Accepted:
            self.gemini_key_list.setText(dialog.get_keys())
            self._mark_dirty()

    def _update_provider_visibility(self) -> None:
        """Disable the inactive provider's editors to focus the active one.

        Both providers' values are still persisted; the inactive rows are merely
        dimmed so the operator focuses on the provider in use.
        """
        provider = self.selected_provider()
        openai_active = provider == AIProviderType.OPENAI.value
        gemini_active = provider == AIProviderType.GEMINI.value
        ai_9router_active = provider == AIProviderType.AI_9ROUTER.value
        ai_router_active = provider == AIProviderType.AI_ROUTER.value
        ollama_active = provider == AIProviderType.OLLAMA.value
        self.openai_key.setEnabled(openai_active)
        self.openai_model.setEnabled(openai_active)
        self.gemini_key.setEnabled(gemini_active)
        self.btn_gemini_key_list.setEnabled(gemini_active)
        self.gemini_key_mode.setEnabled(gemini_active)
        self.gemini_model.setEnabled(gemini_active)
        self.ai_9router_base_url.setEnabled(ai_9router_active)
        self.ai_9router_key.setEnabled(ai_9router_active)
        self.ai_9router_model.setEnabled(ai_9router_active)
        self.ai_router_base_url.setEnabled(ai_router_active)
        self.ai_router_key.setEnabled(ai_router_active)
        self.ai_router_model.setEnabled(ai_router_active)
        self.ollama_base_url.setEnabled(ollama_active)
        self.ollama_model.setEnabled(ollama_active)

    # --- Theme / language ----------------------------------------------------

    def _on_theme_toggled(self, checked: bool) -> None:
        """Apply the dark/light theme when the checkbox toggles.

        Args:
            checked: Whether dark theme is selected.
        """
        if self._theme is None:
            return
        target = THEME_DARK if checked else THEME_LIGHT
        if self._theme.current_theme != target:
            self._theme.apply(target)
            self.status_message.emit(tr("settings.theme_set", theme=target))

    def _sync_language_combo(self) -> None:
        """Select the combo entry matching the active language without firing."""
        from app_newsflow_legacy.core.i18n import current_language

        code = self._i18n.current_language if self._i18n else current_language()
        index = self.language_combo.findData(code)
        if index >= 0:
            self.language_combo.blockSignals(True)
            self.language_combo.setCurrentIndex(index)
            self.language_combo.blockSignals(False)

    def _on_language_selected(self, _index: int) -> None:
        """Apply the chosen language through the i18n controller."""
        if self._i18n is None:
            return
        code = self.language_combo.currentData()
        if isinstance(code, str) and code != self._i18n.current_language:
            self._i18n.apply(code)

    # --- i18n ----------------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update all settings labels/buttons in the active language."""
        self._heading.setText(tr("settings.title"))
        self._subtitle.setText(tr("settings.subtitle"))
        self._lbl_general.setText(tr("settings.section_general"))
        self._lbl_pipeline.setText(tr("settings.section_pipeline"))
        self._lbl_appearance.setText(tr("settings.section_appearance"))
        self._lbl_language.setText(tr("settings.language"))
        self._lbl_viral.setText(tr("settings.viral_threshold"))
        self._lbl_quality.setText(tr("settings.quality_threshold"))
        self._lbl_crawl.setText(tr("settings.crawl_interval"))
        self._lbl_theme.setText(tr("settings.theme"))
        self.crawl_interval.setSuffix(tr("settings.suffix_min"))
        self.dark_theme.setText(tr("settings.use_dark_theme"))
        self._lbl_ai_group.setText(tr("settings.ai_models"))
        self._lbl_ai_provider.setText(tr("settings.ai_provider"))
        self._lbl_openai_key.setText(tr("settings.openai_key"))
        self._lbl_openai_model.setText(tr("settings.openai_model"))
        self._lbl_gemini_key.setText(tr("settings.gemini_key"))
        self._lbl_gemini_model.setText(tr("settings.gemini_model"))
        self._lbl_ai_9router_base_url.setText(tr("settings.ai_9router_base_url"))
        self._lbl_ai_9router_key.setText(tr("settings.ai_9router_key"))
        self._lbl_ai_9router_model.setText(tr("settings.ai_9router_model"))
        self._lbl_ai_router_base_url.setText(tr("settings.ai_router_base_url"))
        self._lbl_ai_router_key.setText(tr("settings.ai_router_key"))
        self._lbl_ai_router_model.setText(tr("settings.ai_router_model"))
        self._lbl_ollama_base_url.setText(tr("settings.ollama_base_url"))
        self._lbl_ollama_model.setText(tr("settings.ollama_model"))
        self._lbl_ai_temperature.setText(tr("settings.ai_temperature"))
        self._lbl_test.setText(tr("settings.test_label"))
        self.test_button.setText(tr("settings.test_model"))
        self.openai_key.setPlaceholderText(tr("settings.api_key_placeholder"))
        self.gemini_key.setPlaceholderText(tr("settings.api_key_placeholder"))
        self.ai_9router_key.setPlaceholderText(tr("settings.api_key_placeholder"))
        self.ai_router_key.setPlaceholderText(tr("settings.api_key_placeholder"))
        self._lbl_voice_test_group.setText(tr("settings.voice_test_title"))
        self._lbl_voice_test_provider.setText(tr("settings.voice_test_provider"))
        self._lbl_voice_test_voice.setText(tr("settings.voice_test_voice"))
        self._lbl_voice_test_text.setText(tr("settings.voice_test_text"))
        self._lbl_voice_test_action.setText(tr("settings.voice_test_action"))
        self.voice_test_button.setText(tr("settings.voice_test_button"))
        self.voice_test_text.setPlaceholderText(tr("settings.voice_test_placeholder"))
        sample_text = tr("settings.voice_test_default_text")
        if self.voice_test_text.text() == self._voice_test_sample_text:
            self.voice_test_text.setText(sample_text)
        self._voice_test_sample_text = sample_text
        self._lbl_content_group.setText(tr("settings.auto_content"))
        self._lbl_auto_generate.setText(tr("settings.auto_generate_label"))
        self.auto_generate.setText(tr("settings.auto_generate"))
        self._lbl_default_duration.setText(tr("settings.default_duration"))
        self._lbl_image_source.setText(tr("settings.image_source"))
        self._retranslate_choice_combos()
        self.save_button.setText(tr("settings.save"))
        self.reload_button.setText(tr("settings.reload"))
        self._sync_language_combo()

    def _retranslate_choice_combos(self) -> None:
        """Re-translate the duration/image-source combo item labels in place."""
        for i in range(self.default_duration.count()):
            value = str(self.default_duration.itemData(i))
            key = _DURATION_LABEL_KEYS.get(value)
            if key is not None:
                self.default_duration.setItemText(i, tr(key))
        for i in range(self.image_source.count()):
            value = str(self.image_source.itemData(i))
            key = _IMAGE_SOURCE_LABEL_KEYS.get(value)
            if key is not None:
                self.image_source.setItemText(i, tr(key))

    # --- Worker plumbing -----------------------------------------------------

    def _emit_error(self, message: str) -> None:
        """Surface an error via the status signal.

        Args:
            message: The error description.
        """
        self.status_message.emit(tr("common.error", message=message))

    def _spawn(self, coro_factory: Any) -> Any:
        """Create and track a CallableWorker for an ad-hoc coroutine.

        Args:
            coro_factory: Zero-arg callable returning a coroutine.

        Returns:
            The tracked worker (not yet started).
        """
        from app_newsflow_legacy.workers.base_worker import CallableWorker

        worker = CallableWorker(coro_factory)
        self._track(worker)
        return worker

    def _track(self, worker: Any) -> None:
        """Keep a reference to a worker and drop it when finished.

        Args:
            worker: The QThread worker to track.
        """
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)

        worker.finished.connect(_cleanup)


def _toggle_echo(field: QLineEdit) -> None:
    """Toggle a line edit between masked and plain-text echo modes.

    Args:
        field: The password line edit to toggle.
    """
    if field.echoMode() == QLineEdit.EchoMode.Password:
        field.setEchoMode(QLineEdit.EchoMode.Normal)
    else:
        field.setEchoMode(QLineEdit.EchoMode.Password)


def _eye_icon() -> Any:
    """Return a themed 'eye' icon for the show/hide key toggle."""
    from app_newsflow_legacy.ui.theme.controller import current_palette
    from app_newsflow_legacy.ui.theme.icons import make_icon

    palette = current_palette()
    return make_icon("search", palette.text_muted, px=16)


async def _ping(
    provider: str,
    api_key: str,
    model: str,
    temperature: float,
    *,
    base_url: str = "",
    timeout_seconds: float = _MODEL_TEST_TIMEOUT_SECONDS,
) -> str:
    """Build a single-provider registry from in-editor values and ping it.

    Args:
        provider: Provider key (``"openai"``, ``"gemini"``, ``"ai_9router"``,
            ``"ai_router"``, or ``"ollama"``).
        api_key: The API key to test.
        model: The model name to test.
        temperature: Sampling temperature.
        base_url: Base URL for OpenAI-compatible providers (AI Router).

    Returns:
        The model's reply string on success.

    Raises:
        AIProviderError: If the provider is unconfigured or the request fails.
    """
    from app_newsflow_legacy.core.exceptions import AIProviderError
    from app_newsflow_legacy.services.providers.ai_provider import (
        AI9RouterResponsesProvider,
        GeminiProvider,
        OpenAICompatibleProvider,
        OpenAIProvider,
        ping_provider,
    )

    if provider == AIProviderType.GEMINI.value:
        impl: Any = GeminiProvider(api_key, model=model, temperature=temperature)
    elif provider == AIProviderType.AI_9ROUTER.value:
        impl = AI9RouterResponsesProvider(
            base_url=base_url or DEFAULT_AI_9ROUTER_BASE_URL,
            api_key=api_key,
            model=model or DEFAULT_AI_9ROUTER_MODEL,
            temperature=temperature,
            request_timeout=timeout_seconds,
        )
    elif provider == AIProviderType.AI_ROUTER.value:
        impl = OpenAICompatibleProvider(
            base_url=base_url or DEFAULT_AI_ROUTER_BASE_URL,
            api_key=api_key or None,
            model=model or DEFAULT_AI_ROUTER_MODEL,
            name="ai_router",
            temperature=temperature,
            request_timeout=timeout_seconds,
        )
    elif provider == AIProviderType.OLLAMA.value:
        impl = OpenAICompatibleProvider(
            base_url=base_url or _DEFAULT_OLLAMA_BASE_URL,
            api_key=None,
            model=model or _DEFAULT_OLLAMA_MODEL,
            name="ollama",
            temperature=temperature,
            request_timeout=timeout_seconds,
        )
    else:
        impl = OpenAIProvider(
            api_key,
            model=model,
            temperature=temperature,
            request_timeout=timeout_seconds,
        )
    try:
        return await asyncio.wait_for(ping_provider(impl), timeout=timeout_seconds)
    except TimeoutError as exc:
        logger.warning(
            "Settings: AI model test timed out provider=%s model=%s base_url=%s timeout=%gs.",
            provider,
            model,
            base_url or "-",
            timeout_seconds,
        )
        raise AIProviderError(
            f"Model test timed out after {timeout_seconds:g}s."
        ) from exc


__all__ = [
    "KEY_CRAWL_INTERVAL",
    "KEY_QUALITY_THRESHOLD",
    "KEY_VIRAL_THRESHOLD",
    "SettingsPage",
]
