"""Video render engine (Requirement 11).

File: app/services/render_service.py
Purpose: Compose a vertical news video from visuals, a voice track, and a
    script. This module owns the pure, testable parts of rendering: subtitle
    timing from the voice/script, the four template layouts (Breaking News,
    TikTok News, Modern News, Fast News), and a render orchestrator that builds
    a composition plan and validates output with ffprobe. The heavy MoviePy/
    FFmpeg work is delegated to an injected renderer backend so unit tests run
    without encoding real video.
Author: NewsFlow AI Team â€” Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from threading import Event
from typing import Protocol
import os
import time
from uuid import uuid4

from app.core.models.errors import OperationCancelledError
from app_newsflow_legacy.core.constants import RenderStatus
from app_newsflow_legacy.core.exceptions import RenderError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "NEWSFLOW_BRAND_COLOR",
    "NEWSFLOW_BRAND_LABEL",
    "SAMPLE_NEWS_BRAND_COLOR",
    "SAMPLE_NEWS_BRAND_LABEL",
    "RESOLUTION_DRAFT",
    "RESOLUTION_FINAL",
    "NumberPopup",
    "RenderBackend",
    "RenderResult",
    "RenderService",
    "RenderSpec",
    "RenderStylePreset",
    "RenderStyleProfile",
    "RenderTemplate",
    "SubtitleCue",
    "VisualSegment",
    "WordWindow",
    "apply_render_style_preset",
    "HEADLINE_BODY_PAUSE_SECONDS",
    "BODY_SUBTITLE_FONT_SIZE",
    "BODY_SUBTITLE_MAX_LINES",
    "BODY_SUBTITLE_STROKE_WIDTH",
    "DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS",
    "build_number_popups",
    "build_subtitles",
    "build_visual_segments",
    "build_word_windows",
    "derive_render_style_profile",
    "normalize_headline",
    "repair_text_artifacts",
]

# Standard output resolutions (Requirement 11.4).
RESOLUTION_DRAFT = "720x1280"
RESOLUTION_FINAL = "1080x1920"

NEWSFLOW_BRAND_LABEL = "NEWSFLOW"
NEWSFLOW_BRAND_COLOR = "#e91e63"
SAMPLE_NEWS_ACCENT_COLOR = (16, 166, 106)
SAMPLE_NEWS_BRAND_LABEL = "NEWS"
SAMPLE_NEWS_BRAND_COLOR = "#10a66a"

# Approximate spoken words per second (matches the script service estimate).
WORDS_PER_SECOND = 2.6
# Maximum words shown per subtitle cue. Longer cue context keeps captions on
# screen until a natural phrase is spoken instead of flipping every few words.
WORDS_PER_CUE = 12
# Body captions need enough phrase context for word-by-word highlighting, while
# still staying compact enough to wrap cleanly in the lower safe zone.
BODY_WORDS_PER_CUE = 18
# Thumbnail frame grab time in seconds (Requirement 11.5).
THUMBNAIL_TIME_SEC = 2.0
THUMBNAIL_TITLE_CARD_MARGIN_SEC = 0.08
THUMBNAIL_MIN_TIME_SEC = 0.2
# Opening title graphics should introduce the story with enough dwell time to
# read like a short-form news card, while still leaving most of the video to the
# source footage and captions.
OPENING_OVERLAY_MIN_SECONDS = 5.0
OPENING_OVERLAY_MAX_SECONDS = 5.8
HEADLINE_BODY_PAUSE_SECONDS = 1.0
BODY_SUBTITLE_FONT_SIZE = 40
BODY_SUBTITLE_MAX_LINES = 2
BODY_SUBTITLE_STROKE_WIDTH = 2
_SUBTITLE_LAYOUT_WIDTH_RATIO = 0.92
_SUBTITLE_LAYOUT_HORIZONTAL_PADDING = 40
_SUBTITLE_AVERAGE_CHAR_WIDTH_RATIO = 0.50
_SUBTITLE_LAYOUT_SAFETY_RATIO = 0.95
_SUBTITLE_COMMA_PAUSE_WEIGHT = 0.35
_SUBTITLE_TERMINAL_PAUSE_WEIGHT = 0.85
_MIN_READABLE_SUBTITLE_SECONDS = 1.0
DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS = 0.0
MAX_SUBTITLE_SYNC_LEAD_SECONDS = 0.5


def _default_hook_sfx() -> list[str]:
    return ["hit_soft", "pop"]


def _default_transition_sfx() -> list[str]:
    return ["whoosh_light"]


def _default_climax_sfx() -> list[str]:
    return ["riser_short", "impact_soft"]


class RenderTemplate(StrEnum):
    """Selectable video templates (Requirement 11.1)."""

    BREAKING_NEWS = "breaking_news"
    TIKTOK_NEWS = "tiktok_news"
    MODERN_NEWS = "modern_news"
    FAST_NEWS = "fast_news"


class RenderStylePreset(StrEnum):
    """High-level render style bundles exposed in Video Studio."""

    NEWSFLOW_VIRAL_NEWS = "newsflow_viral_news"
    CLEAN_EDITORIAL = "clean_editorial"
    CLASSIC = "classic"


@dataclass(frozen=True)
class RenderStyleProfile:
    """Content-aware visual style knobs for short-form news renders.

    The profile is intentionally generic Vietnamese short-form news styling. It
    avoids any outlet logo/brand while letting the backend pick sensible accent
    colors, labels, and clutter limits per story type.
    """

    name: str = "default"
    banner_label: str = "TIN NHANH"
    accent_color: tuple[int, int, int] = (233, 30, 99)
    headline_card: bool = False
    number_popup_limit: int = 6


def _default_style_profile() -> RenderStyleProfile:
    """Return the default short-form news style profile."""
    return RenderStyleProfile()


_WHITESPACE_RE = re.compile(r"\s+", re.UNICODE)
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+", re.UNICODE)
_CLAUSE_BOUNDARY_RE = re.compile(r"(?<=[,;:])\s+", re.UNICODE)
_WORD_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_SUBTITLE_DISPLAY_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bt\s*\.?\s*p\s*\.?\s*h\s*\.?\s*c\s*\.?\s*m\b", re.I), "TP.HCM"),
    (re.compile(r"\btp\s*\.?\s*hcm\b", re.I), "TP.HCM"),
    (re.compile(r"\bh\s*\.?\s*c\s*\.?\s*m\b", re.I), "HCM"),
    (re.compile(r"\bp\s*\.?\s*v\s*\.?\s*f\b", re.I), "PVF"),
    (re.compile(r"\bv\s*\.?\s*f\s*\.?\s*f\b", re.I), "VFF"),
    (re.compile(r"\ba\s*\.?\s*s\s*\.?\s*e\s*\.?\s*a\s*\.?\s*n\b", re.I), "ASEAN"),
    (re.compile(r"\bths\b", re.I), "ThS."),
    (re.compile(r"\bbs\b", re.I), "BS."),
    (re.compile(r"\bckii\b", re.I), "CKII"),
    (re.compile(r"\ba\s*[- ]\s*pa\s*[- ]\s*chi\b", re.I), "Apache"),
    (re.compile(r"\bhooc\s*[- ]\s*mut\b", re.I), "Hormuz"),
)
_TEXT_ARTIFACT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\s*[\x80-\x9f\u2020\xa1]+\s+c\s+cho\s+biáº¿t\s*", re.I),
        " ",
    ),
    (re.compile(r"\s+\bc\s+cho\s+biáº¿t\b\s*", re.I), " "),
    (
        re.compile(
            r"\s*\u00c4\s+\u00c6\s+\u00e1\s*c\s+cho\s+bi\u00e1\u00ba\s*t\s*",
            re.I,
        ),
        " ",
    ),
    (re.compile(r"\bcho\s+bi\u00e1\u00ba\s*t\b", re.I), "cho bi\u1ebft"),
    (re.compile(r"\bbi\u00e1\u00ba\s*t\b", re.I), " "),
    (
        re.compile(
            r"\s*\u00c4\s*\u00a0?\s+\u00c6\s+\u00e1\s*c\s+cho\s+bi\S{0,8}t\s*",
            re.I,
        ),
        " ",
    ),
    (
        re.compile(
            r"\bcho\s+bi(?:\u00e1\s*\u00ba|\u00e1\u00ba|\u1ea0)\S{0,4}t\b",
            re.I,
        ),
        "cho bi\u1ebft",
    ),
    (re.compile(r"\bbi(?:\u00e1\s*\u00ba|\u00e1\u00ba|\u1ea0)\S{0,4}t\b", re.I), " "),
)
_RESIDUAL_MOJIBAKE_RE = re.compile(
    r"(?:[\x80-\x9f]|\u2020|\u00a1|\u00c3|\u00c2|\u00c4|\u00c6|\u0192|\ufffd|\u00e2\u20ac|\u20ac|\u2122|\u00bb|\u00ba)+",
)
_MOJIBAKE_SIGNAL_RE = re.compile(
    r"(?:\u00c3|\u00c2|\u00c4|\u00c6|\u0192|\ufffd|\u00e2\u20ac|\u20ac|\u2122|\u00bb|\u00ba|\u00e1[\u00bb\u00ba])",
    re.IGNORECASE,
)
_HEADLINE_MAX_WORDS = 20
_HEADLINE_MAX_CHARS = 136
_SUBTITLE_WEAK_ENDINGS = {
    "a",
    "anh",
    "ap",
    "an",
    "ban",
    "bay",
    "bi",
    "boi",
    "bac",
    "cam",
    "cac",
    "cho",
    "co",
    "cua",
    "dang",
    "da",
    "de",
    "den",
    "do",
    "du",
    "duoc",
    "dien",
    "gan",
    "hon",
    "khien",
    "khi",
    "khong",
    "la",
    "long",
    "mot",
    "nhung",
    "on",
    "sau",
    "san",
    "se",
    "thanh",
    "thang",
    "theo",
    "tinh",
    "toi",
    "tram",
    "truoc",
    "tu",
    "tuyen",
    "vao",
    "ve",
    "vi",
    "vo",
    "voi",
}
_SUBTITLE_UNIT_STARTS = {
    "dong",
    "ha",
    "lan",
    "m",
    "m2",
    "nam",
    "ngay",
    "phan",
    "thang",
    "ti",
    "ty",
    "tuoi",
}

def repair_text_artifacts(text: str) -> str:
    """Remove common mojibake fragments that can leak from scraped scripts."""
    cleaned = _repair_mojibake_encoding(str(text or ""))
    for pattern, replacement in _TEXT_ARTIFACT_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = _RESIDUAL_MOJIBAKE_RE.sub(" ", cleaned)
    for pattern, replacement in _TEXT_ARTIFACT_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()

def _repair_mojibake_encoding(text: str) -> str:
    """Best-effort repair for text decoded through the wrong encoding stack."""
    cleaned = text
    try:
        from ftfy import fix_text  # type: ignore[import-not-found]
    except Exception:
        fix_text = None  # type: ignore[assignment]
    if fix_text is not None:
        for _ in range(2):
            try:
                repaired = fix_text(cleaned)
            except Exception:
                break
            if repaired == cleaned:
                break
            cleaned = repaired
    for _ in range(2):
        repaired = _repair_mojibake_by_redecode(cleaned)
        if repaired == cleaned:
            return cleaned
        cleaned = repaired
    return cleaned


def _repair_mojibake_by_redecode(text: str) -> str:
    """Repair common UTF-8 text that was read as latin1/cp1252."""
    best = text
    best_score = _mojibake_score(best)
    for encoding in ("latin1", "cp1252"):
        try:
            candidate = text.encode(encoding).decode("utf-8")
        except UnicodeError:
            continue
        score = _mojibake_score(candidate)
        if score < best_score:
            best = candidate
            best_score = score
    return best

def _mojibake_score(text: str) -> int:
    """Return a rough count of wrong-decoding markers in display text."""
    if not text:
        return 0
    score = len(_MOJIBAKE_SIGNAL_RE.findall(text)) * 4
    score += len(re.findall(r"\b(?:bi|cho)\u00e1[\u00bb\u00ba]\S*", text, re.I)) * 6
    return score

def normalize_headline(
    text: str,
    *,
    max_words: int = _HEADLINE_MAX_WORDS,
    max_chars: int = _HEADLINE_MAX_CHARS,
) -> str:
    """Normalize a headline/hook so it fits a mobile opening card.

    Args:
        text: Raw article title, script title, or hook text.
        max_words: Maximum displayed word count.
        max_chars: Maximum displayed character count.

    Returns:
        A compact one-line-ish headline with collapsed whitespace.
    """
    cleaned = _polish_display_text(text or "").strip(" -\t\r\n")
    if not cleaned:
        return ""
    first_sentence = _SENTENCE_BOUNDARY_RE.split(cleaned, maxsplit=1)[0].strip()
    if first_sentence:
        cleaned = first_sentence
    clauses = [part.strip() for part in _CLAUSE_BOUNDARY_RE.split(cleaned) if part.strip()]
    if len(clauses) > 1:
        candidate = clauses[0]
        for clause in clauses[1:]:
            merged = f"{candidate} {clause}".strip()
            if max_words > 0 and len(merged.split()) > max_words:
                break
            if max_chars > 0 and len(merged) > max_chars:
                break
            candidate = merged
        cleaned = candidate
    words = cleaned.split()
    if max_words > 0 and len(words) > max_words:
        cleaned = " ".join(words[:max_words])
    if max_chars > 0 and len(cleaned) > max_chars:
        clipped = cleaned[:max_chars].rsplit(" ", 1)[0].strip()
        cleaned = clipped or cleaned[:max_chars].strip()
    return cleaned.strip(" ,.;:")


def _split_subtitle_clauses(sentence: str) -> list[str]:
    """Split a sentence into natural subtitle clauses."""
    clauses = [part.strip() for part in _CLAUSE_BOUNDARY_RE.split(sentence) if part.strip()]
    return clauses or [sentence]

def _polish_display_text(text: str) -> str:
    """Return display text for captions/headlines without TTS phonetics leaking in."""
    cleaned = repair_text_artifacts(text)
    if not cleaned:
        return ""
    for pattern, replacement in _SUBTITLE_DISPLAY_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = re.sub(
        r"\b(\d{1,2})\s+h\s+(\d{1,2})\b",
        lambda match: f"{match.group(1)}h{match.group(2)}",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(
        r"\b[uU]\s+(\d{1,2})\b",
        lambda match: f"U{match.group(1)}",
        cleaned,
    )
    return _WHITESPACE_RE.sub(" ", cleaned).strip()

def derive_render_style_profile(
    *, title: str, category: str, narration: str, visual_count: int
) -> RenderStyleProfile:
    """Choose a generic short-form news style profile from article content.

    Args:
        title: Article/script title or hook.
        category: Article category/tag text when available.
        narration: Full script narration.
        visual_count: Count of source visuals before generated fallback.

    Returns:
        A :class:`RenderStyleProfile` suitable for the story type.
    """
    if visual_count <= 0:
        return RenderStyleProfile(
            name="no_image",
            banner_label="TIN Tï¿½M Tá»«T",
            accent_color=(233, 30, 99),
            number_popup_limit=3,
        )

    folded_title = _fold_vietnamese(f"{title} {category}")
    folded_all = _fold_vietnamese(f"{title} {category} {narration}")
    figure_count = len(_FIGURE_RE.findall(narration or ""))

    if "du lieu" in folded_title or figure_count >= 4:
        return RenderStyleProfile(
            name="data",
            banner_label="Sá» LIá»†U",
            accent_color=(233, 30, 99),
            number_popup_limit=3,
        )
    if _contains_any(
        folded_all,
        (
            "thoi tiet",
            "du bao",
            "mua lon",
            "khong khi lanh",
            "nang nong",
            "ap thap",
            "ngap lut",
        ),
    ):
        return RenderStyleProfile(
            name="weather",
            banner_label="THá»œI TIáº¾T",
            accent_color=(0, 132, 255),
            number_popup_limit=4,
        )
    if _contains_any(
        folded_all,
        (
            "tai nan",
            "chay lon",
            "no lon",
            "tu vong",
            "cap cuu",
            "khan cap",
            "tin nong",
            "canh bao",
            "bat giu",
        ),
    ):
        return RenderStyleProfile(
            name="urgent",
            banner_label="TIN Nï¿½NG",
            accent_color=(235, 42, 40),
            number_popup_limit=4,
        )
    if _contains_any(
        folded_all,
        ("vi sao", "la gi", "giai thich", "can biet", "huong dan", "cach "),
    ):
        return RenderStyleProfile(
            name="explainer",
            banner_label="GIá»šI THï¿½CH",
            accent_color=(233, 30, 99),
            number_popup_limit=4,
        )
    if _contains_any(
        folded_all,
        ("xa hoi", "doi song", "cong dong", "mang xa hoi", "hoc sinh", "y te"),
    ):
        return RenderStyleProfile(
            name="social",
            banner_label="Xï¿½ Há»˜I",
            accent_color=(233, 30, 99),
            number_popup_limit=5,
        )
    return _default_style_profile()


def _fold_vietnamese(value: str) -> str:
    """Lowercase and strip Vietnamese accents for robust keyword matching."""
    lowered = value.lower().replace("Ä‘", "d").replace("d", "d")
    normalized = unicodedata.normalize("NFD", lowered)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def _contains_any(value: str, needles: tuple[str, ...]) -> bool:
    """Return whether any phrase is present in ``value``."""
    return any(needle in value for needle in needles)


@dataclass(frozen=True)
class SubtitleCue:
    """A single timed subtitle line.

    Attributes:
        index: 1-based cue index.
        start: Start time in seconds.
        end: End time in seconds.
        text: The displayed text for this cue.
    """

    index: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        """Return the cue duration in seconds."""
        return round(self.end - self.start, 3)


_TAIL_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
)


def _is_video_visual_path(value: object) -> bool:
    """Return whether a visual path points to a playable video file."""
    text = str(value or '').strip()
    if not text:
        return False
    from pathlib import Path as _P
    return _P(text.split('?', 1)[0].split('#', 1)[0]).suffix.lower() in _TAIL_VIDEO_EXTENSIONS


def build_subtitles(
    text: str,
    total_duration: float,
    *,
    words_per_cue: int = WORDS_PER_CUE,
    max_chars_per_cue: int | None = None,
) -> list[SubtitleCue]:
    """Split narration text into naturally timed subtitle cues.

    Cue timing is proportional to each cue's estimated spoken weight, including
    small pause weights for comma/sentence endings, scaled to ``total_duration``
    so the subtitles end exactly when the voice does (Requirement 11.2).

    Args:
        text: The full narration text.
        total_duration: The voice track duration in seconds.
        words_per_cue: Maximum words per subtitle cue.
        max_chars_per_cue: Optional display budget used to keep each cue inside
            the configured subtitle line count.

    Returns:
        A list of :class:`SubtitleCue` objects covering ``[0, total_duration]``.

    Raises:
        RenderError: If ``total_duration`` is not positive.
    """
    if total_duration <= 0:
        raise RenderError("total_duration must be positive to time subtitles.")
    display_text = _polish_display_text(text)
    words = display_text.split()
    if not words:
        return []

    groups = _group_subtitle_words(
        display_text,
        words_per_cue,
        max_chars_per_cue=max_chars_per_cue,
    )
    groups = _rebalance_short_subtitle_groups(
        groups,
        total_duration,
        max_chars_per_cue=max_chars_per_cue,
    )
    weights = [_subtitle_group_duration_weight(group) for group in groups]
    total_weight = sum(weights) or float(len(words))
    cues: list[SubtitleCue] = []
    elapsed = 0.0
    for index, (group, weight) in enumerate(zip(groups, weights, strict=False), start=1):
        share = weight / total_weight
        duration = share * total_duration
        start = elapsed
        end = total_duration if index == len(groups) else round(elapsed + duration, 3)
        cues.append(SubtitleCue(index=index, start=round(start, 3), end=end, text=" ".join(group)))
        elapsed = end
    return cues


def _group_subtitle_words(
    text: str,
    words_per_cue: int,
    *,
    max_chars_per_cue: int | None = None,
) -> list[list[str]]:
    """Split narration into subtitle word groups, preferring sentence clauses."""
    max_words = max(1, int(words_per_cue or WORDS_PER_CUE))
    soft_max_words = max_words + max(4, max_words // 2)
    max_chars = _normalize_subtitle_char_budget(max_chars_per_cue)
    sentences = [part.strip() for part in _SENTENCE_BOUNDARY_RE.split(text) if part.strip()]
    if not sentences:
        words = text.split()
        if max_chars is None:
            return [words[i : i + max_words] for i in range(0, len(words), max_words)]
        groups = _split_subtitle_group_for_budget(words, max_words, max_chars)
        return _smooth_subtitle_group_boundaries(groups, max_words, max_chars)

    groups: list[list[str]] = []
    for sentence in sentences:
        clauses = _split_subtitle_clauses(sentence)
        sentence_has_terminal = sentence.rstrip().endswith(('.', '!', '?'))
        clause_limit = soft_max_words if sentence_has_terminal or len(clauses) > 1 else max_words
        current: list[str] = []
        for clause in clauses:
            clause_words = clause.split()
            if not clause_words:
                continue
            if len(clause_words) > clause_limit:
                if current:
                    groups.append(current)
                    current = []
                groups.extend(
                    clause_words[i : i + max_words]
                    for i in range(0, len(clause_words), max_words)
                )
                continue
            if current and len(current) + len(clause_words) > clause_limit:
                groups.append(current)
                current = []
            current.extend(clause_words)
        if current:
            groups.append(current)
    groups = _split_subtitle_groups_for_budget(groups, max_words, max_chars)
    return _smooth_subtitle_group_boundaries(groups, max_words, max_chars)

def _normalize_subtitle_char_budget(value: int | None) -> int | None:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None

def _split_subtitle_groups_for_budget(
    groups: list[list[str]], max_words: int, max_chars: int | None
) -> list[list[str]]:
    split_groups: list[list[str]] = []
    for group in groups:
        split_groups.extend(_split_subtitle_group_for_budget(group, max_words, max_chars))
    return split_groups

def _split_subtitle_group_for_budget(
    group: list[str], max_words: int, max_chars: int | None
) -> list[list[str]]:
    if not group:
        return []
    if max_chars is None:
        return [list(group)]
    if len(group) <= max_words and _subtitle_group_fits_char_budget(group, max_chars):
        return [list(group)]
    pieces: list[list[str]] = []
    index = 0
    while index < len(group):
        end = _natural_subtitle_split_end(group, index, max_words, max_chars)
        pieces.append(group[index:end])
        index = end
    return pieces

def _natural_subtitle_split_end(
    words: list[str], start: int, max_words: int, max_chars: int | None
) -> int:
    max_end = min(len(words), start + max(1, max_words))
    while (
        max_end > start + 1
        and not _subtitle_group_fits_char_budget(words[start:max_end], max_chars)
    ):
        max_end -= 1
    if max_end <= start:
        return min(start + 1, len(words))
    if max_end >= len(words):
        return len(words)

    pause_min_end = min(max_end, start + 3)
    for end in range(max_end, pause_min_end - 1, -1):
        if _subtitle_word_ends_on_pause(words[end - 1]):
            return end

    phrase_min_end = min(max_end, start + max(4, min(8, max_words // 2)))
    for end in range(max_end, phrase_min_end - 1, -1):
        if not _subtitle_word_is_weak_ending(words[end - 1]):
            return end
    return max_end

def _subtitle_group_fits_char_budget(
    group: list[str], max_chars: int | None
) -> bool:
    return max_chars is None or _subtitle_group_char_count(group) <= max_chars

def _subtitle_group_char_count(group: list[str]) -> int:
    return len(" ".join(group))

def _subtitle_word_ends_on_pause(word: str) -> bool:
    return word.rstrip().endswith((",", ";", ":", ".", "!", "?"))

def _subtitle_word_is_weak_ending(word: str) -> bool:
    clean = _fold_vietnamese(word).strip(".,;:!?()[]\"'")
    return not clean or clean in _SUBTITLE_WEAK_ENDINGS

def _subtitle_syllable_count(word: str) -> int:
    """Approximate spoken-syllable count for a token.

    Speaking time tracks syllables far better than whole-word count, so a
    cue's share of the voice track should be weighted by syllables. Each
    run of vowels counts as one syllable (works for Vietnamese where words
    are mono-syllabic and for multi-syllable loanwords/numbers). Tokens with
    no vowel (digits, punctuation) still count as at least one beat.
    """
    import re as _re
    folded = _fold_vietnamese(word).lower()
    groups = _re.findall(r'[aeiouy]+', folded)
    digit_runs = _re.findall(r'\d+', word)
    count = len(groups) + sum(len(run) for run in digit_runs)
    return max(1, count)


def _subtitle_group_duration_weight(group: list[str]) -> float:
    if not group:
        return 0.0
    # Weight by spoken syllables (not raw word count) so each cue's on-screen
    # time matches how long the voice actually takes to say it.
    weight = float(sum(_subtitle_syllable_count(word) for word in group))
    text = " ".join(group).rstrip()
    if text.endswith((".", "!", "?")):
        weight += _SUBTITLE_TERMINAL_PAUSE_WEIGHT
    elif text.endswith((",", ";", ":")):
        weight += _SUBTITLE_COMMA_PAUSE_WEIGHT
    return max(0.1, weight)


def _rebalance_short_subtitle_groups(
    groups: list[list[str]],
    total_duration: float,
    *,
    max_chars_per_cue: int | None = None,
) -> list[list[str]]:
    """Pull context into dangling sentence tails that would flash too quickly."""
    if len(groups) < 2:
        return groups

    balanced = [list(group) for group in groups]
    min_duration = min(
        _MIN_READABLE_SUBTITLE_SECONDS,
        total_duration / len(balanced),
    )
    max_chars = _normalize_subtitle_char_budget(max_chars_per_cue)

    def estimated_duration(index: int) -> float:
        weights = [_subtitle_group_duration_weight(group) for group in balanced]
        total_weight = sum(weights) or float(len(balanced))
        return weights[index] / total_weight * total_duration

    for index in range(len(balanced) - 1, 0, -1):
        previous = balanced[index - 1]
        current = balanced[index]
        if not previous or previous[-1].rstrip().endswith((".", "!", "?")):
            continue
        while estimated_duration(index) < min_duration and len(previous) > 1:
            candidate = [previous[-1], *current]
            if not _subtitle_group_fits_char_budget(candidate, max_chars):
                break
            current.insert(0, previous.pop())
            if estimated_duration(index - 1) < min_duration:
                previous.append(current.pop(0))
                break

    return balanced

def _smooth_subtitle_group_boundaries(
    groups: list[list[str]], max_words: int, max_chars: int | None = None
) -> list[list[str]]:
    """Avoid subtitle cue breaks that leave a dangling phrase fragment."""
    if len(groups) < 2:
        return groups
    soft_limit = max_words + max(6, max_words // 2)
    smoothed = [list(group) for group in groups]
    for index in range(len(smoothed) - 1):
        current = smoothed[index]
        following = smoothed[index + 1]
        while current and following and len(current) < soft_limit:
            if not _subtitle_group_fits_char_budget(current + [following[0]], max_chars):
                break
            if not _subtitle_group_needs_continuation(current, following):
                break
            current.append(following.pop(0))
    return [group for group in smoothed if group]

def _subtitle_group_needs_continuation(
    current: list[str], following: list[str]
) -> bool:
    if current[-1].rstrip().endswith((".", "!", "?")):
        return False
    last = _fold_vietnamese(current[-1]).strip(".,;:!?()[]\"'")
    first = _fold_vietnamese(following[0]).strip(".,;:!?()[]\"'")
    if not last or not first:
        return False
    if last in _SUBTITLE_WEAK_ENDINGS:
        return True
    digits = "".join(ch for ch in last if ch.isdigit())
    if digits and (len(digits) <= 2 or first in _SUBTITLE_UNIT_STARTS):
        return True
    if last in {"phan", "phan tram"}:
        return True
    return False
@dataclass(frozen=True)
class WordWindow:
    """A single word's on-screen time window within a subtitle cue.

    Used by the karaoke caption layer to highlight each word as the narration
    reaches it. ``word_index`` is 0-based within the parent cue.

    Attributes:
        cue_index: 1-based index of the parent :class:`SubtitleCue`.
        word_index: 0-based position of the word within the cue.
        start: Start time in seconds.
        end: End time in seconds.
        text: The word text.
    """

    cue_index: int
    word_index: int
    start: float
    end: float
    text: str


def build_word_windows(cues: list[SubtitleCue]) -> list[WordWindow]:
    """Split each subtitle cue into per-word time windows for karaoke highlight.

    Each cue's duration is distributed evenly across its words so the highlight
    advances roughly in time with the narration. This is pure and deterministic
    so the karaoke layer can be unit-tested without rendering.

    Args:
        cues: The timed subtitle cues.

    Returns:
        A flat list of :class:`WordWindow` objects in reading order.
    """
    windows: list[WordWindow] = []
    for cue in cues:
        words = cue.text.split()
        if not words:
            continue
        span = max(cue.end - cue.start, 0.0)
        step = span / len(words) if words else 0.0
        for position, word in enumerate(words):
            start = round(cue.start + step * position, 3)
            end = (
                cue.end
                if position == len(words) - 1
                else round(cue.start + step * (position + 1), 3)
            )
            windows.append(
                WordWindow(
                    cue_index=cue.index,
                    word_index=position,
                    start=start,
                    end=end,
                    text=word,
                )
            )
    return windows


def resolve_opening_overlay_end(
    headline: str,
    subtitles: list[SubtitleCue],
    total_duration: float,
    *,
    min_seconds: float = OPENING_OVERLAY_MIN_SECONDS,
    max_seconds: float = OPENING_OVERLAY_MAX_SECONDS,
    pause_seconds: float = HEADLINE_BODY_PAUSE_SECONDS,
) -> float:
    """Return when opening title graphics should leave the screen.

    The preferred end covers the spoken headline and keeps a short reference
    style dwell before the body captions begin. If the narration does not start
    with the headline, fall back to the capped intro window.
    """
    duration = max(0.0, float(total_duration or 0.0))
    max_window = max(0.0, float(max_seconds or 0.0))
    min_window = min(max(0.0, float(min_seconds or 0.0)), max_window)
    fallback = round(min(max_window, duration), 3)
    title_end = _spoken_headline_end(headline, subtitles)
    if title_end is None:
        return fallback
    pause = max(0.0, float(pause_seconds or 0.0))
    desired = float(title_end) + pause
    return round(min(duration, max_window, max(min_window, desired)), 3)

def _spoken_headline_end(
    headline: str, subtitles: list[SubtitleCue]
) -> float | None:
    """Return the time the leading spoken headline ends, if it matches."""
    title_tokens = _speech_tokens(headline)
    if not title_tokens or not subtitles:
        return None

    spoken_tokens: list[tuple[str, float]] = []
    for window in build_word_windows(subtitles):
        for token in _speech_tokens(window.text):
            spoken_tokens.append((token, window.end))
    if len(spoken_tokens) < len(title_tokens):
        return None

    prefix = [token for token, _end in spoken_tokens[: len(title_tokens)]]
    if prefix != title_tokens:
        return None

    return round(spoken_tokens[len(title_tokens) - 1][1], 3)


def _speech_tokens(value: str) -> list[str]:
    """Tokenize Vietnamese/English speech text for timing comparisons."""
    return _WORD_TOKEN_RE.findall(_fold_vietnamese(value or ""))


def _narration_after_spoken_headline(narration: str, headline: str) -> str | None:
    """Return narration text after a leading spoken headline, if matched."""
    title_tokens = _speech_tokens(headline)
    if not title_tokens:
        return None
    text = str(narration or "")
    matches = list(_WORD_TOKEN_RE.finditer(text))
    if len(matches) < len(title_tokens):
        return None

    prefix_tokens: list[str] = []
    for match in matches[: len(title_tokens)]:
        token = _speech_tokens(match.group(0))
        if not token:
            return None
        prefix_tokens.append(token[0])
    if prefix_tokens != title_tokens:
        return None

    cut_at = matches[len(title_tokens) - 1].end()
    return text[cut_at:].lstrip(" \t\r\n.,:;!?-\"'()[]")

def _shift_subtitles(cues: list[SubtitleCue], offset: float) -> list[SubtitleCue]:
    """Move subtitle cues forward while preserving their relative timing."""
    shift = max(0.0, float(offset or 0.0))
    return [
        SubtitleCue(
            index=index,
            start=round(cue.start + shift, 3),
            end=round(cue.end + shift, 3),
            text=cue.text,
        )
        for index, cue in enumerate(cues, start=1)
    ]


def _lead_subtitles(cues: list[SubtitleCue], lead_seconds: object) -> list[SubtitleCue]:
    """Move estimated cue boundaries slightly earlier for burned-in captions."""
    if not cues:
        return []
    lead = _clamp_float(
        lead_seconds,
        DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
        0.0,
        MAX_SUBTITLE_SYNC_LEAD_SECONDS,
    )
    if lead <= 0.0:
        return list(cues)

    shifted: list[SubtitleCue] = []
    for index, cue in enumerate(cues, start=1):
        start = round(max(0.0, cue.start - lead), 3)
        if index == len(cues):
            end = cue.end
        else:
            end = round(max(start, cue.end - lead), 3)
        shifted.append(
            SubtitleCue(
                index=index,
                start=start,
                end=end,
                text=cue.text,
            )
        )
    return shifted


@dataclass(frozen=True)
class VisualSegment:
    """A single background visual shown for a slice of the timeline.

    Attributes:
        visual: The visual file path/URL to display.
        start: Segment start time in seconds.
        end: Segment end time in seconds.
    """

    visual: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        """Return the segment duration in seconds."""
        return round(self.end - self.start, 3)


# Default minimum on-screen time per background before a jump-cut (seconds).
# Cuts on the narration rhythm, but only after a longer spoken stretch so a
# 60s video does not flicker â€” a scene holds for at least this long.
DEFAULT_MIN_SEGMENT_SECONDS = 5.0


@dataclass(frozen=True)
class NumberPopup:
    """A large number/figure callout timed to when the narration says it.

    Used to flash a bold figure on screen (e.g. ``30 NÄ‚M``, ``426HA``,
    ``2026``, ``100%``) the moment it is spoken, the way short-form news
    channels emphasize key numbers for retention.

    Attributes:
        text: The figure text to show (already trimmed/upper-cased by builder).
        start: Start time in seconds.
        end: End time in seconds.
    """

    text: str
    start: float
    end: float


# A salient figure: digits optionally followed by a unit/word. Matches
# "2026", "100%", "426ha", "30 nÄƒm", "1.000", "9 tá»·".
_FIGURE_RE = re.compile(
    r"\d[\d.,]*\sáº½(?:%|ha|km2?|m2?|tá»·|tá»‰|triá»‡u|nghÃ¬n|nÄƒm)?",
    re.IGNORECASE | re.UNICODE,
)
# Minimum on-screen time for a popup so it stays readable.
_POPUP_MIN_SECONDS = 1.2


def build_number_popups(cues: list[SubtitleCue], *, max_popups: int = 6) -> list[NumberPopup]:
    """Extract bold number callouts timed to the cue that speaks them.

    Scans subtitle cues for salient figures (years, percentages, areas,
    money/quantity words) and produces at most ``max_popups``
    :class:`NumberPopup` entries, each timed to its parent cue so the figure
    flashes as it is spoken. Pure and deterministic for unit testing.

    Args:
        cues: The timed subtitle cues.
        max_popups: Maximum number of popups to emit (avoids visual clutter).

    Returns:
        An ordered list of :class:`NumberPopup`.
    """
    popups: list[NumberPopup] = []
    seen: set[str] = set()
    for cue in cues:
        for match in _FIGURE_RE.finditer(cue.text):
            figure = match.group(0).strip()
            digits = "".join(ch for ch in figure if ch.isdigit())
            has_unit = figure[-1].isalpha() or "%" in figure
            # Need at least one digit; skip a lone small digit with no unit
            # (e.g. "5 bÆ°á»›c" -> the "5" alone is not worth a giant popup).
            if not digits or (len(digits) == 1 and not has_unit):
                continue
            key = figure.lower()
            if key in seen:
                continue
            seen.add(key)
            end = max(cue.end, cue.start + _POPUP_MIN_SECONDS)
            popups.append(NumberPopup(text=figure.upper(), start=cue.start, end=end))
            if len(popups) >= max_popups:
                break
        if len(popups) >= max_popups:
            break
    return popups

def build_visual_segments(
    visuals: list[str],
    cues: list[SubtitleCue],
    total_duration: float,
    *,
    min_segment_seconds: float = DEFAULT_MIN_SEGMENT_SECONDS,
    max_segment_seconds: float | None = None,
    use_all_visuals_before_repeat: bool = False,
) -> list[VisualSegment]:
    """Assign visuals to timeline slices, cutting on the narration rhythm.

    Cut points are taken from subtitle-cue boundaries, but adjacent cues are
    grouped so each background holds for at least ``min_segment_seconds`` before
    the next jump-cut. This gives a calmer, "speak a while, then change scene"
    pacing instead of flickering once per line - important for 30-60s videos.
    With a single visual the result is one full-length segment; with no
    subtitles the visuals split the duration evenly.

    Args:
        visuals: Ordered visual paths/URLs (already filtered to usable ones by
            the caller; this function does not touch the filesystem).
        cues: The timed subtitle cues providing natural cut points.
        total_duration: The full video duration in seconds.
        min_segment_seconds: Minimum time a background stays on screen before a
            cut. Larger values mean fewer, longer scenes.

    Returns:
        An ordered, gap-free list of :class:`VisualSegment` covering
        ``[0, total_duration]``. Empty when ``visuals`` is empty.
    """
    if not visuals or total_duration <= 0:
        return []
    if len(visuals) == 1:
        return [VisualSegment(visual=visuals[0], start=0.0, end=round(total_duration, 3))]

    min_seg = max(0.5, min_segment_seconds)

    if use_all_visuals_before_repeat and max_segment_seconds and max_segment_seconds > 0:
        import math as _math

        count = max(len(visuals), int(_math.ceil(total_duration / max_segment_seconds)))
        points = [round(total_duration * index / count, 3) for index in range(count + 1)]
    elif cues:
        # Walk cue boundaries and only cut once the current scene has held for
        # at least ``min_seg`` seconds, so a scene spans several spoken lines.
        points: list[float] = [0.0]
        last_cut = 0.0
        for cue in cues:
            if cue.end >= total_duration:
                break
            if round(cue.end - last_cut, 3) >= min_seg:
                points.append(round(cue.end, 3))
                last_cut = cue.end
        points.append(round(total_duration, 3))
        # Drop a too-short trailing scene by merging it into the previous one.
        if len(points) >= 3 and (points[-1] - points[-2]) < min_seg:
            points.pop(-2)
    else:
        # No cues: split evenly, but cap the number of scenes by min length.
        max_scenes = max(1, int(total_duration // min_seg))
        count = min(len(visuals), max_scenes)
        points = [round(total_duration * i / count, 3) for i in range(count + 1)]

    # Tran do dai canh: neu phu de thua (cue dai/it), mot canh co the giu qua lau.
    # Chia deu cac doan > max thanh nhieu phan <= max de canh nam trong [min, max].
    if max_segment_seconds and max_segment_seconds > 0 and len(points) >= 2:
        import math as _math
        # Khi chia doan dai, KHONG tao phan ngan hon min_seg. Neu chia deu khien
        # moi phan < min (vd doan 7.1s chia 2 = 3.55s), giam so phan di -> tha giu
        # canh hoi dai hon max con hon cat vun duoi min (uu tien khong gap gap).
        floor_seg = max(0.5, float(min_segment_seconds or 0.0))
        capped: list[float] = [points[0]]
        for idx in range(len(points) - 1):
            a, b = points[idx], points[idx + 1]
            span = b - a
            if span > max_segment_seconds + 0.01:
                parts = int(_math.ceil(span / max_segment_seconds))
                # Giam parts cho den khi moi phan >= floor_seg (hoac con 1 phan).
                while parts > 1 and span / parts < floor_seg:
                    parts -= 1
                for k in range(1, parts):
                    capped.append(round(a + span * k / parts, 3))
            capped.append(round(b, 3))
        points = capped

    if use_all_visuals_before_repeat and len(points) - 1 < len(visuals):
        count = len(visuals)
        points = [round(total_duration * index / count, 3) for index in range(count + 1)]

    segments: list[VisualSegment] = []
    for index in range(len(points) - 1):
        start = points[index]
        end = points[index + 1]
        if end <= start:
            continue
        visual = visuals[index % len(visuals)]
        segments.append(VisualSegment(visual=visual, start=start, end=end))
    return segments


@dataclass
class RenderSpec:
    """Inputs describing one video to render.

    Attributes:
        video_id: The target video row id.
        template: The template to compose with.
        visuals: Ordered list of visual file paths (images/clips).
        voice_path: Path to the narration audio track.
        narration: The narration text (for subtitle generation).
        voice_duration: Duration of the voice track in seconds.
        watermark_path: Optional watermark/logo image path.
        source_name: Source outlet name for the lower-third.
    background_music_path: Optional background music track.
        output_dir: Optional per-video output directory overriding the service
            default. Used for topic-specific batch renders.
    """

    video_id: int
    template: RenderTemplate
    visuals: list[str]
    voice_path: str
    narration: str
    voice_duration: float
    subtitle_narration: str = ""
    watermark_path: str | None = None
    intro_path: str | None = None
    intro_duration: float | None = None
    outro_path: str | None = None
    outro_duration: float | None = None
    source_name: str = ""
    background_music_path: str | None = None
    audio_ducking: bool = True
    music_volume_db: int = -24
    voice_volume_db: int = -3
    sfx_volume_db: int = -40
    hook_sfx: list[str] = field(default_factory=_default_hook_sfx)
    transition_sfx: list[str] = field(default_factory=_default_transition_sfx)
    climax_sfx: list[str] = field(default_factory=_default_climax_sfx)
    output_dir: str | None = None
    style_preset: RenderStylePreset = RenderStylePreset.NEWSFLOW_VIRAL_NEWS
    # Short-form news overlay options (all free, drawn with Pillow). Defaults
    # target the social-news preset used by the desktop pipeline.
    karaoke_captions: bool = False
    subtitle_style: str = "classic"
    subtitle_position: str = "lower_safe"
    subtitle_font_size: int = BODY_SUBTITLE_FONT_SIZE
    subtitle_max_lines: int = BODY_SUBTITLE_MAX_LINES
    subtitle_box: bool = False
    subtitle_stroke: bool = True
    subtitle_stroke_width: int = BODY_SUBTITLE_STROKE_WIDTH
    subtitle_shadow: bool = True
    subtitle_highlight_color: str = "#ffd60a"
    subtitle_color: str = "#FFFFFF"
    font_family: str = ""
    transition: str = "fade"
    subtitle_highlight_current_word: bool = False
    subtitles_enabled: bool = True
    subtitle_sync_lead_seconds: float = DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS
    subtitle_cues: list[SubtitleCue] = field(default_factory=list)
    news_banner: bool = True
    banner_style: str = "compact"
    banner_color: str = "#e91e63"
    banner_max_chars: int = 54
    banner_font_size: int = 34
    source_bar_enabled: bool = True
    source_bar_position: str = "top_left"
    source_bar_opacity: float = 0.0
    source_bar_font_size: int = 12
    progress_bar: bool = True
    number_popups: bool = True
    branded_overlay_enabled: bool = True
    branded_overlay_style: str = "brand_bug"
    branded_overlay_label: str = NEWSFLOW_BRAND_LABEL
    branded_overlay_color: str = NEWSFLOW_BRAND_COLOR
    branded_overlay_date_badge: bool = True
    branded_overlay_map_background: bool = False
    image_fit_mode: str = "cover_crop"
    blur_background: bool = False
    image_motion_enabled: bool = False
    image_motion_style: str = "zoom_slide"
    zoom_intensity: str = "strong"
    scene_cut_seconds: float = 4.0
    use_all_visuals_before_repeat: bool = False
    render_quality: str = "balanced"
    render_crf: int = 26
    render_bitrate: str = "4M"
    ffmpeg_preset: str = "ultrafast"
    fps: int = 30
    headline: str = ""
    spoken_headline: str = ""
    headline_card: bool = False
    headline_body_pause_seconds: float = HEADLINE_BODY_PAUSE_SECONDS
    body_start_seconds: float | None = None
    style_profile: RenderStyleProfile | None = None


@dataclass
class RenderResult:
    """Outcome of a render.

    Attributes:
        video_id: The rendered video's id.
        output_path: Path to the produced media file.
        thumbnail_path: Path to the grabbed thumbnail frame.
        resolution: The output resolution label.
        duration_sec: Output duration in seconds.
        status: Final render status.
    """

    video_id: int
    output_path: Path
    thumbnail_path: Path
    resolution: str
    duration_sec: float
    status: RenderStatus = RenderStatus.DONE


@dataclass
class CompositionPlan:
    """A resolved, backend-agnostic plan for one render.

    Attributes:
        template: The template used.
        resolution: Output ``WxH`` label.
        layers: Ordered layer names composited bottom-to-top.
        subtitles: Timed subtitle cues.
        ken_burns: Whether Ken Burns motion applies to still images.
        watermark: Whether a watermark layer is present.
        lower_third: The lower-third text (source + datetime), if any.
    """

    template: RenderTemplate
    resolution: str
    layers: list[str]
    subtitles: list[SubtitleCue]
    ken_burns: bool
    watermark: bool
    lower_third: str
    watermark_path: str | None = None
    intro_path: str | None = None
    intro_duration: float | None = None
    outro_path: str | None = None
    outro_duration: float | None = None
    audio_tracks: list[str] = field(default_factory=list)
    audio_start_seconds: float = 0.0
    audio_ducking: bool = True
    music_volume_db: int = -24
    voice_volume_db: int = -3
    sfx_volume_db: int = -40
    hook_sfx: list[str] = field(default_factory=_default_hook_sfx)
    transition_sfx: list[str] = field(default_factory=_default_transition_sfx)
    climax_sfx: list[str] = field(default_factory=_default_climax_sfx)
    style_preset: RenderStylePreset = RenderStylePreset.NEWSFLOW_VIRAL_NEWS
    # Short-news overlays (free, Pillow-drawn).
    karaoke_captions: bool = False
    subtitle_style: str = "classic"
    subtitle_position: str = "lower_safe"
    subtitle_font_size: int = BODY_SUBTITLE_FONT_SIZE
    subtitle_max_lines: int = BODY_SUBTITLE_MAX_LINES
    subtitle_box: bool = False
    subtitle_stroke: bool = True
    subtitle_stroke_width: int = BODY_SUBTITLE_STROKE_WIDTH
    subtitle_shadow: bool = True
    subtitle_highlight_color: str = "#ffd60a"
    subtitle_color: str = "#FFFFFF"
    font_family: str = ""
    transition: str = "fade"
    subtitle_highlight_current_word: bool = False
    subtitles_enabled: bool = True
    news_banner: bool = True
    banner_style: str = "compact"
    banner_color: str = "#e91e63"
    banner_max_chars: int = 54
    banner_font_size: int = 34
    source_bar_enabled: bool = True
    source_bar_position: str = "top_left"
    source_bar_opacity: float = 0.0
    source_bar_font_size: int = 12
    progress_bar: bool = True
    branded_overlay_enabled: bool = True
    branded_overlay_style: str = "brand_bug"
    branded_overlay_label: str = NEWSFLOW_BRAND_LABEL
    branded_overlay_color: str = NEWSFLOW_BRAND_COLOR
    branded_overlay_date_badge: bool = True
    branded_overlay_map_background: bool = False
    headline: str = ""
    spoken_headline: str = ""
    headline_card: bool = False
    opening_overlay_end: float = OPENING_OVERLAY_MAX_SECONDS
    headline_body_pause_seconds: float = HEADLINE_BODY_PAUSE_SECONDS
    style_profile: RenderStyleProfile = field(default_factory=_default_style_profile)
    word_windows: list[WordWindow] = field(default_factory=list)
    number_popups: list[NumberPopup] = field(default_factory=list)
    image_fit_mode: str = "cover_crop"
    blur_background: bool = False
    image_motion_enabled: bool = False
    image_motion_style: str = "zoom_slide"
    zoom_intensity: str = "strong"
    scene_cut_seconds: float = 4.0
    use_all_visuals_before_repeat: bool = False
    render_quality: str = "balanced"
    render_crf: int = 26
    render_bitrate: str = "4M"
    ffmpeg_preset: str = "ultrafast"
    fps: int = 30
    # Ordered visual paths/URLs for jump-cut backgrounds (cut on the narration
    # rhythm). The backend uses local paths; URLs are skipped at encode time.
    visuals: list[str] = field(default_factory=list)
    # Full-length source video clips appended (played in full) AFTER the
    # narrated body, instead of being cut into a mid-timeline segment.
    tail_videos: list[str] = field(default_factory=list)


# Template layer stacks (bottom to top), differing per template (Req 11.1/11.2).
_TEMPLATE_LAYERS: dict[RenderTemplate, list[str]] = {
    RenderTemplate.BREAKING_NEWS: [
        "background",
        "red_banner",
        "subtitles",
        "lower_third",
        "watermark",
    ],
    RenderTemplate.TIKTOK_NEWS: ["background", "subtitles", "progress_bar", "watermark"],
    RenderTemplate.MODERN_NEWS: ["background", "gradient", "subtitles", "lower_third", "watermark"],
    RenderTemplate.FAST_NEWS: ["background", "subtitles", "watermark"],
}


def _normalize_subtitle_style(value: str) -> str:
    """Normalize a subtitle style string to the backend keys."""
    normalized = _normalize_choice_key(value or "classic")
    if normalized in {"word_by_word", "wordbyword", "tung_tu", "tungtu"}:
        return "word_by_word"
    if normalized == "karaoke":
        return "karaoke"
    return "classic"


def _normalize_choice_key(value: object) -> str:
    """Fold display labels into a stable ASCII key for option matching."""
    text = _fold_vietnamese(str(value or "").strip())
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")

def _bool_option(value: object, default: bool = False) -> bool:
    """Coerce persisted/UI boolean-ish settings without treating 'false' as true."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", "hidden", "none"}
    return bool(value)


