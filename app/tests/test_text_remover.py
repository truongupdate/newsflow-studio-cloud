from __future__ import annotations

import json

from app.core.ocr_text_detector import TextBBox
from app.core.text_remover import (
    TextRemovalOptions,
    TextRemovalRegion,
    TimelineTextRemover,
    _blur_downscale_factor,
    _compact_regions_for_fast_blur,
    _is_safe_blur_region,
    _is_safe_text_removal_region,
    _regions_by_frame,
    load_text_regions_from_timeline,
    text_regions_to_clean_options,
)


def _region(
    start: float = 1.0,
    end: float = 2.5,
    x: int = 120,
    y: int = 300,
    w: int = 220,
    h: int = 44,
) -> TextRemovalRegion:
    return TextRemovalRegion(
        id="region_a",
        start_time=start,
        end_time=end,
        bbox=TextBBox(x=x, y=y, w=w, h=h),
        confidence=88.5,
        text="old text",
    )


def test_load_text_regions_from_timeline_accepts_timeline_and_width_height_keys(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_1",
                        "start_time": 0.5,
                        "end_time": 3.0,
                        "text": "abc",
                        "bbox": {"x": 10, "y": 20, "width": 100, "height": 30},
                        "confidence": 91,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = load_text_regions_from_timeline(path)

    assert len(regions) == 1
    assert regions[0].id == "subtitle_1"
    assert regions[0].bbox.to_dict() == {"x": 10, "y": 20, "w": 100, "h": 30}


def test_text_regions_to_clean_options_keeps_timing_for_final_render(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_1",
                        "start_time": 0.5,
                        "end_time": 3.0,
                        "bbox": {"x": 10, "y": 20, "w": 100, "h": 30},
                        "confidence": 91,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=640,
        canvas_height=360,
        padding=8,
        blur_strength=34,
    )

    assert len(regions) == 1
    assert regions[0].start_time == 0.5
    assert regions[0].end_time == 3.0
    assert regions[0].blur_strength == 32
    assert regions[0].x == 2
    assert regions[0].y == 12


def test_text_regions_to_clean_options_expands_subtitle_lane_bbox_enough_to_hide_outline(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_band",
                        "start_time": 0.0,
                        "end_time": 2.0,
                        "bbox": {"x": 127, "y": 600, "w": 460, "h": 98},
                        "confidence": 92,
                        "source": "visual_frame_text",
                        "region": "bottom",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=38,
    )

    assert len(regions) == 1
    assert regions[0].x <= 100
    assert regions[0].y <= 575
    assert regions[0].height >= 150
    assert regions[0].blur_strength == 32


def test_text_regions_to_clean_options_keeps_mid_screen_visual_subtitle_lane_tight(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_tail",
                        "start_time": 28.12,
                        "end_time": 31.12,
                        "bbox": {"x": 223, "y": 608, "w": 268, "h": 78},
                        "confidence": 89,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=38,
    )

    assert len(regions) == 1
    assert regions[0].x >= 190
    assert regions[0].width <= 340
    assert regions[0].height >= 130


def test_text_regions_to_clean_options_covers_left_stacked_visual_subtitle_union(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "left_stack",
                        "start_time": 3.12,
                        "end_time": 7.12,
                        "bbox": {"x": 36, "y": 731, "w": 314, "h": 98},
                        "bbox_union": {"x": 36, "y": 698, "w": 318, "h": 207},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=38,
    )

    assert len(regions) == 1
    assert regions[0].x == 0
    assert regions[0].y <= 675
    assert regions[0].width >= 400
    assert regions[0].height >= 340
    assert regions[0].y + regions[0].height >= 1020


def test_text_regions_to_clean_options_keeps_very_short_visual_quote_lane_tight(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "short_quote",
                        "start_time": 5.12,
                        "end_time": 8.12,
                        "bbox": {"x": 261, "y": 609, "w": 199, "h": 74},
                        "confidence": 83,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=38,
    )

    assert len(regions) == 1
    assert regions[0].x >= 220
    assert regions[0].width <= 330
    assert regions[0].height >= 120


def test_text_regions_to_clean_options_keeps_face_level_visual_subtitle_tight(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "face_level_subtitle",
                        "start_time": 0.0,
                        "end_time": 1.03,
                        "bbox": {"x": 183, "y": 603, "w": 355, "h": 78},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=2,
        blur_strength=30,
    )

    assert len(regions) == 1
    assert regions[0].x >= 175
    assert regions[0].width <= 370
    assert regions[0].height <= 90


def test_text_regions_to_clean_options_uses_dark_box_for_subtitle_box_mode(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_box",
                        "start_time": 0.1,
                        "end_time": 2.2,
                        "bbox": {"x": 243, "y": 716, "w": 341, "h": 103},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=2,
        blur_strength=30,
        mode="subtitle_box",
        box_opacity=82,
    )

    assert len(regions) == 1
    assert regions[0].box_enabled is True
    assert regions[0].blur_enabled is False
    assert regions[0].box_opacity == 82


def test_text_regions_to_clean_options_merges_adjacent_subtitle_box_regions(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "subtitle_box_1",
                        "start_time": 0.0,
                        "end_time": 1.2,
                        "bbox": {"x": 243, "y": 716, "w": 341, "h": 103},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    },
                    {
                        "id": "subtitle_box_2",
                        "start_time": 1.8,
                        "end_time": 3.1,
                        "bbox": {"x": 243, "y": 716, "w": 341, "h": 103},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    },
                    {
                        "id": "subtitle_box_3",
                        "start_time": 3.7,
                        "end_time": 5.0,
                        "bbox": {"x": 243, "y": 716, "w": 341, "h": 103},
                        "confidence": 94,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=2,
        blur_strength=30,
        mode="subtitle_box",
        box_opacity=82,
    )

    assert len(regions) == 1
    assert regions[0].box_enabled is True
    assert regions[0].start_time == 0.0
    assert regions[0].end_time == 5.0


def test_text_regions_to_clean_options_keeps_wide_low_visual_subtitle_lane(tmp_path):
    path = tmp_path / "timeline.json"
    path.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "wide_low_subtitle",
                        "start_time": 1.97,
                        "end_time": 4.27,
                        "bbox": {"x": 69, "y": 924, "w": 575, "h": 72},
                        "confidence": 89,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    },
                    {
                        "id": "two_line_low_subtitle",
                        "start_time": 30.97,
                        "end_time": 33.27,
                        "bbox": {"x": 97, "y": 925, "w": 498, "h": 110},
                        "confidence": 91,
                        "source": "visual_frame_text",
                        "region": "subtitle",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    regions = text_regions_to_clean_options(
        path,
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=30,
    )

    assert len(regions) == 2
    assert regions[0].x <= 45
    assert regions[0].width >= 620
    assert regions[1].height >= 160


def test_blur_command_uses_timed_crop_overlay_and_audio_mapping(tmp_path):
    remover = TimelineTextRemover(ffmpeg_path="ffmpeg-test")
    output = tmp_path / "out.mp4"

    command = remover.build_command(
        "input.mp4",
        str(output),
        regions=[_region()],
        mode="blur",
        options=TextRemovalOptions(blur_strength=18).normalized(),
    )
    command_text = " ".join(command)

    assert "crop=220:44:120:300" in command_text
    assert "boxblur=luma_radius=18" in command_text
    assert "overlay=120:300:enable='between(t,1.000,2.500)'" in command_text
    assert "-map [vout] -map 0:a?" in command_text
    assert str(output) in command


def test_box_command_uses_timed_drawbox_with_alpha(tmp_path):
    remover = TimelineTextRemover(ffmpeg_path="ffmpeg-test")

    command = remover.build_command(
        "input.mp4",
        str(tmp_path / "out.mp4"),
        regions=[_region()],
        mode="box",
        options=TextRemovalOptions(mode="box", box_color="#112233", box_opacity=0.55).normalized(),
    )
    command_text = " ".join(command)

    assert "drawbox=x=120:y=300:w=220:h=44" in command_text
    assert "color=0x112233@0.550:t=fill" in command_text
    assert "enable='between(t,1.000,2.500)'" in command_text


def test_remove_regions_clamps_padding_and_falls_back_from_inpaint(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"fake video content" * 4)
    commands: list[list[str]] = []
    logs: list[str] = []

    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.run_command",
        lambda self, args, **kwargs: commands.append(args) or 0,
    )

    result = TimelineTextRemover(ffmpeg_path="ffmpeg-test").remove_regions(
        str(video),
        [_region(x=2, y=3, w=20, h=10)],
        str(output),
        canvas_width=100,
        canvas_height=60,
        options=TextRemovalOptions(mode="inpaint", padding=20, blur_strength=50),
        on_log=logs.append,
    )
    command_text = " ".join(commands[0])

    assert not result.skipped
    assert result.mode_requested == "inpaint"
    assert result.mode_used == "blur"
    assert result.warnings
    assert "fallback sang FFmpeg blur" in logs[0]
    assert "crop=42:33:0:0" in command_text
    assert "overlay=0:0:enable='between(t,1.000,2.500)'" in command_text


