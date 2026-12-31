"""Adaptive image and duration planning for Auto Publish videos."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat

MIN_ADAPTIVE_VIDEO_SECONDS = 1
MAX_ADAPTIVE_VIDEO_SECONDS = 120
DEFAULT_SCENE_SECONDS = 6.0
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class VisualPlan:
    visuals: list[Path]
    target_duration_seconds: int
    max_duration_seconds: int
    preferred_scene_seconds: float
    collected_source_count: int
    unique_source_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "visuals": [str(path) for path in self.visuals],
            "target_duration_seconds": self.target_duration_seconds,
            "max_duration_seconds": self.max_duration_seconds,
            "preferred_scene_seconds": self.preferred_scene_seconds,
            "collected_source_count": self.collected_source_count,
            "unique_source_count": self.unique_source_count,
            "planned_visual_count": len(self.visuals),
        }


def _dedupe_paths(images: list[Path]) -> list[Path]:
    unique: list[Path] = []
    seen: set[str] = set()
    fingerprints: list[tuple[int, int, float, tuple[int, int, int]]] = []
    for raw_path in images:
        path = Path(raw_path)
        key = str(path.resolve(strict=False)).casefold()
        if key in seen:
            continue
        seen.add(key)
        fingerprint = _image_fingerprint(path)
        if fingerprint is not None and any(
            _same_image_fingerprint(fingerprint, existing)
            for existing in fingerprints
        ):
            logger.info("Visual plan removed duplicate article image: %s", path)
            continue
        unique.append(path)
        if fingerprint is not None:
            fingerprints.append(fingerprint)
    return unique


def _image_fingerprint(
    path: Path,
) -> tuple[int, int, float, tuple[int, int, int]] | None:
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            ratio = round(image.width / max(1, image.height), 3)
            color_sample = image.resize((16, 16), Image.Resampling.LANCZOS)
            color_mean = tuple(int(round(value)) for value in ImageStat.Stat(color_sample).mean)
            grayscale = image.convert("L")
            average_sample = grayscale.resize((16, 16), Image.Resampling.LANCZOS)
            average_pixels = list(average_sample.getdata())
            average_value = sum(average_pixels) / len(average_pixels)
            average_hash = sum(
                1 << index
                for index, value in enumerate(average_pixels)
                if value >= average_value
            )
            difference_sample = grayscale.resize((17, 16), Image.Resampling.LANCZOS)
            difference_pixels = list(difference_sample.getdata())
            difference_hash = 0
            for row in range(16):
                offset = row * 17
                for column in range(16):
                    if difference_pixels[offset + column] > difference_pixels[offset + column + 1]:
                        difference_hash |= 1 << (row * 16 + column)
            return average_hash, difference_hash, ratio, color_mean
    except (OSError, ValueError):
        return None


def _same_image_fingerprint(
    left: tuple[int, int, float, tuple[int, int, int]],
    right: tuple[int, int, float, tuple[int, int, int]],
) -> bool:
    left_average, left_difference, left_ratio, left_color = left
    right_average, right_difference, right_ratio, right_color = right
    color_distance = sum(abs(a - b) for a, b in zip(left_color, right_color, strict=True))
    return bool(
        abs(left_ratio - right_ratio) <= 0.15
        and (left_average ^ right_average).bit_count() <= 24
        and (left_difference ^ right_difference).bit_count() <= 40
        and color_distance <= 45
    )


def _even_subset(images: list[Path], count: int) -> list[Path]:
    if count >= len(images):
        return list(images)
    if count <= 1:
        return images[:1]
    last_index = len(images) - 1
    indexes = [round(index * last_index / (count - 1)) for index in range(count)]
    return [images[index] for index in indexes]


def build_visual_plan(
    images: list[Path],
    *,
    configured_duration: object,
    preferred_scene_seconds: object = DEFAULT_SCENE_SECONDS,
) -> VisualPlan:
    """Select an ordered image set and matching narration target duration."""
    unique = _dedupe_paths([Path(path) for path in images])
    try:
        configured = int(float(configured_duration))
    except (TypeError, ValueError):
        configured = MIN_ADAPTIVE_VIDEO_SECONDS
    max_duration = max(
        MIN_ADAPTIVE_VIDEO_SECONDS,
        min(MAX_ADAPTIVE_VIDEO_SECONDS, configured),
    )

    try:
        scene_seconds = float(preferred_scene_seconds)
    except (TypeError, ValueError):
        scene_seconds = DEFAULT_SCENE_SECONDS
    scene_seconds = max(3.0, min(8.0, scene_seconds))

    gallery_duration = min(
        MAX_ADAPTIVE_VIDEO_SECONDS,
        int(math.ceil(len(unique) * scene_seconds)),
    )
    target_duration = max(max_duration, gallery_duration)
    return VisualPlan(
        visuals=list(unique),
        target_duration_seconds=target_duration,
        max_duration_seconds=target_duration,
        preferred_scene_seconds=scene_seconds,
        collected_source_count=len(images),
        unique_source_count=len(unique),
    )
