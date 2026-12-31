"""Unit tests for the independent auto-translate pipeline stages.

These exercise each stage in isolation through a ``PipelineContext`` with light
fakes for the heavy collaborators (ffmpeg, STT, OCR, TTS, renderer). They lock
in the data contract between probe -> asr -> translate -> tts -> render.
"""
from __future__ import annotations

import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from app.core.auto_translate.artifacts import ProbeResult, TtsResult
from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.defaults import _merge_config
from app.core.auto_translate.models import AutoTranslateRoundConfig
from app.core.auto_translate.stages.probe import ProbeStage
from app.core.auto_translate.stages.render import RenderStage
from app.core.auto_translate.stages.tts import TtsStage
from app.core.config import AppConfig

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class FakeFfmpeg:
    """Minimal FfmpegService stand-in that records commands instead of running."""

    def __init__(self, *, width=1280, height=720, fps=30.0, duration=12.0):
        self.ffmpeg_path = "ffmpeg"
        self.ffprobe_path = "ffprobe"
        self.meta = SimpleNamespace(
            width=width,
            height=height,
            fps=fps,
            duration=duration,
            bitrate=1_000_000,
            has_audio=True,
        )
        self.commands: list[list[str]] = []

    def probe_video(self, path, *, require_audio=False):
        del path, require_audio
        return self.meta

    def probe_duration(self, path):
        del path
        return float(self.meta.duration)

    def run_command(self, args, *, cancel_event=None):
        del cancel_event
        self.commands.append(list(args))


class RecordingContext(PipelineContext):
    """PipelineContext whose run_command records args and writes the output file
    instead of spawning ffmpeg."""

    __slots__ = ()

    def run_command(self, command):  # type: ignore[override]
        # Emulate ffmpeg writing its output (last arg) so downstream size checks pass.
        out = Path(command[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 128)
        self.log("FAKE ffmpeg: " + " ".join(str(c) for c in command[:3]))


def make_context(tmp_path: Path, *, ffmpeg=None, config=None, app_config=None, recording=False) -> PipelineContext:
    logs: list[str] = []
    cls = RecordingContext if recording else PipelineContext
    ctx = cls(
        input_video=str(tmp_path / "input.mp4"),
        output_root=tmp_path / "out",
        config=_merge_config(config),
        app_config=app_config or AppConfig(),
        ffmpeg=ffmpeg or FakeFfmpeg(),
        cancel_event=Event(),
        on_log=logs.append,
    )
    ctx.output_root.mkdir(parents=True, exist_ok=True)
    return ctx


def round_config() -> AutoTranslateRoundConfig:
    return AutoTranslateRoundConfig(
        round_index=1,
        ocr_sample_interval=0.5,
        bbox_padding=16,
        blur_strength=18,
        text_remove_mode="blur",
        render_crf=20,
        subtitle_position="auto",
        subtitle_max_chars_per_line=32,
    )


# --------------------------------------------------------------------------- #
# ProbeStage
# --------------------------------------------------------------------------- #


def test_probe_stage_extracts_audio_and_reports_media_facts(tmp_path):
    ffmpeg = FakeFfmpeg(width=1920, height=1080, fps=24.0, duration=8.5)
    ctx = make_context(tmp_path, ffmpeg=ffmpeg, recording=True)

    result = ProbeStage().run(ctx, source_duration=8.5)

    assert isinstance(result, ProbeResult)
    assert result.source_duration == 8.5
    assert result.video_meta.width == 1920
    assert result.original_audio.exists()


def test_probe_stage_reuses_existing_audio_cache(tmp_path):
    ffmpeg = FakeFfmpeg(duration=10.0)
    ctx = make_context(tmp_path, ffmpeg=ffmpeg)
    cached = ctx.cache_dir / "audio" / "original_audio.wav"
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"y" * 256)

    ProbeStage().run(ctx, source_duration=10.0)

    # No extraction command should have run because a valid cache exists.
    assert ffmpeg.commands == []


# --------------------------------------------------------------------------- #
# TtsStage
# --------------------------------------------------------------------------- #


