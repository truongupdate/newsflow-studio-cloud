from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.services.subtitle_service import SubtitleService

ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
}
LOUDNORM_FILTER = "loudnorm=I=-16:LRA=11:TP=-1.5"
LIMITER_FILTER = "alimiter=limit=0.95"
CPU_ENCODER_FALLBACK = "libx264"
# GPU H.264 encoders probed (in order) when auto-selecting the fastest encoder.
GPU_ENCODER_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_amf")
# Supported values for AppConfig.render_hardware_accel.
HARDWARE_ACCEL_MODES = ("auto", "gpu", "cpu")
NVENC_PRESET_MAP = {
    "ultrafast": "p1",
    "superfast": "p2",
    "veryfast": "p3",
    "faster": "p3",
    "fast": "p3",
    "medium": "p4",
    "slow": "p6",
    "slower": "p7",
    "veryslow": "p7",
    "quality": "p7",
    "balanced": "p4",
}
QSV_PRESET_MAP = {
    "ultrafast": "veryfast",
    "superfast": "veryfast",
    "veryfast": "veryfast",
    "faster": "faster",
    "fast": "fast",
    "medium": "medium",
    "balanced": "medium",
    "slow": "slow",
    "slower": "slower",
    "veryslow": "veryslow",
    "quality": "slow",
}
AMF_QUALITY_MAP = {
    "ultrafast": "speed",
    "superfast": "speed",
    "veryfast": "speed",
    "faster": "speed",
    "fast": "speed",
    "medium": "balanced",
    "balanced": "balanced",
    "slow": "quality",
    "slower": "quality",
    "veryslow": "quality",
    "quality": "quality",
}
X264_PRESETS = {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"}


def format_command(args: list[str]) -> str:
    return subprocess.list2cmdline([str(item) for item in args])


def is_gpu_encoder(encoder: str) -> bool:
    family = gpu_encoder_family(encoder)
    return family in {"nvenc", "qsv", "amf"}


def gpu_encoder_family(encoder: str) -> str:
    value = (encoder or "").strip().lower()
    if "nvenc" in value:
        return "nvenc"
    if value.endswith("_qsv") or "qsv" in value:
        return "qsv"
    if value.endswith("_amf") or "amf" in value:
        return "amf"
    return ""


def cpu_fallback_encoder(_encoder: str) -> str:
    return CPU_ENCODER_FALLBACK


def normalize_crf(value: int | str | None, *, default: int = 23) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    return max(0, min(51, parsed))


def normalize_encoder_preset(encoder: str, preset: str | None) -> str:
    value = (preset or "medium").strip().lower()
    family = gpu_encoder_family(encoder)
    if family == "nvenc":
        if value in {f"p{index}" for index in range(1, 8)}:
            return value
        return NVENC_PRESET_MAP.get(value, "p4")
    if family == "qsv":
        return QSV_PRESET_MAP.get(value, "medium")
    if family == "amf":
        return AMF_QUALITY_MAP.get(value, "balanced")
    return value if value in X264_PRESETS else "medium"


def video_encoder_quality_args(encoder: str, quality: int | str | None, preset: str | None) -> list[str]:
    normalized_quality = str(normalize_crf(quality, default=23))
    normalized_preset = normalize_encoder_preset(encoder, preset)
    family = gpu_encoder_family(encoder)
    if family == "nvenc":
        # Spatial AQ + lookahead push bits toward complex/dark regions and let the
        # rate controller plan ahead, closing most of the visible quality gap with
        # libx264 at the same -cq target. Both flags are supported on all current
        # NVENC-capable GPUs and degrade gracefully on faster presets.
        return [
            "-cq",
            normalized_quality,
            "-preset",
            normalized_preset,
            "-rc-lookahead",
            "20",
            "-spatial_aq",
            "1",
            "-aq-strength",
            "8",
        ]
    if family == "qsv":
        return ["-global_quality", normalized_quality, "-preset", normalized_preset, "-look_ahead", "1"]
    if family == "amf":
        return [
            "-quality",
            normalized_preset,
            "-rc",
            "cqp",
            "-qp_i",
            normalized_quality,
            "-qp_p",
            normalized_quality,
            "-qp_b",
            normalized_quality,
        ]
    # libx264: aq-mode=3 (auto-variance with a dark-region bias) preserves detail in
    # shadows and flat gradients far better than the default mode at the same CRF.
    return ["-preset", normalized_preset, "-crf", normalized_quality, "-x264-params", "aq-mode=3:aq-strength=1.0"]


@lru_cache(maxsize=16)
def ffmpeg_encoder_available(ffmpeg_path: str, encoder: str) -> bool:
    normalized = (encoder or "").strip().lower()
    if not normalized or normalized == CPU_ENCODER_FALLBACK:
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
        return False
    text = f"{completed.stdout}\n{completed.stderr}".lower()
    return normalized in text


@lru_cache(maxsize=8)
def best_available_encoder(ffmpeg_path: str = "ffmpeg") -> str:
    """Probe FFmpeg once and return the fastest usable H.264 encoder.

    Tries the GPU candidates in order (NVENC -> QSV -> AMF) and returns the
    first one ``ffmpeg_encoder_available`` confirms is built into this FFmpeg,
    otherwise falls back to libx264 (CPU). The result is cached per ffmpeg_path
    (and ``ffmpeg_encoder_available`` itself is cached), so a machine without a
    GPU never re-probes ffmpeg on repeated calls.
    """
    for encoder in GPU_ENCODER_CANDIDATES:
        if ffmpeg_encoder_available(ffmpeg_path, encoder):
            return encoder
    return CPU_ENCODER_FALLBACK


def resolve_encoder_for_hardware_accel(
    mode: str,
    ffmpeg_path: str = "ffmpeg",
    *,
    requested_encoder: str | None = None,
) -> str:
    """Resolve the encoder to use from a ``render_hardware_accel`` mode.

    - ``cpu``  -> always libx264.
    - ``gpu``  -> first available GPU encoder, falling back to libx264.
    - ``auto`` -> :func:`best_available_encoder` (GPU when present, else CPU).

    When ``requested_encoder`` is set to something other than the libx264
    default, it is treated as an explicit user choice and returned untouched so
    manual selections are always respected.
    """
    explicit = (requested_encoder or "").strip()
    if explicit and explicit.lower() != CPU_ENCODER_FALLBACK:
        return explicit
    normalized_mode = (mode or "auto").strip().lower()
    if normalized_mode == "cpu":
        return CPU_ENCODER_FALLBACK
    # Both "auto" and "gpu" prefer the fastest available encoder and degrade to
    # libx264 when no GPU encoder is present; the runtime GPU->CPU fallback in
    # the render pipelines still protects against mid-render GPU failures.
    return best_available_encoder(ffmpeg_path)


def escape_filter_path(path: str) -> str:
    escaped = path.replace("\\", "/")
    for raw, replacement in (
        (":", "\\:"),
        ("'", "\\'"),
        (",", "\\,"),
        (";", "\\;"),
        ("[", "\\["),
        ("]", "\\]"),
    ):
        escaped = escaped.replace(raw, replacement)
    return escaped


def resolve_canvas_size(
    transform: VideoTransformConfig,
    *,
    source_width: int | None,
    source_height: int | None,
) -> tuple[int, int]:
    if transform.aspect_preset in ASPECT_SIZES:
        return ASPECT_SIZES[transform.aspect_preset]
    width = int(transform.scale_width or source_width or 1920)
    height = int(transform.scale_height or source_height or 1080)
    return max(width, 320), max(height, 240)


class FfmpegCommandBuilder:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path
        self.subtitle_service = SubtitleService()

    def build_extract_audio(self, input_path: str, output_path: str) -> list[str]:
        return [
            self.ffmpeg_path,
            "-y",
            "-i",
            input_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            output_path,
        ]

    def build_capture_frame(self, input_path: str, output_path: str, position_ms: int) -> list[str]:
        return [
            self.ffmpeg_path,
            "-y",
            "-ss",
            f"{max(position_ms, 0) / 1000:.3f}",
            "-i",
            input_path,
            "-frames:v",
            "1",
            output_path,
        ]

    def build_thumbnail_sheet(self, input_path: str, output_path: str, fps: float = 0.2) -> list[str]:
        return [
            self.ffmpeg_path,
            "-y",
            "-i",
            input_path,
            "-vf",
            f"fps={fps},scale=220:-1,tile=5x5",
            "-frames:v",
            "1",
            output_path,
        ]

    def build_merge_tts_segments(
        self,
        segment_paths: list[str],
        start_times_ms: list[int],
        output_path: str,
    ) -> list[str]:
        if len(segment_paths) != len(start_times_ms):
            raise ValueError("segment_paths và start_times_ms phải có cùng số phần tử")
        if not segment_paths:
            raise ValueError("Cần ít nhất một đoạn âm thanh")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = [self.ffmpeg_path, "-y", "-hide_banner"]
        for path in segment_paths:
            args.extend(["-i", path])
        delayed_labels: list[str] = []
        filters: list[str] = []
        for index, start_ms in enumerate(start_times_ms):
            label = f"tts{index}"
            delay_ms = max(0, int(start_ms or 0))
            filters.append(
                f"[{index}:a]aresample=48000:async=1:first_pts=0,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS,"
                f"adelay={delay_ms}|{delay_ms}[{label}]"
            )
            delayed_labels.append(f"[{label}]")
        filters.append(
            f"{''.join(delayed_labels)}amix=inputs={len(delayed_labels)}:duration=longest:"
            f"dropout_transition=0:normalize=0,{LOUDNORM_FILTER},{LIMITER_FILTER},"
            "aresample=48000:async=0,aformat=sample_fmts=fltp:channel_layouts=stereo[aout]"
        )
        args.extend(["-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", "pcm_s16le", output_path])
        return args

    def build_video_filter(
        self,
        transform: VideoTransformConfig,
        *,
        subtitle_path: str = "",
        burn_subtitles: bool = False,
    ) -> str:
        filters: list[str] = []
        if transform.crop:
            filters.append(f"crop={transform.crop}")
        if transform.aspect_preset in ASPECT_SIZES and not transform.blur_background:
            width, height = ASPECT_SIZES[transform.aspect_preset]
            filters.append(
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:{transform.pad_color}"
            )
        elif transform.scale_width or transform.scale_height:
            width = transform.scale_width if transform.scale_width else -2
            height = transform.scale_height if transform.scale_height else -2
            filters.append(f"scale={width}:{height}")
        if transform.flip_horizontal:
            filters.append("hflip")
        if burn_subtitles and subtitle_path:
            filters.append(self._subtitle_filter(subtitle_path))
        return ",".join(self._dedupe_filters(filters))

    def _dedupe_filters(self, filters: list[str]) -> list[str]:
        deduped: list[str] = []
        for item in filters:
            if not item:
                continue
            if deduped and deduped[-1] == item:
                continue
            deduped.append(item)
        return deduped

    def _subtitle_filter(self, subtitle_path: str) -> str:
        suffix = Path(subtitle_path).suffix.lower()
        filter_value = f"subtitles='{escape_filter_path(subtitle_path)}'"
        if suffix != ".ass":
            filter_value += ":charenc=UTF-8"
        return filter_value

    def _min_resolution_scale_filter(
        self,
        render: RenderConfig,
        transform: VideoTransformConfig,
    ) -> str:
        """Build a scale filter that upscales a native-size frame so its shorter
        side reaches ``render.min_output_short_side`` pixels.

        Returns an empty string (no-op) when the feature is disabled, or when an
        aspect preset / explicit scale / blur background already pins the output
        size. The ffmpeg expression preserves aspect ratio, never downscales, and
        rounds both dimensions to even values (required by yuv420p).
        """
        target = int(getattr(render, "min_output_short_side", 0) or 0)
        if target <= 0:
            return ""
        if transform.aspect_preset in ASPECT_SIZES:
            return ""
        if transform.scale_width or transform.scale_height or transform.blur_background:
            return ""
        w_expr = f"if(gte(min(iw,ih),{target}),iw,round(iw*{target}/min(iw,ih)/2)*2)"
        h_expr = f"if(gte(min(iw,ih),{target}),ih,round(ih*{target}/min(iw,ih)/2)*2)"
        return f"scale=w='{w_expr}':h='{h_expr}':flags=lanczos"

    def _append_blur_background_graph(
        self,
        filter_complex_parts: list[str],
        transform: VideoTransformConfig,
        *,
        subtitle_path: str = "",
        burn_subtitles: bool = False,
    ) -> str:
        width, height = ASPECT_SIZES[transform.aspect_preset]
        pre_filters: list[str] = []
        if transform.crop:
            pre_filters.append(f"crop={transform.crop}")
        if transform.flip_horizontal:
            pre_filters.append("hflip")

        source = "[0:v]"
        if pre_filters:
            filter_complex_parts.append(f"[0:v]{','.join(pre_filters)}[vpre]")
            source = "[vpre]"

        filter_complex_parts.extend(
            [
                f"{source}split=2[vmain][vbg]",
                f"[vbg]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},boxblur=20:1[vblur_bg]",
                f"[vmain]scale={width}:{height}:force_original_aspect_ratio=decrease[vblur_fg]",
                "[vblur_bg][vblur_fg]overlay=(W-w)/2:(H-h)/2[vblur]",
            ]
        )
        current = "[vblur]"
        if burn_subtitles and subtitle_path:
            filter_complex_parts.append(f"{current}{self._subtitle_filter(subtitle_path)}[vsub]")
            current = "[vsub]"
        return current

    def build_render(
        self,
        input_path: str,
        output_path: str,
        *,
        transform: VideoTransformConfig,
        audio: AudioMixConfig,
        render: RenderConfig,
    ) -> list[str]:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fast_input_seek_ms = self._fast_input_seek_ms(render)
        args = [self.ffmpeg_path, "-y", "-hide_banner"]
        if fast_input_seek_ms > 0:
            args.extend(["-ss", f"{fast_input_seek_ms / 1000:.3f}"])
        args.extend(["-i", input_path])
        extra_inputs: list[str] = []
        input_index = 1
        watermark_index: int | None = None
        dub_index: int | None = None
        bgm_index: int | None = None
        if transform.watermark_path:
            watermark_index = input_index
            input_index += 1
            extra_inputs.extend(["-i", transform.watermark_path])
        if audio.dub_path:
            dub_index = input_index
            input_index += 1
            extra_inputs.extend(["-itsoffset", f"{audio.dub_offset_ms / 1000:.3f}", "-i", audio.dub_path])
        if audio.bgm_path:
            bgm_index = input_index
            extra_inputs.extend(["-i", audio.bgm_path])
        args.extend(extra_inputs)

        filter_complex_parts: list[str] = []
        video_map = "0:v:0"
        needs_old_subtitle_mask = self._should_apply_old_subtitle_mask(render)
        needs_subtitle_region_blur = self._should_apply_subtitle_region_blur(render)
        if transform.blur_background and transform.aspect_preset in ASPECT_SIZES:
            video_map = self._append_blur_background_graph(
                filter_complex_parts,
                transform,
                subtitle_path="",
                burn_subtitles=False,
            )
        elif (
            needs_old_subtitle_mask
            or needs_subtitle_region_blur
            or (transform.watermark_path and watermark_index is not None)
        ):
            base_filter = self.build_video_filter(
                transform,
                subtitle_path="",
                burn_subtitles=False,
            )
            if base_filter:
                filter_complex_parts.append(f"[0:v]{base_filter}[vbase]")
                video_map = "[vbase]"
            else:
                video_map = "[0:v]"
        else:
            video_filter = self.build_video_filter(
                transform,
                subtitle_path=render.subtitle_path,
                burn_subtitles=render.burn_subtitles,
            )
            if video_filter:
                args.extend(["-vf", video_filter])

        if needs_old_subtitle_mask:
            video_map = self._append_old_subtitle_mask_graph(filter_complex_parts, video_map, render)

        if needs_subtitle_region_blur:
            video_map = self._append_subtitle_region_blur_graph(filter_complex_parts, video_map, render)

        if video_map.startswith("[") and render.burn_subtitles and render.subtitle_path:
            filter_complex_parts.append(f"{video_map}{self._subtitle_filter(render.subtitle_path)}[vsub]")
            video_map = "[vsub]"

        if transform.watermark_path and watermark_index is not None and video_map.startswith("["):
            margin = transform.watermark_margin
            filter_complex_parts.append(f"{video_map}[{watermark_index}:v]overlay=W-w-{margin}:H-h-{margin}[vout]")
            video_map = "[vout]"
        elif transform.watermark_path and watermark_index is not None and video_map == "0:v:0":
            margin = transform.watermark_margin
            filter_complex_parts.append(
                f"[0:v]null[vbase];[vbase][{watermark_index}:v]overlay=W-w-{margin}:H-h-{margin}[vout]"
            )
            video_map = "[vout]"

        # Final video stage: optionally upscale small sources to a minimum short
        # side. Applied last so subtitle/mask/watermark coordinates (computed in
        # source space) stay correct and everything scales together.
        upscale_filter = self._min_resolution_scale_filter(render, transform)
        if upscale_filter:
            if video_map.startswith("["):
                filter_complex_parts.append(f"{video_map}{upscale_filter}[vscaled]")
                video_map = "[vscaled]"
            elif "-vf" in args:
                vf_index = args.index("-vf")
                args[vf_index + 1] = f"{args[vf_index + 1]},{upscale_filter}"
            else:
                args.extend(["-vf", upscale_filter])

        audio_map = "0:a?"
        audio_graph = self._build_audio_graph(
            audio=audio,
            dub_index=dub_index,
            bgm_index=bgm_index,
            target_duration_seconds=self._target_audio_duration_seconds(render),
        )
        if audio_graph:
            filter_complex_parts.append(audio_graph)
            audio_map = "[aout]"
        elif audio.normalize_loudness or audio.original_gain != 1.0:
            audio_filters = [
                "aresample=48000:async=1:first_pts=0",
                "aformat=sample_fmts=fltp:channel_layouts=stereo",
                f"volume={audio.original_gain:.3f}",
            ]
            if audio.normalize_loudness:
                audio_filters.extend([LOUDNORM_FILTER, LIMITER_FILTER])
            args.extend(["-af", ",".join(audio_filters)])

        if filter_complex_parts:
            args.extend(["-filter_complex", ";".join(filter_complex_parts)])

        args.extend(["-map", video_map, "-map", audio_map])
        self._append_output_trim(args, render, input_seek_ms=fast_input_seek_ms)
        if render.fps:
            args.extend(["-r", f"{render.fps:.3f}"])

        encoder = self._resolve_video_encoder(render)
        args.extend(["-c:v", encoder])
        args.extend(video_encoder_quality_args(encoder, render.crf, render.preset))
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

    def _resolve_video_encoder(self, render: RenderConfig) -> str:
        encoder = (render.encoder or "libx264").strip() or "libx264"
        if is_gpu_encoder(encoder) and not render.use_gpu:
            return cpu_fallback_encoder(encoder)
        return encoder

    def _should_apply_subtitle_region_blur(self, render: RenderConfig) -> bool:
        return bool(
            render.burn_subtitles
            and render.subtitle_path
            and render.subtitle_region_blur_enabled
            and render.subtitle_region_blur_expr
            and render.subtitle_canvas_width
            and render.subtitle_canvas_height
        )

    def _should_apply_old_subtitle_mask(self, render: RenderConfig) -> bool:
        return bool(render.old_subtitle_mask_enabled and render.old_subtitle_mask_mode != "off")

    def _resolve_old_subtitle_mask_region(self, render: RenderConfig) -> tuple[int, int, int, int]:
        canvas_width = max(int(render.subtitle_canvas_width or 1920), 320)
        canvas_height = max(int(render.subtitle_canvas_height or 1080), 240)
        width = int(render.old_subtitle_mask_width or canvas_width)
        height = int(render.old_subtitle_mask_height or round(canvas_height * 0.18))
        width = max(1, min(width, canvas_width))
        height = max(1, min(height, canvas_height))
        x = int(render.old_subtitle_mask_x or 0)
        y = int(render.old_subtitle_mask_y or max(canvas_height - height, 0))
        x = max(0, min(x, canvas_width - 1))
        y = max(0, min(y, canvas_height - 1))
        width = min(width, canvas_width - x)
        height = min(height, canvas_height - y)
        return x, y, width, height

    def _append_old_subtitle_mask_graph(
        self,
        filter_complex_parts: list[str],
        source_label: str,
        render: RenderConfig,
    ) -> str:
        source = source_label if source_label.startswith("[") else f"[{source_label}]"
        x, y, width, height = self._resolve_old_subtitle_mask_region(render)
        color = render.old_subtitle_mask_color or "black"
        mode = render.old_subtitle_mask_mode
        if mode == "box":
            filter_complex_parts.append(
                f"{source}drawbox=x={x}:y={y}:w={width}:h={height}:color={color}@1.0:t=fill[voldmask]"
            )
            return "[voldmask]"
        if mode == "crop-pad":
            canvas_width = max(int(render.subtitle_canvas_width or 1920), 320)
            canvas_height = max(int(render.subtitle_canvas_height or 1080), 240)
            crop_height = max(min(y, canvas_height), 1)
            filter_complex_parts.append(
                f"{source}crop={canvas_width}:{crop_height}:0:0,"
                f"pad={canvas_width}:{canvas_height}:0:0:{color}[voldmask]"
            )
            return "[voldmask]"

        strength = max(int(render.old_subtitle_mask_blur_strength or 1), 1)
        filter_complex_parts.extend(
            [
                f"{source}split=2[voldclean][voldpatchsrc]",
                f"[voldpatchsrc]crop={width}:{height}:{x}:{y},"
                f"boxblur=luma_radius={strength}:luma_power=1:"
                f"chroma_radius={max(1, strength // 2)}:chroma_power=1[voldpatch]",
                f"[voldclean][voldpatch]overlay={x}:{y}[voldmask]",
            ]
        )
        return "[voldmask]"

    def _append_subtitle_region_blur_graph(
        self,
        filter_complex_parts: list[str],
        source_label: str,
        render: RenderConfig,
    ) -> str:
        canvas_width = int(render.subtitle_canvas_width or 0)
        canvas_height = int(render.subtitle_canvas_height or 0)
        style = self.subtitle_service.resolve_style(canvas_width, canvas_height, render=render)
        padding_x = max(int(render.subtitle_region_padding_x or 0), 0)
        padding_y = max(int(render.subtitle_region_padding_y or 0), 0)
        x = max(int(style["box_x"]) - padding_x, 0)
        y = max(int(style["box_y"]) - padding_y, 0)
        width = min(canvas_width - x, int(style["box_width"]) + padding_x * 2)
        height = min(canvas_height - y, int(style["box_height"]) + padding_y * 2)
        strength = max(int(render.subtitle_region_blur_strength or 1), 1)
        darken = min(max(float(render.subtitle_region_blur_darken or 0.0), 0.0), 0.35)
        darken_filter = f",drawbox=x=0:y=0:w=iw:h=ih:color=black@{darken:.2f}:t=fill" if darken > 0 else ""
        source = source_label if source_label.startswith("[") else f"[{source_label}]"
        filter_complex_parts.extend(
            [
                f"{source}split=2[vclean][vblurpatchsrc]",
                f"[vblurpatchsrc]crop={width}:{height}:{x}:{y},boxblur=luma_radius={strength}:luma_power=1:"
                f"chroma_radius={max(1, strength // 2)}:chroma_power=1{darken_filter}[vblurpatch]",
                f"[vclean][vblurpatch]overlay={x}:{y}:enable='{render.subtitle_region_blur_expr}'[vblurmask]",
            ]
        )
        return "[vblurmask]"

    def _build_audio_graph(
        self,
        *,
        audio: AudioMixConfig,
        dub_index: int | None,
        bgm_index: int | None,
        target_duration_seconds: float | None = None,
    ) -> str:
        graph_parts: list[str] = []
        mix_labels: list[str] = []
        dub_exists = dub_index is not None

        include_original = not audio.mute_original_audio and audio.original_audio_volume > 0
        if include_original:
            graph_parts.append(
                f"[0:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={audio.original_audio_volume:.3f}[orig]"
            )
            original_label = "[orig]"
            if dub_exists and audio.duck_original_audio_when_dub:
                graph_parts.append(
                    f"[{dub_index}:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"volume={audio.dub_audio_volume:.3f},asplit=2[dubmix][dubduck]"
                )
                graph_parts.append(
                    f"{original_label}[dubduck]sidechaincompress=threshold=0.015:ratio=10:"
                    "attack=15:release=280[origduck]"
                )
                original_label = "[origduck]"
                mix_labels.append(original_label)
                mix_labels.append("[dubmix]")
            else:
                mix_labels.append(original_label)

        if dub_exists and not (include_original and audio.duck_original_audio_when_dub):
            graph_parts.append(
                f"[{dub_index}:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={audio.dub_audio_volume:.3f}[dub]"
            )
            mix_labels.append("[dub]")

        if bgm_index is not None and audio.background_music_volume > 0:
            graph_parts.append(
                f"[{bgm_index}:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={audio.background_music_volume:.3f}[bgm]"
            )
            mix_labels.append("[bgm]")

        if not mix_labels:
            return ""
        mix_output = "[amixraw]"
        if len(mix_labels) == 1:
            chain = f"{mix_labels[0]}anull{mix_output}"
        else:
            normalize_flag = 1 if audio.amix_normalize else 0
            chain = (
                f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:"
                f"dropout_transition=0:normalize={normalize_flag},{LIMITER_FILTER}{mix_output}"
            )
        graph_parts.append(chain)
        post_filters: list[str] = []
        if target_duration_seconds and target_duration_seconds > 0:
            target = max(float(target_duration_seconds), 0.01)
            post_filters.extend([f"atrim=0:{target:.3f}", f"apad=whole_dur={target:.3f}"])
        if audio.normalize_loudness:
            post_filters.extend([LOUDNORM_FILTER, LIMITER_FILTER])
        elif post_filters:
            post_filters.append(LIMITER_FILTER)
        if post_filters:
            graph_parts.append(f"{mix_output}{','.join(post_filters)}[aout]")
        else:
            graph_parts.append(f"{mix_output}anull[aout]")
        return ";".join(graph_parts)

    def _target_audio_duration_seconds(self, render: RenderConfig) -> float | None:
        duration = None
        if render.use_timeline_range and render.clip_duration_ms() is not None:
            duration = render.clip_duration_ms() / 1000
        elif render.expected_output_duration_ms:
            duration = render.expected_output_duration_ms / 1000
        if render.quality == "preview" and render.preview_seconds > 0:
            if duration is None:
                duration = float(render.preview_seconds)
            else:
                duration = min(duration, float(render.preview_seconds))
        return duration

    def _fast_input_seek_ms(self, render: RenderConfig) -> int:
        if not render.use_timeline_range:
            return 0
        if render.burn_subtitles and render.subtitle_path:
            return 0
        if render.subtitle_region_blur_enabled and render.subtitle_region_blur_expr:
            return 0
        return render.normalized_clip_start_ms()

    def _append_output_trim(self, args: list[str], render: RenderConfig, *, input_seek_ms: int = 0) -> None:
        clip_start_ms = render.normalized_clip_start_ms() if render.use_timeline_range else 0
        clip_duration_ms = render.clip_duration_ms() if render.use_timeline_range else None
        if clip_start_ms > 0 and input_seek_ms <= 0:
            args.extend(["-ss", f"{clip_start_ms / 1000:.3f}"])
        if render.quality == "preview" and render.preview_seconds > 0:
            preview_ms = render.preview_seconds * 1000
            if clip_duration_ms is not None:
                preview_ms = min(preview_ms, clip_duration_ms)
            args.extend(["-t", f"{preview_ms / 1000:.3f}"])
            return
        if clip_duration_ms is not None and clip_duration_ms > 0:
            args.extend(["-t", f"{clip_duration_ms / 1000:.3f}"])
            return
