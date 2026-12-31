from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

from app.config.paths import LOGS_DIR
from app.core.models.errors import AppError, OperationCancelledError
from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.render.ffmpeg_builder import (
    FfmpegCommandBuilder,
    cpu_fallback_encoder,
    ffmpeg_encoder_available,
    format_command,
    is_gpu_encoder,
)
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.process_control import cleanup_partial_file
from app.core.services.subtitle_service import SubtitleService

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class RenderResult:
    output_path: str
    command: list[str]
    exit_code: int


class RenderPipeline:
    def __init__(self, ffmpeg: FfmpegService, builder: FfmpegCommandBuilder):
        self.ffmpeg = ffmpeg
        self.builder = builder
        self.subtitle_service = SubtitleService()

    def build_command(
        self,
        input_path: str,
        output_path: str,
        transform: VideoTransformConfig,
        audio: AudioMixConfig,
        render: RenderConfig,
    ) -> list[str]:
        return self.builder.build_render(
            input_path,
            output_path,
            transform=transform,
            audio=audio,
            render=render,
        )

    def render(
        self,
        input_path: str,
        output_path: str,
        transform: VideoTransformConfig,
        audio: AudioMixConfig,
        render: RenderConfig,
        *,
        on_log=None,
        cancel_event: Event | None = None,
    ) -> RenderResult:
        source_duration = self.ffmpeg.probe_duration(input_path)
        if render.expected_output_duration_ms is None and source_duration is not None:
            render.expected_output_duration_ms = int(source_duration * 1000)
        active_render, fallback_reason = self._render_config_for_available_encoder(render)
        command = self.build_command(input_path, output_path, transform, audio, active_render)
        job_log_path = self._make_job_log_path(output_path)
        job_log_path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_lines: list[str] = []

        def _emit(message: str) -> None:
            logger.info(message)
            with job_log_path.open("a", encoding="utf-8") as handle:
                handle.write(message.rstrip() + "\n")
            if not message.startswith("[render]"):
                ffmpeg_lines.append(message)
                if len(ffmpeg_lines) > 200:
                    del ffmpeg_lines[: len(ffmpeg_lines) - 200]
            if on_log:
                on_log(message)

        diagnostics = self._collect_diagnostics(
            input_path,
            output_path,
            audio,
            render,
            command,
            job_log_path,
            source_duration=source_duration,
        )
        if fallback_reason:
            diagnostics.insert(2, fallback_reason)
        for line in diagnostics:
            _emit(line)

        try:
            exit_code = self.ffmpeg.run_command(command, on_stderr=_emit, cancel_event=cancel_event)
        except OperationCancelledError:
            # Người dùng hủy: không retry GPU->CPU, dọn output dở dang rồi raise tiếp.
            cleanup_partial_file(output_path)
            raise
        except AppError as exc:
            if not self._should_retry_without_gpu(active_render, ffmpeg_lines, exc):
                raise
            retry_encoder = cpu_fallback_encoder(active_render.encoder)
            _emit(f"[render] gpu_encoder_failed=true retrying_with_encoder={retry_encoder}")
            retry_render = RenderConfig.from_dict(active_render.to_dict())
            retry_render.use_gpu = False
            retry_render.encoder = retry_encoder
            with contextlib.suppress(FileNotFoundError):
                Path(output_path).unlink()
            command = self.build_command(input_path, output_path, transform, audio, retry_render)
            _emit(f"[render] retry_ffmpeg_command={format_command(command)}")
            try:
                exit_code = self.ffmpeg.run_command(command, on_stderr=_emit, cancel_event=cancel_event)
            except OperationCancelledError:
                cleanup_partial_file(output_path)
                raise

        output_duration = self.ffmpeg.probe_duration(output_path)
        _emit(f"[render] output_duration_seconds={output_duration}")
        with contextlib.suppress(Exception):
            details = self.ffmpeg.probe_audio_details(output_path, include_volume=False)
            _emit(
                "[render] output_audio duration={duration} sample_rate={sample_rate} channels={channels} "
                "bitrate={bitrate} mean_db={mean_volume_db} max_db={max_volume_db}".format(**details)
            )
        return RenderResult(output_path=output_path, command=command, exit_code=exit_code)

    def _collect_diagnostics(
        self,
        input_path: str,
        output_path: str,
        audio: AudioMixConfig,
        render: RenderConfig,
        command: list[str],
        job_log_path: Path,
        source_duration: float | None,
    ) -> list[str]:
        lines = [
            f"[render] job_log={job_log_path}",
            f"[render] mode={render.quality} use_timeline_range={render.use_timeline_range} "
            f"clip_start_ms={render.clip_start_ms} clip_end_ms={render.clip_end_ms} preview_seconds={render.preview_seconds}",
            f"[render] ffmpeg_command={format_command(command)}",
        ]
        lines.append(f"[render] input_duration_seconds={source_duration}")
        with contextlib.suppress(Exception):
            source_audio = self.ffmpeg.probe_audio_details(input_path, include_volume=False)
            lines.append(
                "[render] source_audio duration={duration} sample_rate={sample_rate} channels={channels} "
                "bitrate={bitrate} mean_db={mean_volume_db} max_db={max_volume_db}".format(**source_audio)
            )
        if audio.dub_path:
            dub_duration = self.ffmpeg.probe_duration(audio.dub_path)
            lines.append(f"[render] dub_duration_seconds={dub_duration} path={audio.dub_path}")
            with contextlib.suppress(Exception):
                dub_audio = self.ffmpeg.probe_audio_details(audio.dub_path, include_volume=False)
                lines.append(
                    "[render] dub_audio duration={duration} sample_rate={sample_rate} channels={channels} "
                    "bitrate={bitrate} mean_db={mean_volume_db} max_db={max_volume_db}".format(**dub_audio)
                )
        if audio.bgm_path:
            bgm_duration = self.ffmpeg.probe_duration(audio.bgm_path)
            lines.append(f"[render] bgm_duration_seconds={bgm_duration} path={audio.bgm_path}")
        subtitle_info = self._subtitle_diagnostics(render.subtitle_path)
        if subtitle_info:
            lines.extend(subtitle_info)
        expected_duration = self._expected_output_duration_seconds(source_duration, render)
        lines.append(f"[render] expected_output_duration_seconds={expected_duration}")
        filter_complex = self._find_arg(command, "-filter_complex")
        if filter_complex:
            lines.append(f"[render] filter_complex={filter_complex}")
        vf = self._find_arg(command, "-vf")
        if vf:
            lines.append(f"[render] video_filter={vf}")
        return lines

    def _subtitle_diagnostics(self, subtitle_path: str) -> list[str]:
        if not subtitle_path or not Path(subtitle_path).exists():
            return []
        try:
            track = self.subtitle_service.import_file(subtitle_path, name="render_debug")
        except Exception as exc:
            return [f"[render] subtitle_path={subtitle_path} subtitle_probe_error={exc}"]
        stats = self.subtitle_service.describe_track(track)
        return [
            f"[render] subtitle_path={subtitle_path}",
            f"[render] subtitle_count={stats['count']} subtitle_first_start_ms={stats['first_start_ms']} "
            f"subtitle_last_end_ms={stats['last_end_ms']} subtitle_style={stats['style']}",
        ]

    def _expected_output_duration_seconds(self, source_duration: float | None, render: RenderConfig) -> float | None:
        duration = None if source_duration is None else source_duration
        if render.use_timeline_range and render.clip_duration_ms() is not None:
            duration = render.clip_duration_ms() / 1000
        elif render.expected_output_duration_ms:
            duration = render.expected_output_duration_ms / 1000
        if duration is None:
            return None
        if render.quality == "preview" and render.preview_seconds > 0:
            duration = min(duration, float(render.preview_seconds))
        return duration

    def _make_job_log_path(self, output_path: str) -> Path:
        stem = Path(output_path).stem or "render"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return LOGS_DIR / "render_jobs" / f"{stem}_{timestamp}.log"

    def _find_arg(self, args: list[str], flag: str) -> str:
        with contextlib.suppress(ValueError, IndexError):
            index = args.index(flag)
            return args[index + 1]
        return ""

    def _render_config_for_available_encoder(self, render: RenderConfig) -> tuple[RenderConfig, str]:
        encoder = (render.encoder or "").strip()
        if not is_gpu_encoder(encoder):
            return render, ""
        if not render.use_gpu:
            fallback = cpu_fallback_encoder(encoder)
            retry_render = RenderConfig.from_dict(render.to_dict())
            retry_render.use_gpu = False
            retry_render.encoder = fallback
            return retry_render, ""
        if ffmpeg_encoder_available(self.builder.ffmpeg_path, encoder):
            return render, ""
        fallback = cpu_fallback_encoder(encoder)
        retry_render = RenderConfig.from_dict(render.to_dict())
        retry_render.use_gpu = False
        retry_render.encoder = fallback
        return (
            retry_render,
            f"[render] gpu_encoder_unavailable=true requested_encoder={encoder} fallback_encoder={fallback}",
        )

    def _should_retry_without_gpu(
        self, render: RenderConfig, ffmpeg_lines: list[str], error: AppError | None = None
    ) -> bool:
        if not is_gpu_encoder(render.encoder):
            return False
        details = ""
        if error is not None:
            details = f"\n{getattr(error, 'message', '')}\n{getattr(error, 'details', '')}"
        stderr = ("\n".join(ffmpeg_lines) + details).lower()
        markers = (
            "nvenc",
            "cuda",
            "no capable devices found",
            "cannot load libcuda",
            "failed loading nvenc",
            "nvidia driver",
            "could not open encoder",
            "driver does not support the required nvenc api version",
            "minimum required nvidia driver",
        )
        return any(marker in stderr for marker in markers)
