from __future__ import annotations

import json
from pathlib import Path

from app.core.target_subtitle_generator import (
    TargetSubtitleGenerator,
    TargetSubtitleOptions,
    choose_subtitle_position,
    format_target_subtitle_text,
    load_text_region_timeline,
    load_voice_timeline,
)


def _write_translated(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.4,
                        "translated_text": "đây là câu phụ đề tiếng Việt cần xuống dòng thông minh",
                        "original_text": "source one",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 2.0,
                        "end_time": 3.0,
                        "translated_text": "dòng thứ hai",
                        "original_text": "source two",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0003",
                        "start_time": 3.2,
                        "end_time": 4.0,
                        "translated_text": "bỏ qua",
                        "status": "failed",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_target_subtitle_generator_uses_voice_timing_and_avoids_bottom_text(tmp_path):
    translated = tmp_path / "translated_segments.json"
    voice = tmp_path / "voice_timeline.json"
    regions = tmp_path / "text_region_timeline.json"
    _write_translated(translated)
    voice.write_text(
        json.dumps(
            {
                "segments": [
                    {"id": "seg_0001", "start_time": 0.05, "end_time": 1.25, "final_duration": 1.2, "status": "ok"}
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    regions.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "old_sub",
                        "start_time": 0.0,
                        "end_time": 1.5,
                        "region": "bottom",
                        "bbox": {"x": 120, "y": 820, "w": 700, "h": 80},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logs: list[str] = []

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "subs",
        voice_timeline_json=voice,
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(video_width=1920, video_height=1080, max_chars_per_line=18, position="auto"),
        on_log=logs.append,
    )
    ass_text = Path(result.ass_path).read_text(encoding="utf-8-sig")
    srt_text = Path(result.srt_path).read_text(encoding="utf-8")

    assert result.line_count == 2
    assert result.lines[0].source_timing == "voice"
    assert result.lines[0].start_time == 0.05
    assert result.lines[0].position == "top"
    assert result.position_changed_count == 1
    assert "Style: TargetTop" in ass_text
    assert "Dialogue: 0,0:00:00.05,0:00:01.25,TargetTop" in ass_text
    assert "00:00:00,050 --> 00:00:01,250" in srt_text
    assert "seg_0003" not in ass_text
    assert any("đổi vị trí" in line for line in logs)


def test_target_subtitle_same_as_original_uses_pos_override(tmp_path):
    translated = tmp_path / "translated_segments.json"
    regions = tmp_path / "text_region_timeline.json"
    _write_translated(translated)
    regions.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "old_sub",
                        "start_time": 2.0,
                        "end_time": 3.0,
                        "region": "subtitle",
                        "bbox": {"x": 100, "y": 560, "w": 400, "h": 60},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "same",
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(position="same_as_original", video_width=1280, video_height=720),
    )
    ass_text = Path(result.ass_path).read_text(encoding="utf-8-sig")

    assert result.lines[1].position == "same_as_original"
    assert "{\\an5\\pos(" in ass_text
    assert "TargetOriginal" in ass_text

def test_same_as_original_uses_subtitle_bbox_not_largest_watermark():
    position, bbox, changed = choose_subtitle_position(
        10.0,
        11.0,
        [
            {
                "id": "watermark",
                "start_time": 10.0,
                "end_time": 11.0,
                "region": "watermark_right",
                "bbox": {"x": 620, "y": 1550, "w": 390, "h": 190},
            },
            {
                "id": "title",
                "start_time": 10.0,
                "end_time": 11.0,
                "region": "title",
                "bbox": {"x": 110, "y": 90, "w": 850, "h": 230},
            },
            {
                "id": "old_subtitle",
                "start_time": 10.0,
                "end_time": 11.0,
                "region": "subtitle",
                "bbox": {"x": 210, "y": 1420, "w": 660, "h": 92},
            },
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox == {"x": 210, "y": 1420, "w": 660, "h": 92}

def test_same_as_original_does_not_fallback_to_title_or_watermark_bbox():
    position, bbox, changed = choose_subtitle_position(
        4.0,
        5.0,
        [
            {
                "id": "top_title",
                "start_time": 4.0,
                "end_time": 5.0,
                "region": "title",
                "bbox": {"x": 90, "y": 80, "w": 900, "h": 180},
            },
            {
                "id": "brand_mark",
                "start_time": 4.0,
                "end_time": 5.0,
                "region": "watermark_right",
                "bbox": {"x": 710, "y": 1540, "w": 280, "h": 170},
            },
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox is None

def test_same_as_original_accepts_bottom_edge_landscape_subtitle():
    position, bbox, changed = choose_subtitle_position(
        7.0,
        8.0,
        [
            {
                "id": "cinema_subtitle",
                "start_time": 5.37,
                "end_time": 9.12,
                "region": "subtitle",
                "bbox": {"x": 524, "y": 517, "w": 342, "h": 59},
            }
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1382, video_height=576),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox == {"x": 524, "y": 517, "w": 342, "h": 59}

def test_same_as_original_prefers_wide_stable_caption_over_lower_small_false_positive():
    position, bbox, changed = choose_subtitle_position(
        0.43,
        0.83,
        [
            {
                "id": "actual_caption",
                "start_time": 0.0,
                "end_time": 3.12,
                "region": "subtitle",
                "text": "",
                "frame_count": 4,
                "bbox": {"x": 333, "y": 1080, "w": 422, "h": 66},
            },
            {
                "id": "lower_false_positive",
                "start_time": 0.0,
                "end_time": 0.87,
                "region": "subtitle",
                "text": "",
                "frame_count": 1,
                "bbox": {"x": 474, "y": 1372, "w": 168, "h": 63},
            },
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox == {"x": 333, "y": 1080, "w": 422, "h": 66}

def test_same_as_original_prefers_ocr_body_caption_over_scene_text_labeled_subtitle():
    position, bbox, changed = choose_subtitle_position(
        44.74,
        45.1,
        [
            {
                "id": "caption_text",
                "start_time": 44.7,
                "end_time": 45.2,
                "region": "body",
                "text": "他家我选半天！",
                "confidence": 98.7,
                "source": "rapidocr_onnxruntime",
                "frame_count": 1,
                "bbox": {"x": 175, "y": 1026, "w": 312, "h": 47},
            },
            {
                "id": "shirt_text",
                "start_time": 44.7,
                "end_time": 45.2,
                "region": "subtitle",
                "text": "REBELLIOUS NFERNL.",
                "confidence": 85.8,
                "source": "rapidocr_onnxruntime",
                "frame_count": 1,
                "bbox": {"x": 708, "y": 1094, "w": 319, "h": 60},
            },
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox == {"x": 175, "y": 1026, "w": 312, "h": 47}

def test_same_as_original_rejects_square_body_text_on_object():
    position, bbox, changed = choose_subtitle_position(
        65.37,
        65.77,
        [
            {
                "id": "object_text",
                "start_time": 65.0,
                "end_time": 67.0,
                "region": "body",
                "text": "墨菲定律",
                "confidence": 99.0,
                "source": "rapidocr_onnxruntime",
                "frame_count": 1,
                "bbox": {"x": 266, "y": 997, "w": 211, "h": 206},
            }
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox is None

def test_same_as_original_uses_nearby_subtitle_bbox_when_voice_timing_shifts(tmp_path):
    translated = tmp_path / "translated_segments.json"
    regions = tmp_path / "text_region_timeline.json"
    translated.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 1.22,
                        "end_time": 2.0,
                        "translated_text": "dong moi",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    regions.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "old_sub",
                        "start_time": 0.5,
                        "end_time": 1.1,
                        "region": "subtitle",
                        "bbox": {"x": 200, "y": 1420, "w": 680, "h": 90},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "nearby",
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(position="same_as_original", video_width=1080, video_height=1920),
    )

    assert result.lines[0].original_bbox == {"x": 200, "y": 1420, "w": 680, "h": 90}
    ass_text = Path(result.ass_path).read_text(encoding="utf-8-sig")
    assert "{\\an5\\pos(540,1465)}" in ass_text


def test_same_as_original_ignores_single_empty_visual_scene_box():
    position, bbox, changed = choose_subtitle_position(
        0.0,
        1.0,
        [
            {
                "id": "scene_text_on_paper",
                "start_time": 0.0,
                "end_time": 1.0,
                "region": "subtitle",
                "text": "",
                "frame_count": 1,
                "confidence": 80.0,
                "bbox": {"x": 170, "y": 560, "w": 320, "h": 54},
            }
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=576, video_height=1024),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox is None

def test_same_as_original_rejects_off_lane_empty_visual_box_when_subtitle_lane_is_stable(tmp_path):
    translated = tmp_path / "translated_segments.json"
    regions = tmp_path / "text_region_timeline.json"
    translated.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 10.0,
                        "end_time": 11.0,
                        "translated_text": "dong moi",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    stable_lane = [
        {
            "id": f"old_sub_{index}",
            "start_time": index * 2.0,
            "end_time": index * 2.0 + 1.0,
            "region": "subtitle",
            "text": "",
            "frame_count": 2,
            "confidence": 88.0,
            "bbox": {"x": 130, "y": 660, "w": 320, "h": 48},
        }
        for index in range(5)
    ]
    regions.write_text(
        json.dumps(
            {
                "timeline": stable_lane
                + [
                    {
                        "id": "scene_text_mid_frame",
                        "start_time": 10.0,
                        "end_time": 11.0,
                        "region": "subtitle",
                        "text": "",
                        "frame_count": 1,
                        "confidence": 72.0,
                        "bbox": {"x": 120, "y": 360, "w": 340, "h": 58},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "stable_lane",
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(position="same_as_original", video_width=576, video_height=1024),
    )

    assert result.lines[0].original_bbox is None

def test_same_as_original_rejects_document_text_above_stable_subtitle_lane(tmp_path):
    translated = tmp_path / "translated_segments.json"
    regions = tmp_path / "text_region_timeline.json"
    translated.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 1.0,
                        "end_time": 2.0,
                        "translated_text": "dong moi",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    stable_lane = [
        {
            "id": f"old_sub_{index}",
            "start_time": 3.0 + index * 3.0,
            "end_time": 5.0 + index * 3.0,
            "region": "subtitle",
            "text": "",
            "frame_count": 4,
            "confidence": 88.0,
            "bbox": {"x": 90 + index * 8, "y": 669, "w": 360, "h": 56},
        }
        for index in range(5)
    ]
    regions.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "document_text",
                        "start_time": 0.0,
                        "end_time": 3.12,
                        "region": "subtitle",
                        "text": "",
                        "frame_count": 10,
                        "confidence": 90.0,
                        "bbox": {"x": 124, "y": 618, "w": 286, "h": 43},
                    }
                ]
                + stable_lane
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "document_text",
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(position="same_as_original", video_width=576, video_height=1024),
    )

    assert result.lines[0].original_bbox is None

def test_same_as_original_accepts_single_ocr_text_subtitle_box():
    position, bbox, changed = choose_subtitle_position(
        2.0,
        3.0,
        [
            {
                "id": "ocr_subtitle",
                "start_time": 2.0,
                "end_time": 3.0,
                "region": "subtitle",
                "text": "bonjour",
                "frame_count": 1,
                "confidence": 91.0,
                "bbox": {"x": 150, "y": 640, "w": 300, "h": 48},
            }
        ],
        options=TargetSubtitleOptions(position="same_as_original", video_width=576, video_height=1024),
    )

    assert position == "same_as_original"
    assert changed is False
    assert bbox == {"x": 150, "y": 640, "w": 300, "h": 48}

def test_format_target_subtitle_text_limits_to_two_lines():
    text = "đây là một câu rất dài cần được tự xuống dòng để không tràn khỏi màn hình"

    formatted = format_target_subtitle_text(text, TargetSubtitleOptions(max_chars_per_line=14, max_lines=2))

    lines = formatted.splitlines()
    assert len(lines) <= 2
    assert all(len(line) <= 14 for line in lines)


def test_load_voice_and_text_region_timelines(tmp_path):
    voice = tmp_path / "voice.json"
    regions = tmp_path / "regions.json"
    voice.write_text(json.dumps({"segments": [{"id": "a", "start_time": 1, "end_time": 2}]}), encoding="utf-8")
    regions.write_text(
        json.dumps({"regions": [{"start_time": 0, "end_time": 1, "bbox": {"x": 1, "y": 2, "width": 3, "height": 4}}]}),
        encoding="utf-8",
    )

    assert load_voice_timeline(voice)["a"]["end_time"] == 2
    loaded_regions = load_text_region_timeline(regions)
    assert loaded_regions[0]["bbox"] == {"x": 1, "y": 2, "w": 3, "h": 4}


def test_choose_subtitle_position_respects_requested_bottom_when_clean():
    position, _bbox, changed = choose_subtitle_position(
        0,
        1,
        [],
        options=TargetSubtitleOptions(position="bottom"),
    )

    assert position == "bottom"
    assert changed is False


def test_target_subtitle_generator_extends_last_line_when_original_subtitle_tail_continues(tmp_path):
    translated = tmp_path / "translated_segments.json"
    regions = tmp_path / "text_region_timeline.json"
    translated.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0007",
                        "start_time": 15.23,
                        "end_time": 17.41,
                        "translated_text": "dong cuoi",
                        "original_text": "last line",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    regions.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "region_0014",
                        "start_time": 17.12,
                        "end_time": 20.12,
                        "region": "subtitle",
                        "bbox": {"x": 363, "y": 920, "w": 351, "h": 97},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = TargetSubtitleGenerator().generate(
        translated,
        tmp_path / "subs_tail",
        text_region_timeline_json=regions,
        options=TargetSubtitleOptions(video_width=1080, video_height=1920, position="auto"),
    )
    srt_text = Path(result.srt_path).read_text(encoding="utf-8")

    assert result.lines[0].end_time == 20.12
    assert "00:00:15,230 --> 00:00:20,120" in srt_text
    assert any("Mo rong phu de cuoi" in warning for warning in result.lines[0].warnings)