class FakeSegmentTtsPipeline:
    def __init__(self, service, ffmpeg, builder):
        self.service = service
        self.ffmpeg = ffmpeg
        self.builder = builder

    def generate_from_translated_json(self, translated_json, tts_dir, *, full_voice_track_path, options, on_log, cancel_event):
        Path(full_voice_track_path).parent.mkdir(parents=True, exist_ok=True)
        Path(full_voice_track_path).write_bytes(b"v" * 128)
        timeline = Path(tts_dir) / "voice_timeline.json"
        timeline.write_text(json.dumps({"segments": []}), encoding="utf-8")
        return SimpleNamespace(
            voice_timeline_json=str(timeline),
            full_voice_track=str(full_voice_track_path),
        )


def test_tts_stage_subtitles_only_skips_voice_synthesis(tmp_path):
    ctx = make_context(tmp_path, config={"audio_mode": "subtitles_only"})
    tts_dir = tmp_path / "tts"
    audio_dir = tmp_path / "audio"
    tts_dir.mkdir()
    audio_dir.mkdir()
    original_audio = audio_dir / "original.wav"
    original_audio.write_bytes(b"o" * 128)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text("{}", encoding="utf-8")

    tts_pipeline_used = {"called": False}

    class TrackingPipeline(FakeSegmentTtsPipeline):
        def generate_from_translated_json(self, *args, **kwargs):
            tts_pipeline_used["called"] = True
            return super().generate_from_translated_json(*args, **kwargs)

    routed = {}

    class FakeStage(TtsStage):
        def process_final_audio(self, ctx, original_audio, full_voice_track, final_audio, source_duration):
            # Mirror the real routing so the assertion checks the stage contract.
            mode = str(ctx.config["audio_mode"])
            routed["voice_source"] = str(original_audio) if mode == "subtitles_only" else full_voice_track
            Path(final_audio).write_bytes(b"a" * 64)

    result = FakeStage(tts_pipeline_cls=TrackingPipeline).run(
        ctx,
        translated_json=translated_json,
        tts_dir=tts_dir,
        audio_dir=audio_dir,
        original_audio=original_audio,
        source_duration=10.0,
    )

    assert isinstance(result, TtsResult)
    assert result.voice_timeline_json == ""
    assert result.full_voice_track == ""
    assert tts_pipeline_used["called"] is False  # no TTS synthesis in subtitles_only
    assert routed["voice_source"] == str(original_audio)


def test_tts_stage_generates_voice_when_dubbing(tmp_path):
    ctx = make_context(tmp_path, config={"audio_mode": "ducking_mix"})
    tts_dir = tmp_path / "tts"
    audio_dir = tmp_path / "audio"
    tts_dir.mkdir()
    audio_dir.mkdir()
    original_audio = audio_dir / "original.wav"
    original_audio.write_bytes(b"o" * 128)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text("{}", encoding="utf-8")

    class FakeStage(TtsStage):
        def make_tts_service(self, ctx):
            return object()

        def process_final_audio(self, ctx, original_audio, full_voice_track, final_audio, source_duration):
            Path(final_audio).write_bytes(b"a" * 64)

    result = FakeStage(tts_pipeline_cls=FakeSegmentTtsPipeline).run(
        ctx,
        translated_json=translated_json,
        tts_dir=tts_dir,
        audio_dir=audio_dir,
        original_audio=original_audio,
        source_duration=10.0,
    )

    assert result.voice_timeline_json.endswith("voice_timeline.json")
    assert result.full_voice_track.endswith("full_voice_track.wav")
    assert Path(result.final_audio).exists()


# --------------------------------------------------------------------------- #
# RenderStage
# --------------------------------------------------------------------------- #


