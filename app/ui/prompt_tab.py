from __future__ import annotations

import time

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
)

from app.core.ai_video_prompt import AiVideoPromptGenerator, PromptGeneratorInput
from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.workers.worker import FunctionWorker
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.providers.openai_provider import OpenAiProvider
from app.ui.base_tab import BaseTab

PRESET_TYPE = "video_prompt"


def _coerce_int(value: object) -> int:
    """Best-effort int conversion that tolerates malformed stored values."""
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


class PromptTab(BaseTab):
    def __init__(self, database: AppDatabase | None = None, config: AppConfig | None = None):
        super().__init__("Prompt Generator", "Tao prompt video theo scene, camera, voice-over va negative prompt.")
        self.database = database or AppDatabase()
        self.config = config or AppConfig.load()
        self.generator = AiVideoPromptGenerator()
        self.thread_pool = QThreadPool.globalInstance()
        self._active_worker: FunctionWorker | None = None
        _frame, layout = self.panel("Input")
        form = QFormLayout()
        self.topic = QLineEdit()
        self.language = QComboBox()
        self.language.addItems(["English", "Vietnamese", "Japanese", "Korean"])
        self.duration = QSpinBox()
        self.duration.setRange(5, 3600)
        self.duration.setValue(60)
        self.scene_count = QSpinBox()
        self.scene_count.setRange(1, 100)
        self.scene_count.setValue(5)
        self.style = QComboBox()
        self.style.addItems(
            [
                "cinematic documentary",
                "anime recap",
                "stickman educational",
                "space documentary",
                "natural disaster survival",
            ]
        )
        self.audience = QLineEdit("general audience")
        self.platform = QComboBox()
        self.platform.addItems(["YouTube Shorts/TikTok", "YouTube long", "Facebook"])
        self.fixed_character = QCheckBox("Co nhan vat co dinh")
        self.reference = QCheckBox("Co anh tham chieu")
        self.audio_script = QCheckBox("Co audio/kich ban san")
        self.use_ai = QCheckBox("Dung AI provider (fallback template khi thieu API key)")
        for label, widget in [
            ("Chu de", self.topic),
            ("Ngon ngu", self.language),
            ("Do dai video", self.duration),
            ("So scene", self.scene_count),
            ("Style", self.style),
            ("Doi tuong xem", self.audience),
            ("Nen tang", self.platform),
            ("", self.fixed_character),
            ("", self.reference),
            ("", self.audio_script),
            ("", self.use_ai),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        row, self.buttons = self.button_row([("generate", "Tao prompt"), ("save", "Luu prompt")])
        layout.addLayout(row)
        self.buttons["generate"].clicked.connect(self.generate)
        self.buttons["save"].clicked.connect(self.save_prompt)

        preset_row = QFormLayout()
        self.preset_select = QComboBox()
        preset_row.addRow("Prompt da luu", self.preset_select)
        layout.addLayout(preset_row)
        load_row, load_buttons = self.button_row(
            [("load", "Load prompt"), ("copy", "Copy"), ("delete", "Xoa prompt"), ("refresh", "Refresh")]
        )
        layout.addLayout(load_row)
        load_buttons["load"].clicked.connect(self.load_prompt)
        load_buttons["copy"].clicked.connect(self.copy_prompt)
        load_buttons["delete"].clicked.connect(self.delete_prompt)
        load_buttons["refresh"].clicked.connect(lambda: self._refresh_presets())
        self.buttons.update(load_buttons)

        self.output = QPlainTextEdit()
        layout.addWidget(self.output)
        self._refresh_presets()

        self.topic.textChanged.connect(lambda *_args: self.update_config_summary())
        self.style.currentTextChanged.connect(lambda *_args: self.update_config_summary())
        self.platform.currentTextChanged.connect(lambda *_args: self.update_config_summary())
        self.scene_count.valueChanged.connect(lambda *_args: self.update_config_summary())
        self.use_ai.toggled.connect(lambda *_args: self.update_config_summary())
        self.update_config_summary()

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self.topic.text().strip() or "Chua co chu de",
                self.style.currentText(),
                self.platform.currentText(),
                f"{self.scene_count.value()} scene",
                "AI provider" if self.use_ai.isChecked() else "Template tinh",
            ]
        )

    def _collect_input(self) -> PromptGeneratorInput:
        return PromptGeneratorInput(
            topic=self.topic.text() or "Space documentary",
            language=self.language.currentText(),
            duration_seconds=self.duration.value(),
            scene_count=self.scene_count.value(),
            style=self.style.currentText(),
            audience=self.audience.text() or "general audience",
            platform=self.platform.currentText(),
            fixed_character="Locked character" if self.fixed_character.isChecked() else "",
            has_reference_image=self.reference.isChecked(),
            has_audio_or_script=self.audio_script.isChecked(),
        )

    def generate(self) -> None:
        if self._active_worker is not None:
            self.log_requested.emit("Prompt Generator: dang chay AI provider, vui long doi.")
            return
        data = self._collect_input()
        if not self.use_ai.isChecked():
            self.output.setPlainText(self.generator.generate(data))
            self.log_requested.emit("Prompt Generator: da tao prompt video dung format.")
            return
        provider = self._build_ai_provider()
        if isinstance(provider, LocalMockProvider):
            self.output.setPlainText(self.generator.generate(data))
            self.log_requested.emit(f"Prompt Generator: {self._provider_fallback_reason()}, fallback ve template tinh.")
            return
        self._run_ai_generation(data, provider)

    def _run_ai_generation(self, data: PromptGeneratorInput, provider) -> None:
        generator = AiVideoPromptGenerator(provider=provider)
        self._set_generating(True)
        worker = FunctionWorker(generator.generate_with_ai, data)
        worker.signals.finished.connect(self._on_ai_finished)
        worker.signals.error.connect(lambda message, _trace, data=data: self._on_ai_error(message, data))
        self._active_worker = worker
        self.log_requested.emit(f"Prompt Generator: dang goi AI provider {provider.name}...")
        self.thread_pool.start(worker)

    def _on_ai_finished(self, result: object) -> None:
        self._set_generating(False)
        self._active_worker = None
        self.output.setPlainText(str(result))
        self.log_requested.emit("Prompt Generator: da tao prompt video bang AI provider.")

    def _on_ai_error(self, message: str, data: PromptGeneratorInput) -> None:
        self._set_generating(False)
        self._active_worker = None
        self.output.setPlainText(self.generator.generate(data))
        self.log_requested.emit(f"Prompt Generator: AI provider loi ({message}), fallback ve template tinh.")

    def _set_generating(self, generating: bool) -> None:
        for key in ("generate", "save", "load", "copy", "delete"):
            button = self.buttons.get(key)
            if button is not None:
                button.setEnabled(not generating)

    def save_prompt(self) -> None:
        data = self._collect_input()
        prompt_text = self.output.toPlainText().strip()
        if not prompt_text:
            prompt_text = self.generator.generate(data)
            self.output.setPlainText(prompt_text)
        base_name = data.topic.strip() or f"video_prompt_{int(time.time() * 1000)}"
        existing = self.database.list_presets(PRESET_TYPE)
        selected = str(self.preset_select.currentData() or "")
        # Overwrite only when the user is updating the preset they currently have
        # selected; otherwise pick a unique name so a same-topic prompt is not lost.
        if base_name in existing and base_name != selected:
            name = self._unique_preset_name(base_name, set(existing))
        else:
            name = base_name
        payload = {
            "topic": data.topic,
            "style": data.style,
            "platform": data.platform,
            "scene_count": data.scene_count,
            "language": data.language,
            "duration_seconds": data.duration_seconds,
            "audience": data.audience,
            "fixed_character": data.fixed_character,
            "has_reference_image": data.has_reference_image,
            "has_audio_or_script": data.has_audio_or_script,
            "use_ai": self.use_ai.isChecked(),
            "prompt": prompt_text,
        }
        self.database.save_preset(name, PRESET_TYPE, payload)
        self._refresh_presets(selected=name)
        if name != base_name:
            self.log_requested.emit(f"Prompt Generator: '{base_name}' da ton tai, da luu thanh '{name}'.")
        else:
            self.log_requested.emit(f"Prompt Generator: da luu prompt vao SQLite: {name}")

    @staticmethod
    def _unique_preset_name(base_name: str, existing: set[str]) -> str:
        if base_name not in existing:
            return base_name
        index = 2
        while f"{base_name} ({index})" in existing:
            index += 1
        return f"{base_name} ({index})"

    def load_prompt(self) -> None:
        name = str(self.preset_select.currentData() or "")
        if not name:
            self.log_requested.emit("Prompt Generator: chua chon prompt de load.")
            return
        payload = self.database.load_preset(name)
        if not payload:
            self.log_requested.emit(f"Prompt Generator: khong tim thay prompt {name}.")
            return
        self._apply_payload(payload)
        self.log_requested.emit(f"Prompt Generator: da load prompt {name} tu SQLite.")

    def copy_prompt(self) -> None:
        text = self.output.toPlainText().strip()
        if not text:
            self.log_requested.emit("Prompt Generator: chua co prompt de copy.")
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.log_requested.emit("Prompt Generator: da copy prompt vao clipboard.")

    def delete_prompt(self) -> None:
        name = str(self.preset_select.currentData() or "")
        if not name:
            self.log_requested.emit("Prompt Generator: chua chon prompt de xoa.")
            return
        self.database.delete_preset(name)
        self._refresh_presets()
        self.log_requested.emit(f"Prompt Generator: da xoa prompt {name} khoi SQLite.")

    def _refresh_presets(self, selected: str = "") -> None:
        presets = self.database.list_presets(PRESET_TYPE)
        self.preset_select.blockSignals(True)
        self.preset_select.clear()
        for name, payload in presets.items():
            self.preset_select.addItem(self._preset_label(name, payload), name)
        if selected:
            index = self.preset_select.findData(selected)
            if index >= 0:
                self.preset_select.setCurrentIndex(index)
        self.preset_select.blockSignals(False)

    @staticmethod
    def _preset_label(name: str, payload: dict) -> str:
        parts = [name]
        style = str((payload or {}).get("style") or "").strip()
        platform = str((payload or {}).get("platform") or "").strip()
        scene_count = (payload or {}).get("scene_count")
        if style:
            parts.append(style)
        if platform:
            parts.append(platform)
        if scene_count:
            parts.append(f"{scene_count} scene")
        return " · ".join(parts)

    def _apply_payload(self, payload: dict) -> None:
        topic = str(payload.get("topic") or "")
        if topic:
            self.topic.setText(topic)
        self._set_combo(self.language, payload.get("language"))
        self._set_combo(self.style, payload.get("style"))
        self._set_combo(self.platform, payload.get("platform"))
        audience = str(payload.get("audience") or "")
        if audience:
            self.audience.setText(audience)
        duration = _coerce_int(payload.get("duration_seconds"))
        if duration:
            self.duration.setValue(duration)
        scene_count = _coerce_int(payload.get("scene_count"))
        if scene_count:
            self.scene_count.setValue(scene_count)
        self.fixed_character.setChecked(bool(payload.get("fixed_character")))
        self.reference.setChecked(bool(payload.get("has_reference_image")))
        self.audio_script.setChecked(bool(payload.get("has_audio_or_script")))
        self.use_ai.setChecked(bool(payload.get("use_ai")))
        prompt_text = str(payload.get("prompt") or "")
        if prompt_text:
            self.output.setPlainText(prompt_text)

    @staticmethod
    def _set_combo(combo: QComboBox, value: object) -> None:
        text = str(value or "")
        if not text:
            return
        index = combo.findText(text)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _build_ai_provider(self):
        provider_name = (self.config.ai_provider or "local").strip().lower()
        if provider_name == "custom" and self.config.custom_ai_endpoint:
            return CustomAiProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider_name == "ai_9router" and self.config.secrets.openai_compatible_api_key:
            return NineRouterAiProvider(
                self.config.secrets.openai_compatible_api_key,
                base_url=self.config.ninerouter_base_url,
                model=self.config.ninerouter_model,
            )
        if provider_name == "gemini" and self.config.secrets.gemini_api_key:
            return GeminiProvider(self.config.secrets.gemini_api_key)
        if provider_name == "openai" and self.config.secrets.openai_api_key:
            return OpenAiProvider(self.config.secrets.openai_api_key)
        return LocalMockProvider()

    def _provider_fallback_reason(self) -> str:
        """Explain why _build_ai_provider returned the local mock provider."""
        provider_name = (self.config.ai_provider or "local").strip().lower()
        if provider_name == "local":
            return "AI provider dang dat la 'local' trong Settings"
        if provider_name == "custom":
            if not self.config.custom_ai_endpoint:
                return "chua cau hinh Custom AI endpoint trong Settings"
            return "Custom AI chua san sang"
        if provider_name == "ai_9router" and not self.config.secrets.openai_compatible_api_key:
            return "chua nhap KRouter/NineRouter API key trong Settings"
        if provider_name == "gemini" and not self.config.secrets.gemini_api_key:
            return "chua nhap Gemini API key trong Settings"
        if provider_name == "openai" and not self.config.secrets.openai_api_key:
            return "chua nhap OpenAI API key trong Settings"
        return f"AI provider '{provider_name}' chua san sang"

    def set_trend_payload(self, payload: dict) -> None:
        title = str(payload.get("new_topic") or payload.get("title") or "")
        if title:
            self.topic.setText(title)
        self._set_combo(self.style, payload.get("visual_style"))
        self._set_combo(self.platform, payload.get("platform"))
        audience = str(payload.get("audience") or "")
        if audience:
            self.audience.setText(audience)
        generated = str(payload.get("generated_text") or payload.get("generated_prompt") or "")
        if generated:
            self.output.setPlainText(generated)
        self.log_requested.emit("Prompt Generator: da nhan trend card tu Trend Research.")
