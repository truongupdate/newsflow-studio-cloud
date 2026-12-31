from app.core.models.render import RenderConfig
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.subtitle_service import SubtitleService


def test_shift_split_merge_subtitles():
    service = SubtitleService()
    track = SubtitleTrack(segments=[SubtitleSegment(1000, 3000, "first"), SubtitleSegment(3500, 4500, "second")])

    shifted = service.shift_track(track, -500)
    assert shifted.segments[0].start_ms == 500

    split = service.split_segment(shifted, 0, 1500)
    assert len(split.segments) == 3
    assert split.segments[0].end_ms == 1500
    assert split.segments[1].start_ms == 1500

    merged = service.merge_segments(split, 0)
    assert len(merged.segments) == 2
    assert "first" in merged.segments[0].text


def test_srt_import_export_round_trip(tmp_path):
    service = SubtitleService()
    path = tmp_path / "subs.srt"
    track = SubtitleTrack(segments=[SubtitleSegment(0, 1200, "hello", translation="xin chao")])

    service.export_srt(track, str(path), use_translation=True)
    loaded = service.import_srt(str(path))

    assert loaded.segments[0].start_ms == 0
    assert loaded.segments[0].end_ms == 1200
    assert loaded.segments[0].text == "xin chao"


def test_export_overlay_ass_uses_render_style_and_text(tmp_path):
    service = SubtitleService()
    path = tmp_path / "overlay.ass"
    track = SubtitleTrack(
        segments=[
            SubtitleSegment(0, 1200, "原文", translation="Phu de tieng Viet"),
        ]
    )
    render = RenderConfig.final(str(path))
    render.subtitle_font = "Arial"
    render.subtitle_outline = 0.0
    render.subtitle_shadow = 0.0
    render.subtitle_margin_bottom = 64
    render.subtitle_position_mode = "bottom"
    render.subtitle_box_opacity = 168

    service.export_overlay_ass(track, str(path), video_width=1024, video_height=576, render=render)
    text = path.read_text(encoding="utf-8-sig")
    style = service.resolve_style(1024, 576, render=render)

    assert "PlayResX: 1024" in text
    assert "Style: SubtitleText,Arial" in text
    assert "Style: SubtitleBand" in text
    assert "Dialogue: 0,0:00:00.00,0:00:01.20,SubtitleBand" in text
    assert "Dialogue: 1,0:00:00.00,0:00:01.20,SubtitleText" in text
    assert "Phu de tieng Viet" in text
    assert "\\blur5.0" in text
    assert style["outline"] > 0
    assert style["shadow"] > 0
    assert style["box_opacity"] <= 108
    assert style["box_x"] > 0


def test_resolve_style_keeps_narrow_portrait_subtitles_inside_canvas():
    service = SubtitleService()

    style = service.resolve_style(576, 1024)

    assert style["font_size"] < 54
    assert style["margin_lr"] < 70
    assert style["box_x"] >= 0
    assert style["box_width"] <= 576 - style["margin_lr"] * 2


def test_subtitle_service_exports_vtt_and_bilingual_json(tmp_path):
    service = SubtitleService()
    track = SubtitleTrack(
        language="vi",
        segments=[
            SubtitleSegment(0, 1200, "Hello", "Xin chao"),
            SubtitleSegment(1500, 2600, "Bye", "Tam biet"),
        ],
    )
    vtt_path = tmp_path / "translated.vtt"
    json_path = tmp_path / "bilingual.json"

    service.export_file(track, str(vtt_path), use_translation=True)
    service.export_file(track, str(json_path), use_translation=True)

    vtt_text = vtt_path.read_text(encoding="utf-8")
    assert "WEBVTT" in vtt_text
    assert "00:00:00.000 --> 00:00:01.200" in vtt_text
    imported = service.import_file(str(json_path))
    assert imported.segments[0].text == "Hello"
    assert imported.segments[0].translation == "Xin chao"


def test_subtitle_service_normalizes_stt_track_for_export(tmp_path):
    service = SubtitleService()
    track = SubtitleTrack(
        language="en",
        segments=[
            SubtitleSegment(900, 1100, "short subtitle"),
            SubtitleSegment(
                0,
                5200,
                "this is a long subtitle segment that should be split into smaller readable chunks",
            ),
            SubtitleSegment(1000, 1300, "overlap fixed"),
        ],
    )

    normalized = service.normalize_after_stt(
        track,
        min_duration_ms=500,
        max_duration_ms=2000,
        min_gap_ms=20,
        max_chars_per_line=22,
    )
    for previous, current in zip(normalized.segments, normalized.segments[1:], strict=False):
        assert current.start_ms >= previous.end_ms + 20
    assert len(normalized.segments) > len(track.segments)
    assert all(500 <= segment.end_ms - segment.start_ms <= 2000 for segment in normalized.segments)
    assert all(len(part) <= 22 for segment in normalized.segments for part in segment.text.splitlines())

    path = tmp_path / "normalized.srt"
    service.export_srt(track, str(path))
    exported = service.import_srt(str(path))

    for previous, current in zip(exported.segments, exported.segments[1:], strict=False):
        assert current.start_ms >= previous.end_ms
