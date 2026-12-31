from __future__ import annotations

from pathlib import Path

from app.core.ocr_text_detector import TextBBox
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.subtitle_overlay import (
    SubtitleOverlayOptions,
    SubtitleOverlayRenderer,
    _compact_many_clean_regions,
    _compact_regions_for_fast_render,
    filter_final_render_text_regions,
)
from app.core.text_remover import TextRemovalRegion


def test_subtitle_overlay_command_does_not_draw_blind_bottom_cover(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(cover_bottom_percent=0.2, cover_opacity=0.7, preview_seconds=5),
    )
    command_text = " ".join(command)

    assert "drawbox=" not in command_text
    assert "subtitles=" in command_text
    assert "-t" in command and "5" in command


def test_subtitle_overlay_command_can_mix_voice(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    voice = tmp_path / "voice.mp3"
    output = tmp_path / "output.mp4"
    for path in (video, subtitle, voice):
        Path(path).write_bytes(b"placeholder")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        voice_path=str(voice),
        options=SubtitleOverlayOptions(original_audio_volume=0.1),
    )
    command_text = " ".join(command)

    assert "amix=inputs=2" in command_text
    assert "duration=first" in command_text
    assert "normalize=0" in command_text
    assert "dynaudnorm=f=120:g=7:p=0.82" in command_text
    assert "alimiter=limit=0.82:level=disabled" in command_text
    assert "volume=0.100" in command_text
    assert "volume=1.050" in command_text
    assert str(voice) in command


def test_subtitle_overlay_command_uses_sidechain_ducking_for_voice(tmp_path):
    video = tmp_path / "input.mp4"
    voice = tmp_path / "voice.wav"
    output = tmp_path / "output.mp4"
    for path in (video, voice):
        Path(path).write_bytes(b"placeholder")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        voice_path=str(voice),
        options=SubtitleOverlayOptions(original_audio_volume=0.82, voice_volume=1.2),
    )
    command_text = " ".join(command)

    assert "asplit=2[voicemix][voiceduck]" in command_text
    assert "sidechaincompress=threshold=0.015:ratio=10" in command_text
    assert "[origduck][voicemix]amix=inputs=2" in command_text
    assert "volume=0.820" in command_text
    assert "volume=1.200" in command_text


def test_subtitle_overlay_command_can_resize_to_vertical(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(target_width=1080, target_height=1920, render_speed="fast"),
    )
    command_text = " ".join(command)

    assert "scale=1080:1920:force_original_aspect_ratio=increase" in command_text
    assert "crop=1080:1920" in command_text
    assert "pad=1080:1920" not in command_text
    assert "-preset" in command
    assert "veryfast" in command


def test_subtitle_overlay_command_can_crop_source_bottom_before_vertical_resize(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            target_width=1080,
            target_height=1920,
            source_crop_bottom_percent=0.47,
        ),
    )
    command_text = " ".join(command)

    assert "crop=iw:trunc(ih*0.5300/2)*2:0:0" in command_text
    assert "crop=1080:1920" in command_text
    assert command_text.index("crop=iw:trunc") < command_text.index("scale=1080:1920")


def test_subtitle_overlay_command_can_use_portrait_blur_background_layout(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            target_width=1080,
            target_height=1920,
            source_crop_bottom_percent=0.16,
            portrait_blur_background=True,
            post_clean_regions=[
                SubtitleCleanOptions(
                    x=200,
                    y=500,
                    width=720,
                    height=460,
                    blur_enabled=True,
                    blur_strength=26,
                    start_time=0.0,
                    end_time=3.2,
                )
            ],
        ),
    )
    command_text = " ".join(command)

    assert "split=2[pbgsrc][pfgsrc]" in command_text
    assert "boxblur=luma_radius=28" in command_text
    assert "crop=iw:trunc(ih*0.8400/2)*2:0:0" in command_text
    assert "scale=1350:-2" in command_text
    assert "overlay=0:210" in command_text
    assert "setsar=1[pcomp]" in command_text
    assert "postmask0" in command_text
    assert ":enable='between(t,0.000,3.200)'" in command_text
    assert "trim=start=0.000:end=3.200" not in command_text
    assert command_text.index("overlay=0:210") < command_text.index("subtitles=")
    assert command_text.index("postmask0blur") < command_text.index("subtitles=")


