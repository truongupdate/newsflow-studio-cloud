from __future__ import annotations

import logging
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from threading import Event

from app.core.old_subtitle_cleaner import SubtitleCleanOptions, append_cleaner_filter_graph
from app.core.render.ffmpeg_builder import (
    cpu_fallback_encoder,
    gpu_encoder_family,
    is_gpu_encoder,
    normalize_crf,
    normalize_encoder_preset,
    video_encoder_quality_args,
)
from app.core.services.process_control import (
    cleanup_partial_file,
    new_process_group_popen_kwargs,
    terminate_process_tree,
)
from app.core.subtitle_overlay import _compact_regions_for_fast_render, _timed_extra_clean_regions

logger = logging.getLogger("ai_video_factory.renderer")
SUBTITLE_BLUR_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "ffmpeg_subtitle_blur.log"
FINAL_RENDER_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "ffmpeg_render.log"


@dataclass(slots=True)
class RenderPreset:
    name: str
    ratio: str = "source"
    resolution: str = "1080p"
    fps: float | None = None
    crf: int = 20
    encoder: str = "libx264"
    burn_subtitles: bool = True
    subtitle_style: str = "YouTube review"
    original_audio_volume: float = 0.25


DEFAULT_RENDER_PRESETS: dict[str, RenderPreset] = {
    "YouTube 16:9": RenderPreset("YouTube 16:9", ratio="16:9", resolution="1080p", crf=20),
    "Shorts/TikTok 9:16": RenderPreset("Shorts/TikTok 9:16", ratio="9:16", resolution="1080p", crf=22),
    "Facebook 1:1": RenderPreset("Facebook 1:1", ratio="1:1", resolution="1080p", crf=22),
    "Preview nhanh": RenderPreset("Preview nhanh", ratio="source", resolution="720p", crf=30, encoder="libx264"),
}


@dataclass(slots=True)
class FinalRenderOptions:
    ratio: str = "source"
    resolution: str = "source"
    fps: int = 0
    encoder: str = "libx264"
    video_bitrate: str = ""
    audio_bitrate: str = "192k"
    ffmpeg_preset: str = "medium"
    crf: int = 20
    source_audio_mode: str = "keep"
    source_audio_volume: float = 0.25
    use_voice: bool = False
    voice_align: bool = True
    freeze_if_voice_longer: bool = False
    pad_voice_silence: bool = True
    burn_subtitle: bool = False
    subtitle_path: str = ""
    blur_enabled: bool = False
    clean_options: SubtitleCleanOptions | None = None
    extra_clean_regions: list[SubtitleCleanOptions] = field(default_factory=list)
    watermark_enabled: bool = False
    watermark_path: str = ""
    watermark_position: str = "bottom-right"
    intro_path: str = ""
    outro_path: str = ""
    preview_seconds: int = 0
    source_width: int = 0
    source_height: int = 0
    source_duration: float = 0.0
    voice_duration: float = 0.0
    has_source_audio: bool = True

    def to_dict(self) -> dict:
        payload = asdict(self)
        if self.clean_options:
            payload["clean_options"] = asdict(self.clean_options)
        return payload


@dataclass(slots=True)
class RenderProgress:
    percent: int
    elapsed_seconds: float
    eta_seconds: float | None
    rendered_seconds: float
    message: str
    speed: str = ""