def _normalize_key(value: object) -> str:
    """Normalize a display label into a lower snake-ish key."""
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _normalize_subtitle_position(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"top", "center"}:
        return normalized
    return "lower_safe"


def _normalize_banner_style(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"full_width", "none"}:
        return normalized
    return "compact"


def _normalize_source_position(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"top", "top_left", "hidden"}:
        return normalized
    return "bottom"


def _normalize_branded_overlay_style(value: object) -> str:
    """Normalize the branded news package style key."""
    normalized = _normalize_key(value)
    if normalized in {"brand_bug", "bug", "logo_bug"}:
        return "brand_bug"
    if normalized in {"compact_brand_strip", "compact"}:
        return "compact_brand_strip"
    return "news_graphic_package"


def _normalize_fit_mode(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"cover", "cover_crop", "crop"}:
        return "cover_crop"
    return "fit_blur"


def _normalize_zoom_intensity(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"strong", "off"}:
        return normalized
    return "gentle"

def _normalize_image_motion_style(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"none", "off", "static", "no_motion"}:
        return "none"
    if normalized in {"zoom", "zoom_only", "ken_burns", "kenburns"}:
        return "zoom"
    if normalized in {"slide", "pan", "slide_alternate", "alternate"}:
        return "slide"
    if normalized in {"slide_left", "pan_left", "left"}:
        return "slide_left"
    if normalized in {"slide_right", "pan_right", "right"}:
        return "slide_right"
    if normalized in {"slide_up", "pan_up", "up"}:
        return "slide_up"
    if normalized in {"slide_down", "pan_down", "down"}:
        return "slide_down"
    return "zoom_slide"


