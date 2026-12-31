import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.models.errors import AppError
from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.render.render_pipeline import RenderPipeline
from app.core.renderer import (
    estimate_render_eta,
    parse_ffmpeg_duration_seconds,
    parse_ffmpeg_speed,
    parse_ffmpeg_time_seconds,
    render_progress_percent,
)
from app.core.services.ffmpeg_service import FfmpegService


class FakeFfmpeg:
    def __init__(self):
        self.command = None
        self.audio_detail_include_volume: list[bool] = []

    def run_command(self, args, **kwargs):
        del kwargs
        self.command = args
        return 0

    def probe_duration(self, path):
        del path
        return 30.0

    def probe_audio_details(self, path, *, include_volume=True):
        self.audio_detail_include_volume.append(include_volume)
        return {
            "path": path,
            "duration": 30.0,
            "sample_rate": 48000,
            "channels": 2,
            "bitrate": 192000,
            "mean_volume_db": -18.0,
            "max_volume_db": -2.0,
            "codec": "aac",
        }


class FakeGpuFallbackFfmpeg(FakeFfmpeg):
    def __init__(self):
        super().__init__()
        self.calls = []

    def run_command(self, args, **kwargs):
        self.calls.append(args)
        on_stderr = kwargs.get("on_stderr")
        if len(self.calls) == 1:
            if on_stderr:
                on_stderr("[h264_nvenc @ 000000] Driver does not support the required nvenc API version.")
            raise AppError("ffmpeg chạy thất bại với mã thoát 1")
        self.command = args
        return 0


def test_render_pipeline_preview_smoke(tmp_path):
    fake = FakeFfmpeg()
    output = tmp_path / "preview.mp4"
    pipeline = RenderPipeline(fake, FfmpegCommandBuilder("ffmpeg"))

    result = pipeline.render(
        "input.mp4",
        str(output),
        VideoTransformConfig(aspect_preset="16:9"),
        AudioMixConfig(),
        RenderConfig.preview(str(output)),
    )

    assert result.exit_code == 0
    assert fake.command is not None
    assert str(output) in fake.command
    assert fake.audio_detail_include_volume
    assert set(fake.audio_detail_include_volume) == {False}


def test_render_pipeline_retries_without_gpu_when_nvenc_fails(monkeypatch, tmp_path):
    monkeypatch.setattr("app.core.render.render_pipeline.ffmpeg_encoder_available", lambda ffmpeg_path, encoder: True)
    fake = FakeGpuFallbackFfmpeg()
    output = tmp_path / "final.mp4"
    pipeline = RenderPipeline(fake, FfmpegCommandBuilder("ffmpeg"))
    render = RenderConfig.final(str(output))
    render.encoder = "h264_nvenc"
    render.use_gpu = True

    result = pipeline.render(
        "input.mp4",
        str(output),
        VideoTransformConfig(),
        AudioMixConfig(),
        render,
    )

    assert result.exit_code == 0
    assert len(fake.calls) == 2
    assert "h264_nvenc" in " ".join(fake.calls[0])
    assert "libx264" in " ".join(fake.calls[1])


def test_render_pipeline_falls_back_before_run_when_nvenc_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr("app.core.render.render_pipeline.ffmpeg_encoder_available", lambda ffmpeg_path, encoder: False)
    fake = FakeFfmpeg()
    output = tmp_path / "final.mp4"
    logs: list[str] = []
    pipeline = RenderPipeline(fake, FfmpegCommandBuilder("ffmpeg"))
    render = RenderConfig.final(str(output))
    render.encoder = "h264_nvenc"
    render.use_gpu = True

    result = pipeline.render(
        "input.mp4",
        str(output),
        VideoTransformConfig(),
        AudioMixConfig(),
        render,
        on_log=logs.append,
    )

    assert result.exit_code == 0
    assert fake.command is not None
    command_text = " ".join(fake.command)
    assert "libx264" in command_text
    assert "h264_nvenc" not in command_text
    assert any("gpu_encoder_unavailable=true" in item for item in logs)


