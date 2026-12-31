from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QSpinBox,
)

from app.core.ai_video_prompt import AiVideoPromptGenerator, PromptGeneratorInput
from app.ui.base_tab import BaseTab

# Map the human readable mode labels in the combo box to the canonical mode
# strings understood by the video provider backend (VideoGenerationRequest.mode).
MODE_LABEL_TO_REQUEST = {
    "Text to Video": "text_to_video",
    "Image to Video": "image_to_video",
    "Script to Multi-scene Video": "script_to_video",
    "Audio to Video Prompt": "audio_to_video",
    "Character to Video": "character_to_video",
    "Extend previous scene": "extend_scene",
    "Batch Prompt to Videos": "batch_prompt",
}


class AiVideoTab(BaseTab):
    generate_requested = Signal()
    download_requested = Signal()
    merge_requested = Signal()

    def __init__(self):
        super().__init__("AI Video Generator", "Text/image/script/audio/character to multi-scene AI video workflow.")
        self.generator = AiVideoPromptGenerator()
        self.character_payload: dict = {}
        self.output_dir = ""
        self.output_paths: list[str] = []
        self.merged_output = ""
        _frame, layout = self.panel("Tạo video AI")
        main_form = QFormLayout()
        self.topic = QLineEdit()
        self.script = QPlainTextEdit()
        self.prompt = QPlainTextEdit()
        self.mode = QComboBox()
        self.mode.addItems(
            [
                "Text to Video",
                "Image to Video",
                "Script to Multi-scene Video",
                "Audio to Video Prompt",
                "Character to Video",
                "Extend previous scene",
                "Batch Prompt to Videos",
            ]
        )
        self.provider = QComboBox()
        self.provider.addItems(["manual", "grok-style", "veo-style", "custom"])
        self.scenes = QSpinBox()
        self.scenes.setRange(1, 100)
        self.scenes.setValue(5)
        self.duration = QSpinBox()
        self.duration.setRange(2, 60)
        self.duration.setValue(6)
        self.ratio = QComboBox()
        self.ratio.addItems(["16:9", "9:16", "1:1"])
        self.character_label = QLineEdit()
        self.character_label.setReadOnly(True)
        self.character_label.setPlaceholderText("Character consistency: chua chon")
        main_form.addRow("Chủ đề/key", self.topic)
        layout.addLayout(main_form)
        _config_frame, config_layout = self.config_panel("Generation", "Cấu hình generation")
        form = QFormLayout()
        form.addRow("Mode", self.mode)
        form.addRow("Provider", self.provider)
        form.addRow("Số scene", self.scenes)
        form.addRow("Duration/scene", self.duration)
        form.addRow("Ratio", self.ratio)
        form.addRow("Character", self.character_label)
        config_layout.addLayout(form)
        layout.addWidget(self.script)
        layout.addWidget(self.prompt)
        row, buttons = self.button_row(
            [
                ("prompt", "Tao prompt"),
                ("generate", "Gui provider"),
                ("download", "Tai output"),
                ("merge", "Ghep scene"),
            ]
        )
        self.buttons = buttons
        layout.addLayout(row)

        _result_frame, result_layout = self.panel("Kết quả generation")
        self.status_label = QLabel("Chưa gửi provider.")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("statusCard")
        result_layout.addWidget(self.status_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        result_layout.addWidget(self.progress)
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setPlaceholderText("Output paths và log của provider/merge sẽ hiện ở đây.")
        self.result_view.setMinimumHeight(140)
        result_layout.addWidget(self.result_view)

        buttons["prompt"].clicked.connect(self.generate_prompt)
        buttons["generate"].clicked.connect(self.generate_requested.emit)
        buttons["download"].clicked.connect(self.download_requested.emit)
        buttons["merge"].clicked.connect(self.merge_requested.emit)
        self.update_config_summary()

    def generate_prompt(self) -> None:
        fixed_character = str(self.character_payload.get("prompt_block") or "")
        result = self.generator.generate(
            PromptGeneratorInput(
                topic=self.topic.text() or "AI video topic",
                scene_count=self.scenes.value(),
                duration_seconds=self.scenes.value() * self.duration.value(),
                fixed_character=fixed_character,
                has_reference_image=bool(self.character_payload.get("reference_images")),
            )
        )
        if fixed_character:
            result = f"CHARACTER CONSISTENCY BLOCK:\n{fixed_character}\n\n{result}"
        self.prompt.setPlainText(result)
        self.log_requested.emit("AI Video: da tao prompt video nhieu scene.")

    def generation_payload(self) -> dict:
        """Collect the current form state for a VideoGenerationRequest."""
        prompt = self.prompt.toPlainText().strip() or self.topic.text().strip()
        mode_label = self.mode.currentText()
        return {
            "prompt": prompt,
            "mode": MODE_LABEL_TO_REQUEST.get(mode_label, "text_to_video"),
            "mode_label": mode_label,
            "provider": self.provider.currentText(),
            "scenes": self.scenes.value(),
            "duration_seconds": self.duration.value(),
            "ratio": self.ratio.currentText(),
        }

    def set_busy(self, busy: bool, message: str = "") -> None:
        for button in self.buttons.values():
            button.setEnabled(not busy)
        if message:
            self.status_label.setText(message)

    def set_progress(self, percent: int, message: str = "") -> None:
        self.progress.setValue(max(0, min(100, int(percent))))
        if message:
            self.status_label.setText(message)

    def append_log(self, message: str) -> None:
        self.result_view.appendPlainText(message)

    def set_generation_result(
        self, output_dir: str, output_paths: list[str], *, status: str = "", message: str = ""
    ) -> None:
        self.output_dir = output_dir or ""
        self.output_paths = list(output_paths or [])
        lines = [f"Trạng thái: {status or 'unknown'}"]
        if output_dir:
            lines.append(f"Thư mục output: {output_dir}")
        for path in self.output_paths:
            lines.append(f"- {path}")
        if message:
            lines.append(message)
        self.result_view.setPlainText("\n".join(lines))

    def set_merged_output(self, output_path: str) -> None:
        self.merged_output = output_path or ""
        if output_path:
            self.append_log(f"Đã ghép scene -> {output_path}")

    def set_character_payload(self, payload: dict) -> None:
        self.character_payload = dict(payload or {})
        name = str(self.character_payload.get("name") or self.character_payload.get("character_id") or "")
        self.character_label.setText(name)
        block = str(self.character_payload.get("prompt_block") or "")
        if block:
            existing = self.prompt.toPlainText().strip()
            prefix = f"CHARACTER CONSISTENCY BLOCK:\n{block}"
            self.prompt.setPlainText(prefix if not existing else f"{prefix}\n\n{existing}")
        self.log_requested.emit(f"AI Video: da nhan character consistency {name}.")

    def set_trend_payload(self, payload: dict) -> None:
        title = str(payload.get("new_topic") or payload.get("title") or "")
        if title:
            self.topic.setText(title)
        prompt = str(payload.get("prompt") or payload.get("generated_prompt") or payload.get("generated_text") or "")
        if prompt:
            self.prompt.setPlainText(prompt)
        self.log_requested.emit(f"AI Video: da nhan trend prompt {title}.")

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self.mode.currentText(),
                self.provider.currentText(),
                f"{self.scenes.value()} scene",
                f"{self.duration.value()}s/scene",
                self.ratio.currentText(),
            ]
        )