def _normalize_quality(value: object) -> str:
    normalized = _normalize_key(value)
    if normalized in {"draft", "balanced"}:
        return normalized
    return "high"


def _clamp_int(value: object, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _clamp_float(value: object, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _clamp_body_start_seconds(value: object, total_duration: float) -> float | None:
    """Return a valid body-start timestamp inside the audio timeline."""
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    duration = max(0.0, float(total_duration or 0.0))
    if parsed <= 0.0 or duration <= 0.0:
        return None
    return round(min(parsed, duration), 3)


def _sync_safe_body_start_seconds(
    body_start_seconds: float | None,
    spoken_headline_end: float | None,
    total_duration: float,
) -> float | None:
    """Prefer exact body starts, but reject estimates that would desync captions."""
    if body_start_seconds is None:
        return None
    if spoken_headline_end is None:
        return body_start_seconds
    duration = max(0.0, float(total_duration or 0.0))
    if duration <= 0.0:
        return None
    # VoiceService-generated starts are normally headline duration plus a short
    # real pause. Auto Publish hook estimates can be too early/late when TTS
    # speed changes, so fall back to the subtitle-derived headline end when the
    # gap is too large to plausibly be an intentional pause.
    allowed_gap = max(0.65, min(1.5, duration * 0.08))
    if body_start_seconds < spoken_headline_end - 0.2:
        logger.info(
            "Subtitle sync: ignoring early body_start_seconds %.2f; headline ends %.2f",
            body_start_seconds,
            spoken_headline_end,
        )
        return spoken_headline_end
    if body_start_seconds > spoken_headline_end + allowed_gap:
        logger.info(
            "Subtitle sync: ignoring late body_start_seconds %.2f; headline ends %.2f",
            body_start_seconds,
            spoken_headline_end,
        )
        return spoken_headline_end
    return body_start_seconds


def _subtitle_render_char_budget(
    resolution: str,
    font_size: int,
    max_lines: int,
) -> int:
    """Estimate how many subtitle characters fit in the configured line count."""
    width = _resolution_width(resolution)
    subtitle_width = int(width * _SUBTITLE_LAYOUT_WIDTH_RATIO)
    usable_width = max(1, subtitle_width - _SUBTITLE_LAYOUT_HORIZONTAL_PADDING)
    average_char_width = max(8.0, float(font_size) * _SUBTITLE_AVERAGE_CHAR_WIDTH_RATIO)
    chars_per_line = max(12, int(usable_width / average_char_width))
    lines = max(1, int(max_lines or BODY_SUBTITLE_MAX_LINES))
    return max(24, int(chars_per_line * lines * _SUBTITLE_LAYOUT_SAFETY_RATIO))

def _resolution_width(resolution: str) -> int:
    try:
        width = int(str(resolution or RESOLUTION_FINAL).lower().split("x", 1)[0])
    except (TypeError, ValueError):
        return 1080
    return width if width > 0 else 1080

def _normalize_hex_color(value: object, default: str) -> str:
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            int(text[1:], 16)
        except ValueError:
            return default
        return text.lower()
    return default


def _coerce_style_preset(value: object) -> RenderStylePreset:
    normalized = _normalize_key(value)
    for preset in RenderStylePreset:
        if normalized == preset.value:
            return preset
    if normalized in {"viral", "tiktok", "newsflow"}:
        return RenderStylePreset.NEWSFLOW_VIRAL_NEWS
    if normalized in {"sample", "sample_news_style", "sample_style", "local_sample"}:
        return RenderStylePreset.NEWSFLOW_VIRAL_NEWS
    if normalized in {"clean", "editorial"}:
        return RenderStylePreset.CLEAN_EDITORIAL
    if normalized in {"legacy", "classic"}:
        return RenderStylePreset.CLASSIC
    return RenderStylePreset.NEWSFLOW_VIRAL_NEWS


def apply_render_style_preset(spec: RenderSpec, preset: RenderStylePreset | str) -> RenderSpec:
    """Apply a high-level render style bundle to a mutable spec."""
    resolved = _coerce_style_preset(preset)
    spec.style_preset = resolved
    if resolved == RenderStylePreset.CLASSIC:
        spec.branded_overlay_label = NEWSFLOW_BRAND_LABEL
        spec.branded_overlay_color = NEWSFLOW_BRAND_COLOR
        return spec
    if resolved == RenderStylePreset.CLEAN_EDITORIAL:
        spec.subtitles_enabled = True
        spec.subtitle_style = "classic"
        spec.karaoke_captions = False
        spec.news_banner = False
        spec.headline_card = True
        spec.progress_bar = True
        spec.number_popups = False
        spec.branded_overlay_enabled = False
        spec.branded_overlay_label = NEWSFLOW_BRAND_LABEL
        spec.branded_overlay_color = NEWSFLOW_BRAND_COLOR
        spec.image_fit_mode = "fit_blur"
        spec.blur_background = True
        spec.image_motion_enabled = True
        spec.image_motion_style = "zoom"
        spec.zoom_intensity = "gentle"
        spec.scene_cut_seconds = 4.5
        return spec

    spec.subtitles_enabled = True
    sample_profile = RenderStyleProfile(
        name="sample_news",
        banner_label=SAMPLE_NEWS_BRAND_LABEL,
        accent_color=SAMPLE_NEWS_ACCENT_COLOR,
        headline_card=True,
        number_popup_limit=5,
    )
    if spec.style_profile is None or spec.style_profile.name in {"default", "sample_news", "data"}:
        spec.style_profile = sample_profile
    spec.subtitle_style = "classic"
    spec.subtitle_position = "lower_safe"
    spec.subtitle_font_size = BODY_SUBTITLE_FONT_SIZE
    spec.subtitle_max_lines = BODY_SUBTITLE_MAX_LINES
    spec.subtitle_box = False
    spec.subtitle_stroke = True
    spec.subtitle_stroke_width = BODY_SUBTITLE_STROKE_WIDTH
    spec.subtitle_shadow = True
    spec.subtitle_highlight_color = "#ffd60a"
    spec.subtitle_highlight_current_word = False
    spec.karaoke_captions = False
    spec.news_banner = False
    spec.banner_style = "compact"
    spec.banner_max_chars = 54
    spec.banner_font_size = 30
    spec.headline_card = True
    spec.source_bar_enabled = True
    spec.source_bar_position = "top_left"
    spec.source_bar_opacity = 0.0
    spec.source_bar_font_size = 12
    spec.progress_bar = False
    spec.number_popups = False
    spec.branded_overlay_enabled = True
    spec.branded_overlay_style = "brand_bug"
    spec.branded_overlay_label = SAMPLE_NEWS_BRAND_LABEL
    spec.branded_overlay_color = SAMPLE_NEWS_BRAND_COLOR
    spec.branded_overlay_date_badge = False
    spec.branded_overlay_map_background = False
    spec.image_fit_mode = "fit_blur"
    spec.blur_background = True
    spec.image_motion_enabled = True
    spec.image_motion_style = "slide"
    spec.zoom_intensity = "gentle"
    spec.scene_cut_seconds = 3.2
    spec.render_quality = "balanced"
    spec.render_crf = 26
    spec.render_bitrate = "4M"
    spec.ffmpeg_preset = "ultrafast"
    spec.fps = 30
    spec.audio_ducking = True
    spec.music_volume_db = -24
    spec.voice_volume_db = -3
    spec.sfx_volume_db = -40
    spec.hook_sfx = _default_hook_sfx()
    spec.transition_sfx = _default_transition_sfx()
    spec.climax_sfx = _default_climax_sfx()
    return spec


def _validated_subtitle_cues(cues: list[SubtitleCue], voice_duration: float) -> list[SubtitleCue] | None:
    """Return normalized real subtitle cues or None when they are invalid."""
    if not cues:
        return None
    try:
        duration = float(voice_duration or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        logger.warning("Ignoring real subtitle cues: voice duration is not positive")
        return None

    normalized: list[SubtitleCue] = []
    previous_start = -1.0
    previous_end = 0.0
    for index, cue in enumerate(cues, start=1):
        text = _polish_display_text(getattr(cue, "text", ""))
        start = float(getattr(cue, "start", 0.0))
        end = float(getattr(cue, "end", 0.0))
        if not text or start < 0 or end <= start:
            logger.warning("Ignoring real subtitle cues: cue %s has invalid timing", index)
            return None
        if start < previous_start or start < previous_end - 0.001:
            logger.warning("Ignoring real subtitle cues: cue %s is non-monotonic", index)
            return None
        if start >= duration:
            logger.warning("Ignoring real subtitle cues: cue %s starts after voice duration", index)
            return None
        normalized.append(
            SubtitleCue(
                index=index,
                start=round(start, 3),
                end=round(min(end, duration), 3),
                text=text,
            )
        )
        previous_start = start
        previous_end = end
    if not normalized:
        return None
    if normalized[-1].start >= duration:
        logger.warning("Ignoring real subtitle cues: no cue overlaps voice duration")
        return None
    coverage_tolerance = max(0.35, min(1.25, duration * 0.04))
    if normalized[0].start > coverage_tolerance:
        logger.warning(
            "Ignoring real subtitle cues: first cue starts %.2fs after voice start",
            normalized[0].start,
        )
        return None
    if normalized[-1].end < duration - coverage_tolerance:
        logger.warning(
            "Ignoring real subtitle cues: last cue ends %.2fs before voice end %.2fs",
            normalized[-1].end,
            duration,
        )
        return None
    return normalized
def build_composition_plan(spec: RenderSpec, *, resolution: str) -> CompositionPlan:
    """Build a backend-agnostic composition plan for a render spec.

    Args:
        spec: The render inputs.
        resolution: Output ``WxH`` label.

    Returns:
        A resolved :class:`CompositionPlan`.

    Raises:
        RenderError: If the spec has no visuals.
    """
    if not spec.visuals:
        raise RenderError("Cannot render a video with no visuals.")
    # Separate full-length source video clips from still/photo visuals.
    # Source videos must play to the end AFTER the narrated body (appended),
    # not be sliced into a short mid-timeline segment.
    body_visuals = [v for v in spec.visuals if not _is_video_visual_path(v)]
    tail_videos = [v for v in spec.visuals if _is_video_visual_path(v)]
    if not body_visuals and tail_videos:
        # No stills at all: keep the first clip as the body background so the
        # narrated portion still has a picture, append the rest in full.
        body_visuals = [tail_videos[0]]
        tail_videos = tail_videos[1:]
    layers = list(_TEMPLATE_LAYERS[spec.template])
    banner_style = _normalize_banner_style(spec.banner_style)
    news_banner = bool(_bool_option(spec.news_banner, True) and banner_style != "none")
    if "red_banner" in layers and not news_banner:
        layers.remove("red_banner")
    if "progress_bar" in layers and not spec.progress_bar:
        layers.remove("progress_bar")
    style_profile = spec.style_profile or derive_render_style_profile(
        title=spec.headline,
        category="",
        narration=spec.narration,
        visual_count=len(spec.visuals),
    )
    headline = normalize_headline(spec.headline)
    spoken_headline = str(getattr(spec, "spoken_headline", "") or "").strip()
    if not spoken_headline:
        spoken_headline = headline
    branded_overlay_enabled = _bool_option(spec.branded_overlay_enabled, True)
    branded_overlay_style = _normalize_branded_overlay_style(spec.branded_overlay_style)
    headline_card = bool(
        _bool_option(spec.headline_card, False)
        and headline
        and not (branded_overlay_enabled and branded_overlay_style != "brand_bug")
    )
    if spec.watermark_path is None and "watermark" in layers:
        layers.remove("watermark")
    opening_title_graphic = bool(
        headline
        and (
            headline_card
            or (branded_overlay_enabled and branded_overlay_style != "brand_bug")
        )
    )
    subtitle_font_size = _clamp_int(spec.subtitle_font_size, 42, 8, 200)
    subtitle_max_lines = _clamp_int(spec.subtitle_max_lines, 2, 1, 4)
    subtitle_char_budget = _subtitle_render_char_budget(
        resolution,
        subtitle_font_size,
        subtitle_max_lines,
    )
    subtitle_narration = str(spec.subtitle_narration or spec.narration or "")
    full_subtitles = _validated_subtitle_cues(spec.subtitle_cues, spec.voice_duration)
    if full_subtitles is None:
        full_subtitles = build_subtitles(
            subtitle_narration,
            spec.voice_duration,
            max_chars_per_cue=subtitle_char_budget,
        )
    spoken_headline_end = _spoken_headline_end(spoken_headline, full_subtitles)
    body_start_seconds = _clamp_body_start_seconds(
        spec.body_start_seconds,
        spec.voice_duration,
    )
    body_start_seconds = _sync_safe_body_start_seconds(
        body_start_seconds,
        spoken_headline_end,
        spec.voice_duration,
    )
    if opening_title_graphic and body_start_seconds is not None:
        opening_overlay_end = body_start_seconds
    else:
        opening_overlay_end = resolve_opening_overlay_end(
            headline,
            full_subtitles,
            spec.voice_duration,
            pause_seconds=spec.headline_body_pause_seconds,
        )
    subtitles = full_subtitles
    subtitle_sync_lead_seconds = _clamp_float(
        spec.subtitle_sync_lead_seconds,
        DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
        0.0,
        MAX_SUBTITLE_SYNC_LEAD_SECONDS,
    )
    subtitles = _lead_subtitles(subtitles, subtitle_sync_lead_seconds)
    audio_start_seconds = 0.0
    if opening_title_graphic:
        body_narration = _narration_after_spoken_headline(
            subtitle_narration,
            spoken_headline,
        )
        body_duration = round(max(0.0, spec.voice_duration - opening_overlay_end), 3)
        title_fully_covered = (
            body_start_seconds is not None
            or (
                spoken_headline_end is not None
                and spoken_headline_end <= opening_overlay_end + 0.05
            )
        )
        if (
            title_fully_covered
            and body_narration is not None
            and body_narration.split()
            and body_duration > 0
        ):
            subtitles = _shift_subtitles(
                _lead_subtitles(
                    build_subtitles(
                        body_narration,
                        body_duration,
                        words_per_cue=BODY_WORDS_PER_CUE,
                        max_chars_per_cue=subtitle_char_budget,
                    ),
                    subtitle_sync_lead_seconds,
                ),
                opening_overlay_end,
            )
    subtitles_enabled = _bool_option(spec.subtitles_enabled, True)
    if not subtitles_enabled and "subtitles" in layers:
        layers.remove("subtitles")
    has_voice_track = bool(str(spec.voice_path or "").strip())
    subtitle_style = _normalize_subtitle_style(spec.subtitle_style)
    style_uses_word_windows = subtitle_style in {"karaoke", "word_by_word"}
    karaoke_enabled = bool(
        (_bool_option(spec.karaoke_captions, False) or style_uses_word_windows)
        and subtitles_enabled
        and has_voice_track
    )
    subtitle_highlight_current_word = bool(
        _bool_option(spec.subtitle_highlight_current_word, False)
        or subtitle_style in {"karaoke", "word_by_word"}
    )
    word_windows = build_word_windows(subtitles) if karaoke_enabled else []
    popups = (
        build_number_popups(subtitles, max_popups=style_profile.number_popup_limit)
        if spec.number_popups
        else []
    )
    source_bar_position = _normalize_source_position(spec.source_bar_position)
    source_bar_enabled = (
        _bool_option(spec.source_bar_enabled, True)
        and source_bar_position != "hidden"
    )
    if "lower_third" in layers and not source_bar_enabled:
        layers.remove("lower_third")
    elif source_bar_enabled and spec.source_name and "lower_third" not in layers:
        insert_at = layers.index("subtitles") if "subtitles" in layers else len(layers)
        layers.insert(insert_at, "lower_third")
    lower_third = ""
    if "lower_third" in layers and spec.source_name and source_bar_enabled:
        lower_third = str(spec.source_name).strip()
    audio = []
    if str(spec.voice_path or "").strip():
        audio.append(spec.voice_path)
    if str(spec.background_music_path or "").strip():
        audio.append(spec.background_music_path)
    # The news banner reuses the "red_banner" layer slot for breaking news and is
    # added explicitly for other templates when the spec requests it.
    if news_banner and "red_banner" not in layers:
        layers.insert(1, "news_banner")
    if branded_overlay_enabled and "branded_news_overlay" not in layers:
        insert_at = layers.index("subtitles") if "subtitles" in layers else len(layers)
        layers.insert(insert_at, "branded_news_overlay")
    if headline_card and "headline_card" not in layers:
        insert_at = layers.index("subtitles") if "subtitles" in layers else len(layers)
        layers.insert(insert_at, "headline_card")
    if _bool_option(spec.progress_bar, False) and "progress_bar" not in layers:
        layers.append("progress_bar")
    image_fit_mode = _normalize_fit_mode(spec.image_fit_mode)
    zoom_intensity = _normalize_zoom_intensity(spec.zoom_intensity)
    image_motion_style = _normalize_image_motion_style(spec.image_motion_style)
    image_motion_enabled = bool(
        _bool_option(spec.image_motion_enabled, False) and image_motion_style != "none"
    )
    render_quality = _normalize_quality(spec.render_quality)
    return CompositionPlan(
        template=spec.template,
        resolution=resolution,
        layers=layers,
        subtitles=subtitles,
        ken_burns=image_motion_enabled,
        watermark="watermark" in layers,
        watermark_path=spec.watermark_path,
        intro_path=spec.intro_path,
        intro_duration=spec.intro_duration,
        outro_path=spec.outro_path,
        outro_duration=spec.outro_duration,
        lower_third=lower_third,
        audio_tracks=audio,
        audio_start_seconds=round(max(0.0, audio_start_seconds), 3),
        audio_ducking=_bool_option(spec.audio_ducking, True),
        music_volume_db=_clamp_int(spec.music_volume_db, -21, -60, 0),
        voice_volume_db=_clamp_int(spec.voice_volume_db, -4, -30, 6),
        sfx_volume_db=_clamp_int(spec.sfx_volume_db, -16, -40, 0),
        hook_sfx=list(spec.hook_sfx),
        transition_sfx=list(spec.transition_sfx),
        climax_sfx=list(spec.climax_sfx),
        style_preset=spec.style_preset,
        karaoke_captions=karaoke_enabled,
        subtitle_style=subtitle_style,
        subtitle_position=_normalize_subtitle_position(spec.subtitle_position),
        subtitle_font_size=subtitle_font_size,
        subtitle_max_lines=subtitle_max_lines,
        subtitle_box=_bool_option(spec.subtitle_box, False),
        subtitle_stroke=_bool_option(spec.subtitle_stroke, True),
        subtitle_stroke_width=_clamp_int(spec.subtitle_stroke_width, 4, 0, 12),
        subtitle_shadow=_bool_option(spec.subtitle_shadow, True),
        subtitle_highlight_color=_normalize_hex_color(spec.subtitle_highlight_color, "#ffd60a"),
        subtitle_color=_normalize_hex_color(spec.subtitle_color, "#FFFFFF"),
        font_family=str(spec.font_family or ""),
        transition=str(spec.transition or "fade").strip().lower(),
        subtitle_highlight_current_word=subtitle_highlight_current_word,
        subtitles_enabled=subtitles_enabled,
        news_banner=news_banner,
        banner_style=banner_style,
        banner_color=_normalize_hex_color(spec.banner_color, "#e91e63"),
        banner_max_chars=_clamp_int(spec.banner_max_chars, 64, 20, 140),
        banner_font_size=_clamp_int(spec.banner_font_size, 28, 12, 96),
        source_bar_enabled=source_bar_enabled,
        source_bar_position=source_bar_position,
        source_bar_opacity=_clamp_float(spec.source_bar_opacity, 0.0, 0.0, 1.0),
        source_bar_font_size=_clamp_int(spec.source_bar_font_size, 12, 10, 64),
        progress_bar=bool(_bool_option(spec.progress_bar, False) and "progress_bar" in layers),
        branded_overlay_enabled=branded_overlay_enabled,
        branded_overlay_style=branded_overlay_style,
        branded_overlay_label=str(spec.branded_overlay_label or NEWSFLOW_BRAND_LABEL).strip()
        or NEWSFLOW_BRAND_LABEL,
        branded_overlay_color=_normalize_hex_color(spec.branded_overlay_color, "#10a66a"),
        branded_overlay_date_badge=_bool_option(spec.branded_overlay_date_badge, False),
        branded_overlay_map_background=_bool_option(spec.branded_overlay_map_background, False),
        headline=headline,
        spoken_headline=spoken_headline,
        headline_card=headline_card,
        opening_overlay_end=opening_overlay_end,
        headline_body_pause_seconds=max(
            0.0, float(spec.headline_body_pause_seconds or 0.0)
        ),
        style_profile=style_profile,
        word_windows=word_windows,
        number_popups=popups,
        image_fit_mode=image_fit_mode,
        blur_background=bool(
            _bool_option(spec.blur_background, False) and image_fit_mode == "fit_blur"
        ),
        image_motion_enabled=image_motion_enabled,
        image_motion_style=image_motion_style,
        zoom_intensity=zoom_intensity,
        scene_cut_seconds=_clamp_float(spec.scene_cut_seconds, 3.5, 0.5, 10.0),
        use_all_visuals_before_repeat=bool(spec.use_all_visuals_before_repeat),
        render_quality=render_quality,
        render_crf=_clamp_int(spec.render_crf, 26, 16, 32),
        render_bitrate=str(spec.render_bitrate or "4M"),
        ffmpeg_preset=str(spec.ffmpeg_preset or "veryfast"),
        fps=_clamp_int(spec.fps, 30, 1, 60),
        visuals=list(body_visuals),
        tail_videos=list(tail_videos),
    )


class RenderBackend(Protocol):
    """Port performing the actual encoding and probing.

    Production uses a MoviePy/FFmpeg-backed implementation in a process pool; the
    unit tests use a fake backend that writes a placeholder file.
    """

    async def encode(
        self,
        plan: CompositionPlan,
        output_path: Path,
        *,
        cancel_event: Event | None = None,
    ) -> float:
        """Encode the composition to ``output_path``; return duration seconds."""
        ...

    async def grab_frame(self, video_path: Path, time_sec: float, out_path: Path) -> None:
        """Grab a single frame at ``time_sec`` into ``out_path``."""
        ...

    async def probe_valid(self, path: Path) -> bool:
        """Return whether ``path`` is a valid, playable media file (ffprobe)."""
        ...


# Optional status callback for persisting render status transitions.
StatusSink = Callable[[int, RenderStatus], Awaitable[None]]


class RenderService:
    """Compose and render vertical videos with output validation (Req 11)."""

    def __init__(
        self,
        *,
        backend: RenderBackend,
        output_dir: Path,
        status_sink: StatusSink | None = None,
    ) -> None:
        """Initialize the render service.

        Args:
            backend: The encoding backend (MoviePy/FFmpeg in production).
            output_dir: Directory for rendered files and thumbnails.
            status_sink: Optional async callback recording status transitions.
        """
        self._backend = backend
        self._output_dir = output_dir
        self._status_sink = status_sink

    async def render(
        self,
        spec: RenderSpec,
        *,
        resolution: str = RESOLUTION_FINAL,
        cancel_event: Event | None = None,
    ) -> RenderResult:
        """Render a video, validate it, and grab a thumbnail at t=2s.

        Args:
            spec: The render inputs.
            resolution: Output resolution (``RESOLUTION_DRAFT`` or
                ``RESOLUTION_FINAL``).

        Returns:
            A :class:`RenderResult` with ``status=DONE`` for a valid output.

        Raises:
            RenderError: If composition, encoding, or validation fails. A failed
                render never leaves a ``done`` status (Property 8).
        """
        await self._set_status(spec.video_id, RenderStatus.RENDERING)
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Render cancelled before encode")
            plan = build_composition_plan(spec, resolution=resolution)
            output_dir = Path(spec.output_dir) if spec.output_dir else self._output_dir
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / f"video_{spec.video_id}_{resolution}.mp4"
            # Use a unique temp name per attempt so a stale temp file still
            # locked by a prior/zombie ffmpeg process can never block this
            # render (Windows WinError 32). Best-effort sweep old temps too.
            _sweep_stale_temp_outputs(output_path)
            temp_output_path = output_path.with_name(
                f"{output_path.stem}.tmp.{uuid4().hex}{output_path.suffix}"
            )
            _unlink_if_exists(temp_output_path)
            duration = await self._backend.encode(
                plan,
                temp_output_path,
                cancel_event=cancel_event,
            )

            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Render cancelled after encode")

            if not await self._backend.probe_valid(temp_output_path):
                raise RenderError(
                    f"Rendered file failed ffprobe validation: {temp_output_path}"
            )

            thumb_path = output_dir / f"video_{spec.video_id}_thumb.jpg"
            grab_at = _thumbnail_grab_time(plan, duration)
            await self._backend.grab_frame(temp_output_path, grab_at, thumb_path)
            _replace_with_retry(temp_output_path, output_path)
        except OperationCancelledError:
            if "temp_output_path" in locals():
                _unlink_if_exists(temp_output_path)
            await self._set_status(spec.video_id, RenderStatus.FAILED)
            raise
        except RenderError:
            if "temp_output_path" in locals():
                _unlink_if_exists(temp_output_path)
            await self._set_status(spec.video_id, RenderStatus.FAILED)
            raise
        except Exception as exc:
            if "temp_output_path" in locals():
                _unlink_if_exists(temp_output_path)
            await self._set_status(spec.video_id, RenderStatus.FAILED)
            raise RenderError(f"Render failed for video {spec.video_id}: {exc}") from exc

        await self._set_status(spec.video_id, RenderStatus.DONE)
        logger.info("Rendered video %s at %s (%.1fs)", spec.video_id, resolution, duration)
        return RenderResult(
            video_id=spec.video_id,
            output_path=output_path,
            thumbnail_path=thumb_path,
            resolution=resolution,
            duration_sec=duration,
            status=RenderStatus.DONE,
        )

    async def _set_status(self, video_id: int, status: RenderStatus) -> None:
        """Record a render status transition via the sink, if configured."""
        if self._status_sink is not None:
            await self._status_sink(video_id, status)


def _sweep_stale_temp_outputs(output_path: Path) -> None:
    """Best-effort removal of stale .tmp.* siblings from prior render attempts.

    On Windows a zombie ffmpeg process may hold a lock on an old temp file
    (WinError 32). We attempt to remove all matching temps but never raise if
    deletion fails â€” the current render uses a unique temp name anyway.
    """
    pattern = f"{output_path.stem}.tmp.*{output_path.suffix}"
    for stale in output_path.parent.glob(pattern):
        try:
            stale.unlink()
        except OSError:
            pass  # locked by another process; harmless


def _replace_with_retry(
    src: Path,
    dst: Path,
    *,
    retries: int = 5,
    delay: float = 0.3,
) -> None:
    """Atomically replace *dst* with *src*, retrying on Windows lock errors.

    On Windows, another process (antivirus, explorer thumbnail, etc.) may
    briefly lock *dst*. We retry a few times with a short sleep to handle
    transient locks gracefully.
    """
    for attempt in range(retries):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(delay)


def _unlink_if_exists(path: Path) -> None:
    """Best-effort cleanup for temporary render outputs."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove temporary render output: %s", path)

def _thumbnail_grab_time(plan: CompositionPlan, duration: float) -> float:
    """Choose a thumbnail frame that keeps opening title graphics visible."""
    safe_latest = max(float(duration or 0.0) - 0.1, 0.0)
    default_time = min(THUMBNAIL_TIME_SEC, safe_latest)
    if not _has_opening_title_graphic(plan):
        return default_time

    overlay_end = max(0.0, min(float(plan.opening_overlay_end or 0.0), safe_latest))
    if overlay_end <= THUMBNAIL_MIN_TIME_SEC:
        return default_time
    return min(
        default_time,
        max(THUMBNAIL_MIN_TIME_SEC, overlay_end - THUMBNAIL_TITLE_CARD_MARGIN_SEC),
    )

def _has_opening_title_graphic(plan: CompositionPlan) -> bool:
    if not str(plan.headline or "").strip():
        return False
    if bool(plan.headline_card):
        return True
    return bool(
        plan.branded_overlay_enabled
        and str(plan.branded_overlay_style or "").strip().lower() != "brand_bug"
    )







