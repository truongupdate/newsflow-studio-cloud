"""Pure quality-scoring helpers for the auto pipeline evaluation step.

These heuristics score how well a localized video turned out (original-text
removal, translation quality, subtitle readability, audio sync). They were
previously embedded in ``app/ui/main_window.py`` with no direct test coverage.
They are pure (no Qt, no I/O) so they live here to be unit-tested and reused.
"""

from __future__ import annotations

from typing import Any

from app.core.foreign_text_mask import ForeignTextMaskPlan
from app.core.subtitle import SubtitleDocument, SubtitleStyle, format_subtitle_text
from app.providers.translation_base import looks_garbled_translation

__all__ = [
    "is_cjk_char",
    "contains_cjk",
    "same_subtitle_text",
    "score_original_text_removed",
    "score_translation_quality",
    "score_subtitle_readability",
    "score_audio_sync",
    "final_render_timeline_padding",
]


def is_cjk_char(char: str) -> bool:
    """True when ``char`` is a CJK / Japanese kana / Hangul code point."""
    if not char:
        return False
    code = ord(char)
    return 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF or 0x3040 <= code <= 0x30FF or 0xAC00 <= code <= 0xD7AF


def contains_cjk(text: str) -> bool:
    """True when any character in ``text`` is CJK/kana/Hangul."""
    return any(is_cjk_char(char) for char in text or "")


def same_subtitle_text(left: str, right: str) -> bool:
    """Case-insensitive, whitespace-normalised equality of two subtitle strings."""
    left_value = " ".join((left or "").replace("\n", " ").split()).casefold()
    right_value = " ".join((right or "").replace("\n", " ").split()).casefold()
    return bool(left_value) and left_value == right_value


def score_original_text_removed(text_result: dict[str, Any], mask_plan: ForeignTextMaskPlan) -> float:
    """Score (0-98) how well the original on-screen foreign text was removed."""
    removed = int(text_result.get("removed_region_count") or 0) if isinstance(text_result, dict) else 0
    timeline = int(text_result.get("timeline_count") or 0) if isinstance(text_result, dict) else 0
    remaining = int(text_result.get("verification_remaining_count") or 0) if isinstance(text_result, dict) else 0
    verify_passes = int(text_result.get("verification_pass_count") or 0) if isinstance(text_result, dict) else 0
    if removed > 0:
        score = 92.0 if verify_passes else 88.0
        if timeline >= 20:
            score += 3.0
        score -= min(28.0, remaining * 4.0)
        return max(40.0, min(98.0, score))
    if getattr(mask_plan, "found_regions", False):
        return 78.0
    return 58.0


def score_translation_quality(document: SubtitleDocument) -> float:
    """Score (0-96) translation quality based on empty/garbled/untranslated lines."""
    lines = [line for line in document.lines if line.text.strip()]
    if not lines:
        return 0.0
    issues = 0
    for line in lines:
        translation = line.translation.strip() if line.translation else line.text.strip()
        if not translation:
            issues += 1
            continue
        if contains_cjk(translation) or looks_garbled_translation(translation):
            issues += 1
            continue
        if same_subtitle_text(line.text, translation):
            issues += 1
    issue_ratio = issues / max(1, len(lines))
    score = 92.0 - issue_ratio * 70.0
    return round(max(20.0, min(96.0, score)), 1)


def score_subtitle_readability(document: SubtitleDocument, style: SubtitleStyle) -> float:
    """Score (0-98) subtitle readability based on line count and length per line."""
    style = style.normalized()
    visible = [line for line in document.lines if (line.translation or line.text).strip()]
    if not visible:
        return 0.0
    issues = 0
    for line in visible:
        text = format_subtitle_text(line.translation or line.text, style)
        parts = text.splitlines() or [text]
        if len(parts) > 2:
            issues += 1
        if any(len(part) > 34 for part in parts):
            issues += 1
    issue_ratio = issues / max(1, len(visible))
    score = 96.0 - issue_ratio * 45.0
    if style.background_box and 20 <= style.background_opacity <= 55:
        score += 2.0
    return round(max(35.0, min(98.0, score)), 1)


def score_audio_sync(original_duration: float, output_duration: float) -> float:
    """Score (45-98) how closely the output duration matches the source."""
    if original_duration <= 0 or output_duration <= 0:
        return 70.0
    delta = abs(float(original_duration) - float(output_duration))
    if delta <= 0.3:
        return 98.0
    if delta <= 1.0:
        return 92.0
    if delta <= 2.0:
        return 84.0
    return max(45.0, 84.0 - min(35.0, delta * 5.0))


def final_render_timeline_padding(padding: int) -> int:
    """Clamp raw OCR padding for the final render cleaner.

    OCR boxes tend to hug glyph edges. The final pass needs enough padding to
    cover antialiasing/stroke around hard subtitles while staying tighter than
    the broad preview masks.
    """
    return max(4, min(22, int(round(max(0, int(padding or 0)) * 0.80))))
