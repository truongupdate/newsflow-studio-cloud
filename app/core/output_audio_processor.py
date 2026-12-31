from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event
from typing import Any, Literal

from app.core.models.errors import ValidationError
from app.core.render.ffmpeg_builder import LIMITER_FILTER, LOUDNORM_FILTER
from app.core.services.ffmpeg_service import FfmpegService

AudioOutputMode = Literal["replace", "ducking_mix", "subtitles_only"]
LogCallback = Callable[[str], None]


@dataclass(slots=True)
class OutputAudioOptions:
    mode: AudioOutputMode = "ducking_mix"
    ducking_db: float = -18.0
    original_volume: float = 1.0
    voice_volume: float = 1.0
    normalize_loudness: bool = True
    audio_bitrate: str = "192k"
    sample_rate: int = 48000

    def normalized(self) -> OutputAudioOptions:
        mode = str(self.mode or "ducking_mix").strip().lower()
        if mode not in {"replace", "ducking_mix", "subtitles_only"}:
            mode = "ducking_mix"
        return OutputAudioOptions(
            mode=mode,  # type: ignore[arg-type]
            ducking_db=max(-36.0, min(-3.0, float(self.ducking_db if self.ducking_db is not None else -18.0))),
            original_volume=max(
                0.0, min(4.0, float(self.original_volume if self.original_volume is not None else 1.0))
            ),
            voice_volume=max(0.0, min(4.0, float(self.voice_volume if self.voice_volume is not None else 1.0))),
            normalize_loudness=bool(self.normalize_loudness),
            audio_bitrate=str(self.audio_bitrate or "192k").strip() or "192k",
            sample_rate=max(8000, min(192000, int(self.sample_rate or 48000))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class OutputAudioResult:
    original_audio: str
    voice_audio: str
    output_audio: str
    mode: str
    target_duration: float
    processed_seconds: float
    command: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["target_duration"] = round(float(self.target_duration), 3)
        data["processed_seconds"] = round(float(self.processed_seconds), 3)
        return data


class OutputAudioProcessor:
    def __init__(self, ffmpeg: FfmpegService | None = None):
        self.ffmpeg = ffmpeg or FfmpegService()

    def process(
        self,
        original_audio_path: str,
        full_voice_track_path: str,
        output_audio_path: str,
        *,
        target_duration_seconds: float | None = None,
        options: OutputAudioOptions | None = None,
        cancel_event: Event | None = None,
        on_log: LogCallback | None = None,
    ) -> OutputAudioResult:
        opts = (options or OutputAudioOptions()).normalized()
        original = self.ffmpeg.validate_input_file(original_audio_path, known_media_only=True, min_size_bytes=32)
        voice = Path(full_voice_track_path).expanduser()
        if opts.mode != "subtitles_only":
            voice = self.ffmpeg.validate_input_file(full_voice_track_path, known_media_only=True, min_size_bytes=32)
        output = Path(output_audio_path).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        target_duration = self._resolve_target_duration(str(original), target_duration_seconds)
        warnings: list[str] = []
        if opts.mode == "subtitles_only":
            warnings.append("Mode giữ audio gốc: không dùng full_voice_track, chỉ chuẩn hóa/cắt duration audio gốc.")
        self._log(
            on_log,
            f"Audio output: mode={opts.mode}, duration={target_duration:.3f}s, "
            f"voice_volume={opts.voice_volume:.2f}, original_volume={opts.original_volume:.2f}, "
            f"ducking={opts.ducking_db:.1f}dB.",
        )
        command = self.build_command(
            str(original),
            str(voice),
            str(output),
            target_duration_seconds=target_duration,
            options=opts,
        )
        started = time.monotonic()
        try:
            self.ffmpeg.run_command(
                command, on_stderr=lambda line: self._log(on_log, f"FFmpeg: {line}"), cancel_event=cancel_event
            )
        except Exception as exc:
            self._log(on_log, f"Audio output lỗi: {exc}")
            raise
        elapsed = time.monotonic() - started
        self._log(on_log, f"Audio output hoàn tất: {output}")
        return OutputAudioResult(
            original_audio=str(original),
            voice_audio=str(voice) if opts.mode != "subtitles_only" else "",
            output_audio=str(output),
            mode=opts.mode,
            target_duration=target_duration,
            processed_seconds=elapsed,
            command=command,
            warnings=warnings,
        )

    def build_command(
        self,
        original_audio_path: str,
        full_voice_track_path: str,
        output_audio_path: str,
        *,
        target_duration_seconds: float,
        options: OutputAudioOptions,
    ) -> list[str]:
        opts = options.normalized()
        target = max(0.01, float(target_duration_seconds or 0.01))
        args = [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            original_audio_path,
        ]
        if opts.mode != "subtitles_only":
            args.extend(["-i", full_voice_track_path])
        graph = self._build_filter_graph(opts, target)
        args.extend(["-filter_complex", graph, "-map", "[aout]"])
        args.extend(_audio_codec_args(output_audio_path, opts.audio_bitrate))
        args.append(output_audio_path)
        return args

    def _build_filter_graph(self, options: OutputAudioOptions, target_duration: float) -> str:
        opts = options.normalized()
        original_base = (
            f"aresample={opts.sample_rate}:async=1:first_pts=0,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "asetpts=PTS-STARTPTS"
        )
        voice_base = original_base
        if opts.mode == "replace":
            parts = [
                f"[1:a]{voice_base},volume={opts.voice_volume:.3f}[voice]",
                f"[voice]{_final_audio_chain(target_duration, opts)}[aout]",
            ]
            return ";".join(parts)
        if opts.mode == "subtitles_only":
            parts = [
                f"[0:a]{original_base},volume={opts.original_volume:.3f}[orig]",
                f"[orig]{_final_audio_chain(target_duration, opts)}[aout]",
            ]
            return ";".join(parts)

        duck_ratio = _ducking_ratio_from_db(opts.ducking_db)
        parts = [
            f"[0:a]{original_base},volume={opts.original_volume:.3f}[orig]",
            f"[1:a]{voice_base},volume={opts.voice_volume:.3f},asplit=2[voice_mix][voice_sc]",
            (
                f"[orig][voice_sc]sidechaincompress=threshold=0.015:ratio={duck_ratio:.3f}:"
                "attack=12:release=260:makeup=1[orig_duck]"
            ),
            ("[orig_duck][voice_mix]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[mix]"),
            f"[mix]{_final_audio_chain(target_duration, opts)}[aout]",
        ]
        return ";".join(parts)

    def _resolve_target_duration(self, original_audio_path: str, target_duration_seconds: float | None) -> float:
        if target_duration_seconds and target_duration_seconds > 0:
            return float(target_duration_seconds)
        duration = self.ffmpeg.probe_duration(original_audio_path)
        if duration is None or duration <= 0:
            raise ValidationError("Không xác định được duration audio/video gốc để xuất final_audio.")
        return float(duration)

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


def _final_audio_chain(target_duration: float, options: OutputAudioOptions) -> str:
    target = max(0.01, float(target_duration or 0.01))
    filters = [f"atrim=0:{target:.3f}", f"apad=whole_dur={target:.3f}"]
    if options.normalize_loudness:
        filters.extend([LOUDNORM_FILTER, LIMITER_FILTER])
    else:
        filters.append(LIMITER_FILTER)
    filters.extend(
        [
            f"aresample={max(8000, min(192000, int(options.sample_rate or 48000)))}:async=0",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
        ]
    )
    return ",".join(filters)


def _ducking_ratio_from_db(ducking_db: float) -> float:
    reduction = abs(max(-36.0, min(-3.0, float(ducking_db or -18.0))))
    # sidechaincompress is dynamic, so this maps the requested reduction to a
    # practical ratio without pretending to produce exact dB attenuation.
    return max(2.0, min(20.0, math.pow(10.0, reduction / 20.0)))


def _audio_codec_args(output_audio_path: str, audio_bitrate: str) -> list[str]:
    suffix = Path(output_audio_path).suffix.lower()
    if suffix == ".wav":
        return ["-c:a", "pcm_s16le"]
    if suffix in {".aac", ".m4a", ".mp4"}:
        return ["-c:a", "aac", "-b:a", str(audio_bitrate or "192k")]
    # Keep default usable for unknown extension.
    return ["-c:a", "aac", "-b:a", str(audio_bitrate or "192k")]
