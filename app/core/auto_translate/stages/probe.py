"""Probe stage: inspect the source media and extract the original audio track."""
from __future__ import annotations

from pathlib import Path

from app.core.auto_translate.artifacts import ProbeResult
from app.core.auto_translate.context import PipelineContext


class ProbeStage:
    """Probe the source video and extract its original audio.

    Single responsibility: turn the raw input file into the media facts the rest
    of the pipeline relies on (resolution/fps/duration via ffprobe) plus a clean
    stereo 48 kHz copy of the original audio.
    """

    def run(self, ctx: PipelineContext, *, source_duration: float) -> ProbeResult:
        video_meta = ctx.ffmpeg.probe_video(ctx.input_video)
        original_audio = ctx.cache_dir / "audio" / "original_audio.wav"
        self.extract_original_audio(ctx, original_audio)
        return ProbeResult(
            video_meta=video_meta,
            source_duration=float(source_duration),
            original_audio=original_audio,
        )

    def extract_original_audio(self, ctx: PipelineContext, output: Path) -> None:
        if output.exists() and output.stat().st_size > 44:
            try:
                duration = ctx.ffmpeg.probe_duration(str(output))
                if duration and float(duration) > 0.05:
                    ctx.log(f"Audio gốc: dùng cache {output} duration={duration:.2f}s")
                    return
            except Exception as exc:
                ctx.log(f"Audio gốc cache không hợp lệ, sẽ extract lại: {exc}")
        output.parent.mkdir(parents=True, exist_ok=True)
        ctx.log("Tách audio gốc stereo 48kHz.")
        command = [
            ctx.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            ctx.input_video,
            "-vn",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
        ctx.run_command(command)
        if not output.exists() or output.stat().st_size <= 44:
            raise RuntimeError(f"Extract audio thất bại, file rỗng hoặc không tồn tại: {output}")
        duration = ctx.ffmpeg.probe_duration(str(output))
        if not duration or float(duration) <= 0.05:
            raise RuntimeError(f"Extract audio thất bại, duration audio không hợp lệ: {output}")
        ctx.log(f"Audio gốc: đã extract và kiểm tra OK duration={duration:.2f}s -> {output}")
