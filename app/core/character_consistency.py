from __future__ import annotations

import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import DATA_DIR, ensure_app_dirs
from app.core.database import AppDatabase

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


@dataclass(slots=True)
class CharacterCard:
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    name: str = "Character"
    age: str = ""
    gender: str = ""
    face_description: str = ""
    hair: str = ""
    outfit: str = ""
    accessories: str = ""
    body_type: str = ""
    personality: str = ""
    art_style: str = ""
    negative_traits: str = ""
    reference_images: list[str] = field(default_factory=list)
    primary_reference_image: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # Backward-compatible aliases used by the older skeleton tab.
    face: str = ""
    visual_style: str = ""

    def __post_init__(self) -> None:
        if self.face and not self.face_description:
            self.face_description = self.face
        if self.visual_style and not self.art_style:
            self.art_style = self.visual_style
        if not self.primary_reference_image and self.reference_images:
            self.primary_reference_image = self.reference_images[0]

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CharacterCard:
        data = dict(payload)
        if "character_id" in data and "id" not in data:
            data["id"] = data.pop("character_id")
        allowed = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in allowed})

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["face"] = self.face_description
        payload["visual_style"] = self.art_style
        return payload

    def short_description(self) -> str:
        parts = [self.name]
        for value in (self.age, self.gender, self.face_description, self.hair, self.outfit):
            if value:
                parts.append(value)
        return ", ".join(parts)

    def detailed_description(self) -> str:
        fields = [
            ("Name", self.name),
            ("Age", self.age),
            ("Gender", self.gender),
            ("Face", self.face_description),
            ("Hair", self.hair),
            ("Body type", self.body_type),
            ("Outfit", self.outfit),
            ("Accessories", self.accessories),
            ("Personality", self.personality),
            ("Art style", self.art_style),
        ]
        return "\n".join(f"{label}: {value}" for label, value in fields if value)

    def english_prompt(self) -> str:
        prompt_parts = [
            f"{self.name}, the same character as the reference image",
            self.age and f"{self.age} years old",
            self.gender,
            self.face_description and f"face: {self.face_description}",
            self.hair and f"hair: {self.hair}",
            self.body_type and f"body type: {self.body_type}",
            self.outfit and f"outfit: {self.outfit}",
            self.accessories and f"accessories: {self.accessories}",
            self.personality and f"personality: {self.personality}",
            self.art_style and f"visual style: {self.art_style}",
        ]
        return ", ".join(part for part in prompt_parts if part)

    def negative_prompt(self) -> str:
        base = [
            "different person",
            "identity drift",
            "changed face shape",
            "changed age",
            "inconsistent facial structure",
            "wrong hairstyle",
            "distorted anatomy",
            "extra fingers",
            "low quality",
            "watermark",
        ]
        if self.negative_traits:
            base.append(self.negative_traits)
        return ", ".join(base)

    def consistency_instruction(
        self,
        *,
        lock_face: bool = True,
        lock_outfit: bool = True,
        allow_outfit_change: bool = False,
        lock_style: bool = True,
        preserve_age: bool = True,
        preserve_identity: bool = True,
    ) -> str:
        instructions = [
            "same character as reference image",
            "consistent facial structure",
            "preserve identity" if preserve_identity else "",
            "do not change face shape" if lock_face else "",
            "same hairstyle",
            "do not change age" if preserve_age else "",
            "consistent proportions",
            "same outfit"
            if lock_outfit and not allow_outfit_change
            else "allow outfit change only if the scene requires it",
            "same art style" if lock_style else "",
        ]
        return "; ".join(item for item in instructions if item)

    def style_instruction(self, *, lock_style: bool = True) -> str:
        if lock_style and self.art_style:
            return f"Keep the same art style across all scenes: {self.art_style}."
        if self.art_style:
            return f"Preferred art style: {self.art_style}."
        return "Keep a coherent visual style across all scenes."

    def locked_prompt(self) -> str:
        return self.character_card_text()

    def character_card_text(self) -> str:
        return (
            f"Short description:\n{self.short_description()}\n\n"
            f"Detailed description:\n{self.detailed_description()}\n\n"
            f"English prompt:\n{self.english_prompt()}\n\n"
            f"Negative prompt:\n{self.negative_prompt()}\n\n"
            f"Consistency instruction:\n{self.consistency_instruction()}\n\n"
            f"Style instruction:\n{self.style_instruction()}"
        )