class Renderer:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def build_command(
        self,
        input_path: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        voice_path: str = "",
        preset: RenderPreset | None = None,
        watermark_path: str = "",
        intro_path: str = "",
        outro_path: str = "",
    ) -> list[str]:
        del intro_path, outro_path
        preset = preset or DEFAULT_RENDER_PRESETS["YouTube 16:9"]
        if not Path(input_path).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = [self.ffmpeg_path, "-y", "-hide_banner", "-i", input_path]
        voice_index = None
        watermark_index = None
        if voice_path:
            voice_index = 1
            args.extend(["-i", voice_path])
        if watermark_path:
            watermark_index = 2 if voice_index is not None else 1
            args.extend(["-i", watermark_path])
        filter_parts: list[str] = []
        video_label = "[0:v]"
        video_filters = self._video_filters(preset)
        if subtitle_path and preset.burn_subtitles:
            video_filters.append(f"subtitles='{_escape_filter_path(subtitle_path)}'")
        if video_filters:
            filter_parts.append(f"{video_label}{','.join(video_filters)}[vbase]")
            video_label = "[vbase]"
        if watermark_index is not None:
            filter_parts.append(f"{video_label}[{watermark_index}:v]overlay=W-w-32:H-h-32[vout]")
            video_label = "[vout]"
        audio_label = "0:a?"
        if voice_index is not None:
            filter_parts.append(
                f"[0:a]volume={preset.original_audio_volume:.3f}[orig];"
                f"[{voice_index}:a]volume=1.0[voice];"
                "[orig][voice]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[aout]"
            )
            audio_label = "[aout]"
        if filter_parts:
            args.extend(["-filter_complex", ";".join(filter_parts)])
        args.extend(["-map", video_label, "-map", audio_label])
        if preset.fps:
            args.extend(["-r", f"{preset.fps:.3f}"])
        args.extend(["-c:v", preset.encoder])
        args.extend(video_encoder_quality_args(preset.encoder, normalize_crf(preset.crf, default=22), "medium"))
        args.extend(
            [
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-max_muxing_queue_size",
                "1024",
                "-movflags",
                "+faststart",
                output_path,
            ]
        )
        return args

    def render(
        self,
        input_path: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        voice_path: str = "",
        preset: RenderPreset | None = None,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> str:
        preset = self._preset_with_available_encoder(preset or DEFAULT_RENDER_PRESETS["YouTube 16:9"], on_log)
        args = self.build_command(
            input_path, output_path, subtitle_path=subtitle_path, voice_path=voice_path, preset=preset
        )
        logger.info("Run render command: %s", subprocess.list2cmdline(args))
        expected_duration: float | None = None
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **new_process_group_popen_kwargs(),
        )
        assert process.stderr is not None
        stderr_tail: list[str] = []
        for line in process.stderr:
            if cancel_event and cancel_event.is_set():
                terminate_process_tree(process)
                cleanup_partial_file(output_path)
                raise RuntimeError("Đã hủy render.")
            clean = line.rstrip()
            stderr_tail.append(clean)
            stderr_tail = stderr_tail[-120:]
            if on_log:
                on_log(clean)
            duration = parse_ffmpeg_duration_seconds(clean)
            if duration is not None:
                expected_duration = duration
            progress = parse_ffmpeg_progress(clean, expected_duration=expected_duration)
            if progress is not None and on_progress:
                speed = parse_ffmpeg_speed(clean)
                speed_text = f" | speed={speed}" if speed else ""
                on_progress(progress, f"Đang render {progress}%{speed_text}")
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError("\n".join(stderr_tail[-25:]) or f"FFmpeg render lỗi mã {return_code}")
        if on_progress:
            on_progress(100, "Render hoàn tất")
        return output_path

    def _preset_with_available_encoder(
        self, preset: RenderPreset, on_log: Callable[[str], None] | None
    ) -> RenderPreset:
        if not is_gpu_encoder(preset.encoder) or ffmpeg_encoder_available(self.ffmpeg_path, preset.encoder):
            return preset
        fallback = replace(preset, encoder=cpu_fallback_encoder(preset.encoder))
        if on_log:
            on_log(f"Không thấy encoder {preset.encoder} trong FFmpeg, tự chuyển sang {fallback.encoder}.")
        return fallback

    def _video_filters(self, preset: RenderPreset) -> list[str]:
        filters: list[str] = []
        size = {"720p": 720, "1080p": 1080, "1440p": 1440}.get(preset.resolution)
        if preset.ratio == "16:9":
            height = size or 1080
            width = _even(int(height * 16 / 9))
            filters.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
            filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
        elif preset.ratio == "9:16":
            height = size or 1920
            width = _even(int(height * 9 / 16))
            filters.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
            filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
        elif preset.ratio == "1:1":
            side = size or 1080
            filters.append(f"scale={side}:{side}:force_original_aspect_ratio=decrease")
            filters.append(f"pad={side}:{side}:(ow-iw)/2:(oh-ih)/2:black")
        elif size:
            filters.append(f"scale=-2:{size}")
        return filters