def test_subtitle_overlay_command_prefers_precise_blur_regions_over_bottom_cover(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            cover_old_subtitle=True,
            extra_clean_regions=[
                SubtitleCleanOptions(
                    x=120,
                    y=80,
                    width=260,
                    height=72,
                    blur_enabled=True,
                    blur_strength=14,
                    start_time=0.0,
                    end_time=1.25,
                )
            ],
        ),
    )
    command_text = " ".join(command)

    assert "boxblur=luma_radius=14" in command_text
    assert "overlay=120:80" in command_text
    assert ":enable='between(t,0.000,1.250)'" in command_text
    assert "drawbox=x=0:y=ih*" not in command_text


def test_subtitle_overlay_skips_untimed_extra_clean_regions(tmp_path):
    video = tmp_path / "input.mp4"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        options=SubtitleOverlayOptions(
            burn_subtitle=False,
            extra_clean_regions=[
                SubtitleCleanOptions(x=120, y=80, width=260, height=72, blur_enabled=True, blur_strength=14)
            ],
        ),
    )
    command_text = " ".join(command)

    assert "ocrmask0" not in command_text
    assert "overlay=120:80" not in command_text
    assert "boxblur=luma_radius=14" not in command_text


def test_subtitle_overlay_caps_boxblur_radius_for_tight_regions(tmp_path):
    video = tmp_path / "input.mp4"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        options=SubtitleOverlayOptions(
            burn_subtitle=False,
            extra_clean_regions=[
                SubtitleCleanOptions(
                    x=197,
                    y=618,
                    width=327,
                    height=49,
                    blur_enabled=True,
                    blur_strength=30,
                    start_time=2.0,
                    end_time=3.0,
                )
            ],
        ),
    )
    command_text = " ".join(command)

    assert "crop=327:49:197:618,boxblur=luma_radius=24" in command_text
    assert "chroma_radius=12" in command_text


def test_compact_regions_for_fast_render_does_not_collapse_sparse_subtitle_lane():
    regions = [
        SubtitleCleanOptions(
            x=219,
            y=705,
            width=391,
            height=128,
            blur_enabled=True,
            blur_strength=30,
            start_time=float(index * 4),
            end_time=float(index * 4 + 1),
        )
        for index in range(13)
    ]

    compacted = _compact_regions_for_fast_render(regions)

    assert len(compacted) == len(regions)
    assert max(region.end_time - region.start_time for region in compacted) <= 1.0


def test_subtitle_overlay_cover_only_without_precise_regions_maps_raw_video_stream(tmp_path):
    video = tmp_path / "input.mp4"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        options=SubtitleOverlayOptions(
            burn_subtitle=False,
            cover_old_subtitle=True,
            preview_seconds=3,
        ),
    )

    assert "-filter_complex" not in command
    video_map_index = command.index("-map") + 1
    assert command[video_map_index] == "0:v:0"


def test_compact_many_clean_regions_keeps_temporally_separate_boxes_precise():
    regions = [
        SubtitleCleanOptions(x=180, y=1260, width=420, height=92, blur_enabled=True, start_time=0.0, end_time=1.0),
        SubtitleCleanOptions(x=210, y=1264, width=380, height=88, blur_enabled=True, start_time=7.0, end_time=8.0),
        SubtitleCleanOptions(x=190, y=1262, width=430, height=90, blur_enabled=True, start_time=14.0, end_time=15.0),
        SubtitleCleanOptions(x=205, y=1261, width=390, height=86, blur_enabled=True, start_time=21.0, end_time=22.0),
    ]

    compacted = _compact_many_clean_regions(regions)

    assert len(compacted) == len(regions)
    assert max(region.end_time - region.start_time for region in compacted) <= 1.1


def test_compact_many_clean_regions_builds_short_timed_subtitle_bands_for_many_boxes():
    regions = [
        SubtitleCleanOptions(
            x=160 + (index % 3) * 45,
            y=1240 + (index % 2) * 34,
            width=520,
            height=112,
            blur_enabled=True,
            start_time=index * 2.0,
            end_time=index * 2.0 + 1.6,
        )
        for index in range(12)
    ]

    compacted = _compact_many_clean_regions(regions)

    assert len(compacted) == len(regions)
    assert max(region.end_time - region.start_time for region in compacted) <= 1.7
    assert max(region.height for region in compacted) <= 240
    assert all(region.blur_enabled and not region.box_enabled for region in compacted)


