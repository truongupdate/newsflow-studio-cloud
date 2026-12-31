from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
)

from app.core.subtitle import SubtitleDocument, SubtitleLine, ms_to_srt_time, srt_time_to_ms
from app.core.translation_system import SYSTEM_TRANSLATION_ENGINE
from app.core.translator import RewriteMode
from app.ui.base_tab import BaseTab
from app.ui.quality_controls import setting_card, settings_grid
from app.ui.translation_engines import populate_translation_engine_combo


class TranslateTab(BaseTab):
    translate_requested = Signal(str, str, str)
    rewrite_requested = Signal(str, str, str)
    save_requested = Signal()

    def __init__(self):
        super().__init__("Dịch / Viết lại", "Dịch đa ngôn ngữ, viết lại tự nhiên và giữ timestamp.")
        self.source_document = SubtitleDocument()
        self.result_document = SubtitleDocument()
        self.source_path = ""
        self.saved_path = ""
        self._refreshing_table = False
        self._system_ai_translation_enabled = False
        self._system_ai_translation_label = ""

        _frame, layout = self.panel("Nguồn phụ đề")
        self.source_label = QLabel("Phụ đề nguồn: chưa có. Hãy tạo/import SRT ở tab Vietsub / SRT trước.")
        self.source_label.setWordWrap(True)
        layout.addWidget(self.source_label)

        _config_frame, config_layout = self.config_panel("Dịch cơ bản", "Dịch cơ bản")
        form = QFormLayout()
        self.mode = QComboBox()
        for item in RewriteMode:
            self.mode.addItem(item.value, item.value)
        self.language = QComboBox()
        self.language.addItems(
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
        self.length_policy = QComboBox()
        self.length_policy.addItems(
            ["Giữ nguyên độ dài", "Ngắn hơn 30%", "Tóm tắt mạnh", "Dài hơn, nhiều bình luận hơn"]
        )
        form.addRow("Chế độ", self.mode)
        form.addRow("Ngôn ngữ đầu ra", self.language)
        form.addRow("Độ dài", self.length_policy)
        config_layout.addLayout(form)

        row, self.buttons = self.button_row(
            [("translate", "Dịch phụ đề"), ("rewrite", "Viết lại script"), ("save", "Lưu kết quả")]
        )
        layout.addLayout(row)
        self.buttons["translate"].clicked.connect(self._request_translate)
        self.buttons["rewrite"].clicked.connect(self._request_rewrite)
        self.buttons["save"].clicked.connect(self.save_requested.emit)

        _quality, quality_layout = self.config_panel("Tốc độ / Chất lượng", "Tốc độ / chất lượng dịch")
        self.translation_profile = QComboBox()
        self.translation_profile.addItem("Nhanh ổn định - 35 dòng/lần", 35)
        self.translation_profile.addItem("Kỹ hơn - 20 dòng/lần", 20)
        self.translation_profile.addItem("Rất kỹ - 12 dòng/lần", 12)
        self.translation_profile.setCurrentIndex(0)

        self.translation_quality = QComboBox()
        self.translation_quality.addItem("Nhanh - ít kiểm tra", "fast")
        self.translation_quality.addItem("Cân bằng", "balanced")
        self.translation_quality.addItem("Chặt hơn - giảm lỗi index", "strict")
        self.translation_quality.setCurrentIndex(1)

        self.translation_engine = QComboBox()
        populate_translation_engine_combo(self.translation_engine)
        self.translation_engine.setToolTip("Chon engine dich rieng, hoac bat tuy chon dung AI Settings trong tab Settings.")

        quality_layout.addLayout(
            settings_grid(
                [
                    setting_card(
                        "Cong cu dich",
                        self.translation_engine,
                        "Auto dung Gemini/Google truoc; Commercial Local dung MADLAD roi OPUS neu co pair.",
                    ),
                    setting_card(
                        "Tốc độ dịch AI",
                        self.translation_profile,
                        "35 dòng/lần nhanh ổn định; chunk nhỏ ít lỗi mất dòng hơn.",
                    ),
                    setting_card(
                        "Chất lượng kiểm soát",
                        self.translation_quality,
                        "Hiện ưu tiên prompt/validation chặt; strict dùng chunk nhỏ nếu cần.",
                    ),
                ],
                columns=3,
            )
        )

        _editor, editor_layout = self.panel("Editor dịch")
        self.translation_engine_card = self.translation_engine.parentWidget()
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["#", "Start", "End", "Text gốc", "Bản dịch / viết lại"])
        self.table.setMinimumHeight(190)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemChanged.connect(self._on_table_item_changed)
        editor_layout.addWidget(self.table)

        self.output = QPlainTextEdit()
        self.output.setPlaceholderText("Preview kết quả dịch/viết lại")
        self.output.setMinimumHeight(150)
        editor_layout.addWidget(self.output)
        self.update_config_summary()

    def set_source_document(self, document: SubtitleDocument, source_path: str = "") -> None:
        self.source_document = document
        self.source_path = source_path
        self.result_document = SubtitleDocument(
            [
                SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, line.translation)
                for line in document.lines
            ],
            language=document.language,
        )
        self.saved_path = ""
        label = f"Phụ đề nguồn: {len(document.lines)} dòng"
        if source_path:
            label += f" từ {source_path}"
        self.source_label.setText(label)
        self.refresh_table()

    def clear_documents(self) -> None:
        self.source_document = SubtitleDocument()
        self.result_document = SubtitleDocument()
        self.source_path = ""
        self.saved_path = ""
        self.table.setRowCount(0)
        self.source_label.setText("Phụ đề nguồn: chưa có. Hãy tạo/import SRT ở tab Vietsub / SRT trước.")
        self.output.clear()

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.buttons["translate"].setEnabled(not busy)
        self.buttons["rewrite"].setEnabled(not busy)
        self.buttons["save"].setEnabled(not busy)
        if message:
            self.output.setPlainText(message)

    def set_result_document(self, document: SubtitleDocument, *, provider: str = "", saved_path: str = "") -> None:
        self.result_document = document
        self.saved_path = saved_path
        self.refresh_table()
        header = []
        if provider:
            header.append(f"Provider: {provider}")
        if saved_path:
            header.append(f"Đã lưu: {saved_path}")
        preview = self._document_preview(document)
        self.output.setPlainText(("\n".join(header) + "\n\n" if header else "") + preview)

    def set_saved_paths(self, srt_path: str, ass_path: str) -> None:
        self.saved_path = srt_path
        current = self.output.toPlainText().strip()
        self.output.setPlainText(f"Đã lưu SRT: {srt_path}\nĐã lưu ASS: {ass_path}\n\n{current}")

    def current_document(self) -> SubtitleDocument:
        self._sync_table_to_document()
        if self.result_document.lines:
            return self.result_document
        return self.source_document

    def translation_options(self) -> dict:
        quality = str(self.translation_quality.currentData() or "balanced")
        chunk_size = int(self.translation_profile.currentData() or 35)
        if quality == "strict":
            chunk_size = min(chunk_size, 20)
        return {
            "chunk_size": chunk_size,
            "quality": quality,
            "engine": SYSTEM_TRANSLATION_ENGINE
            if self._system_ai_translation_enabled
            else str(self.translation_engine.currentData() or "auto"),
        }

    def set_system_ai_translation_state(self, enabled: bool, label: str = "") -> None:
        self._system_ai_translation_enabled = bool(enabled)
        self._system_ai_translation_label = label.strip() if label else "Settings AI"
        self.translation_engine.setEnabled(not self._system_ai_translation_enabled)
        if hasattr(self, "translation_engine_card") and self.translation_engine_card is not None:
            self.translation_engine_card.setVisible(not self._system_ai_translation_enabled)
        tooltip = (
            f"Dang dung {self._system_ai_translation_label}. Tat tuy chon nay trong Settings neu muon chon engine dich rieng."
            if self._system_ai_translation_enabled
            else "Chon engine dich rieng, hoac bat tuy chon dung AI Settings trong tab Settings."
        )
        self.translation_engine.setToolTip(tooltip)
        self.update_config_summary()

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                self._system_ai_translation_label if self._system_ai_translation_enabled else str(self.translation_engine.currentText()),
                self.language.currentText(),
                str(self.mode.currentData() or self.mode.currentText()),
                self.translation_profile.currentText(),
                self.translation_quality.currentText(),
            ]
        )

    def refresh_table(self) -> None:
        document = self.result_document if self.result_document.lines else self.source_document
        source_by_index = {line.index: line for line in self.source_document.lines}
        self._refreshing_table = True
        try:
            self.table.setRowCount(len(document.lines))
            for row, line in enumerate(document.lines):
                source_line = source_by_index.get(line.index, line)
                values = [
                    str(line.index),
                    ms_to_srt_time(line.start_ms),
                    ms_to_srt_time(line.end_ms),
                    source_line.text,
                    line.translation or "",
                ]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if col in {0, 1, 2, 3}:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(row, col, item)
        finally:
            self._refreshing_table = False
        self.output.setPlainText(self._document_preview(document))

    def _sync_table_to_document(self) -> None:
        lines: list[SubtitleLine] = []
        for row in range(self.table.rowCount()):
            try:
                index = int(self.table.item(row, 0).text())
                start_ms = srt_time_to_ms(self.table.item(row, 1).text())
                end_ms = srt_time_to_ms(self.table.item(row, 2).text())
            except Exception:
                continue
            text = self.table.item(row, 3).text() if self.table.item(row, 3) else ""
            translation = self.table.item(row, 4).text() if self.table.item(row, 4) else ""
            lines.append(SubtitleLine(index, start_ms, end_ms, text, translation))
        language = self.result_document.language or self.source_document.language
        self.result_document = SubtitleDocument(lines, language=language)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._refreshing_table or item.column() != 4:
            return
        self._sync_table_to_document()
        self.output.setPlainText(self._document_preview(self.result_document))

    def _request_translate(self) -> None:
        self.translate_requested.emit(
            self.language.currentText(),
            str(self.mode.currentData() or self.mode.currentText()),
            self.length_policy.currentText(),
        )

    def _request_rewrite(self) -> None:
        self.rewrite_requested.emit(
            self.language.currentText(),
            str(self.mode.currentData() or self.mode.currentText()),
            self.length_policy.currentText(),
        )

    def _document_preview(self, document: SubtitleDocument) -> str:
        blocks: list[str] = []
        for line in document.lines:
            translated = line.translation or line.text
            blocks.append(
                "\n".join(
                    [
                        str(line.index),
                        f"{ms_to_srt_time(line.start_ms)} --> {ms_to_srt_time(line.end_ms)}",
                        translated,
                    ]
                )
            )
        return "\n\n".join(blocks) if blocks else "Không có dòng phụ đề trong kết quả."


def default_translation_name(source_path: str, target_language: str) -> str:
    stem = Path(source_path).stem if source_path else "translated_subtitles"
    safe_language = "".join(char if char.isalnum() else "_" for char in target_language).strip("_") or "translated"
    return f"{stem}_{safe_language}"
