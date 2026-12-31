import json
from pathlib import Path

from app.core.final_sync_renderer import (
    FinalRenderOptions,
    FinalSyncCheckOptions,
    FinalSyncRenderer,
    FinalSyncReport,
    load_subtitle_events,
)


class FakeFfmpeg:
    ffmpeg_path = "ffmpeg-test"

    def __init__(self, durations: dict[str, float] | None = None):
        self.durations = durations or {}
        self.commands: list[list[str]] = []

    def probe_duration(self, path):
        return self.durations.get(str(path), 10.0)

    def run_command(self, args, **kwargs):
        del kwargs
        self.commands.append(list(args))
        Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(args[-1]).write_bytes(b"rendered")
        return 0


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def test_check_before_render_reports_missing_voice_subtitle_and_unremoved_text(tmp_path):
    source = _touch(tmp_path / "source.mp4")
    final_audio = _touch(tmp_path / "final_audio.aac")
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "original_text": "hello"},
                {"id": "seg_0002", "start_time": 2, "end_time": 3, "duration": 1, "original_text": "world"},
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "translated_text": "xin chao"},
                {"id": "seg_0002", "start_time": 2, "end_time": 3, "duration": 1, "translated_text": "the gioi"},
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "final_duration": 1.4, "status": "ok"}
            ]
        },
    )
    srt = tmp_path / "subtitle_target.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nxin chao\n", encoding="utf-8")
    text_regions = _write_json(
        tmp_path / "text_region_timeline.json",
        {"timeline": [{"start_time": 0, "end_time": 1, "bbox": {"x": 10, "y": 300, "w": 120, "h": 30}}]},
    )

    report = FinalSyncRenderer(FakeFfmpeg()).check_before_render(
        source_video=str(source),
        processed_video=str(source),
        final_audio=str(final_audio),
        subtitle_srt=str(srt),
        transcript_segments_json=str(transcript),
        translated_segments_json=str(translated),
        voice_timeline_json=str(voice),
        text_region_timeline_json=str(text_regions),
        output_dir=tmp_path / "report",
    )

    assert report.counts["original_segment_count"] == 2
    assert report.counts["voice_segment_count"] == 1
    assert report.missing_voice_segment_ids == ["seg_0002"]
    assert report.missing_subtitle_segment_ids == ["seg_0002"]
    assert report.voice_longer_segment_ids == ["seg_0001"]
    assert report.unremoved_text_region_count == 1
    assert report.critical_error_count == 3
    assert Path(report.report_json_path).exists()
    assert Path(report.report_txt_path).read_text(encoding="utf-8")


def test_build_render_command_uses_presets_audio_and_subtitle_filter(tmp_path):
    processed = _touch(tmp_path / "processed.mp4")
    final_audio = _touch(tmp_path / "final_audio.aac")
    ass = tmp_path / "subtitle_target.ass"
    ass.write_text("[Script Info]\n", encoding="utf-8")
    output = tmp_path / "final.mp4"

    command = FinalSyncRenderer(FakeFfmpeg()).build_render_command(
        processed_video=str(processed),
        final_audio=str(final_audio),
        subtitle_ass=str(ass),
        output_video=str(output),
        source_duration=12.345,
        options=FinalRenderOptions(preset="chất lượng cao"),
    )

    joined = " ".join(command)
    assert command[0] == "ffmpeg-test"
    assert "-map 0:v:0 -map 1:a:0" in joined
    assert "-c:v libx264" in joined
    assert "-preset slow" in joined
    assert "-crf 18" in joined
    assert "-c:a aac" in joined
    assert "-b:a 192k" in joined
    assert "-t 12.345" in joined
    assert "subtitles=" in joined
    assert "-r" not in command


