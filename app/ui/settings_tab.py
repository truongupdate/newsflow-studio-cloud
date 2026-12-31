from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import requests
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit

from app.core.ai_video_provider import AiVideoProviderRegistry
from app.core.config import CHECK_ERROR, CHECK_OK, CHECK_WARN, AppConfig
from app.core.renderer import Renderer, RenderPreset
from app.core.subtitle import SubtitleDocument, SubtitleLine, SubtitleProcessor
from app.core.translation_system import resolve_translation_engine, system_translation_label
from app.core.translator import TranslationEngineManager
from app.providers.ai_base import AiRequest
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.ninerouter_ai_provider import (
    NINEROUTER_AI_BASE_URL,
    NINEROUTER_AI_MODEL,
    NineRouterAiProvider,
)
from app.providers.nllb_ct2_translation import NllbCt2TranslationProvider
from app.providers.openai_compatible_translation import (
    NINEROUTER_AUTO_MODEL,
    NINEROUTER_DEFAULT_BASE_URL,
    NINEROUTER_LOCAL_DEFAULT_BASE_URL,
    NINEROUTER_LOCAL_DEFAULT_MODEL,
    WIRE_RESPONSES,
    OpenAICompatibleTranslationProvider,
)
from app.providers.video_provider_base import VideoGenerationRequest
from app.ui.base_tab import BaseTab
from app.ui.translation_engines import populate_translation_engine_combo, set_translation_engine_combo
from modules.nghitts_adapter import NghiTtsAdapter, NghiTtsError


