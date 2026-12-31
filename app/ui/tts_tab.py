from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QSlider

from app.core.services.tts_provider_system import canonical_provider_id
from app.core.subtitle import SubtitleDocument
from app.ui.base_tab import BaseTab
from app.ui.quality_controls import setting_card, settings_grid
from app.ui.voice_presets import VoicePresetComboBox


class TtsTab(BaseTab):
    preview_requested = Signal()
    line_audio_requested = Signal()
    full_audio_requested = Signal()
    mix_audio_requested = Signal()

    def __init__(self):
        super().__init__("Long tieng", "Tao voice tu script/SRT, can timeline va mix voi am thanh goc.")
        self.source_document = SubtitleDocument()
        self.current_video_path = ""
        self.source_path = ""
        self._source_signature = ""
        self.full_audio_path = ""
        self.line_audio_dir = ""
        self.mixed_video_path = ""
        self._auto_script_text = ""

        _frame, layout = self.panel("Nguon long tieng")
        self.source_label = QLabel("Nguon text: chua co. Hay tao/import SRT hoac nhap script.")
        self.source_label.setWordWrap(True)
        self.audio_label = QLabel("Audio hien tai: chua co")
        self.audio_label.setWordWrap(True)
        layout.addWidget(self.source_label)
        layout.addWidget(self.audio_label)

        _voice_frame, voice_layout = self.config_panel("Giong doc", "Giong doc")
        form = QFormLayout()
        self.provider = QComboBox()
        self.provider.addItem("MeloTTS Vietnamese", "melo")
        self.provider.addItem("Piper TTS", "piper")
        self.provider.addItem("NGHI-TTS / Giọng đọc offline", "nghitts")
        self.provider.addItem("Edge TTS (experimental/free online)", "edge")
        self.provider.addItem("FPT.AI", "fpt")
        self.provider.addItem("ElevenLabs", "elevenlabs")
        self.provider.setCurrentIndex(self.provider.findData("melo"))

        self.country = QComboBox()
        self.country.setEditable(True)
        self.country.addItem("Uu tien tieng Viet", "vi-VN")
        self.country.addItem("Viet Nam", "vi-VN")
        self.country.addItem("United States", "en-US")
        self.country.addItem("United Kingdom", "en-GB")
        self.country.addItem("China", "zh-CN")
        self.country.addItem("Japan", "ja-JP")
        self.country.addItem("Korea", "ko-KR")
        self.country.addItem("Tat ca quoc gia", "all")

        self.voice_search = QLineEdit()
        self.voice_search.setPlaceholderText("Tim theo quoc gia/giong, vi du: V, Vietnam, Nam")
        self.voice = VoicePresetComboBox("melo:vi-VN-melo")
        self.voice.reload_choices("melo:vi-VN-melo", provider_id="melo", country="vi-VN")
        self.rate = QLineEdit("+12%")
        self.pitch = QLineEdit("+4Hz")
        self.output_format = QComboBox()
        self.output_format.addItem("MP3", "mp3")
        self.output_format.addItem("WAV", "wav")
        self.original_volume = QSlider(Qt.Orientation.Horizontal)
        self.original_volume.setRange(0, 100)
        self.original_volume.setValue(25)

        form.addRow("Provider", self.provider)
        form.addRow("Quoc gia", self.country)
        form.addRow("Tim giong", self.voice_search)
        form.addRow("Giong", self.voice)
        form.addRow("Toc do", self.rate)
        form.addRow("Pitch", self.pitch)
        form.addRow("Dinh dang", self.output_format)
        form.addRow("Am goc", self.original_volume)
        voice_layout.addLayout(form)
        self.tts_warning = QLabel("")
        self.tts_warning.setWordWrap(True)
        voice_layout.addWidget(self.tts_warning)

        self.provider.currentIndexChanged.connect(self._reload_voice_choices)
        self.country.currentIndexChanged.connect(self._reload_voice_choices)
        self.country.currentTextChanged.connect(self._reload_voice_choices)
        self.voice_search.textChanged.connect(self._reload_voice_choices)

        self.tts_rate_preset = QComboBox()
        self.tts_rate_preset.addItem("Cham hon - de nghe", "-10%")
        self.tts_rate_preset.addItem("Binh thuong", "+0%")
        self.tts_rate_preset.addItem("Nhanh", "+10%")
        self.tts_rate_preset.addItem("Tu nhien nhanh", "+12%")
        self.tts_rate_preset.addItem("Nhanh hon", "+15%")
        self.tts_rate_preset.setCurrentIndex(self.tts_rate_preset.findData("+12%"))
        self.tts_rate_preset.currentIndexChanged.connect(self._apply_rate_preset)

        self.tts_chunk_profile = QComboBox()
        self.tts_chunk_profile.addItem("Nhanh - doan dai 420 ky tu", 420)
        self.tts_chunk_profile.addItem("Can bang - 220 ky tu", 220)
        self.tts_chunk_profile.addItem("Tu nhien - 6-12 tu/cau", 120)
        self.tts_chunk_profile.setCurrentIndex(self.tts_chunk_profile.findData(120))

        _perf_frame, perf_layout = self.config_panel("Toi uu", "Toi uu hieu suat")
        perf_layout.addLayout(
            settings_grid(
                [
                    setting_card(
                        "Toc do doc", self.tts_rate_preset, "Dong bo voi o toc do ben tren, van co the sua tay."
                    ),
                    setting_card(
                        "Chat luong tao audio",
                        self.tts_chunk_profile,
                        "Doan ngan on dinh hon voi provider online/API yeu, nhung tao lau hon.",
                    ),
                ],
                columns=2,
            )
        )

        row, self.buttons = self.button_row(
            [
                ("preview", "Test gi\u1ecdng 10 gi\u00e2y"),
                ("line", "Tao audio tung cau"),
                ("full", "Tao audio toan bai"),
                ("mix", "Mix audio"),
            ]
        )
        layout.addLayout(row)
        self.buttons["preview"].clicked.connect(self.preview_requested.emit)
        self.buttons["line"].clicked.connect(self.line_audio_requested.emit)
        self.buttons["full"].clicked.connect(self.full_audio_requested.emit)
        self.buttons["mix"].clicked.connect(self.mix_audio_requested.emit)

        self.script = QPlainTextEdit()
        self.script.setPlaceholderText("Nhap script hoac dung text tu SRT")
        self.script.setMinimumHeight(250)
        self.script.textChanged.connect(self._update_tts_warning)
        layout.addWidget(self.script)
        self._update_tts_warning()
        self.update_config_summary()

    def set_current_video(self, path: str) -> None:
        self.current_video_path = path or ""

    def set_source_document(self, document: SubtitleDocument, source_path: str = "") -> None:
        signature = self._document_signature(document)
        source_changed = source_path != self.source_path or signature != self._source_signature
        self.source_document = document
        self.source_path = source_path
        self._source_signature = signature
        if source_changed:
            self.clear_audio_result()
        text = self.script_text_from_document(document)
        current_text = self.script.toPlainText().strip()
        if text and (not current_text or current_text == self._auto_script_text):
            self.script.setPlainText(text)
            self._auto_script_text = text
        label = f"Nguon text: {len(document.lines)} dong tu SRT"
        if source_path:
            label += f" ({source_path})"
        self.source_label.setText(label)

    def clear_for_new_video(self) -> None:
        self.source_document = SubtitleDocument()
        self.source_path = ""
        self._source_signature = ""
        self.full_audio_path = ""
        self.line_audio_dir = ""
        self.mixed_video_path = ""
        self._auto_script_text = ""
        self.script.clear()
        self.source_label.setText("Nguon text: chua co. Hay tao/import SRT hoac nhap script.")
        self.audio_label.setText("Audio hien tai: chua co")

    def clear_audio_result(self) -> None:
        self.full_audio_path = ""
        self.line_audio_dir = ""
        self.mixed_video_path = ""
        self.audio_label.setText("Audio hien tai: chua co")

    def set_busy(self, busy: bool, message: str = "") -> None:
        for button in self.buttons.values():
            button.setEnabled(not busy)
        if message:
            self.audio_label.setText(message)

    def current_script_text(self) -> str:
        text = self.script.toPlainText().strip()
        if text:
            return text
        return self.script_text_from_document(self.source_document)

    def tts_options(self) -> dict:
        return {
            "provider": self.provider_id(),
            "country": str(self.country.currentData() or self.country.currentText() or "vi-VN"),
            "voice": self.voice.text().strip(),
            "rate": self.rate.text().strip() or str(self.tts_rate_preset.currentData() or "+12%"),
            "pitch": self.pitch.text().strip() or "+4Hz",
            "chunk_chars": int(self.tts_chunk_profile.currentData() or 220),
            "format": str(self.output_format.currentData() or "mp3"),
        }

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self.provider.currentText(),
                self.country.currentText(),
                self.voice.text().strip() or "Voice mac dinh",
                self.rate.text().strip() or str(self.tts_rate_preset.currentData() or "+12%"),
                str(self.output_format.currentData() or "mp3").upper(),
                self.tts_chunk_profile.currentText(),
            ]
        )

    def _apply_rate_preset(self, *_args) -> None:
        self.rate.setText(str(self.tts_rate_preset.currentData() or "+12%"))

    def provider_id(self) -> str:
        data = self.provider.currentData()
        if isinstance(data, str) and data.strip():
            return canonical_provider_id(data)
        return canonical_provider_id(self.provider.currentText())

    def _reload_voice_choices(self, *_args) -> None:
        provider = self.provider_id()
        country = str(self.country.currentData() or self.country.currentText() or "vi-VN")
        query = self.voice_search.text().strip()
        current = self.voice.text().strip()
        if not current or not current.startswith(f"{provider}:"):
            current = {
                "melo": "melo:vi-VN-melo",
                "piper": "piper:",
                "nghitts": "nghitts:calmwoman3688",
                "edge": "edge:vi-VN-NamMinhNeural",
                "fpt": "fpt:leminh",
                "elevenlabs": "elevenlabs:21m00Tcm4TlvDq8ikWAM",
            }.get(provider, current)
        self.voice.reload_choices(current, provider_id=provider, country=country, query=query)
        if self.voice.count() and self.voice.currentIndex() < 0:
            self.voice.setCurrentIndex(0)
        self._update_tts_warning()
        self.update_config_summary()

    def _update_tts_warning(self) -> None:
        if not hasattr(self, "tts_warning"):
            return
        provider = self.provider_id() if hasattr(self, "provider") else "melo"
        text_len = len(self.current_script_text())
        if provider in {"melo", "piper", "nghitts"}:
            if text_len > 12000:
                self.tts_warning.setText(
                    "Local TTS khong gioi han ky tu, nhung text qua dai co the cham va ton CPU/RAM. Nen dung batch theo phu de."
                )
            else:
                self.tts_warning.setText("Local TTS khong gioi han ky tu; neu may yeu, nen tao theo tung doan phu de.")
        elif provider == "edge":
            self.tts_warning.setText(
                "Edge TTS la provider online experimental/free; co the loi/rate-limit va tu fallback sang provider tiep theo."
            )
        else:
            self.tts_warning.setText(
                "Provider online dung API key tu .env/bien moi truong, khong hard-code trong code."
            )

    def script_text_from_document(self, document: SubtitleDocument) -> str:
        lines = []
        for line in document.lines:
            text = line.translation or line.text
            text = text.replace("\n", " ").strip()
            if text:
                lines.append(text)
        return "\n".join(lines)

    def _document_signature(self, document: SubtitleDocument) -> str:
        parts = []
        for line in document.lines:
            parts.append(f"{line.index}:{line.start_ms}:{line.end_ms}:{line.text}:{line.translation}")
        return "|".join(parts)

    def set_audio_result(
        self, *, full_audio_path: str = "", line_audio_dir: str = "", mixed_video_path: str = ""
    ) -> None:
        if full_audio_path:
            self.full_audio_path = full_audio_path
        if line_audio_dir:
            self.line_audio_dir = line_audio_dir
        if mixed_video_path:
            self.mixed_video_path = mixed_video_path

        parts = []
        if self.full_audio_path:
            parts.append(f"Audio toan bai: {self.full_audio_path}")
        if self.line_audio_dir:
            parts.append(f"Audio tung cau: {self.line_audio_dir}")
        if self.mixed_video_path:
            parts.append(f"Video da mix: {self.mixed_video_path}")
        self.audio_label.setText("\n".join(parts) if parts else "Audio hien tai: chua co")


def safe_tts_name(source_path: str, fallback: str = "tts") -> str:
    stem = Path(source_path).stem if source_path else fallback
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in stem).strip("_")
    return safe or fallback