class FakeTextPipeline:
    calls = []

    def __init__(self, *, ffmpeg_path, ffprobe_path):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path

    def process(self, input_video, text_dir, *, options, cancel_event, on_log):
        self.calls.append({"input_video": input_video, "text_dir": text_dir, "options": options})
        timeline = Path(text_dir) / "text_region_timeline.json"
        Path(text_dir).mkdir(parents=True, exist_ok=True)
        timeline.write_text(json.dumps({"timeline": []}), encoding="utf-8")
        return SimpleNamespace(
            processed_video_path="",
            text_region_timeline_json=str(timeline),
            text_removal_report_json="",
            deferred_removal=False,
            removed_region_count=0,
        )


class FakeSubtitleGenerator:
    calls = []

    def generate(self, translated_json, subtitle_dir, *, voice_timeline_json, text_region_timeline_json, options, on_log):
        self.calls.append(
            {
                "translated_json": translated_json,
                "subtitle_dir": subtitle_dir,
                "voice_timeline_json": voice_timeline_json,
                "text_region_timeline_json": text_region_timeline_json,
                "options": options,
            }
        )
        ass = Path(subtitle_dir) / "target.ass"
        srt = Path(subtitle_dir) / "target.srt"
        Path(subtitle_dir).mkdir(parents=True, exist_ok=True)
        ass.write_text("[Script Info]\n", encoding="utf-8")
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n\n", encoding="utf-8")
        return SimpleNamespace(ass_path=str(ass), srt_path=str(srt))


class FakeRenderer:
    last_output = None
    last_options = None

    def __init__(self, ffmpeg_path):
        self.ffmpeg_path = ffmpeg_path

    def render(self, processed_video, output_video, *, voice_path, options, cancel_event, on_log, on_progress):
        Path(output_video).parent.mkdir(parents=True, exist_ok=True)
        Path(output_video).write_bytes(b"m" * 256)
        FakeRenderer.last_output = output_video
        FakeRenderer.last_options = options


def test_render_stage_produces_round_video_and_artifacts(tmp_path):
    FakeSubtitleGenerator.calls = []
    ctx = make_context(tmp_path)
    text_dir = tmp_path / "text"
    subtitle_dir = tmp_path / "sub"
    render_dir = tmp_path / "render"
    final_audio = tmp_path / "final.aac"
    final_audio.write_bytes(b"a" * 64)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text("{}", encoding="utf-8")

    stage = RenderStage(
        text_pipeline_cls=FakeTextPipeline,
        subtitle_generator_cls=FakeSubtitleGenerator,
        renderer_cls=FakeRenderer,
    )
    result = stage.run(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.probe_video(ctx.input_video),
        text_dir=text_dir,
        subtitle_dir=subtitle_dir,
        render_dir=render_dir,
        translated_json=translated_json,
        voice_timeline_json="",
        final_audio=final_audio,
        source_duration=12.0,
    )

    assert result.round_video.exists()
    assert result.subtitle_ass.endswith("target.ass")
    assert result.subtitle_srt.endswith("target.srt")
    assert result.text_region_timeline_json.endswith("text_region_timeline.json")
    assert FakeRenderer.last_output == str(result.round_video)

def test_render_stage_auto_resolves_gpu_encoder_for_final_render(monkeypatch, tmp_path):
    FakeRenderer.last_options = None
    monkeypatch.setattr(
        "app.core.auto_translate.stages.render.resolve_encoder_for_hardware_accel",
        lambda mode, ffmpeg_path, *, requested_encoder=None: "h264_nvenc",
    )
    monkeypatch.setattr(
        "app.core.auto_translate.stages.render.ffmpeg_encoder_available",
        lambda ffmpeg_path, encoder: True,
    )
    ctx = make_context(tmp_path, config={"render_encoder": "libx264", "render_preset": "fast"})
    final_audio = tmp_path / "final.aac"
    final_audio.write_bytes(b"a" * 64)
    subtitle_ass = tmp_path / "target.ass"
    subtitle_ass.write_text("[Script Info]\n", encoding="utf-8")

    RenderStage(renderer_cls=FakeRenderer).render_final_video(
        ctx,
        ctx.input_video,
        str(final_audio),
        str(subtitle_ass),
        str(tmp_path / "round.mp4"),
        source_duration=12.0,
        crf=20,
        source_width=1280,
        source_height=720,
    )

    assert FakeRenderer.last_options is not None
    assert FakeRenderer.last_options.encoder == "h264_nvenc"
    assert FakeRenderer.last_options.ffmpeg_preset == "p3"
