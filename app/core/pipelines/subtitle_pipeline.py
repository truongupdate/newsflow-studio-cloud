from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.core.asr_segments import save_track_as_transcript_segments
from app.core.models.subtitle import SubtitleTrack
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.services.asr_service import AsrService
from app.core.services.ffmpeg_service import FfmpegService


class SubtitlePipeline:
    def __init__(self, ffmpeg: FfmpegService, builder: FfmpegCommandBuilder, asr: AsrService, cache_dir: str):
        self.ffmpeg = ffmpeg
        self.builder = builder
        self.asr = asr
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def transcribe_video(
        self,
        video_path: str,
        *,
        language: str | None = None,
        duration_seconds: float | None = None,
        on_progress: Callable[[int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> SubtitleTrack:
        self.ffmpeg.probe_video(video_path, require_audio=True)
        audio_path = self.cache_dir / "asr_input.wav"
        command = self.builder.build_extract_audio(video_path, str(audio_path))
        if on_progress:
            on_progress(1)
        self.ffmpeg.run_command(command)
        if on_progress:
            on_progress(5)
        track = self.asr.transcribe(
            str(audio_path),
            language=language,
            duration_seconds=duration_seconds,
            on_progress=lambda value: on_progress(5 + int(value * 0.95)) if on_progress else None,
            should_cancel=should_cancel,
        )
        save_track_as_transcript_segments(
            track, self.cache_dir / "transcript_segments.json", source="subtitle_pipeline"
        )
        return track
