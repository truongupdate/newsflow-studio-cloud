"""Post-render AI video quality review and safe fix suggestions."""

from __future__ import annotations

import json
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text
from app_newsflow_legacy.services.reference_style_benchmark import (
    PASS_SCORE,
    ReferenceStyleBenchmark,
    StyleBenchmarkInput,
    StyleBenchmarkResult,
    sanitize_benchmark_fixes,
)

_LOG = get_logger(__name__)

_ALLOWED_SUBTITLE_POSITIONS = {"lower_safe", "center", "top"}
_ALLOWED_SUBTITLE_STYLES = {"classic", "karaoke", "word_by_word"}
_ALLOWED_ZOOM = {"gentle", "strong", "off"}
_ALLOWED_STYLE_PRESETS = {"newsflow_viral_news", "clean_editorial", "classic"}
_ALLOWED_QUALITY = {"draft", "balanced", "high"}
_ALLOWED_SOURCE_POSITIONS = {"top", "top_left", "hidden"}
_ALLOWED_IMAGE_FIT_MODES = {"fit_blur", "cover_crop", "contain"}
_ALLOWED_BRANDED_OVERLAY_STYLES = {"brand_bug"}
_ALLOWED_SFX = {
    "hit_soft",
    "pop",
    "whoosh_light",
    "riser_short",
    "impact_soft",
    "click",
    "tick",
}
_ALLOWED_FFMPEG_PRESETS = {
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
}


class VideoReviewInput(BaseModel):
    """Data sent to the post-render reviewer."""

    video_id: int
    video_path: str
    frame_paths: list[str] = Field(default_factory=list)
    duration_sec: float = 0.0
    visual_count: int = 0
    attempt: int = 0
    render_options: dict[str, Any] = Field(default_factory=dict)


class RawVideoReviewResult(BaseModel):
    """Loose AI response before repair."""

    score: float = 75.0
    should_rerender: bool = False
    issues: list[str] = Field(default_factory=list)
    suggested_options: dict[str, Any] = Field(default_factory=dict)
    rationale: str = ""


class VideoReviewResult(BaseModel):
    """Safe review result consumed by the render pipeline."""

    score: float = 75.0
    should_rerender: bool = False
    critical_failures: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    suggested_options: dict[str, object] = Field(default_factory=dict)
    rationale: str = ""
    fallback_reason: str | None = None


class VideoQualityReviewer(Protocol):
    """Port for reviewing a completed render."""

    async def review(self, inputs: VideoReviewInput) -> VideoReviewResult:
        """Return quality score and safe rerender suggestions."""
        ...


class AIFrameVideoReviewer:
    """Review rendered frames with a vision-capable provider when available."""

    def __init__(
        self,
        provider_or_registry: object | None,
        *,
        style_benchmark: ReferenceStyleBenchmark | None = None,
    ) -> None:
        self._provider_or_registry = provider_or_registry
        self._style_benchmark = style_benchmark

    async def review(self, inputs: VideoReviewInput) -> VideoReviewResult:
        benchmark = await self._run_style_benchmark(inputs)
        provider = _resolve_provider(self._provider_or_registry)
        complete = getattr(provider, "complete_json_with_images", None)
        if not callable(complete) or not inputs.frame_paths:
            return _merge_benchmark_review(
                _fallback_review(inputs, "vision provider unavailable"), benchmark
            )
        try:
            raw = await complete(
                _system_prompt(),
                _user_prompt(inputs),
                list(inputs.frame_paths),
                RawVideoReviewResult,
            )
            return _merge_benchmark_review(_repair_review(raw), benchmark)
        except (Exception, ValidationError) as exc:  # best-effort review only
            reason = redact_sensitive_text(exc)
            _LOG.warning("AI video quality review failed: %s", reason)
            return _merge_benchmark_review(_fallback_review(inputs, reason), benchmark)

    async def _run_style_benchmark(
        self, inputs: VideoReviewInput
    ) -> StyleBenchmarkResult | None:
        if self._style_benchmark is None:
            return None
        try:
            return await self._style_benchmark.review(
                StyleBenchmarkInput(
                    video_id=inputs.video_id,
                    video_path=inputs.video_path,
                    frame_paths=list(inputs.frame_paths),
                    duration_sec=inputs.duration_sec,
                    visual_count=inputs.visual_count,
                    attempt=inputs.attempt,
                    render_options=dict(inputs.render_options),
                )
            )
        except Exception as exc:  # best-effort review only
            reason = redact_sensitive_text(exc)
            _LOG.warning("Reference style benchmark failed: %s", reason)
            return None


