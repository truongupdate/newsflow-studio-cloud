from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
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
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app.core.media_probe import MediaInfo
from app.core.old_subtitle_cleaner import SubtitleCleanOptions, default_clean_options
from app.core.subtitle import SUBTITLE_STYLE_PRESETS, SubtitleDocument, SubtitleStyle, ms_to_srt_time
from app.ui.base_tab import BaseTab


class SubtitleStyleTab(BaseTab):
    video_selected = Signal(str)
    subtitle_selected = Signal(str)
    export_srt_requested = Signal()
    export_ass_requested = Signal()
    save_preset_requested = Signal(str)
    preview_frame_requested = Signal()
    preview_clip_requested = Signal()
    render_test_requested = Signal()
    render_full_requested = Signal()
    open_output_requested = Signal()

    def __init__(self):
        super().__init__("Subtitle Style / Blur", "Tạo ASS style, che phụ đề cũ, preview và render thật bằng FFmpeg.")
        self.document = SubtitleDocument()
        self.current_video_path = ""
        self.current_subtitle_path = ""
        self.media_info: MediaInfo | None = None
        self.custom_presets: dict[str, SubtitleStyle] = {}
        self.last_output_folder = ""
        self._loading_preset = False

        self._build_source_panel()
        self._build_style_panel()
        self._build_cleaner_panel()
        self._build_preview_panel()
        self._build_render_panel()
        self._populate_presets()
        self.apply_style(SUBTITLE_STYLE_PRESETS["YouTube Review"])

    def _build_source_panel(self) -> None:
        _frame, layout = self.panel("Nguồn dữ liệu")
        self.video_label = QLabel("Video gốc: chưa chọn")
        self.video_label.setWordWrap(True)
        self.video_info_label = QLabel("Duration: chưa đọc")
        self.video_info_label.setWordWrap(True)
        self.subtitle_label = QLabel("Subtitle: chưa chọn SRT/ASS")
        self.subtitle_label.setWordWrap(True)
        self.timing_warning = QLabel("")
        self.timing_warning.setWordWrap(True)
        self.timing_warning.setStyleSheet("color: #FFCF70;")
        layout.addWidget(self.video_label)
        layout.addWidget(self.video_info_label)
        layout.addWidget(self.subtitle_label)
        layout.addWidget(self.timing_warning)

        row, buttons = self.button_row([("video", "Chọn video gốc"), ("subtitle", "Chọn SRT/ASS")])
        layout.addLayout(row)
        buttons["video"].clicked.connect(self.choose_video)
        buttons["subtitle"].clicked.connect(self.choose_subtitle)

        self.subtitle_table = QTableWidget(0, 4)
        self.subtitle_table.setHorizontalHeaderLabels(["#", "Start", "End", "Text"])
        self.subtitle_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.subtitle_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.subtitle_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.subtitle_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.subtitle_table.setMinimumHeight(190)
        layout.addWidget(self.subtitle_table)

    def _build_style_panel(self) -> None:
        _frame, layout = self.panel("Subtitle style")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.preset_box = QComboBox()
        self.preset_box.currentIndexChanged.connect(self._on_preset_changed)
        self.preset_name = QLineEdit("Custom")
        self.font_name = QLineEdit("Arial")
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 180)
        self.font_size.setValue(46)
        self.text_color = QLineEdit("#FFFFFF")
        self.outline_color = QLineEdit("#000000")
        self.outline_width = QDoubleSpinBox()
        self.outline_width.setRange(0.0, 20.0)
        self.outline_width.setSingleStep(0.2)
        self.outline_width.setValue(3.4)
        self.shadow = QDoubleSpinBox()
        self.shadow.setRange(0.0, 20.0)
        self.shadow.setSingleStep(0.2)
        self.shadow.setValue(1.0)
        self.background_box = QCheckBox("Bật background box")
        self.background_opacity = QSpinBox()
        self.background_opacity.setRange(0, 100)
        self.background_opacity.setSuffix("%")
        self.background_opacity.setValue(42)
        self.position = QComboBox()
        for label, value in [("Top", "top"), ("Center", "center"), ("Bottom", "bottom"), ("Custom Y", "custom")]:
            self.position.addItem(label, value)
        self.position.setCurrentIndex(2)
        self.margin_vertical = QSpinBox()
        self.margin_vertical.setRange(0, 1000)
        self.margin_vertical.setValue(88)
        self.custom_y = QSpinBox()
        self.custom_y.setRange(0, 10000)
        self.custom_y.setValue(0)
        self.max_chars = QSpinBox()
        self.max_chars.setRange(12, 120)
        self.max_chars.setValue(42)
        self.max_lines = QComboBox()
        self.max_lines.addItem("1 dòng", 1)
        self.max_lines.addItem("2 dòng", 2)
        self.max_lines.setCurrentIndex(1)
        self.center_align = QCheckBox("Căn giữa phụ đề")
        self.center_align.setChecked(True)
        self.bold = QCheckBox("Bold")
        self.bold.setChecked(True)

        form.addRow("Preset", self.preset_box)
        form.addRow("Tên preset lưu", self.preset_name)
        form.addRow("Font name", self.font_name)
        form.addRow("Font size", self.font_size)
        form.addRow("Màu chữ", _color_row(self.text_color, self._pick_text_color))
        form.addRow("Màu viền", _color_row(self.outline_color, self._pick_outline_color))
        form.addRow("Độ dày viền", self.outline_width)
        form.addRow("Shadow", self.shadow)
        form.addRow("", self.background_box)
        form.addRow("Background opacity", self.background_opacity)
        form.addRow("Vị trí", self.position)
        form.addRow("Margin vertical", self.margin_vertical)
        form.addRow("Custom Y", self.custom_y)
        form.addRow("Max characters/line", self.max_chars)
        form.addRow("Tự xuống dòng", self.max_lines)
        form.addRow("", self.center_align)
        form.addRow("", self.bold)
        layout.addLayout(form)

        row, buttons = self.button_row([("save", "Lưu preset"), ("srt", "Xuất SRT sạch"), ("ass", "Xuất ASS style")])
        layout.addLayout(row)
        buttons["save"].clicked.connect(
            lambda: self.save_preset_requested.emit(self.preset_name.text().strip() or "Custom")
        )
        buttons["srt"].clicked.connect(self.export_srt_requested.emit)
        buttons["ass"].clicked.connect(self.export_ass_requested.emit)

    def _build_cleaner_panel(self) -> None:
        _frame, layout = self.panel("Blur / Che phụ đề cũ")
        form = QFormLayout()
        self.blur_enabled = QCheckBox("Blur vùng phụ đề cũ")
        self.blur_enabled.setChecked(True)
        self.box_enabled = QCheckBox("Che bằng box màu")
        self.crop_enabled = QCheckBox("Crop vùng phụ đề cũ")
        self.mask_x = QSpinBox()
        self.mask_y = QSpinBox()
        self.mask_w = QSpinBox()
        self.mask_h = QSpinBox()
        for spin in (self.mask_x, self.mask_y, self.mask_w, self.mask_h):
            spin.setRange(0, 10000)
        self.mask_x.setValue(0)
        self.mask_y.setValue(850)
        self.mask_w.setValue(1920)
        self.mask_h.setValue(230)
        self.blur_strength = QSpinBox()
        self.blur_strength.setRange(1, 40)
        self.blur_strength.setValue(12)
        self.box_color = QLineEdit("#000000")
        self.box_opacity = QSpinBox()
        self.box_opacity.setRange(0, 100)
        self.box_opacity.setSuffix("%")
        self.box_opacity.setValue(78)

        form.addRow("", self.blur_enabled)
        form.addRow("", self.box_enabled)
        form.addRow("", self.crop_enabled)
        form.addRow("X", self.mask_x)
        form.addRow("Y", self.mask_y)
        form.addRow("Width", self.mask_w)
        form.addRow("Height", self.mask_h)
        form.addRow("Blur strength", self.blur_strength)
        form.addRow("Box color", _color_row(self.box_color, self._pick_box_color))
        form.addRow("Box opacity", self.box_opacity)
        layout.addLayout(form)

        row, buttons = self.button_row(
            [
                ("source", "Preset đáy video"),
                ("vertical", "Preset 9:16"),
                ("wide", "Preset 16:9"),
                ("preview", "Preview ảnh frame"),
            ]
        )
        layout.addLayout(row)
        buttons["source"].clicked.connect(lambda: self.apply_mask_preset("source"))
        buttons["vertical"].clicked.connect(lambda: self.apply_mask_preset("9:16"))
        buttons["wide"].clicked.connect(lambda: self.apply_mask_preset("16:9"))
        buttons["preview"].clicked.connect(self.preview_frame_requested.emit)

    def _build_preview_panel(self) -> None:
        _frame, layout = self.panel("Preview")
        self.preview_status = QLabel("Chưa tạo preview")
        self.preview_status.setWordWrap(True)
        layout.addWidget(self.preview_status)
        row = QHBoxLayout()
        self.before_preview = _preview_label("Frame gốc")
        self.after_preview = _preview_label("Sau blur + subtitle")
        row.addWidget(self.before_preview, 1)
        row.addWidget(self.after_preview, 1)
        layout.addLayout(row)

        action_row, buttons = self.button_row([("frame", "Render thử frame"), ("clip", "Preview 5 giây")])
        layout.addLayout(action_row)
        buttons["frame"].clicked.connect(self.preview_frame_requested.emit)
        buttons["clip"].clicked.connect(self.preview_clip_requested.emit)

    def _build_render_panel(self) -> None:
        _frame, layout = self.panel("Render test / full")
        form = QFormLayout()
        self.encoder = QComboBox()
        self.encoder.addItems(["libx264"])
        self.render_speed = QComboBox()
        self.render_speed.addItem("Render nhanh", "fast")
        self.render_speed.addItem("Cân bằng", "balanced")
        self.render_speed.addItem("Chất lượng cao", "quality")
        self.render_speed.setCurrentIndex(1)
        self.crf = QSpinBox()
        self.crf.setRange(12, 35)
        self.crf.setValue(22)
        self.output_name = QLineEdit()
        self.output_name.setPlaceholderText("Để trống sẽ tự đặt tên")
        form.addRow("Encoder", self.encoder)
        form.addRow("Tốc độ render", self.render_speed)
        form.addRow("CRF", self.crf)
        form.addRow("Output name", self.output_name)
        layout.addLayout(form)

        row, buttons = self.button_row(
            [
                ("test", "Render test 5 giây"),
                ("full", "Render full video"),
                ("open", "Mở output folder"),
            ]
        )
        layout.addLayout(row)
        buttons["test"].clicked.connect(self.render_test_requested.emit)
        buttons["full"].clicked.connect(self.render_full_requested.emit)
        buttons["open"].clicked.connect(self.open_output_requested.emit)
        self.render_buttons = buttons

        self.output_log = QPlainTextEdit()
        self.output_log.setReadOnly(True)
        self.output_log.setMinimumHeight(120)
        self.output_log.setPlaceholderText("Kết quả export/render sẽ hiển thị ở đây")
        layout.addWidget(self.output_log)

    def choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video gốc", "", "Video (*.mp4 *.mov *.mkv *.avi *.webm);;All files (*.*)"
        )
        if path:
            self.video_selected.emit(path)

    def choose_subtitle(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn file SRT/ASS", "", "Subtitle (*.srt *.ass *.ssa);;All files (*.*)"
        )
        if path:
            self.subtitle_selected.emit(path)

    def set_current_video(self, path: str, media_info: MediaInfo | None = None) -> None:
        self.current_video_path = path or ""
        self.media_info = media_info
        if not path:
            self.video_label.setText("Video gốc: chưa chọn")
            self.video_info_label.setText("Duration: chưa đọc")
            return
        self.video_label.setText(f"Video gốc: {path}")
        if media_info:
            self.video_info_label.setText(
                f"Duration: {media_info.duration:.2f}s | Resolution: {media_info.resolution} | FPS: {media_info.fps or 'unknown'}"
            )
            self.apply_mask_preset("source", silent=True)
        else:
            self.video_info_label.setText("Duration: chưa đọc được bằng ffprobe")

    def set_subtitle_document(
        self, document: SubtitleDocument, source_path: str = "", warnings: list[str] | None = None
    ) -> None:
        self.document = document
        self.current_subtitle_path = source_path
        self.subtitle_label.setText(f"Subtitle: {source_path or f'{len(document.lines)} dòng'}")
        self.subtitle_table.setRowCount(len(document.lines))
        for row, line in enumerate(document.lines):
            values = [
                str(line.index),
                ms_to_srt_time(line.start_ms),
                ms_to_srt_time(line.end_ms),
                line.translation or line.text,
            ]
            for col, value in enumerate(values):
                self.subtitle_table.setItem(row, col, QTableWidgetItem(value))
        if warnings:
            self.timing_warning.setText("Lỗi timing:\n" + "\n".join(warnings[:8]))
        else:
            self.timing_warning.setText("")

    def clear_subtitle_document(self) -> None:
        self.document = SubtitleDocument()
        self.current_subtitle_path = ""
        self.subtitle_label.setText("Subtitle: chưa chọn SRT/ASS")
        self.subtitle_table.setRowCount(0)
        self.timing_warning.setText("")
        self.preview_status.setText("Chưa tạo preview")
        self.before_preview.clear()
        self.before_preview.setText("Frame gốc")
        self.after_preview.clear()
        self.after_preview.setText("Sau blur + subtitle")
        self.output_log.clear()

    def style_options(self) -> SubtitleStyle:
        return SubtitleStyle(
            name=self.preset_name.text().strip() or "Custom",
            font_name=self.font_name.text().strip() or "Arial",
            font_size=self.font_size.value(),
            primary_color=self.text_color.text().strip(),
            outline_color=self.outline_color.text().strip(),
            outline_width=self.outline_width.value(),
            shadow=self.shadow.value(),
            background_box=self.background_box.isChecked(),
            background_opacity=self.background_opacity.value(),
            background_color="#000000",
            position=str(self.position.currentData() or "bottom"),
            margin_vertical=self.margin_vertical.value(),
            custom_y=self.custom_y.value(),
            max_chars_per_line=self.max_chars.value(),
            max_lines=int(self.max_lines.currentData() or 2),
            center_align=self.center_align.isChecked(),
            bold=self.bold.isChecked(),
        ).normalized()

    def clean_options(self) -> SubtitleCleanOptions:
        return SubtitleCleanOptions(
            x=self.mask_x.value(),
            y=self.mask_y.value(),
            width=self.mask_w.value(),
            height=self.mask_h.value(),
            blur_enabled=self.blur_enabled.isChecked(),
            blur_strength=self.blur_strength.value(),
            box_enabled=self.box_enabled.isChecked(),
            box_color=self.box_color.text().strip(),
            box_opacity=self.box_opacity.value(),
            crop_enabled=self.crop_enabled.isChecked(),
        )

    def render_payload(self) -> dict:
        return {
            "encoder": self.encoder.currentText(),
            "render_speed": str(self.render_speed.currentData() or "balanced"),
            "crf": self.crf.value(),
            "output_name": self.output_name.text().strip(),
        }

    def set_preview_images(self, before_path: str, after_path: str) -> None:
        self._set_pixmap(self.before_preview, before_path)
        self._set_pixmap(self.after_preview, after_path)
        self.preview_status.setText(f"Preview đã tạo:\nTrước: {before_path}\nSau: {after_path}")

    def set_result(self, text: str, output_folder: str = "") -> None:
        self.output_log.setPlainText(text)
        if output_folder:
            self.last_output_folder = output_folder

    def set_busy(self, busy: bool, message: str = "") -> None:
        for widget in self.findChildren(QWidget):
            if isinstance(widget, (QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QCheckBox)):
                widget.setEnabled(not busy)
        if message:
            self.preview_status.setText(message)

    def suggest_preview_timestamp(self) -> float:
        if self.document.lines:
            return max(0.0, self.document.lines[0].start_ms / 1000.0 + 0.08)
        return 0.0

    def apply_mask_preset(self, ratio: str, silent: bool = False) -> None:
        width = 1080 if ratio == "9:16" else 1920
        height = 1920 if ratio == "9:16" else 1080
        if ratio == "source" and self.media_info:
            width = int(self.media_info.width or width)
            height = int(self.media_info.height or height)
        options = default_clean_options(width, height, ratio=ratio)
        self.mask_x.setValue(options.x)
        self.mask_y.setValue(options.y)
        self.mask_w.setValue(options.width)
        self.mask_h.setValue(options.height)
        if not silent:
            self.log_requested.emit(
                f"Đã áp preset vùng đáy {ratio}: x={options.x}, y={options.y}, w={options.width}, h={options.height}"
            )

    def load_custom_presets(self, presets: dict[str, dict]) -> None:
        self.custom_presets = {name: SubtitleStyle.from_dict(payload) for name, payload in presets.items()}
        self._populate_presets()

    def apply_style(self, style: SubtitleStyle) -> None:
        style = style.normalized()
        self.preset_name.setText(style.name)
        self.font_name.setText(style.font_name)
        self.font_size.setValue(style.font_size)
        self.text_color.setText(style.primary_color)
        self.outline_color.setText(style.outline_color)
        self.outline_width.setValue(style.outline_width)
        self.shadow.setValue(style.shadow)
        self.background_box.setChecked(style.background_box)
        self.background_opacity.setValue(style.background_opacity)
        for index in range(self.position.count()):
            if self.position.itemData(index) == style.position:
                self.position.setCurrentIndex(index)
                break
        self.margin_vertical.setValue(style.margin_vertical)
        self.custom_y.setValue(style.custom_y)
        self.max_chars.setValue(style.max_chars_per_line)
        self.max_lines.setCurrentIndex(0 if style.max_lines == 1 else 1)
        self.center_align.setChecked(style.center_align)
        self.bold.setChecked(style.bold)

    def _populate_presets(self) -> None:
        self._loading_preset = True
        current = self.preset_box.currentText()
        self.preset_box.clear()
        for name, style in SUBTITLE_STYLE_PRESETS.items():
            self.preset_box.addItem(name, ("builtin", name))
            self.preset_box.setItemData(self.preset_box.count() - 1, style.to_dict(), Qt.ItemDataRole.UserRole + 1)
        for name, style in sorted(self.custom_presets.items()):
            self.preset_box.addItem(f"{name} (đã lưu)", ("custom", name))
            self.preset_box.setItemData(self.preset_box.count() - 1, style.to_dict(), Qt.ItemDataRole.UserRole + 1)
        index = self.preset_box.findText(current)
        self.preset_box.setCurrentIndex(index if index >= 0 else self.preset_box.findText("YouTube Review"))
        self._loading_preset = False

    def _on_preset_changed(self) -> None:
        if self._loading_preset:
            return
        payload = self.preset_box.currentData(Qt.ItemDataRole.UserRole + 1)
        if isinstance(payload, dict):
            self.apply_style(SubtitleStyle.from_dict(payload))

    def _set_pixmap(self, label: QLabel, path: str) -> None:
        pixmap = QPixmap(path)
        if pixmap.isNull():
            label.setText(f"Không đọc được ảnh:\n{path}")
            return
        label.setPixmap(
            pixmap.scaled(label.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )

    def _pick_text_color(self) -> None:
        _pick_color(self, self.text_color)

    def _pick_outline_color(self) -> None:
        _pick_color(self, self.outline_color)

    def _pick_box_color(self) -> None:
        _pick_color(self, self.box_color)


def _color_row(line_edit: QLineEdit, handler) -> QWidget:
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(line_edit, 1)
    button = QPushButton("Chọn màu")
    button.clicked.connect(handler)
    layout.addWidget(button)
    return widget


def _pick_color(parent: QWidget, line_edit: QLineEdit) -> None:
    color = QColorDialog.getColor(QColor(line_edit.text().strip() or "#FFFFFF"), parent, "Chọn màu")
    if color.isValid():
        line_edit.setText(color.name().upper())


def _preview_label(title: str) -> QLabel:
    label = QLabel(title)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setMinimumHeight(260)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    label.setStyleSheet("background: #0B1016; border: 1px solid #334250; border-radius: 7px; color: #9FB2C0;")
    label.setWordWrap(True)
    return label