def test_ffmpeg_progress_helpers_parse_time_speed_and_eta():
    line = "frame=123 fps=30 q=24 size=1024KiB time=00:01:00.50 bitrate=139.8kbits/s speed=2.00x"

    assert parse_ffmpeg_time_seconds(line) == 60.5
    assert parse_ffmpeg_speed(line) == "2.00x"
    assert parse_ffmpeg_duration_seconds("Duration: 00:02:00.00, start: 0.000000") == 120.0
    assert render_progress_percent(0.0, 120.0) == 1
    assert render_progress_percent(60.5, 120.0) == 50
    assert render_progress_percent(150.0, 120.0) == 99
    assert (
        estimate_render_eta(
            rendered_seconds=60.0,
            expected_duration=120.0,
            elapsed_seconds=30.0,
            speed_multiplier=2.0,
        )
        == 30.0
    )


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe")
def test_render_pipeline_duration_modes(tmp_path):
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
            "sine=frequency=880:sample_rate=48000",
            "-t",
            "5",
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
    pipeline = RenderPipeline(FfmpegService(), FfmpegCommandBuilder("ffmpeg"))

    final_output = tmp_path / "final.mp4"
    final_result = pipeline.render(
        str(source),
        str(final_output),
        VideoTransformConfig(),
        AudioMixConfig(),
        RenderConfig.final(str(final_output)),
    )
    assert final_result.exit_code == 0
    final_duration = FfmpegService().probe_duration(str(final_output))
    assert final_duration is not None and pytest.approx(5.0, abs=0.35) == final_duration

    range_output = tmp_path / "range.mp4"
    range_render = RenderConfig.final(str(range_output))
    range_render.use_timeline_range = True
    range_render.clip_start_ms = 1000
    range_render.clip_end_ms = 3000
    range_result = pipeline.render(
        str(source),
        str(range_output),
        VideoTransformConfig(),
        AudioMixConfig(),
        range_render,
    )
    assert range_result.exit_code == 0
    range_duration = FfmpegService().probe_duration(str(range_output))
    assert range_duration is not None and pytest.approx(2.0, abs=0.35) == range_duration

    preview_output = tmp_path / "preview.mp4"
    preview_render = RenderConfig.preview(str(preview_output))
    preview_render.preview_seconds = 2
    preview_result = pipeline.render(
        str(source),
        str(preview_output),
        VideoTransformConfig(),
        AudioMixConfig(),
        preview_render,
    )
    assert preview_result.exit_code == 0
    preview_duration = FfmpegService().probe_duration(str(preview_output))
    assert preview_duration is not None and pytest.approx(2.0, abs=0.35) == preview_duration


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe")
def test_render_pipeline_with_longer_dub_keeps_source_duration(tmp_path):
    source = tmp_path / "source.mp4"
    dub = tmp_path / "dub.wav"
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
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "5",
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
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000",
            "-t",
            "9",
            "-c:a",
            "pcm_s16le",
            str(dub),
        ],
        check=True,
        capture_output=True,
    )

    pipeline = RenderPipeline(FfmpegService(), FfmpegCommandBuilder("ffmpeg"))
    output = tmp_path / "final_with_dub.mp4"
    render = RenderConfig.final(str(output))
    render.expected_output_duration_ms = 5000
    result = pipeline.render(
        str(source),
        str(output),
        VideoTransformConfig(),
        AudioMixConfig(
            dub_path=str(dub),
            dub_audio_volume=1.5,
            original_audio_volume=0.35,
            duck_original_audio_when_dub=True,
            normalize_loudness=True,
        ),
        render,
    )

    assert result.exit_code == 0
    duration = FfmpegService().probe_duration(str(output))
    assert duration is not None and pytest.approx(5.0, abs=0.35) == duration