def test_render_stage_auto_subtitle_position_prefers_original_bbox_when_ocr_timeline_exists(tmp_path):
    FakeTextPipeline.calls = []
    FakeSubtitleGenerator.calls = []
    ctx = make_context(tmp_path)
    text_dir = tmp_path / "text"
    subtitle_dir = tmp_path / "sub"
    render_dir = tmp_path / "render"
    final_audio = tmp_path / "final.aac"
    final_audio.write_bytes(b"a" * 64)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text("{}", encoding="utf-8")

    stage = RenderStage(
        text_pipeline_cls=FakeTextPipeline,
        subtitle_generator_cls=FakeSubtitleGenerator,
        renderer_cls=FakeRenderer,
    )
    stage.run(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.probe_video(ctx.input_video),
        text_dir=text_dir,
        subtitle_dir=subtitle_dir,
        render_dir=render_dir,
        translated_json=translated_json,
        voice_timeline_json="",
        final_audio=final_audio,
        source_duration=12.0,
    )

    assert FakeSubtitleGenerator.calls
    assert FakeSubtitleGenerator.calls[-1]["options"].position == "same_as_original"
    assert FakeTextPipeline.calls
    assert FakeTextPipeline.calls[-1]["options"].prefer_visual_detector is True
    assert FakeTextPipeline.calls[-1]["options"].force_visual_detector is True

def test_render_stage_uses_fast_visual_detector_when_config_enabled(tmp_path):
    FakeTextPipeline.calls = []
    FakeSubtitleGenerator.calls = []
    ctx = make_context(tmp_path, config={"ocr_fast_visual_detector": True})
    text_dir = tmp_path / "text"
    subtitle_dir = tmp_path / "sub"
    render_dir = tmp_path / "render"
    final_audio = tmp_path / "final.aac"
    final_audio.write_bytes(b"a" * 64)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text("{}", encoding="utf-8")

    stage = RenderStage(
        text_pipeline_cls=FakeTextPipeline,
        subtitle_generator_cls=FakeSubtitleGenerator,
        renderer_cls=FakeRenderer,
    )
    stage.run(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.probe_video(ctx.input_video),
        text_dir=text_dir,
        subtitle_dir=subtitle_dir,
        render_dir=render_dir,
        translated_json=translated_json,
        voice_timeline_json="",
        final_audio=final_audio,
        source_duration=12.0,
    )

    assert FakeTextPipeline.calls
    assert FakeTextPipeline.calls[-1]["options"].prefer_visual_detector is True
    assert FakeTextPipeline.calls[-1]["options"].force_visual_detector is True

def test_render_stage_passes_translated_segment_windows_to_ocr(tmp_path):
    FakeTextPipeline.calls = []
    FakeSubtitleGenerator.calls = []
    ctx = make_context(tmp_path)
    text_dir = tmp_path / "text"
    subtitle_dir = tmp_path / "sub"
    render_dir = tmp_path / "render"
    final_audio = tmp_path / "final.aac"
    final_audio.write_bytes(b"a" * 64)
    translated_json = tmp_path / "translated.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {"id": "seg_1", "start_time": 2.0, "end_time": 3.5, "status": "ok"},
                    {"id": "seg_2", "start_time": 8.0, "end_time": 9.0, "status": "ok"},
                ]
            }
        ),
        encoding="utf-8",
    )

    stage = RenderStage(
        text_pipeline_cls=FakeTextPipeline,
        subtitle_generator_cls=FakeSubtitleGenerator,
        renderer_cls=FakeRenderer,
    )
    stage.run(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.probe_video(ctx.input_video),
        text_dir=text_dir,
        subtitle_dir=subtitle_dir,
        render_dir=render_dir,
        translated_json=translated_json,
        voice_timeline_json="",
        final_audio=final_audio,
        source_duration=12.0,
    )

    assert FakeTextPipeline.calls
    options = FakeTextPipeline.calls[-1]["options"]
    assert options.replacement_windows == [
        {"start_time": 2.0, "end_time": 3.5},
        {"start_time": 8.0, "end_time": 9.0},
    ]