def test_compact_many_clean_regions_preserves_strong_blur_for_overlapping_hardsub_boxes():
    regions = [
        SubtitleCleanOptions(
            x=41,
            y=899,
            width=631,
            height=130,
            blur_enabled=True,
            blur_strength=30,
            start_time=1.97,
            end_time=4.27,
        ),
        SubtitleCleanOptions(
            x=116,
            y=900,
            width=492,
            height=168,
            blur_enabled=True,
            blur_strength=30,
            start_time=3.5,
            end_time=5.8,
        ),
        SubtitleCleanOptions(
            x=121,
            y=900,
            width=469,
            height=168,
            blur_enabled=True,
            blur_strength=30,
            start_time=9.97,
            end_time=12.27,
        ),
        SubtitleCleanOptions(
            x=120,
            y=900,
            width=470,
            height=168,
            blur_enabled=True,
            blur_strength=30,
            start_time=11.5,
            end_time=13.8,
        ),
    ]

    compacted = _compact_many_clean_regions(regions)

    assert len(compacted) == 2
    assert all(region.blur_strength >= 24 for region in compacted)
    assert compacted[0].start_time == 1.97
    assert compacted[0].end_time == 5.8


def test_subtitle_overlay_uses_boxblur_for_many_blur_regions(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            extra_clean_regions=[
                SubtitleCleanOptions(
                    x=160 + (index % 3) * 45,
                    y=1240 + (index % 2) * 34,
                    width=520,
                    height=112,
                    blur_enabled=True,
                    start_time=index * 2.0,
                    end_time=index * 2.0 + 1.6,
                )
                for index in range(12)
            ],
        ),
    )
    command_text = " ".join(command)

    assert "delogo=x=" not in command_text
    assert "drawbox=x=" not in command_text
    assert "boxblur=luma_radius" in command_text
    assert "overlay=" in command_text


def test_subtitle_overlay_collapses_many_same_lane_blurs_for_fast_render(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            render_speed="balanced",
            extra_clean_regions=[
                SubtitleCleanOptions(
                    x=74 + (index % 5) * 32,
                    y=599 + (index % 2) * 8,
                    width=360 + (index % 4) * 45,
                    height=87,
                    blur_enabled=True,
                    blur_strength=18,
                    start_time=max(0.0, index * 1.9 - 0.3),
                    end_time=index * 1.9 + 2.8,
                )
                for index in range(16)
            ],
        ),
    )
    command_text = " ".join(command)

    assert command_text.count("boxblur=luma_radius") <= 2
    assert "ocrmask15" not in command_text
    assert "enable='between(t,0.000" in command_text


