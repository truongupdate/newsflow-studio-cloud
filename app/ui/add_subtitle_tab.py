from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import AppConfig
from app.core.stt_presets import DEFAULT_STT_PRESET, STT_PRESET_CHOICES
from app.core.subtitle import SUBTITLE_STYLE_PRESETS
from app.core.translation_system import SYSTEM_TRANSLATION_ENGINE, system_translation_label
from app.core.translator import RewriteMode
from app.ui.base_tab import BaseTab
from app.ui.translation_engines import populate_translation_engine_combo
from app.ui.voice_presets import VoicePresetComboBox


class _SourceStateMixin:
    current_video_path: str
    subtitle_path: str
    voice_path: str
    output_path: str
    video_label: QLabel
    subtitle_label: QLabel
    voice_label: QLabel
    analysis_label: QLabel
    output: QPlainTextEdit
    open_source_button: QPushButton
    open_output_button: QPushButton

    def set_current_video(self, path: str) -> None:
        self.current_video_path = path or ""
        self.video_label.setText(f"Video\n{self.current_video_path}" if self.current_video_path else "Video\nChưa chọn")
        self.video_label.setText(_status_label_text("Video", self.current_video_path, "Chua chon"))
        self._sync_result_action_buttons()

    def set_subtitle_path(self, path: str) -> None:
        self.subtitle_path = path or ""
        self.subtitle_label.setText(f"Phụ đề\n{self.subtitle_path}" if self.subtitle_path else "Phụ đề\nChưa có")
        self.subtitle_label.setText(_status_label_text("Phu de", self.subtitle_path, "Chua co"))

    def set_voice_path(self, path: str) -> None:
        self.voice_path = path or ""
        self.voice_label.setText(f"Voice\n{self.voice_path}" if self.voice_path else "Voice\nChưa có")
        self.voice_label.setText(_status_label_text("Voice", self.voice_path, "Chua co"))

    def set_video_analysis_summary(self, summary: str = "", metadata_path: str = "") -> None:
        if not hasattr(self, "analysis_label"):
            return
        lines = ["Phân tích", summary or "Chưa chạy"]
        if metadata_path:
            lines.append(f"JSON: {metadata_path}")
        self.analysis_label.setText("\n".join(lines))

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.output.setPlainText(message or ("Đang xử lý..." if busy else self.output.toPlainText()))

    def set_result(self, output_path: str, detail: str = "") -> None:
        self.output_path = output_path
        lines = []
        if output_path:
            lines.append(f"Output: {output_path}")
        if detail:
            lines.append(detail)
        self.output.setPlainText("\n".join(lines))
        self._sync_result_action_buttons()

    def clear_video_assets(self) -> None:
        self.set_subtitle_path("")
        self.set_voice_path("")
        self.set_video_analysis_summary()
        self.output_path = ""
        self.output.clear()
        self._sync_result_action_buttons()

    def _add_result_action_buttons(self, layout: QVBoxLayout) -> None:
        row, buttons = self.button_row(
            [
                ("open_source", "M\u1edf video g\u1ed1c"),
                ("open_output", "M\u1edf video k\u1ebft qu\u1ea3"),
            ]
        )
        self.open_output_button = buttons["open_output"]
        self.open_source_button = buttons["open_source"]
        self.open_output_button.clicked.connect(lambda: self._open_local_video(self.output_path))
        self.open_source_button.clicked.connect(lambda: self._open_local_video(self.current_video_path))
        layout.addLayout(row)
        self._sync_result_action_buttons()

    def _sync_result_action_buttons(self) -> None:
        if not hasattr(self, "open_output_button"):
            return
        has_source = _existing_file(self.current_video_path)
        has_output = _existing_file(self.output_path)
        self.open_source_button.setEnabled(has_source)
        self.open_output_button.setEnabled(has_output)

    def _open_before_after_videos(self) -> None:
        self._open_local_video(self.current_video_path)
        self._open_local_video(self.output_path)

    def _open_local_video(self, path: str) -> None:
        if not _existing_file(path):
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path))))

    def _init_source_state(self) -> None:
        self.current_video_path = ""
        self.subtitle_path = ""
        self.voice_path = ""
        self.output_path = ""

    def _add_source_panel(self, title: str = "Nguồn đang dùng") -> None:
        _frame, layout = self.panel(title)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.video_label = _status_label("Video\nChưa chọn")
        self.subtitle_label = _status_label("Phụ đề\nChưa có")
        self.voice_label = _status_label("Voice\nChưa có")
        self.analysis_label = _status_label("Phân tích\nChưa chạy")
        row.addWidget(self.video_label)
        row.addWidget(self.subtitle_label)
        row.addWidget(self.voice_label)
        row.addWidget(self.analysis_label)
        layout.addLayout(row)


