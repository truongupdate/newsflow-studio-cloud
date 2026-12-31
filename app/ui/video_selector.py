from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"


class VideoSelectorWidget(QFrame):
    """Shared video picker embedded in workflow tabs."""

    current_video_changed = Signal(str)
    video_list_changed = Signal(list)

    def __init__(self, title: str = "Video đầu vào", parent=None):
        super().__init__(parent)
        self.setObjectName("videoSelector")
        self.setMinimumHeight(92)
        self._videos: list[str] = []
        self._updating = False

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("videoSelectorTitle")
        self.count_label = QLabel("Chưa chọn video")
        self.count_label.setObjectName("countBadge")
        header.addWidget(label)
        header.addStretch(1)
        header.addWidget(self.count_label)
        root.addLayout(header)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.combo = QComboBox()
        self.combo.setMinimumHeight(38)
        self.combo.setMinimumWidth(240)
        self.combo.setMinimumContentsLength(24)
        self.combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo.currentIndexChanged.connect(self._emit_current_video)
        row.addWidget(self.combo, 1)

        self.pick_one_button = QPushButton("Chọn 1")
        self.pick_many_button = QPushButton("Chọn nhiều")
        self.clear_button = QPushButton("Xóa")
        for button in (self.pick_one_button, self.pick_many_button, self.clear_button):
            button.setMinimumHeight(36)
            button.setMinimumWidth(96)
        self.pick_one_button.clicked.connect(self.pick_one_video)
        self.pick_many_button.clicked.connect(self.pick_many_videos)
        self.clear_button.clicked.connect(self.clear)
        row.addWidget(self.pick_one_button)
        row.addWidget(self.pick_many_button)
        row.addWidget(self.clear_button)
        root.addLayout(row)

    def selected_video(self) -> str:
        index = self.combo.currentIndex()
        if index < 0 or index >= len(self._videos):
            return ""
        return self._videos[index]

    def videos(self) -> list[str]:
        return list(self._videos)

    def add_videos(self, paths: list[str], current: str = "") -> None:
        merged = list(self._videos)
        for path in paths:
            normalized = _normalize_path(path)
            if normalized and normalized not in merged:
                merged.append(normalized)
        self.set_videos(merged, current or (paths[0] if paths else self.selected_video()), emit=True)

    def set_videos(self, paths: list[str], current: str = "", emit: bool = False) -> None:
        normalized: list[str] = []
        for path in paths:
            value = _normalize_path(path)
            if value and value not in normalized:
                normalized.append(value)
        current = _normalize_path(current) or (normalized[0] if normalized else "")

        self._updating = True
        try:
            self._videos = normalized
            self.combo.clear()
            if self._videos:
                for path in self._videos:
                    self.combo.addItem(_display_video_name(path), path)
                    index = self.combo.count() - 1
                    self.combo.setItemData(index, path, Qt.ItemDataRole.ToolTipRole)
                if current in self._videos:
                    self.combo.setCurrentIndex(self._videos.index(current))
                else:
                    self.combo.setCurrentIndex(0)
            else:
                self.combo.addItem("Chưa chọn video nào", "")
            self.count_label.setText(f"{len(self._videos)} video" if self._videos else "Chưa chọn video")
        finally:
            self._updating = False

        if emit:
            self.video_list_changed.emit(self.videos())
            self.current_video_changed.emit(self.selected_video())

    def pick_one_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn video", "", VIDEO_FILTER)
        if path:
            self.add_videos([path], current=path)

    def pick_many_videos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Chọn nhiều video", "", VIDEO_FILTER)
        if paths:
            self.add_videos(paths, current=paths[0])

    def clear(self) -> None:
        self.set_videos([], "", emit=True)

    def _emit_current_video(self) -> None:
        if self._updating:
            return
        self.current_video_changed.emit(self.selected_video())


def _normalize_path(path: str) -> str:
    return str(Path(path).expanduser()) if path else ""


def _display_video_name(path: str, max_chars: int = 42) -> str:
    name = Path(path).name if path else ""
    if len(name) <= max_chars:
        return name
    keep = max(8, (max_chars - 1) // 2)
    return f"{name[:keep]}…{name[-keep:]}"