class CharacterLibrary:
    def __init__(self, base_dir: str | Path | None = None, database: AppDatabase | None = None):
        ensure_app_dirs()
        self.database = database or AppDatabase()
        self.base_dir = Path(base_dir or DATA_DIR / "characters")
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def list(self) -> list[CharacterCard]:
        return [CharacterCard.from_dict(row) for row in self.database.list_characters()]

    def list_cards(self) -> list[str]:
        return [card.name for card in self.list()]

    def get(self, character_id: str) -> CharacterCard | None:
        payload = self.database.get_character(character_id)
        return CharacterCard.from_dict(payload) if payload else None

    def load(self, name: str) -> CharacterCard:
        for card in self.list():
            if card.name == name or card.id == name:
                return card
        raise FileNotFoundError(f"Không tìm thấy character: {name}")

    def save(self, card: CharacterCard) -> str:
        card.updated_at = time.time()
        if not card.created_at:
            card.created_at = card.updated_at
        self.database.save_character(card.to_dict())
        return card.id

    def delete(self, character_id: str, *, delete_files: bool = False) -> None:
        card = self.get(character_id)
        self.database.delete_character(character_id)
        if delete_files and card:
            shutil.rmtree(self.character_dir(card), ignore_errors=True)

    def character_dir(self, card: CharacterCard) -> Path:
        target = self.base_dir / sanitize_name(card.id)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def import_reference_images(self, card: CharacterCard, image_paths: list[str]) -> CharacterCard:
        target_dir = self.character_dir(card) / "references"
        target_dir.mkdir(parents=True, exist_ok=True)
        images = list(card.reference_images)
        for image_path in image_paths:
            source = Path(image_path)
            if not source.exists() or source.suffix.lower() not in IMAGE_EXTENSIONS:
                raise FileNotFoundError(f"Ảnh reference không hợp lệ: {image_path}")
            target = target_dir / f"{int(time.time() * 1000)}_{sanitize_name(source.stem)}{source.suffix.lower()}"
            shutil.copy2(source, target)
            images.append(str(target))
        card.reference_images = _dedupe_existing(images)
        if not card.primary_reference_image and card.reference_images:
            card.primary_reference_image = card.reference_images[0]
        self.save(card)
        return card

    def remove_reference_image(
        self, card: CharacterCard, image_path: str, *, delete_file: bool = False
    ) -> CharacterCard:
        card.reference_images = [path for path in card.reference_images if path != image_path]
        if card.primary_reference_image == image_path:
            card.primary_reference_image = card.reference_images[0] if card.reference_images else ""
        if delete_file:
            Path(image_path).unlink(missing_ok=True)
        self.save(card)
        return card

    def set_primary_reference(self, card: CharacterCard, image_path: str) -> CharacterCard:
        if image_path not in card.reference_images:
            raise ValueError("Ảnh này chưa thuộc character hiện tại.")
        card.primary_reference_image = image_path
        self.save(card)
        return card


def build_scene_prompt(
    card: CharacterCard,
    scene_text: str,
    *,
    lock_face: bool = True,
    lock_outfit: bool = True,
    allow_outfit_change: bool = False,
    lock_style: bool = True,
    preserve_age: bool = True,
    preserve_identity: bool = True,
) -> str:
    return (
        f"{card.english_prompt()}\n"
        f"Scene: {scene_text.strip() or 'A cinematic scene featuring this character.'}\n"
        f"Consistency: {card.consistency_instruction(lock_face=lock_face, lock_outfit=lock_outfit, allow_outfit_change=allow_outfit_change, lock_style=lock_style, preserve_age=preserve_age, preserve_identity=preserve_identity)}\n"
        f"{card.style_instruction(lock_style=lock_style)}\n"
        f"Negative prompt: {card.negative_prompt()}"
    )


def sanitize_name(name: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in str(name)).strip("_")
    return safe or "character"


def _dedupe_existing(paths: list[str]) -> list[str]:
    result: list[str] = []
    for path in paths:
        if path and Path(path).exists() and path not in result:
            result.append(path)
    return result
