from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from app.core.models.render import RenderConfig
from app.core.models.subtitle import SubtitleTrack
from app.core.services.subtitle_service import SubtitleService


def format_ms(ms: int) -> str:
    seconds = max(ms, 0) // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"


class VideoPreviewWidget(QWidget):
    position_changed = Signal(int)
    capture_requested = Signal(int)
    in_out_changed = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.media_path = ""
        self.in_ms = 0
        self.out_ms: int | None = None
        self._syncing_slider = False
        self.subtitle_track = SubtitleTrack()
        self.subtitle_render = RenderConfig()
        self.subtitle_service = SubtitleService()

        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.video_widget = QVideoWidget()
        self.player.setAudioOutput(self.audio_output)
        self.player.setVideoOutput(self.video_widget)

        self.preview_surface = QWidget()
        self.preview_stack = QStackedLayout(self.preview_surface)
        self.preview_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.preview_stack.setContentsMargins(0, 0, 0, 0)
        self.preview_stack.addWidget(self.video_widget)
        self.overlay_layer = QWidget()
        self.overlay_layer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.preview_stack.addWidget(self.overlay_layer)

        self.subtitle_label = QLabel(self.overlay_layer)
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(False)

        self.play_button = QPushButton("Phát")
        self.stop_button = QPushButton("Dừng")
        self.capture_button = QPushButton("Chụp khung hình")
        self.mark_in_button = QPushButton("Đặt điểm vào")
        self.mark_out_button = QPushButton("Đặt điểm ra")
        self.loop_check = QCheckBox("Lặp đoạn vào/ra")
        self.time_label = QLabel("00:00 / 00:00")
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 0)

        controls = QHBoxLayout()
        controls.addWidget(self.play_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.capture_button)
        controls.addWidget(self.mark_in_button)
        controls.addWidget(self.mark_out_button)
        controls.addWidget(self.loop_check)
        controls.addStretch(1)
        controls.addWidget(self.time_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.preview_surface, 4)
        layout.addWidget(self.seek_slider)
        layout.addLayout(controls)

        self.play_button.clicked.connect(self.toggle_play)
        self.stop_button.clicked.connect(self.player.stop)
        self.capture_button.clicked.connect(lambda: self.capture_requested.emit(self.player.position()))
        self.mark_in_button.clicked.connect(self.set_in_point)
        self.mark_out_button.clicked.connect(self.set_out_point)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.seek_slider.sliderPressed.connect(self._begin_seek)
        self.seek_slider.sliderReleased.connect(self._finish_seek)

    def load(self, path: str) -> None:
        self.media_path = path
        self.player.setSource(QUrl.fromLocalFile(str(Path(path).resolve())))
        self.out_ms = None
        self.in_ms = 0
        self.subtitle_label.setVisible(False)

    def set_subtitle_track(self, track: SubtitleTrack, render: RenderConfig | None = None) -> None:
        self.subtitle_track = track
        if render is not None:
            self.subtitle_render = render
        self._update_subtitle_overlay(self.player.position())

    def set_subtitle_render(self, render: RenderConfig) -> None:
        self.subtitle_render = render
        self._update_subtitle_overlay(self.player.position())

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.play_button.setText("Phát")
        else:
            self.player.play()
            self.play_button.setText("Tạm dừng")

    def set_position(self, position_ms: int) -> None:
        self.player.setPosition(max(position_ms, 0))

    def set_in_point(self) -> None:
        self.in_ms = self.player.position()
        self.in_out_changed.emit(self.in_ms, self.out_ms)

    def set_out_point(self) -> None:
        self.out_ms = self.player.position()
        self.in_out_changed.emit(self.in_ms, self.out_ms)

    def _begin_seek(self) -> None:
        self._syncing_slider = True

    def _finish_seek(self) -> None:
        self._syncing_slider = False
        self.player.setPosition(self.seek_slider.value())

    def _on_position_changed(self, position: int) -> None:
        if not self._syncing_slider:
            self.seek_slider.setValue(position)
        duration = self.player.duration()
        self.time_label.setText(f"{format_ms(position)} / {format_ms(duration)}")
        if self.loop_check.isChecked() and self.out_ms is not None and position >= self.out_ms:
            self.player.setPosition(self.in_ms)
        self._update_subtitle_overlay(position)
        self.position_changed.emit(position)

    def _on_duration_changed(self, duration: int) -> None:
        self.seek_slider.setRange(0, max(duration, 0))
        self.time_label.setText(f"{format_ms(self.player.position())} / {format_ms(duration)}")

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._update_subtitle_overlay(self.player.position())

    def _update_subtitle_overlay(self, position_ms: int) -> None:
        current_text = ""
        for segment in self.subtitle_track.sorted_segments():
            if segment.start_ms <= position_ms <= segment.end_ms:
                current_text = (segment.translation or segment.text).strip()
                break
        if not current_text:
            self.subtitle_label.setVisible(False)
            return
        style = self.subtitle_service.resolve_style(
            max(self.overlay_layer.width(), 320),
            max(self.overlay_layer.height(), 240),
            render=self.subtitle_render,
        )
        self.subtitle_label.setText(current_text)
        box_opacity = max(0, min(int(style["box_opacity"]), 255))
        box_r, box_g, box_b = style["box_rgb"]
        border_alpha = max(24, min(72, box_opacity // 2))
        self.subtitle_label.setStyleSheet(
            "QLabel {"
            f"font-family: '{style['font']}';"
            f"font-size: {style['font_size']}px;"
            "font-weight: 600;"
            f"color: white;"
            f"background-color: rgba({box_r}, {box_g}, {box_b}, {box_opacity});"
            f"border: 1px solid rgba(255, 255, 255, {border_alpha});"
            f"padding: {max(8, style['font_size'] // 4)}px {max(16, style['font_size'] // 2)}px;"
            f"border-radius: {max(6, style['font_size'] // 5)}px;"
            "}"
        )
        width = min(max(240, int(style["box_width"])), self.overlay_layer.width())
        height = max(int(style["box_height"]), int(style["font_size"] * 2.2))
        x = max(0, min(int(style["box_x"]), self.overlay_layer.width() - width))
        if style["position_mode"] == "custom" and style["custom_y"] is not None:
            y = max(0, min(int(style["custom_y"]), self.overlay_layer.height() - height))
        else:
            y = max(0, min(int(style["box_y"]), self.overlay_layer.height() - height))
        self.subtitle_label.setGeometry(x, y, width, height)
        self.subtitle_label.raise_()
        self.subtitle_label.setVisible(True)