def test_subtitle_overlay_shares_single_blur_pass_for_many_distinct_lane_regions(tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")

    # Regions in distinct lanes/time windows that do NOT lane-collapse. Without
    # the shared-blur graph this becomes N separate boxblur passes that crawl at
    # ~0.01x realtime. The shared-blur path must keep it to a single blur pass.
    command = SubtitleOverlayRenderer("ffmpeg").build_command(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(
            render_speed="fast",
            extra_clean_regions=[
                SubtitleCleanOptions(
                    x=80 + (index % 3) * 250,
                    y=80 + (index % 6) * 80,
                    width=300,
                    height=60,
                    blur_enabled=True,
                    blur_strength=20,
                    start_time=index * 0.5,
                    end_time=index * 0.5 + 0.3,
                )
                for index in range(18)
            ],
        ),
    )
    command_text = " ".join(command)

    # A single full-frame blur pass shared across every region.
    assert command_text.count("boxblur=luma_radius") == 1
    assert "split=18" in command_text
    # Each region still composited only during its own timeline window.
    assert command_text.count("enable='between(t,") == 18


def test_subtitle_overlay_retries_cpu_when_gpu_encoder_opens_but_fails(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    subtitle = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    video.write_bytes(b"placeholder")
    subtitle.write_text("[Script Info]\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run_command(self, command, *, cancel_event=None, on_log=None):
        del self, cancel_event, on_log
        calls.append(command)
        if len(calls) == 1:
            raise RuntimeError("[h264_nvenc] Could not open encoder before EOF")
        return str(output)

    monkeypatch.setattr("app.core.subtitle_overlay.ffmpeg_encoder_available", lambda ffmpeg_path, encoder: True)
    monkeypatch.setattr(SubtitleOverlayRenderer, "_run_render_command", fake_run_command, raising=False)

    result = SubtitleOverlayRenderer("ffmpeg").render(
        str(video),
        str(output),
        subtitle_path=str(subtitle),
        options=SubtitleOverlayOptions(encoder="h264_nvenc", render_speed="fast"),
    )

    assert result == str(output)
    assert len(calls) == 2
    assert "-c:v" in calls[0] and calls[0][calls[0].index("-c:v") + 1] == "h264_nvenc"
    assert "-c:v" in calls[1] and calls[1][calls[1].index("-c:v") + 1] == "libx264"


def test_compact_many_clean_regions_caps_huge_region_sets_with_fast_drawbox_bands():
    regions = [
        SubtitleCleanOptions(
            x=80 + (index % 7) * 90,
            y=1200 + (index % 3) * 28,
            width=420,
            height=96,
            blur_enabled=True,
            start_time=index * 1.8,
            end_time=index * 1.8 + 1.2,
        )
        for index in range(120)
    ]

    compacted = _compact_many_clean_regions(regions)

    assert len(compacted) <= 48
    assert all(region.box_enabled and not region.blur_enabled for region in compacted)
    assert all(region.box_opacity <= 50 for region in compacted)
    assert max(region.height for region in compacted) <= 200


def test_compact_many_clean_regions_keeps_dense_short_form_subtitle_lane_precise():
    regions = [
        SubtitleCleanOptions(
            x=190 + (index % 4) * 32,
            y=1260 + (index % 2) * 26,
            width=560,
            height=92,
            blur_enabled=True,
            blur_strength=22,
            start_time=index * 0.72,
            end_time=index * 0.72 + 0.55,
        )
        for index in range(84)
    ]

    compacted = _compact_many_clean_regions(regions)

    assert len(compacted) >= 70
    assert all(region.blur_enabled and not region.box_enabled for region in compacted)
    assert max(region.end_time - region.start_time for region in compacted) <= 0.75


def test_filter_final_render_text_regions_keeps_visual_fallback_regions_across_lanes():
    raw_regions = [
        (0.0, 2.12, "watermark_center", 105, 1043, 285, 113),
        (0.12, 2.12, "subtitle", 115, 699, 116, 91),
        (0.12, 2.12, "subtitle", 65, 970, 155, 67),
        (1.12, 5.12, "subtitle", 414, 902, 129, 70),
        (2.12, 4.12, "watermark_center", 446, 1084, 190, 98),
        (2.12, 4.12, "watermark_right", 436, 991, 200, 191),
        (4.12, 6.12, "watermark_center", 277, 967, 248, 134),
        (6.12, 8.12, "watermark_center", 508, 983, 153, 105),
        (7.12, 10.12, "subtitle", 452, 890, 126, 69),
        (9.12, 11.12, "subtitle", 497, 930, 203, 104),
        (13.12, 16.12, "subtitle", 271, 609, 178, 78),
        (17.12, 19.12, "subtitle", 254, 603, 211, 81),
    ]
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=75,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=720, canvas_height=1280, max_regions=120)
    boxes = {(item.region, item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h) for item in filtered}

    assert len(filtered) >= 10
    assert ("subtitle", 271, 609, 178, 78) in boxes
    assert ("subtitle", 254, 603, 211, 81) in boxes
    assert any(item.region == "watermark_center" for item in filtered)

def test_filter_final_render_text_regions_keeps_time_covered_vertical_subtitle_timeline():
    raw_regions = []
    for band_index, center_y in enumerate([460, 540, 620, 700, 780]):
        for item_index in range(2):
            raw_regions.append(
                (
                    0.0,
                    60.47,
                    "subtitle",
                    60 + item_index * 42,
                    center_y - 30,
                    330 + band_index * 12,
                    60,
                )
            )
    raw_regions.extend(
        [
            (0.95, 3.25, "watermark_center", 39, 778, 210, 83),
            (5.57, 7.87, "watermark_right", 399, 821, 177, 71),
        ]
    )
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=82,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=576, canvas_height=1024, max_regions=120)

    assert len(filtered) >= 6
    assert any(item.bbox.y == 510 for item in filtered)
    assert any(item.bbox.y == 670 for item in filtered)

def test_filter_final_render_text_regions_keeps_short_clip_visual_subtitle_timeline_with_watermarks():
    raw_regions = [
        (2.31, 4.31, "subtitle", 67, 1026, 401, 55, 76.093),
        (2.31, 4.31, "watermark_center", 655, 1486, 121, 66, 74.583),
        (2.31, 4.31, "watermark_center", 627, 1560, 353, 75, 59.289),
        (2.31, 4.31, "watermark_center", 373, 1581, 202, 68, 63.127),
        (2.31, 4.31, "watermark_right", 655, 1486, 121, 66, 79.907),
        (2.31, 4.31, "watermark_right", 627, 1554, 192, 81, 68.415),
        (6.6, 9.69, "subtitle", 346, 1278, 444, 49, 88.984),
        (6.6, 9.69, "subtitle", 135, 1308, 80, 62, 84.772),
        (6.6, 9.69, "subtitle", 469, 1308, 83, 62, 88.03),
        (5.5, 7.5, "watermark_center", 509, 1522, 112, 66, 69.601),
        (6.6, 9.69, "subtitle", 285, 967, 126, 82, 57.479),
        (6.6, 9.69, "subtitle", 442, 967, 111, 82, 61.266),
        (6.6, 9.69, "subtitle", 733, 967, 117, 82, 60.257),
        (6.5, 10.62, "watermark_center", 376, 1486, 532, 122, 87.025),
        (6.5, 10.62, "watermark_right", 615, 1486, 293, 117, 88.015),
        (6.6, 9.69, "subtitle", 60, 1418, 983, 104, 94.0),
        (7.06, 10.62, "watermark_center", 842, 1486, 122, 71, 94.0),
        (7.06, 10.62, "watermark_right", 842, 1486, 122, 71, 94.0),
        (16.047, 18.047, "subtitle", 478, 626, 421, 61, 88.84),
        (16.047, 18.047, "subtitle", 0, 1208, 100, 75, 67.871),
        (16.047, 18.047, "subtitle", 620, 1208, 107, 75, 65.798),
        (16.047, 18.047, "subtitle", 766, 1222, 85, 61, 59.396),
        (16.047, 18.047, "watermark_right", 598, 1530, 400, 95, 58.04),
    ]
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=confidence,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h, confidence in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=1080, canvas_height=1920, max_regions=120)
    boxes = {(item.region, item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h) for item in filtered}

    assert len(filtered) >= 10
    assert ("subtitle", 67, 1026, 401, 55) in boxes
    assert ("subtitle", 346, 1278, 444, 49) in boxes
    assert any(item.region == "watermark_right" for item in filtered)

