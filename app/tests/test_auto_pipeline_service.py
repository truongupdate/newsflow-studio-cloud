import json
import shutil
import subprocess
from pathlib import Path
from time import monotonic

import pytest

from app.config.settings import AppSettings
from app.core.models.errors import ValidationError
from app.core.models.media import AudioStream, MediaMetadata, VideoStream
from app.core.models.project import Project
from app.core.models.render import RenderConfig
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.render.render_pipeline import RenderPipeline, RenderResult
from app.core.services.auto_pipeline_service import (
    PIPELINE_STEPS,
    AutoPipelineOptions,
    AutoPipelineResult,
    AutoPipelineService,
)
from app.core.services.ffmpeg_service import FfmpegService


class FakeAsrService:
    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        duration_seconds: float | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> SubtitleTrack:
        del audio_path, duration_seconds
        if should_cancel and should_cancel():
            raise RuntimeError("cancelled")
        if on_progress:
            on_progress(100)
        return SubtitleTrack(
            language=language or "zh",
            name="ASR test",
            segments=[
                SubtitleSegment(0, 1200, "你好，欢迎来到这里"),
                SubtitleSegment(1500, 2600, "这是自动流程测试"),
            ],
        )


class FakeFfmpegForProgress:
    def probe_duration(self, path: str) -> float:
        del path
        return 12.0


class FakeRenderPipelineForProgress:
    def build_command(self, *args, **kwargs) -> list[str]:
        del args, kwargs
        return ["ffmpeg", "-i", "source.mp4", "out.mp4"]

    def render(
        self, input_path, output_path, transform, audio, render, *, on_log=None, cancel_event=None
    ) -> RenderResult:
        del input_path, transform, audio, render, cancel_event
        if on_log:
            on_log("frame=  150 fps=30 q=28.0 size=    1024KiB time=00:00:06.00 bitrate=1398.1kbits/s speed=2.00x")
        return RenderResult(output_path=output_path, command=["ffmpeg"], exit_code=0)


class RaisingRenderPipeline:
    def build_command(self, *args, **kwargs):
        raise AssertionError("render command should be skipped when cached output is valid")

    def render(self, *args, **kwargs):
        raise AssertionError("render should be skipped when cached output is valid")


