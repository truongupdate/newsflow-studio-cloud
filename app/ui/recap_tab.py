from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.media_probe import MediaInfo
from app.core.recap_cutter import RecapSegment, TranscriptChunk
from app.core.subtitle import SubtitleDocument, ms_to_srt_time, srt_time_to_ms
from app.ui.base_tab import BaseTab


class RecapTab(BaseTab):
    video_selected = Signal(str)
    transcript_selected = Signal(str)
    generate_transcript_requested = Signal()
    auto_recap_requested = Signal()
    ai_recap_requested = Signal()
    segment_preset_requested = Signal(str)
    cut_segments_requested = Signal()
    render_recap_requested = Signal()
    rewrite_script_requested = Signal(str)
    create_srt_from_script_requested = Signal()
    open_output_requested = Signal()
    storytelling_single_requested = Signal()
    storytelling_batch_requested = Signal()
    storytelling_pause_requested = Signal()
    storytelling_resume_requested = Signal()
    storytelling_cancel_requested = Signal()
    storytelling_play_requested = Signal()

    def __init__(self):
        super().__init__("Tạo video review/recap", "Chọn video ở trên, chọn chế độ, rồi bấm Tạo video.")
        self.current_video_path = ""
        self.current_transcript_path = ""
        self.media_info: MediaInfo | None = None
        self.document = SubtitleDocument()
        self.chunks: list[TranscriptChunk] = []
        self.output_folder = ""
        self.save_config_button.setVisible(False)
        self._build_input_panel()
        self._build_ai_panel()
        self._build_storytelling_panel()
        self._build_segment_panel()
        self._build_script_panel()
        self._build_output_panel()
        self._on_mode_changed(self.preset.currentText())
        self.update_config_summary()

    def _build_input_panel(self) -> None:
        _frame, layout = self.panel("Video")
        self.video_label = QLabel("Video: chưa chọn")
        self.video_label.setWordWrap(True)
        self.video_info_label = QLabel("Duration: chưa đọc")
        self.video_info_label.setWordWrap(True)
        self.transcript_label = QLabel("Transcript/SRT: chưa chọn")
        self.transcript_label.setWordWrap(True)
        layout.addWidget(self.video_label)
        layout.addWidget(self.video_info_label)
        row, buttons = self.button_row(
            [
                ("video", "Chọn video"),
                ("srt", "Chọn transcript/SRT"),
                ("stt", "Tạo transcript bằng STT"),
            ]
        )
        buttons["video"].clicked.connect(self.choose_video)
        buttons["srt"].clicked.connect(self.choose_transcript)
        buttons["stt"].clicked.connect(self.generate_transcript_requested.emit)
        for button in buttons.values():
            button.setVisible(False)
        self.input_buttons = buttons

        self.timeline_table = QTableWidget(0, 4)
        self.timeline_table.setHorizontalHeaderLabels(["#", "Start", "End", "Subtitle / Transcript"])
        self.timeline_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.timeline_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.timeline_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.timeline_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.timeline_table.setMinimumHeight(180)
        self.timeline_table.setVisible(False)
        self.transcript_label.setVisible(False)

    def _build_ai_panel(self) -> None:
        _frame, layout = self.panel("Chọn chế độ")
        form = QFormLayout()
        self.preset = QComboBox()
        self.preset.setMaxVisibleItems(20)
        for label in [
            "Review phim",
            "Review anime",
            "Kể chuyện",
            "Tóm tắt video dài",
            "Video giáo dục",
            "Video lịch sử",
            "Video sinh tồn",
            "Video tâm lý học",
            "Video vũ trụ",
            "Video thảm hoạ tự nhiên",
            "Video chiến tranh",
            "Video không thoại",
        ]:
            self.preset.addItem(label)
        self.preset.currentTextChanged.connect(self._on_mode_changed)
        self.chunk_minutes = QSpinBox()
        self.chunk_minutes.setRange(3, 10)
        self.chunk_minutes.setValue(5)
        self.target_minutes = QSpinBox()
        self.target_minutes.setRange(1, 60)
        self.target_minutes.setValue(10)
        self.auto_target_minutes = QCheckBox("Tự tính độ dài recap theo video")
        self.auto_target_minutes.setChecked(True)
        self.include_cta = QCheckBox("Thêm CTA cuối video")
        self.include_cta.setChecked(True)
        form.addRow("Chế độ", self.preset)
        layout.addLayout(form)
        _config_frame, config_layout = self.config_panel("Review", "Thông số review / recap")
        config_form = QFormLayout()
        config_form.addRow("Chunk phút", self.chunk_minutes)
        config_form.addRow("Độ dài mục tiêu", self.target_minutes)
        config_form.addRow("", self.auto_target_minutes)
        config_form.addRow("", self.include_cta)
        config_layout.addLayout(config_form)
        self.mode_description = QLabel("")
        self.mode_description.setObjectName("modeDescription")
        self.mode_description.setWordWrap(True)
        layout.addWidget(self.mode_description)
        row, buttons = self.button_row([("auto", "Tạo video"), ("ai", "AI tóm tắt + chọn cảnh")])
        layout.addLayout(row)
        buttons["auto"].clicked.connect(self.auto_recap_requested.emit)
        buttons["ai"].clicked.connect(self.ai_recap_requested.emit)
        buttons["auto"].setObjectName("primaryButton")
        buttons["auto"].setMinimumHeight(48)
        buttons["ai"].setVisible(False)
        self.ai_buttons = buttons

        self.chunk_view = QPlainTextEdit()
        self.chunk_view.setReadOnly(True)
        self.chunk_view.setMinimumHeight(120)
        self.chunk_view.setPlaceholderText("Tóm tắt từng chunk sẽ hiển thị ở đây")
        self.chunk_view.setVisible(False)
        self._update_mode_description(self.preset.currentText())

    def _build_storytelling_panel(self) -> None:
        self.storytelling_panel, layout = self.panel("Kể chuyện")
        self.story_video_paths: list[str] = []
        self.story_image_paths: list[str] = []
        self.story_batch_video_paths: list[str] = []
        self.story_batch_image_paths: list[str] = []
        self.story_batch_image_folders: list[str] = []
        self.story_batch_audio_paths: list[str] = []
        self.story_batch_music_paths: list[str] = []
        self.story_batch_csv_path = ""

        mode_row = QHBoxLayout()
        self.story_single_radio = QRadioButton("Tạo 1 video")
        self.story_batch_radio = QRadioButton("Tạo hàng loạt video")
        self.story_single_radio.setChecked(True)
        mode_row.addWidget(QLabel("Kiểu tạo video:"))
        mode_row.addWidget(self.story_single_radio)
        mode_row.addWidget(self.story_batch_radio)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        self.story_stack = QStackedWidget()
        self.story_stack.addWidget(self._story_single_widget())
        self.story_stack.addWidget(self._story_batch_widget())
        layout.addWidget(self.story_stack)
        self.story_single_radio.toggled.connect(lambda checked: self.story_stack.setCurrentIndex(0 if checked else 1))
        self.storytelling_panel.setVisible(False)

    def _story_single_widget(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.story_text = QPlainTextEdit()
        self.story_text.setMinimumHeight(180)
        self.story_text.setPlaceholderText("Nhập nội dung câu chuyện bạn muốn tạo thành video...")
        self.story_text.textChanged.connect(self._update_story_stats)
        layout.addWidget(self.story_text)
        row, buttons = self.button_row(
            [
                ("paste", "Dán văn bản"),
                ("clear", "Xóa nội dung"),
                ("split", "Chia đoạn tự động"),
                ("optimize", "Tối ưu văn bản nếu project có AI"),
            ]
        )
        buttons["paste"].clicked.connect(lambda: self.story_text.insertPlainText(QApplication.clipboard().text()))
        buttons["clear"].clicked.connect(self.story_text.clear)
        buttons["split"].clicked.connect(self._split_story_paragraphs)
        buttons["optimize"].clicked.connect(
            lambda: self.output_log.appendPlainText(
                "Tối ưu văn bản sẽ dùng AI provider hiện có khi bật trong workflow."
            )
        )
        layout.addLayout(row)
        self.story_stats_label = QLabel("0 ký tự | 0 từ | 0 đoạn | Ước tính 0 giây giọng đọc")
        self.story_stats_label.setWordWrap(True)
        layout.addWidget(self.story_stats_label)

        background_form = QFormLayout()
        self.story_video_label = QLabel("Chưa chọn video nền")
        self.story_image_label = QLabel("Chưa chọn ảnh")
        self.story_image_folder = QLineEdit()
        self.story_video_label.setWordWrap(True)
        self.story_image_label.setWordWrap(True)
        self.story_image_duration = QDoubleSpinBox()
        self.story_image_duration.setRange(0.8, 30.0)
        self.story_image_duration.setSingleStep(0.5)
        self.story_image_duration.setValue(4.0)
        self.story_image_effect = QComboBox()
        for label, value in [
            ("Không hiệu ứng", "none"),
            ("Fade", "fade"),
            ("Zoom in nhẹ", "zoom_in"),
            ("Zoom out nhẹ", "zoom_out"),
            ("Pan left", "pan_left"),
            ("Pan right", "pan_right"),
            ("Ken Burns", "ken_burns"),
            ("Random effect", "random"),
        ]:
            self.story_image_effect.addItem(label, value)
        background_form.addRow("Video nền", self.story_video_label)
        background_form.addRow("Ảnh nền", self.story_image_label)
        background_form.addRow("Thư mục ảnh", self.story_image_folder)
        background_form.addRow("Thời lượng mỗi ảnh", self.story_image_duration)
        background_form.addRow("Hiệu ứng ảnh", self.story_image_effect)
        layout.addLayout(background_form)
        row, buttons = self.button_row(
            [
                ("video", "Chọn 1 video nền"),
                ("image", "Chọn 1 ảnh nền"),
                ("images", "Chọn nhiều ảnh"),
                ("folder", "Chọn thư mục ảnh"),
                ("clear", "Xóa nền"),
            ]
        )
        buttons["video"].clicked.connect(self.choose_story_video)
        buttons["image"].clicked.connect(lambda: self.choose_story_images(single=True))
        buttons["images"].clicked.connect(lambda: self.choose_story_images(single=False))
        buttons["folder"].clicked.connect(self.choose_story_image_folder)
        buttons["clear"].clicked.connect(self.clear_story_background)
        layout.addLayout(row)

        audio_form = QFormLayout()
        self.story_audio_mode = QComboBox()
        self.story_audio_mode.addItem("Tự tạo giọng đọc từ văn bản", "tts")
        self.story_audio_mode.addItem("Dùng file âm thanh có sẵn", "file")
        self.story_tts_provider = QComboBox()
        self.story_tts_provider.addItems(
            ["Theo giọng đã chọn", "Edge TTS", "Piper local", "System voice (pyttsx3)", "Custom TTS API"]
        )
        from app.ui.voice_presets import VoicePresetComboBox

        self.story_tts_voice = VoicePresetComboBox("edge:vi-VN-NamMinhNeural")
        self.story_tts_language = QComboBox()
        self.story_tts_language.addItems(["vi", "en", "ja", "ko", "zh", "th", "id", "fr", "de", "es"])
        self.story_tts_gender = QComboBox()
        self.story_tts_gender.addItems(["Theo giọng", "Nam", "Nữ"])
        self.story_tts_rate = QLineEdit("+12%")
        self.story_tts_pitch = QLineEdit("+4Hz")
        self.story_voice_volume = QDoubleSpinBox()
        self.story_voice_volume.setRange(0.0, 3.0)
        self.story_voice_volume.setSingleStep(0.05)
        self.story_voice_volume.setValue(1.0)
        self.story_audio_file = QLineEdit()
        audio_form.addRow("Nguồn âm thanh", self.story_audio_mode)
        audio_form.addRow("Engine TTS", self.story_tts_provider)
        audio_form.addRow("Giọng đọc", self.story_tts_voice)
        audio_form.addRow("Ngôn ngữ", self.story_tts_language)
        audio_form.addRow("Nam/Nữ", self.story_tts_gender)
        audio_form.addRow("Tốc độ", self.story_tts_rate)
        audio_form.addRow("Pitch", self.story_tts_pitch)
        audio_form.addRow("Âm lượng voice", self.story_voice_volume)
        audio_form.addRow("File audio", self.story_audio_file)
        layout.addLayout(audio_form)
        row, buttons = self.button_row(
            [("audio", "Chọn file audio"), ("preview", "Nghe thử"), ("test", "Tạo thử audio")]
        )
        buttons["audio"].clicked.connect(self.choose_story_audio)
        buttons["preview"].clicked.connect(
            lambda: self.output_log.appendPlainText("Có thể nghe thử sau khi tạo audio/video kể chuyện.")
        )
        buttons["test"].clicked.connect(self.storytelling_single_requested.emit)
        layout.addLayout(row)

        video_form = QFormLayout()
        self.story_size = QComboBox()
        for label, value in [
            ("9:16 TikTok / Shorts 1080x1920", "1080x1920"),
            ("16:9 YouTube 1920x1080", "1920x1080"),
            ("1:1 Vuông 1080x1080", "1080x1080"),
            ("4:5 Facebook/Reels 1080x1350", "1080x1350"),
            ("Tùy chỉnh", "custom"),
        ]:
            self.story_size.addItem(label, value)
        self.story_width = QSpinBox()
        self.story_width.setRange(240, 7680)
        self.story_width.setValue(1080)
        self.story_height = QSpinBox()
        self.story_height.setRange(240, 7680)
        self.story_height.setValue(1920)
        self.story_fps = QComboBox()
        for fps in [24, 25, 30, 60]:
            self.story_fps.addItem(str(fps), fps)
        self.story_fps.setCurrentIndex(2)
        self.story_quality = QComboBox()
        self.story_quality.addItem("Nhanh", "fast")
        self.story_quality.addItem("Cân bằng", "balanced")
        self.story_quality.addItem("Chất lượng cao", "quality")
        self.story_quality.setCurrentIndex(1)
        self.story_fit_mode = QComboBox()
        self.story_fit_mode.addItem("Crop fill", "crop")
        self.story_fit_mode.addItem("Fit contain", "contain")
        self.story_fit_mode.addItem("Fit contain + nền blur", "blur")
        self.story_fit_mode.addItem("Stretch, có thể méo hình", "stretch")
        video_form.addRow("Kích thước", self.story_size)
        video_form.addRow("Width custom", self.story_width)
        video_form.addRow("Height custom", self.story_height)
        video_form.addRow("FPS", self.story_fps)
        video_form.addRow("Chất lượng", self.story_quality)
        video_form.addRow("Khớp khung hình", self.story_fit_mode)
        layout.addLayout(video_form)

        subtitle_form = QFormLayout()
        self.story_subtitle_enabled = QCheckBox("Bật phụ đề")
        self.story_subtitle_enabled.setChecked(True)
        self.story_srt_file = QLineEdit()
        self.story_subtitle_position = QComboBox()
        self.story_subtitle_position.addItems(["trên", "giữa", "dưới"])
        self.story_subtitle_position.setCurrentIndex(2)
        self.story_subtitle_font_size = QSpinBox()
        self.story_subtitle_font_size.setRange(12, 180)
        self.story_subtitle_font_size.setValue(52)
        self.story_subtitle_color = QLineEdit("#FFFFFF")
        self.story_subtitle_outline_color = QLineEdit("#000000")
        self.story_subtitle_outline_width = QDoubleSpinBox()
        self.story_subtitle_outline_width.setRange(0.0, 12.0)
        self.story_subtitle_outline_width.setValue(3.0)
        self.story_subtitle_background = QCheckBox("Nền phụ đề")
        self.story_subtitle_style = QComboBox()
        self.story_subtitle_style.addItems(
            ["TikTok caption", "YouTube caption", "Minimal", "Story caption", "Karaoke highlight"]
        )
        subtitle_form.addRow("", self.story_subtitle_enabled)
        subtitle_form.addRow("File SRT", self.story_srt_file)
        subtitle_form.addRow("Vị trí", self.story_subtitle_position)
        subtitle_form.addRow("Font size", self.story_subtitle_font_size)
        subtitle_form.addRow("Màu chữ", self.story_subtitle_color)
        subtitle_form.addRow("Màu viền", self.story_subtitle_outline_color)
        subtitle_form.addRow("Độ dày viền", self.story_subtitle_outline_width)
        subtitle_form.addRow("", self.story_subtitle_background)
        subtitle_form.addRow("Style", self.story_subtitle_style)
        layout.addLayout(subtitle_form)
        row, buttons = self.button_row([("srt", "Import SRT")])
        buttons["srt"].clicked.connect(self.choose_story_srt)
        layout.addLayout(row)

        music_form = QFormLayout()
        self.story_music_enabled = QCheckBox("Bật nhạc nền")
        self.story_music_file = QLineEdit()
        self.story_music_volume = QDoubleSpinBox()
        self.story_music_volume.setRange(0.0, 2.0)
        self.story_music_volume.setSingleStep(0.05)
        self.story_music_volume.setValue(0.18)
        self.story_music_duck = QCheckBox("Tự giảm âm lượng nhạc nền khi có giọng đọc")
        self.story_music_duck.setChecked(True)
        music_form.addRow("", self.story_music_enabled)
        music_form.addRow("File nhạc nền", self.story_music_file)
        music_form.addRow("Âm lượng nhạc nền", self.story_music_volume)
        music_form.addRow("", self.story_music_duck)
        layout.addLayout(music_form)
        row, buttons = self.button_row([("music", "Chọn nhạc nền")])
        buttons["music"].clicked.connect(self.choose_story_music)
        layout.addLayout(row)

        row, buttons = self.button_row(
            [
                ("render", "Tạo video kể chuyện"),
                ("open", "Mở thư mục"),
                ("play", "Phát video"),
                ("rerender", "Tạo lại"),
                ("preset", "Lưu preset"),
            ]
        )
        buttons["render"].setObjectName("primaryButton")
        buttons["render"].clicked.connect(self.storytelling_single_requested.emit)
        buttons["open"].clicked.connect(self.open_output_requested.emit)
        buttons["play"].clicked.connect(self.storytelling_play_requested.emit)
        buttons["rerender"].clicked.connect(self.storytelling_single_requested.emit)
        buttons["preset"].clicked.connect(
            lambda: self.output_log.appendPlainText("Đã giữ cấu hình kể chuyện trong tab hiện tại.")
        )
        self.story_single_action_buttons = buttons
        layout.addLayout(row)
        return widget

    def _story_batch_widget(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.story_batch_text = QPlainTextEdit()
        self.story_batch_text.setMinimumHeight(180)
        self.story_batch_text.setPlaceholderText("Nhập nhiều câu chuyện, mỗi video tách bằng dòng ---VIDEO---")
        layout.addWidget(self.story_batch_text)
        row, buttons = self.button_row([("txt", "Import TXT"), ("csv", "Import CSV"), ("excel", "Import Excel")])
        buttons["txt"].clicked.connect(self.import_story_batch_txt)
        buttons["csv"].clicked.connect(self.import_story_batch_csv)
        buttons["excel"].clicked.connect(self.import_story_batch_excel)
        layout.addLayout(row)

        resource_form = QFormLayout()
        self.story_batch_videos_label = QLabel("Chưa chọn video nền")
        self.story_batch_images_label = QLabel("Chưa chọn ảnh")
        self.story_batch_image_folders_label = QLabel("Chưa chọn folder ảnh")
        self.story_batch_audio_label = QLabel("Chưa chọn audio")
        self.story_batch_music_label = QLabel("Chưa chọn nhạc nền")
        for item in (
            self.story_batch_videos_label,
            self.story_batch_images_label,
            self.story_batch_image_folders_label,
            self.story_batch_audio_label,
            self.story_batch_music_label,
        ):
            item.setWordWrap(True)
        resource_form.addRow("Video nền", self.story_batch_videos_label)
        resource_form.addRow("Ảnh", self.story_batch_images_label)
        resource_form.addRow("Folder ảnh", self.story_batch_image_folders_label)
        resource_form.addRow("Audio", self.story_batch_audio_label)
        resource_form.addRow("Music", self.story_batch_music_label)
        layout.addLayout(resource_form)
        row, buttons = self.button_row(
            [
                ("videos", "Chọn nhiều video"),
                ("images", "Chọn nhiều ảnh"),
                ("image_folder", "Chọn folder ảnh"),
                ("audio", "Chọn nhiều audio"),
                ("music", "Chọn nhiều nhạc"),
            ]
        )
        buttons["videos"].clicked.connect(self.choose_story_batch_videos)
        buttons["images"].clicked.connect(self.choose_story_batch_images)
        buttons["image_folder"].clicked.connect(self.choose_story_batch_image_folder)
        buttons["audio"].clicked.connect(self.choose_story_batch_audio)
        buttons["music"].clicked.connect(self.choose_story_batch_music)
        layout.addLayout(row)

        batch_form = QFormLayout()
        self.story_batch_asset_mode = QComboBox()
        self.story_batch_asset_mode.addItems(
            [
                "Dùng lần lượt",
                "Dùng ngẫu nhiên",
                "Mỗi story dùng 1 video tương ứng",
                "Mỗi story dùng 1 folder ảnh tương ứng",
                "Theo CSV/Excel",
                "Trộn video + ảnh ngẫu nhiên",
            ]
        )
        self.story_batch_build_mode = QComboBox()
        self.story_batch_build_mode.addItems(
            [
                "Mỗi chuyện dùng 1 video nền",
                "Mỗi chuyện dùng nhiều ảnh tạo slideshow",
                "Trộn video + ảnh trong cùng 1 video",
                "Random toàn bộ",
                "Theo CSV/Excel",
            ]
        )
        self.story_batch_audio_mode = QComboBox()
        self.story_batch_audio_mode.addItems(["Tự tạo giọng đọc cho từng văn bản", "Dùng danh sách audio có sẵn"])
        self.story_batch_audio_priority = QComboBox()
        self.story_batch_audio_priority.addItems(["Ưu tiên TTS từ text", "Ưu tiên audio có sẵn"])
        self.story_batch_count = QSpinBox()
        self.story_batch_count.setRange(0, 10000)
        self.story_batch_count.setSpecialValueText("Tất cả")
        self.story_batch_output_folder = QLineEdit()
        self.story_batch_prefix = QLineEdit("story")
        self.story_batch_mixed = QCheckBox("Trộn video, ảnh và âm thanh tự động")
        self.story_batch_mixed.setChecked(True)
        self.story_batch_cleanup = QCheckBox("Xóa file tạm sau khi render")
        self.story_batch_workers = QSpinBox()
        self.story_batch_workers.setRange(1, 8)
        self.story_batch_workers.setValue(1)
        batch_form.addRow("Phân phối tài nguyên", self.story_batch_asset_mode)
        batch_form.addRow("Kiểu dựng video hàng loạt", self.story_batch_build_mode)
        batch_form.addRow("Âm thanh hàng loạt", self.story_batch_audio_mode)
        batch_form.addRow("Ưu tiên audio/text", self.story_batch_audio_priority)
        batch_form.addRow("Số lượng video", self.story_batch_count)
        batch_form.addRow("Output folder", self.story_batch_output_folder)
        batch_form.addRow("Prefix tên file", self.story_batch_prefix)
        batch_form.addRow("", self.story_batch_mixed)
        batch_form.addRow("", self.story_batch_cleanup)
        batch_form.addRow("Số luồng render song song", self.story_batch_workers)
        layout.addLayout(batch_form)

        self.story_batch_queue = QTableWidget(0, 10)
        self.story_batch_queue.setHorizontalHeaderLabels(
            [
                "STT",
                "Tên video",
                "Nội dung chuyện",
                "Video nền",
                "Ảnh/thư mục ảnh",
                "Audio",
                "Music",
                "Trạng thái",
                "Tiến trình",
                "Output/Lỗi",
            ]
        )
        self.story_batch_queue.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.story_batch_queue.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.story_batch_queue.horizontalHeader().setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        self.story_batch_queue.setMinimumHeight(240)
        layout.addWidget(self.story_batch_queue)
        row, buttons = self.button_row(
            [
                ("build", "Tạo danh sách video"),
                ("render", "Bắt đầu render hàng loạt"),
                ("pause", "Tạm dừng"),
                ("resume", "Tiếp tục"),
                ("cancel", "Hủy tất cả"),
                ("retry", "Render lại video lỗi"),
                ("clear", "Xóa job hoàn tất"),
                ("open", "Mở thư mục output"),
            ]
        )
        buttons["build"].clicked.connect(self.build_storytelling_batch_queue)
        buttons["render"].clicked.connect(self.storytelling_batch_requested.emit)
        buttons["pause"].clicked.connect(self.storytelling_pause_requested.emit)
        buttons["resume"].clicked.connect(self.storytelling_resume_requested.emit)
        buttons["cancel"].clicked.connect(self.storytelling_cancel_requested.emit)
        buttons["retry"].clicked.connect(self.storytelling_batch_requested.emit)
        buttons["clear"].clicked.connect(self.clear_completed_story_jobs)
        buttons["open"].clicked.connect(self.open_output_requested.emit)
        self.story_batch_action_buttons = buttons
        layout.addLayout(row)
        return widget

    def _build_segment_panel(self) -> None:
        self.segment_preset = QComboBox()
        for label in [
            "Giữ đoạn quan trọng",
            "Giữ cảnh hành động",
            "Giữ cảnh có thoại",
            "Giữ cảnh đẹp",
            "Giữ X giây, bỏ Y giây",
            "Cắt theo scene detection",
        ]:
            self.segment_preset.addItem(label)
        self.keep_seconds = QSpinBox()
        self.keep_seconds.setRange(1, 600)
        self.keep_seconds.setValue(12)
        self.skip_seconds = QSpinBox()
        self.skip_seconds.setRange(0, 3600)
        self.skip_seconds.setValue(24)
        self.max_segments = QSpinBox()
        self.max_segments.setRange(1, 300)
        self.max_segments.setValue(45)
        buttons = {
            "apply": QPushButton("Tạo segment theo preset", self),
            "cut": QPushButton("Cắt segment", self),
            "render": QPushButton("Render recap MP4", self),
        }
        buttons["apply"].clicked.connect(lambda: self.segment_preset_requested.emit(self.segment_preset.currentText()))
        buttons["cut"].clicked.connect(self.cut_segments_requested.emit)
        buttons["render"].clicked.connect(self.render_recap_requested.emit)
        for button in buttons.values():
            button.setVisible(False)
        self.segment_buttons = buttons

        self.segment_table = QTableWidget(0, 6)
        self.segment_table.setHorizontalHeaderLabels(["Bật", "Start", "End", "Nội dung cảnh", "Lý do giữ", "Điểm"])
        self.segment_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.segment_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.segment_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.segment_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.segment_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.segment_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.segment_table.setMinimumHeight(220)
        self.segment_table.setVisible(False)

    def _build_script_panel(self) -> None:
        buttons = {
            "rewrite": QPushButton("Viết lại script", self),
            "shorten": QPushButton("Rút gọn script", self),
            "natural": QPushButton("Làm script tự nhiên hơn", self),
            "srt": QPushButton("Tạo SRT từ script", self),
        }
        buttons["rewrite"].clicked.connect(lambda: self.rewrite_script_requested.emit("rewrite"))
        buttons["shorten"].clicked.connect(lambda: self.rewrite_script_requested.emit("shorten"))
        buttons["natural"].clicked.connect(lambda: self.rewrite_script_requested.emit("natural"))
        buttons["srt"].clicked.connect(self.create_srt_from_script_requested.emit)
        for button in buttons.values():
            button.setVisible(False)
        self.script_buttons = buttons
        self.script = QPlainTextEdit()
        self.script.setMinimumHeight(260)
        self.script.setPlaceholderText("Kịch bản voice-over recap. Có thể sửa thủ công trước khi gửi sang TTS.")
        self.script.setVisible(False)

    def _build_output_panel(self) -> None:
        _frame, layout = self.panel("Kết quả")
        self.output_name = QLineEdit()
        self.output_name.setPlaceholderText("Để trống sẽ tự đặt tên recap")
        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])
        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(22)
        self.try_copy = QCheckBox("Ưu tiên concat copy nếu codec tương thích")
        self.try_copy.setChecked(True)
        _config_frame, config_layout = self.config_panel("Output", "Output")
        config_form = QFormLayout()
        config_form.addRow("Tên output", self.output_name)
        config_form.addRow("Encoder", self.encoder)
        config_form.addRow("CRF", self.crf)
        config_form.addRow("", self.try_copy)
        config_layout.addLayout(config_form)
        row, buttons = self.button_row([("open", "Mở thư mục kết quả")])
        layout.addLayout(row)
        buttons["open"].clicked.connect(self.open_output_requested.emit)
        self.output_buttons = buttons
        self.output_log = QPlainTextEdit()
        self.output_log.setReadOnly(True)
        self.output_log.setMinimumHeight(220)
        self.output_log.setPlaceholderText("Kết quả tạo video sẽ hiển thị ở đây")
        layout.addWidget(self.output_log)

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self.preset.currentText(),
                f"{self.target_minutes.value()} phút",
                self.encoder.currentText(),
                f"CRF {self.crf.value()}",
                "Auto độ dài" if self.auto_target_minutes.isChecked() else "Độ dài cố định",
            ]
        )

    def choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video recap", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.video_selected.emit(path)

    def choose_transcript(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn transcript/SRT", "", "Subtitle/Transcript (*.srt *.ass *.txt);;All files (*.*)"
        )
        if path:
            self.transcript_selected.emit(path)

    def set_current_video(self, path: str, media_info: MediaInfo | None = None) -> None:
        self.current_video_path = path or ""
        self.media_info = media_info
        self.video_label.setText(f"Video: {Path(path).name}\n{path}" if path else "Video: chưa chọn")
        if media_info:
            self.video_info_label.setText(
                f"Duration: {media_info.duration:.2f}s | Resolution: {media_info.resolution} | FPS: {media_info.fps or 'unknown'}"
            )
        else:
            self.video_info_label.setText("Duration: chưa đọc")

    def set_document(self, document: SubtitleDocument, source_path: str = "") -> None:
        self.document = document
        self.current_transcript_path = source_path
        label = f"Transcript/SRT: {source_path}" if source_path else f"Transcript/SRT: {len(document.lines)} dòng"
        self.transcript_label.setText(label)
        self.timeline_table.setRowCount(len(document.lines))
        for row, line in enumerate(document.lines):
            values = [
                str(line.index),
                ms_to_srt_time(line.start_ms),
                ms_to_srt_time(line.end_ms),
                line.translation or line.text,
            ]
            for col, value in enumerate(values):
                self.timeline_table.setItem(row, col, QTableWidgetItem(value))

    def clear_video_dependent_state(self) -> None:
        self.current_transcript_path = ""
        self.document = SubtitleDocument()
        self.chunks = []
        self.transcript_label.setText("Transcript/SRT: chưa chọn")
        self.timeline_table.setRowCount(0)
        self.chunk_view.clear()
        self.segment_table.setRowCount(0)
        self.script.clear()
        self.output_log.clear()

    def set_chunks(self, chunks: list[TranscriptChunk]) -> None:
        self.chunks = chunks
        blocks = []
        for chunk in chunks:
            summary = chunk.summary or chunk.text[:350]
            blocks.append(
                f"Chunk {chunk.index}: {ms_to_srt_time(chunk.start_ms)} -> {ms_to_srt_time(chunk.end_ms)}\n{summary}"
            )
        self.chunk_view.setPlainText("\n\n".join(blocks))

    def set_segments(self, segments: list[RecapSegment]) -> None:
        self.segment_table.setRowCount(len(segments))
        for row, segment in enumerate(segments):
            enabled = QTableWidgetItem("")
            enabled.setFlags(enabled.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            enabled.setCheckState(Qt.CheckState.Checked if segment.enabled else Qt.CheckState.Unchecked)
            self.segment_table.setItem(row, 0, enabled)
            values = [
                ms_to_srt_time(segment.start_ms),
                ms_to_srt_time(segment.end_ms),
                segment.text,
                segment.reason,
                str(segment.importance),
            ]
            for col, value in enumerate(values, start=1):
                item = QTableWidgetItem(value)
                if col == 5:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.segment_table.setItem(row, col, item)

    def segments(self) -> list[RecapSegment]:
        segments: list[RecapSegment] = []
        for row in range(self.segment_table.rowCount()):
            try:
                start_ms = srt_time_to_ms(self._cell(row, 1))
                end_ms = srt_time_to_ms(self._cell(row, 2))
            except ValueError as exc:
                raise RuntimeError(f"Timing segment dòng {row + 1} không hợp lệ: {exc}") from exc
            enabled_item = self.segment_table.item(row, 0)
            enabled = enabled_item.checkState() == Qt.CheckState.Checked if enabled_item else True
            importance_text = self._cell(row, 5) or "50"
            try:
                importance = int(float(importance_text))
            except ValueError:
                importance = 50
            segments.append(
                RecapSegment(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=self._cell(row, 3),
                    reason=self._cell(row, 4),
                    importance=max(0, min(100, importance)),
                    enabled=enabled,
                    source="ui",
                )
            )
        return segments

    def options(self) -> dict:
        return {
            "mode": self.preset.currentText(),
            "chunk_minutes": self.chunk_minutes.value(),
            "target_minutes": self.target_minutes.value(),
            "auto_target_minutes": self.auto_target_minutes.isChecked(),
            "include_cta": self.include_cta.isChecked(),
            "segment_preset": self.segment_preset.currentText(),
            "keep_seconds": self.keep_seconds.value(),
            "skip_seconds": self.skip_seconds.value(),
            "max_segments": self.max_segments.value(),
            "output_name": self.output_name.text().strip(),
            "encoder": self.encoder.currentText(),
            "crf": self.crf.value(),
            "try_copy": self.try_copy.isChecked(),
        }

    def _update_mode_description(self, mode: str) -> None:
        descriptions = {
            "Review phim": "Tạo video review theo mạch phim: tự nhận diện lời thoại nếu chưa có SRT, chia nội dung thành đoạn, chọn cảnh quan trọng, rồi ghép thành MP4 recap.",
            "Review anime": "Ưu tiên nhịp nhanh, giữ các đoạn cao trào, thoại then chốt và cảnh cảm xúc để tạo video review anime.",
            "Tóm tắt video dài": "Rút gọn video dài thành bản dễ xem hơn, giữ các ý chính theo thứ tự thời gian.",
            "Video giáo dục": "Giữ các đoạn giải thích, định nghĩa, ví dụ và kết luận để tạo bản tóm tắt học nhanh.",
            "Video lịch sử": "Giữ mốc thời gian, nhân vật, nguyên nhân và kết quả để câu chuyện lịch sử rõ mạch.",
            "Video sinh tồn": "Giữ tình huống nguy hiểm, cách xử lý, bước sinh tồn và kết quả.",
            "Video tâm lý học": "Giữ luận điểm, ví dụ hành vi, nguyên nhân và bài học chính.",
            "Video vũ trụ": "Giữ các khái niệm, số liệu, hiện tượng và phần giải thích dễ hiểu.",
            "Video thảm hoạ tự nhiên": "Giữ bối cảnh, diễn biến, nguyên nhân, thiệt hại và bài học cảnh báo.",
            "Video chiến tranh": "Giữ bối cảnh, lực lượng, diễn biến chính, bước ngoặt và kết quả.",
            "Video không thoại": "Không cần lời thoại. Tool dùng scene detection để chia cảnh, chọn đoạn đại diện rồi ghép thành video recap.",
        }
        self.mode_description.setText(descriptions.get(mode, "Tool sẽ chọn cảnh và ghép video theo chế độ đang chọn."))

    def _on_mode_changed(self, mode: str) -> None:
        self._update_mode_description(mode)
        is_story = mode == "Kể chuyện"
        if is_story:
            self.mode_description.setText(
                "Tạo video kể chuyện từ văn bản, video/ảnh nền, giọng đọc hoặc audio có sẵn, phụ đề và nhạc nền."
            )
        if hasattr(self, "storytelling_panel"):
            self.storytelling_panel.setVisible(is_story)
        if hasattr(self, "ai_buttons"):
            self.ai_buttons["auto"].setVisible(not is_story)
            self.ai_buttons["ai"].setVisible(False)

    def _update_story_stats(self) -> None:
        text = self.story_text.toPlainText()
        words = [word for word in text.split() if word.strip()]
        paragraphs = [part for part in text.splitlines() if part.strip()]
        estimated_seconds = int(round(len(words) / 150 * 60)) if words else 0
        self.story_stats_label.setText(
            f"{len(text)} ký tự | {len(words)} từ | {len(paragraphs)} đoạn | Ước tính {estimated_seconds} giây giọng đọc"
        )

    def _split_story_paragraphs(self) -> None:
        text = " ".join(self.story_text.toPlainText().split())
        if not text:
            return
        parts = [part.strip() for part in text.replace("!", ".").replace("?", ".").split(".") if part.strip()]
        self.story_text.setPlainText(".\n\n".join(parts) + ("." if parts else ""))

    def choose_story_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video nền", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.story_video_paths = [path]
            self.story_video_label.setText(path)

    def choose_story_images(self, *, single: bool) -> None:
        if single:
            path, _ = QFileDialog.getOpenFileName(
                self, "Chọn ảnh nền", "", "Images (*.jpg *.jpeg *.png *.webp *.bmp);;All files (*.*)"
            )
            paths = [path] if path else []
        else:
            paths, _ = QFileDialog.getOpenFileNames(
                self, "Chọn nhiều ảnh", "", "Images (*.jpg *.jpeg *.png *.webp *.bmp);;All files (*.*)"
            )
        if paths:
            self.story_image_paths = paths
            self.story_image_label.setText(f"{len(paths)} ảnh: {', '.join(Path(path).name for path in paths[:4])}")

    def choose_story_image_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh")
        if folder:
            self.story_image_folder.setText(folder)

    def clear_story_background(self) -> None:
        self.story_video_paths = []
        self.story_image_paths = []
        self.story_image_folder.clear()
        self.story_video_label.setText("Chưa chọn video nền")
        self.story_image_label.setText("Chưa chọn ảnh")

    def choose_story_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn file audio", "", "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)"
        )
        if path:
            self.story_audio_file.setText(path)
            self.story_audio_mode.setCurrentIndex(self.story_audio_mode.findData("file"))

    def choose_story_srt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn file SRT", "", "Subtitle (*.srt *.ass);;All files (*.*)")
        if path:
            self.story_srt_file.setText(path)

    def choose_story_music(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn nhạc nền", "", "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)"
        )
        if path:
            self.story_music_file.setText(path)
            self.story_music_enabled.setChecked(True)

    def choose_story_batch_videos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều video nền", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if paths:
            self.story_batch_video_paths = paths
            self.story_batch_videos_label.setText(f"{len(paths)} video")

    def choose_story_batch_images(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều ảnh", "", "Images (*.jpg *.jpeg *.png *.webp *.bmp);;All files (*.*)"
        )
        if paths:
            self.story_batch_image_paths = paths
            self.story_batch_images_label.setText(f"{len(paths)} ảnh")

    def choose_story_batch_image_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn folder ảnh")
        if folder:
            self.story_batch_image_folders.append(folder)
            self.story_batch_image_folders_label.setText(f"{len(self.story_batch_image_folders)} folder")

    def choose_story_batch_audio(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều audio", "", "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)"
        )
        if paths:
            self.story_batch_audio_paths = paths
            self.story_batch_audio_label.setText(f"{len(paths)} audio")

    def choose_story_batch_music(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều nhạc nền", "", "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)"
        )
        if paths:
            self.story_batch_music_paths = paths
            self.story_batch_music_label.setText(f"{len(paths)} file nhạc")

    def import_story_batch_txt(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Import TXT", "", "Text (*.txt);;All files (*.*)")
        if not paths:
            return
        from app.core.batch_storytelling_service import import_stories_from_txt

        stories = import_stories_from_txt(paths)
        self.story_batch_text.setPlainText("\n---VIDEO---\n".join(stories))

    def import_story_batch_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import CSV", "", "CSV (*.csv);;All files (*.*)")
        if path:
            self.story_batch_csv_path = path
            self.output_log.appendPlainText(f"Đã chọn CSV kể chuyện: {path}")

    def import_story_batch_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Excel", "", "Excel (*.xlsx *.xls);;All files (*.*)")
        if path:
            self.story_batch_csv_path = path
            self.output_log.appendPlainText(f"Đã chọn Excel kể chuyện: {path}")

    def story_single_payload(self) -> dict:
        width, height = self._story_dimensions()
        return {
            "story_text": self.story_text.toPlainText().strip(),
            "background_videos": list(self.story_video_paths),
            "background_images": list(self.story_image_paths),
            "image_folders": [self.story_image_folder.text().strip()] if self.story_image_folder.text().strip() else [],
            "audio_path": self.story_audio_file.text().strip(),
            "music_path": self.story_music_file.text().strip(),
            "srt_path": self.story_srt_file.text().strip(),
            "use_tts": self.story_audio_mode.currentData() == "tts",
            "tts_voice": self.story_tts_voice.text().strip(),
            "tts_rate": self.story_tts_rate.text().strip() or "+12%",
            "tts_pitch": self.story_tts_pitch.text().strip() or "+4Hz",
            "voice_volume": float(self.story_voice_volume.value()),
            "music_enabled": self.story_music_enabled.isChecked(),
            "music_volume": float(self.story_music_volume.value()),
            "duck_music": self.story_music_duck.isChecked(),
            "subtitle_enabled": self.story_subtitle_enabled.isChecked(),
            "subtitle_position": self.story_subtitle_position.currentText(),
            "subtitle_font_size": int(self.story_subtitle_font_size.value()),
            "subtitle_color": self.story_subtitle_color.text().strip() or "#FFFFFF",
            "subtitle_outline_color": self.story_subtitle_outline_color.text().strip() or "#000000",
            "subtitle_outline_width": float(self.story_subtitle_outline_width.value()),
            "subtitle_background": self.story_subtitle_background.isChecked(),
            "subtitle_style": self.story_subtitle_style.currentText(),
            "width": width,
            "height": height,
            "fps": int(self.story_fps.currentData() or 30),
            "quality": str(self.story_quality.currentData() or "balanced"),
            "fit_mode": str(self.story_fit_mode.currentData() or "crop"),
            "image_duration": float(self.story_image_duration.value()),
            "image_effect": str(self.story_image_effect.currentData() or "none"),
        }

    def story_batch_payload(self) -> dict:
        payload = self.story_single_payload()
        payload.update(
            {
                "batch_text": self.story_batch_text.toPlainText(),
                "csv_path": self.story_batch_csv_path,
                "batch_videos": list(self.story_batch_video_paths),
                "batch_images": list(self.story_batch_image_paths),
                "batch_image_folders": list(self.story_batch_image_folders),
                "batch_audio": list(self.story_batch_audio_paths),
                "batch_music": list(self.story_batch_music_paths),
                "asset_mode": self.story_batch_asset_mode.currentText(),
                "build_mode": self.story_batch_build_mode.currentText(),
                "audio_mode": self.story_batch_audio_mode.currentText(),
                "audio_priority": self.story_batch_audio_priority.currentText(),
                "count": int(self.story_batch_count.value()),
                "output_folder": self.story_batch_output_folder.text().strip(),
                "prefix": self.story_batch_prefix.text().strip() or "story",
                "mixed_timeline": self.story_batch_mixed.isChecked(),
                "cleanup_temp": self.story_batch_cleanup.isChecked(),
                "workers": int(self.story_batch_workers.value()),
            }
        )
        return payload

    def build_storytelling_batch_queue(self) -> None:
        from app.core.batch_storytelling_service import build_batch_render_jobs, parse_batch_story_input

        stories = parse_batch_story_input(self.story_batch_text.toPlainText())
        jobs = build_batch_render_jobs(
            stories=stories,
            count=self.story_batch_count.value(),
            prefix=self.story_batch_prefix.text().strip() or "story",
        )
        self.set_story_batch_jobs(jobs)

    def set_story_batch_jobs(self, jobs) -> None:
        self.story_batch_jobs = list(jobs)
        self.story_batch_queue.setRowCount(len(self.story_batch_jobs))
        for row, job in enumerate(self.story_batch_jobs):
            values = [
                str(job.index),
                job.output_name or job.title,
                (job.story_text or "")[:160],
                job.background_video,
                job.image_folder or ", ".join(Path(path).name for path in job.image_paths[:3]),
                job.audio_file,
                job.music_file,
                job.status,
                f"{job.progress}%",
                job.output_path or job.error,
            ]
            for col, value in enumerate(values):
                self.story_batch_queue.setItem(row, col, QTableWidgetItem(str(value)))

    def clear_completed_story_jobs(self) -> None:
        jobs = [job for job in getattr(self, "story_batch_jobs", []) if job.status != "Hoàn tất"]
        self.set_story_batch_jobs(jobs)

    def _story_dimensions(self) -> tuple[int, int]:
        value = str(self.story_size.currentData() or "1080x1920")
        if value == "custom":
            return int(self.story_width.value()), int(self.story_height.value())
        width, height = value.split("x", 1)
        return int(width), int(height)

    def script_text(self) -> str:
        return self.script.toPlainText().strip()

    def set_script_text(self, text: str) -> None:
        self.script.setPlainText(text or "")

    def set_result(self, text: str, output_folder: str = "") -> None:
        self.output_log.setPlainText(text)
        if output_folder:
            self.output_folder = output_folder

    def set_busy(self, busy: bool, message: str = "") -> None:
        for group in (
            self.input_buttons,
            self.ai_buttons,
            self.segment_buttons,
            self.script_buttons,
            self.output_buttons,
            getattr(self, "story_single_action_buttons", {}),
            getattr(self, "story_batch_action_buttons", {}),
        ):
            for button in group.values():
                button.setEnabled(not busy)
        if hasattr(self, "story_batch_action_buttons"):
            for key in ("pause", "resume", "cancel"):
                if key in self.story_batch_action_buttons:
                    self.story_batch_action_buttons[key].setEnabled(busy)
        if "auto" in self.ai_buttons:
            self.ai_buttons["auto"].setText("Đang tạo video..." if busy else "Tạo video")
        if message:
            self.output_log.setPlainText(message)

    def _cell(self, row: int, col: int) -> str:
        item = self.segment_table.item(row, col)
        return item.text().strip() if item else ""


def safe_recap_name(source_path: str, fallback: str = "recap") -> str:
    stem = Path(source_path).stem if source_path else fallback
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in stem).strip("_")
    return safe or fallback