def test_render_stage_keeps_precise_bbox_blur_with_default_region_budget(tmp_path):
    timeline = tmp_path / "text_region_timeline.json"
    entries = []
    for index in range(36):
        entries.append(
            {
                "id": f"region_{index:04d}",
                "start_time": index * 1.2,
                "end_time": index * 1.2 + 0.9,
                "bbox": {"x": 520 + (index % 4) * 25, "y": 944 + (index % 2) * 10, "w": 720, "h": 92},
                "confidence": 88.0,
                "text": "",
                "region": "subtitle",
            }
        )
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")
    ctx = make_context(
        tmp_path,
        ffmpeg=FakeFfmpeg(width=1920, height=1080, duration=45.0),
        config={"strict_bottom_subtitle_blur": False},
    )
    text_result = SimpleNamespace(
        deferred_removal=True,
        text_region_timeline_json=str(timeline),
        removed_region_count=len(entries),
    )

    regions = RenderStage()._build_extra_clean_regions(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.meta,
        text_result=text_result,
        source_duration=45.0,
    )

    assert len(regions) > 24
    assert all(region.width < 1920 for region in regions)

def test_render_stage_auto_strict_bottom_blur_after_region_budget_is_exceeded(tmp_path):
    timeline = tmp_path / "text_region_timeline.json"
    entries = []
    for index in range(72):
        entries.append(
            {
                "id": f"region_{index:04d}",
                "start_time": index * 0.62,
                "end_time": index * 0.62 + 0.44,
                "bbox": {"x": 520 + (index % 4) * 25, "y": 944 + (index % 2) * 10, "w": 720, "h": 92},
                "confidence": 88.0,
                "text": "",
                "region": "subtitle",
            }
        )
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")
    ctx = make_context(
        tmp_path,
        ffmpeg=FakeFfmpeg(width=1920, height=1080, duration=45.0),
        config={"strict_bottom_subtitle_blur": False},
    )
    text_result = SimpleNamespace(
        deferred_removal=True,
        text_region_timeline_json=str(timeline),
        removed_region_count=len(entries),
    )

    regions = RenderStage()._build_extra_clean_regions(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.meta,
        text_result=text_result,
        source_duration=45.0,
    )

    assert len(regions) <= 5
    assert regions[-1].x == 0
    assert regions[-1].width == 1920
    assert int(1080 * 0.86) <= regions[-1].y <= int(1080 * 0.88)
    assert regions[-1].height <= int(1080 * 0.20)
    assert regions[-1].end_time == 45.0


def test_render_stage_precise_blur_ignores_mid_frame_false_text_boxes(tmp_path):
    timeline = tmp_path / "text_region_timeline.json"
    entries = []
    for index in range(28):
        entries.append(
            {
                "id": f"mid_false_{index:04d}",
                "start_time": index * 0.8,
                "end_time": index * 0.8 + 0.7,
                "bbox": {"x": 420 + (index % 5) * 95, "y": 600 + (index % 3) * 35, "w": 190, "h": 56},
                "confidence": 71.0,
                "text": "",
                "region": "title",
            }
        )
    for index in range(14):
        entries.append(
            {
                "id": f"bottom_sub_{index:04d}",
                "start_time": index * 1.4,
                "end_time": index * 1.4 + 1.0,
                "bbox": {"x": 560, "y": 944 + (index % 2) * 8, "w": 760, "h": 92},
                "confidence": 90.0,
                "text": "",
                "region": "subtitle",
            }
        )
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")
    ctx = make_context(
        tmp_path,
        ffmpeg=FakeFfmpeg(width=1920, height=1080, duration=45.0),
        config={"strict_bottom_subtitle_blur": False},
    )
    text_result = SimpleNamespace(
        deferred_removal=True,
        text_region_timeline_json=str(timeline),
        removed_region_count=len(entries),
    )

    regions = RenderStage()._build_extra_clean_regions(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.meta,
        text_result=text_result,
        source_duration=45.0,
    )

    assert regions
    assert len(regions) <= 14
    assert all(region.width < 1920 for region in regions)
    assert all(region.y >= int(1080 * 0.84) for region in regions)
    assert max(region.end_time for region in regions) < 45.0