def test_render_final_writes_reports_and_checks_duration(tmp_path):
    source = _touch(tmp_path / "source.mp4")
    processed = _touch(tmp_path / "processed_blur.mp4")
    final_audio = _touch(tmp_path / "final_audio.aac")
    output = tmp_path / "final.mp4"
    ass = tmp_path / "subtitle_target.ass"
    ass.write_text(
        "\ufeff[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,TargetBottom,,0,0,0,,Xin chao\n",
        encoding="utf-8",
    )
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {"segments": [{"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "original_text": "hello"}]},
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "translated_text": "xin chao"}
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {"id": "seg_0001", "start_time": 0, "end_time": 1, "duration": 1, "final_duration": 1, "status": "ok"}
            ]
        },
    )
    fake = FakeFfmpeg({str(source): 10.0, str(output): 10.0})

    result = FinalSyncRenderer(fake).render_final(
        source_video=str(source),
        processed_video=str(processed),
        final_audio=str(final_audio),
        subtitle_ass=str(ass),
        output_video=str(output),
        transcript_segments_json=str(transcript),
        translated_segments_json=str(translated),
        voice_timeline_json=str(voice),
        report_dir=tmp_path / "report",
        check_options=FinalSyncCheckOptions(require_text_removed=True),
        render_options=FinalRenderOptions(preset="nhanh"),
    )

    assert result.exit_code == 0
    assert result.duration_match is True
    assert fake.commands
    assert Path(result.report_json_path).exists()
    payload = json.loads(Path(result.report_json_path).read_text(encoding="utf-8"))
    assert payload["post_render"]["duration_match"] is True
    assert payload["render_preset"] == "fast"


def test_update_after_render_flags_duration_mismatch(tmp_path):
    source = _touch(tmp_path / "source.mp4")
    output = _touch(tmp_path / "final.mp4")
    report = FinalSyncReport(
        generated_at="now",
        source_video=str(source),
        processed_video=str(source),
        final_audio="",
        subtitle_ass="",
        subtitle_srt="",
        transcript_segments_json="",
        translated_segments_json="",
        voice_timeline_json="",
        text_region_timeline_json="",
    )
    fake = FakeFfmpeg({str(source): 10.0, str(output): 10.6})

    match = FinalSyncRenderer(fake).update_after_render(
        report,
        output_video=str(output),
        source_video=str(source),
        output_dir=tmp_path / "report",
        duration_tolerance=0.3,
    )

    assert match is False
    assert any(issue.code == "final_duration_mismatch" for issue in report.issues)
    assert (
        json.loads(Path(report.report_json_path).read_text(encoding="utf-8"))["post_render"]["duration_match"] is False
    )


def test_load_subtitle_events_supports_ass_and_srt(tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,500\nXin chao\n\n", encoding="utf-8")
    ass = tmp_path / "a.ass"
    ass.write_text("Dialogue: 0,0:00:03.00,0:00:04.25,Style,,0,0,0,,Tam biet\n", encoding="utf-8")

    assert load_subtitle_events(srt)[0]["start_time"] == 1.0
    assert load_subtitle_events(srt)[0]["end_time"] == 2.5
    assert load_subtitle_events(ass)[0]["start_time"] == 3.0
    assert load_subtitle_events(ass)[0]["end_time"] == 4.25


def test_check_before_render_fails_closed_on_semantic_stub_translation(tmp_path):
    source = _touch(tmp_path / "source.mp4")
    processed = _touch(tmp_path / "processed.mp4")
    final_audio = _touch(tmp_path / "final_audio.aac")
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "original_text": "Ted, I need to speak to Liz.",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "translated_text": "Ted",
                    "full_vi": "Ted, tôi cần nói chuyện với Liz.",
                    "spoken_vi": "Ted",
                    "subtitle_vi": "Ted",
                    "status": "ok",
                }
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "final_duration": 1.0,
                    "status": "ok",
                }
            ]
        },
    )
    srt = tmp_path / "subtitle_target.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,200\nTed\n\n", encoding="utf-8")

    report = FinalSyncRenderer(FakeFfmpeg()).check_before_render(
        source_video=str(source),
        processed_video=str(processed),
        final_audio=str(final_audio),
        subtitle_srt=str(srt),
        transcript_segments_json=str(transcript),
        translated_segments_json=str(translated),
        voice_timeline_json=str(voice),
        output_dir=tmp_path / "report",
    )

    codes = {issue.code for issue in report.issues}
    assert report.can_render is False
    assert "semantic_spoken_invalid" in codes
    assert "semantic_subtitle_invalid" in codes
    payload = json.loads(Path(report.report_json_path).read_text(encoding="utf-8"))
    assert payload["semantic_qa"][0]["pass"] is False
    assert payload["semantic_qa"][0]["fixed_spoken_vi"] == "Cho tôi gặp Liz."
    assert payload["semantic_qa"][0]["fixed_subtitle_vi"] == "Cho tôi gặp Liz."
