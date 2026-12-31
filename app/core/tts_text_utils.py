"""Pure text/audio helper functions for the TTS pipeline.

These functions were previously duplicated/embedded inside ``app/ui/main_window.py``
and ``app/core/segment_tts_pipeline.py``. They are pure (no Qt, no I/O, no side
effects) so they live here to be unit-tested in isolation and reused everywhere.
"""

from __future__ import annotations

import hashlib
import re

from app.core.subtitle import SubtitleDocument

__all__ = [
    "normalize_tts_chunk",
    "split_text_chunk",
    "split_text_by_punctuation",
    "tts_part_fits",
    "split_timed_tts_text",
    "fit_timed_tts_parts_to_window",
    "allocate_timed_tts_ranges",
    "build_atempo_filter_chain",
    "tts_chunks_from_document",
    "tts_cache_key",
]


def normalize_tts_chunk(text: str) -> str:
    """Normalise a line for TTS: collapse whitespace, unify quotes, drop control chars.

    Returns an empty string when the text has no alphanumeric content.
    """
    text = (text or "").replace("\n", " ")
    text = text.replace("…", ".").replace("“", '"').replace("”", '"').replace("’", "'")
    text = "".join(" " if ord(char) < 32 else char for char in text)
    text = " ".join(text.split())
    if not any(char.isalnum() for char in text):
        return ""
    return text


def split_text_chunk(text: str, max_chars: int, *, max_words: int = 0) -> list[str]:
    """Greedily split ``text`` into word-aligned chunks bounded by chars/words."""
    words = text.split()
    chunks: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        too_long = len(candidate) > max_chars
        too_many_words = bool(max_words > 0 and len(candidate.split()) > max_words)
        if current and (too_long or too_many_words):
            chunks.append(current)
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def split_text_by_punctuation(text: str) -> list[str]:
    """Split a sentence on trailing punctuation while keeping the punctuation."""
    parts = re.split(r"(?<=[\.\,\;\:\!\?\…])\s+", text)
    cleaned = [part.strip() for part in parts if part.strip()]
    return cleaned or [text]


def tts_part_fits(text: str, *, max_chars: int, max_words: int) -> bool:
    """Return True when ``text`` is within the char and (optional) word budget."""
    if len(text) > max_chars:
        return False
    return max_words <= 0 or len(text.split()) <= max_words


def split_timed_tts_text(text: str, *, max_chars: int, max_words: int = 12) -> list[str]:
    """Split a subtitle line into TTS-friendly parts, preferring clause boundaries."""
    text = normalize_tts_chunk(text)
    if not text:
        return []
    if tts_part_fits(text, max_chars=max_chars, max_words=max_words):
        return [text]
    clauses = split_text_by_punctuation(text)
    if len(clauses) <= 1:
        return split_text_chunk(text, max_chars, max_words=max_words)
    chunks: list[str] = []
    current = ""
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        if not tts_part_fits(clause, max_chars=max_chars, max_words=max_words):
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(split_text_chunk(clause, max_chars, max_words=max_words))
            continue
        candidate = f"{current} {clause}".strip()
        if current and not tts_part_fits(candidate, max_chars=max_chars, max_words=max_words):
            chunks.append(current)
            current = clause
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or split_text_chunk(text, max_chars, max_words=max_words)


def fit_timed_tts_parts_to_window(parts: list[str], *, max_parts: int, max_chars: int) -> list[str]:
    """Merge adjacent parts until at most ``max_parts`` remain, balancing length."""
    parts = [part.strip() for part in parts if part.strip()]
    if not parts:
        return []
    if len(parts) <= max_parts:
        return parts
    merged = list(parts)
    while len(merged) > max_parts:
        best_index = 0
        best_score: tuple[int, int] | None = None
        for index in range(len(merged) - 1):
            candidate = f"{merged[index]} {merged[index + 1]}".strip()
            score = (abs(len(candidate) - max_chars), len(candidate))
            if best_score is None or score < best_score:
                best_score = score
                best_index = index
        merged[best_index : best_index + 2] = [f"{merged[best_index]} {merged[best_index + 1]}".strip()]
    return merged


def allocate_timed_tts_ranges(start_ms: int, end_ms: int, parts: list[str]) -> list[tuple[int, int]]:
    """Distribute the [start_ms, end_ms] window across parts weighted by length."""
    if not parts:
        return []
    if len(parts) == 1:
        return [(start_ms, max(end_ms, start_ms + 400))]
    total_span = max(400, end_ms - start_ms)
    weights = [max(1, len(normalize_tts_chunk(part))) for part in parts]
    total_weight = sum(weights) or len(parts)
    ranges: list[tuple[int, int]] = []
    cursor = start_ms
    for index, weight in enumerate(weights):
        if index == len(weights) - 1:
            part_end = max(cursor + 400, start_ms + total_span)
        else:
            piece = max(400, round(total_span * (weight / total_weight)))
            remaining_min = 400 * (len(weights) - index - 1)
            max_piece_end = start_ms + total_span - remaining_min
            part_end = min(max_piece_end, cursor + piece)
            part_end = max(cursor + 400, part_end)
        ranges.append((cursor, part_end))
        cursor = part_end
    if ranges:
        last_start, _last_end = ranges[-1]
        ranges[-1] = (last_start, max(last_start + 400, start_ms + total_span))
    return ranges


def build_atempo_filter_chain(speed_ratio: float) -> str:
    """Build an ffmpeg ``atempo`` filter chain for an arbitrary speed ratio.

    ffmpeg's ``atempo`` only accepts factors in [0.5, 2.0], so out-of-range ratios
    are decomposed into a product of in-range factors. Handles both speed-up
    (ratio > 2.0) and slow-down (ratio < 0.5).
    """
    ratio = max(0.01, float(speed_ratio or 1.0))
    if abs(ratio - 1.0) < 0.01:
        return "atempo=1.0"
    factors: list[float] = []
    while ratio > 2.0:
        factors.append(2.0)
        ratio /= 2.0
    while ratio < 0.5:
        factors.append(0.5)
        ratio /= 0.5
    factors.append(ratio)
    return ",".join(f"atempo={factor:.6f}" for factor in factors)


def tts_chunks_from_document(document: SubtitleDocument, max_chars: int = 220) -> list[str]:
    """Concatenate subtitle lines into TTS chunks bounded by ``max_chars``."""
    chunks: list[str] = []
    current = ""
    for line in document.lines:
        text = normalize_tts_chunk(line.translation or line.text)
        if not text:
            continue
        if len(text) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(split_text_chunk(text, max_chars))
            continue
        candidate = f"{current} {text}".strip()
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = text
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def tts_cache_key(seed: str, text: str) -> str:
    """Stable short cache key for a (seed, normalised text) pair."""
    payload = f"{seed}|{normalize_tts_chunk(text)}"
    return hashlib.sha1(payload.encode("utf-8", "ignore")).hexdigest()[:12]
