from __future__ import annotations

import csv
import json
import shutil
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
)

from app.core.config import DATA_DIR, AppConfig
from app.core.database import AppDatabase
from app.core.trend_analyzer import TREND_PRESETS, TrendAnalyzer, TrendCard
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.openai_provider import OpenAiProvider
from app.ui.base_tab import BaseTab

MEDIA_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".mp4", ".mov", ".mkv", ".webm"}


class TrendTab(BaseTab):
    send_to_prompt_generator = Signal(dict)
    send_to_ai_video = Signal(dict)

    def __init__(self, database: AppDatabase | None = None, config: AppConfig | None = None):
        super().__init__(
            "Trend Research", "Luu, phan tich trend card va tao y tuong/prompt moi khong copy noi dung goc."
        )
        self.database = database or AppDatabase()
        self.config = config or AppConfig.load()
        self.analyzer = TrendAnalyzer(provider=LocalMockProvider())
        self.current_trend_id = ""
        self.media_samples: list[str] = []
        self.generated_ai_analysis = ""
        self.generated_ideas = ""
        self.generated_script = ""
        self.generated_prompt = ""
        self._build_library_panel()
        self._build_input_panel()
        self._build_action_panel()
        self.load_trends()

    def _build_library_panel(self) -> None:
        _frame, layout = self.panel("Quan ly trend")
        form = QFormLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Tim title/niche/notes")
        self.filter_niche = QLineEdit()
        self.filter_platform = QLineEdit()
        self.filter_country = QLineEdit()
        form.addRow("Search", self.search)
        form.addRow("Filter niche", self.filter_niche)
        form.addRow("Filter platform", self.filter_platform)
        form.addRow("Filter country", self.filter_country)
        layout.addLayout(form)
        self.search.textChanged.connect(self.load_trends)
        self.filter_niche.textChanged.connect(self.load_trends)
        self.filter_platform.textChanged.connect(self.load_trends)
        self.filter_country.textChanged.connect(self.load_trends)
        self.trend_list = QListWidget()
        self.trend_list.setMinimumHeight(160)
        self.trend_list.currentItemChanged.connect(self._on_trend_selected)
        layout.addWidget(self.trend_list)
        row, buttons = self.button_row(
            [
                ("new", "New"),
                ("save", "Save"),
                ("delete", "Delete"),
                ("duplicate", "Duplicate"),
                ("export_json", "Export JSON"),
                ("export_csv", "Export CSV"),
            ]
        )
        layout.addLayout(row)
        buttons["new"].clicked.connect(self.new_card)
        buttons["save"].clicked.connect(self.save_card)
        buttons["delete"].clicked.connect(self.delete_card)
        buttons["duplicate"].clicked.connect(self.duplicate_card)
        buttons["export_json"].clicked.connect(self.export_json)
        buttons["export_csv"].clicked.connect(self.export_csv)

    def _build_input_panel(self) -> None:
        _frame, layout = self.panel("Input trend / Trend card")
        form = QFormLayout()
        self.preset = QComboBox()
        self.preset.addItem("Manual", "")
        for preset in TREND_PRESETS:
            self.preset.addItem(preset, preset)
        self.preset.currentIndexChanged.connect(self.apply_preset)
        self.title = QLineEdit()
        self.source_url = QLineEdit()
        self.niche = QLineEdit()
        self.country = QLineEdit()
        self.language = QLineEdit()
        self.platform = QLineEdit()
        self.visual_style = QLineEdit()
        self.voice_style = QLineEdit()
        self.subtitle_style = QLineEdit()
        self.video_length = QLineEdit()
        self.view_count = QLineEdit()
        self.like_count = QLineEdit()
        self.comment_count = QLineEdit()
        self.hook_pattern = QLineEdit()
        self.content_structure = QLineEdit()
        self.pacing = QLineEdit()
        self.audience = QLineEdit()
        self.why_it_works = QLineEdit()
        self.risk_notes = QLineEdit("Learn format only. Do not copy names, wording, or exact timeline.")
        for label, widget in [
            ("Preset", self.preset),
            ("Title/topic", self.title),
            ("Source URL", self.source_url),
            ("Niche", self.niche),
            ("Country", self.country),
            ("Language", self.language),
            ("Platform", self.platform),
            ("Visual style", self.visual_style),
            ("Voice style", self.voice_style),
            ("Subtitle style", self.subtitle_style),
            ("Video length", self.video_length),
            ("Views", self.view_count),
            ("Likes", self.like_count),
            ("Comments", self.comment_count),
            ("Hook pattern", self.hook_pattern),
            ("Content structure", self.content_structure),
            ("Pacing", self.pacing),
            ("Audience", self.audience),
            ("Why it works", self.why_it_works),
            ("Risk notes", self.risk_notes),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        self.original_notes = QPlainTextEdit()
        self.original_notes.setPlaceholderText("Ghi chu thu cong: format, hook, nhip dung, CTA, style...")
        self.original_notes.setMinimumHeight(110)
        layout.addWidget(self.original_notes)
        self.media_label = QLabel("Media samples: none")
        self.media_label.setWordWrap(True)
        layout.addWidget(self.media_label)
        row, buttons = self.button_row([("media", "Import screenshot/video sample"), ("clear_media", "Clear samples")])
        layout.addLayout(row)
        buttons["media"].clicked.connect(self.import_media_samples)
        buttons["clear_media"].clicked.connect(self.clear_media_samples)

    def _build_action_panel(self) -> None:
        _frame, layout = self.panel("Phan tich va tao noi dung moi")
        self.new_topic = QLineEdit()
        self.new_topic.setPlaceholderText("Chu de moi de hoc format trend, khong copy noi dung goc")
        layout.addWidget(self.new_topic)
        row, buttons = self.button_row(
            [
                ("analyze", "Analyze AI/local"),
                ("ideas", "Generate new ideas"),
                ("script", "Generate script"),
                ("prompt", "Generate AI video prompt"),
                ("send_prompt", "Send to Prompt Generator"),
                ("send_ai", "Send to AI Video Generator"),
                ("preset", "Save as preset"),
            ]
        )
        layout.addLayout(row)
        buttons["analyze"].clicked.connect(self.analyze_card)
        buttons["ideas"].clicked.connect(self.generate_ideas)
        buttons["script"].clicked.connect(self.generate_script)
        buttons["prompt"].clicked.connect(self.generate_prompt)
        buttons["send_prompt"].clicked.connect(self.send_prompt_generator)
        buttons["send_ai"].clicked.connect(self.send_ai_video)
        buttons["preset"].clicked.connect(self.save_as_preset)
        self.output = QPlainTextEdit()
        self.output.setMinimumHeight(260)
        layout.addWidget(self.output)

    def load_trends(self) -> None:
        current = self.current_trend_id
        rows = self.database.list_trend_cards(
            search=self.search.text().strip(),
            niche=self.filter_niche.text().strip(),
            platform=self.filter_platform.text().strip(),
            country=self.filter_country.text().strip(),
        )
        self.trend_list.clear()
        for payload in rows:
            card = TrendCard.from_dict(payload)
            item = QListWidgetItem(f"{card.title or 'Untitled'} | {card.niche} | {card.platform}")
            item.setData(Qt.ItemDataRole.UserRole, card.trend_id)
            item.setToolTip(card.compact_context())
            self.trend_list.addItem(item)
        if current:
            self._select_trend(current)

    def new_card(self) -> None:
        self.current_trend_id = ""
        self.media_samples = []
        self.generated_ai_analysis = ""
        self.generated_ideas = ""
        self.generated_script = ""
        self.generated_prompt = ""
        self._set_form(TrendCard())
        self.output.clear()
        self.log_requested.emit("Trend: tao trend card moi.")

    def apply_preset(self) -> None:
        preset = str(self.preset.currentData() or "")
        if not preset:
            return
        hint = self.analyzer.preset_card(preset)
        current = self._card_from_form()
        hint.trend_id = current.trend_id if self.current_trend_id else hint.trend_id
        hint.source_url = current.source_url
        hint.country = current.country
        hint.language = current.language
        hint.platform = current.platform or "YouTube Shorts"
        hint.video_length = current.video_length
        hint.view_count = current.view_count
        hint.like_count = current.like_count
        hint.comment_count = current.comment_count
        hint.original_notes = current.original_notes
        hint.media_samples = current.media_samples
        self._set_form(hint)
        self.log_requested.emit(f"Trend: da ap dung preset {preset}.")

    def save_card(self) -> None:
        card = self._card_from_form()
        card.updated_at = time.time()
        trend_id = self.database.save_trend_card(card.to_dict())
        self.current_trend_id = trend_id
        self.load_trends()
        self._select_trend(trend_id)
        self.log_requested.emit(f"Trend: da luu trend card vao SQLite: {card.title}")

    def delete_card(self) -> None:
        if not self.current_trend_id:
            self.log_requested.emit("Trend: chua chon trend de xoa.")
            return
        self.database.delete_trend_card(self.current_trend_id)
        self.log_requested.emit(f"Trend: da xoa trend {self.current_trend_id}.")
        self.current_trend_id = ""
        self.load_trends()
        self.new_card()

    def duplicate_card(self) -> None:
        card = self._card_from_form()
        card.trend_id = f"trend_{int(time.time() * 1000)}"
        card.title = f"{card.title} Copy".strip()
        card.created_at = time.time()
        card.updated_at = card.created_at
        trend_id = self.database.save_trend_card(card.to_dict())
        self.current_trend_id = trend_id
        self.load_trends()
        self._select_trend(trend_id)
        self.log_requested.emit("Trend: da duplicate trend card.")

    def import_media_samples(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import screenshot/video sample",
            "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.mov *.mkv *.webm);;All files (*.*)",
        )
        if not paths:
            return
        target_dir = DATA_DIR / "trends" / "samples" / (self.current_trend_id or f"trend_{int(time.time())}")
        target_dir.mkdir(parents=True, exist_ok=True)
        copied = []
        for raw in paths:
            source = Path(raw)
            if source.exists() and source.suffix.lower() in MEDIA_EXTENSIONS:
                target = target_dir / f"{int(time.time() * 1000)}_{_safe_name(source.stem)}{source.suffix.lower()}"
                shutil.copy2(source, target)
                copied.append(str(target))
        self.media_samples = list(dict.fromkeys([*self.media_samples, *copied]))
        self._update_media_label()
        self.log_requested.emit(
            f"Trend: da import {len(copied)} media sample vao app data. Khong tu tai noi dung tu link."
        )

    def clear_media_samples(self) -> None:
        self.media_samples = []
        self._update_media_label()
        self.log_requested.emit("Trend: da clear media samples khoi card.")

    def analyze_card(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        text = self.analyzer.analyze(card)
        self.generated_ai_analysis = text
        self.output.setPlainText(text)
        self.log_requested.emit(f"Trend: da phan tich trend bang provider {self.analyzer.provider.name}.")

    def generate_ideas(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        text = self.analyzer.generate_ideas(card, count=10, new_topic=self.new_topic.text().strip())
        self.generated_ideas = text
        self.output.setPlainText(text)
        self.log_requested.emit("Trend: da tao 10 y tuong moi tu format trend.")

    def generate_script(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        text = self.analyzer.generate_script(card, new_topic=self.new_topic.text().strip())
        self.generated_script = text
        self.output.setPlainText(text)
        self.log_requested.emit("Trend: da tao script moi, khong copy noi dung goc.")

    def generate_prompt(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        text = self.analyzer.create_prompt_from_trend(card, new_topic=self.new_topic.text().strip() or card.title)
        self.generated_prompt = text
        self.output.setPlainText(text)
        self.log_requested.emit("Trend: da tao AI video prompt tu trend card.")

    def send_prompt_generator(self) -> None:
        card = self._card_from_form()
        payload = card.to_dict()
        payload["new_topic"] = self.new_topic.text().strip() or card.title
        payload["generated_text"] = self.output.toPlainText()
        self.send_to_prompt_generator.emit(payload)
        self.log_requested.emit("Trend: da gui trend sang Prompt Generator.")

    def send_ai_video(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        prompt = self.output.toPlainText().strip() or self.analyzer.create_prompt_from_trend(
            card, new_topic=self.new_topic.text().strip() or card.title
        )
        payload = card.to_dict()
        payload["prompt"] = prompt
        payload["negative_prompt"] = "copying source names, copied wording, exact timeline, watermark, low quality"
        self.send_to_ai_video.emit(payload)
        self.log_requested.emit("Trend: da gui prompt trend sang AI Video Generator.")

    def save_as_preset(self) -> None:
        card = self._card_from_form()
        self.analyzer = TrendAnalyzer(provider=self._build_ai_provider())
        preset_payload = json.loads(self.analyzer.prompt_preset(card))
        self.database.save_preset(card.title or card.trend_id, "trend_prompt", preset_payload)
        self.log_requested.emit(f"Trend: da luu preset trend vao SQLite: {card.title or card.trend_id}")

    def export_json(self) -> None:
        cards = [TrendCard.from_dict(row).to_dict() for row in self.database.list_trend_cards()]
        path, _ = QFileDialog.getSaveFileName(self, "Export trend JSON", "trend_cards.json", "JSON (*.json)")
        if not path:
            return
        Path(path).write_text(json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log_requested.emit(f"Trend: da export JSON {path}")

    def export_csv(self) -> None:
        cards = [TrendCard.from_dict(row).to_dict() for row in self.database.list_trend_cards()]
        path, _ = QFileDialog.getSaveFileName(self, "Export trend CSV", "trend_cards.csv", "CSV (*.csv)")
        if not path:
            return
        fields = [
            "trend_id",
            "title",
            "niche",
            "country",
            "language",
            "platform",
            "source_url",
            "visual_style",
            "voice_style",
            "subtitle_style",
            "video_length",
            "hook_pattern",
            "content_structure",
            "pacing",
            "audience",
            "why_it_works",
            "risk_notes",
            "original_notes",
        ]
        with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for card in cards:
                writer.writerow({field: card.get(field, "") for field in fields})
        self.log_requested.emit(f"Trend: da export CSV {path}")

    def _on_trend_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if not current:
            return
        trend_id = str(current.data(Qt.ItemDataRole.UserRole))
        payload = self.database.get_trend_card(trend_id)
        if not payload:
            return
        self.current_trend_id = trend_id
        card = TrendCard.from_dict(payload)
        self._set_form(card)
        self.output.setPlainText(card.ai_analysis or card.generated_prompt or "")

    def _card_from_form(self) -> TrendCard:
        return TrendCard(
            trend_id=self.current_trend_id or f"trend_{int(time.time() * 1000)}",
            title=self.title.text().strip(),
            niche=self.niche.text().strip(),
            country=self.country.text().strip(),
            language=self.language.text().strip(),
            platform=self.platform.text().strip(),
            source_url=self.source_url.text().strip(),
            visual_style=self.visual_style.text().strip(),
            voice_style=self.voice_style.text().strip(),
            subtitle_style=self.subtitle_style.text().strip(),
            video_length=self.video_length.text().strip(),
            hook_pattern=self.hook_pattern.text().strip(),
            content_structure=self.content_structure.text().strip(),
            pacing=self.pacing.text().strip(),
            audience=self.audience.text().strip(),
            why_it_works=self.why_it_works.text().strip(),
            risk_notes=self.risk_notes.text().strip(),
            original_notes=self.original_notes.toPlainText().strip(),
            view_count=self.view_count.text().strip(),
            like_count=self.like_count.text().strip(),
            comment_count=self.comment_count.text().strip(),
            media_samples=list(self.media_samples),
            ai_analysis=self.generated_ai_analysis,
            generated_ideas=self.generated_ideas,
            generated_script=self.generated_script,
            generated_prompt=self.generated_prompt,
        )

    def _set_form(self, card: TrendCard) -> None:
        self.current_trend_id = card.trend_id if card.title or card.source_url else ""
        self.title.setText(card.title)
        self.source_url.setText(card.source_url)
        self.niche.setText(card.niche)
        self.country.setText(card.country)
        self.language.setText(card.language)
        self.platform.setText(card.platform)
        self.visual_style.setText(card.visual_style)
        self.voice_style.setText(card.voice_style)
        self.subtitle_style.setText(card.subtitle_style)
        self.video_length.setText(card.video_length)
        self.view_count.setText(card.view_count)
        self.like_count.setText(card.like_count)
        self.comment_count.setText(card.comment_count)
        self.hook_pattern.setText(card.hook_pattern)
        self.content_structure.setText(card.content_structure)
        self.pacing.setText(card.pacing)
        self.audience.setText(card.audience)
        self.why_it_works.setText(card.why_it_works)
        self.risk_notes.setText(card.risk_notes)
        self.original_notes.setPlainText(card.original_notes)
        self.media_samples = list(card.media_samples)
        self.generated_ai_analysis = card.ai_analysis
        self.generated_ideas = card.generated_ideas
        self.generated_script = card.generated_script
        self.generated_prompt = card.generated_prompt
        self._update_media_label()
        preset_index = self.preset.findText(card.title)
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(preset_index if preset_index >= 0 else 0)
        self.preset.blockSignals(False)

    def _select_trend(self, trend_id: str) -> None:
        for row in range(self.trend_list.count()):
            item = self.trend_list.item(row)
            if str(item.data(Qt.ItemDataRole.UserRole)) == trend_id:
                self.trend_list.setCurrentRow(row)
                return

    def _update_media_label(self) -> None:
        if not self.media_samples:
            self.media_label.setText("Media samples: none")
            return
        self.media_label.setText("Media samples:\n" + "\n".join(self.media_samples))

    def _build_ai_provider(self):
        provider_name = (self.config.ai_provider or "local").strip().lower()
        if provider_name == "custom" and self.config.custom_ai_endpoint:
            return CustomAiProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider_name == "gemini" and self.config.secrets.gemini_api_key:
            return GeminiProvider(self.config.secrets.gemini_api_key)
        if provider_name == "openai" and self.config.secrets.openai_api_key:
            return OpenAiProvider(self.config.secrets.openai_api_key)
        return LocalMockProvider()


def _safe_name(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value).strip("_")
    return safe or "sample"