class FinalVideoRenderer:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path
        self._process: subprocess.Popen | None = None

    def build_command(
        self,
        input_video: str,
        output_path: str,
        *,
        voice_path: str = "",
        options: FinalRenderOptions | None = None,
    ) -> list[str]:
        options = options or FinalRenderOptions()
        source = Path(input_video)
        if not source.exists():
            raise FileNotFoundError(f"Không tìm thấy video nguồn: {input_video}")
        if voice_path and not Path(voice_path).exists():
            raise FileNotFoundError(f"Không tìm thấy audio voice-over: {voice_path}")
        if options.subtitle_path and not Path(options.subtitle_path).exists():
            raise FileNotFoundError(f"Không tìm thấy subtitle: {options.subtitle_path}")
        if options.watermark_enabled and options.watermark_path and not Path(options.watermark_path).exists():
            raise FileNotFoundError(f"Không tìm thấy ảnh watermark: {options.watermark_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        expected_duration = self.expected_duration(options)
        if (
            voice_path
            and options.use_voice
            and options.voice_duration > options.source_duration + 0.35
            and not options.freeze_if_voice_longer
            and options.source_duration > 0
        ):
            raise RuntimeError(
                f"Voice dài hơn video ({options.voice_duration:.2f}s > {options.source_duration:.2f}s). "
                "Hãy bật kéo dài video bằng freeze frame hoặc chọn voice ngắn hơn."
            )

        args = [self.ffmpeg_path, "-y", "-hide_banner", "-i", input_video]
        voice_index = None
        watermark_index = None
        if voice_path and options.use_voice:
            voice_index = len(args)  # marker only; overwritten below
            args.extend(["-i", voice_path])
            voice_index = 1
        if options.watermark_enabled and options.watermark_path:
            watermark_index = 1 + (1 if voice_index is not None else 0)
            args.extend(["-loop", "1", "-i", options.watermark_path])

        filter_parts: list[str] = []
        video_label = "[0:v:0]"
        if options.blur_enabled:
            if options.clean_options and options.clean_options.any_enabled():
                video_label = append_cleaner_filter_graph(
                    filter_parts,
                    video_label,
                    "oldsub",
                    options.clean_options,
                    canvas_width=options.source_width,
                    canvas_height=options.source_height,
                )
            for index, region in enumerate(
                _compact_regions_for_fast_render(
                    _timed_extra_clean_regions(options.extra_clean_regions or []),
                    render_speed=options.ffmpeg_preset,
                )
            ):
                if not region.any_enabled():
                    continue
                video_label = append_cleaner_filter_graph(
                    filter_parts,
                    video_label,
                    f"ocrsub{index}",
                    region,
                    canvas_width=options.source_width,
                    canvas_height=options.source_height,
                )
        video_filters = _final_video_filters(options)
        if (
            expected_duration > options.source_duration + 0.05
            and options.freeze_if_voice_longer
            and options.source_duration > 0
        ):
            extra = max(0.0, expected_duration - options.source_duration)
            video_filters.append(f"tpad=stop_mode=clone:stop_duration={extra:.3f}")
        if video_filters:
            filter_parts.append(f"{video_label}{','.join(video_filters)}[vbase]")
            video_label = "[vbase]"
        if watermark_index is not None:
            overlay = _watermark_overlay_expr(options.watermark_position)
            filter_parts.append(f"{video_label}[{watermark_index}:v]overlay={overlay}:format=auto:shortest=1[vwm]")
            video_label = "[vwm]"
        if options.burn_subtitle and options.subtitle_path:
            filter_parts.append(f"{video_label}subtitles='{_escape_filter_path(options.subtitle_path)}'[vsub]")
            video_label = "[vsub]"
        if video_label != "[vout]":
            filter_parts.append(f"{video_label}format=yuv420p[vout]")
            video_label = "[vout]"

        audio_label = self._append_audio_graph(
            filter_parts, voice_index=voice_index, options=options, expected_duration=expected_duration
        )
        if filter_parts:
            args.extend(["-filter_complex", ";".join(filter_parts)])
        args.extend(["-map", video_label])
        if audio_label:
            args.extend(["-map", audio_label])
        else:
            args.append("-an")
        if options.preview_seconds > 0:
            args.extend(["-t", str(options.preview_seconds)])
        if options.fps > 0:
            args.extend(["-r", str(options.fps)])
        args.extend(["-c:v", options.encoder])
        if options.video_bitrate.strip():
            args.extend(["-b:v", options.video_bitrate.strip()])
        else:
            args.extend(
                video_encoder_quality_args(
                    options.encoder, normalize_crf(options.crf, default=22), options.ffmpeg_preset
                )
            )
        if options.video_bitrate.strip():
            args.extend(["-preset", _normalize_encoder_preset(options.encoder, options.ffmpeg_preset)])
        args.extend(["-pix_fmt", "yuv420p"])
        if audio_label:
            args.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k"])
        args.extend(["-max_muxing_queue_size", "1024", "-movflags", "+faststart", output_path])
        return args

    def render(
        self,
        input_video: str,
        output_path: str,
        *,
        voice_path: str = "",
        options: FinalRenderOptions | None = None,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[RenderProgress], None] | None = None,
    ) -> str:
        options = self._options_with_available_encoder(options or FinalRenderOptions(), on_log)
        main_output = output_path
        temp_main = ""
        if options.intro_path or options.outro_path:
            temp_main = str(Path(output_path).with_suffix(".main_render.mp4"))
            main_output = temp_main
        command = self.build_command(input_video, main_output, voice_path=voice_path, options=options)
        try:
            self._run_ffmpeg(
                command,
                expected_duration=options.preview_seconds or self.expected_duration(options),
                cancel_event=cancel_event,
                on_log=on_log,
                on_progress=on_progress,
                stage="Render chính",
            )
        except RuntimeError as exc:
            if not _should_retry_without_gpu(options.encoder, str(exc)):
                raise
            options = replace(options, encoder=cpu_fallback_encoder(options.encoder))
            if on_log:
                on_log(f"GPU encoder lỗi, render lại bằng {options.encoder}.")
            command = self.build_command(input_video, main_output, voice_path=voice_path, options=options)
            self._run_ffmpeg(
                command,
                expected_duration=options.preview_seconds or self.expected_duration(options),
                cancel_event=cancel_event,
                on_log=on_log,
                on_progress=on_progress,
                stage="Render chính CPU",
            )
        if temp_main:
            concat_inputs = [path for path in [options.intro_path, temp_main, options.outro_path] if path]
            concat_command = self._build_concat_command(concat_inputs, output_path, options)
            self._run_ffmpeg(
                concat_command,
                expected_duration=0.0,
                cancel_event=cancel_event,
                on_log=on_log,
                on_progress=on_progress,
                stage="Ghép intro/outro",
            )
        target = Path(output_path)
        if not target.exists() or target.stat().st_size <= 0:
            raise RuntimeError(f"FFmpeg không tạo được output MP4: {output_path}")
        return output_path

    def _options_with_available_encoder(
        self,
        options: FinalRenderOptions,
        on_log: Callable[[str], None] | None,
    ) -> FinalRenderOptions:
        if not is_gpu_encoder(options.encoder) or ffmpeg_encoder_available(self.ffmpeg_path, options.encoder):
            return options
        fallback = replace(options, encoder=cpu_fallback_encoder(options.encoder))
        if on_log:
            on_log(f"Không thấy encoder {options.encoder} trong FFmpeg, tự chuyển sang {fallback.encoder}.")
        return fallback

    def cancel(self) -> None:
        # Capture into a local: the worker thread may set self._process = None
        # concurrently (in its finally block), so reading the attribute twice
        # could otherwise raise AttributeError on a None dereference.
        process = self._process
        if process is not None and process.poll() is None:
            # Hạ cả cây tiến trình con (Windows: taskkill /T /F) để không còn
            # ffmpeg mồ côi chạy ngầm sau khi người dùng bấm Dừng.
            terminate_process_tree(process)

    def expected_duration(self, options: FinalRenderOptions) -> float:
        base = max(0.0, float(options.source_duration or 0.0))
        if options.preview_seconds > 0:
            base = min(base or options.preview_seconds, float(options.preview_seconds))
        if options.use_voice and options.voice_duration > base and options.freeze_if_voice_longer:
            base = float(options.voice_duration)
        return base

    def _append_audio_graph(
        self,
        filter_parts: list[str],
        *,
        voice_index: int | None,
        options: FinalRenderOptions,
        expected_duration: float,
    ) -> str:
        mode = (options.source_audio_mode or "keep").lower()
        if not options.has_source_audio and voice_index is None:
            return ""
        source_audio = ""
        if options.has_source_audio and mode != "mute":
            volume = 1.0 if mode == "keep" else max(0.0, min(2.0, options.source_audio_volume))
            if mode == "normalize":
                filter_parts.append("[0:a:0]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[orig]")
            else:
                filter_parts.append(f"[0:a:0]volume={volume:.3f},aresample=48000[orig]")
            source_audio = "[orig]"
        if voice_index is None:
            return source_audio
        voice_filter = f"[{voice_index}:a:0]aresample=48000"
        if options.pad_voice_silence and expected_duration > 0:
            voice_filter += f",apad=whole_dur={expected_duration:.3f},atrim=0:{expected_duration:.3f}"
        voice_filter += "[voice]"
        filter_parts.append(voice_filter)
        if source_audio and mode == "mix":
            filter_parts.append("[voice]asplit=2[voicemix][voiceduck]")
            filter_parts.append(
                f"{source_audio}[voiceduck]sidechaincompress=threshold=0.015:ratio=10:attack=15:release=280[origduck]"
            )
            filter_parts.append(
                "[origduck][voicemix]amix=inputs=2:duration=longest:dropout_transition=0:"
                "normalize=0,alimiter=limit=0.97[aout]"
            )
            return "[aout]"
        return "[voice]"

    def _build_concat_command(self, inputs: list[str], output_path: str, options: FinalRenderOptions) -> list[str]:
        args = [self.ffmpeg_path, "-y", "-hide_banner"]
        for path in inputs:
            if not Path(path).exists():
                raise FileNotFoundError(f"Không tìm thấy intro/outro/main để ghép: {path}")
            args.extend(["-i", path])
        graph_parts: list[str] = []
        video_parts = "".join(f"[{index}:v:0]" for index in range(len(inputs)))
        audio_labels: list[str] = []
        for index, path in enumerate(inputs):
            if _media_has_audio(path, self.ffmpeg_path):
                graph_parts.append(f"[{index}:a:0]aresample=48000[a{index}]")
            else:
                duration = max(0.1, _probe_media_duration(path, self.ffmpeg_path))
                graph_parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{duration:.3f}[a{index}]")
            audio_labels.append(f"[a{index}]")
        audio_parts = "".join(audio_labels)
        graph_parts.append(f"{video_parts}concat=n={len(inputs)}:v=1:a=0[vcat]")
        graph_parts.append(f"{audio_parts}concat=n={len(inputs)}:v=0:a=1[acat]")
        graph = ";".join(graph_parts)
        args.extend(["-filter_complex", graph, "-map", "[vcat]", "-map", "[acat]", "-c:v", options.encoder])
        if options.video_bitrate.strip():
            args.extend(["-b:v", options.video_bitrate.strip()])
        else:
            args.extend(
                video_encoder_quality_args(
                    options.encoder, normalize_crf(options.crf, default=22), options.ffmpeg_preset
                )
            )
        if options.video_bitrate.strip():
            args.extend(
                [
                    "-preset",
                    _normalize_encoder_preset(options.encoder, options.ffmpeg_preset),
                ]
            )
        args.extend(
            [
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                options.audio_bitrate or "192k",
                "-max_muxing_queue_size",
                "1024",
                "-movflags",
                "+faststart",
                output_path,
            ]
        )
        return args

    def _run_ffmpeg(
        self,
        command: list[str],
        *,
        expected_duration: float,
        cancel_event: Event | None,
        on_log: Callable[[str], None] | None,
        on_progress: Callable[[RenderProgress], None] | None,
        stage: str,
    ) -> None:
        logger.info("Run final render command: %s", _compact_command(command))
        started = time.monotonic()
        stderr_lines: list[str] = []
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **new_process_group_popen_kwargs(),
        )
        try:
            assert self._process.stderr is not None
            for line in self._process.stderr:
                if cancel_event and cancel_event.is_set():
                    terminate_process_tree(self._process)
                    cleanup_partial_file(command[-1])
                    raise RuntimeError("Đã hủy render bằng nút Cancel.")
                clean = line.rstrip()
                stderr_lines.append(clean)
                if on_log and _render_should_emit(clean):
                    on_log(clean)
                seconds = parse_ffmpeg_time_seconds(clean)
                if seconds is not None and on_progress:
                    elapsed = time.monotonic() - started
                    speed = parse_ffmpeg_speed(clean)
                    speed_multiplier = parse_ffmpeg_speed_multiplier(clean)
                    percent = render_progress_percent(seconds, expected_duration)
                    eta = estimate_render_eta(
                        rendered_seconds=seconds,
                        expected_duration=expected_duration,
                        elapsed_seconds=elapsed,
                        speed_multiplier=speed_multiplier,
                    )
                    message = _render_progress_message(stage, percent, seconds, expected_duration, speed)
                    on_progress(RenderProgress(percent, elapsed, eta, seconds, message, speed=speed or ""))
            stdout = self._process.stdout.read() if self._process.stdout is not None else ""
            return_code = self._process.wait()
        finally:
            self._process = None
        _write_final_render_log(command, stdout, "\n".join(stderr_lines), return_code)
        if return_code != 0:
            raise RuntimeError(
                "\n".join(stderr_lines[-35:]) or f"FFmpeg render lỗi mã {return_code}. Xem log: {FINAL_RENDER_LOG_PATH}"
            )
        if on_progress:
            elapsed = time.monotonic() - started
            on_progress(RenderProgress(100, elapsed, 0.0, expected_duration, f"{stage}: hoàn tất"))