class AddSubtitleTab(BaseTab, _SourceStateMixin):
    auto_workflow_requested = Signal()
    selected_batch_requested = Signal(dict)
    selected_batch_pause_requested = Signal()
    selected_batch_resume_requested = Signal()
    selected_batch_stop_requested = Signal()

    def __init__(self, config: AppConfig | None = None):
        super().__init__(
            "Làm tự động các bước",
            "Một nút chạy toàn luồng: tạo SRT, dịch, lồng tiếng, che chữ cũ và render.",
        )
        self.config = config or AppConfig()
        self._system_ai_translation_enabled = bool(self.config.translation_use_system_ai)
        self._system_ai_translation_label = system_translation_label(self.config)
        self._init_source_state()

        self._add_source_panel("Trạng thái đầu vào")
        self._build_step_panel()
        self._build_selected_batch_panel()
        self._build_step_speed_panel()
        self._build_translation_config_panel()
        self._build_tts_config_panel()
        self._build_quick_config_panel()
        self._build_output_panel()
        self.update_config_summary()

    def _build_step_panel(self) -> None:
        _steps, steps_layout = self.panel("Các bước sẽ chạy")
        self.create_srt_if_needed = QCheckBox("1. Tạo SRT nếu chưa có")
        self.create_srt_if_needed.setChecked(True)
        self.translate_if_needed = QCheckBox("2. Dịch / viết lại phụ đề theo cấu hình tab Dịch")
        self.translate_if_needed.setChecked(True)
        self.tts_if_needed = QCheckBox("3. Tạo voice từ phụ đề dịch")
        self.tts_if_needed.setChecked(True)
        self.cover_old = QCheckBox("4. Che phụ đề/chữ cũ bằng lớp phủ")
        self.cover_old.setChecked(True)
        self.burn_subtitle = QCheckBox("5. Đốt phụ đề mới vào video")
        self.burn_subtitle.setChecked(True)
        self.use_voice = QCheckBox("6. Mix voice mới với âm gốc")
        self.use_voice.setChecked(True)

        step_grid = QGridLayout()
        step_grid.setSpacing(10)
        for index, widget in enumerate(
            [
                self.create_srt_if_needed,
                self.translate_if_needed,
                self.tts_if_needed,
                self.cover_old,
                self.burn_subtitle,
                self.use_voice,
            ]
        ):
            step_grid.addWidget(_option_card(widget), index // 2, index % 2)
        steps_layout.addLayout(step_grid)
        row, buttons = self.button_row([("auto", "Chạy toàn bộ workflow")])
        buttons["auto"].setObjectName("primaryButton")
        buttons["auto"].setMinimumHeight(42)
        buttons["auto"].clicked.connect(self.auto_workflow_requested.emit)
        steps_layout.addLayout(row)

    def _build_selected_batch_panel(self) -> None:
        _batch, batch_layout = self.panel("Chạy nhiều video đã chọn")
        control_row = QHBoxLayout()
        control_row.setSpacing(8)

        self.selected_batch_threads = QSpinBox()
        self.selected_batch_threads.setRange(1, 8)
        self.selected_batch_threads.setValue(2)
        self.selected_batch_threads.setToolTip("Số video xử lý đồng thời.")

        self.selected_batch_retry = QSpinBox()
        self.selected_batch_retry.setRange(1, 10)
        self.selected_batch_retry.setValue(3)

        self.selected_batch_output = QLineEdit(str(Path(self.config.output_dir) / "batch_selected"))
        self.selected_batch_output.setMinimumWidth(420)
        self.selected_batch_output.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.selected_batch_start = QPushButton("Chạy các video đã chọn")
        self.selected_batch_pause = QPushButton("Tạm dừng")
        self.selected_batch_resume = QPushButton("Tiếp tục")
        self.selected_batch_stop = QPushButton("Dừng")
        self.selected_batch_start.clicked.connect(
            lambda: self.selected_batch_requested.emit(self.selected_batch_options_payload())
        )
        self.selected_batch_pause.clicked.connect(self.selected_batch_pause_requested.emit)
        self.selected_batch_resume.clicked.connect(self.selected_batch_resume_requested.emit)
        self.selected_batch_stop.clicked.connect(self.selected_batch_stop_requested.emit)

        control_row.addWidget(QLabel("Số video làm cùng lúc"))
        control_row.addWidget(self.selected_batch_threads)
        control_row.addWidget(QLabel("Số lần thử"))
        control_row.addWidget(self.selected_batch_retry)
        control_row.addWidget(QLabel("Thư mục xuất"))
        control_row.addWidget(self.selected_batch_output, 3)
        for button in (
            self.selected_batch_start,
            self.selected_batch_pause,
            self.selected_batch_resume,
            self.selected_batch_stop,
        ):
            control_row.addWidget(button)
        batch_layout.addLayout(control_row)

        self.selected_batch_lanes = QTableWidget(0, 7)
        self.selected_batch_lanes.setHorizontalHeaderLabels(
            ["Luồng", "Video", "Bước hiện tại", "Lần thử", "Tiến độ", "Mở gốc", "Mở kết quả"]
        )
        self.selected_batch_lanes.verticalHeader().setVisible(False)
        self.selected_batch_lanes.setAlternatingRowColors(True)
        self.selected_batch_lanes.setMinimumHeight(210)
        self.selected_batch_lanes.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lane_header = self.selected_batch_lanes.horizontalHeader()
        lane_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        lane_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lane_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        lane_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        lane_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lane_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        lane_header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        batch_layout.addWidget(self.selected_batch_lanes)
        self.selected_batch_threads.valueChanged.connect(lambda _value: self._reset_selected_batch_lanes())
        self.set_selected_batch_running(False)
        self._reset_selected_batch_lanes()

    def selected_batch_options_payload(self) -> dict:
        return {
            "output_folder": self.selected_batch_output.text().strip(),
            "max_parallel_videos": self.selected_batch_threads.value(),
            "max_retry": self.selected_batch_retry.value(),
            "quality_threshold": 85,
            "speed_ratio_threshold": 5.0,
            "use_saved_workflow_config": True,
            "evaluate_quality": True,
            "optimize_quality": True,
            "evaluate_speed": True,
            "optimize_speed": True,
        }

    def set_selected_batch_running(self, running: bool) -> None:
        if not hasattr(self, "selected_batch_start"):
            return
        self.selected_batch_start.setEnabled(not running)
        self.selected_batch_pause.setEnabled(running)
        self.selected_batch_resume.setEnabled(running)
        self.selected_batch_stop.setEnabled(running)

    def update_selected_batch_event(self, event: dict) -> None:
        event_type = str(event.get("type") or "")
        if event_type == "batch_started":
            self._reset_selected_batch_lanes()
            return
        if event_type not in {"video_state", "video_update"}:
            return
        worker = _display_lane_name(str(event.get("worker") or "Luong 1"))
        row = self._lane_row(worker)
        values = [
            worker,
            str(event.get("file") or ""),
            _display_batch_state(str(event.get("state") or "")),
            str(event.get("attempt") or ""),
        ]
        for col, value in enumerate(values):
            self.selected_batch_lanes.setItem(row, col, QTableWidgetItem(value))
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setValue(max(0, min(100, int(event.get("video_progress") or 0))))
        progress.setTextVisible(True)
        self.selected_batch_lanes.setCellWidget(row, 4, progress)
        self.selected_batch_lanes.setCellWidget(row, 5, _open_button("Gốc", str(event.get("input_video") or "")))
        self.selected_batch_lanes.setCellWidget(row, 6, _open_button("Kết quả", str(event.get("output") or "")))
        self.selected_batch_lanes.resizeRowsToContents()

    def _reset_selected_batch_lanes(self) -> None:
        if not hasattr(self, "selected_batch_lanes"):
            return
        count = int(self.selected_batch_threads.value()) if hasattr(self, "selected_batch_threads") else 1
        self.selected_batch_lanes.setRowCount(count)
        for row in range(count):
            values = [f"Luồng {row + 1}", "Đang chờ", "Đang chờ", ""]
            for col, value in enumerate(values):
                self.selected_batch_lanes.setItem(row, col, QTableWidgetItem(value))
            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setValue(0)
            self.selected_batch_lanes.setCellWidget(row, 4, progress)
            self.selected_batch_lanes.setCellWidget(row, 5, _open_button("Gốc", ""))
            self.selected_batch_lanes.setCellWidget(row, 6, _open_button("Kết quả", ""))

    def _lane_row(self, worker: str) -> int:
        for row in range(self.selected_batch_lanes.rowCount()):
            item = self.selected_batch_lanes.item(row, 0)
            if item and item.text() == worker:
                return row
        row = self.selected_batch_lanes.rowCount()
        self.selected_batch_lanes.setRowCount(row + 1)
        return row

    def _build_step_speed_panel(self) -> None:
        _speed, speed_layout = self.config_panel("Tổng quan", "Tốc độ từng bước")
        self.workflow_speed_profile = QComboBox()
        self.workflow_speed_profile.addItem("Nhanh ổn định", "fast")
        self.workflow_speed_profile.addItem("Cân bằng", "balanced")
        self.workflow_speed_profile.addItem("Chất lượng cao", "quality")
        self.workflow_speed_profile.addItem("Ổn định API/TTS", "stable")
        self.workflow_speed_profile.setCurrentIndex(1)

        self.stt_speed = QComboBox()
        for label, value in STT_PRESET_CHOICES:
            self.stt_speed.addItem(label, value)
        _set_combo_data(self.stt_speed, DEFAULT_STT_PRESET)

        self.stt_language = QComboBox()
        self.stt_language.addItem("Tự nhận diện", "")
        self.stt_language.addItem("Tiếng Việt", "vi")
        self.stt_language.addItem("English", "en")
        self.stt_language.addItem("Japanese", "ja")
        self.stt_language.addItem("Korean", "ko")
        self.stt_language.addItem("Chinese", "zh")
        self.stt_language.addItem("Thai", "th")
        self.stt_language.addItem("French", "fr")
        self.stt_language.addItem("Spanish", "es")
        self.stt_language.addItem("Indonesian", "id")
        self.stt_language.addItem("Arabic", "ar")

        self.stt_postprocess = QComboBox()
        self.stt_postprocess.addItem("Nhanh - sửa timing cơ bản", "fast")
        self.stt_postprocess.addItem("Cân bằng - sửa timing + chia dòng", "balanced")
        self.stt_postprocess.addItem("Kỹ hơn - chia dòng ngắn hơn", "quality")
        self.stt_postprocess.setCurrentIndex(1)

        self.translation_speed = QComboBox()
        self.translation_speed.addItem("Nhanh ổn định - 35 dòng/lần", 35)
        self.translation_speed.addItem("Kỹ hơn - 20 dòng/lần", 20)
        self.translation_speed.addItem("Rất kỹ - 12 dòng/lần", 12)
        self.translation_speed.setCurrentIndex(0)

        self.tts_speed = QComboBox()
        self.tts_speed.addItem("Chậm hơn - dễ nghe", "-10%")
        self.tts_speed.addItem("Bình thường", "+0%")
        self.tts_speed.addItem("Nhanh", "+10%")
        self.tts_speed.addItem("Tự nhiên nhanh", "+12%")
        self.tts_speed.addItem("Nhanh hơn", "+15%")
        self.tts_speed.setCurrentIndex(self.tts_speed.findData("+12%"))

        speed_layout.addLayout(
            _settings_grid(
                [
                    _setting_card(
                        "Tăng tốc toàn bộ",
                        self.workflow_speed_profile,
                        "Tự set nhanh STT, dịch, TTS và render theo preset.",
                    ),
                    _setting_card(
                        "Tốc độ tạo SRT",
                        self.stt_speed,
                        "large-v3-turbo dùng faster-whisper/CTranslate2 và tự fallback khi runtime lỗi.",
                    ),
                    _setting_card(
                        "Ngôn ngữ nhận diện",
                        self.stt_language,
                        "Chọn đúng tiếng nói trong video để Whisper ổn định hơn.",
                    ),
                    _setting_card(
                        "Xử lý sau STT", self.stt_postprocess, "Điều chỉnh sửa timing và chia dòng sau khi nhận diện."
                    ),
                    _setting_card(
                        "Tốc độ dịch AI",
                        self.translation_speed,
                        "35 dòng/lần nhanh ổn định; chunk nhỏ kỹ hơn khi API yếu.",
                    ),
                    _setting_card("Tốc độ đọc TTS", self.tts_speed, "Áp dụng riêng cho workflow tự động."),
                ],
                columns=3,
            )
        )
        self.workflow_speed_profile.currentIndexChanged.connect(self._apply_workflow_speed_profile)

    def _build_translation_config_panel(self) -> None:
        _translation, translation_layout = self.config_panel("Dịch / Viết lại", "Dịch / viết lại trong tự động")
        self.translation_use_system_ai = QCheckBox("Dùng model AI theo Settings hệ thống")
        self.translation_use_system_ai.setChecked(self._system_ai_translation_enabled)
        self.translation_use_system_ai.setToolTip(
            "Bật: dùng AI provider/model đã cấu hình ở Settings hệ thống. "
            "Tắt: tự chọn công cụ dịch riêng bên dưới."
        )
        self.translation_system_hint = QLabel(self._system_ai_translation_label)
        self.translation_system_hint.setObjectName("fieldHint")
        self.translation_system_hint.setWordWrap(True)

        system_ai_widget = QWidget()
        system_ai_layout = QVBoxLayout(system_ai_widget)
        system_ai_layout.setContentsMargins(0, 0, 0, 0)
        system_ai_layout.setSpacing(6)
        system_ai_layout.addWidget(self.translation_use_system_ai)
        system_ai_layout.addWidget(self.translation_system_hint)

        self.translation_engine = QComboBox()
        populate_translation_engine_combo(self.translation_engine)
        self.translation_engine.setToolTip("Chon engine dich rieng, hoac bat tuy chon dung AI Settings trong tab Settings.")

        self.translation_language = QComboBox()
        self.translation_language.addItems(
            [
                "Tiếng Việt",
                "English",
                "Japanese",
                "Korean",
                "Chinese",
                "Thai",
                "French",
                "Spanish",
                "Indonesian",
                "Arabic",
                "Custom language",
            ]
        )

        self.translation_mode = QComboBox()
        for item in RewriteMode:
            self.translation_mode.addItem(item.value, item.value)
        literal_index = self.translation_mode.findData(RewriteMode.LITERAL.value)
        if literal_index >= 0:
            self.translation_mode.setCurrentIndex(literal_index)

        self.translation_length_policy = QComboBox()
        self.translation_length_policy.addItems(
            ["Giữ nguyên độ dài", "Ngắn hơn 30%", "Tóm tắt mạnh", "Dài hơn, nhiều bình luận hơn"]
        )

        translation_layout.addWidget(
            _setting_card(
                "Model AI hệ thống",
                system_ai_widget,
                "Bật để khóa cấu hình dịch riêng và lấy provider/model từ Settings.",
            )
        )

        translation_layout.addLayout(
            _settings_grid(
                [
                    _setting_card(
                        "Công cụ dịch",
                        self.translation_engine,
                        "Auto dùng Gemini/Google trước; Commercial Local dùng MADLAD rồi OPUS nếu có pair.",
                    ),
                    _setting_card(
                        "Ngôn ngữ đầu ra",
                        self.translation_language,
                        "Workflow tự động sẽ dùng ngôn ngữ này khi dịch/viết lại.",
                    ),
                    _setting_card(
                        "Kiểu viết lại",
                        self.translation_mode,
                        "Chọn văn phong dịch sát, tự nhiên, review phim, recap...",
                    ),
                    _setting_card(
                        "Độ dài nội dung",
                        self.translation_length_policy,
                        "Kiểm soát độ dài câu để hợp phụ đề và voice-over.",
                    ),
                ],
                columns=4,
            )
        )
        self.translation_engine_card = self.translation_engine.parentWidget()
        self.translation_api_group = self._build_translation_api_group()
        translation_layout.addWidget(self.translation_api_group)
        self.translation_use_system_ai.toggled.connect(self._on_translation_system_ai_toggled)
        self._connect_translation_api_fields()
        self.set_system_ai_translation_state(
            self._system_ai_translation_enabled,
            self._system_ai_translation_label,
        )

    def _build_translation_api_group(self) -> QFrame:
        group = QFrame()
        group.setObjectName("panel")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        title = QLabel("Cấu hình API cho công cụ dịch riêng")
        title.setObjectName("panelTitle")
        layout.addWidget(title)

        hint = QLabel(
            "Chỉ hiện khi không dùng Settings AI. Google Web không cần key; "
            "MADLAD/OPUS/NLLB/Argos là local model/package; Groq, Gemini, OpenAI, KRouter/NineRouter và Custom cần API key tương ứng."
        )
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.gemini_api_key = QLineEdit(self.config.secrets.gemini_api_key)
        self.gemini_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_api_key.setPlaceholderText("Gemini API key")

        self.openai_api_key = QLineEdit(self.config.secrets.openai_api_key)
        self.openai_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai_api_key.setPlaceholderText("OpenAI API key")

        self.groq_api_key = QLineEdit(self.config.secrets.groq_api_key)
        self.groq_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.groq_api_key.setPlaceholderText("Groq API key, ví dụ gsk_...")

        self.openai_compatible_api_key = QLineEdit(self.config.secrets.openai_compatible_api_key)
        self.openai_compatible_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai_compatible_api_key.setPlaceholderText("KRouter/NineRouter/OpenAI-compatible key")

        self.openai_compatible_base_url = QLineEdit(self.config.openai_compatible_base_url)
        self.openai_compatible_base_url.setPlaceholderText("https://api.groq.com/openai/v1")

        self.openai_compatible_model = QLineEdit(self.config.openai_compatible_model)
        self.openai_compatible_model.setPlaceholderText("qwen/qwen3-32b hoặc model gateway")

        self.custom_translation_endpoint = QLineEdit(self.config.custom_translation_endpoint)
        self.custom_translation_endpoint.setPlaceholderText("https://your-translation-api.example/translate")

        self.custom_translation_api_key = QLineEdit(self.config.secrets.custom_translation_api_key)
        self.custom_translation_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.custom_translation_api_key.setPlaceholderText("Custom translation bearer token")

        self.libretranslate_url = QLineEdit(self.config.libretranslate_url)
        self.libretranslate_url.setPlaceholderText("http://127.0.0.1:5000")

        layout.addLayout(
            _settings_grid(
                [
                    _setting_card("Gemini key", self.gemini_api_key, "Dùng cho Gemini API và Auto Quality khi có key."),
                    _setting_card("OpenAI key", self.openai_api_key, "Dùng cho OpenAI API và fallback chất lượng cao."),
                    _setting_card("Groq key", self.groq_api_key, "Dùng khi chọn Groq API hoặc base URL Groq."),
                    _setting_card(
                        "KRouter/NineRouter key",
                        self.openai_compatible_api_key,
                        "Dùng cho KRouter, NineRouter hoặc gateway OpenAI-compatible.",
                    ),
                    _setting_card("Translation base URL", self.openai_compatible_base_url, "Endpoint OpenAI-compatible."),
                    _setting_card("Translation model", self.openai_compatible_model, "Model gửi vào API dịch."),
                    _setting_card("Custom endpoint", self.custom_translation_endpoint, "Chỉ dùng khi chọn Custom translation."),
                    _setting_card("Custom API key", self.custom_translation_api_key, "Bearer token cho Custom endpoint."),
                    _setting_card("LibreTranslate URL", self.libretranslate_url, "Server LibreTranslate local/tự host."),
                ],
                columns=3,
            )
        )
        return group

    def _connect_translation_api_fields(self) -> None:
        for field in (
            self.gemini_api_key,
            self.openai_api_key,
            self.groq_api_key,
            self.openai_compatible_api_key,
            self.openai_compatible_base_url,
            self.openai_compatible_model,
            self.custom_translation_endpoint,
            self.custom_translation_api_key,
            self.libretranslate_url,
        ):
            field.textChanged.connect(self._sync_translation_api_fields_to_config)

    def _sync_translation_api_fields_to_config(self) -> None:
        if not hasattr(self, "gemini_api_key"):
            return
        self.config.secrets.gemini_api_key = self.gemini_api_key.text().strip()
        self.config.secrets.openai_api_key = self.openai_api_key.text().strip()
        self.config.secrets.groq_api_key = self.groq_api_key.text().strip()
        self.config.secrets.openai_compatible_api_key = self.openai_compatible_api_key.text().strip()
        self.config.openai_compatible_base_url = (
            self.openai_compatible_base_url.text().strip() or "https://api.groq.com/openai/v1"
        )
        self.config.openai_compatible_model = self.openai_compatible_model.text().strip() or "qwen/qwen3-32b"
        self.config.custom_translation_endpoint = self.custom_translation_endpoint.text().strip()
        self.config.secrets.custom_translation_api_key = self.custom_translation_api_key.text().strip()
        self.config.libretranslate_url = self.libretranslate_url.text().strip() or "http://127.0.0.1:5000"

    def _on_translation_system_ai_toggled(self, checked: bool) -> None:
        self.config.translation_use_system_ai = bool(checked)
        self.set_system_ai_translation_state(bool(checked), system_translation_label(self.config))

    def _build_tts_config_panel(self) -> None:
        _tts, tts_layout = self.config_panel("Lồng tiếng", "Lồng tiếng trong tự động")
        self.tts_voice = VoicePresetComboBox("edge:vi-VN-NamMinhNeural")
        self.tts_voice.setPlaceholderText("Ví dụ: vi-VN-NamMinhNeural hoặc vi-VN-HoaiMyNeural")

        self.tts_pitch = QLineEdit("+4Hz")
        self.tts_pitch.setPlaceholderText("Ví dụ: +4Hz, +2Hz")

        self.tts_chunk_chars = QComboBox()
        self.tts_chunk_chars.addItem("Nhanh - gom 420 ký tự/lần", 420)
        self.tts_chunk_chars.addItem("Cân bằng - gom 300 ký tự/lần", 300)
        self.tts_chunk_chars.addItem("Ổn định hơn - gom 180 ký tự/lần", 180)
        self.tts_chunk_chars.addItem("Tự nhiên - 6-12 từ/câu", 120)
        self.tts_chunk_chars.setCurrentIndex(self.tts_chunk_chars.findData(120))

        self.tts_parallelism = QComboBox()
        self.tts_parallelism.addItem("Ổn định - 1 luồng", 1)
        self.tts_parallelism.addItem("Nhanh - 2 luồng", 2)
        self.tts_parallelism.addItem("Nhanh hơn - 5 luồng", 5)
        self.tts_parallelism.addItem("Rất nhanh - 10 luồng", 10)
        self.tts_parallelism.addItem("Thử nghiệm - 20 luồng", 20)
        self.tts_parallelism.setCurrentIndex(1)

        tts_layout.addLayout(
            _settings_grid(
                [
                    _setting_card(
                        "Giọng đọc", self.tts_voice, "Tên voice Edge/Piper/Custom dùng riêng cho workflow tự động."
                    ),
                    _setting_card("Pitch", self.tts_pitch, "Cao độ giọng đọc, ví dụ +0Hz hoặc -2Hz."),
                    _setting_card(
                        "Gom đoạn TTS",
                        self.tts_chunk_chars,
                        "Gom nhiều câu ngắn vào một request để giảm số lần gọi Edge TTS.",
                    ),
                    _setting_card(
                        "Đa luồng TTS",
                        self.tts_parallelism,
                        "Tạo nhiều dòng song song; 10-20 luồng nhanh hơn nhưng dễ bị Edge TTS rate-limit.",
                    ),
                ],
                columns=2,
            )
        )

    def _build_quick_config_panel(self) -> None:
        _render, render_layout = self.config_panel("Phụ đề / Render", "Phụ đề / che chữ / render")
        self.cover_percent = QSpinBox()
        self.cover_percent.setRange(5, 45)
        self.cover_percent.setValue(22)
        self.cover_percent.setSuffix("%")

        self.cover_opacity = QSpinBox()
        self.cover_opacity.setRange(20, 100)
        self.cover_opacity.setValue(78)
        self.cover_opacity.setSuffix("%")

        self.ocr_mask_enabled = QCheckBox("Dò chữ lạ khác ngôn ngữ đầu ra và blur đúng vị trí")
        self.ocr_mask_enabled.setChecked(True)
        self.ocr_remove_watermarks = QCheckBox("Xóa watermark/credit nếu OCR phát hiện")
        self.ocr_remove_watermarks.setChecked(True)
        self.ocr_target_language = _ocr_language_combo()

        self.ocr_sample_count = QSpinBox()
        self.ocr_sample_count.setRange(1, 12)
        self.ocr_sample_count.setValue(8)
        self.ocr_scan_every_frame = QCheckBox("Quét OCR toàn bộ frame (rất chậm)")
        self.ocr_scan_every_frame.setChecked(False)

        self.ocr_min_confidence = QSpinBox()
        self.ocr_min_confidence.setRange(10, 95)
        self.ocr_min_confidence.setValue(45)
        self.ocr_min_confidence.setSuffix("%")

        self.ocr_blur_strength = QSpinBox()
        self.ocr_blur_strength.setRange(1, 60)
        self.ocr_blur_strength.setValue(34)

        self.ocr_tesseract_path = QLineEdit()
        self.ocr_tesseract_path.setPlaceholderText(
            "Để trống dùng PATH/config, ví dụ C:\\Program Files\\Tesseract-OCR\\tesseract.exe"
        )

        self.original_volume = QSlider(Qt.Orientation.Horizontal)
        self.original_volume.setRange(0, 100)
        self.original_volume.setValue(15)
        self.original_volume.setMinimumWidth(220)

        self.voice_volume = QSpinBox()
        self.voice_volume.setRange(50, 300)
        self.voice_volume.setValue(105)
        self.voice_volume.setSuffix("%")

        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])

        self.aspect_ratio = QComboBox()
        self.aspect_ratio.addItem("Giữ nguyên video", "keep")
        self.aspect_ratio.addItem("16:9 YouTube ngang", "16:9")
        self.aspect_ratio.addItem("9:16 Shorts/TikTok", "9:16")
        self.aspect_ratio.addItem("1:1 vuông", "1:1")
        _set_combo_data(self.aspect_ratio, "9:16")

        self.resolution = QComboBox()
        self.resolution.addItem("720p", 720)
        self.resolution.addItem("1080p", 1080)
        self.resolution.addItem("1440p", 1440)
        self.resolution.setCurrentIndex(1)

        self.render_speed = QComboBox()
        self.render_speed.addItem("Render nhanh", "fast")
        self.render_speed.addItem("Cân bằng", "balanced")
        self.render_speed.addItem("Chất lượng cao", "quality")
        self.render_speed.setCurrentIndex(1)

        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(20)

        self.subtitle_style = QComboBox()
        self.subtitle_style.addItem("Mặc định hiện tại", "Default")
        for name in SUBTITLE_STYLE_PRESETS:
            self.subtitle_style.addItem(name, name)

        self.subtitle_font_size = QSpinBox()
        self.subtitle_font_size.setRange(0, 180)
        self.subtitle_font_size.setSpecialValueText("Theo preset")
        self.subtitle_font_size.setValue(0)

        self.subtitle_margin_vertical = QSpinBox()
        self.subtitle_margin_vertical.setRange(0, 500)
        self.subtitle_margin_vertical.setSpecialValueText("Theo preset")
        self.subtitle_margin_vertical.setValue(0)

        self.subtitle_max_chars = QSpinBox()
        self.subtitle_max_chars.setRange(18, 80)
        self.subtitle_max_chars.setValue(30)

        self.subtitle_max_lines = QComboBox()
        self.subtitle_max_lines.addItem("1 dòng", 1)
        self.subtitle_max_lines.addItem("2 dòng", 2)
        self.subtitle_max_lines.setCurrentIndex(1)

        self.output_name = QLineEdit()
        self.output_name.setPlaceholderText("Để trống sẽ tự đặt tên output")

        render_layout.addWidget(_option_card(self.ocr_mask_enabled))
        render_layout.addWidget(_option_card(self.ocr_remove_watermarks))
        render_layout.addWidget(_option_card(self.ocr_scan_every_frame))
        render_layout.addLayout(
            _settings_grid(
                [
                    _setting_card("Vùng che đáy", self.cover_percent, "Phần đáy video bị phủ để che chữ cũ."),
                    _setting_card("Độ đậm lớp phủ", self.cover_opacity, "Tăng nếu chữ cũ vẫn còn lộ."),
                    _setting_card(
                        "Ngôn ngữ OCR đích",
                        self.ocr_target_language,
                        "Để trống sẽ tự lấy theo ngôn ngữ đầu ra của workflow.",
                    ),
                    _setting_card(
                        "Số frame dò OCR",
                        self.ocr_sample_count,
                        "Lấy nhiều frame hơn sẽ bắt chữ ổn hơn nhưng chậm hơn.",
                    ),
                    _setting_card(
                        "Ngưỡng tin cậy OCR",
                        self.ocr_min_confidence,
                        "Chỉ blur các box OCR đạt ngưỡng tin cậy tối thiểu này.",
                    ),
                    _setting_card(
                        "Blur strength OCR",
                        self.ocr_blur_strength,
                        "Độ mờ áp vào đúng vùng chữ lạ sau khi OCR phát hiện.",
                    ),
                    _setting_card(
                        "Đường dẫn Tesseract",
                        self.ocr_tesseract_path,
                        "Cho phép chỉ rõ file tesseract.exe nếu máy không có trong PATH.",
                    ),
                    _setting_card("Âm gốc khi mix", self.original_volume, "Giữ thấp để voice mới không bị lấn."),
                    _setting_card("Âm voice mới", self.voice_volume, "Tăng nếu bản lồng tiếng nghe nhỏ."),
                    _setting_card("Tỷ lệ video", self.aspect_ratio, "Chọn 9:16 cho Shorts/TikTok, 16:9 cho YouTube."),
                    _setting_card("Kích cỡ video", self.resolution, "Chiều cao đích cho 16:9/9:16/1:1."),
                    _setting_card(
                        "Tốc độ render", self.render_speed, "Nhanh hơn sẽ nhẹ hơn nhưng chất lượng thấp hơn."
                    ),
                    _setting_card("Encoder", self.encoder, "Dùng libx264 nếu không chắc GPU hỗ trợ."),
                    _setting_card("CRF", self.crf, "Số thấp hơn = nét hơn, file nặng hơn."),
                    _setting_card(
                        "Style phụ đề", self.subtitle_style, "Preset font, viền, nền và vị trí khi xuất ASS."
                    ),
                    _setting_card("Cỡ chữ", self.subtitle_font_size, "Để theo preset hoặc nhập cỡ chữ cụ thể."),
                    _setting_card(
                        "Lề dưới", self.subtitle_margin_vertical, "Để theo preset hoặc chỉnh vị trí phụ đề cao/thấp."
                    ),
                    _setting_card(
                        "Ký tự mỗi dòng", self.subtitle_max_chars, "Giảm nếu phụ đề bị dài trên màn hình dọc."
                    ),
                    _setting_card(
                        "Số dòng tối đa",
                        self.subtitle_max_lines,
                        "Chọn 1 dòng cho Shorts nhanh, 2 dòng cho dễ đọc hơn.",
                    ),
                    _setting_card("Output name", self.output_name, "Để trống để tự tạo tên file."),
                ],
                columns=3,
            )
        )

        self._apply_workflow_speed_profile()

    def _build_output_panel(self) -> None:
        _log, log_layout = self.panel("Kết quả workflow")
        self._add_result_action_buttons(log_layout)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Kết quả workflow sẽ hiển thị ở đây")
        log_layout.addWidget(self.output)

    def options_payload(self) -> dict:
        self._sync_translation_api_fields_to_config()
        self.config.translation_use_system_ai = bool(self._system_ai_translation_enabled)
        target_width, target_height = _target_size(
            str(self.aspect_ratio.currentData() or "keep"),
            int(self.resolution.currentData() or 1080),
        )
        return {
            "create_srt_if_needed": self.create_srt_if_needed.isChecked(),
            "burn_subtitle": self.burn_subtitle.isChecked(),
            "cover_old_subtitle": self.cover_old.isChecked(),
            "cover_bottom_percent": self.cover_percent.value() / 100.0,
            "cover_opacity": self.cover_opacity.value() / 100.0,
            "original_audio_volume": self.original_volume.value() / 100.0,
            "voice_volume": self.voice_volume.value() / 100.0,
            "crf": self.crf.value(),
            "encoder": self.encoder.currentText(),
            "render_speed": str(self.render_speed.currentData() or "balanced"),
            "target_width": target_width,
            "target_height": target_height,
            "aspect_ratio": str(self.aspect_ratio.currentData() or "keep"),
            "resolution": int(self.resolution.currentData() or 1080),
            "use_voice": self.use_voice.isChecked(),
            "translate_if_needed": self.translate_if_needed.isChecked(),
            "tts_if_needed": self.tts_if_needed.isChecked(),
            "workflow_speed_profile": str(self.workflow_speed_profile.currentData() or "balanced"),
            "stt_model": str(self.stt_speed.currentData() or DEFAULT_STT_PRESET),
            "stt_language": str(self.stt_language.currentData() or "").strip() or None,
            "stt_postprocess": str(self.stt_postprocess.currentData() or "balanced"),
            "translation_engine": SYSTEM_TRANSLATION_ENGINE
            if self._system_ai_translation_enabled
            else str(self.translation_engine.currentData() or "auto"),
            "translation_language": self.translation_language.currentText(),
            "translation_mode": str(self.translation_mode.currentData() or self.translation_mode.currentText()),
            "translation_length_policy": self.translation_length_policy.currentText(),
            "translation_chunk_size": int(self.translation_speed.currentData() or 35),
            "tts_rate": str(self.tts_speed.currentData() or "+12%"),
            "tts_voice": self.tts_voice.text().strip(),
            "tts_pitch": self.tts_pitch.text().strip() or "+4Hz",
            "tts_chunk_chars": int(self.tts_chunk_chars.currentData() or 220),
            "tts_parallelism": int(self.tts_parallelism.currentData() or 1),
            "subtitle_style": str(self.subtitle_style.currentData() or "Default"),
            "subtitle_font_size": int(self.subtitle_font_size.value()),
            "subtitle_margin_vertical": int(self.subtitle_margin_vertical.value()),
            "subtitle_max_chars": int(self.subtitle_max_chars.value()),
            "subtitle_max_lines": int(self.subtitle_max_lines.currentData() or 2),
            "ocr_mask_enabled": self.ocr_mask_enabled.isChecked(),
            "ocr_target_language": str(self.ocr_target_language.currentData() or "").strip(),
            "ocr_sample_count": int(self.ocr_sample_count.value()),
            "ocr_scan_every_frame": self.ocr_scan_every_frame.isChecked(),
            "ocr_min_confidence": float(self.ocr_min_confidence.value()),
            "ocr_blur_strength": int(self.ocr_blur_strength.value()),
            "ocr_remove_watermarks": self.ocr_remove_watermarks.isChecked(),
            "ocr_tesseract_path": self.ocr_tesseract_path.text().strip(),
            "output_name": self.output_name.text().strip(),
        }

    def _apply_workflow_speed_profile(self) -> None:
        profile = str(self.workflow_speed_profile.currentData() or "balanced")
        settings = {
            "fast": {
                "translation": 35,
                "tts": "+15%",
                "tts_chars": 120,
                "tts_parallel": 2,
                "render": "fast",
                "crf": 24,
            },
            "balanced": {
                "translation": 35,
                "tts": "+12%",
                "tts_chars": 120,
                "tts_parallel": 2,
                "render": "balanced",
                "crf": 20,
            },
            "quality": {
                "translation": 20,
                "tts": "+10%",
                "tts_chars": 120,
                "tts_parallel": 2,
                "render": "quality",
                "crf": 18,
            },
            "stable": {
                "translation": 12,
                "tts": "+10%",
                "tts_chars": 120,
                "tts_parallel": 1,
                "render": "balanced",
                "crf": 20,
            },
        }.get(
            profile,
            {
                "translation": 35,
                "tts": "+12%",
                "tts_chars": 120,
                "tts_parallel": 2,
                "render": "balanced",
                "crf": 20,
            },
        )

        _set_combo_data(self.translation_speed, settings["translation"])
        _set_combo_data(self.tts_speed, settings["tts"])
        if hasattr(self, "tts_chunk_chars"):
            _set_combo_data(self.tts_chunk_chars, settings["tts_chars"])
        if hasattr(self, "tts_parallelism"):
            _set_combo_data(self.tts_parallelism, settings["tts_parallel"])
        if hasattr(self, "render_speed"):
            _set_combo_data(self.render_speed, settings["render"])
        if hasattr(self, "crf"):
            self.crf.setValue(int(settings["crf"]))

    def set_system_ai_translation_state(self, enabled: bool, label: str = "") -> None:
        self._system_ai_translation_enabled = bool(enabled)
        self._system_ai_translation_label = label.strip() if label else "Settings AI"
        self.config.translation_use_system_ai = self._system_ai_translation_enabled
        if hasattr(self, "translation_use_system_ai"):
            blocked = self.translation_use_system_ai.blockSignals(True)
            self.translation_use_system_ai.setChecked(self._system_ai_translation_enabled)
            self.translation_use_system_ai.blockSignals(blocked)
        if hasattr(self, "translation_system_hint"):
            self.translation_system_hint.setText(self._system_ai_translation_label)
        if not hasattr(self, "translation_engine"):
            return
        self.translation_engine.setEnabled(not self._system_ai_translation_enabled)
        manual_visible = not self._system_ai_translation_enabled
        if hasattr(self, "translation_engine_card") and self.translation_engine_card is not None:
            self.translation_engine_card.setVisible(manual_visible)
        if hasattr(self, "translation_api_group"):
            self.translation_api_group.setVisible(manual_visible)
        tooltip = (
            f"Dang dung {self._system_ai_translation_label}. Tat tuy chon nay trong Settings neu muon chon engine dich rieng."
            if self._system_ai_translation_enabled
            else "Chon engine dich rieng, hoac bat tuy chon dung AI Settings trong tab Settings."
        )
        self.translation_engine.setToolTip(tooltip)
        if hasattr(self, "translation_use_system_ai"):
            self.translation_use_system_ai.setToolTip(tooltip)
        if hasattr(self, "tts_voice") and hasattr(self, "aspect_ratio"):
            self.update_config_summary()

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                str(self.workflow_speed_profile.currentText()),
                str(self.stt_speed.currentData() or ""),
                self._system_ai_translation_label
                if self._system_ai_translation_enabled
                else str(self.translation_engine.currentText()),
                self.translation_language.currentText(),
                self.tts_voice.text().strip() or "Voice mặc định",
                str(self.aspect_ratio.currentData() or ""),
                self.resolution.currentText(),
                self.render_speed.currentText(),
                "OCR blur" if self.ocr_mask_enabled.isChecked() else "Không OCR blur",
            ]
        )


