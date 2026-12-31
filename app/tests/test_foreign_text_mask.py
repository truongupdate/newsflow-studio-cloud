from __future__ import annotations

from pathlib import Path

from app.core.foreign_text_mask import (
    ForeignTextMaskDetector,
    OCRTextBox,
    _boxes_to_clean_regions,
    _is_foreign_text,
    _merge_text_boxes,
    _prefer_subtitle_lane_regions,
    normalize_target_language,
)
from app.core.old_subtitle_cleaner import SubtitleCleanOptions


def test_normalize_target_language_supports_ui_labels():
    assert normalize_target_language("Tiếng Việt") == "vi"
    assert normalize_target_language("Vietnamese") == "vi"
    assert normalize_target_language("English") == "en"
    assert normalize_target_language("Japanese") == "ja"


def test_foreign_text_detection_uses_script_difference():
    assert _is_foreign_text("Isaac Newton, Albert Einstein", "Tiếng Viểt") is True
    assert _is_foreign_text("旺卡", "Tiếng Việt") is True
    assert _is_foreign_text("こんにちは", "Japanese") is False
    assert _is_foreign_text("한글", "Japanese") is True
    assert _is_foreign_text("Xin chào", "Tiếng Việt") is False


def test_merge_text_boxes_unifies_close_regions():
    boxes = [
        OCRTextBox(x=100, y=200, width=60, height=30, text="旺", confidence=92.0, timestamp=0.5),
        OCRTextBox(x=164, y=202, width=58, height=28, text="卡", confidence=90.0, timestamp=0.5),
    ]

    merged = _merge_text_boxes(boxes, canvas_width=1280, canvas_height=720)

    assert len(merged) == 1
    assert merged[0].width >= 120
    assert merged[0].hits == 2


def test_merge_text_boxes_preserves_detection_timing():
    boxes = [
        OCRTextBox(x=100, y=700, width=80, height=32, text="one", confidence=92.0, timestamp=1.0),
        OCRTextBox(x=186, y=704, width=90, height=31, text="two", confidence=91.0, timestamp=1.5),
    ]

    merged = _merge_text_boxes(boxes, canvas_width=1080, canvas_height=1920)

    assert len(merged) == 1
    assert merged[0].start_time <= 1.0
    assert merged[0].end_time >= 1.5


def test_boxes_to_clean_regions_requires_safe_timed_boxes():
    regions = _boxes_to_clean_regions(
        [
            OCRTextBox(
                x=240,
                y=1240,
                width=420,
                height=92,
                text="subtitle",
                confidence=94.0,
                timestamp=2.2,
                start_time=2.0,
                end_time=2.4,
            ),
            OCRTextBox(
                x=0,
                y=960,
                width=1080,
                height=420,
                text="too wide",
                confidence=94.0,
                timestamp=3.0,
                start_time=3.0,
                end_time=3.4,
            ),
        ],
        canvas_width=1080,
        canvas_height=1920,
        duration=8.0,
        blur_strength=30,
        time_padding_seconds=0.2,
        limit=12,
    )

    assert len(regions) == 1
    assert regions[0].start_time == 1.8
    assert regions[0].end_time == 2.6
    assert regions[0].width == 420
    assert regions[0].height == 92


def test_dynamic_subtitle_lane_is_not_discarded_in_favor_of_lower_watermark():
    boxes = [
        OCRTextBox(x=52, y=671, width=472, height=26, text="", confidence=94.0, timestamp=0.63),
        OCRTextBox(x=96, y=716, width=354, height=28, text="", confidence=94.0, timestamp=0.63),
        OCRTextBox(x=52, y=671, width=472, height=26, text="", confidence=94.0, timestamp=1.14),
        OCRTextBox(x=96, y=716, width=354, height=28, text="", confidence=94.0, timestamp=1.14),
        OCRTextBox(x=83, y=673, width=419, height=42, text="", confidence=94.0, timestamp=4.20),
        OCRTextBox(x=83, y=673, width=419, height=42, text="", confidence=94.0, timestamp=4.71),
        OCRTextBox(x=70, y=673, width=433, height=45, text="", confidence=94.0, timestamp=14.40),
        OCRTextBox(x=70, y=673, width=433, height=45, text="", confidence=94.0, timestamp=14.91),
        OCRTextBox(x=289, y=812, width=287, height=61, text="", confidence=94.0, timestamp=3.70),
        OCRTextBox(x=289, y=812, width=287, height=61, text="", confidence=94.0, timestamp=4.20),
    ]

    merged = _merge_text_boxes(boxes, canvas_width=576, canvas_height=1024)
    regions = _boxes_to_clean_regions(
        [item for item in merged if item.hits >= 2],
        canvas_width=576,
        canvas_height=1024,
        duration=30.7,
        blur_strength=24,
        time_padding_seconds=0.33,
        limit=16,
    )

    subtitle_regions = [region for region in regions if 640 <= region.y <= 700]
    assert subtitle_regions
    assert any(region.start_time < 1.0 for region in subtitle_regions)
    assert min(region.height for region in subtitle_regions) <= 80
    assert min(region.width for region in subtitle_regions) < 520


def test_prefer_subtitle_lane_regions_drops_deep_bottom_false_positives():
    regions = [
        SubtitleCleanOptions(x=28, y=662, width=521, height=89, start_time=1.9, end_time=3.5),
        SubtitleCleanOptions(x=54, y=814, width=459, height=47, start_time=3.5, end_time=5.8),
        SubtitleCleanOptions(x=113, y=866, width=261, height=94, start_time=15.3, end_time=16.5),
    ]

    filtered = _prefer_subtitle_lane_regions(regions, canvas_width=576, canvas_height=1024)

    assert filtered == [regions[0]]


def test_foreign_text_detector_returns_warning_when_tesseract_missing(tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"placeholder")
    detector = ForeignTextMaskDetector()
    detector._resolve_tesseract_path = lambda: ""  # type: ignore[method-assign]

    plan = detector.detect_for_video(str(video), target_language="Vietnamese")

    assert not plan.found_regions
    assert plan.warnings