def test_filter_final_render_text_regions_prefers_dominant_center_subtitle_lane_over_lower_false_positives():
    raw_regions = [
        (0.0, 1.89, "subtitle", 207, 679, 413, 58, 94.0),
        (2.1, 6.37, "subtitle", 153, 678, 411, 65, 94.0),
        (6.44, 10.53, "subtitle", 243, 679, 237, 58, 94.0),
        # A lower shirt/body false-positive that previously defined the global lane.
        (9.22, 12.99, "subtitle", 209, 812, 326, 62, 94.0),
        (16.9, 21.59, "subtitle", 236, 678, 328, 59, 94.0),
        (22.38, 25.69, "subtitle", 263, 678, 227, 58, 94.0),
        (26.07, 28.42, "subtitle", 279, 678, 163, 59, 85.483),
        # Lower false positives in the same time window as the real subtitle.
        (26.07, 28.42, "subtitle", 319, 770, 76, 69, 72.874),
        (26.07, 28.42, "subtitle", 375, 832, 123, 43, 71.922),
        (37.56, 45.79, "subtitle", 189, 675, 344, 67, 94.0),
        (37.56, 45.79, "subtitle", 176, 845, 129, 61, 65.563),
        (37.56, 45.79, "subtitle", 148, 810, 112, 76, 59.417),
        (37.56, 45.79, "subtitle", 477, 858, 101, 63, 66.763),
        (47.4, 49.35, "subtitle", 240, 678, 306, 60, 90.983),
        # Extra long-lived lower boxes reproduce the bad duration-only lane choice.
        (0.0, 4.0, "subtitle", 350, 835, 150, 70, 68.0),
        (4.1, 8.1, "subtitle", 180, 830, 145, 68, 67.0),
        (8.2, 12.2, "subtitle", 510, 830, 145, 68, 67.0),
        (12.3, 16.3, "subtitle", 190, 842, 150, 70, 68.0),
        (16.4, 20.4, "subtitle", 510, 842, 150, 70, 68.0),
        (20.5, 24.5, "subtitle", 180, 850, 145, 68, 67.0),
        (24.6, 28.6, "subtitle", 510, 850, 145, 68, 67.0),
    ]
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=confidence,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h, confidence in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=720, canvas_height=1280, max_regions=120)
    boxes = {(item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h) for item in filtered}

    assert (243, 679, 237, 58) in boxes
    assert (279, 678, 163, 59) in boxes
    assert (189, 675, 344, 67) in boxes
    assert (209, 812, 326, 62) not in boxes
    assert (319, 770, 76, 69) not in boxes
    assert (375, 832, 123, 43) not in boxes
    assert (176, 845, 129, 61) not in boxes