class OverlaySubtitleTab(BaseTab, _SourceStateMixin):
    render_requested = Signal(bool)

    def __init__(self):
        super().__init__("Đè phụ đề", "Che phụ đề cũ, đốt phụ đề mới và render video đầu ra.")
        self._init_source_state()

        self._add_source_panel("Nguồn render")
        self._build_cover_panel()
        self._build_render_panel()
        self._build_output_panel()
        self.update_config_summary()

    def _build_cover_panel(self) -> None:
        _overlay, overlay_layout = self.config_panel("Style / Vị trí", "Che phụ đề/chữ cũ")
        self.cover_old = QCheckBox("Che vùng phụ đề/chữ cũ bằng lớp phủ")
        self.cover_old.setChecked(True)
        self.auto_text_region = QCheckBox("Auto dò chữ khác ngôn ngữ đầu ra và blur đúng vị trí")
        self.auto_text_region.setChecked(True)
        self.ocr_remove_watermarks = QCheckBox("Xóa watermark/credit nếu OCR phát hiện")
        self.ocr_remove_watermarks.setChecked(True)

        overlay_row = QHBoxLayout()
        overlay_row.setSpacing(10)
        overlay_row.addWidget(_option_card(self.cover_old))
        overlay_row.addWidget(_option_card(self.auto_text_region))
        overlay_row.addWidget(_option_card(self.ocr_remove_watermarks))
        overlay_layout.addLayout(overlay_row)

        self.cover_percent = QSpinBox()
        self.cover_percent.setRange(5, 45)
        self.cover_percent.setValue(22)
        self.cover_percent.setSuffix("%")

        self.cover_opacity = QSpinBox()
        self.cover_opacity.setRange(20, 100)
        self.cover_opacity.setValue(78)
        self.cover_opacity.setSuffix("%")

        self.ocr_target_language = _ocr_language_combo()

        self.ocr_sample_count = QSpinBox()
        self.ocr_sample_count.setRange(1, 12)
        self.ocr_sample_count.setValue(8)
        self.ocr_scan_every_frame = QCheckBox("Quét OCR toàn bộ frame (rất chậm)")
        self.ocr_scan_every_frame.setChecked(False)

        self.ocr_min_confidence = QSpinBox()
        self.ocr_min_confidence.setRange(10, 95)
        self.ocr_min_confidence.setValue(45)
        self.ocr_min_confidence.setSuffix("%")

        self.ocr_blur_strength = QSpinBox()
        self.ocr_blur_strength.setRange(1, 60)
        self.ocr_blur_strength.setValue(34)

        self.ocr_tesseract_path = QLineEdit()
        self.ocr_tesseract_path.setPlaceholderText(
            "Để trống dùng PATH/config, ví dụ C:\\Program Files\\Tesseract-OCR\\tesseract.exe"
        )

        overlay_layout.addWidget(_option_card(self.ocr_scan_every_frame))
        overlay_layout.addLayout(
            _settings_grid(
                [
                    _setting_card("Vùng che đáy", self.cover_percent, "Vùng đáy video dùng để che subtitle/chữ cũ."),
                    _setting_card("Độ đậm lớp phủ", self.cover_opacity, "Tăng nếu chữ cũ vẫn còn thấy sau khi render."),
                    _setting_card(
                        "Ngôn ngữ OCR đích", self.ocr_target_language, "Để trống sẽ tự lấy theo ngôn ngữ đầu ra/phụ đề."
                    ),
                    _setting_card(
                        "Số frame dò OCR",
                        self.ocr_sample_count,
                        "Nhiều frame hơn sẽ bắt chữ ổn hơn nhưng xử lý chậm hơn.",
                    ),
                    _setting_card(
                        "Ngưỡng tin cậy OCR",
                        self.ocr_min_confidence,
                        "Loại bớt box OCR sai bằng ngưỡng tin cậy tối thiểu.",
                    ),
                    _setting_card("Blur strength OCR", self.ocr_blur_strength, "Độ mờ áp vào đúng vùng chữ lạ."),
                    _setting_card(
                        "Đường dẫn Tesseract",
                        self.ocr_tesseract_path,
                        "Cho phép chỉ rõ file tesseract.exe khi máy chưa có PATH.",
                    ),
                ],
                columns=3,
            )
        )

    def _build_render_panel(self) -> None:
        _render, render_layout = self.config_panel("Render", "Đốt phụ đề mới và render")
        self.burn_subtitle = QCheckBox("Đốt phụ đề mới vào video")
        self.burn_subtitle.setChecked(True)
        self.use_voice = QCheckBox("Mix audio lồng tiếng nếu có")
        self.use_voice.setChecked(True)

        render_row = QHBoxLayout()
        render_row.setSpacing(10)
        render_row.addWidget(_option_card(self.burn_subtitle))
        render_row.addWidget(_option_card(self.use_voice))
        render_layout.addLayout(render_row)

        self.original_volume = QSlider(Qt.Orientation.Horizontal)
        self.original_volume.setRange(0, 100)
        self.original_volume.setValue(15)
        self.original_volume.setMinimumWidth(220)

        self.voice_volume = QSpinBox()
        self.voice_volume.setRange(50, 300)
        self.voice_volume.setValue(105)
        self.voice_volume.setSuffix("%")

        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])

        self.aspect_ratio = QComboBox()
        self.aspect_ratio.addItem("Giữ nguyên video", "keep")
        self.aspect_ratio.addItem("16:9 YouTube ngang", "16:9")
        self.aspect_ratio.addItem("9:16 Shorts/TikTok", "9:16")
        self.aspect_ratio.addItem("1:1 vuông", "1:1")
        _set_combo_data(self.aspect_ratio, "9:16")

        self.resolution = QComboBox()
        self.resolution.addItem("720p", 720)
        self.resolution.addItem("1080p", 1080)
        self.resolution.addItem("1440p", 1440)
        self.resolution.setCurrentIndex(1)

        self.render_speed = QComboBox()
        self.render_speed.addItem("Render nhanh", "fast")
        self.render_speed.addItem("Cân bằng", "balanced")
        self.render_speed.addItem("Chất lượng cao", "quality")
        self.render_speed.setCurrentIndex(1)

        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(20)

        self.output_name = QLineEdit()
        self.output_name.setPlaceholderText("Để trống sẽ tự đặt tên output")

        render_layout.addLayout(
            _settings_grid(
                [
                    _setting_card("Âm gốc khi mix", self.original_volume, "Giữ thấp để voice mới không bị lấn."),
                    _setting_card("Âm voice mới", self.voice_volume, "Tăng nếu bản lồng tiếng nghe nhỏ."),
                    _setting_card("Tỷ lệ video", self.aspect_ratio, "Chọn 9:16 cho Shorts/TikTok, 16:9 cho YouTube."),
                    _setting_card("Kích cỡ video", self.resolution, "Chiều cao đích cho 16:9/9:16/1:1."),
                    _setting_card(
                        "Tốc độ render", self.render_speed, "Nhanh hơn sẽ nhẹ hơn nhưng chất lượng thấp hơn."
                    ),
                    _setting_card("Encoder", self.encoder, "Dùng libx264 nếu không chắc GPU hỗ trợ."),
                    _setting_card("CRF", self.crf, "Số thấp hơn = nét hơn, file nặng hơn."),
                    _setting_card("Output name", self.output_name, "Để trống để tự tạo tên file."),
                ],
                columns=2,
            )
        )

    def _build_output_panel(self) -> None:
        _log, log_layout = self.panel("Kết quả render")
        row, buttons = self.button_row([("preview", "Render thử 5 giây"), ("render", "Render video")])
        buttons["render"].setObjectName("primaryButton")
        buttons["preview"].clicked.connect(lambda: self.render_requested.emit(True))
        buttons["render"].clicked.connect(lambda: self.render_requested.emit(False))
        log_layout.addLayout(row)
        self._add_result_action_buttons(log_layout)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Kết quả render sẽ hiển thị ở đây")
        log_layout.addWidget(self.output)

    def options_payload(self) -> dict:
        target_width, target_height = _target_size(
            str(self.aspect_ratio.currentData() or "keep"),
            int(self.resolution.currentData() or 1080),
        )
        return {
            "burn_subtitle": self.burn_subtitle.isChecked(),
            "cover_old_subtitle": self.cover_old.isChecked(),
            "cover_bottom_percent": self.cover_percent.value() / 100.0,
            "cover_opacity": self.cover_opacity.value() / 100.0,
            "original_audio_volume": self.original_volume.value() / 100.0,
            "voice_volume": self.voice_volume.value() / 100.0,
            "crf": self.crf.value(),
            "encoder": self.encoder.currentText(),
            "render_speed": str(self.render_speed.currentData() or "balanced"),
            "target_width": target_width,
            "target_height": target_height,
            "aspect_ratio": str(self.aspect_ratio.currentData() or "keep"),
            "resolution": int(self.resolution.currentData() or 1080),
            "use_voice": self.use_voice.isChecked(),
            "ocr_mask_enabled": self.auto_text_region.isChecked(),
            "ocr_target_language": str(self.ocr_target_language.currentData() or "").strip(),
            "ocr_sample_count": int(self.ocr_sample_count.value()),
            "ocr_scan_every_frame": self.ocr_scan_every_frame.isChecked(),
            "ocr_min_confidence": float(self.ocr_min_confidence.value()),
            "ocr_blur_strength": int(self.ocr_blur_strength.value()),
            "ocr_remove_watermarks": self.ocr_remove_watermarks.isChecked(),
            "ocr_tesseract_path": self.ocr_tesseract_path.text().strip(),
            "output_name": self.output_name.text().strip(),
        }

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                "Che chữ cũ" if self.cover_old.isChecked() else "Không che",
                str(self.aspect_ratio.currentData() or ""),
                self.resolution.currentText(),
                self.render_speed.currentText(),
                f"CRF {self.crf.value()}",
                "OCR blur" if self.auto_text_region.isChecked() else "Không OCR blur",
            ]
        )