def test_blur_box_alias_uses_timed_drawbox(tmp_path):
    remover = TimelineTextRemover(ffmpeg_path="ffmpeg-test")

    command = remover.build_command(
        "input.mp4",
        str(tmp_path / "out.mp4"),
        regions=[_region()],
        mode=TextRemovalOptions(mode="blur_box").normalized().mode,
        options=TextRemovalOptions(mode="blur_box", box_opacity=0.88).normalized(),
    )
    command_text = " ".join(command)

    assert "drawbox=x=120:y=300:w=220:h=44" in command_text
    assert "color=black@0.880:t=fill" in command_text


def test_regions_by_frame_indexes_active_ranges():
    first = _region(start=1.0, end=1.5)
    second = _region(start=2.0, end=2.0)

    frame_map = _regions_by_frame([first, second], fps=10.0, frame_count=30)

    assert first in frame_map[10]
    assert first in frame_map[15]
    assert second in frame_map[20]
    assert 9 not in frame_map


def test_blur_downscale_factor_only_downscales_large_patches():
    assert _blur_downscale_factor(200, 100) == 1.0
    assert _blur_downscale_factor(240, 110) == 0.5
    assert _blur_downscale_factor(800, 100) == 0.32
    assert _blur_downscale_factor(1280, 200) == 0.18


