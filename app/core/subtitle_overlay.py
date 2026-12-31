from __future__ import annotations

import contextlib
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event
from typing import Any

from app.core.old_subtitle_cleaner import (
    SubtitleCleanOptions,
    append_cleaner_filter_graph,
    append_shared_blur_filter_graph,
)
from app.core.render.ffmpeg_builder import (
    cpu_fallback_encoder,
    ffmpeg_encoder_available,
    is_gpu_encoder,
    video_encoder_quality_args,
)
from app.core.services.process_control import (
    cleanup_partial_file,
    new_process_group_popen_kwargs,
    terminate_process_tree,
)
from app.core.text_remover import _compact_regions_for_fast_blur

logger = logging.getLogger("ai_video_factory.subtitle_overlay")

MAX_FAST_DRAWBOX_REGIONS = 120
MAX_TIMED_SUBTITLE_BANDS = 48
FAST_LANE_BLUR_REGION_THRESHOLD = 12
MAX_LANE_COLLAPSE_GAP_SECONDS = 0.30
MIN_LANE_COLLAPSE_COVERAGE_RATIO = 0.72


@dataclass(slots=True)
class SubtitleOverlayOptions:
    burn_subtitle: bool = True
    cover_old_subtitle: bool = True
    cover_bottom_percent: float = 0.22
    cover_opacity: float = 0.78
    original_audio_volume: float = 0.15
    voice_volume: float = 1.05
    crf: int = 20
    encoder: str = "libx264"
    render_speed: str = "balanced"
    target_width: int = 0
    target_height: int = 0
    preview_seconds: int = 0
    extra_clean_regions: list[SubtitleCleanOptions] = field(default_factory=list)
    post_clean_regions: list[SubtitleCleanOptions] = field(default_factory=list)
    source_crop_bottom_percent: float = 0.0
    portrait_blur_background: bool = False
    portrait_foreground_y: int = 210
    portrait_foreground_scale: float = 1.25
    portrait_background_blur: int = 28
    voice_limiter: float = 0.82