def _status_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setMinimumHeight(54)
    label.setMinimumWidth(0)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
    label.setObjectName("statusCard")
    return label


def _status_label_text(title: str, value: str, empty: str) -> str:
    detail = _wrap_status_path(value) if value else html.escape(empty)
    return f"<b>{html.escape(title)}</b><br>{detail}"


def _wrap_status_path(path: str) -> str:
    escaped = html.escape(path)
    for token in ("\\", "/", "_", "-", " "):
        escaped = escaped.replace(token, f"{token}<wbr>")
    return escaped


def _option_card(widget: QCheckBox) -> QFrame:
    frame = QFrame()
    frame.setObjectName("optionCard")
    frame.setMinimumHeight(44)
    frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 8, 12, 8)
    layout.addWidget(widget)
    return frame


def _setting_card(title: str, widget: QWidget, hint: str = "") -> QFrame:
    frame = QFrame()
    frame.setObjectName("settingCard")
    frame.setMinimumHeight(116)
    frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    title_label = QLabel(title)
    title_label.setObjectName("fieldLabel")
    layout.addWidget(title_label)
    if hint:
        hint_label = QLabel(hint)
        hint_label.setObjectName("fieldHint")
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)
    widget.setMinimumHeight(32)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    layout.addWidget(widget)
    return frame