def test_safe_blur_region_rejects_full_frame_like_boxes():
    huge = _region(x=0, y=20, w=576, h=770)
    normal = _region(x=40, y=700, w=260, h=110)
    wide_tall = _region(x=30, y=520, w=520, h=180)

    assert _is_safe_blur_region(huge, canvas_width=576, canvas_height=1024) is False
    assert _is_safe_blur_region(wide_tall, canvas_width=576, canvas_height=1024) is False
    assert _is_safe_blur_region(normal, canvas_width=576, canvas_height=1024) is True
    visual_huge = _region(x=26, y=341, w=322, h=180, start=1, end=2)
    visual_huge.text = ""
    assert _is_safe_text_removal_region(visual_huge, canvas_width=576, canvas_height=1024) is False
    assert (
        _is_safe_text_removal_region(
            _region(x=80, y=820, w=400, h=58, start=1, end=2), canvas_width=576, canvas_height=1024
        )
        is True
    )


def test_fast_blur_compaction_does_not_merge_separate_subtitle_times():
    regions = [
        _region(start=0.0, end=1.0, x=180, y=1260, w=420, h=92),
        _region(start=7.0, end=8.0, x=210, y=1264, w=380, h=88),
        _region(start=14.0, end=15.0, x=190, y=1262, w=430, h=90),
        _region(start=21.0, end=22.0, x=205, y=1261, w=390, h=86),
    ]
    for region in regions:
        region.text = ""

    compacted = _compact_regions_for_fast_blur(
        regions,
        canvas_width=1080,
        canvas_height=1920,
        max_regions=3,
    )

    assert len(compacted) == 3
    assert max(region.end_time - region.start_time for region in compacted) <= 1.1


def test_remove_regions_with_empty_timeline_copies_input_and_warns(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"fake video content" * 4)
    commands: list[list[str]] = []
    logs: list[str] = []

    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.run_command",
        lambda self, args, **kwargs: commands.append(args) or 0,
    )

    result = TimelineTextRemover(ffmpeg_path="ffmpeg-test").remove_regions(
        str(video),
        [],
        str(output),
        canvas_width=640,
        canvas_height=360,
        on_log=logs.append,
    )

    assert result.skipped
    assert result.region_count == 0
    assert commands[0][:4] == ["ffmpeg-test", "-y", "-hide_banner", "-i"]
    assert "-c" in commands[0] and "copy" in commands[0]
    assert any("bbox" in line for line in logs)