class SubtitleOverlayRenderer:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def build_command(
        self,
        input_video: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        voice_path: str = "",
        options: SubtitleOverlayOptions | None = None,
    ) -> list[str]:
        options = options or SubtitleOverlayOptions()
        if not Path(input_video).exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_video}")
        if subtitle_path and not Path(subtitle_path).exists():
            raise FileNotFoundError(f"Không tìm thấy phụ đề: {subtitle_path}")
        if voice_path and not Path(voice_path).exists():
            raise FileNotFoundError(f"Không tìm thấy audio lồng tiếng: {voice_path}")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = [self.ffmpeg_path, "-y", "-hide_banner", "-nostdin", "-i", input_video]
        if voice_path:
            args.extend(["-i", voice_path])

        filter_parts: list[str] = []
        video_label = "[0:v:0]"
        extra_clean_regions = _compact_regions_for_fast_render(
            _timed_extra_clean_regions(options.extra_clean_regions or []),
            render_speed=options.render_speed,
        )
        if len(extra_clean_regions) < len(options.extra_clean_regions or []):
            logger.info(
                "Compacted subtitle clean regions for fast render: %s -> %s",
                len(options.extra_clean_regions or []),
                len(extra_clean_regions),
            )
        # `delogo` is fast, but on subtitle lanes it leaves bright horizontal
        # scars and exposes the original hard-sub endpoints. Prefer the crop +
        # boxblur cleaner even for many OCR regions.
        use_fast_delogo = False
        all_blur_only = bool(extra_clean_regions) and all(
            region.blur_enabled and not region.box_enabled and not region.crop_enabled for region in extra_clean_regions
        )
        if all_blur_only and len(extra_clean_regions) >= 2:
            # Many timed OCR blur regions: blur the frame once and overlay each
            # region's crop instead of running a separate boxblur pass per
            # region. The per-region chain runs the blur convolution N times for
            # the whole clip and collapses render throughput (~0.01x realtime
            # was observed); sharing one blur pass is ~15x faster locally.
            video_label = append_shared_blur_filter_graph(
                filter_parts,
                video_label,
                "ocrblur",
                extra_clean_regions,
            )
        else:
            for index, region in enumerate(extra_clean_regions):
                if use_fast_delogo and region.blur_enabled and not region.box_enabled and not region.crop_enabled:
                    video_label = _append_fast_delogo_filter_graph(filter_parts, video_label, f"ocrmask{index}", region)
                else:
                    video_label = append_cleaner_filter_graph(
                        filter_parts,
                        video_label,
                        f"ocrmask{index}",
                        region,
                    )
        target_width = max(0, int(options.target_width or 0))
        target_height = max(0, int(options.target_height or 0))
        use_portrait_blur_background = bool(
            options.portrait_blur_background and target_width > 0 and target_height > target_width
        )

        source_crop = "" if use_portrait_blur_background else _source_crop_filter(options.source_crop_bottom_percent)
        if source_crop:
            filter_parts.append(f"{video_label}{source_crop}[vcrop]")
            video_label = "[vcrop]"

        video_filters: list[str] = []
        if target_width > 0 and target_height > 0:
            if use_portrait_blur_background:
                filter_parts.append(_portrait_blur_background_filter(video_label, target_width, target_height, options))
                video_label = "[pcomp]"
            else:
                video_filters.append(_resize_filter(target_width, target_height))
        for index, region in enumerate(options.post_clean_regions or []):
            video_label = append_cleaner_filter_graph(
                filter_parts,
                video_label,
                f"postmask{index}",
                region,
                canvas_width=target_width,
                canvas_height=target_height,
            )
        # Do not draw a blind full-width bottom strip when OCR/text detection
        # does not return precise regions. It hides clean video content and can
        # sit behind the newly burned subtitle even when there is no old text.
        # Old text removal is now applied only through extra_clean_regions.
        if subtitle_path and options.burn_subtitle:
            video_filters.append(f"subtitles='{_escape_filter_path(subtitle_path)}'")
        if video_filters:
            filter_parts.append(f"{video_label}{','.join(video_filters)}[vout]")
            video_label = "[vout]"

        audio_label = "0:a?"
        if voice_path:
            filter_parts.append(
                f"[0:a]volume={options.original_audio_volume:.3f},aresample=48000[orig];"
                f"[1:a]volume={options.voice_volume:.3f},aresample=48000,dynaudnorm=f=120:g=7:p=0.82,asplit=2[voicemix][voiceduck];"
                "[orig][voiceduck]sidechaincompress=threshold=0.015:ratio=10:attack=15:release=360[origduck];"
                f"[origduck][voicemix]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=limit={max(0.4, min(0.98, float(options.voice_limiter or 0.82))):.2f}:level=disabled[aout]"
            )
            audio_label = "[aout]"

        if filter_parts:
            args.extend(["-filter_complex", ";".join(filter_parts)])
        video_map = "0:v:0" if video_label == "[0:v:0]" else video_label
        args.extend(["-map", video_map, "-map", audio_label])
        if options.preview_seconds > 0:
            args.extend(["-t", str(options.preview_seconds)])
        args.extend(["-c:v", options.encoder])
        args.extend(
            video_encoder_quality_args(
                options.encoder, options.crf, _ffmpeg_preset(options.encoder, options.render_speed)
            )
        )
        args.extend(["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", output_path])
        return args

    def render(
        self,
        input_video: str,
        output_path: str,
        *,
        subtitle_path: str = "",
        voice_path: str = "",
        options: SubtitleOverlayOptions | None = None,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        options = options or SubtitleOverlayOptions()
        if is_gpu_encoder(options.encoder) and not ffmpeg_encoder_available(self.ffmpeg_path, options.encoder):
            fallback = cpu_fallback_encoder(options.encoder)
            if on_log:
                on_log(f"Không thấy encoder {options.encoder} trong FFmpeg, tự chuyển sang {fallback}.")
            options = replace(options, encoder=fallback)
        command = self.build_command(
            input_video,
            output_path,
            subtitle_path=subtitle_path,
            voice_path=voice_path,
            options=options,
        )
        try:
            return self._run_render_command(command, cancel_event=cancel_event, on_log=on_log)
        except RuntimeError as exc:
            if not _should_retry_without_gpu(options.encoder, str(exc)):
                raise
            fallback = cpu_fallback_encoder(options.encoder)
            if on_log:
                on_log(f"GPU encoder lỗi, render lại bằng {fallback}.")
            retry_options = replace(options, encoder=fallback)
            with contextlib.suppress(FileNotFoundError):
                Path(output_path).unlink()
            retry_command = self.build_command(
                input_video,
                output_path,
                subtitle_path=subtitle_path,
                voice_path=voice_path,
                options=retry_options,
            )
            return self._run_render_command(retry_command, cancel_event=cancel_event, on_log=on_log)

    def _run_render_command(
        self,
        command: list[str],
        *,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        logger.info("Run subtitle overlay command: %s", subprocess.list2cmdline(command))
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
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
                cleanup_partial_file(command[-1])
                raise RuntimeError("Đã hủy render phụ đề.")
            clean = line.rstrip()
            stderr_tail.append(clean)
            stderr_tail = stderr_tail[-120:]
            if on_log and _should_emit_ffmpeg_line(clean):
                on_log(clean)
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError("\n".join(stderr_tail[-25:]) or f"FFmpeg render phụ đề lỗi mã {return_code}")
        return str(command[-1])


def filter_final_render_text_regions(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
    max_regions: int,
) -> list[Any]:
    if canvas_width <= 0 or canvas_height <= 0:
        return regions[:max_regions]
    visual_fallback_mode = _visual_detector_fallback_mode(regions)
    mixed_visual_fallback_mode = visual_fallback_mode and _has_mixed_visual_region_types(regions)
    if _looks_like_scattered_visual_scene_text(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    ) and not _looks_like_time_covered_visual_subtitle_timeline(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    ) and not mixed_visual_fallback_mode:
        return []
    subtitle_lane = _dominant_visual_subtitle_lane(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    stable_center_lane = _stable_centered_visual_subtitle_lane(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    subtitle_lower_ratio, subtitle_upper_ratio = _subtitle_center_ratio_limits(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    filtered: list[Any] = []
    for region in regions:
        bbox = getattr(region, "bbox", None)
        if bbox is None:
            continue
        x = int(getattr(bbox, "x", 0) or 0)
        y = int(getattr(bbox, "y", 0) or 0)
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        if w <= 12 or h <= 8:
            continue
        region_name = str(getattr(region, "region", "") or "body").strip().lower()
        text_value = str(getattr(region, "text", "") or "").strip()
        width_ratio = w / max(1, canvas_width)
        height_ratio = h / max(1, canvas_height)
        area_ratio = (w * h) / max(1, canvas_width * canvas_height)
        center_x_ratio = (x + w / 2.0) / max(1, canvas_width)
        center_y = y + h / 2.0
        center_y_ratio = center_y / max(1, canvas_height)
        lower_left_overlay = _looks_like_lower_left_text_overlay(
            x=x,
            y=y,
            w=w,
            h=h,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        subtitle_band = _looks_like_final_render_subtitle_band(
            region_name,
            x=x,
            y=y,
            w=w,
            h=h,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        high_companion_subtitle = (
            not subtitle_band
            and region_name in {"subtitle", "bottom"}
            and not text_value
            and _looks_like_high_companion_visual_subtitle(
                region,
                regions,
                x=x,
                y=y,
                w=w,
                h=h,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
        )
        mid_overlay = x >= 0 and y >= int(canvas_height * 0.10) and y <= int(canvas_height * 0.60)
        if text_value:
            if height_ratio > 0.24 or area_ratio > 0.20:
                continue
        else:
            if height_ratio > 0.22 or area_ratio > 0.10:
                continue
            if width_ratio > 0.92 and height_ratio > 0.07:
                continue
        safe_visual_fallback = visual_fallback_mode and _looks_like_safe_visual_fallback_region(
            region_name,
            x=x,
            y=y,
            w=w,
            h=h,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            mixed_regions=mixed_visual_fallback_mode,
        )
        if stable_center_lane is not None and region_name in {"subtitle", "bottom"} and not text_value:
            lane_center, lane_tolerance = stable_center_lane
            stable_lane_reliable = not mixed_visual_fallback_mode
            if mixed_visual_fallback_mode and subtitle_lane is not None:
                stable_lane_reliable = abs(lane_center - subtitle_lane[0]) <= max(
                    lane_tolerance,
                    subtitle_lane[1],
                    96.0,
                )
            if stable_lane_reliable:
                narrow_edge_box = width_ratio < 0.08 and (center_x_ratio < 0.12 or center_x_ratio > 0.88)
                if (
                    _outside_stable_subtitle_lane(center_y, lane_center, lane_tolerance)
                    or narrow_edge_box
                ) and not high_companion_subtitle:
                    continue
            safe_visual_fallback = False
        if stable_center_lane is not None and region_name in {"watermark_center", "watermark_right"} and not text_value:
            lane_center, lane_tolerance = stable_center_lane
            if _outside_stable_subtitle_lane(center_y, lane_center, lane_tolerance):
                continue
        keep_region = False
        if text_value:
            keep_region = True
        else:
            if subtitle_band or high_companion_subtitle:
                if (
                    subtitle_lane is not None
                    and abs(center_y - subtitle_lane[0]) > max(subtitle_lane[1], 150.0)
                    and not safe_visual_fallback
                    and not high_companion_subtitle
                ):
                    continue
                max_subtitle_height_ratio = 0.16 if canvas_width >= canvas_height else 0.16
                max_subtitle_area_ratio = 0.085 if canvas_width >= canvas_height else 0.085
                keep_region = height_ratio <= max_subtitle_height_ratio and area_ratio <= max_subtitle_area_ratio
            elif region_name in {"top", "title"}:
                keep_region = (
                    center_y_ratio <= 0.42
                    and width_ratio <= 0.48
                    and height_ratio <= 0.20
                    and area_ratio <= 0.045
                )
            elif region_name in {"side_overlay", "watermark_right"}:
                keep_region = width_ratio <= 0.48 and height_ratio <= 0.20 and area_ratio <= 0.045
            elif region_name == "watermark_center":
                keep_region = (
                    lower_left_overlay
                    or (
                        0.72 <= center_y_ratio <= 0.92
                        and center_x_ratio <= 0.74
                        and width_ratio <= 0.45
                        and height_ratio <= 0.14
                        and area_ratio <= 0.05
                    )
                    or (
                        safe_visual_fallback
                        and center_x_ratio <= 0.74
                        and width_ratio <= 0.42
                        and height_ratio <= 0.14
                        and center_y_ratio <= 0.90
                    )
                )
            elif region_name == "body":
                upper_overlay = (
                    center_y_ratio <= 0.38 and width_ratio <= 0.48 and height_ratio <= 0.16 and area_ratio <= 0.04
                )
                middle_overlay = (
                    width_ratio <= 0.38
                    and height_ratio <= 0.14
                    and area_ratio <= 0.035
                    and (
                        (canvas_width >= canvas_height and mid_overlay)
                        or (canvas_height > canvas_width and 0.35 <= center_y_ratio <= 0.74)
                    )
                )
                keep_region = upper_overlay or middle_overlay or lower_left_overlay
            elif safe_visual_fallback:
                keep_region = region_name in {"subtitle", "bottom"}
        if not keep_region:
            continue
        if lower_left_overlay:
            _expand_lower_left_text_overlay_bbox(
                region,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
        filtered.append(region)
    if len(filtered) > max_regions:
        filtered = _compact_regions_for_fast_blur(
            filtered,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            max_regions=max_regions,
        )
        filtered = [
            region
            for region in filtered
            if int(getattr(getattr(region, "bbox", None), "w", 0) or 0) > 12
            and int(getattr(getattr(region, "bbox", None), "h", 0) or 0) > 8
        ]
    filtered.sort(
        key=lambda item: (
            float(getattr(item, "start_time", 0.0) or 0.0),
            int(getattr(getattr(item, "bbox", None), "y", 0) or 0),
        )
    )
    filtered = _bridge_visual_subtitle_lane_gaps(
        filtered,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    stable_safe_bottom = _safe_blank_visual_bottom_regions(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    if len(stable_safe_bottom) >= 4 and (
        not any(item in stable_safe_bottom for item in filtered)
        or len(filtered) > len(stable_safe_bottom) * 2
    ):
        return stable_safe_bottom[:max_regions]
    if len(filtered) <= max_regions:
        return filtered
    return filtered[:max_regions]


def _is_safe_blank_visual_final_region(
    region_name: str,
    *,
    center_y_ratio: float,
    width_ratio: float,
    height_ratio: float,
    area_ratio: float,
    portrait: bool,
) -> bool:
    if region_name not in {"subtitle", "bottom", "watermark_center", "watermark_right"}:
        return False
    if portrait:
        if center_y_ratio < 0.66:
            return False
        if region_name in {"watermark_center", "watermark_right"}:
            return center_y_ratio >= 0.82 and height_ratio <= 0.09 and area_ratio <= 0.055
        return height_ratio <= 0.13 and area_ratio <= 0.09
    if region_name in {"watermark_center", "watermark_right"}:
        return center_y_ratio >= 0.70 and height_ratio <= 0.12 and area_ratio <= 0.08
    return center_y_ratio >= 0.58 and height_ratio <= 0.18 and area_ratio <= 0.14

def _safe_blank_visual_bottom_regions(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> list[Any]:
    safe: list[Any] = []
    for region in regions:
        bbox = getattr(region, "bbox", None)
        if bbox is None or str(getattr(region, "text", "") or "").strip():
            continue
        x = int(getattr(bbox, "x", 0) or 0)
        y = int(getattr(bbox, "y", 0) or 0)
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        if w <= 12 or h <= 8:
            continue
        width_ratio = w / max(1, canvas_width)
        height_ratio = h / max(1, canvas_height)
        area_ratio = (w * h) / max(1, canvas_width * canvas_height)
        center_y_ratio = (y + h / 2.0) / max(1, canvas_height)
        if _is_safe_blank_visual_final_region(
            str(getattr(region, "region", "") or "body").strip().lower(),
            center_y_ratio=center_y_ratio,
            width_ratio=width_ratio,
            height_ratio=height_ratio,
            area_ratio=area_ratio,
            portrait=canvas_height > canvas_width,
        ):
            safe.append(region)
    return safe

def select_final_render_text_remove_mode(
    mode: str,
    regions: list[Any] | None = None,
    *,
    canvas_width: int = 0,
    canvas_height: int = 0,
) -> str:
    mode_name = str(mode or "blur").strip().lower()
    if mode_name in {"subtitle_box", "text_background", "caption_box"}:
        return "subtitle_box"
    if mode_name in {
        "box",
        "blur_box",
        "softbox",
        "mask",
        "semi-transparent box",
        "semi_transparent_box",
        "semi-transparent-box",
    }:
        return "box"
    if mode_name in {"delogo", "remove", "smear"}:
        return "delogo"
    if mode_name == "inpaint":
        return "inpaint"
    if _looks_like_persistent_visual_subtitle_lane(
        regions or [],
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    ):
        return "subtitle_box"
    return "blur"


def _escape_filter_path(path: str) -> str:
    escaped = path.replace("\\", "/")
    for raw, replacement in ((":", "\\:"), ("'", "\\'"), (",", "\\,"), (";", "\\;"), ("[", "\\["), ("]", "\\]")):
        escaped = escaped.replace(raw, replacement)
    return escaped


def _resize_filter(target_width: int, target_height: int) -> str:
    if target_height > target_width:
        return (
            f"scale={target_width}:{target_height}:force_original_aspect_ratio=increase,"
            f"crop={target_width}:{target_height},setsar=1"
        )
    return (
        f"scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
        f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    )


def _source_crop_filter(bottom_percent: float) -> str:
    percent = min(max(float(bottom_percent or 0.0), 0.0), 0.70)
    if percent <= 0.0:
        return ""
    keep_ratio = max(0.30, 1.0 - percent)
    return f"crop=iw:trunc(ih*{keep_ratio:.4f}/2)*2:0:0"


def _portrait_blur_background_filter(
    source_label: str,
    target_width: int,
    target_height: int,
    options: SubtitleOverlayOptions,
) -> str:
    keep_ratio = max(0.30, min(1.0, 1.0 - float(options.source_crop_bottom_percent or 0.0)))
    foreground_scale = max(1.0, min(2.0, float(options.portrait_foreground_scale or 1.25)))
    foreground_width = _even_int(max(target_width, int(round(target_width * foreground_scale))))
    foreground_y = max(0, min(target_height - 2, int(options.portrait_foreground_y or 0)))
    blur = max(1, min(60, int(options.portrait_background_blur or 28)))
    chroma_blur = max(1, blur // 2)
    return (
        f"{source_label}split=2[pbgsrc][pfgsrc];"
        f"[pbgsrc]scale={target_width}:{target_height}:force_original_aspect_ratio=increase,"
        f"crop={target_width}:{target_height},"
        f"boxblur=luma_radius={blur}:luma_power=1:chroma_radius={chroma_blur}:chroma_power=1,"
        "eq=brightness=-0.05:saturation=0.85[pbg];"
        f"[pfgsrc]crop=iw:trunc(ih*{keep_ratio:.4f}/2)*2:0:0,"
        f"scale={foreground_width}:-2,crop={target_width}:ih:(iw-{target_width})/2:0[pfg];"
        f"[pbg][pfg]overlay=0:{foreground_y},setsar=1[pcomp]"
    )


def _even_int(value: int) -> int:
    value = max(2, int(value))
    return value if value % 2 == 0 else value + 1


def _looks_like_final_render_subtitle_band(
    region_name: str,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    lower_center_ratio, upper_center_ratio = _subtitle_center_ratio_limits(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    width_ratio = w / max(1, canvas_width)
    height_ratio = h / max(1, canvas_height)
    center_y_ratio = (y + h / 2.0) / max(1, canvas_height)
    if region_name in {"subtitle", "bottom"}:
        max_height_ratio = 0.16 if canvas_width >= canvas_height else 0.16
        # For portrait video, Chinese/CJK subtitles are often short fragments
        # (single characters or 2-3 char groups) so allow narrower regions.
        min_width_ratio = 0.14 if canvas_width >= canvas_height else 0.06
        return (
            min_width_ratio <= width_ratio <= 0.88
            and 0.015 <= height_ratio <= max_height_ratio
            and lower_center_ratio <= center_y_ratio <= upper_center_ratio
        )
    if region_name in {"body", "watermark_center"}:
        body_lower = max(lower_center_ratio, 0.38 if canvas_width >= canvas_height else 0.50)
        body_upper = min(upper_center_ratio, 0.82 if canvas_width >= canvas_height else 0.78)
        return (
            0.22 <= width_ratio <= 0.82 and 0.015 <= height_ratio <= 0.12 and body_lower <= center_y_ratio <= body_upper
        )
    return False


def _looks_like_high_companion_visual_subtitle(
    region: Any,
    regions: list[Any],
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_width <= 0 or canvas_height <= canvas_width:
        return False
    width_ratio = w / max(1, canvas_width)
    height_ratio = h / max(1, canvas_height)
    area_ratio = width_ratio * height_ratio
    center_x_ratio = (x + w / 2.0) / max(1, canvas_width)
    center_y_ratio = (y + h / 2.0) / max(1, canvas_height)
    lower_center_ratio, _upper_center_ratio = _subtitle_center_ratio_limits(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    if not (0.30 <= center_y_ratio < lower_center_ratio):
        return False
    if center_x_ratio < 0.12 or center_x_ratio > 0.88:
        return False
    if width_ratio < 0.10 or width_ratio > 0.58 or height_ratio > 0.12 or area_ratio > 0.05:
        return False
    start = float(getattr(region, "start_time", 0.0) or 0.0)
    end = float(getattr(region, "end_time", 0.0) or 0.0)
    for other in regions:
        if other is region:
            continue
        if str(getattr(other, "region", "") or "").strip().lower() not in {"subtitle", "bottom"}:
            continue
        if str(getattr(other, "text", "") or "").strip():
            continue
        other_bbox = getattr(other, "bbox", None)
        if other_bbox is None:
            continue
        other_x = int(getattr(other_bbox, "x", 0) or 0)
        other_y = int(getattr(other_bbox, "y", 0) or 0)
        other_w = int(getattr(other_bbox, "w", 0) or 0)
        other_h = int(getattr(other_bbox, "h", 0) or 0)
        if other_w <= 12 or other_h <= 8:
            continue
        other_width_ratio = other_w / max(1, canvas_width)
        other_height_ratio = other_h / max(1, canvas_height)
        other_center_y_ratio = (other_y + other_h / 2.0) / max(1, canvas_height)
        if other_width_ratio < 0.14 or other_height_ratio > 0.16:
            continue
        if not (0.48 <= other_center_y_ratio <= 0.76):
            continue
        other_start = float(getattr(other, "start_time", 0.0) or 0.0)
        other_end = float(getattr(other, "end_time", 0.0) or 0.0)
        if _time_ranges_overlap(start, end, other_start, other_end):
            return True
    return False


def _time_ranges_overlap(start: float, end: float, other_start: float, other_end: float) -> bool:
    if end <= start:
        end = start + 0.5
    if other_end <= other_start:
        other_end = other_start + 0.5
    return max(start, other_start) < min(end, other_end)


def _looks_like_lower_left_text_overlay(
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_height <= canvas_width:
        return False
    width_ratio = w / max(1, canvas_width)
    height_ratio = h / max(1, canvas_height)
    area_ratio = (w * h) / max(1, canvas_width * canvas_height)
    center_x_ratio = (x + w / 2.0) / max(1, canvas_width)
    center_y_ratio = (y + h / 2.0) / max(1, canvas_height)
    return (
        0.75 <= center_y_ratio <= 0.96
        and center_x_ratio <= 0.46
        and width_ratio <= 0.34
        and height_ratio <= 0.18
        and area_ratio <= 0.035
    )


def _visual_detector_fallback_mode(regions: list[Any]) -> bool:
    if len(regions) < 4:
        return False
    empty_text = 0
    usable = 0
    for region in regions:
        bbox = getattr(region, "bbox", None)
        if bbox is None:
            continue
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        if w <= 0 or h <= 0:
            continue
        usable += 1
        if not str(getattr(region, "text", "") or "").strip():
            empty_text += 1
    return usable >= 4 and empty_text / max(1, usable) >= 0.75


def _has_mixed_visual_region_types(regions: list[Any]) -> bool:
    names = {
        str(getattr(region, "region", "") or "").strip().lower()
        for region in regions
        if getattr(region, "bbox", None) is not None
    }
    names.discard("")
    return bool(names - {"subtitle", "bottom"})


def _looks_like_scattered_visual_scene_text(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_width <= 0 or canvas_height <= canvas_width or len(regions) < 8:
        return False
    if any(str(getattr(region, "text", "") or "").strip() for region in regions):
        return False
    candidates = [
        region
        for region in regions
        if str(getattr(region, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        and getattr(region, "bbox", None) is not None
    ]
    if len(candidates) < 8:
        return False
    if _looks_like_persistent_visual_subtitle_lane(
        candidates,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    ):
        return False
    centers = [_region_center_y_ratio(region, canvas_height=canvas_height) for region in candidates]
    centers = [value for value in centers if value is not None]
    if len(centers) < 8 or max(centers) - min(centers) < 0.24:
        return False
    bands = _duration_weighted_vertical_bands(candidates, canvas_height=canvas_height, band_size=0.08)
    if len(bands) < 4:
        return False
    total = sum(bands.values())
    if total <= 0:
        return False
    return max(bands.values()) / total <= 0.42


def _looks_like_time_covered_visual_subtitle_timeline(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_width <= 0 or canvas_height <= 0 or len(regions) < 8:
        return False
    candidates = [
        region
        for region in regions
        if str(getattr(region, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        and not str(getattr(region, "text", "") or "").strip()
        and getattr(region, "bbox", None) is not None
    ]
    if len(candidates) < 8:
        return False

    safe_count = 0
    intervals: list[tuple[float, float]] = []
    for region in candidates:
        bbox = getattr(region, "bbox", None)
        y = int(getattr(bbox, "y", 0) or 0)
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        if w <= 12 or h <= 8:
            continue
        width_ratio = w / max(1, canvas_width)
        height_ratio = h / max(1, canvas_height)
        area_ratio = width_ratio * height_ratio
        center_y_ratio = (y + h / 2.0) / max(1, canvas_height)
        if width_ratio <= 0.88 and height_ratio <= 0.22 and area_ratio <= 0.12 and 0.34 <= center_y_ratio <= 0.90:
            safe_count += 1
        start = float(getattr(region, "start_time", 0.0) or 0.0)
        end = float(getattr(region, "end_time", 0.0) or 0.0)
        if end > start:
            intervals.append((start, end))
    if safe_count / max(1, len(candidates)) < 0.65 or len(intervals) < 4:
        return False

    intervals.sort()
    merged: list[list[float]] = []
    for start, end in intervals:
        if not merged or start > merged[-1][1] + 1.25:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    span = max(end for start, end in intervals) - min(start for start, end in intervals)
    if span < 18.0:
        return False
    covered = sum(end - start for start, end in merged)
    return covered / max(0.001, span) >= 0.60


def _looks_like_persistent_visual_subtitle_lane(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_width <= 0 or canvas_height <= 0:
        return False
    candidates = [
        region
        for region in regions
        if str(getattr(region, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        and not str(getattr(region, "text", "") or "").strip()
        and getattr(region, "bbox", None) is not None
    ]
    if len(candidates) < 6:
        return False
    starts = [float(getattr(region, "start_time", 0.0) or 0.0) for region in candidates]
    ends = [float(getattr(region, "end_time", 0.0) or 0.0) for region in candidates]
    if max(ends) - min(starts) < 10.0:
        return False
    bands = _duration_weighted_vertical_bands(candidates, canvas_height=canvas_height, band_size=0.08)
    total = sum(bands.values())
    if total <= 0 or max(bands.values()) / total < 0.72:
        return False
    centers_x: list[float] = []
    widths: list[float] = []
    heights: list[float] = []
    for region in candidates:
        bbox = getattr(region, "bbox", None)
        centers_x.append(float(getattr(bbox, "x", 0) or 0) + float(getattr(bbox, "w", 0) or 0) / 2.0)
        widths.append(float(getattr(bbox, "w", 0) or 0))
        heights.append(float(getattr(bbox, "h", 0) or 0))
    if max(centers_x) - min(centers_x) > max(48.0, canvas_width * 0.12):
        return False
    if widths and max(widths) - min(widths) > max(80.0, canvas_width * 0.16):
        return False
    return not (heights and max(heights) - min(heights) > max(40.0, canvas_height * 0.07))


def _duration_weighted_vertical_bands(
    regions: list[Any],
    *,
    canvas_height: int,
    band_size: float,
) -> dict[int, float]:
    bands: dict[int, float] = {}
    for region in regions:
        center = _region_center_y_ratio(region, canvas_height=canvas_height)
        if center is None:
            continue
        start = float(getattr(region, "start_time", 0.0) or 0.0)
        end = float(getattr(region, "end_time", 0.0) or 0.0)
        weight = max(0.1, end - start)
        key = int(round(center / max(0.001, band_size)))
        bands[key] = bands.get(key, 0.0) + weight
    return bands


def _region_center_y_ratio(region: Any, *, canvas_height: int) -> float | None:
    bbox = getattr(region, "bbox", None)
    if bbox is None or canvas_height <= 0:
        return None
    height = float(getattr(bbox, "h", 0) or 0)
    y = float(getattr(bbox, "y", 0) or 0)
    if height <= 0:
        return None
    return (y + height / 2.0) / float(canvas_height)


def _looks_like_safe_visual_fallback_region(
    region_name: str,
    *,
    x: int,
    y: int,
    w: int,
    h: int,
    canvas_width: int,
    canvas_height: int,
    mixed_regions: bool,
) -> bool:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if width <= 1 or height <= 1 or w <= 0 or h <= 0:
        return False
    name = str(region_name or "").strip().lower()
    if name not in {"subtitle", "bottom", "body", "watermark_center", "watermark_right", "side_overlay"}:
        return False
    width_ratio = w / width
    height_ratio = h / height
    area_ratio = width_ratio * height_ratio
    center_x_ratio = (x + w / 2.0) / width
    center_y_ratio = (y + h / 2.0) / height
    if height_ratio > 0.18 or area_ratio > 0.075 or width_ratio > 0.72:
        return False
    if name == "watermark_center" and center_x_ratio > 0.74:
        return False
    if height > width:
        if name in {"subtitle", "bottom"}:
            return mixed_regions and 0.42 <= center_y_ratio <= 0.86
        return 0.45 <= center_y_ratio <= 0.98
    if name in {"subtitle", "bottom"}:
        return mixed_regions and 0.25 <= center_y_ratio <= 0.95
    return 0.10 <= center_y_ratio <= 0.95


def _expand_lower_left_text_overlay_bbox(
    region: Any,
    *,
    canvas_width: int,
    canvas_height: int,
) -> None:
    bbox = getattr(region, "bbox", None)
    if bbox is None:
        return
    x = int(getattr(bbox, "x", 0) or 0)
    y = int(getattr(bbox, "y", 0) or 0)
    w = int(getattr(bbox, "w", 0) or 0)
    h = int(getattr(bbox, "h", 0) or 0)
    if w <= 0 or h <= 0:
        return
    top_pad = max(80, min(180, int(round(h * 1.55))))
    bottom_pad = max(35, min(90, int(round(h * 0.65))))
    expanded_x = 0
    expanded_y = max(0, y - top_pad)
    expanded_w = min(
        max(2, int(canvas_width * 0.58)),
        max(x + w + 24, int(canvas_width * 0.48)),
    )
    expanded_h = min(max(2, canvas_height - expanded_y), h + top_pad + bottom_pad)
    try:
        bbox.x = expanded_x
        bbox.y = expanded_y
        bbox.w = expanded_w
        bbox.h = expanded_h
    except Exception:
        return


def _dominant_visual_subtitle_lane(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> tuple[float, float] | None:
    candidates: list[tuple[float, float]] = []
    for region in regions:
        bbox = getattr(region, "bbox", None)
        if bbox is None:
            continue
        x = int(getattr(bbox, "x", 0) or 0)
        y = int(getattr(bbox, "y", 0) or 0)
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        region_name = str(getattr(region, "region", "") or "body").strip().lower()
        if not _looks_like_final_render_subtitle_band(
            region_name,
            x=x,
            y=y,
            w=w,
            h=h,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        ):
            continue
        candidates.append((y + h / 2.0, float(h)))
    if len(candidates) < 2:
        return None
    centers = sorted(item[0] for item in candidates)
    heights = sorted(item[1] for item in candidates)
    center = _median(centers)
    median_height = _median(heights)
    tolerance = max(90.0, min(170.0, median_height * 1.35))
    return center, tolerance


def _stable_centered_visual_subtitle_lane(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> tuple[float, float] | None:
    if canvas_width <= 0 or canvas_height <= 0:
        return None
    candidates: list[tuple[float, float, float, float, float]] = []
    for region in regions:
        if str(getattr(region, "region", "") or "").strip().lower() not in {"subtitle", "bottom"}:
            continue
        if str(getattr(region, "text", "") or "").strip():
            continue
        bbox = getattr(region, "bbox", None)
        if bbox is None:
            continue
        x = int(getattr(bbox, "x", 0) or 0)
        y = int(getattr(bbox, "y", 0) or 0)
        w = int(getattr(bbox, "w", 0) or 0)
        h = int(getattr(bbox, "h", 0) or 0)
        if not _looks_like_final_render_subtitle_band(
            "subtitle",
            x=x,
            y=y,
            w=w,
            h=h,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        ):
            continue
        width_ratio = w / max(1, canvas_width)
        center_x_ratio = (x + w / 2.0) / max(1, canvas_width)
        if width_ratio < 0.24 and (center_x_ratio < 0.28 or center_x_ratio > 0.72):
            continue
        center_y = y + h / 2.0
        start = float(getattr(region, "start_time", 0.0) or 0.0)
        end = float(getattr(region, "end_time", 0.0) or 0.0)
        weight = _subtitle_lane_candidate_weight(
            width_ratio=width_ratio,
            confidence=float(getattr(region, "confidence", 0.0) or 0.0),
            duration=end - start,
        )
        candidates.append((center_y, float(h), start, end, weight))
    if len(candidates) < 6:
        return None

    clusters: list[list[tuple[float, float, float, float, float]]] = []
    for candidate in sorted(candidates, key=lambda item: item[0]):
        if not clusters:
            clusters.append([candidate])
            continue
        cluster_center = _median([item[0] for item in clusters[-1]])
        cluster_height = _median([item[1] for item in clusters[-1]])
        cluster_tolerance = max(20.0, min(34.0, cluster_height * 0.58))
        if abs(candidate[0] - cluster_center) <= cluster_tolerance:
            clusters[-1].append(candidate)
        else:
            clusters.append([candidate])

    total_weight = sum(item[4] for item in candidates)
    if total_weight <= 0:
        return None
    best = max(clusters, key=lambda group: (sum(item[4] for item in group), len(group)))
    best_weight = sum(item[4] for item in best)
    if len(best) < 5 or best_weight / total_weight < 0.46:
        return None
    if max(item[3] for item in best) - min(item[2] for item in best) < 8.0:
        return None

    center = _median([item[0] for item in best])
    median_height = _median([item[1] for item in best])
    tolerance = max(50.0, min(78.0, median_height * 1.30))
    return center, tolerance


def _outside_stable_subtitle_lane(center_y: float, lane_center: float, lane_tolerance: float) -> bool:
    delta = float(center_y) - float(lane_center)
    tolerance = max(1.0, float(lane_tolerance or 1.0))
    upper_tolerance = max(18.0, min(30.0, tolerance * 0.45))
    lower_tolerance = max(36.0, min(92.0, tolerance))
    return delta < -upper_tolerance or delta > lower_tolerance


def _subtitle_lane_candidate_weight(*, width_ratio: float, confidence: float, duration: float) -> float:
    duration_weight = max(0.1, min(4.0, float(duration or 0.0)))
    width_weight = max(0.02, min(1.0, float(width_ratio or 0.0)) ** 2)
    if confidence <= 0.0:
        confidence_weight = 1.0
    else:
        confidence_weight = max(0.55, min(1.35, confidence / 85.0))
    return duration_weight * width_weight * confidence_weight

def _bridge_visual_subtitle_lane_gaps(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
) -> list[Any]:
    if len(regions) < 2:
        return regions
    output = list(regions)
    subtitle_regions = [
        region
        for region in output
        if str(getattr(region, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        and not str(getattr(region, "text", "") or "").strip()
    ]
    for current, following in zip(subtitle_regions, subtitle_regions[1:], strict=False):
        current_bbox = getattr(current, "bbox", None)
        next_bbox = getattr(following, "bbox", None)
        if current_bbox is None or next_bbox is None:
            continue
        current_end = float(getattr(current, "end_time", 0.0) or 0.0)
        next_start = float(getattr(following, "start_time", 0.0) or 0.0)
        gap = next_start - current_end
        if gap <= 0.0 or gap > 2.4:
            continue
        cy = int(getattr(current_bbox, "y", 0) or 0) + int(getattr(current_bbox, "h", 0) or 0) / 2.0
        ny = int(getattr(next_bbox, "y", 0) or 0) + int(getattr(next_bbox, "h", 0) or 0) / 2.0
        max_height = max(int(getattr(current_bbox, "h", 0) or 0), int(getattr(next_bbox, "h", 0) or 0), 1)
        if abs(cy - ny) > max(72.0, max_height * 0.9):
            continue
        try:
            current.end_time = next_start
        except Exception:
            continue
    return output


def _subtitle_center_ratio_limits(*, canvas_width: int, canvas_height: int) -> tuple[float, float]:
    if canvas_height > canvas_width:
        return 0.42, 0.82
    return 0.28, 0.94


def _compact_many_clean_regions(regions: list[SubtitleCleanOptions]) -> list[SubtitleCleanOptions]:
    """Merge only boxes that are close in both time and position.

    Broad time-spanning unions are fast, but they blur clean parts of the video
    when OCR/visual detection returns subtitle boxes at different moments.
    """
    cleaned = [region.clamped() for region in regions if region and region.any_enabled()]
    if len(cleaned) <= 3:
        return cleaned

    cleaned.sort(key=lambda item: (item.start_time, item.y, item.x))
    clusters: list[list[SubtitleCleanOptions]] = []
    for region in cleaned:
        if not clusters:
            clusters.append([region])
            continue
        last = clusters[-1]
        if _clean_regions_can_merge(last, region):
            last.append(region)
        else:
            clusters.append([region])

    compacted: list[SubtitleCleanOptions] = []
    for group in clusters:
        if len(group) == 1:
            compacted.append(group[0])
            continue
        min_x = min(region.x for region in group)
        min_y = min(region.y for region in group)
        max_x = max(region.x + region.width for region in group)
        max_y = max(region.y + region.height for region in group)
        start_time = min(region.start_time for region in group)
        end_time = max(region.end_time for region in group)
        blur_strength = min(
            32,
            max(int(region.blur_strength or 1) for region in group),
        )
        compacted.append(
            SubtitleCleanOptions(
                x=min_x,
                y=min_y,
                width=max(2, max_x - min_x),
                height=max(2, max_y - min_y),
                blur_enabled=True,
                blur_strength=blur_strength,
                box_enabled=False,
                start_time=start_time,
                end_time=end_time,
            )
        )
    compacted.sort(key=lambda item: (item.start_time, item.y, item.x))
    if len(compacted) >= MAX_FAST_DRAWBOX_REGIONS:
        banded = _compact_timed_subtitle_bands(compacted, max_regions=MAX_TIMED_SUBTITLE_BANDS)
        if banded:
            return banded
    return compacted


def _compact_regions_for_fast_render(
    regions: list[SubtitleCleanOptions],
    *,
    render_speed: str = "balanced",
) -> list[SubtitleCleanOptions]:
    del render_speed
    compacted = _compact_many_clean_regions(regions)
    if len(compacted) < FAST_LANE_BLUR_REGION_THRESHOLD:
        return compacted
    lane_compacted = _collapse_same_lane_blur_regions(compacted)
    if lane_compacted:
        return lane_compacted
    return compacted


def _timed_extra_clean_regions(regions: list[SubtitleCleanOptions]) -> list[SubtitleCleanOptions]:
    return [region for region in regions if region and region.any_enabled() and region.end_time > region.start_time]


def _collapse_same_lane_blur_regions(regions: list[SubtitleCleanOptions]) -> list[SubtitleCleanOptions] | None:
    blur_candidates = [
        (index, region.clamped())
        for index, region in enumerate(regions)
        if region.blur_enabled
        and not region.box_enabled
        and not region.crop_enabled
        and region.end_time > region.start_time
    ]
    blur_regions = [region for _index, region in blur_candidates]
    if len(blur_regions) < FAST_LANE_BLUR_REGION_THRESHOLD:
        return None

    centers = [region.y + region.height / 2.0 for region in blur_regions]
    heights = [max(1, region.height) for region in blur_regions]
    median_center = _median(centers)
    median_height = _median(heights)
    lane_tolerance = max(72.0, median_height * 0.85)
    lane_candidates = [
        (index, region)
        for index, region in blur_candidates
        if abs((region.y + region.height / 2.0) - median_center) <= lane_tolerance
    ]
    lane_regions = [region for _index, region in lane_candidates]
    if len(lane_regions) < FAST_LANE_BLUR_REGION_THRESHOLD:
        return None
    if len(lane_regions) / max(1, len(regions)) < 0.70:
        return None

    time_ranges = sorted((region.start_time, region.end_time) for region in lane_regions)
    span_start = min(start for start, _end in time_ranges)
    span_end = max(end for _start, end in time_ranges)
    span_duration = max(0.001, span_end - span_start)
    covered_duration = sum(max(0.0, end - start) for start, end in time_ranges)
    max_gap = 0.0
    previous_end = time_ranges[0][1]
    for start, end in time_ranges[1:]:
        max_gap = max(max_gap, start - previous_end)
        previous_end = max(previous_end, end)
    if covered_duration / span_duration < MIN_LANE_COLLAPSE_COVERAGE_RATIO:
        return None
    if max_gap > MAX_LANE_COLLAPSE_GAP_SECONDS:
        return None

    min_x = min(region.x for region in lane_regions)
    max_x = max(region.x + region.width for region in lane_regions)
    min_y = min(region.y for region in lane_regions)
    max_y = max(region.y + region.height for region in lane_regions)
    lane_height = max_y - min_y
    if lane_height > max(240, int(median_height * 2.4)):
        return None

    collapsed = SubtitleCleanOptions(
        x=max(0, int(min_x)),
        y=max(0, int(min_y)),
        width=max(2, int(max_x - min_x)),
        height=max(2, int(lane_height)),
        blur_enabled=True,
        blur_strength=min(36, max(int(region.blur_strength or 1) for region in lane_regions)),
        box_enabled=False,
        start_time=min(region.start_time for region in lane_regions),
        end_time=max(region.end_time for region in lane_regions),
    )
    lane_indices = {index for index, _region in lane_candidates}
    remainder = [region for index, region in enumerate(regions) if index not in lane_indices]
    result = [collapsed, *remainder]
    result.sort(key=lambda item: (item.start_time, item.y, item.x))
    return result


def _fast_drawbox_clean_region(region: SubtitleCleanOptions) -> SubtitleCleanOptions:
    opts = region.clamped()
    return SubtitleCleanOptions(
        x=opts.x,
        y=opts.y,
        width=opts.width,
        height=opts.height,
        blur_enabled=False,
        blur_strength=opts.blur_strength,
        box_enabled=True,
        box_color="#000000",
        box_opacity=48,
        start_time=opts.start_time,
        end_time=opts.end_time,
    )


def _clean_regions_can_merge(group: list[SubtitleCleanOptions], candidate: SubtitleCleanOptions) -> bool:
    group_start = min(item.start_time for item in group)
    group_end = max(item.end_time for item in group)
    if group_end <= group_start or candidate.end_time <= candidate.start_time:
        return False
    temporal_gap = candidate.start_time - group_end
    if temporal_gap > 0.05:
        return False
    overlap = min(group_end, candidate.end_time) - max(group_start, candidate.start_time)
    candidate_duration = max(0.001, candidate.end_time - candidate.start_time)
    group_duration = max(0.001, group_end - group_start)
    if overlap < max(0.08, min(candidate_duration, group_duration) * 0.25):
        return False
    merged_start = min(group_start, candidate.start_time)
    merged_end = max(group_end, candidate.end_time)
    if merged_end - merged_start > 4.0:
        return False

    min_y = min([item.y for item in group] + [candidate.y])
    max_y = max([item.y + item.height for item in group] + [candidate.y + candidate.height])
    merged_height = max_y - min_y
    max_height = max([item.height for item in group] + [candidate.height])
    if merged_height > max(150, int(max_height * 1.75)):
        return False

    group_center = sum(item.y + item.height / 2 for item in group) / len(group)
    candidate_center = candidate.y + candidate.height / 2
    return not abs(candidate_center - group_center) > max(60, max_height * 0.75)


def _compact_timed_subtitle_bands(
    regions: list[SubtitleCleanOptions],
    *,
    max_regions: int,
) -> list[SubtitleCleanOptions]:
    if not regions:
        return []
    groups: list[list[SubtitleCleanOptions]] = []
    current: list[SubtitleCleanOptions] = []
    current_start = 0.0
    max_group_duration = 4.8
    for region in sorted(regions, key=lambda item: (item.start_time, item.y, item.x)):
        if not current:
            current = [region]
            current_start = region.start_time
            continue
        if region.start_time - current_start <= max_group_duration:
            current.append(region)
            continue
        groups.append(current)
        current = [region]
        current_start = region.start_time
    if current:
        groups.append(current)

    bands = [_subtitle_band_from_clean_regions(group, index) for index, group in enumerate(groups, start=1)]
    bands = [band for band in bands if band is not None]
    if len(bands) <= max_regions:
        return bands
    bands.sort(key=lambda item: ((item.end_time - item.start_time), item.width * item.height), reverse=True)
    return sorted(bands[:max_regions], key=lambda item: (item.start_time, item.y, item.x))


def _subtitle_band_from_clean_regions(group: list[SubtitleCleanOptions], index: int) -> SubtitleCleanOptions | None:
    del index
    if not group:
        return None
    min_x = min(region.x for region in group)
    max_x = max(region.x + region.width for region in group)
    centers = sorted(region.y + region.height / 2.0 for region in group)
    heights = sorted(region.height for region in group)
    center = _median(centers)
    median_height = _median(heights)
    band_height = max(80, min(200, int(round(median_height * 1.6))))
    y = max(0, int(round(center - band_height / 2.0)))
    width = max(2, int(max_x - min_x))
    median_width = _median([region.width for region in group])
    if median_width > 0:
        width_cap = max(2, int(round(median_width * 1.35)))
        if width > width_cap:
            center_x = _median([region.x + region.width / 2.0 for region in group])
            width = width_cap
            min_x = max(0, int(round(center_x - width / 2.0)))
    return SubtitleCleanOptions(
        x=max(0, int(min_x)),
        y=y,
        width=width,
        height=band_height,
        blur_enabled=False,
        blur_strength=min(32, max(18, int(sum(region.blur_strength for region in group) / len(group)))),
        box_enabled=True,
        box_color="#000000",
        box_opacity=48,
        start_time=min(region.start_time for region in group),
        end_time=max(region.end_time for region in group),
    )


def _median(values: list[float] | list[int]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _append_fast_delogo_filter_graph(
    filter_parts: list[str],
    source_label: str,
    output_prefix: str,
    region: SubtitleCleanOptions,
) -> str:
    opts = region.clamped()
    current = source_label if str(source_label).startswith("[") else f"[{source_label}]"
    prefix = "".join(char for char in str(output_prefix) if char.isalnum() or char == "_") or "ocrmask"
    next_label = f"[{prefix}delogo]"
    x = max(1, int(opts.x))
    y = max(1, int(opts.y))
    w = max(2, int(opts.width) - 2)
    h = max(2, int(opts.height) - 2)
    filter_parts.append(f"{current}delogo=x={x}:y={y}:w={w}:h={h}:show=0{_delogo_enable_suffix(opts)}{next_label}")
    return next_label


def _delogo_enable_suffix(options: SubtitleCleanOptions) -> str:
    start = max(0.0, float(options.start_time or 0.0))
    end = max(0.0, float(options.end_time or 0.0))
    if end <= start:
        return ""
    return f":enable='between(t,{start:.3f},{end:.3f})'"


def _ffmpeg_preset(encoder: str, speed: str) -> str:
    speed_value = (speed or "balanced").lower()
    if "nvenc" in (encoder or "").lower():
        return {"fast": "p1", "balanced": "p4", "quality": "p7"}.get(speed_value, "p4")
    return {"fast": "veryfast", "balanced": "medium", "quality": "slow"}.get(speed_value, "medium")


def _should_retry_without_gpu(encoder: str, error_text: str) -> bool:
    if not is_gpu_encoder(encoder):
        return False
    lowered = str(error_text or "").lower()
    markers = (
        "nvenc",
        "qsv",
        "amf",
        "cuda",
        "d3d11",
        "no capable devices found",
        "cannot load libcuda",
        "failed loading nvenc",
        "nvidia driver",
        "could not open encoder",
        "function not implemented",
        "driver does not support the required nvenc api version",
        "minimum required nvidia driver",
    )
    return any(marker in lowered for marker in markers)


def _should_emit_ffmpeg_line(line: str) -> bool:
    lowered = line.lower()
    return "duration:" in lowered or "time=" in lowered or "error" in lowered or "invalid" in lowered