class SettingsTab(BaseTab):
    settings_saved = Signal()

    def __init__(self, config: AppConfig):
        super().__init__("Settings", "Cau hinh FFmpeg, API provider, TTS, video provider va test moi truong.")
        self.config = config
        _frame, layout = self.panel("Kiểm tra hệ thống")
        _config_frame, config_layout = self.config_panel("Đường dẫn / API", "Cấu hình")
        form = QFormLayout()
        self.ffmpeg = QLineEdit(config.ffmpeg_path)
        self.ffprobe = QLineEdit(config.ffprobe_path)
        self.ytdlp = QLineEdit(config.ytdlp_path)
        self.tesseract = QLineEdit(config.tesseract_path)
        self.tesseract.setPlaceholderText("tesseract (đường dẫn tesseract.exe cho OCR)")
        self.output = QLineEdit(config.output_dir)
        self.temp = QLineEdit(config.temp_dir)
        self.gemini = QLineEdit(config.secrets.gemini_api_key)
        self.gemini.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai = QLineEdit(config.secrets.openai_api_key)
        self.openai.setEchoMode(QLineEdit.EchoMode.Password)
        self.custom_translation_key = QLineEdit(config.secrets.custom_translation_api_key)
        self.custom_translation_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.groq_key = QLineEdit(config.secrets.groq_api_key or os.getenv("GROQ_API_KEY", ""))
        self.groq_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai_compatible_key = QLineEdit(
            config.secrets.openai_compatible_api_key
            or os.getenv("NINEROUTER_API_KEY", "")
            or os.getenv("KROUTER_API_KEY", "")
            or os.getenv("AI_TRANSLATION_API_KEY", "")
        )
        self.openai_compatible_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai_compatible_base_url = QLineEdit(
            os.getenv("AI_TRANSLATION_BASE_URL", "") or config.openai_compatible_base_url
        )
        self.openai_compatible_model = QLineEdit(
            os.getenv("AI_TRANSLATION_MODEL", "") or config.openai_compatible_model
        )
        self.ninerouter_base_url = QLineEdit(
            os.getenv("NINEROUTER_BASE_URL", "") or config.ninerouter_base_url
        )
        self.ninerouter_base_url.setPlaceholderText(NINEROUTER_AI_BASE_URL)
        self.ninerouter_model = QLineEdit(
            os.getenv("NINEROUTER_MODEL", "") or config.ninerouter_model
        )
        self.ninerouter_model.setPlaceholderText(NINEROUTER_AI_MODEL)
        self.ninerouter_local_base_url = QLineEdit(
            os.getenv("NINEROUTER_LOCAL_BASE_URL", "") or config.ninerouter_local_base_url
        )
        self.ninerouter_local_base_url.setPlaceholderText("http://localhost:20128/v1")
        self.ninerouter_local_model = QLineEdit(
            os.getenv("NINEROUTER_LOCAL_MODEL", "") or config.ninerouter_local_model
        )
        self.ninerouter_local_model.setPlaceholderText("cx/gpt-5.5")
        self.groq_translation_mode = QComboBox()
        self.groq_translation_mode.addItems(["auto", "balanced", "fast", "quality"])
        self.groq_translation_mode.setCurrentText(config.groq_translation_mode or "auto")
        self.groq_translation_batch_size = QLineEdit(str(config.groq_translation_batch_size))
        self.groq_translation_batch_overlap = QLineEdit(str(config.groq_translation_batch_overlap))
        self.groq_translation_min_batch_size = QLineEdit(str(config.groq_translation_min_batch_size))
        self.groq_translation_max_retry_per_batch = QLineEdit(str(config.groq_translation_max_retry_per_batch))
        self.groq_translation_max_concurrency = QLineEdit(str(config.groq_translation_max_concurrency))
        self.groq_translation_use_context = QCheckBox("Dich theo ngu canh toan bo video")
        self.groq_translation_use_context.setChecked(config.groq_translation_use_context)
        self.groq_translation_auto_repair = QCheckBox("Tu sua batch sai format SRT")
        self.groq_translation_auto_repair.setChecked(config.groq_translation_auto_repair)
        self.groq_translation_auto_model_fallback = QCheckBox("Tu doi model khi loi")
        self.groq_translation_auto_model_fallback.setChecked(config.groq_translation_auto_model_fallback)
        self.groq_translation_use_cache = QCheckBox("Dung cache ban dich Groq")
        self.groq_translation_use_cache.setChecked(config.groq_translation_use_cache)
        self.ai_provider = QComboBox()
        self.ai_provider.addItems(["local", "ai_9router", "gemini", "openai", "custom"])
        self.ai_provider.setCurrentText(config.ai_provider)
        self.custom_ai_endpoint = QLineEdit(config.custom_ai_endpoint)
        self.custom_ai_endpoint.setPlaceholderText("https://api.example.com/v1")
        self.custom_ai_key = QLineEdit(config.secrets.custom_ai_api_key)
        self.custom_ai_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.translation_use_system_ai = QCheckBox("Dung AI provider/model trong Settings cho dich")
        self.translation_use_system_ai.setChecked(bool(config.translation_use_system_ai))
        self.translation_use_system_ai.setToolTip(
            "Bat: tab Dich va workflow tu dong dung AI provider/model trong Settings. "
            "Tat: cho phep chon engine dich rieng ben duoi."
        )
        self.translation_system_hint = QLabel(system_translation_label(config))
        self.translation_system_hint.setWordWrap(True)
        self.translation_default_engine = QComboBox()
        populate_translation_engine_combo(self.translation_default_engine, config.translation_default_engine)
        self.nllb_model_path = QLineEdit(config.nllb_ct2_model_path)
        self.nllb_source_repo = QLineEdit(config.nllb_ct2_source_repo)
        self.translation_device = QComboBox()
        self.translation_device.addItems(["auto", "cpu", "cuda"])
        self.translation_device.setCurrentText(config.translation_device)
        self.translation_quantization = QComboBox()
        self.translation_quantization.addItems(["int8", "float16", "float32"])
        self.translation_quantization.setCurrentText(config.translation_quantization)
        self.argos_package_manager = QComboBox()
        self.argos_package_manager.addItems(["installed", "manual"])
        self.argos_package_manager.setCurrentText(config.argos_package_manager)
        self.libretranslate_url = QLineEdit(config.libretranslate_url)
        self.custom_translation_endpoint = QLineEdit(config.custom_translation_endpoint)
        self.translation_chunk_size = QLineEdit(str(config.translation_chunk_size))
        self.enable_translation_cache = QCheckBox("Enable translation cache")
        self.enable_translation_cache.setChecked(config.enable_translation_cache)
        self.enable_vietnamese_smoothing = QCheckBox("Enable Vietnamese smoothing")
        self.enable_vietnamese_smoothing.setChecked(config.enable_vietnamese_smoothing)
        self.tts_provider = QComboBox()
        self.tts_provider.addItems(["omnivoice", "melo", "piper", "nghitts", "edge", "fpt", "elevenlabs", "system", "custom"])
        self.tts_provider.setCurrentText(config.tts_provider)
        self.piper_path = QLineEdit(config.piper_path)
        self.piper_model_path = QLineEdit(config.piper_model_path)
        self.nghitts_enabled = QCheckBox("Bat NGHI-TTS offline")
        self.nghitts_enabled.setChecked(config.nghitts_enabled)
        self.nghitts_mode = QComboBox()
        self.nghitts_mode.addItems(["local", "service", "webview"])
        self.nghitts_mode.setCurrentText(config.nghitts_mode)
        self.nghitts_url = QLineEdit(config.nghitts_url)
        self.nghitts_model_dir = QLineEdit(config.nghitts_model_dir)
        self.nghitts_fallback_edge_tts = QCheckBox("Fallback Edge-TTS neu NGHI-TTS loi")
        self.nghitts_fallback_edge_tts.setChecked(config.nghitts_fallback_edge_tts)
        self.video_provider = QComboBox()
        self.video_provider.addItems(["manual", "grok-style", "veo-style", "custom"])
        self.video_provider.setCurrentText(config.video_provider)
        self.custom_video_endpoint = QLineEdit(config.custom_video_endpoint)
        self.custom_video_endpoint.setPlaceholderText("https://api.example.com/v1")
        self.custom_video_model = QLineEdit(config.custom_video_model)
        self.custom_video_key = QLineEdit(config.secrets.custom_video_api_key)
        self.custom_video_key.setEchoMode(QLineEdit.EchoMode.Password)
        for label, widget in [
            ("FFmpeg path", self.ffmpeg),
            ("FFprobe path", self.ffprobe),
            ("yt-dlp path", self.ytdlp),
            ("Tesseract path (OCR)", self.tesseract),
            ("Output folder", self.output),
            ("Temp folder", self.temp),
            ("Gemini API key", self.gemini),
            ("OpenAI API key", self.openai),
            ("Custom translation API key", self.custom_translation_key),
            ("Groq API key", self.groq_key),
            ("KRouter/NineRouter API key", self.openai_compatible_key),
            ("Translation API base URL", self.openai_compatible_base_url),
            ("Translation API model", self.openai_compatible_model),
            ("AI 9Router Online base URL", self.ninerouter_base_url),
            ("AI 9Router Online model", self.ninerouter_model),
            ("9Router Local base URL", self.ninerouter_local_base_url),
            ("9Router Local model", self.ninerouter_local_model),
            ("Groq translation mode", self.groq_translation_mode),
            ("Groq batch size", self.groq_translation_batch_size),
            ("Groq batch overlap", self.groq_translation_batch_overlap),
            ("Groq min batch size", self.groq_translation_min_batch_size),
            ("Groq max retry/batch", self.groq_translation_max_retry_per_batch),
            ("Groq max concurrency", self.groq_translation_max_concurrency),
            ("Groq context translation", self.groq_translation_use_context),
            ("Groq auto repair", self.groq_translation_auto_repair),
            ("Groq auto model fallback", self.groq_translation_auto_model_fallback),
            ("Groq cache", self.groq_translation_use_cache),
            ("AI provider", self.ai_provider),
            ("Custom AI endpoint", self.custom_ai_endpoint),
            ("Custom AI API key", self.custom_ai_key),
            ("Translation uses Settings AI", self.translation_use_system_ai),
            ("Active Settings AI", self.translation_system_hint),
            ("Translation default engine", self.translation_default_engine),
            ("NLLB model path", self.nllb_model_path),
            ("NLLB source repo", self.nllb_source_repo),
            ("Translation device", self.translation_device),
            ("Translation quantization", self.translation_quantization),
            ("Argos package manager", self.argos_package_manager),
            ("LibreTranslate URL", self.libretranslate_url),
            ("Custom translation endpoint", self.custom_translation_endpoint),
            ("Translation chunk size", self.translation_chunk_size),
            ("Translation cache", self.enable_translation_cache),
            ("Vietnamese smoothing", self.enable_vietnamese_smoothing),
            ("TTS provider", self.tts_provider),
            ("Piper binary", self.piper_path),
            ("Piper model", self.piper_model_path),
            ("Bat NGHI-TTS offline", self.nghitts_enabled),
            ("NGHI-TTS mode", self.nghitts_mode),
            ("NGHI-TTS URL", self.nghitts_url),
            ("NGHI-TTS model dir", self.nghitts_model_dir),
            ("Fallback Edge-TTS neu NGHI loi", self.nghitts_fallback_edge_tts),
            ("Video provider", self.video_provider),
            ("Video API endpoint", self.custom_video_endpoint),
            ("Video API model", self.custom_video_model),
            ("Video API key", self.custom_video_key),
        ]:
            form.addRow(label, widget)
        config_layout.addLayout(form)

        row, buttons = self.button_row(
            [
                ("save", "Luu cau hinh"),
                ("validate", "Kiểm tra cấu hình"),
                ("ffmpeg", "Test FFmpeg"),
                ("ytdlp", "Test yt-dlp"),
                ("ai", "Test AI API"),
                ("groq", "Test Groq API key"),
                ("ninerouter", "Test NineRouter"),
                ("ninerouter_local", "Test 9Router Local"),
                ("download_nllb", "Download NLLB model"),
                ("translation", "Test dich"),
                ("tts", "Test TTS"),
                ("render", "Test render 5 giay"),
                ("srt", "Test tao SRT"),
                ("video", "Test provider video"),
                ("nghitts_check", "Kiem tra NGHI-TTS"),
                ("nghitts_start", "Khoi dong NGHI-TTS"),
                ("nghitts_models", "Tai danh sach model"),
                ("nghitts_preview", "Tao thu giong"),
            ]
        )
        self.test_buttons = buttons
        layout.addLayout(row)
        buttons["save"].clicked.connect(self.save)
        buttons["validate"].clicked.connect(self.validate_config)
        buttons["ffmpeg"].clicked.connect(self.test_ffmpeg)
        buttons["ytdlp"].clicked.connect(self.test_ytdlp)
        buttons["ai"].clicked.connect(self.test_ai_api)
        buttons["groq"].clicked.connect(self.test_groq_api_key)
        buttons["ninerouter"].clicked.connect(self.test_ninerouter_translation_api)
        buttons["ninerouter_local"].clicked.connect(self.test_ninerouter_local_translation_api)
        buttons["download_nllb"].clicked.connect(self.download_nllb_model)
        buttons["translation"].clicked.connect(self.test_translation_engine)
        buttons["tts"].clicked.connect(self.test_tts)
        buttons["render"].clicked.connect(self.test_render)
        buttons["srt"].clicked.connect(self.test_srt)
        buttons["video"].clicked.connect(self.test_video_provider)
        buttons["nghitts_check"].clicked.connect(self.test_nghitts_connection)
        buttons["nghitts_start"].clicked.connect(self.start_nghitts_server)
        buttons["nghitts_models"].clicked.connect(self.list_nghitts_models)
        buttons["nghitts_preview"].clicked.connect(self.test_nghitts_preview)
        self.translation_use_system_ai.toggled.connect(self._sync_translation_system_ai_ui)
        self.ai_provider.currentIndexChanged.connect(self._sync_translation_system_ai_ui)
        self.custom_ai_endpoint.textChanged.connect(self._sync_translation_system_ai_ui)
        self.ninerouter_model.textChanged.connect(self._sync_translation_system_ai_ui)
        self.ninerouter_base_url.textChanged.connect(self._sync_translation_system_ai_ui)
        self.ninerouter_local_model.textChanged.connect(self._sync_translation_system_ai_ui)
        self.ninerouter_local_base_url.textChanged.connect(self._sync_translation_system_ai_ui)

        self.test_output = QPlainTextEdit()
        self.test_output.setReadOnly(True)
        self.test_output.setPlaceholderText("Ket qua test se hien thi o day")
        layout.addWidget(self.test_output)
        self._sync_translation_system_ai_ui()
        self.update_config_summary()

    def save(self) -> None:
        self._sync_form_to_config()
        self.config.save()
        # Cảnh báo (không chặn) nếu đường dẫn binary/thư mục chưa hợp lệ để người
        # dùng biết cần sửa, nhưng vẫn cho lưu cấu hình.
        warnings = self._path_warnings()
        if warnings:
            detail = "Đã lưu cấu hình local.\nCảnh báo:\n" + "\n".join(f"- {item}" for item in warnings)
            self._report_warning("Luu cau hinh", detail)
        else:
            self._report_ok("Luu cau hinh", "Da luu cau hinh local.")
        self.settings_saved.emit()
        self.update_config_summary()

    def _sync_translation_system_ai_ui(self, *_args) -> None:
        use_system = self.translation_use_system_ai.isChecked()
        self.translation_default_engine.setEnabled(not use_system)
        label = self._current_system_translation_label()
        self.translation_system_hint.setText(label)
        tooltip = (
            f"Dang dung {label}. Tat tuy chon 'Dung AI provider/model trong Settings cho dich' "
            "neu muon chon engine dich rieng."
            if use_system
            else "Dang cho phep chon engine dich rieng cho phan dich."
        )
        self.translation_default_engine.setToolTip(tooltip)
        self.translation_system_hint.setToolTip(tooltip)
        self.update_config_summary()

    def _current_system_translation_label(self) -> str:
        provider = self.ai_provider.currentText().strip().lower() or "local"
        if provider == "gemini":
            return "Settings AI: Gemini"
        if provider == "openai":
            return "Settings AI: OpenAI"
        if provider == "custom":
            endpoint = self.custom_ai_endpoint.text().strip() or "custom endpoint"
            return f"Settings AI: Custom ({endpoint})"
        if provider == "ai_9router":
            model = self.ninerouter_model.text().strip() or NINEROUTER_AI_MODEL
            return f"Settings AI: AI 9router Online ({model})"
        if provider == "local":
            model = self.ninerouter_local_model.text().strip() or "local model"
            return f"Settings AI: 9Router Local ({model})"
        return f"Settings AI: {provider}"

    def _path_warnings(self) -> list[str]:
        """Cảnh báo các path không tồn tại sau khi sync form -> config.

        Không in API key; chỉ kiểm tra đường dẫn binary và thư mục.
        """
        warnings: list[str] = []
        for label, binary in (("FFmpeg", self.config.ffmpeg_path), ("FFprobe", self.config.ffprobe_path)):
            if not self._binary_exists(binary):
                warnings.append(f"{label}: không tìm thấy '{binary}' trên hệ thống/PATH.")
        for label, raw in (("Output folder", self.config.output_dir), ("Temp folder", self.config.temp_dir)):
            value = (raw or "").strip()
            if value and not Path(value).exists():
                warnings.append(f"{label}: '{value}' chưa tồn tại (sẽ tạo khi cần).")
        return warnings

    def validate_config(self) -> None:
        """Hiển thị kết quả validate từng mục: OK / Cảnh báo / Lỗi.

        API key luôn hiển thị dạng đã che (ApiSecrets.masked); không bao giờ in
        giá trị key đầy đủ ra UI hoặc log.
        """
        self._sync_form_to_config()
        check_ocr = self._ocr_validation_enabled()
        checks = self.config.validate(check_ocr=check_ocr)
        icons = {CHECK_OK: "✅ OK", CHECK_WARN: "⚠️ Cảnh báo", CHECK_ERROR: "❌ Lỗi"}
        lines = [f"{icons.get(check.status, check.status)} | {check.name}: {check.detail}" for check in checks]
        masked = self.config.secrets.masked()
        present = [name for name, value in masked.items() if value]
        lines.append("")
        lines.append("API key đã nhập (đã che): " + (", ".join(present) if present else "không có"))

        errors = sum(1 for check in checks if check.status == CHECK_ERROR)
        warns = sum(1 for check in checks if check.status == CHECK_WARN)
        summary = f"{len(checks)} mục — {errors} lỗi, {warns} cảnh báo"
        detail = summary + "\n" + "\n".join(lines)
        if errors:
            self._report_warning("Kiểm tra cấu hình", detail)
        else:
            self._report_ok("Kiểm tra cấu hình", detail)

    def _ocr_validation_enabled(self) -> bool:
        """Có nên kiểm tra tesseract không. Bật khi tesseract_path khác mặc định
        hoặc binary đã tồn tại trên máy (người dùng có ý định dùng OCR)."""
        path = (getattr(self.config, "tesseract_path", "") or "").strip()
        if not path:
            return False
        return path != "tesseract" or self._binary_exists(path)

    def update_config_summary(self) -> None:
        translation_summary = (
            self._current_system_translation_label()
            if self.translation_use_system_ai.isChecked()
            else f"Dich {self.translation_default_engine.currentText()}"
        )
        self.set_config_summary(
            [
                f"AI {self.ai_provider.currentText()}",
                translation_summary,
                f"TTS {self.tts_provider.currentText()}",
                f"NGHI-TTS {'on' if self.nghitts_enabled.isChecked() else 'off'}",
                f"Video {self.video_provider.currentText()}",
                self.output.text().strip() or "Output mặc định",
            ]
        )

    def test_ffmpeg(self) -> None:
        self._sync_form_to_config()
        try:
            ffmpeg = self._run_version(self.config.ffmpeg_path)
            ffprobe = self._run_version(self.config.ffprobe_path)
            self._report_ok("FFmpeg", f"{ffmpeg}\n{ffprobe}")
        except Exception as exc:
            self._report_error("FFmpeg", exc, "Kiem tra FFmpeg path va FFprobe path trong Settings.")

    def test_ytdlp(self) -> None:
        self._sync_form_to_config()
        try:
            if not self._binary_exists(self.config.ytdlp_path):
                raise FileNotFoundError(f"Khong tim thay yt-dlp: {self.config.ytdlp_path}")
            result = subprocess.run(
                [self.config.ytdlp_path, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or result.stdout.strip())
            self._report_ok("yt-dlp", f"Version: {result.stdout.strip()}")
        except Exception as exc:
            self._report_error("yt-dlp", exc, "Cai yt-dlp hoac cau hinh duong dan yt-dlp.exe.")

    def test_ai_api(self) -> None:
        self._sync_form_to_config()
        provider = self.config.ai_provider
        try:
            if provider == "local":
                self._report_ok("AI API", "Provider local/mock hoat dong. Khong can API key.")
                return
            if provider == "gemini":
                key = self.config.secrets.gemini_api_key
                if not key:
                    raise ValueError("Chua nhap Gemini API key.")
                gemini = GeminiProvider(key)
                response = gemini.generate(AiRequest(prompt="Reply with OK only.", max_tokens=32))
                model = (response.usage or {}).get("model", "")
                self._report_ok("Gemini API", f"Model: {model or 'auto'}\nResponse: {response.text or 'OK'}")
                return
            if provider == "openai":
                key = self.config.secrets.openai_api_key
                if not key:
                    raise ValueError("Chua nhap OpenAI API key.")
                response = requests.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=30,
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"OpenAI HTTP {response.status_code}: {response.text[:500]}")
                count = len(response.json().get("data") or [])
                self._report_ok("OpenAI API", f"Ket noi thanh cong. Model count: {count}")
                return
            if provider == "ai_9router":
                key = self.config.secrets.openai_compatible_api_key
                if not key:
                    raise ValueError("Chua nhap KRouter/NineRouter API key.")
                ninerouter = NineRouterAiProvider(
                    key,
                    base_url=self.config.ninerouter_base_url,
                    model=self.config.ninerouter_model,
                )
                response = ninerouter.generate(AiRequest(prompt="Reply with OK only.", max_tokens=32))
                self._report_ok(
                    "AI 9router API",
                    (
                        f"Base URL: {self.config.ninerouter_base_url}\n"
                        f"Model: {self.config.ninerouter_model}\n"
                        f"Response: {response.text or 'OK'}"
                    ),
                )
                return
            if provider == "custom":
                endpoint = self.config.custom_ai_endpoint
                if not endpoint:
                    raise ValueError("Chua nhap Custom AI endpoint.")
                custom = CustomAiProvider(endpoint, self.config.secrets.custom_ai_api_key)
                response = custom.generate(AiRequest(prompt="Reply with OK only.", max_tokens=32))
                self._report_ok("Custom AI API", f"Endpoint: {endpoint}\nResponse: {response.text or 'OK'}")
                return
            raise ValueError(f"Provider khong ho tro: {provider}")
        except Exception as exc:
            self._report_error("AI API", exc, "Kiem tra provider, API key, quota va ket noi mang.")

    def test_openai_compatible_translation_api(self) -> None:
        self._sync_form_to_config()
        try:
            api_key = self._translation_api_key()
            provider = OpenAICompatibleTranslationProvider(
                api_key,
                self.config.openai_compatible_base_url,
                self.config.openai_compatible_model,
                enable_cache=False,
                smooth_vietnamese=True,
            )
            status = provider.check_connection()
            result = provider.translate_texts(["This movie scene is very emotional and dramatic."], "en", "vi")
            found_text = "co trong /models" if status.get("model_found") else "khong thay trong /models"
            self._report_ok(
                "Groq/KRouter Translation API",
                (
                    f"Base URL: {status.get('base_url')}\n"
                    f"Model: {status.get('model')} ({found_text})\n"
                    f"Model count: {status.get('model_count')}\n"
                    f"Ket qua: {result[0] if result else ''}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "Groq/KRouter Translation API",
                exc,
                "Kiem tra API key, base URL, model va quota. Voi Groq dung base URL https://api.groq.com/openai/v1 va model qwen/qwen3-32b.",
            )

    def test_ninerouter_translation_api(self) -> None:
        self._sync_form_to_config()
        try:
            api_key = self.openai_compatible_key.text().strip() or os.getenv("NINEROUTER_API_KEY", "").strip()
            if not api_key:
                raise ValueError("Chua nhap NineRouter API key hoac bien NINEROUTER_API_KEY.")
            provider = OpenAICompatibleTranslationProvider(
                api_key,
                NINEROUTER_DEFAULT_BASE_URL,
                NINEROUTER_AUTO_MODEL,
                enable_cache=False,
                smooth_vietnamese=True,
                wire_api=WIRE_RESPONSES,
            )
            status = provider.check_connection()
            result = provider.translate_texts(["This movie scene is very emotional and dramatic."], "en", "vi")
            self._report_ok(
                "NineRouter Translation API",
                (
                    f"Base URL: {status.get('base_url')}\n"
                    f"Model: {status.get('model')}\n"
                    f"Wire API: responses\n"
                    f"Ket qua: {result[0] if result else ''}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "NineRouter Translation API",
                exc,
                "Theo docs NineRouter: base URL https://api.trannhatcse.tokyo/v1, wire API responses, key trong NINEROUTER_API_KEY; tool se tu doi model khi model hien tai loi.",
            )

    def test_ninerouter_local_translation_api(self) -> None:
        self._sync_form_to_config()
        try:
            base_url = self.ninerouter_local_base_url.text().strip() or NINEROUTER_LOCAL_DEFAULT_BASE_URL
            model = self.ninerouter_local_model.text().strip() or NINEROUTER_LOCAL_DEFAULT_MODEL
            api_key = (
                self.openai_compatible_key.text().strip() or os.getenv("NINEROUTER_API_KEY", "").strip() or "local"
            )
            provider = OpenAICompatibleTranslationProvider(
                api_key,
                base_url,
                model,
                enable_cache=False,
                smooth_vietnamese=True,
                auto_model_fallback=False,
                wire_api=WIRE_RESPONSES,
            )
            status = provider.check_connection()
            result = provider.translate_texts(["This movie scene is very emotional and dramatic."], "en", "vi")
            self._report_ok(
                "9Router Local Translation API",
                (
                    f"Base URL: {status.get('base_url')}\n"
                    f"Model: {status.get('model')}\n"
                    f"Wire API: responses\n"
                    f"Ket qua: {result[0] if result else ''}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "9Router Local Translation API",
                exc,
                "Chay 9router local truoc (vi du http://localhost:20128/v1), model cx/gpt-5.5, wire API responses. "
                "Kiem tra server da bat va dung port.",
            )

    def test_groq_api_key(self) -> None:
        self._sync_form_to_config()
        try:
            key = self.config.secrets.groq_api_key
            if not key:
                raise ValueError("Chua nhap Groq API key.")
            provider = OpenAICompatibleTranslationProvider(
                key,
                "https://api.groq.com/openai/v1",
                "qwen/qwen3-32b",
                enable_cache=False,
                smooth_vietnamese=True,
            )
            status = provider.check_connection()
            result = provider.translate_texts(["你好，欢迎回到电影解说频道。"], "zh-CN", "vi")
            found_text = "co trong /models" if status.get("model_found") else "khong thay trong /models"
            self._report_ok(
                "Groq API key",
                (
                    f"Base URL: {status.get('base_url')}\n"
                    f"Model: {status.get('model')} ({found_text})\n"
                    f"Model count: {status.get('model_count')}\n"
                    f"Ket qua: {result[0] if result else ''}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "Groq API key",
                exc,
                "Kiem tra key bat dau bang gsk_, quota Groq, va ket noi mang. Base URL dung: https://api.groq.com/openai/v1.",
            )

    def download_nllb_model(self) -> None:
        self._sync_form_to_config()
        try:

            def _progress(progress) -> None:
                message = f"NLLB download: {progress.done}/{progress.total} - {progress.message}"
                self.test_output.appendPlainText(message)
                QApplication.processEvents()

            path = NllbCt2TranslationProvider.download_model(
                self.config.nllb_ct2_model_path,
                source_repo=self.config.nllb_ct2_source_repo,
                quantization=self.config.translation_quantization,
                progress_callback=_progress,
            )
            self._report_ok("Download NLLB", f"Model da san sang tai: {path}")
        except Exception as exc:
            self._report_error(
                "Download NLLB",
                exc,
                "Cai ctranslate2/transformers/sentencepiece/huggingface_hub, kiem tra mang va dung luong dia.",
            )

    def test_translation_engine(self) -> None:
        self._sync_form_to_config()
        try:
            engine = resolve_translation_engine(self.config, self.config.translation_default_engine or "auto")
            if engine in {"ninerouter", "nine_router", "9router"}:
                self.test_ninerouter_translation_api()
                return
            if engine in {"ninerouter_local", "nine_router_local", "9router_local", "local_ninerouter"}:
                self.test_ninerouter_local_translation_api()
                return
            if engine in {"openai_compatible", "krouter", "groq"}:
                self.test_openai_compatible_translation_api()
                return
            manager = TranslationEngineManager(self.config, engine)
            result = manager.translate_texts(["Hello, how are you?"], "en", "vi")
            provider_name = manager.last_provider_name or manager.name
            self._report_ok(
                "Translation", f"Engine: {engine}\nProvider: {provider_name}\nResult: {result[0] if result else ''}"
            )
        except Exception as exc:
            self._report_error(
                "Translation",
                exc,
                "Neu dung offline: cai torch/sacremoses cho MADLAD/OPUS, download NLLB, cai Argos package, hoac chay LibreTranslate local. Neu dung API: kiem tra key/quota.",
            )

    def test_tts(self) -> None:
        self._sync_form_to_config()
        provider = self.config.tts_provider
        try:
            output_dir = self._test_dir()
            output_path = output_dir / "settings_tts_test.mp3"
            from app.core.services.tts_provider_system import default_voice_for_provider, make_tts_runtime_provider

            runtime = make_tts_runtime_provider(
                provider,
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
            runtime.synthesize(
                "Xin chao, day la test giong doc tieng Viet trong 10 giay.",
                str(output_path),
                voice=default_voice_for_provider(provider),
                rate="+12%",
                pitch="+4Hz",
            )
            self._report_ok(
                "TTS", f"Da tao audio bang {runtime.name}: {output_path} ({output_path.stat().st_size} bytes)"
            )
        except Exception as exc:
            self._report_error(
                "TTS",
                exc,
                "Voi local TTS hay cai MeloTTS/Piper model/NGHI-TTS model; voi Edge/FPT/ElevenLabs hay kiem tra mang/API key.",
            )

    def test_render(self) -> None:
        self._sync_form_to_config()
        try:
            test_dir = self._test_dir()
            source = test_dir / "settings_render_source.mp4"
            output = test_dir / "settings_render_5s.mp4"
            self._make_test_source(source)
            Renderer(self.config.ffmpeg_path).render(
                str(source),
                str(output),
                preset=RenderPreset(name="Settings test", ratio="16:9", resolution="720p", crf=30, encoder="libx264"),
            )
            if not output.exists() or output.stat().st_size <= 0:
                raise RuntimeError("FFmpeg khong tao file output.")
            self._report_ok("Render 5 giay", f"Output: {output} ({output.stat().st_size} bytes)")
        except Exception as exc:
            self._report_error("Render 5 giay", exc, "Kiem tra FFmpeg path, codec libx264 va quyen ghi output folder.")

    def test_srt(self) -> None:
        try:
            test_dir = self._test_dir()
            document = SubtitleDocument(
                [
                    SubtitleLine(1, 0, 1500, "Hello from AI Video Factory Pro", "Xin chao tu AI Video Factory Pro"),
                    SubtitleLine(2, 1600, 3200, "Subtitle test line", "Dong phu de test"),
                ],
                language="vi",
            )
            processor = SubtitleProcessor()
            srt_path = test_dir / "settings_test.srt"
            ass_path = test_dir / "settings_test.ass"
            processor.write_srt(document, str(srt_path), use_translation=True)
            processor.write_ass(document, str(ass_path), use_translation=True)
            self._report_ok("Tao SRT/ASS", f"SRT: {srt_path}\nASS: {ass_path}")
        except Exception as exc:
            self._report_error("Tao SRT/ASS", exc, "Kiem tra quyen ghi temp folder.")

    def test_video_provider(self) -> None:
        self._sync_form_to_config()
        try:
            output_dir = self._test_dir() / "video_provider"
            registry = AiVideoProviderRegistry(self.config)
            provider = registry.get(self.config.video_provider)
            configured = getattr(provider, "is_configured", lambda: False)()
            result = provider.generate(
                VideoGenerationRequest(
                    prompt="Scene 01: test AI video provider abstraction",
                    output_dir=str(output_dir),
                    mode="text_to_video",
                    ratio="9:16",
                    duration_seconds=5,
                )
            )
            mode = "API thật" if configured else "fallback thủ công (chưa cấu hình API)"
            self._report_ok(
                "Video provider",
                f"Provider: {self.config.video_provider} ({mode})\n"
                f"Status: {result.status}\nOutput: {', '.join(result.output_paths)}",
            )
        except Exception as exc:
            self._report_error("Video provider", exc, "Kiem tra endpoint/API key hoac output folder.")

    def test_nghitts_connection(self) -> None:
        self._sync_form_to_config()
        try:
            adapter = self._nghitts_adapter()
            status = adapter.check_connection()
            runtime = status.get("runtime") or adapter.runtime_status()
            mode = str(status.get("mode") or self.config.nghitts_mode or "local").strip().lower()
            if mode == "local" and not runtime.get("ready_for_synthesis"):
                raise NghiTtsError(f"NGHI-TTS local chua san sang de tao giong offline.\n{adapter.runtime_hint()}")
            if not status.get("ok"):
                raise NghiTtsError(
                    f"{status.get('message')}\nNeu chay web/service, hay chay `npm run dev` trong repo nghitts."
                )
            runtime_text = "san sang" if runtime.get("ready_for_synthesis") else "chua san sang"
            headline = "NGHI-TTS local san sang." if mode == "local" else "Da ket noi NGHI-TTS."
            self._report_ok(
                "NGHI-TTS",
                (
                    f"{headline}\n"
                    f"Mode: {status.get('mode')}\n"
                    f"URL: {status.get('base_url')}\n"
                    f"Models: {', '.join(runtime.get('models') or []) or 'chua co'}\n"
                    f"Offline synth: {runtime_text}\n"
                    f"{adapter.runtime_hint()}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "NGHI-TTS", exc, "Can Node.js 18+, repo nghitts local, model `.onnx` + `.onnx.json`, va runtime Piper."
            )

    def start_nghitts_server(self) -> None:
        self._sync_form_to_config()
        try:
            adapter = self._nghitts_adapter()
            result = adapter.start_server()
            self._report_ok(
                "Khoi dong NGHI-TTS",
                (
                    f"{result.get('message')}\n"
                    f"Base URL: {result.get('base_url')}\n"
                    f"Log: {result.get('log_path')}\n"
                    f"{adapter.runtime_hint()}"
                ),
            )
        except Exception as exc:
            self._report_error(
                "Khoi dong NGHI-TTS", exc, "Can Node.js 18+, npm install va npm run dev trong repo nghitts."
            )

    def list_nghitts_models(self) -> None:
        self._sync_form_to_config()
        try:
            adapter = self._nghitts_adapter()
            models = adapter.list_models()
            if not models:
                raise NghiTtsError(
                    f"Chua tim thay model `.onnx` + `.onnx.json` trong {self.config.nghitts_model_dir}\n{adapter.runtime_hint()}"
                )
            lines = []
            for item in models:
                suffix = " [celebrity]" if item.get("celebrity") else ""
                lines.append(f"- {item.get('name')}{suffix}")
            self._report_ok("Model NGHI-TTS", "\n".join(lines))
        except Exception as exc:
            self._report_error(
                "Model NGHI-TTS",
                exc,
                "Hay chep model Piper vao dung thu muc model dir, hoac cai piper.exe neu dang dung Python 3.13.",
            )

    def test_nghitts_preview(self) -> None:
        self._sync_form_to_config()
        try:
            adapter = self._nghitts_adapter()
            model = adapter.get_default_model()
            output_path = self._test_dir() / "nghitts_preview.wav"
            adapter.synthesize_text(
                "Xin chào, đây là bản thử giọng NGHI-TTS.",
                model,
                1.0,
                output_path,
            )
            self._report_ok(
                "Tao thu giong NGHI-TTS",
                f"Model: {model}\nOutput: {output_path}\nSize: {output_path.stat().st_size} bytes",
            )
        except Exception as exc:
            self._report_error("Tao thu giong NGHI-TTS", exc, self._nghitts_adapter().runtime_hint())

    def _sync_form_to_config(self) -> None:
        self.config.ffmpeg_path = self.ffmpeg.text().strip() or "ffmpeg"
        self.config.ffprobe_path = self.ffprobe.text().strip() or "ffprobe"
        self.config.ytdlp_path = self.ytdlp.text().strip() or "yt-dlp"
        self.config.tesseract_path = self.tesseract.text().strip() or "tesseract"
        self.config.output_dir = self.output.text().strip()
        self.config.temp_dir = self.temp.text().strip()
        self.config.secrets.gemini_api_key = self.gemini.text().strip()
        self.config.secrets.openai_api_key = self.openai.text().strip()
        self.config.secrets.custom_translation_api_key = self.custom_translation_key.text().strip()
        self.config.secrets.groq_api_key = self.groq_key.text().strip()
        self.config.secrets.openai_compatible_api_key = self.openai_compatible_key.text().strip()
        self.config.openai_compatible_base_url = (
            self.openai_compatible_base_url.text().strip() or "https://api.groq.com/openai/v1"
        )
        self.config.openai_compatible_model = self.openai_compatible_model.text().strip() or "qwen/qwen3-32b"
        self.config.ninerouter_base_url = (
            self.ninerouter_base_url.text().strip() or NINEROUTER_AI_BASE_URL
        )
        self.config.ninerouter_model = self.ninerouter_model.text().strip() or NINEROUTER_AI_MODEL
        self.config.ninerouter_local_base_url = (
            self.ninerouter_local_base_url.text().strip() or "http://localhost:20128/v1"
        )
        self.config.ninerouter_local_model = self.ninerouter_local_model.text().strip() or "cx/gpt-5.5"
        self.config.groq_translation_mode = self.groq_translation_mode.currentText().strip() or "auto"
        try:
            self.config.groq_translation_batch_size = max(
                1, int(self.groq_translation_batch_size.text().strip() or "50")
            )
        except ValueError:
            self.config.groq_translation_batch_size = 50
        try:
            self.config.groq_translation_batch_overlap = max(
                0, int(self.groq_translation_batch_overlap.text().strip() or "5")
            )
        except ValueError:
            self.config.groq_translation_batch_overlap = 5
        try:
            self.config.groq_translation_min_batch_size = max(
                1, int(self.groq_translation_min_batch_size.text().strip() or "10")
            )
        except ValueError:
            self.config.groq_translation_min_batch_size = 10
        try:
            self.config.groq_translation_max_retry_per_batch = max(
                1, int(self.groq_translation_max_retry_per_batch.text().strip() or "5")
            )
        except ValueError:
            self.config.groq_translation_max_retry_per_batch = 5
        try:
            self.config.groq_translation_max_concurrency = max(
                1, int(self.groq_translation_max_concurrency.text().strip() or "1")
            )
        except ValueError:
            self.config.groq_translation_max_concurrency = 1
        self.config.groq_translation_use_context = self.groq_translation_use_context.isChecked()
        self.config.groq_translation_auto_repair = self.groq_translation_auto_repair.isChecked()
        self.config.groq_translation_auto_model_fallback = self.groq_translation_auto_model_fallback.isChecked()
        self.config.groq_translation_use_cache = self.groq_translation_use_cache.isChecked()
        self.config.ai_provider = self.ai_provider.currentText()
        self.config.custom_ai_endpoint = self.custom_ai_endpoint.text().strip()
        self.config.secrets.custom_ai_api_key = self.custom_ai_key.text().strip()
        self.config.translation_use_system_ai = self.translation_use_system_ai.isChecked()
        self.config.translation_default_engine = str(self.translation_default_engine.currentData() or "auto")
        self.config.nllb_ct2_model_path = self.nllb_model_path.text().strip() or "models/nllb_ct2"
        self.config.nllb_ct2_source_repo = self.nllb_source_repo.text().strip() or "facebook/nllb-200-distilled-600M"
        self.config.translation_device = self.translation_device.currentText() or "auto"
        self.config.translation_quantization = self.translation_quantization.currentText() or "int8"
        self.config.argos_package_manager = self.argos_package_manager.currentText() or "installed"
        self.config.libretranslate_url = self.libretranslate_url.text().strip() or "http://127.0.0.1:5000"
        self.config.custom_translation_endpoint = self.custom_translation_endpoint.text().strip()
        try:
            self.config.translation_chunk_size = max(1, int(self.translation_chunk_size.text().strip() or "35"))
        except ValueError:
            self.config.translation_chunk_size = 35
        self.config.enable_translation_cache = self.enable_translation_cache.isChecked()
        self.config.enable_vietnamese_smoothing = self.enable_vietnamese_smoothing.isChecked()
        self.config.tts_provider = self.tts_provider.currentText()
        self.config.piper_path = self.piper_path.text().strip() or "piper"
        self.config.piper_model_path = self.piper_model_path.text().strip()
        self.config.nghitts_enabled = self.nghitts_enabled.isChecked()
        self.config.nghitts_mode = self.nghitts_mode.currentText() or "local"
        self.config.nghitts_url = self.nghitts_url.text().strip() or "http://localhost:5173"
        self.config.nghitts_model_dir = (
            self.nghitts_model_dir.text().strip() or "third_party/nghitts/public/tts-model/vi"
        )
        self.config.nghitts_fallback_edge_tts = self.nghitts_fallback_edge_tts.isChecked()
        self.config.video_provider = self.video_provider.currentText()
        self.config.custom_video_endpoint = self.custom_video_endpoint.text().strip()
        self.config.custom_video_model = self.custom_video_model.text().strip()
        self.config.secrets.custom_video_api_key = self.custom_video_key.text().strip()

    def _translation_api_key(self) -> str:
        base_url = self.openai_compatible_base_url.text().strip() or self.config.openai_compatible_base_url
        if "groq.com" in base_url.lower():
            return self.groq_key.text().strip() or self.config.secrets.groq_api_key
        return self.openai_compatible_key.text().strip() or self.config.secrets.openai_compatible_api_key

    def _set_combo_data(self, combo: QComboBox, value: str) -> None:
        set_translation_engine_combo(combo, value)

    def _run_version(self, binary: str) -> str:
        if not self._binary_exists(binary):
            raise FileNotFoundError(f"Khong tim thay binary: {binary}")
        result = subprocess.run(
            [binary, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        return (result.stdout.splitlines() or [binary])[0]

    def _binary_exists(self, binary: str) -> bool:
        return Path(binary).exists() or shutil.which(binary) is not None

    def _nghitts_adapter(self) -> NghiTtsAdapter:
        return NghiTtsAdapter(
            enabled=self.config.nghitts_enabled,
            mode=self.config.nghitts_mode,
            base_url=self.config.nghitts_url,
            model_dir=self.config.nghitts_model_dir,
            fallback_edge_tts=self.config.nghitts_fallback_edge_tts,
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            piper_path=self.config.piper_path,
            on_log=lambda line: self.test_output.appendPlainText(f"[NGHI-TTS] {line}"),
        )

    def _test_dir(self) -> Path:
        base = Path(self.config.temp_dir or ".") / "settings_tests"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _make_test_source(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        args = [
            self.config.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=640x360:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=44100",
            "-t",
            "5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ]
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "Tao video test that bai.")

    def _report_ok(self, name: str, detail: str) -> None:
        message = f"[OK] {name}\n{detail}"
        self.test_output.appendPlainText(message + "\n")
        self.log_requested.emit(message)

    def _report_warning(self, name: str, detail: str) -> None:
        message = f"[WARN] {name}\n{detail}"
        self.test_output.appendPlainText(message + "\n")
        self.log_requested.emit(message)

    def _report_error(self, name: str, exc: Exception, hint: str) -> None:
        message = f"[ERROR] {name}\nLy do: {exc}\nGoi y: {hint}"
        self.test_output.appendPlainText(message + "\n")
        self.log_requested.emit(message)
