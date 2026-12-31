from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
)

from app.core.ai_vision import AiVisionService
from app.core.character_consistency import CharacterCard, CharacterLibrary, build_scene_prompt
from app.core.config import DATA_DIR, AppConfig
from app.core.frame_extractor import FrameExtractor
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.local_provider import LocalMockProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.providers.openai_provider import OpenAiProvider
from app.ui.base_tab import BaseTab


class CharacterConsistencyTab(BaseTab):
    character_sent_to_ai_video = Signal(dict)

    def __init__(self, database=None, config: AppConfig | None = None):
        super().__init__(
            "Character Consistency", "Luu nhan vat, anh reference, tao prompt dong nhat va gui sang AI Video Generator."
        )
        self.config = config or AppConfig.load()
        self.library = CharacterLibrary(DATA_DIR / "characters", database=database)
        self.current_card: CharacterCard | None = None
        self.candidate_check_path = ""
        self._build_library_panel()
        self._build_editor_panel()
        self._build_reference_panel()
        self._build_prompt_panel()
        self._build_check_panel()
        self.load_characters()

    def _build_library_panel(self) -> None:
        _frame, layout = self.panel("Character library")
        self.character_list = QListWidget()
        self.character_list.setMinimumHeight(150)
        self.character_list.currentItemChanged.connect(self._on_character_selected)
        layout.addWidget(self.character_list)
        row, buttons = self.button_row(
            [
                ("new", "Them nhan vat"),
                ("save", "Luu nhan vat"),
                ("delete", "Xoa nhan vat"),
                ("reload", "Reload"),
            ]
        )
        layout.addLayout(row)
        buttons["new"].clicked.connect(self.new_character)
        buttons["save"].clicked.connect(self.save_character)
        buttons["delete"].clicked.connect(self.delete_character)
        buttons["reload"].clicked.connect(self.load_characters)

    def _build_editor_panel(self) -> None:
        _frame, layout = self.panel("Thong tin nhan vat")
        form = QFormLayout()
        self.name = QLineEdit()
        self.age = QLineEdit()
        self.gender = QLineEdit()
        self.face = QLineEdit()
        self.hair = QLineEdit()
        self.outfit = QLineEdit()
        self.accessories = QLineEdit()
        self.body_type = QLineEdit()
        self.personality = QLineEdit()
        self.art_style = QLineEdit()
        self.negative_traits = QLineEdit()
        for label, widget in [
            ("Name", self.name),
            ("Age", self.age),
            ("Gender", self.gender),
            ("Face description", self.face),
            ("Hair", self.hair),
            ("Outfit", self.outfit),
            ("Accessories", self.accessories),
            ("Body type", self.body_type),
            ("Personality", self.personality),
            ("Art style", self.art_style),
            ("Negative traits", self.negative_traits),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)

    def _build_reference_panel(self) -> None:
        _frame, layout = self.panel("Reference images")
        row, buttons = self.button_row(
            [
                ("upload", "Upload anh reference"),
                ("primary", "Dat anh chinh"),
                ("remove", "Xoa anh"),
                ("open", "Mo anh lon"),
            ]
        )
        layout.addLayout(row)
        buttons["upload"].clicked.connect(self.upload_reference_images)
        buttons["primary"].clicked.connect(self.set_primary_reference)
        buttons["remove"].clicked.connect(self.remove_reference_image)
        buttons["open"].clicked.connect(self.open_selected_reference)
        self.reference_list = QListWidget()
        self.reference_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.reference_list.setIconSize(QSize(120, 120))
        self.reference_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.reference_list.setMinimumHeight(170)
        layout.addWidget(self.reference_list)

    def _build_prompt_panel(self) -> None:
        _frame, layout = self.panel("Character card / Prompt builder")
        self.keep_outfit = QCheckBox("Giu nguyen trang phuc")
        self.keep_outfit.setChecked(True)
        self.allow_outfit_change = QCheckBox("Cho doi trang phuc theo canh")
        self.lock_style = QCheckBox("Giu nguyen art style")
        self.lock_style.setChecked(True)
        self.lock_face = QCheckBox("Giu nguyen khuon mat")
        self.lock_face.setChecked(True)
        self.preserve_age = QCheckBox("Giu nguyen do tuoi")
        self.preserve_age.setChecked(True)
        self.preserve_identity = QCheckBox("Preserve identity")
        self.preserve_identity.setChecked(True)
        lock_row = QHBoxLayout()
        for widget in (
            self.keep_outfit,
            self.allow_outfit_change,
            self.lock_style,
            self.lock_face,
            self.preserve_age,
            self.preserve_identity,
        ):
            lock_row.addWidget(widget)
        lock_row.addStretch(1)
        layout.addLayout(lock_row)
        self.scene_input = QPlainTextEdit()
        self.scene_input.setPlaceholderText("Nhap scene/action can tao prompt cho nhan vat...")
        self.scene_input.setMinimumHeight(80)
        layout.addWidget(self.scene_input)
        row, buttons = self.button_row(
            [
                ("card", "Tao character card"),
                ("prompt", "Build scene prompt"),
                ("copy", "Copy prompt"),
                ("send", "Use this character in AI Video"),
            ]
        )
        layout.addLayout(row)
        buttons["card"].clicked.connect(self.generate_character_card)
        buttons["prompt"].clicked.connect(self.generate_scene_prompt)
        buttons["copy"].clicked.connect(self.copy_prompt)
        buttons["send"].clicked.connect(self.send_to_ai_video)
        self.output = QPlainTextEdit()
        self.output.setMinimumHeight(220)
        layout.addWidget(self.output)

    def _build_check_panel(self) -> None:
        _frame, layout = self.panel("Consistency check")
        row, buttons = self.button_row(
            [
                ("import", "Import output image/video frame"),
                ("check", "Check consistency"),
            ]
        )
        layout.addLayout(row)
        buttons["import"].clicked.connect(self.import_candidate_for_check)
        buttons["check"].clicked.connect(self.check_consistency)
        preview_row = QHBoxLayout()
        self.reference_preview = QLabel("Reference")
        self.candidate_preview = QLabel("Candidate")
        for label in (self.reference_preview, self.candidate_preview):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(260, 180)
            label.setObjectName("statusCard")
            label.setWordWrap(True)
            preview_row.addWidget(label)
        layout.addLayout(preview_row)
        self.check_result = QPlainTextEdit()
        self.check_result.setReadOnly(True)
        self.check_result.setMinimumHeight(120)
        layout.addWidget(self.check_result)

    def load_characters(self) -> None:
        self.character_list.clear()
        for card in self.library.list():
            item = QListWidgetItem(card.name)
            item.setData(Qt.ItemDataRole.UserRole, card.id)
            item.setToolTip(card.short_description())
            self.character_list.addItem(item)
        self.log_requested.emit("Character: da load danh sach nhan vat tu SQLite.")

    def new_character(self) -> None:
        self.current_card = CharacterCard()
        self._set_form(self.current_card)
        self.reference_list.clear()
        self.output.clear()
        self.check_result.clear()
        self.log_requested.emit("Character: tao nhan vat moi.")

    def save_character(self) -> None:
        card = self._card_from_form()
        self.library.save(card)
        self.current_card = card
        self.load_characters()
        self._select_character(card.id)
        self.generate_character_card()
        self.log_requested.emit(f"Character: da luu nhan vat vao SQLite: {card.name}")

    def delete_character(self) -> None:
        if not self.current_card:
            self.log_requested.emit("Character: chua chon nhan vat de xoa.")
            return
        name = self.current_card.name
        self.library.delete(self.current_card.id, delete_files=False)
        self.current_card = None
        self.load_characters()
        self.new_character()
        self.log_requested.emit(f"Character: da xoa nhan vat {name} khoi SQLite.")

    def upload_reference_images(self) -> None:
        card = self._ensure_saved_card()
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Upload reference images", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All files (*.*)"
        )
        if not paths:
            return
        card = self.library.import_reference_images(card, paths)
        self.current_card = card
        self._set_form(card)
        self._render_reference_images(card)
        self.log_requested.emit(f"Character: da import {len(paths)} anh reference vao app data.")

    def set_primary_reference(self) -> None:
        card = self._current_or_form()
        path = self._selected_reference_path()
        if not path:
            self.log_requested.emit("Character: chua chon anh reference.")
            return
        card = self.library.set_primary_reference(card, path)
        self.current_card = card
        self._render_reference_images(card)
        self.log_requested.emit("Character: da dat anh reference chinh.")

    def remove_reference_image(self) -> None:
        card = self._current_or_form()
        path = self._selected_reference_path()
        if not path:
            return
        card = self.library.remove_reference_image(card, path, delete_file=False)
        self.current_card = card
        self._render_reference_images(card)
        self.log_requested.emit("Character: da xoa anh reference khoi character.")

    def open_selected_reference(self) -> None:
        path = self._selected_reference_path()
        if not path:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def generate_character_card(self) -> None:
        card = self._current_or_form()
        self.output.setPlainText(card.character_card_text())
        self._show_reference_preview(
            card.primary_reference_image or (card.reference_images[0] if card.reference_images else "")
        )
        self.log_requested.emit("Character: da tao character card va consistency block.")

    def generate_scene_prompt(self) -> None:
        card = self._current_or_form()
        prompt = build_scene_prompt(
            card,
            self.scene_input.toPlainText(),
            lock_face=self.lock_face.isChecked(),
            lock_outfit=self.keep_outfit.isChecked(),
            allow_outfit_change=self.allow_outfit_change.isChecked(),
            lock_style=self.lock_style.isChecked(),
            preserve_age=self.preserve_age.isChecked(),
            preserve_identity=self.preserve_identity.isChecked(),
        )
        self.output.setPlainText(prompt)
        self.log_requested.emit("Character: da tao prompt scene tu character card.")

    def copy_prompt(self) -> None:
        QApplication.clipboard().setText(self.output.toPlainText())
        self.log_requested.emit("Character: da copy prompt vao clipboard.")

    def send_to_ai_video(self) -> None:
        card = self._current_or_form()
        prompt_block = self.output.toPlainText().strip() or card.character_card_text()
        payload = {
            "character_id": card.id,
            "name": card.name,
            "prompt_block": prompt_block,
            "negative_prompt": card.negative_prompt(),
            "reference_images": card.reference_images,
            "primary_reference_image": card.primary_reference_image,
        }
        self.character_sent_to_ai_video.emit(payload)
        self.log_requested.emit(f"Character: da gui character {card.name} sang AI Video Generator.")

    def import_candidate_for_check(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import output image/video",
            "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.mov *.mkv *.webm);;All files (*.*)",
        )
        if not path:
            return
        suffix = Path(path).suffix.lower()
        if suffix in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}:
            output = DATA_DIR / "characters" / "checks" / f"{Path(path).stem}_frame.jpg"
            self.candidate_check_path = FrameExtractor(self.config.ffmpeg_path).extract_last_frame(path, str(output))
            self.log_requested.emit(f"Character: da trich frame cuoi tu video de check: {self.candidate_check_path}")
        else:
            self.candidate_check_path = path
            self.log_requested.emit(f"Character: da import image de check: {path}")
        self._show_candidate_preview(self.candidate_check_path)

    def check_consistency(self) -> None:
        card = self._current_or_form()
        if not self.candidate_check_path:
            self.log_requested.emit("Character: chua import output image/video frame de check.")
            return
        result = AiVisionService(self._build_vision_provider()).compare_character(card, self.candidate_check_path)
        self.check_result.setPlainText(
            f"Status: {result.status}\n"
            f"Score: {result.score}/100\n"
            f"Differences:\n- " + "\n- ".join(result.differences or ["manual preview required"]) + "\n\n"
            f"Detail:\n{result.detail}"
        )
        self._show_reference_preview(result.reference_image)
        self._show_candidate_preview(result.candidate_image)
        self.log_requested.emit(f"Character: consistency check xong, status={result.status}, score={result.score}.")

    def _build_vision_provider(self):
        provider_name = str(getattr(self.config, "vision_provider", "") or "").strip().lower()
        if not provider_name:
            return LocalMockProvider()
        if provider_name == "custom" and self.config.custom_ai_endpoint:
            return CustomAiProvider(self.config.custom_ai_endpoint, self.config.secrets.custom_ai_api_key)
        if provider_name == "ai_9router" and self.config.secrets.openai_compatible_api_key:
            return NineRouterAiProvider(
                self.config.secrets.openai_compatible_api_key,
                base_url=self.config.ninerouter_base_url,
                model=self.config.ninerouter_model,
            )
        if provider_name == "gemini" and self.config.secrets.gemini_api_key:
            return GeminiProvider(self.config.secrets.gemini_api_key)
        if provider_name == "openai" and self.config.secrets.openai_api_key:
            return OpenAiProvider(self.config.secrets.openai_api_key)
        return LocalMockProvider()

    def _on_character_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if not current:
            return
        character_id = str(current.data(Qt.ItemDataRole.UserRole))
        card = self.library.get(character_id)
        if not card:
            return
        self.current_card = card
        self._set_form(card)
        self._render_reference_images(card)
        self.generate_character_card()

    def _card_from_form(self) -> CharacterCard:
        base = self.current_card or CharacterCard()
        return CharacterCard(
            id=base.id,
            name=self.name.text().strip() or "Character",
            age=self.age.text().strip(),
            gender=self.gender.text().strip(),
            face_description=self.face.text().strip(),
            hair=self.hair.text().strip(),
            outfit=self.outfit.text().strip(),
            accessories=self.accessories.text().strip(),
            body_type=self.body_type.text().strip(),
            personality=self.personality.text().strip(),
            art_style=self.art_style.text().strip(),
            negative_traits=self.negative_traits.text().strip(),
            reference_images=list(base.reference_images),
            primary_reference_image=base.primary_reference_image,
            created_at=base.created_at,
        )

    def _current_or_form(self) -> CharacterCard:
        card = self._card_from_form()
        self.current_card = card
        return card

    def _ensure_saved_card(self) -> CharacterCard:
        card = self._card_from_form()
        self.library.save(card)
        self.current_card = card
        self.load_characters()
        self._select_character(card.id)
        return card

    def _set_form(self, card: CharacterCard) -> None:
        self.name.setText(card.name)
        self.age.setText(card.age)
        self.gender.setText(card.gender)
        self.face.setText(card.face_description)
        self.hair.setText(card.hair)
        self.outfit.setText(card.outfit)
        self.accessories.setText(card.accessories)
        self.body_type.setText(card.body_type)
        self.personality.setText(card.personality)
        self.art_style.setText(card.art_style)
        self.negative_traits.setText(card.negative_traits)
        self._render_reference_images(card)

    def _select_character(self, character_id: str) -> None:
        for row in range(self.character_list.count()):
            item = self.character_list.item(row)
            if str(item.data(Qt.ItemDataRole.UserRole)) == character_id:
                self.character_list.setCurrentRow(row)
                return

    def _render_reference_images(self, card: CharacterCard) -> None:
        self.reference_list.clear()
        for path in card.reference_images:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, path)
            label = Path(path).name
            if path == card.primary_reference_image:
                label = f"[MAIN] {label}"
            item.setText(label)
            pixmap = QPixmap(path)
            if not pixmap.isNull():
                item.setIcon(
                    QIcon(
                        pixmap.scaled(
                            120, 120, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                        )
                    )
                )
            item.setToolTip(path)
            self.reference_list.addItem(item)
        self._show_reference_preview(
            card.primary_reference_image or (card.reference_images[0] if card.reference_images else "")
        )

    def _selected_reference_path(self) -> str:
        item = self.reference_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    def _show_reference_preview(self, path: str) -> None:
        self._set_preview(self.reference_preview, path, "Reference")

    def _show_candidate_preview(self, path: str) -> None:
        self._set_preview(self.candidate_preview, path, "Candidate")

    def _set_preview(self, label: QLabel, path: str, fallback: str) -> None:
        if not path or not Path(path).exists():
            label.setPixmap(QPixmap())
            label.setText(fallback)
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            label.setText(path)
            return
        label.setPixmap(
            pixmap.scaled(300, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )


class CharacterTab(CharacterConsistencyTab):
    pass


def open_path(path: str) -> None:
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
