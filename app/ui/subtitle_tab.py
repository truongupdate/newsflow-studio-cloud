from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
)

from app.core.stt_presets import DEFAULT_STT_PRESET, STT_PRESET_CHOICES
from app.core.subtitle import SubtitleDocument, SubtitleProcessor, ms_to_srt_time
from app.core.subtitle_matcher import (
    DEFAULT_MATCH_THRESHOLD,
    best_subtitle_match,
    match_videos_to_subtitles,
)
from app.ui.base_tab import BaseTab
from app.ui.quality_controls import setting_card, settings_grid


def _set_combo_data(combo: QComboBox, target: object) -> bool:
    for index in range(combo.count()):
        if combo.itemData(index) == target:
            combo.setCurrentIndex(index)
            return True
    return False


class SubtitleTab(BaseTab):
    create_srt_requested = Signal()
    document_changed = Signal(object, str)
    # Phát ra danh sách (video_path, subtitle_path) đã auto match cho chế độ batch.
    batch_subtitles_matched = Signal(list)

    def __init__(self):
        super().__init__("Vietsub / SRT", "Tạo, import, sửa timing, chuẩn hóa và xuất SRT/ASS.")
        self.processor = SubtitleProcessor()
        self.document = SubtitleDocument()
        self.current_video_path = ""
        self.current_subtitle_path = ""
        self.document_video_path = ""
        self.batch_video_paths: list[str] = []

        _actions, layout = self.panel("Thao tác phụ đề")
        self.current_video_label = QLabel("Video đang chọn: chưa có")
        self.current_video_label.setWordWrap(True)
        self.current_subtitle_label = QLabel("SRT hiện tại: chưa có")
        self.current_subtitle_label.setWordWrap(True)
        layout.addWidget(self.current_video_label)
        layout.addWidget(self.current_subtitle_label)

        row, self.buttons = self.button_row(
            [
                ("create", "Tạo SRT"),
                ("import", "Import SRT"),
                ("match", "Auto match SRT"),
                ("timing", "Sửa timing"),
                ("export_srt", "Export SRT"),
                ("export_ass", "Export ASS"),
            ]
        )
        layout.addLayout(row)

        match_row = QHBoxLayout()
        match_row.setSpacing(8)
        match_row.addWidget(QLabel("Ngưỡng tương đồng"))
        self.match_threshold = QDoubleSpinBox()
        self.match_threshold.setRange(0.0, 1.0)
        self.match_threshold.setSingleStep(0.05)
        self.match_threshold.setDecimals(2)
        self.match_threshold.setValue(DEFAULT_MATCH_THRESHOLD)
        self.match_threshold.setToolTip(
            "Chỉ nhận file .srt/.ass có tên gần giống video đạt từ ngưỡng này trở lên (0..1)."
        )
        match_row.addWidget(self.match_threshold)
        match_row.addStretch(1)
        layout.addLayout(match_row)

        self.buttons["create"].clicked.connect(self.create_srt_requested.emit)
        self.buttons["import"].clicked.connect(self.import_srt)
        self.buttons["match"].clicked.connect(self.auto_match_subtitle)
        self.buttons["timing"].clicked.connect(self.clean_timing)
        self.buttons["export_srt"].clicked.connect(lambda: self.export_dialog("srt"))
        self.buttons["export_ass"].clicked.connect(lambda: self.export_dialog("ass"))

        _quality, quality_layout = self.config_panel("Nhận diện", "Tốc độ / chất lượng STT")
        self.stt_model = QComboBox()
        for label, value in STT_PRESET_CHOICES:
            self.stt_model.addItem(label, value)
        _set_combo_data(self.stt_model, DEFAULT_STT_PRESET)

        self.stt_language = QComboBox()
        self.stt_language.addItem("Tự nhận diện", "")
        self.stt_language.addItem("Tiếng Việt", "vi")
        self.stt_language.addItem("English", "en")
        self.stt_language.addItem("Japanese", "ja")
        self.stt_language.addItem("Korean", "ko")
        self.stt_language.addItem("Chinese", "zh")

        self.stt_postprocess = QComboBox()
        self.stt_postprocess.addItem("Nhanh - sửa timing cơ bản", "fast")
        self.stt_postprocess.addItem("Cân bằng - sửa timing + chia dòng", "balanced")
        self.stt_postprocess.addItem("Kỹ hơn - chia dòng ngắn hơn", "quality")
        self.stt_postprocess.setCurrentIndex(1)

        quality_layout.addLayout(
            settings_grid(
                [
                    setting_card(
                        "Model nhận diện",
                        self.stt_model,
                        "large-v3-turbo dùng faster-whisper/CTranslate2 và tự fallback khi runtime lỗi.",
                    ),
                    setting_card("Ngôn ngữ audio", self.stt_language, "Chọn đúng ngôn ngữ giúp Whisper ổn định hơn."),
                    setting_card(
                        "Xử lý sau STT", self.stt_postprocess, "Ảnh hưởng bước sửa timing và chia dòng phụ đề."
                    ),
                ],
                columns=3,
            )
        )

        _editor, editor_layout = self.panel("Editor SRT")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Start", "End", "Text"])
        self.table.setMinimumHeight(190)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        editor_layout.addWidget(self.table)
        self.raw_preview = QPlainTextEdit()
        self.raw_preview.setPlaceholderText("Preview nội dung phụ đề")
        self.raw_preview.setMinimumHeight(150)
        editor_layout.addWidget(self.raw_preview)
        self.update_config_summary()

    def set_current_video(self, path: str) -> None:
        self.current_video_path = path or ""
        if self.current_video_path:
            self.current_video_label.setText(f"Video đang chọn: {self.current_video_path}")
            self.buttons["create"].setToolTip("Tách audio bằng FFmpeg và tạo SRT bằng faster-whisper")
        else:
            self.current_video_label.setText("Video đang chọn: chưa có")

    def set_batch_videos(self, paths: list[str]) -> None:
        """Lưu danh sách video đang chọn để auto match hàng loạt."""

        self.batch_video_paths = [str(path) for path in (paths or []) if str(path or "").strip()]

    def auto_match_subtitle(self) -> None:
        """Tìm file .srt/.ass gần giống tên video nhất rồi nạp vào editor.

        Nếu đang chọn nhiều video thì khớp luôn cho cả danh sách và phát tín hiệu
        `batch_subtitles_matched` để main window nối vào batch.
        """

        if not self.current_video_path:
            self.log_requested.emit("Chưa chọn video nào để auto match phụ đề.")
            return

        threshold = float(self.match_threshold.value())
        folder = Path(self.current_video_path).parent
        match = best_subtitle_match(self.current_video_path, folder, threshold=threshold)
        if match is None:
            self.log_requested.emit(
                f"Không tìm thấy phụ đề .srt/.ass nào gần giống '{Path(self.current_video_path).name}' "
                f"(ngưỡng {threshold:.2f}) trong {folder}."
            )
        else:
            try:
                document = self.processor.load(match.subtitle_path)
            except (OSError, ValueError) as error:
                self.log_requested.emit(f"Không đọc được phụ đề {match.subtitle_path}: {error}")
                return
            self.load_document(document, match.subtitle_path)
            self.log_requested.emit(
                f"Auto match: {Path(match.subtitle_path).name} (độ giống {match.score:.0%}) cho "
                f"{Path(self.current_video_path).name}."
            )

        self._auto_match_batch(threshold)

    def _auto_match_batch(self, threshold: float) -> None:
        videos = [path for path in self.batch_video_paths if path and Path(path).is_file()]
        if len(videos) <= 1:
            return
        matches = match_videos_to_subtitles(videos, threshold=threshold)
        if not matches:
            self.log_requested.emit("Auto match hàng loạt: không có video nào tìm được phụ đề gần giống.")
            return
        pairs = [(match.video_path, match.subtitle_path) for match in matches]
        for match in matches:
            self.log_requested.emit(
                f"Auto match batch: {Path(match.video_path).name} -> {Path(match.subtitle_path).name} "
                f"({match.score:.0%})."
            )
        self.log_requested.emit(f"Auto match hàng loạt: ghép được {len(pairs)}/{len(videos)} video với phụ đề.")
        self.batch_subtitles_matched.emit(pairs)

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.buttons["create"].setEnabled(not busy)
        self.buttons["import"].setEnabled(not busy)
        self.buttons["match"].setEnabled(not busy)
        self.buttons["timing"].setEnabled(not busy)
        if message:
            self.current_subtitle_label.setText(message)

    def stt_options(self) -> dict:
        language = str(self.stt_language.currentData() or "").strip() or None
        return {
            "model_name": str(self.stt_model.currentData() or DEFAULT_STT_PRESET),
            "language": language,
            "postprocess": str(self.stt_postprocess.currentData() or "balanced"),
        }

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                str(self.stt_model.currentData() or DEFAULT_STT_PRESET),
                self.stt_language.currentText(),
                self.stt_postprocess.currentText(),
                "SRT/ASS",
            ]
        )

    def restore_default_config(self) -> None:
        _set_combo_data(self.stt_model, DEFAULT_STT_PRESET)
        if self.stt_language.count():
            self.stt_language.setCurrentIndex(0)
        _set_combo_data(self.stt_postprocess, "balanced")
        self.update_config_summary()

    def load_document(self, document: SubtitleDocument, source_path: str = "") -> None:
        self.document = document
        self.current_subtitle_path = source_path
        self.document_video_path = self.current_video_path
        self.refresh_table()
        if source_path:
            self.current_subtitle_label.setText(f"SRT hiện tại: {source_path}")
        else:
            self.current_subtitle_label.setText(f"SRT hiện tại: {len(document.lines)} dòng")
        self.log_requested.emit(f"Đã nạp phụ đề: {len(document.lines)} dòng")
        self.document_changed.emit(document, source_path)

    def clear_document(self, *, emit: bool = True) -> None:
        self.document = SubtitleDocument()
        self.current_subtitle_path = ""
        self.document_video_path = ""
        self.refresh_table()
        self.current_subtitle_label.setText("SRT hiện tại: chưa có")
        self.raw_preview.clear()
        if emit:
            self.document_changed.emit(self.document, "")

    def import_srt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import SRT", "", "Subtitle (*.srt)")
        if not path:
            return
        self.load_document(self.processor.load_srt(path), path)

    def clean_timing(self) -> None:
        if not self.document.lines:
            self.log_requested.emit("Chưa có phụ đề để sửa timing")
            return
        self.document = self.processor.clean_timing(self.document)
        self.document = self.processor.split_long_lines(self.document)
        self.refresh_table()
        self.log_requested.emit("Đã sửa timing cơ bản và chia dòng dài")

    def export_dialog(self, suffix: str) -> None:
        if not self.document.lines:
            self.log_requested.emit("Chưa có phụ đề để export")
            return
        default_name = "subtitles"
        if self.current_video_path:
            default_name = Path(self.current_video_path).stem
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export {suffix.upper()}", f"{default_name}.{suffix}", f"*.{suffix}"
        )
        if not path:
            return
        if suffix == "srt":
            self.processor.write_srt(self.document, path, use_translation=True)
        else:
            self.processor.write_ass(self.document, path, use_translation=True)
        self.current_subtitle_path = path
        self.current_subtitle_label.setText(f"SRT hiện tại: {path}")
        self.log_requested.emit(f"Đã export phụ đề: {path}")

    def refresh_table(self) -> None:
        self.table.setRowCount(len(self.document.lines))
        blocks = []
        for row, line in enumerate(self.document.lines):
            values = [
                str(line.index),
                ms_to_srt_time(line.start_ms),
                ms_to_srt_time(line.end_ms),
                line.translation or line.text,
            ]
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
            blocks.append(line.translation or line.text)
        self.raw_preview.setPlainText("\n\n".join(blocks))