def sanitize_review_fixes(values: dict[str, Any]) -> dict[str, object]:
    """Allow only safe, existing render options from reviewer suggestions."""
    result: dict[str, object] = {}
    for key, value in values.items():
        if key == "scene_cut_seconds":
            result[key] = _clamp_float(value, 2.2, 1.2, 6.0)
        elif (
            key == "subtitle_position"
            and str(value) in _ALLOWED_SUBTITLE_POSITIONS
        ) or (key == "zoom_intensity" and str(value) in _ALLOWED_ZOOM):
            result[key] = str(value)
        elif key in {
            "subtitles_enabled",
            "news_banner",
            "number_popups",
            "progress_bar",
            "headline_card",
            "branded_overlay_enabled",
            "karaoke_captions",
            "source_bar_enabled",
            "blur_background",
            "subtitle_box",
            "subtitle_stroke",
            "subtitle_shadow",
            "subtitle_highlight_current_word",
            "audio_ducking",
        }:
            result[key] = bool(value)
        elif (
            (key == "subtitle_style" and str(value) in _ALLOWED_SUBTITLE_STYLES)
            or (
                key == "source_bar_position"
                and str(value) in _ALLOWED_SOURCE_POSITIONS
            )
            or (key == "image_fit_mode" and str(value) in _ALLOWED_IMAGE_FIT_MODES)
        ):
            result[key] = str(value)
        elif key == "subtitle_font_size":
            result[key] = int(_clamp_float(value, 54, 32, 86))
        elif key == "subtitle_max_lines":
            result[key] = int(_clamp_float(value, 2, 1, 3))
        elif key == "source_bar_opacity":
            result[key] = _clamp_float(value, 0.0, 0.0, 0.45)
        elif key == "source_bar_font_size":
            result[key] = int(_clamp_float(value, 12, 10, 32))
        elif (
            (key == "style_preset" and str(value) in _ALLOWED_STYLE_PRESETS)
            or (key == "render_quality" and str(value) in _ALLOWED_QUALITY)
            or (
                key == "branded_overlay_style"
                and str(value) in _ALLOWED_BRANDED_OVERLAY_STYLES
            )
        ):
            result[key] = str(value)
        elif key == "branded_overlay_color":
            text = str(value).strip().lower()
            if _valid_hex_color(text):
                result[key] = text
        elif key == "render_crf":
            result[key] = int(_clamp_float(value, 20, 16, 32))
        elif key == "render_bitrate":
            text = str(value).strip().upper()
            if _valid_bitrate(text):
                result[key] = text
        elif key == "ffmpeg_preset" and str(value) in _ALLOWED_FFMPEG_PRESETS:
            result[key] = str(value)
        elif key == "fps":
            result[key] = int(_clamp_float(value, 30, 24, 60))
        elif key == "music_volume_db":
            result[key] = int(_clamp_float(value, -21, -24, -18))
        elif key == "voice_volume_db":
            result[key] = int(_clamp_float(value, -4, -6, -3))
        elif key == "sfx_volume_db":
            result[key] = int(_clamp_float(value, -16, -20, -12))
        elif key in {"hook_sfx", "transition_sfx", "climax_sfx"}:
            cleaned = _sfx_names(value)
            if cleaned:
                result[key] = cleaned
    return result


def _resolve_provider(provider_or_registry: object | None) -> object | None:
    if provider_or_registry is None:
        return None
    resolve = getattr(provider_or_registry, "resolve", None)
    if callable(resolve):
        try:
            return resolve()
        except Exception:
            return None
    return provider_or_registry


def _repair_review(raw: RawVideoReviewResult) -> VideoReviewResult:
    fixes = sanitize_review_fixes(raw.suggested_options)
    score = _clamp_float(raw.score, 75.0, 0.0, 100.0)
    return VideoReviewResult(
        score=score,
        should_rerender=bool(raw.should_rerender and fixes),
        issues=_clean_list(raw.issues, limit=8, max_len=120),
        suggested_options=fixes,
        rationale=str(raw.rationale or "").strip()[:400],
    )

def _merge_benchmark_review(
    review: VideoReviewResult, benchmark: StyleBenchmarkResult | None
) -> VideoReviewResult:
    if benchmark is None:
        return review
    score = _clamp_float(benchmark.score, review.score, 0.0, 100.0)
    critical = _clean_list(
        list(benchmark.critical_failures or []), limit=6, max_len=140
    )
    benchmark_issues = _clean_list(list(benchmark.issues or []), limit=8, max_len=140)
    fixes = sanitize_review_fixes(dict(review.suggested_options))
    fixes.update(sanitize_benchmark_fixes(dict(benchmark.suggested_options or {})))
    rationale_parts = [review.rationale]
    if benchmark.rationale:
        rationale_parts.append(benchmark.rationale)
    should_rerender = bool(review.should_rerender or critical or (fixes and score < PASS_SCORE))
    return VideoReviewResult(
        score=score,
        should_rerender=should_rerender,
        critical_failures=critical,
        issues=_clean_list(benchmark_issues + review.issues, limit=10, max_len=140),
        suggested_options=fixes,
        rationale=" ".join(part for part in rationale_parts if part).strip()[:600],
        fallback_reason=review.fallback_reason,
    )


