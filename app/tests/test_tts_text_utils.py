from __future__ import annotations

from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.tts_text_utils import (
    allocate_timed_tts_ranges,
    build_atempo_filter_chain,
    fit_timed_tts_parts_to_window,
    normalize_tts_chunk,
    split_text_by_punctuation,
    split_text_chunk,
    split_timed_tts_text,
    tts_cache_key,
    tts_chunks_from_document,
    tts_part_fits,
)


def test_normalize_tts_chunk_collapses_whitespace_and_unifies_quotes():
    assert normalize_tts_chunk("Xin\n  chào…  “bạn”") == 'Xin chào. "bạn"'


def test_normalize_tts_chunk_strips_control_chars():
    assert normalize_tts_chunk("a\x00b\tc") == "a b c"


def test_normalize_tts_chunk_returns_empty_when_no_alphanumeric():
    assert normalize_tts_chunk("...!!!") == ""
    assert normalize_tts_chunk("   ") == ""


def test_split_text_chunk_respects_char_budget():
    chunks = split_text_chunk("one two three four five", max_chars=9)
    assert all(len(chunk) <= 9 for chunk in chunks)
    assert " ".join(chunks) == "one two three four five"


def test_split_text_chunk_respects_word_budget():
    chunks = split_text_chunk("a b c d e", max_chars=100, max_words=2)
    assert chunks == ["a b", "c d", "e"]


def test_split_text_by_punctuation_keeps_clauses():
    assert split_text_by_punctuation("Hello, world. How are you?") == ["Hello,", "world.", "How are you?"]


def test_tts_part_fits_char_and_word_limits():
    assert tts_part_fits("short", max_chars=10, max_words=0) is True
    assert tts_part_fits("too long here", max_chars=5, max_words=0) is False
    assert tts_part_fits("a b c", max_chars=100, max_words=2) is False


def test_split_timed_tts_text_keeps_short_line_intact():
    assert split_timed_tts_text("Một câu ngắn", max_chars=120, max_words=12) == ["Một câu ngắn"]


def test_split_timed_tts_text_splits_long_line_on_punctuation():
    text = "Câu đầu tiên rất dài ở đây, và câu thứ hai cũng dài không kém nhé."
    parts = split_timed_tts_text(text, max_chars=30, max_words=8)
    assert len(parts) >= 2
    assert all(len(part) <= 30 for part in parts)


def test_fit_timed_tts_parts_to_window_merges_to_max_parts():
    parts = ["aa", "bb", "cc", "dd"]
    merged = fit_timed_tts_parts_to_window(parts, max_parts=2, max_chars=10)
    assert len(merged) == 2
    assert "".join(part.replace(" ", "") for part in merged) == "aabbccdd"


def test_allocate_timed_tts_ranges_single_part():
    assert allocate_timed_tts_ranges(0, 1000, ["only"]) == [(0, 1000)]


def test_allocate_timed_tts_ranges_is_contiguous_and_covers_window():
    parts = ["short", "a much longer part here"]
    ranges = allocate_timed_tts_ranges(0, 4000, parts)
    assert len(ranges) == 2
    # contiguous: each range starts where the previous ended
    assert ranges[0][1] == ranges[1][0]
    # covers full window
    assert ranges[0][0] == 0
    assert ranges[-1][1] == 4000
    # each segment is at least the 400ms floor
    assert all(end - start >= 400 for start, end in ranges)


def test_build_atempo_filter_chain_identity():
    assert build_atempo_filter_chain(1.0) == "atempo=1.0"


def test_build_atempo_filter_chain_splits_large_speedup():
    assert build_atempo_filter_chain(2.75) == "atempo=2.000000,atempo=1.375000"


def test_build_atempo_filter_chain_splits_slowdown_below_half():
    chain = build_atempo_filter_chain(0.25)
    assert chain == "atempo=0.500000,atempo=0.500000"


def test_tts_chunks_from_document_concatenates_until_budget():
    doc = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "alpha"),
            SubtitleLine(2, 1000, 2000, "beta"),
            SubtitleLine(3, 2000, 3000, "x" * 300),
        ]
    )
    chunks = tts_chunks_from_document(doc, max_chars=20)
    assert chunks[0] == "alpha beta"
    assert all(part for part in chunks)


def test_tts_cache_key_is_stable_and_normalised():
    assert tts_cache_key("seed", "Hello  world") == tts_cache_key("seed", "Hello world")
    assert tts_cache_key("seed-a", "text") != tts_cache_key("seed-b", "text")
    assert len(tts_cache_key("seed", "text")) == 12