def test_render_stage_drops_blank_mid_frame_subtitle_false_positives(tmp_path):
    timeline = tmp_path / "text_region_timeline.json"
    entries = []
    for index in range(30):
        entries.append(
            {
                "id": f"mid_subtitle_false_{index:04d}",
                "start_time": index * 0.4,
                "end_time": index * 0.4 + 4.2,
                "bbox": {"x": 80 + (index % 5) * 95, "y": 420 + (index % 4) * 55, "w": 210, "h": 86},
                "confidence": 74.0,
                "text": "",
                "region": "subtitle",
            }
        )
    for index in range(12):
        entries.append(
            {
                "id": f"bottom_real_{index:04d}",
                "start_time": index * 1.5,
                "end_time": index * 1.5 + 1.1,
                "bbox": {"x": 160, "y": 900 + (index % 2) * 18, "w": 400, "h": 82},
                "confidence": 88.0,
                "text": "",
                "region": "subtitle",
            }
        )
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")
    ctx = make_context(
        tmp_path,
        ffmpeg=FakeFfmpeg(width=720, height=1280, duration=45.0),
        config={"strict_bottom_subtitle_blur": False},
    )
    text_result = SimpleNamespace(
        deferred_removal=True,
        text_region_timeline_json=str(timeline),
        removed_region_count=len(entries),
    )

    regions = RenderStage()._build_extra_clean_regions(
        ctx,
        round_config=round_config(),
        video_meta=ctx.ffmpeg.meta,
        text_result=text_result,
        source_duration=45.0,
    )

    assert regions
    assert all(region.y >= int(1280 * 0.66) for region in regions)
    assert all(region.width < 720 for region in regions)
    assert len(regions) <= 12

# --------------------------------------------------------------------------- #
# TranslateStage
# --------------------------------------------------------------------------- #


def _write_transcript(path: Path, language: str, texts: list[str]) -> None:
    segments = []
    t = 0.0
    for i, text in enumerate(texts, start=1):
        segments.append(
            {
                "id": f"seg_{i:04d}",
                "start_time": round(t, 3),
                "end_time": round(t + 1.5, 3),
                "duration": 1.5,
                "original_text": text,
            }
        )
        t += 1.6
    path.write_text(
        json.dumps({"language": language, "segments": segments}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_translate_stage_uses_injected_manager_and_writes_segments(tmp_path):
    from app.core.auto_translate.stages.translate import TranslateStage
    from app.core.translated_segments import TranslationTimingConfig

    class FakeManager:
        def __init__(self, config, engine):
            self.config = config
            self.engine = engine
            self.last_provider_name = "fake:model"

        def validate_config(self):
            return True

        def bind_runtime_callbacks(self, *, on_log=None):
            self.on_log = on_log

        def translate_document(self, document, **kwargs):
            from app.core.subtitle import SubtitleDocument, SubtitleLine

            target = str(kwargs.get("target_language") or "vi")
            # Return text with a genuine Vietnamese signal so the translation
            # quality gate accepts it (a bare "vi:<english>" is correctly flagged
            # as untranslated source language).
            return SubtitleDocument(
                [
                    SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, f"Đã dịch: {line.text}")
                    for line in document.lines
                ],
                language=target,
            )

    app_config = AppConfig(translation_default_engine="fake", enable_translation_cache=False)
    ctx = make_context(tmp_path, app_config=app_config)
    transcript = tmp_path / "transcript_segments.json"
    _write_transcript(transcript, "en", ["Alpha bravo", "Charlie delta"])
    translated_json = tmp_path / "translated_segments.json"

    stage = TranslateStage(manager_cls=FakeManager)
    stage.translate_round_subtitles(
        ctx,
        transcript_json=transcript,
        translated_json=translated_json,
        source_language="en",
        timing_config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=64,
            chars_per_second=15.0,
            words_per_second=3.0,
            max_speech_duration_ratio=1.35,
        ),
    )

    data = json.loads(translated_json.read_text(encoding="utf-8"))
    assert data["summary"]["failed_count"] == 0
    assert data["segments"][0]["translated_text"].startswith("Đã dịch")
    assert "Alpha bravo" in data["segments"][0]["translated_text"]