def _fallback_review(inputs: VideoReviewInput, reason: str) -> VideoReviewResult:
    fixes: dict[str, object] = {}
    issues: list[str] = []
    score = 82.0
    if inputs.visual_count <= 1:
        score = 72.0
        issues.append("Video uses too few visuals and may feel static.")
        fixes["zoom_intensity"] = "strong"
        fixes["scene_cut_seconds"] = 2.2
    if inputs.duration_sec > 50 and inputs.render_options.get("scene_cut_seconds", 3.0) > 4:
        score = min(score, 74.0)
        issues.append("Long video has slow scene pacing.")
        fixes["scene_cut_seconds"] = 2.8
    return VideoReviewResult(
        score=score,
        should_rerender=bool(fixes),
        issues=issues,
        suggested_options=fixes,
        rationale="Metadata-based fallback review.",
        fallback_reason=reason,
    )


def _system_prompt() -> str:
    return "\n".join(
        (
            "You are a strict short-form Vietnamese news video editor.",
            "Review the supplied video frames for readability, pacing, visual variety, "
            "subtitle placement, and overlay clutter.",
            "Check whether the edit alternates full-frame cover shots with fit-over-blur "
            "shots for screenshots, maps, wide images, and non-9:16 source media.",
            "Flag missing zoom/slide motion when still images feel static or scenes repeat.",
            "Do not invent facts or request new assets.",
            "Suggest only safe render option changes from the schema.",
            "Return only a valid JSON object.",
        )
    )


def _user_prompt(inputs: VideoReviewInput) -> str:
    payload = {
        "video_id": inputs.video_id,
        "video_path": inputs.video_path,
        "duration_sec": inputs.duration_sec,
        "visual_count": inputs.visual_count,
        "attempt": inputs.attempt,
        "render_options": inputs.render_options,
        "reference_checks": [
            "missing_fit_blur: non-9:16 images, screenshots, maps, or source captures are cropped instead of preserved over a blurred background",
            "missing_zoom_or_pan: still-image scenes do not visibly zoom/slide",
            "too_static: the same visual holds too long or repeats without motion",
            "overcropped_subject: important text, face, map labels, or product details are cut off",
        ],
        "allowed_suggested_options": [
            "scene_cut_seconds",
            "subtitle_position",
            "zoom_intensity",
            "subtitles_enabled",
            "news_banner",
            "number_popups",
            "progress_bar",
            "headline_card",
            "branded_overlay_enabled",
            "karaoke_captions",
            "source_bar_enabled",
            "source_bar_position",
            "image_fit_mode",
            "blur_background",
            "subtitle_font_size",
            "subtitle_max_lines",
            "style_preset",
            "render_quality",
            "render_crf",
            "render_bitrate",
            "ffmpeg_preset",
            "fps",
            "subtitle_style",
            "subtitle_box",
            "subtitle_stroke",
            "subtitle_shadow",
            "subtitle_highlight_current_word",
            "source_bar_opacity",
            "source_bar_font_size",
            "audio_ducking",
            "music_volume_db",
            "voice_volume_db",
            "sfx_volume_db",
            "hook_sfx",
            "transition_sfx",
            "climax_sfx",
            "branded_overlay_style",
            "branded_overlay_color",
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _clean_list(values: list[str], *, limit: int, max_len: int) -> list[str]:
    cleaned: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        cleaned.append(text[:max_len])
        if len(cleaned) >= limit:
            break
    return cleaned


def _clamp_float(value: object, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return round(max(minimum, min(maximum, number)), 3)


def _valid_bitrate(value: str) -> bool:
    if not value or len(value) > 8:
        return False
    unit = value[-1]
    if unit not in {"K", "M"}:
        return False
    try:
        amount = float(value[:-1])
    except ValueError:
        return False
    return 0.1 <= amount <= 80

def _valid_hex_color(value: str) -> bool:
    text = str(value or "").strip()
    if len(text) != 7 or not text.startswith("#"):
        return False
    return all(char in "0123456789abcdefABCDEF" for char in text[1:])

def _sfx_names(value: object) -> list[str]:
    if isinstance(value, str):
        raw_values = [value]
    elif isinstance(value, (list, tuple, set)):
        raw_values = list(value)
    else:
        return []

    cleaned: list[str] = []
    for item in raw_values:
        name = str(item or "").strip().lower()
        if name in _ALLOWED_SFX and name not in cleaned:
            cleaned.append(name)
    return cleaned


__all__ = [
    "AIFrameVideoReviewer",
    "RawVideoReviewResult",
    "VideoQualityReviewer",
    "VideoReviewInput",
    "VideoReviewResult",
    "sanitize_review_fixes",
]