def _settings_grid(cards: list[QFrame], columns: int) -> QGridLayout:
    grid = QGridLayout()
    grid.setSpacing(10)
    for index, card in enumerate(cards):
        grid.addWidget(card, index // columns, index % columns)
    for column in range(columns):
        grid.setColumnStretch(column, 1)
    return grid


def _target_size(aspect_ratio: str, resolution: int) -> tuple[int, int]:
    resolution = max(360, int(resolution or 1080))
    if aspect_ratio == "16:9":
        return int(round(resolution * 16 / 9)), resolution
    if aspect_ratio == "9:16":
        return resolution, int(round(resolution * 16 / 9))
    if aspect_ratio == "1:1":
        return resolution, resolution
    return 0, 0


def _set_combo_data(combo: QComboBox, value: object) -> None:
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)


def _existing_file(path: str) -> bool:
    try:
        return bool(path) and Path(path).is_file()
    except OSError:
        return False


def _open_button(label: str, path: str) -> QPushButton:
    button = QPushButton(label)
    button.setEnabled(_existing_file(path))
    button.setMinimumWidth(88)
    button.clicked.connect(
        lambda _checked=False, target=path: (
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target)))) if _existing_file(target) else None
        )
    )
    return button


def _display_lane_name(value: str) -> str:
    return (value or "Luồng 1").replace("Luong", "Luồng")