def test_translate_stage_falls_back_when_document_provider_fails_runtime(tmp_path):
    from app.core.auto_translate.stages.translate import TranslateStage
    from app.core.translated_segments import TranslationTimingConfig

    class FailingManager:
        def __init__(self, config, engine):
            self.last_provider_name = "ninerouter"

        def validate_config(self):
            return True

        def bind_runtime_callbacks(self, *, on_log=None):
            self.on_log = on_log

        def translate_document(self, document, **kwargs):
            raise RuntimeError("api auth failed")

    class FallbackAdapter:
        def __init__(self, config, on_log):
            self.config = config
            self.on_log = on_log

        def translate_text(self, text, target_language, source_language=None):
            return f"Đã dịch fallback: {text}"

    ctx = make_context(tmp_path, app_config=AppConfig(translation_default_engine="ninerouter"))
    transcript = tmp_path / "transcript_segments.json"
    _write_transcript(transcript, "en", ["The stream was frozen", "The ball returned upstream"])
    translated_json = tmp_path / "translated_segments.json"

    stage = TranslateStage(manager_cls=FailingManager, segment_adapter_cls=FallbackAdapter)
    stage.translate_round_subtitles(
        ctx,
        transcript_json=transcript,
        translated_json=translated_json,
        source_language="en",
        timing_config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=64,
            chars_per_second=15.0,
            words_per_second=3.0,
            max_speech_duration_ratio=1.35,
        ),
    )

    data = json.loads(translated_json.read_text(encoding="utf-8"))
    assert data["summary"]["failed_count"] == 0
    assert data["segments"][0]["translated_text"].startswith("Đã dịch fallback")

def test_translate_stage_uses_identity_fallback_when_no_translation_provider_works(tmp_path):
    from app.core.auto_translate.stages.translate import TranslateStage
    from app.core.translated_segments import TranslationTimingConfig

    class FailingManager:
        def __init__(self, config, engine):
            self.last_provider_name = "ninerouter"

        def validate_config(self):
            return True

        def bind_runtime_callbacks(self, *, on_log=None):
            self.on_log = on_log

        def translate_document(self, document, **kwargs):
            raise RuntimeError("api auth failed")

    class FailingAdapter:
        def __init__(self, config, on_log):
            self.config = config
            self.on_log = on_log

        def translate_text(self, text, target_language, source_language=None):
            raise RuntimeError("offline model unavailable")

    ctx = make_context(tmp_path, app_config=AppConfig(translation_default_engine="ninerouter"))
    transcript = tmp_path / "transcript_segments.json"
    _write_transcript(transcript, "en", ["The stream was frozen", "The ball returned upstream"])
    translated_json = tmp_path / "translated_segments.json"

    stage = TranslateStage(manager_cls=FailingManager, segment_adapter_cls=FailingAdapter)
    stage.translate_round_subtitles(
        ctx,
        transcript_json=transcript,
        translated_json=translated_json,
        source_language="en",
        timing_config=TranslationTimingConfig(target_language="vi"),
    )

    data = json.loads(translated_json.read_text(encoding="utf-8"))
    assert data["summary"]["failed_count"] == 0
    assert data["segments"][0]["translated_text"] == "The stream was frozen"
    assert data["segments"][0]["needs_review"] is True
    assert data["segments"][0]["reason"] == "identity_fallback_no_translation_provider"

