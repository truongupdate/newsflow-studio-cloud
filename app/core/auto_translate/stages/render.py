"""Render stage: remove original text, burn target subtitles, mux the final video.

Owns the in-video text-removal pass, the deferred clean-region geometry for the
final render, target subtitle generation, and the final ffmpeg render.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.core.auto_translate.artifacts import RenderResult
from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.models import AutoTranslateRoundConfig
from app.core.auto_translate.text_utils import (
    _FINAL_RENDER_MAX_CLEAN_REGIONS,
    _final_render_text_remove_mode,
    _source_output_stem,
    _strict_bottom_clean_regions_for_final_render,
    _strict_bottom_subtitle_blur_region,
    _timeline_clean_regions_for_final_render,
)
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.render.ffmpeg_builder import (
    cpu_fallback_encoder,
    ffmpeg_encoder_available,
    is_gpu_encoder,
    normalize_encoder_preset,
    resolve_encoder_for_hardware_accel,
)
from app.core.renderer import FinalRenderOptions, FinalVideoRenderer
from app.core.target_subtitle_generator import TargetSubtitleGenerator, TargetSubtitleOptions
from app.core.video_text_processing_pipeline import VideoTextProcessingOptions, VideoTextProcessingPipeline

def _config_bool(config: dict, key: str, default: bool = False) -> bool:
    value = config.get(key)
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)

def _config_int(config: dict, key: str, default: int) -> int:
    value = config.get(key)
    try:
        return int(default if value is None else value)
    except (TypeError, ValueError):
        return int(default)

def _config_float(config: dict, key: str, default: float) -> float:
    value = config.get(key)
    try:
        return float(default if value is None else value)
    except (TypeError, ValueError):
        return float(default)

def _final_render_region_budget(value: object) -> int:
    try:
        return max(1, int(value or _FINAL_RENDER_MAX_CLEAN_REGIONS))
    except (TypeError, ValueError):
        return _FINAL_RENDER_MAX_CLEAN_REGIONS


def _target_subtitle_position(configured_position: str, text_region_timeline_json: object) -> str:
    position = str(configured_position or "auto").strip().lower()
    if position == "auto" and str(text_region_timeline_json or "").strip():
        return "same_as_original"
    return position


def _replacement_windows_from_translated_segments(path: Path, *, source_duration: float) -> list[dict[str, float]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        return []
    duration = max(0.0, float(source_duration or 0.0))
    windows: list[dict[str, float]] = []
    for item in segments:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "ok") != "ok":
            continue
        start = _config_float(item, "start_time", _config_float(item, "start", 0.0))
        end = _config_float(item, "end_time", _config_float(item, "end", start))
        if end <= start:
            continue
        start = max(0.0, start)
        end = max(start + 0.05, end)
        if duration > 0.0:
            if start >= duration:
                continue
            end = min(duration, end)
        windows.append({"start_time": round(start, 3), "end_time": round(end, 3)})
    return windows


def _ocr_max_frames_for_render(config: dict, *, scan_every_frame: bool, replacement_window_count: int) -> int:
    if scan_every_frame:
        return 0
    configured = _config_int(config, "ocr_max_frames", 0)
    if configured <= 0:
        return 0
    frame_budget = max(4, min(240, configured))
    if replacement_window_count > 0:
        frame_budget = max(frame_budget, min(360, replacement_window_count * 2))
    return frame_budget


class RenderStage:
    def __init__(
        self,
        *,
        text_pipeline_cls=VideoTextProcessingPipeline,
        subtitle_generator_cls=TargetSubtitleGenerator,
        renderer_cls=FinalVideoRenderer,
    ):
        self._text_pipeline_cls = text_pipeline_cls
        self._subtitle_generator_cls = subtitle_generator_cls
        self._renderer_cls = renderer_cls

    def run(
        self,
        ctx: PipelineContext,
        *,
        round_config: AutoTranslateRoundConfig,
        video_meta,
        text_dir: Path,
        subtitle_dir: Path,
        render_dir: Path,
        translated_json: Path,
        voice_timeline_json: str,
        final_audio: Path,
        source_duration: float,
    ) -> RenderResult:
        avoid_intermediate_render = bool(ctx.config.get("avoid_intermediate_render", True))
        ocr_scan_every_frame = _config_bool(ctx.config, "ocr_scan_every_frame", False)
        replacement_windows = _replacement_windows_from_translated_segments(
            translated_json,
            source_duration=source_duration,
        )
        ocr_max_frames = _ocr_max_frames_for_render(
            ctx.config,
            scan_every_frame=ocr_scan_every_frame,
            replacement_window_count=len(replacement_windows),
        )
        ocr_min_confidence = max(
            0.0,
            min(
                100.0,
                _config_float(
                    ctx.config,
                    "ocr_min_confidence",
                    _config_float(ctx.config, "source_ocr_refine_min_confidence", 45.0),
                ),
            ),
        )
        fast_visual_detector = _config_bool(ctx.config, "ocr_fast_visual_detector", False)
        text_result = self._text_pipeline_cls(
            ffmpeg_path=ctx.ffmpeg.ffmpeg_path,
            ffprobe_path=ctx.ffmpeg.ffprobe_path,
        ).process(
            ctx.input_video,
            text_dir,
            options=VideoTextProcessingOptions(
                enabled=True,
                sample_interval=float(round_config.ocr_sample_interval),
                min_confidence=ocr_min_confidence,
                max_frames=ocr_max_frames,
                padding=max(8, min(36, int(round_config.bbox_padding))),
                min_duration=0.25,
                max_gap=max(0.85, float(round_config.ocr_sample_interval) * 2.8),
                bbox_merge_threshold=0.20,
                bbox_mode="union",
                remove_mode=str(round_config.text_remove_mode or "blur"),
                blur_strength=int(round_config.blur_strength),
                box_opacity=0.94,
                crf=max(20, min(26, int(round_config.render_crf or 23))),
                preset="ultrafast",
                reuse_cache=bool(ctx.config.get("reuse_ocr_regions")),
                prefer_visual_detector=fast_visual_detector,
                force_visual_detector=fast_visual_detector,
                remove_watermarks=_config_bool(ctx.config, "ocr_remove_watermarks", True),
                scan_every_frame=ocr_scan_every_frame,
                ocr_parallelism=max(0, min(8, int(ctx.config.get("ocr_parallelism") or 0))),
                replacement_windows=replacement_windows,
                target_language=str(ctx.config["target_language"]),
                render_removed_video=not avoid_intermediate_render,
                remove_visual_fallback_text=True,
            ),
            cancel_event=ctx.cancel_event,
            on_log=ctx.log,
        )
        processed_video = text_result.processed_video_path if text_result.processed_video_path else ctx.input_video
        extra_clean_regions = self._build_extra_clean_regions(
            ctx,
            round_config=round_config,
            video_meta=video_meta,
            text_result=text_result,
            source_duration=source_duration,
        )

        subtitle_position = _target_subtitle_position(
            str(round_config.subtitle_position),
            text_result.text_region_timeline_json,
        )
        subtitle_result = self._subtitle_generator_cls().generate(
            translated_json,
            subtitle_dir,
            voice_timeline_json=voice_timeline_json or None,
            text_region_timeline_json=text_result.text_region_timeline_json or None,
            options=TargetSubtitleOptions(
                position=subtitle_position,
                video_width=int(video_meta.width or 960),
                video_height=int(video_meta.height or 720),
                max_lines=int(ctx.config["subtitle_max_lines"]),
                max_chars_per_line=int(round_config.subtitle_max_chars_per_line),
                margin_vertical=70,
                font_size=42,
            ),
            on_log=ctx.log,
        )

        round_video = render_dir / f"{_source_output_stem(ctx.input_video)}_vi_r{round_config.round_index:02d}.mp4"
        self.render_final_video(
            ctx,
            processed_video,
            str(final_audio),
            subtitle_result.ass_path,
            str(round_video),
            source_duration=source_duration,
            crf=int(round_config.render_crf),
            source_width=int(video_meta.width or 0),
            source_height=int(video_meta.height or 0),
            extra_clean_regions=extra_clean_regions,
        )
        return RenderResult(
            round_video=round_video,
            processed_video=str(processed_video),
            text_region_timeline_json=text_result.text_region_timeline_json,
            text_removal_report_json=text_result.text_removal_report_json,
            subtitle_ass=subtitle_result.ass_path,
            subtitle_srt=subtitle_result.srt_path,
        )

    def _build_extra_clean_regions(
        self,
        ctx: PipelineContext,
        *,
        round_config: AutoTranslateRoundConfig,
        video_meta,
        text_result,
        source_duration: float,
    ) -> list[SubtitleCleanOptions]:
        extra_clean_regions: list[SubtitleCleanOptions] = []
        if text_result.deferred_removal and text_result.text_region_timeline_json and text_result.removed_region_count > 0:
            region_budget = _final_render_region_budget(ctx.config.get("final_render_max_clean_regions"))
            extra_clean_regions = _timeline_clean_regions_for_final_render(
                text_result.text_region_timeline_json,
                canvas_width=int(video_meta.width or 0),
                canvas_height=int(video_meta.height or 0),
                padding=max(8, min(36, int(round_config.bbox_padding))),
                blur_strength=int(round_config.blur_strength),
                mode=_final_render_text_remove_mode(
                    round_config.text_remove_mode,
                    text_result.text_region_timeline_json,
                    canvas_width=int(video_meta.width or 0),
                    canvas_height=int(video_meta.height or 0),
                ),
                box_opacity=98.0,
                max_regions=region_budget,
            )
            strict_requested = _config_bool(ctx.config, "strict_bottom_subtitle_blur", False)
            auto_strict_threshold = max(24, min(72, region_budget))
            auto_strict_needed = len(extra_clean_regions) > auto_strict_threshold
            if strict_requested or auto_strict_needed:
                strict_region = _strict_bottom_subtitle_blur_region(
                    canvas_width=int(video_meta.width or 0),
                    canvas_height=int(video_meta.height or 0),
                    duration=source_duration,
                    blur_strength=int(round_config.blur_strength),
                )
                before_strict_count = len(extra_clean_regions)
                extra_clean_regions = _strict_bottom_clean_regions_for_final_render(
                    extra_clean_regions,
                    strict_region,
                    canvas_width=int(video_meta.width or 0),
                    canvas_height=int(video_meta.height or 0),
                )
                if strict_requested:
                    ctx.log(
                        "Render final: strict blur dai subtitle goc trong toan video de tranh lo hard-sub bi OCR sot."
                    )
                else:
                    ctx.log(
                        "Render final: auto strict bottom blur vi co "
                        f"{before_strict_count} vung clean, tranh FFmpeg filter graph qua nang."
                    )
                if before_strict_count + 1 > len(extra_clean_regions):
                    ctx.log(
                        "Render final: strict bottom blur da gom/cat bot "
                        f"{before_strict_count + 1} -> {len(extra_clean_regions)} vung de render nhanh hon."
                    )
            if text_result.removed_region_count > len(extra_clean_regions):
                ctx.log(
                    f"Render final: bo qua {text_result.removed_region_count - len(extra_clean_regions)} bbox khong an toan sau khi clamp blur render."
                )
            ctx.log(
                f"Render final: defer clean {len(extra_clean_regions)} bbox chu goc vao pass render cuoi, bo qua text_removed.mp4 trung gian."
            )
        elif text_result.processed_video_path:
            ctx.log(f"Render final: dung video da blur/xoa chu trung gian: {text_result.processed_video_path}")
        return extra_clean_regions

    def render_final_video(
        self,
        ctx: PipelineContext,
        processed_video: str,
        final_audio: str,
        subtitle_ass: str,
        output_video: str,
        *,
        source_duration: float,
        crf: int,
        source_width: int = 0,
        source_height: int = 0,
        extra_clean_regions: list[SubtitleCleanOptions] | None = None,
    ) -> None:
        Path(output_video).parent.mkdir(parents=True, exist_ok=True)
        requested_encoder = str(ctx.config.get("render_encoder") or "").strip() or None
        encoder = resolve_encoder_for_hardware_accel(
            getattr(ctx.app_config, "render_hardware_accel", "auto"),
            ctx.ffmpeg.ffmpeg_path,
            requested_encoder=requested_encoder,
        )
        fallback_reason = ""
        if is_gpu_encoder(encoder) and not ffmpeg_encoder_available(ctx.ffmpeg.ffmpeg_path, encoder):
            fallback_reason = f"Không thấy encoder {encoder} trong FFmpeg, fallback {cpu_fallback_encoder(encoder)}."
            encoder = cpu_fallback_encoder(encoder)
            ctx.log(fallback_reason)
        clean_regions = list(extra_clean_regions or [])
        try:
            voice_duration = float(ctx.ffmpeg.probe_duration(final_audio) or 0.0)
        except Exception:
            voice_duration = 0.0
        if source_duration > 0 and voice_duration > source_duration + 0.35:
            ctx.log(
                f"Render final: clamp voice duration {voice_duration:.2f}s -> {source_duration:.2f}s de giu timeline video goc."
            )
            voice_duration = float(source_duration)
        render_options = FinalRenderOptions(
            ratio="source",
            resolution="source",
            fps=0,
            encoder=encoder,
            video_bitrate="",
            audio_bitrate=str(ctx.config["audio_bitrate"]),
            ffmpeg_preset=normalize_encoder_preset(encoder, str(ctx.config.get("render_preset") or "medium")),
            crf=int(crf),
            source_audio_mode="mute",
            source_audio_volume=0.0,
            use_voice=True,
            voice_align=False,
            freeze_if_voice_longer=False,
            pad_voice_silence=True,
            burn_subtitle=True,
            subtitle_path=subtitle_ass,
            blur_enabled=bool(clean_regions),
            clean_options=None,
            extra_clean_regions=clean_regions,
            watermark_enabled=False,
            preview_seconds=0,
            source_width=int(source_width or 0),
            source_height=int(source_height or 0),
            source_duration=max(0.01, float(source_duration)),
            voice_duration=max(0.0, voice_duration),
            has_source_audio=True,
        )
        renderer = self._renderer_cls(ctx.ffmpeg.ffmpeg_path)
        ctx.log(
            "Render final: "
            f"encoder={render_options.encoder}, subtitle={subtitle_ass}, "
            f"deferred_blur_regions={len(clean_regions)}, input={processed_video}"
        )
        renderer.render(
            processed_video,
            output_video,
            voice_path=final_audio,
            options=render_options,
            cancel_event=ctx.cancel_event,
            on_log=lambda line: ctx.log(f"FFmpeg: {line}"),
            on_progress=None,
        )
        duration = ctx.ffmpeg.probe_duration(output_video)
        ctx.log(f"Render final hoÃƒ n táÂÂt: {output_video} duration={duration}")