def _display_batch_state(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if text == "WAITING":
        return "Đang chờ"
    if text == "STARTED":
        return "Bắt đầu"
    if text == "LOADING_CONFIG":
        return "Đang tải cấu hình"
    workflow_states = {
        "WORKFLOW_INPUT": "Nhan video goc",
        "WORKFLOW_AUDIO": "Dang tach audio",
        "WORKFLOW_LANGUAGE": "Dang nhan dien ngon ngu",
        "WORKFLOW_STT_SRT": "Dang STT/SRT",
        "WORKFLOW_TRANSLATE": "Dang dich",
        "WORKFLOW_TTS": "Dang tao voice",
        "WORKFLOW_SYNC_VOICE": "Dang can voice",
        "WORKFLOW_OCR": "Dang OCR",
        "WORKFLOW_BLUR": "Dang blur chu cu",
        "WORKFLOW_SUBTITLE": "Dang de phu de moi",
        "WORKFLOW_MERGE": "Dang ghep audio/video",
        "WORKFLOW_RENDER": "Dang render final",
    }
    if text in workflow_states:
        return workflow_states[text]
    if text.startswith("RENDERING_ATTEMPT_"):
        return "Đang render"
    if text.startswith("EVALUATING_QUALITY"):
        return "Đánh giá chất lượng"
    if text.startswith("EVALUATING_SPEED"):
        return "Đánh giá tốc độ"
    if text == "OPTIMIZING_QUALITY":
        return "Tối ưu chất lượng"
    if text == "OPTIMIZING_SPEED":
        return "Tối ưu tốc độ"
    if text == "PASSED":
        return "Đạt"
    if text in {"FAILED_AFTER_RETRY", "FAILED_NEED_MANUAL_CHECK", "NEED_MANUAL_CHECK"}:
        return "Cần kiểm tra"
    if text == "ERROR":
        return "Lỗi"
    if text == "SKIPPED":
        return "Bỏ qua"
    return text.replace("_", " ").title()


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