def test_translate_stage_raises_when_groq_unavailable(tmp_path):
    from app.core.auto_translate.stages.translate import TranslateStage
    from app.core.translated_segments import TranslationTimingConfig

    class FakeManager:
        def __init__(self, config, engine):
            self.last_provider_name = ""

        def validate_config(self):
            return False

    ctx = make_context(tmp_path, app_config=AppConfig(translation_default_engine="groq"))
    transcript = tmp_path / "transcript_segments.json"
    _write_transcript(transcript, "en", ["Hello there"])

    stage = TranslateStage(manager_cls=FakeManager)
    with pytest.raises(RuntimeError, match="Groq translation duoc chon"):
        stage.translate_round_subtitles(
            ctx,
            transcript_json=transcript,
            translated_json=tmp_path / "out.json",
            source_language="en",
            timing_config=TranslationTimingConfig(target_language="vi"),
        )


# --------------------------------------------------------------------------- #
# AsrStage
# --------------------------------------------------------------------------- #


def test_asr_stage_reuses_cached_transcript_without_calling_stt(tmp_path):
    from app.core.auto_translate.stages.asr import AsrStage

    ctx = make_context(tmp_path)
    round_dir = ctx.work_dir / "round_01"
    audio_dir = round_dir / "audio"
    subtitle_dir = round_dir / "subtitle"
    for d in (round_dir, audio_dir, subtitle_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Pre-seed a valid transcript so restore_cached_transcript short-circuits.
    transcript = round_dir / "transcript_segments.json"
    _write_transcript(transcript, "en", ["Hello there", "Second line here"])

    stt_calls = {"count": 0}

    class ExplodingStt:
        def __init__(self, *args, **kwargs):
            stt_calls["count"] += 1

        def transcribe_video(self, *args, **kwargs):
            raise AssertionError("STT must not run when a cached transcript exists")

    result = AsrStage(stt_cls=ExplodingStt).run(
        ctx,
        round_dir=round_dir,
        audio_dir=audio_dir,
        subtitle_dir=subtitle_dir,
        source_duration=12.0,
        original_audio=audio_dir / "original.wav",
    )

    assert result.transcript_json == transcript
    assert result.source_language == "en"
    assert result.source_srt.exists()
    # An STT object may be constructed, but transcription must not be invoked.
    assert stt_calls["count"] <= 1

def test_asr_stage_falls_back_to_ocr_when_stt_runs_out_of_memory(tmp_path):
    from app.core.auto_translate.stages.asr import AsrStage

    ctx = make_context(tmp_path)
    round_dir = ctx.work_dir / "round_01"
    audio_dir = round_dir / "audio"
    subtitle_dir = round_dir / "subtitle"
    for d in (round_dir, audio_dir, subtitle_dir):
        d.mkdir(parents=True, exist_ok=True)

    class OomStt:
        def __init__(self, *args, **kwargs):
            return None

        def transcribe_video(self, *args, **kwargs):
            raise RuntimeError("mkl_malloc: failed to allocate memory")

    class CaptionOcr:
        def __init__(self, *args, **kwargs):
            return None

        def detect_video_text(self, *args, **kwargs):
            return SimpleNamespace(
                detections=[
                    SimpleNamespace(
                        text="You look stupid and rich.",
                        timestamp=1.0,
                        region="subtitle",
                        confidence=92.0,
                    ),
                    SimpleNamespace(
                        text="What did you say?",
                        timestamp=3.0,
                        region="bottom",
                        confidence=90.0,
                    ),
                ]
            )

    result = AsrStage(stt_cls=OomStt, ocr_detector_cls=CaptionOcr).run(
        ctx,
        round_dir=round_dir,
        audio_dir=audio_dir,
        subtitle_dir=subtitle_dir,
        source_duration=8.0,
        original_audio=audio_dir / "original.wav",
    )

    payload = json.loads(result.transcript_json.read_text(encoding="utf-8"))
    assert payload["source"] == "ocr_fallback"
    assert len(payload["segments"]) >= 1
    assert result.source_srt.exists()
    source_srt_text = result.source_srt.read_text(encoding="utf-8")
    assert "You look stupid and rich." in source_srt_text
    assert "What did you say?" in source_srt_text


