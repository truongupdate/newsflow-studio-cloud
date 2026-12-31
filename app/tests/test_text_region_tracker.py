from __future__ import annotations

import json

from app.core.ocr_text_detector import TextBBox, TextDetection
from app.core.text_region_tracker import (
    TextRegionTracker,
    TextRegionTrackerConfig,
    bbox_similarity,
)


def _det(timestamp: float, x: int, y: int, w: int = 160, h: int = 34, text: str = "字幕") -> TextDetection:
    return TextDetection(
        timestamp=timestamp,
        text=text,
        bbox=TextBBox(x=x, y=y, w=w, h=h),
        confidence=90.0,
        region="bottom",
    )


def test_tracker_merges_similar_boxes_across_frames_and_smooths_bbox():
    tracker = TextRegionTracker(
        TextRegionTrackerConfig(min_duration=0.2, max_gap=1.2, bbox_merge_threshold=0.25, padding=12)
    )

    result = tracker.build_timeline(
        [
            _det(0.0, 100, 300, text="dòng 1"),
            _det(1.0, 106, 302, text="dòng 1"),
            _det(2.0, 98, 299, text="dòng 1"),
        ],
        sample_interval=1.0,
        canvas_width=640,
        canvas_height=360,
    )

    assert result.timeline_count == 1
    entry = result.timeline[0]
    assert entry.start_time == 0.0
    assert entry.end_time == 3.0
    assert entry.frame_count == 3
    assert 88 <= entry.bbox.x <= 92
    assert entry.bbox.y <= 290
    assert entry.confidence == 90.0


def test_tracker_splits_when_gap_exceeds_max_gap():
    tracker = TextRegionTracker(TextRegionTrackerConfig(min_duration=0.0, max_gap=0.75, bbox_merge_threshold=0.25))

    result = tracker.build_timeline([_det(0.0, 100, 300), _det(2.0, 103, 301)], sample_interval=0.5)

    assert result.timeline_count == 2
    assert result.timeline[0].end_time == 0.5
    assert result.timeline[1].start_time == 2.0


def test_tracker_threshold_prevents_unrelated_regions_merging():
    tracker = TextRegionTracker(TextRegionTrackerConfig(min_duration=0.0, max_gap=1.5, bbox_merge_threshold=0.6))

    result = tracker.build_timeline(
        [
            _det(0.0, 80, 300, text="bottom"),
            _det(0.5, 400, 300, text="other"),
        ],
        sample_interval=0.5,
        canvas_width=640,
        canvas_height=360,
    )

    assert result.timeline_count == 2


def test_tracker_splits_subtitle_track_when_ocr_text_changes():
    tracker = TextRegionTracker(
        TextRegionTrackerConfig(min_duration=0.0, max_gap=1.5, bbox_merge_threshold=0.25, padding=12)
    )
    first = _det(0.0, 120, 300, text="That's wrong")
    second = _det(0.5, 122, 301, text="Shelly put your hand down")
    first.region = "subtitle"
    second.region = "subtitle"

    result = tracker.build_timeline([first, second], sample_interval=0.5, canvas_width=640, canvas_height=360)

    assert result.timeline_count == 2
    assert "That's wrong" in result.timeline[0].text
    assert "Shelly" in result.timeline[1].text


def test_tracker_expands_padding_for_large_subtitle_overlays():
    tracker = TextRegionTracker(
        TextRegionTrackerConfig(min_duration=0.0, max_gap=1.5, bbox_merge_threshold=0.25, padding=16)
    )
    detection = TextDetection(
        timestamp=10.0,
        text="large outro caption",
        bbox=TextBBox(360, 394, 560, 120),
        confidence=95.0,
        region="subtitle",
    )

    result = tracker.build_timeline([detection], sample_interval=1.0, canvas_width=1280, canvas_height=720)

    assert result.timeline_count == 1
    assert result.timeline[0].bbox.y <= 230
    assert result.timeline[0].bbox.y + result.timeline[0].bbox.h >= 700


def test_tracker_does_not_motion_expand_regular_bottom_subtitles():
    tracker = TextRegionTracker(
        TextRegionTrackerConfig(min_duration=0.0, max_gap=1.5, bbox_merge_threshold=0.25, padding=16)
    )
    detection = TextDetection(
        timestamp=10.0,
        text="regular bottom caption",
        bbox=TextBBox(360, 598, 560, 90),
        confidence=95.0,
        region="subtitle",
    )

    result = tracker.build_timeline([detection], sample_interval=1.0, canvas_width=1280, canvas_height=720)

    assert result.timeline_count == 1
    assert result.timeline[0].bbox.y >= 540


def test_tracker_filters_short_regions_by_min_duration():
    tracker = TextRegionTracker(TextRegionTrackerConfig(min_duration=1.0, max_gap=0.2, bbox_merge_threshold=0.25))

    result = tracker.build_timeline([_det(0.0, 100, 300)], sample_interval=0.2)

    assert result.timeline_count == 0


def test_tracker_builds_timeline_from_ocr_json_and_saves_file(tmp_path):
    input_json = tmp_path / "ocr.json"
    output_json = tmp_path / "timeline.json"
    input_json.write_text(
        json.dumps(
            {
                "sample_interval": 0.5,
                "detections": [
                    {"timestamp": 0.0, "text": "a", "bbox": {"x": 100, "y": 300, "w": 100, "h": 30}, "confidence": 80},
                    {"timestamp": 0.5, "text": "a", "bbox": {"x": 102, "y": 301, "w": 100, "h": 30}, "confidence": 90},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logs: list[str] = []
    tracker = TextRegionTracker(TextRegionTrackerConfig(min_duration=0.1, max_gap=1.0, padding=20))

    result = tracker.build_timeline_from_ocr_json(input_json, output_json_path=output_json, on_log=logs.append)

    assert output_json.exists()
    assert result.json_path == str(output_json)
    assert result.timeline_count == 1
    assert result.timeline[0].confidence == 85.0
    assert any("đã tạo 1 vùng chữ" in line for line in logs)


def test_bbox_similarity_scores_near_boxes_higher_than_far_boxes():
    base = TextBBox(100, 300, 160, 34)

    assert bbox_similarity(base, TextBBox(104, 302, 160, 34)) > bbox_similarity(base, TextBBox(400, 50, 160, 34))
