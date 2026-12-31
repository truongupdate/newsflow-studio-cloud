from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.subtitle_service import ms_to_srt_time, srt_time_to_ms


class SubtitleEditorWidget(QWidget):
    seek_requested = Signal(int)
    track_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self._loading = False
        self.track = SubtitleTrack()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Bắt đầu", "Kết thúc", "Nội dung", "Bản dịch"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.cellChanged.connect(self._on_cell_changed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.table)

    def load_track(self, track: SubtitleTrack) -> None:
        self._loading = True
        self.track = track
        self.table.setRowCount(len(track.segments))
        for row, segment in enumerate(track.segments):
            self.table.setItem(row, 0, QTableWidgetItem(ms_to_srt_time(segment.start_ms)))
            self.table.setItem(row, 1, QTableWidgetItem(ms_to_srt_time(segment.end_ms)))
            self.table.setItem(row, 2, QTableWidgetItem(segment.text))
            self.table.setItem(row, 3, QTableWidgetItem(segment.translation))
        self._loading = False

    def to_track(self, language: str | None = None, name: str | None = None) -> SubtitleTrack:
        segments: list[SubtitleSegment] = []
        for row in range(self.table.rowCount()):
            start_item = self.table.item(row, 0)
            end_item = self.table.item(row, 1)
            text_item = self.table.item(row, 2)
            translation_item = self.table.item(row, 3)
            if not start_item or not end_item:
                continue
            segments.append(
                SubtitleSegment(
                    start_ms=srt_time_to_ms(start_item.text()),
                    end_ms=srt_time_to_ms(end_item.text()),
                    text=text_item.text() if text_item else "",
                    translation=translation_item.text() if translation_item else "",
                )
            )
        return SubtitleTrack(
            language=language or self.track.language,
            name=name or self.track.name,
            segments=segments,
            style=dict(self.track.style),
        )

    def current_index(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def highlight_position(self, position_ms: int) -> None:
        for row, segment in enumerate(self.track.segments):
            if segment.start_ms <= position_ms <= segment.end_ms:
                self.table.selectRow(row)
                return

    def _on_double_click(self, row: int, column: int) -> None:
        del column
        if row < len(self.track.segments):
            self.seek_requested.emit(self.track.segments[row].start_ms)

    def _on_cell_changed(self, row: int, column: int) -> None:
        del row, column
        if self._loading:
            return
        try:
            self.track = self.to_track()
            self.track_changed.emit(self.track)
        except Exception:
            # Giữ bảng phản hồi nhanh; kiểm tra hợp lệ khi lưu/xuất rõ ràng.
            return