def test_filter_final_render_text_regions_drops_document_text_above_stable_subtitle_lane():
    raw_regions = [
        (0.0, 3.12, "subtitle", 124, 618, 286, 43),
        (0.87, 2.37, "watermark_center", 256, 871, 130, 56),
        (2.37, 6.12, "subtitle", 90, 669, 401, 56),
        (5.37, 9.12, "subtitle", 128, 669, 328, 56),
        (8.37, 12.12, "subtitle", 181, 638, 224, 57),
        (14.37, 18.12, "subtitle", 164, 636, 349, 64),
        (18.87, 22.62, "subtitle", 123, 640, 309, 71),
    ]
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=88,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=576, canvas_height=1024, max_regions=120)
    boxes = {(item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h) for item in filtered}

    assert (124, 618, 286, 43) not in boxes
    assert (256, 871, 130, 56) not in boxes
    assert (90, 669, 401, 56) in boxes
    assert (123, 640, 309, 71) in boxes

def test_filter_final_render_text_regions_drops_off_lane_boxes_when_center_lane_is_stable():
    raw_regions = [
        (0.0, 3.69, "subtitle", 0, 333, 69, 70),
        (0.0, 3.69, "subtitle", 177, 333, 161, 70),
        (0.0, 3.69, "subtitle", 150, 563, 279, 44),
        (0.0, 3.69, "subtitle", 411, 638, 115, 61),
        (0.0, 5.05, "subtitle", 157, 563, 266, 45),
        (7.06, 10.87, "subtitle", 168, 563, 246, 45),
        (11.16, 14.49, "subtitle", 228, 563, 123, 44),
        (11.16, 17.79, "subtitle", 175, 563, 220, 45),
        (11.16, 17.79, "subtitle", 0, 674, 102, 41),
        (38.31, 45.48, "subtitle", 100, 563, 380, 45),
        (47.11, 50.50, "subtitle", 237, 563, 104, 45),
        (51.44, 55.09, "subtitle", 141, 563, 293, 44),
        (35.32, 37.62, "watermark_right", 416, 780, 160, 70),
    ]
    regions = [
        TextRemovalRegion(
            start_time=start,
            end_time=end,
            bbox=TextBBox(x=x, y=y, w=w, h=h),
            confidence=82,
            text="",
            region=region,
        )
        for start, end, region, x, y, w, h in raw_regions
    ]

    filtered = filter_final_render_text_regions(regions, canvas_width=576, canvas_height=1024, max_regions=120)
    boxes = {(item.region, item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h) for item in filtered}

    assert ("subtitle", 150, 563, 279, 44) in boxes
    assert ("subtitle", 100, 563, 380, 45) in boxes
    assert ("subtitle", 411, 638, 115, 61) not in boxes
    assert ("subtitle", 0, 333, 69, 70) not in boxes
    assert ("subtitle", 0, 674, 102, 41) not in boxes