class SubtitleBlurRenderer:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def build_render_command(
        self,
        input_video: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        clean_options: SubtitleCleanOptions | None = None,
        preview_seconds: int = 0,
        encoder: str = "libx264",
        crf: int = 22,
        render_speed: str = "balanced",
        canvas_width: int = 0,
        canvas_height: int = 0,
    ) -> list[str]:
        if not Path(input_video).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_video}")
        if subtitle_path and not Path(subtitle_path).exists():
            raise FileNotFoundError(f"Không tìm thấy phụ đề ASS/SRT: {subtitle_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        args = [self.ffmpeg_path, "-y", "-hide_banner", "-i", input_video]
        filter_parts: list[str] = []
        current = "[0:v:0]"
        if clean_options and clean_options.any_enabled():
            current = append_cleaner_filter_graph(
                filter_parts,
                current,
                "sblur",
                clean_options,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
        if subtitle_path:
            filter_parts.append(f"{current}subtitles='{_escape_filter_path(subtitle_path)}'[vout]")
            current = "[vout]"

        if filter_parts:
            args.extend(["-filter_complex", ";".join(filter_parts), "-map", current])
        else:
            args.extend(["-map", "0:v:0"])
        args.extend(["-map", "0:a?"])
        if preview_seconds > 0:
            args.extend(["-t", str(preview_seconds)])
        args.extend(["-c:v", encoder])
        preset = _ffmpeg_speed_preset(encoder, render_speed)
        safe_crf = normalize_crf(crf, default=22)
        args.extend(video_encoder_quality_args(encoder, safe_crf, preset))
        args.extend(
            [
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-max_muxing_queue_size",
                "1024",
                "-movflags",
                "+faststart",
                output_path,
            ]
        )
        return args

    def build_frame_command(
        self,
        input_video: str,
        output_path: str,
        *,
        timestamp_seconds: float = 0.0,
        subtitle_path: str = "",
        clean_options: SubtitleCleanOptions | None = None,
        canvas_width: int = 0,
        canvas_height: int = 0,
    ) -> list[str]:
        if not Path(input_video).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_video}")
        if subtitle_path and not Path(subtitle_path).exists():
            raise FileNotFoundError(f"Không tìm thấy phụ đề ASS/SRT: {subtitle_path}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            input_video,
            "-ss",
            f"{max(0.0, float(timestamp_seconds or 0.0)):.3f}",
        ]
        filter_parts: list[str] = []
        current = "[0:v:0]"
        if clean_options and clean_options.any_enabled():
            current = append_cleaner_filter_graph(
                filter_parts,
                current,
                "frameclean",
                clean_options,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
        if subtitle_path:
            filter_parts.append(f"{current}subtitles='{_escape_filter_path(subtitle_path)}'[frameout]")
            current = "[frameout]"
        if filter_parts:
            args.extend(["-filter_complex", ";".join(filter_parts), "-map", current])
        else:
            args.extend(["-map", "0:v:0"])
        args.extend(["-frames:v", "1", "-q:v", "2", output_path])
        return args

    def extract_frame(
        self,
        input_video: str,
        output_path: str,
        *,
        timestamp_seconds: float = 0.0,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        command = self.build_frame_command(input_video, output_path, timestamp_seconds=timestamp_seconds)
        self._run(command, on_log=on_log)
        return output_path

    def preview_frame(
        self,
        input_video: str,
        before_path: str,
        after_path: str,
        *,
        timestamp_seconds: float = 0.0,
        subtitle_path: str = "",
        clean_options: SubtitleCleanOptions | None = None,
        canvas_width: int = 0,
        canvas_height: int = 0,
        on_log: Callable[[str], None] | None = None,
    ) -> tuple[str, str]:
        self.extract_frame(input_video, before_path, timestamp_seconds=timestamp_seconds, on_log=on_log)
        command = self.build_frame_command(
            input_video,
            after_path,
            timestamp_seconds=timestamp_seconds,
            subtitle_path=subtitle_path,
            clean_options=clean_options,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        self._run(command, on_log=on_log)
        return before_path, after_path

    def render_video(
        self,
        input_video: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        clean_options: SubtitleCleanOptions | None = None,
        preview_seconds: int = 0,
        encoder: str = "libx264",
        crf: int = 22,
        render_speed: str = "balanced",
        canvas_width: int = 0,
        canvas_height: int = 0,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        command = self.build_render_command(
            input_video,
            output_path,
            subtitle_path=subtitle_path,
            clean_options=clean_options,
            preview_seconds=preview_seconds,
            encoder=encoder,
            crf=crf,
            render_speed=render_speed,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        self._run(command, on_log=on_log)
        return output_path

    def _run(self, command: list[str], *, on_log: Callable[[str], None] | None = None) -> None:
        logger.info("Run subtitle style/blur command: %s", subprocess.list2cmdline(command))
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stderr is not None
        stderr_lines: list[str] = []
        for line in process.stderr:
            clean = line.rstrip()
            stderr_lines.append(clean)
            if on_log and _subtitle_blur_should_emit(clean):
                on_log(clean)
        stdout = ""
        if process.stdout is not None:
            stdout = process.stdout.read()
        return_code = process.wait()
        _write_subtitle_blur_log(command, stdout, "\n".join(stderr_lines), return_code)
        if return_code != 0:
            tail = "\n".join(stderr_lines[-35:])
            raise RuntimeError(tail or f"FFmpeg lỗi mã {return_code}. Xem log: {SUBTITLE_BLUR_LOG_PATH}")


def parse_ffmpeg_progress(line: str, *, expected_duration: float | None = None) -> int | None:
    seconds = parse_ffmpeg_time_seconds(line)
    if seconds is None:
        return None
    return render_progress_percent(seconds, expected_duration)


def parse_ffmpeg_time_seconds(line: str) -> float | None:
    match = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def parse_ffmpeg_duration_seconds(line: str) -> float | None:
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", line)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def parse_ffmpeg_speed(line: str) -> str:
    match = re.search(r"speed=\s*([0-9.]+x|N/A)", line)
    return match.group(1) if match else ""


def parse_ffmpeg_speed_multiplier(line: str) -> float | None:
    speed = parse_ffmpeg_speed(line)
    if not speed or speed.upper() == "N/A":
        return None
    try:
        return float(speed.rstrip("x"))
    except ValueError:
        return None


def render_progress_percent(rendered_seconds: float, expected_duration: float | None) -> int:
    if not expected_duration or expected_duration <= 0:
        return 1
    if rendered_seconds <= 0:
        return 1
    return max(1, min(99, int((rendered_seconds / expected_duration) * 100)))


def estimate_render_eta(
    *,
    rendered_seconds: float,
    expected_duration: float | None,
    elapsed_seconds: float,
    speed_multiplier: float | None = None,
) -> float | None:
    if not expected_duration or expected_duration <= 0:
        return None
    remaining = max(float(expected_duration) - max(float(rendered_seconds), 0.0), 0.0)
    if speed_multiplier and speed_multiplier > 0:
        return remaining / speed_multiplier
    if rendered_seconds > 0 and elapsed_seconds > 0:
        return remaining * (elapsed_seconds / rendered_seconds)
    return None


def _render_progress_message(
    stage: str,
    percent: int,
    rendered_seconds: float,
    expected_duration: float | None,
    speed: str,
) -> str:
    duration = _format_render_seconds(expected_duration) if expected_duration and expected_duration > 0 else "đã:đã"
    message = f"{stage}: {percent}% ({_format_render_seconds(rendered_seconds)} / {duration})"
    if speed:
        message += f" | speed={speed}"
    return message


def _format_render_seconds(total_seconds: float | None) -> str:
    seconds = max(int(total_seconds or 0), 0)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"


def _escape_filter_path(path: str) -> str:
    escaped = path.replace("\\", "/")
    for raw, replacement in ((":", "\\:"), ("'", "\\'"), (",", "\\,"), (";", "\\;"), ("[", "\\["), ("]", "\\]")):
        escaped = escaped.replace(raw, replacement)
    return escaped


def _even(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def _final_video_filters(options: FinalRenderOptions) -> list[str]:
    filters: list[str] = []
    ratio = (options.ratio or "source").lower()
    resolution = (options.resolution or "source").lower()
    source_w = int(options.source_width or 0)
    source_h = int(options.source_height or 0)
    size = {"720p": 720, "1080p": 1080, "1440p": 1440, "720": 720, "1080": 1080, "1440": 1440}.get(resolution)
    if ratio in {"16:9", "youtube"}:
        height = size or source_h or 1080
        width = _even(round(height * 16 / 9))
        filters.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
        filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
        filters.append("setsar=1")
    elif ratio in {"9:16", "shorts", "tiktok"}:
        width = size or source_w or 1080
        height = _even(round(width * 16 / 9))
        filters.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
        filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
        filters.append("setsar=1")
    elif ratio == "1:1":
        side = size or min(source_w or 1080, source_h or 1080) or 1080
        side = _even(side)
        filters.append(f"scale={side}:{side}:force_original_aspect_ratio=decrease")
        filters.append(f"pad={side}:{side}:(ow-iw)/2:(oh-ih)/2:black")
        filters.append("setsar=1")
    elif size:
        filters.append(f"scale=-2:{size}")
        filters.append("setsar=1")
    return filters


def _watermark_overlay_expr(position: str) -> str:
    value = (position or "bottom-right").lower()
    margin = 24
    mapping = {
        "top-left": f"{margin}:{margin}",
        "top-right": f"W-w-{margin}:{margin}",
        "bottom-left": f"{margin}:H-h-{margin}",
        "bottom-right": f"W-w-{margin}:H-h-{margin}",
        "center": "(W-w)/2:(H-h)/2",
    }
    return mapping.get(value, mapping["bottom-right"])


def _normalize_encoder_preset(encoder: str, preset: str) -> str:
    return normalize_encoder_preset(encoder, preset)


def _compact_command(command: list[str]) -> str:
    text = subprocess.list2cmdline(command)
    if len(text) <= 1600:
        return text
    return text[:1400] + " ... " + text[-180:]


def _render_should_emit(line: str) -> bool:
    lowered = line.lower()
    return (
        "duration:" in lowered
        or "time=" in lowered
        or "error" in lowered
        or "invalid" in lowered
        or "frame=" in lowered
        or "speed=" in lowered
    )


def _ffmpeg_speed_preset(encoder: str, speed: str) -> str:
    speed_value = (speed or "balanced").lower()
    family = gpu_encoder_family(encoder)
    if family == "nvenc":
        return {"fast": "p1", "balanced": "p4", "quality": "p7"}.get(speed_value, "p4")
    if family in {"qsv", "amf"}:
        return {"fast": "fast", "balanced": "medium", "quality": "quality"}.get(speed_value, "medium")
    return {"fast": "veryfast", "balanced": "medium", "quality": "slow"}.get(speed_value, "medium")


def _subtitle_blur_should_emit(line: str) -> bool:
    lowered = line.lower()
    return (
        "duration:" in lowered
        or "time=" in lowered
        or "error" in lowered
        or "invalid" in lowered
        or "frame=" in lowered
    )


def _write_subtitle_blur_log(command: list[str], stdout: str, stderr: str, return_code: int) -> None:
    SUBTITLE_BLUR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with SUBTITLE_BLUR_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "=" * 88 + "\n")
        handle.write(f"Command: {subprocess.list2cmdline(command)}\n")
        handle.write(f"Return code: {return_code}\n")
        if stdout.strip():
            handle.write("\n[stdout]\n")
            handle.write(stdout.rstrip() + "\n")
        if stderr.strip():
            handle.write("\n[stderr]\n")
            handle.write(stderr.rstrip() + "\n")


def _write_final_render_log(command: list[str], stdout: str, stderr: str, return_code: int) -> None:
    FINAL_RENDER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with FINAL_RENDER_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "=" * 88 + "\n")
        handle.write(f"Command: {subprocess.list2cmdline(command)}\n")
        handle.write(f"Return code: {return_code}\n")
        if stdout.strip():
            handle.write("\n[stdout]\n")
            handle.write(stdout.rstrip() + "\n")
        if stderr.strip():
            handle.write("\n[stderr]\n")
            handle.write(stderr.rstrip() + "\n")


@lru_cache(maxsize=16)
def ffmpeg_encoder_available(ffmpeg_path: str, encoder: str) -> bool:
    if not is_gpu_encoder(encoder) and encoder == "libx264":
        return True
    try:
        completed = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except Exception:
        logger.debug("ffmpeg encoder probe failed for %s", encoder, exc_info=True)
        return False
    text = f"{completed.stdout}\n{completed.stderr}".lower()
    return encoder.lower() in text


def _should_retry_without_gpu(encoder: str, error_text: str) -> bool:
    if not is_gpu_encoder(encoder):
        return False
    lowered = (error_text or "").lower()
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
    return any(marker in lowered for marker in markers)


def _ffprobe_for_ffmpeg(ffmpeg_path: str) -> str:
    path = Path(ffmpeg_path)
    if path.name.lower().startswith("ffmpeg") and path.parent != Path("."):
        suffix = path.suffix or ".exe"
        return str(path.with_name(f"ffprobe{suffix}"))
    return "ffprobe"


def _probe_media_duration(path: str, ffmpeg_path: str = "ffmpeg") -> float:
    try:
        completed = subprocess.run(
            [
                _ffprobe_for_ffmpeg(ffmpeg_path),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        return float((completed.stdout or "0").strip() or 0.0)
    except Exception:
        logger.debug("ffprobe duration probe failed for %s", path, exc_info=True)
        return 0.0


def _media_has_audio(path: str, ffmpeg_path: str = "ffmpeg") -> bool:
    try:
        completed = subprocess.run(
            [
                _ffprobe_for_ffmpeg(ffmpeg_path),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "csv=p=0",
                path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        return "audio" in (completed.stdout or "").lower()
    except Exception:
        logger.debug("ffprobe audio-stream probe failed for %s", path, exc_info=True)
        return False
