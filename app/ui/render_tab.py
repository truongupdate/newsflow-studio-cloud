from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QSpinBox,
)

from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.ui.base_tab import BaseTab


class RenderTab(BaseTab):
    video_selected = Signal(str)
    voice_selected = Signal(str)
    subtitle_selected = Signal(str)
    output_folder_selected = Signal(str)
    watermark_selected = Signal(str)
    intro_selected = Signal(str)
    outro_selected = Signal(str)
    render_preview_requested = Signal()
    render_full_requested = Signal()
    sync_check_requested = Signal()
    blur_preview_requested = Signal()
    cancel_requested = Signal()
    open_file_requested = Signal()
    open_folder_requested = Signal()
    load_blur_requested = Signal()
    load_last_job_requested = Signal()

    def __init__(self):
        super().__init__(
            "Render", "Ghép video, voice, phụ đề, blur phụ đề cũ, chỉnh tỷ lệ và xuất MP4 thật bằng FFmpeg."
        )
        self.current_video_path = ""
        self.voice_path = ""
        self.subtitle_path = ""
        self.output_folder = ""
        self.output_path = ""
        self.watermark_path = ""
        self.intro_path = ""
        self.outro_path = ""

        self._build_input_panel()
        self._build_video_panel()
        self._build_audio_panel()
        self._build_subtitle_blur_panel()
        self._build_watermark_panel()
        self._build_action_panel()
        self.update_config_summary()

    def _build_input_panel(self) -> None:
        _frame, layout = self.panel("Input / Output")
        self.video_label = QLabel("Video nguồn: chưa chọn")
        self.video_label.setWordWrap(True)
        self.voice_label = QLabel("Voice-over: chưa chọn")
        self.voice_label.setWordWrap(True)
        self.subtitle_label = QLabel("Subtitle: chưa chọn")
        self.subtitle_label.setWordWrap(True)
        self.output_label = QLabel("Output folder: chưa chọn")
        self.output_label.setWordWrap(True)
        for label in (self.video_label, self.voice_label, self.subtitle_label, self.output_label):
            layout.addWidget(label)
        row, buttons = self.button_row(
            [
                ("video", "Chọn video nguồn"),
                ("voice", "Chọn voice-over"),
                ("subtitle", "Chọn SRT/ASS"),
                ("folder", "Chọn output folder"),
                ("last", "Load job gần nhất"),
            ]
        )
        layout.addLayout(row)
        buttons["video"].clicked.connect(self.choose_video)
        buttons["voice"].clicked.connect(self.choose_voice)
        buttons["subtitle"].clicked.connect(self.choose_subtitle)
        buttons["folder"].clicked.connect(self.choose_output_folder)
        buttons["last"].clicked.connect(self.load_last_job_requested.emit)

        _output_frame, output_layout = self.config_panel("Output", "Output")
        form = QFormLayout()
        self.output_name = QLineEdit()
        self.output_name.setPlaceholderText("final_video.mp4")
        form.addRow("Tên file output", self.output_name)
        output_layout.addLayout(form)
        self.input_buttons = buttons

    def _build_video_panel(self) -> None:
        _frame, layout = self.config_panel("Video", "Tùy chọn video")
        form = QFormLayout()
        self.ratio = QComboBox()
        self.ratio.addItem("Giữ nguyên", "source")
        self.ratio.addItem("16:9 YouTube", "16:9")
        self.ratio.addItem("9:16 Shorts/TikTok", "9:16")
        self.ratio.addItem("1:1", "1:1")
        self.resolution = QComboBox()
        self.resolution.addItem("Giữ nguyên", "source")
        self.resolution.addItem("720p", "720p")
        self.resolution.addItem("1080p", "1080p")
        self.resolution.addItem("1440p", "1440p")
        self.fps = QComboBox()
        self.fps.addItem("Giữ nguyên", 0)
        self.fps.addItem("24", 24)
        self.fps.addItem("30", 30)
        self.fps.addItem("60", 60)
        # Mac dinh 30fps: chuan TikTok/Shorts, muot va dong bo voi cac luong
        # storytelling/storyboard/recap (von da 30fps). Index 2 = muc "30".
        self.fps.setCurrentIndex(2)
        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])
        self.video_bitrate = QLineEdit()
        self.video_bitrate.setPlaceholderText("Để trống dùng CRF/CQ, ví dụ 6000k")
        self.audio_bitrate = QLineEdit("192k")
        self.ffmpeg_preset = QComboBox()
        self.ffmpeg_preset.addItems(["ultrafast", "fast", "medium", "slow"])
        self.ffmpeg_preset.setCurrentText("medium")
        self.export_quality = QComboBox()
        self.export_quality.addItem("Nhanh", "fast")
        self.export_quality.addItem("Cân bằng", "balanced")
        self.export_quality.addItem("Chất lượng cao", "quality")
        self.export_quality.setCurrentIndex(1)
        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(20)
        form.addRow("Tỷ lệ", self.ratio)
        form.addRow("Resolution", self.resolution)
        form.addRow("FPS", self.fps)
        form.addRow("Encoder", self.encoder)
        form.addRow("Bitrate video", self.video_bitrate)
        form.addRow("Bitrate audio", self.audio_bitrate)
        form.addRow("Chất lượng xuất", self.export_quality)
        form.addRow("Preset FFmpeg", self.ffmpeg_preset)
        form.addRow("CRF / CQ", self.crf)
        layout.addLayout(form)

    def _build_audio_panel(self) -> None:
        _frame, layout = self.config_panel("Audio", "Audio")
        form = QFormLayout()
        self.source_audio_mode = QComboBox()
        self.source_audio_mode.addItem("Giữ nguyên âm gốc", "keep")
        self.source_audio_mode.addItem("Giảm volume âm gốc", "volume")
        self.source_audio_mode.addItem("Tắt âm gốc", "mute")
        self.source_audio_mode.addItem("Mix âm gốc với voice mới", "mix")
        self.source_audio_volume = QSpinBox()
        self.source_audio_volume.setRange(0, 200)
        self.source_audio_volume.setValue(25)
        self.source_audio_volume.setSuffix("%")
        self.use_voice = QCheckBox("Chèn voice mới")
        self.align_voice = QCheckBox("Căn voice với video từ đầu timeline")
        self.align_voice.setChecked(True)
        self.freeze_if_voice_longer = QCheckBox("Nếu voice dài hơn video thì kéo dài video bằng freeze frame")
        self.pad_voice_silence = QCheckBox("Nếu voice ngắn hơn thì thêm silence cuối")
        self.pad_voice_silence.setChecked(True)
        form.addRow("Âm thanh gốc", self.source_audio_mode)
        form.addRow("Volume âm gốc", self.source_audio_volume)
        form.addRow("", self.use_voice)
        form.addRow("", self.align_voice)
        form.addRow("", self.freeze_if_voice_longer)
        form.addRow("", self.pad_voice_silence)
        layout.addLayout(form)

    def _build_subtitle_blur_panel(self) -> None:
        _frame, layout = self.config_panel("Subtitle", "Subtitle / Blur phụ đề cũ")
        form = QFormLayout()
        self.burn_subtitle = QCheckBox("Đốt subtitle vào video")
        self.blur_old = QCheckBox("Áp dụng blur/box/crop phụ đề cũ")
        self.blur_x = QSpinBox()
        self.blur_y = QSpinBox()
        self.blur_w = QSpinBox()
        self.blur_h = QSpinBox()
        for spin in (self.blur_x, self.blur_y, self.blur_w, self.blur_h):
            spin.setRange(0, 10000)
        self.blur_x.setValue(0)
        self.blur_y.setValue(850)
        self.blur_w.setValue(1920)
        self.blur_h.setValue(230)
        self.blur_strength = QSpinBox()
        self.blur_strength.setRange(1, 40)
        self.blur_strength.setValue(12)
        self.ocr_mask_enabled = QCheckBox("Dò chữ lạ và blur đúng vị trí")
        self.ocr_mask_enabled.setChecked(True)
        self.ocr_target_language = _ocr_language_combo()
        self.ocr_sample_count = QSpinBox()
        self.ocr_sample_count.setRange(1, 12)
        self.ocr_sample_count.setValue(6)
        self.ocr_scan_every_frame = QCheckBox("Quét OCR toàn bộ frame (rất chậm)")
        self.ocr_scan_every_frame.setChecked(False)
        self.ocr_min_confidence = QSpinBox()
        self.ocr_min_confidence.setRange(10, 95)
        self.ocr_min_confidence.setValue(45)
        self.ocr_min_confidence.setSuffix("%")
        self.ocr_tesseract_path = QLineEdit()
        self.ocr_tesseract_path.setPlaceholderText(
            "Để trống dùng PATH/config, ví dụ C:\\Program Files\\Tesseract-OCR\\tesseract.exe"
        )
        self.box_enabled = QCheckBox("Che bằng box màu")
        self.crop_enabled = QCheckBox("Crop vùng phụ đề cũ")
        self.box_opacity = QSpinBox()
        self.box_opacity.setRange(0, 100)
        self.box_opacity.setValue(78)
        self.box_opacity.setSuffix("%")
        form.addRow("", self.burn_subtitle)
        form.addRow("", self.blur_old)
        form.addRow("", self.ocr_mask_enabled)
        form.addRow("Blur X", self.blur_x)
        form.addRow("Blur Y", self.blur_y)
        form.addRow("Blur width", self.blur_w)
        form.addRow("Blur height", self.blur_h)
        form.addRow("Blur strength", self.blur_strength)
        form.addRow("Ngôn ngữ OCR", self.ocr_target_language)
        form.addRow("Số frame OCR", self.ocr_sample_count)
        form.addRow("Ngưỡng OCR", self.ocr_min_confidence)
        form.addRow("", self.ocr_scan_every_frame)
        form.addRow("Tesseract path", self.ocr_tesseract_path)
        form.addRow("", self.box_enabled)
        form.addRow("", self.crop_enabled)
        form.addRow("Box opacity", self.box_opacity)
        layout.addLayout(form)
        row, buttons = self.button_row([("load_blur", "Lấy blur từ Subtitle Style / Blur")])
        layout.addLayout(row)
        buttons["load_blur"].clicked.connect(self.load_blur_requested.emit)

    def _build_watermark_panel(self) -> None:
        _frame, layout = self.config_panel("Output", "Watermark / Intro / Outro")
        self.use_watermark = QCheckBox("Bật watermark cá nhân")
        layout.addWidget(self.use_watermark)
        self.watermark_label = QLabel("Watermark: chưa chọn")
        self.watermark_label.setWordWrap(True)
        self.intro_label = QLabel("Intro: chưa chọn")
        self.intro_label.setWordWrap(True)
        self.outro_label = QLabel("Outro: chưa chọn")
        self.outro_label.setWordWrap(True)
        layout.addWidget(self.watermark_label)
        layout.addWidget(self.intro_label)
        layout.addWidget(self.outro_label)
        form = QFormLayout()
        self.watermark_position = QComboBox()
        for label, value in [
            ("Góc trên trái", "top-left"),
            ("Góc trên phải", "top-right"),
            ("Góc dưới trái", "bottom-left"),
            ("Góc dưới phải", "bottom-right"),
            ("Giữa", "center"),
        ]:
            self.watermark_position.addItem(label, value)
        self.watermark_position.setCurrentIndex(3)
        form.addRow("Vị trí watermark", self.watermark_position)
        layout.addLayout(form)
        row, buttons = self.button_row(
            [("watermark", "Chọn ảnh watermark"), ("intro", "Chọn intro"), ("outro", "Chọn outro")]
        )
        layout.addLayout(row)
        buttons["watermark"].clicked.connect(self.choose_watermark)
        buttons["intro"].clicked.connect(self.choose_intro)
        buttons["outro"].clicked.connect(self.choose_outro)

    def _build_action_panel(self) -> None:
        _frame, layout = self.panel("Render")
        row, buttons = self.button_row(
            [
                ("preview", "Render thử 10 giây"),
                ("sync_check", "Kiểm tra lỗi đồng bộ"),
                ("blur_preview", "Preview trước/sau"),
                ("render", "Render MP4"),
                ("cancel", "Cancel render"),
                ("open_file", "Mở file"),
                ("open_folder", "Mở output folder"),
            ]
        )
        layout.addLayout(row)
        buttons["preview"].clicked.connect(self.render_preview_requested.emit)
        buttons["sync_check"].clicked.connect(self.sync_check_requested.emit)
        buttons["blur_preview"].clicked.connect(self.blur_preview_requested.emit)
        buttons["render"].clicked.connect(self.render_full_requested.emit)
        buttons["cancel"].clicked.connect(self.cancel_requested.emit)
        buttons["open_file"].clicked.connect(self.open_file_requested.emit)
        buttons["open_folder"].clicked.connect(self.open_folder_requested.emit)
        buttons["cancel"].setEnabled(False)
        self.action_buttons = buttons
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self.status_label = QLabel("Chưa render")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.ffmpeg_log = QPlainTextEdit()
        self.ffmpeg_log.setReadOnly(True)
        self.ffmpeg_log.setMinimumHeight(180)
        self.ffmpeg_log.setPlaceholderText("Log FFmpeg rút gọn")
        layout.addWidget(self.ffmpeg_log)

    def choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video nguồn", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.video_selected.emit(path)

    def choose_voice(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn audio voice-over", "", "Audio (*.wav *.mp3 *.m4a *.aac *.flac);;All files (*.*)"
        )
        if path:
            self.voice_selected.emit(path)

    def choose_subtitle(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn subtitle", "", "Subtitle (*.srt *.ass *.ssa);;All files (*.*)"
        )
        if path:
            self.subtitle_selected.emit(path)

    def choose_output_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Chọn output folder")
        if path:
            self.output_folder_selected.emit(path)

    def choose_watermark(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn ảnh watermark", "", "Image (*.png *.jpg *.jpeg *.webp);;All files (*.*)"
        )
        if path:
            self.watermark_selected.emit(path)

    def choose_intro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video intro", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.intro_selected.emit(path)

    def choose_outro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video outro", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.outro_selected.emit(path)

    def set_source_video(self, path: str) -> None:
        previous = self.current_video_path
        previous_default = f"{safe_render_name(previous)}_final.mp4" if previous else ""
        changed = (path or "") != previous
        self.current_video_path = path or ""
        self.video_label.setText(f"Video nguồn: {path}" if path else "Video nguồn: chưa chọn")
        if changed:
            self.set_voice_path("")
            self.set_subtitle_path("")
            self.output_path = ""
            self.ffmpeg_log.clear()
            self.progress.setValue(0)
            self.status_label.setText("Chưa render")
        current_name = self.output_name.text().strip()
        if path and (not current_name or current_name == previous_default):
            self.output_name.setText(f"{safe_render_name(path)}_final.mp4")

    def set_voice_path(self, path: str) -> None:
        self.voice_path = path or ""
        self.voice_label.setText(f"Voice-over: {path}" if path else "Voice-over: chưa chọn")
        if path:
            self.use_voice.setChecked(True)
            if self.source_audio_mode.currentData() == "keep":
                self.source_audio_mode.setCurrentIndex(self.source_audio_mode.findData("mix"))

    def set_subtitle_path(self, path: str) -> None:
        self.subtitle_path = path or ""
        self.subtitle_label.setText(f"Subtitle: {path}" if path else "Subtitle: chưa chọn")
        if path:
            self.burn_subtitle.setChecked(True)

    def set_output_folder(self, path: str) -> None:
        self.output_folder = path or ""
        self.output_label.setText(f"Output folder: {path}" if path else "Output folder: chưa chọn")

    def set_watermark_path(self, path: str) -> None:
        self.watermark_path = path or ""
        self.watermark_label.setText(f"Watermark: {path}" if path else "Watermark: chưa chọn")
        if path:
            self.use_watermark.setChecked(True)

    def set_intro_path(self, path: str) -> None:
        self.intro_path = path or ""
        self.intro_label.setText(f"Intro: {path}" if path else "Intro: chưa chọn")

    def set_outro_path(self, path: str) -> None:
        self.outro_path = path or ""
        self.outro_label.setText(f"Outro: {path}" if path else "Outro: chưa chọn")

    def set_blur_options(self, options: SubtitleCleanOptions) -> None:
        self.blur_x.setValue(options.x)
        self.blur_y.setValue(options.y)
        self.blur_w.setValue(options.width)
        self.blur_h.setValue(options.height)
        self.blur_strength.setValue(options.blur_strength)
        self.blur_old.setChecked(options.any_enabled())
        self.box_enabled.setChecked(options.box_enabled)
        self.crop_enabled.setChecked(options.crop_enabled)
        self.box_opacity.setValue(options.box_opacity)

    def clean_options(self) -> SubtitleCleanOptions:
        return SubtitleCleanOptions(
            x=self.blur_x.value(),
            y=self.blur_y.value(),
            width=self.blur_w.value(),
            height=self.blur_h.value(),
            blur_enabled=self.blur_old.isChecked(),
            blur_strength=self.blur_strength.value(),
            box_enabled=self.box_enabled.isChecked(),
            box_opacity=self.box_opacity.value(),
            crop_enabled=self.crop_enabled.isChecked(),
        )

    def options_payload(self) -> dict:
        return {
            "ratio": str(self.ratio.currentData() or "source"),
            "resolution": str(self.resolution.currentData() or "source"),
            "fps": int(self.fps.currentData() or 0),
            "encoder": self.encoder.currentText(),
            "video_bitrate": self.video_bitrate.text().strip(),
            "audio_bitrate": self.audio_bitrate.text().strip() or "192k",
            "export_quality": str(self.export_quality.currentData() or "balanced"),
            "ffmpeg_preset": self.ffmpeg_preset.currentText(),
            "crf": self.crf.value(),
            "source_audio_mode": str(self.source_audio_mode.currentData() or "keep"),
            "source_audio_volume": self.source_audio_volume.value() / 100.0,
            "use_voice": self.use_voice.isChecked(),
            "voice_align": self.align_voice.isChecked(),
            "freeze_if_voice_longer": self.freeze_if_voice_longer.isChecked(),
            "pad_voice_silence": self.pad_voice_silence.isChecked(),
            "burn_subtitle": self.burn_subtitle.isChecked(),
            "blur_enabled": self.blur_old.isChecked() or self.ocr_mask_enabled.isChecked(),
            "manual_blur_enabled": self.blur_old.isChecked(),
            "ocr_mask_enabled": self.ocr_mask_enabled.isChecked(),
            "ocr_target_language": str(self.ocr_target_language.currentData() or "").strip(),
            "ocr_sample_count": int(self.ocr_sample_count.value()),
            "ocr_scan_every_frame": self.ocr_scan_every_frame.isChecked(),
            "ocr_min_confidence": float(self.ocr_min_confidence.value()),
            "ocr_blur_strength": int(self.blur_strength.value()),
            "ocr_tesseract_path": self.ocr_tesseract_path.text().strip(),
            "watermark_enabled": self.use_watermark.isChecked(),
            "watermark_position": str(self.watermark_position.currentData() or "bottom-right"),
            "output_name": self.output_name.text().strip(),
        }

    def resolved_output_path(self, fallback_folder: str, preview: bool = False) -> str:
        folder = Path(self.output_folder or fallback_folder)
        name = self.output_name.text().strip() or f"{safe_render_name(self.current_video_path)}_final.mp4"
        if not name.lower().endswith(".mp4"):
            name += ".mp4"
        if preview:
            stem = Path(name).stem
            name = f"{stem}_preview10s.mp4"
        return str(folder / name)

    def set_progress(self, value: int, message: str) -> None:
        self.progress.setValue(max(0, min(100, int(value))))
        self.status_label.setText(message)

    def append_ffmpeg_log(self, line: str) -> None:
        self.ffmpeg_log.appendPlainText(line)

    def set_result(self, output_path: str, detail: str = "") -> None:
        if output_path:
            self.output_path = output_path
        self.status_label.setText(detail or (f"Đã render: {output_path}" if output_path else "Chưa render"))

    def set_busy(self, busy: bool, message: str = "") -> None:
        for group in (self.input_buttons, self.action_buttons):
            for key, button in group.items():
                if key == "cancel":
                    button.setEnabled(busy)
                else:
                    button.setEnabled(not busy)
        if message:
            self.status_label.setText(message)

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                str(self.ratio.currentData() or "source"),
                self.resolution.currentText(),
                self.export_quality.currentText(),
                self.ffmpeg_preset.currentText(),
                f"CRF {self.crf.value()}",
                str(self.source_audio_mode.currentText()),
                "Burn subtitle" if self.burn_subtitle.isChecked() else "No subtitle",
                "OCR blur" if self.ocr_mask_enabled.isChecked() else "No OCR blur",
            ]
        )


def safe_render_name(source_path: str, fallback: str = "render") -> str:
    stem = Path(source_path).stem if source_path else fallback
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in stem).strip("_")
    return safe or fallback


def _ocr_language_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Theo ngôn ngữ đầu ra", "")
    combo.addItem("Tiếng Việt", "vi")
    combo.addItem("English", "en")
    combo.addItem("Japanese", "ja")
    combo.addItem("Korean", "ko")
    combo.addItem("Chinese", "zh")
    combo.addItem("Thai", "th")
    combo.addItem("French", "fr")
    combo.addItem("Spanish", "es")
    combo.addItem("Arabic", "ar")
    combo.addItem("Indonesian", "id")
    return combo
