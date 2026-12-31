from __future__ import annotations

from app.core.foreign_text_mask import ForeignTextMaskPlan
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.quality_scoring import (
    contains_cjk,
    final_render_timeline_padding,
    is_cjk_char,
    same_subtitle_text,
    score_audio_sync,
    score_original_text_removed,
    score_subtitle_readability,
    score_translation_quality,
)
from app.core.subtitle import SubtitleDocument, SubtitleLine, SubtitleStyle


def test_is_cjk_char():
    assert is_cjk_char("你") is True
    assert is_cjk_char("あ") is True
    assert is_cjk_char("한") is True
    assert is_cjk_char("a") is False
    assert is_cjk_char("") is False


def test_contains_cjk():
    assert contains_cjk("hello 你好") is True
    assert contains_cjk("hello world") is False
    assert contains_cjk("") is False


def test_same_subtitle_text_normalises_case_and_whitespace():
    assert same_subtitle_text("Hello  World", "hello world") is True
    assert same_subtitle_text("Hello\nWorld", "hello world") is True
    assert same_subtitle_text("a", "b") is False
    assert same_subtitle_text("", "") is False


def test_score_audio_sync_buckets():
    assert score_audio_sync(0, 5) == 70.0  # missing duration
    assert score_audio_sync(10.0, 10.1) == 98.0
    assert score_audio_sync(10.0, 10.8) == 92.0
    assert score_audio_sync(10.0, 11.5) == 84.0
    assert score_audio_sync(10.0, 20.0) == 49.0  # delta 10 -> 84 - min(35, 50) = 49


def test_final_render_timeline_padding_clamps():
    assert final_render_timeline_padding(0) == 2
    assert final_render_timeline_padding(-5) == 2
    assert final_render_timeline_padding(100) == 10
    assert final_render_timeline_padding(20) == 7


def test_score_original_text_removed_rewards_removal_and_penalises_remaining():
    plan = ForeignTextMaskPlan(target_language="vi")
    base = score_original_text_removed(
        {"removed_region_count": 5, "verification_pass_count": 1, "timeline_count": 25}, plan
    )
    assert base == 95.0  # 92 + 3 timeline bonus
    with_remaining = score_original_text_removed(
        {"removed_region_count": 5, "verification_pass_count": 1, "timeline_count": 25, "verification_remaining_count": 3},
        plan,
    )
    assert with_remaining < base


def test_score_original_text_removed_no_removal():
    plan_with_regions = ForeignTextMaskPlan(target_language="vi", regions=[SubtitleCleanOptions()])
    plan_empty = ForeignTextMaskPlan(target_language="vi")
    assert score_original_text_removed({}, plan_with_regions) == 78.0
    assert score_original_text_removed({}, plan_empty) == 58.0


def test_score_translation_quality_perfect_vs_untranslated():
    good = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "hello", "xin chào"),
            SubtitleLine(2, 1000, 2000, "world", "thế giới"),
        ]
    )
    assert score_translation_quality(good) >= 90.0

    leaked = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "你好", "你好"),  # CJK leak
            SubtitleLine(2, 1000, 2000, "world", "world"),  # untranslated (same)
        ]
    )
    assert score_translation_quality(leaked) < score_translation_quality(good)


def test_score_translation_quality_empty_document():
    assert score_translation_quality(SubtitleDocument([])) == 0.0


def test_score_subtitle_readability_penalises_long_lines():
    short = SubtitleDocument([SubtitleLine(1, 0, 1000, "ngắn gọn", "ngắn gọn")])
    long = SubtitleDocument([SubtitleLine(1, 0, 1000, "x", "y" * 80)])
    assert score_subtitle_readability(short, SubtitleStyle()) > score_subtitle_readability(long, SubtitleStyle())


def test_score_subtitle_readability_empty():
    assert score_subtitle_readability(SubtitleDocument([]), SubtitleStyle()) == 0.0