class FakeFfmpegForExtractCache:
    def __init__(self):
        self.commands: list[list[str]] = []

    def run_command(self, args, **kwargs):
        del kwargs
        self.commands.append(args)
        output = Path(args[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"0" * 2048)
        return 0

    def probe_video(self, path: str, *, require_audio: bool = False) -> MediaMetadata:
        return MediaMetadata(
            path=path,
            duration=1.0,
            width=640,
            height=360,
            video_streams=[VideoStream(index=0, codec="h264", width=640, height=360, fps=25)],
            audio_streams=[AudioStream(index=1, codec="aac", channels=2)],
        )


def test_auto_pipeline_render_progress_updates_export_step(tmp_path):
    settings = AppSettings(
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        output_dir=str(tmp_path / "out"),
        cache_dir=str(tmp_path / "cache"),
        translation_provider="mock",
        tts_provider="silent",
    )
    service = AutoPipelineService(
        settings,
        FakeFfmpegForProgress(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    service.started_at = monotonic()
    service.step_states = {
        key: {"label": label, "status": "pending", "progress": 0, "detail": ""} for key, label in PIPELINE_STEPS
    }
    events: list[dict] = []
    service.on_event = events.append
    service._start_step("export")

    project = Project(name="render_progress")
    project.source_video = str(tmp_path / "source.mp4")
    project.metadata = MediaMetadata(path=project.source_video, duration=12.0, width=640, height=360, fps=25.0)
    project.render_config = RenderConfig.final(str(tmp_path / "out" / "final.mp4"))

    result = service.render_final_video(project, AutoPipelineOptions(mode="full_export"))

    assert result.output_path.endswith("final.mp4")
    export_events = [event for event in events if event.get("step") == "export"]
    assert any(int(event.get("step_percent") or 0) >= 50 for event in export_events)
    assert any("speed=2.00x" in str(event.get("detail") or "") for event in export_events)
    assert "Đang xuất bản cuối" in str(export_events[-1].get("detail") or "")


def test_auto_pipeline_video_signature_uses_file_content(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    service = AutoPipelineService(
        settings,
        FakeFfmpegForExtractCache(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    first = tmp_path / "first.mp4"
    second = tmp_path / "renamed.mp4"
    changed = tmp_path / "changed.mp4"
    first.write_bytes(b"same video bytes")
    second.write_bytes(b"same video bytes")
    changed.write_bytes(b"different video bytes")

    assert service._video_signature(first) == service._video_signature(second)
    assert service._video_signature(first) != service._video_signature(changed)


def test_auto_pipeline_reuses_extracted_audio_cache(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    fake_ffmpeg = FakeFfmpegForExtractCache()
    service = AutoPipelineService(
        settings,
        fake_ffmpeg,  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    project = Project(name="extract_cache")
    project.source_video = str(source)
    service.video_cache_dir = tmp_path / "cache" / "auto_pipeline" / "abc"
    service.video_cache_dir.mkdir(parents=True)

    first = service.extract_audio(project, reuse_cache=True)
    second = service.extract_audio(project, reuse_cache=True)

    assert first == second
    assert len(fake_ffmpeg.commands) == 1


def test_auto_pipeline_reuses_valid_transcript_cache(tmp_path):
    settings = AppSettings(
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
        asr_model="small",
        asr_device="cpu",
    )
    fake_ffmpeg = FakeFfmpegForExtractCache()
    asr_calls = 0

    def make_asr(model_name, device):
        del model_name, device
        nonlocal asr_calls
        asr_calls += 1
        return FakeAsrService()

    service = AutoPipelineService(
        settings,
        fake_ffmpeg,  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
        asr_factory=make_asr,
    )
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video with speech")
    service.video_signature = service._video_signature(source)
    service.video_cache_dir = tmp_path / "cache" / "auto_pipeline" / service.video_signature
    service.video_cache_dir.mkdir(parents=True)
    logs: list[str] = []
    service.on_log = logs.append
    options = AutoPipelineOptions(mode="auto_full", asr_language="zh", reuse_cache=True)

    first_project = Project(name="transcript_cache_first")
    first_project.source_video = str(source)
    first_project.metadata = MediaMetadata(path=str(source), duration=3.0, width=640, height=360, fps=25)
    first_result = service.transcribe_speech(first_project, options)

    second_project = Project(name="transcript_cache_second")
    second_project.source_video = str(source)
    second_project.metadata = first_project.metadata
    second_result = service.transcribe_speech(second_project, options)

    assert "Nhận diện 2 dòng" in first_result
    assert "Dùng cache transcript (2 dòng)" in second_result
    assert asr_calls == 1
    assert len(second_project.subtitles["original"].segments) == 2
    assert any("transcript_cache_reused" in line for line in logs)


def test_auto_pipeline_resume_checkpoint_restores_project_state(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    options = AutoPipelineOptions(mode="auto_full", target_language="vi", reuse_cache=True)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video with cache")
    dub = tmp_path / "dub.wav"
    dub.write_bytes(b"audio")
    track = SubtitleTrack(language="vi", segments=[SubtitleSegment(0, 1000, "xin chao")])

    first = AutoPipelineService(
        settings,
        FakeFfmpegForExtractCache(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    first.video_signature = first._video_signature(source)
    first.video_cache_dir = Path(settings.cache_dir) / "auto_pipeline" / first.video_signature
    first.video_cache_dir.mkdir(parents=True)
    first.step_states = {
        key: {"label": label, "status": "pending", "progress": 0, "detail": ""} for key, label in PIPELINE_STEPS
    }
    project_with_state = Project(name="resume_source")
    project_with_state.source_video = str(source)
    project_with_state.subtitles["translated"] = track
    project_with_state.audio_mix.dub_path = str(dub)
    first.current_project = project_with_state
    first.current_options = options
    first.current_step = "tts"
    first._write_resume_checkpoint("running")

    second = AutoPipelineService(
        settings,
        FakeFfmpegForExtractCache(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    second.video_signature = first.video_signature
    second.video_cache_dir = first.video_cache_dir
    logs: list[str] = []
    second.on_log = logs.append
    restored = Project(name="resume_target")
    restored.source_video = str(source)

    second._restore_from_resume_checkpoint(restored, options)

    assert restored.subtitles["translated"].segments[0].text == "xin chao"
    assert restored.audio_mix.dub_path == str(dub)
    assert any("resume_checkpoint_loaded" in line for line in logs)


def test_auto_pipeline_ignores_invalid_transcript_cache(tmp_path):
    settings = AppSettings(
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
        asr_model="small",
        asr_device="cpu",
    )
    fake_ffmpeg = FakeFfmpegForExtractCache()
    asr_calls = 0

    def make_asr(model_name, device):
        del model_name, device
        nonlocal asr_calls
        asr_calls += 1
        return FakeAsrService()

    service = AutoPipelineService(
        settings,
        fake_ffmpeg,  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
        asr_factory=make_asr,
    )
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video with speech")
    service.video_signature = service._video_signature(source)
    service.video_cache_dir = tmp_path / "cache" / "auto_pipeline" / service.video_signature
    service.video_cache_dir.mkdir(parents=True)
    logs: list[str] = []
    service.on_log = logs.append
    options = AutoPipelineOptions(mode="auto_full", asr_language="zh", reuse_cache=True)
    project = Project(name="transcript_cache_invalid")
    project.source_video = str(source)
    project.metadata = MediaMetadata(path=str(source), duration=3.0, width=640, height=360, fps=25)

    meta = service._transcript_cache_meta(project, options)
    cache_path = service._transcript_cache_path(meta)
    cache_path.write_text(json.dumps({"meta": meta, "track": {"language": "zh"}}), encoding="utf-8")

    result = service.transcribe_speech(project, options)

    assert "Nhận diện 2 dòng" in result
    assert asr_calls == 1
    assert any("transcript_cache_invalid" in line for line in logs)


def test_auto_pipeline_reuses_valid_final_render_output(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    output = tmp_path / "out" / "final.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"rendered")
    service = AutoPipelineService(
        settings,
        FakeFfmpegForProgress(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        RaisingRenderPipeline(),  # type: ignore[arg-type]
    )
    service.started_at = monotonic()
    service.step_states = {
        key: {"label": label, "status": "pending", "progress": 0, "detail": ""} for key, label in PIPELINE_STEPS
    }
    logs: list[str] = []
    service.on_log = logs.append
    project = Project(name="render_resume")
    project.source_video = str(tmp_path / "source.mp4")
    project.metadata = MediaMetadata(path=project.source_video, duration=12.0, width=640, height=360, fps=25)
    project.render_config = RenderConfig.final(str(output))
    service._start_step("export")

    result = service.render_final_video(project, AutoPipelineOptions(mode="full_export", reuse_cache=True))

    assert result.output_path == str(output)
    assert result.command == []
    assert any("final_render_cache_reused" in line for line in logs)


def test_auto_pipeline_validate_inputs_rejects_missing_audio_for_asr(monkeypatch, tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    ffmpeg = FfmpegService()
    service = AutoPipelineService(
        settings,
        ffmpeg,
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    source = tmp_path / "silent.mp4"
    source.write_bytes(b"video")
    project = Project(name="silent_video")
    project.source_video = str(source)

    monkeypatch.setattr(ffmpeg, "validate", lambda: None)
    monkeypatch.setattr(
        ffmpeg,
        "probe",
        lambda path: MediaMetadata(
            path=path,
            duration=3.0,
            width=1280,
            height=720,
            video_streams=[VideoStream(index=0, codec="h264", width=1280, height=720, fps=30)],
            audio_streams=[],
        ),
    )

    with pytest.raises(ValidationError, match="audio"):
        service.validate_inputs(project, AutoPipelineOptions(mode="auto_full", run_asr=True))


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe")
def test_auto_pipeline_service_runs_end_to_end_offline(tmp_path):
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=640x360:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=660:sample_rate=48000",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
    )

    settings = AppSettings(
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        output_dir=str(tmp_path / "out"),
        cache_dir=str(tmp_path / "cache"),
        translation_provider="mock",
        tts_provider="silent",
    )
    ffmpeg = FfmpegService(settings.ffmpeg_path, settings.ffprobe_path)
    builder = FfmpegCommandBuilder(settings.ffmpeg_path)
    pipeline = RenderPipeline(ffmpeg, builder)
    service = AutoPipelineService(
        settings,
        ffmpeg,
        builder,
        pipeline,
        asr_factory=lambda model_name, device: FakeAsrService(),
    )

    project = Project(name="auto_pipeline_e2e")
    project.source_video = str(source)
    project.render_config.output_path = str(tmp_path / "out" / "final_auto_vi.mp4")
    project.render_config.burn_subtitles = True

    options = AutoPipelineOptions(
        mode="auto_full",
        run_asr=True,
        run_translation=True,
        run_tts=True,
        process_original_audio=True,
        burn_new_subtitles=True,
        export_video=True,
        target_language="vi",
        source_language="zh-CN",
        asr_language="zh",
        voice="vi-VN-HoaiMyNeural",
        tts_parallelism=1,
        tts_batch_lines=1,
    )

    result = service.run_full_auto_pipeline(project, options)

    assert Path(result.output_path).exists()
    assert Path(result.subtitle_path).exists()
    assert Path(result.subtitle_srt_path).exists()
    assert Path(result.dub_path).exists()
    assert result.steps["prepare"]["status"] == "done"
    assert result.steps["export"]["status"] == "done"
    assert result.steps["done"]["status"] == "done"
    assert len(result.project.subtitles["original"].segments) == 2
    assert len(result.project.subtitles["translated"].segments) == 2
    assert pytest.approx(4.0, abs=0.35) == ffmpeg.probe_duration(result.output_path)


def test_set_step_records_started_ended_and_duration(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    service = AutoPipelineService(
        settings,
        FakeFfmpegForExtractCache(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    service.started_at = monotonic()
    service.step_states = {
        key: {
            "label": label,
            "status": "pending",
            "progress": 0,
            "detail": "",
            "started_at": None,
            "ended_at": None,
            "duration_seconds": None,
        }
        for key, label in PIPELINE_STEPS
    }

    service._start_step("transcribe")
    state = service.step_states["transcribe"]
    assert state["started_at"] is not None
    assert state["ended_at"] is None

    service._complete_step("transcribe", "Nhận diện 3 dòng")
    state = service.step_states["transcribe"]
    assert state["ended_at"] is not None
    assert state["duration_seconds"] is not None
    assert state["duration_seconds"] >= 0.0


def test_eta_uses_realized_step_durations(tmp_path):
    settings = AppSettings(cache_dir=str(tmp_path / "cache"), output_dir=str(tmp_path / "out"))
    service = AutoPipelineService(
        settings,
        FakeFfmpegForExtractCache(),  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
    )
    service.started_at = monotonic()
    service.step_states = {
        key: {
            "label": label,
            "status": "pending",
            "progress": 0,
            "detail": "",
            "started_at": None,
            "ended_at": None,
            "duration_seconds": None,
        }
        for key, label in PIPELINE_STEPS
    }
    # transcribe đã chạy xong với thời lượng đo được -> ETA hiệu chỉnh theo trọng số.
    service.step_states["transcribe"].update(status="done", duration_seconds=12.0)
    service.step_states["prepare"].update(status="done", duration_seconds=1.0)

    eta = service._eta_seconds(overall_percent=30)

    assert eta is not None
    assert eta > 0


def test_metrics_file_written_and_logs_preserved(tmp_path):
    settings = AppSettings(
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
        translation_provider="mock",
        tts_provider="silent",
    )
    fake_ffmpeg = FakeFfmpegForExtractCache()
    service = AutoPipelineService(
        settings,
        fake_ffmpeg,  # type: ignore[arg-type]
        FfmpegCommandBuilder("ffmpeg"),
        FakeRenderPipelineForProgress(),  # type: ignore[arg-type]
        asr_factory=lambda model_name, device: FakeAsrService(),
    )
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video for metrics")
    service.started_at = monotonic()
    service.video_signature = service._video_signature(source)
    service.video_cache_dir = tmp_path / "cache" / "auto_pipeline" / service.video_signature
    service.video_cache_dir.mkdir(parents=True)
    service.step_states = {
        key: {
            "label": label,
            "status": "pending",
            "progress": 0,
            "detail": "",
            "started_at": None,
            "ended_at": None,
            "duration_seconds": None,
        }
        for key, label in PIPELINE_STEPS
    }
    service.on_log = service.logs.append

    project = Project(name="metrics_case")
    project.source_video = str(source)
    project.metadata = MediaMetadata(path=str(source), duration=12.0, width=640, height=360, fps=25)
    options = AutoPipelineOptions(mode="auto_full", asr_language="zh", reuse_cache=True)

    # Chạy bước nhận diện thật (qua _run_step để đo thời lượng) rồi tổng hợp metrics.
    service._run_step("transcribe", lambda: service.transcribe_speech(project, options))
    result = AutoPipelineResult(project=project)
    result.job_dir = str(service.video_cache_dir)
    result.logs = list(service.logs)
    service._finalize_metrics(result, project, "done")

    # metrics.json máy-đọc-được được ghi và phản chiếu vào result.
    assert result.metrics_path
    metrics_file = Path(result.metrics_path)
    assert metrics_file.exists()
    saved = json.loads(metrics_file.read_text(encoding="utf-8"))
    assert saved["status"] == "done"
    assert "steps" in saved and "cache" in saved
    assert result.metrics["total_seconds"] >= 0.0
    # Thời lượng bước transcribe được đo và lưu.
    assert saved["steps"]["transcribe"]["duration_seconds"] is not None
    # Cache miss của ASR được ghi nhận trong lần chạy đầu.
    assert saved["cache"].get("asr") == "miss"

    # Các dòng log text cũ vẫn còn nguyên định dạng "[auto] ...".
    assert any(line.startswith("[auto] step_start=") for line in service.logs)
    assert any(line.startswith("[auto] step_done=") for line in service.logs)
    assert any(line.startswith("[auto] transcribed_segment_count=") for line in service.logs)
    assert any(line.startswith("[auto] metrics_written=") for line in service.logs)

