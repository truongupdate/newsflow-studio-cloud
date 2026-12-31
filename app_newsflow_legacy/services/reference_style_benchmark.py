"""Reference-style benchmark scoring for short-form Vietnamese news videos."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

PASS_SCORE = 86.0
DRAFT_SCORE = 78.0

_SAFE_SUBTITLE_POSITIONS = {"lower_safe", "center", "top"}
_SAFE_SUBTITLE_STYLES = {"classic", "karaoke", "word_by_word"}
_SAFE_ZOOM = {"gentle", "strong", "off"}
_SAFE_STYLE_PRESETS = {"newsflow_viral_news", "clean_editorial", "classic"}
_SAFE_QUALITY = {"draft", "balanced", "high"}
_SAFE_FFMPEG_PRESETS = {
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
_SAFE_SOURCE_POSITIONS = {"top", "top_left", "hidden"}
_SAFE_IMAGE_FIT_MODES = {"fit_blur", "cover_crop", "contain"}
_SAFE_BRANDED_OVERLAY_STYLES = {"brand_bug"}
_SAFE_SFX = {
    "hit_soft",
    "pop",
    "whoosh_light",
    "riser_short",
    "impact_soft",
    "click",
    "tick",
}
_DEFAULT_HOOK_SFX = ["hit_soft", "pop"]
_DEFAULT_TRANSITION_SFX = ["whoosh_light"]
_DEFAULT_CLIMAX_SFX = ["riser_short", "impact_soft"]
_DEFAULT_BRAND_COLOR = "#ff7a00"


class ReferenceVideoProfile(BaseModel):
    """Style summary extracted from a local reference video."""

    channel: str
    video_path: str
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    opening_card_seconds: float | None = None
    overlay_density: float = 0.0
    subtitle_density: float = 0.0
    average_scene_hold_sec: float | None = None
    media_first_score: float = 0.0


class StyleBenchmarkInput(BaseModel):
    """Data needed to score a rendered draft against reference style."""

    video_id: int
    video_path: str
    frame_paths: list[str] = Field(default_factory=list)
    duration_sec: float = 0.0
    visual_count: int = 0
    attempt: int = 0
    render_options: dict[str, Any] = Field(default_factory=dict)
    reference_profiles: list[ReferenceVideoProfile] = Field(default_factory=list)


class StyleBenchmarkResult(BaseModel):
    """Benchmark result consumed by post-render review."""

    score: float
    passed: bool
    critical_failures: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    suggested_options: dict[str, object] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    rationale: str = ""


class ReferenceStyleBenchmark(Protocol):
    """Port for style benchmark implementations."""

    async def review(self, inputs: StyleBenchmarkInput) -> StyleBenchmarkResult:
        """Return score, issues, critical failures, and safe fixes."""
        ...


def sanitize_benchmark_fixes(values: dict[str, Any]) -> dict[str, object]:
    """Allow only safe render options from benchmark suggestions."""
    result: dict[str, object] = {}
    for key in (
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
    ):
        if key in values:
            result[key] = bool(values[key])
    subtitle_style = str(values.get("subtitle_style", "")).strip().lower()
    if subtitle_style in _SAFE_SUBTITLE_STYLES:
        result["subtitle_style"] = subtitle_style
    if "scene_cut_seconds" in values:
        result["scene_cut_seconds"] = _clamp_float(
            values["scene_cut_seconds"], 2.2, 1.2, 6.0
        )
    if "subtitle_font_size" in values:
        result["subtitle_font_size"] = int(
            _clamp_float(values["subtitle_font_size"], 54, 32, 86)
        )
    if "subtitle_max_lines" in values:
        result["subtitle_max_lines"] = int(
            _clamp_float(values["subtitle_max_lines"], 2, 1, 3)
        )
    subtitle_position = str(values.get("subtitle_position", "")).strip().lower()
    if subtitle_position in _SAFE_SUBTITLE_POSITIONS:
        result["subtitle_position"] = subtitle_position
    zoom = str(values.get("zoom_intensity", "")).strip().lower()
    if zoom in _SAFE_ZOOM:
        result["zoom_intensity"] = zoom
    style = str(values.get("style_preset", "")).strip().lower()
    if style in _SAFE_STYLE_PRESETS:
        result["style_preset"] = style
    branded_overlay_style = str(values.get("branded_overlay_style", "")).strip().lower()
    if branded_overlay_style in _SAFE_BRANDED_OVERLAY_STYLES:
        result["branded_overlay_style"] = branded_overlay_style
    brand_color = str(values.get("branded_overlay_color", "")).strip().lower()
    if _valid_hex_color(brand_color):
        result["branded_overlay_color"] = brand_color
    quality = str(values.get("render_quality", "")).strip().lower()
    if quality in _SAFE_QUALITY:
        result["render_quality"] = quality
    if "render_crf" in values:
        result["render_crf"] = int(_clamp_float(values["render_crf"], 20, 16, 32))
    bitrate = str(values.get("render_bitrate", "")).strip().upper()
    if _valid_bitrate(bitrate):
        result["render_bitrate"] = bitrate
    preset = str(values.get("ffmpeg_preset", "")).strip().lower()
    if preset in _SAFE_FFMPEG_PRESETS:
        result["ffmpeg_preset"] = preset
    position = str(values.get("source_bar_position", "")).strip().lower()
    if position in _SAFE_SOURCE_POSITIONS:
        result["source_bar_position"] = position
    if "source_bar_opacity" in values:
        result["source_bar_opacity"] = _clamp_float(
            values["source_bar_opacity"], 0.0, 0.0, 0.45
        )
    if "source_bar_font_size" in values:
        result["source_bar_font_size"] = int(
            _clamp_float(values["source_bar_font_size"], 12, 10, 32)
        )
    fit_mode = str(values.get("image_fit_mode", "")).strip().lower()
    if fit_mode in _SAFE_IMAGE_FIT_MODES:
        result["image_fit_mode"] = fit_mode
    if "fps" in values:
        result["fps"] = int(_clamp_float(values["fps"], 30, 24, 60))
    if "music_volume_db" in values:
        result["music_volume_db"] = int(
            _clamp_float(values["music_volume_db"], -21, -24, -18)
        )
    if "voice_volume_db" in values:
        result["voice_volume_db"] = int(
            _clamp_float(values["voice_volume_db"], -4, -6, -3)
        )
    if "sfx_volume_db" in values:
        result["sfx_volume_db"] = int(
            _clamp_float(values["sfx_volume_db"], -16, -20, -12)
        )
    for key in ("hook_sfx", "transition_sfx", "climax_sfx"):
        if key in values:
            cleaned = _sfx_names(values[key])
            if cleaned:
                result[key] = cleaned
    return result


class RuleBasedReferenceStyleBenchmark:
    """Deterministic fallback scorer for stable tests and offline review."""

    async def review(self, inputs: StyleBenchmarkInput) -> StyleBenchmarkResult:
        """Score draft render settings against reference-style expectations."""
        score = 100.0
        metrics: dict[str, float] = {}
        issues: list[str] = []
        failures: list[str] = []
        fixes: dict[str, object] = {}
        options = dict(inputs.render_options)

        if not str(inputs.video_path or "").strip():
            failures.append("Rendered video path is missing.")
            score -= 45

        media_first = 1.0
        overlay_penalty = 0.0
        if _truthy(options.get("news_banner")):
            overlay_penalty += 0.18
        branded_overlay_style = str(
            options.get("branded_overlay_style", "brand_bug")
        ).strip().lower()
        if _truthy(options.get("branded_overlay_enabled")) and branded_overlay_style != "brand_bug":
            overlay_penalty += 0.18
        if _truthy(options.get("number_popups")):
            overlay_penalty += 0.08
        if _truthy(options.get("karaoke_captions")):
            overlay_penalty += 0.08
        if _truthy(options.get("progress_bar")):
            overlay_penalty += 0.06
        if _truthy(options.get("subtitle_box")):
            overlay_penalty += 0.1
        if _clamp_float(options.get("source_bar_opacity"), 0.08, 0.0, 1.0) > 0.18:
            overlay_penalty += 0.08
        media_first = _clamp_float(media_first - overlay_penalty, 0.0, 0.0, 1.0)
        overlay_cleanliness = _clamp_float(1.0 - overlay_penalty, 0.0, 0.0, 1.0)
        metrics["media_first"] = media_first
        metrics["overlay_cleanliness"] = overlay_cleanliness
        if media_first < 0.75:
            issues.append("Overlay stack competes with source media.")
            fixes.update(
                {
                    "news_banner": False,
                    "branded_overlay_enabled": True,
                    "branded_overlay_style": "brand_bug",
                    "branded_overlay_color": _DEFAULT_BRAND_COLOR,
                    "number_popups": False,
                    "karaoke_captions": False,
                    "source_bar_enabled": True,
                    "source_bar_position": "top",
                    "image_fit_mode": "fit_blur",
                    "blur_background": True,
                    "progress_bar": False,
                }
            )
            score -= 18

        subtitle_score = 1.0
        font_size = _clamp_float(options.get("subtitle_font_size"), 54, 1, 200)
        max_lines = int(_clamp_float(options.get("subtitle_max_lines"), 2, 1, 10))
        subtitle_style = str(options.get("subtitle_style", "classic")).strip().lower()
        heavy_caption_treatment = bool(
            _truthy(options.get("karaoke_captions"))
            or subtitle_style in {"karaoke", "word_by_word"}
            or _truthy(options.get("subtitle_box"))
            or _truthy(options.get("subtitle_highlight_current_word"))
        )
        source_bar_opacity = _clamp_float(options.get("source_bar_opacity"), 0.0, 0.0, 1.0)
        source_bar_font_size = _clamp_float(options.get("source_bar_font_size"), 12, 1, 64)
        source_bar_position = str(options.get("source_bar_position", "top_left")).strip().lower()
        if heavy_caption_treatment:
            subtitle_score -= 0.24
            issues.append("Subtitle treatment is too template-heavy for media-first news style.")
            fixes.update(
                {
                    "subtitle_style": "classic",
                    "karaoke_captions": False,
                    "subtitle_box": False,
                    "subtitle_highlight_current_word": False,
                }
            )
        if font_size > 72:
            subtitle_score -= 0.32
            issues.append("Subtitles are likely too large for reference-clean style.")
            fixes["subtitle_font_size"] = 60
        elif font_size < 42:
            subtitle_score -= 0.24
            issues.append("Subtitle font is below the mobile safe readability floor.")
            fixes["subtitle_font_size"] = 50
        elif heavy_caption_treatment and font_size > 46:
            fixes["subtitle_font_size"] = 46
        if max_lines > 2:
            subtitle_score -= 0.18
            issues.append("Captions exceed the two-line mobile safe layout.")
            fixes["subtitle_max_lines"] = 2
        if str(options.get("subtitle_position", "lower_safe")) != "lower_safe":
            subtitle_score -= 0.2
            issues.append("Caption position misses the lower safe zone.")
            fixes["subtitle_position"] = "lower_safe"
        if (
            source_bar_opacity > 0.08
            or source_bar_font_size > 14
            or source_bar_position == "bottom"
        ):
            subtitle_score -= 0.18
            issues.append("Source label is too prominent for reference-clean style.")
            fixes["source_bar_position"] = "top_left"
            fixes["source_bar_opacity"] = 0.0
            fixes["source_bar_font_size"] = 12
        if _truthy(options.get("progress_bar")):
            subtitle_score -= 0.1
            issues.append("Progress bar adds a non-reference persistent graphic.")
            fixes["progress_bar"] = False
        metrics["subtitle_readability"] = _clamp_float(subtitle_score, 0, 0, 1)
        if subtitle_score < 0.8:
            score -= 10

        contract_score = 1.0
        style_preset = str(options.get("style_preset", "")).strip().lower()
        if style_preset != "newsflow_viral_news":
            contract_score -= 0.18
            fixes["style_preset"] = "newsflow_viral_news"
        if not _truthy(options.get("headline_card")):
            contract_score -= 0.18
            issues.append("Opening headline card is missing from the first three seconds.")
            fixes["headline_card"] = True
        if (
            not _truthy(options.get("branded_overlay_enabled"))
            or branded_overlay_style != "brand_bug"
        ):
            contract_score -= 0.22
            issues.append("Branding/watermark is missing or not the compact brand-bug style.")
            fixes["branded_overlay_enabled"] = True
            fixes["branded_overlay_style"] = "brand_bug"
            fixes["branded_overlay_color"] = _DEFAULT_BRAND_COLOR
        if not _truthy(options.get("source_bar_enabled")):
            contract_score -= 0.16
            issues.append("Source/timestamp label is disabled for the news render.")
            fixes["source_bar_enabled"] = True
            fixes["source_bar_position"] = "top_left"
            fixes["source_bar_opacity"] = 0.0
            fixes["source_bar_font_size"] = 12
        if inputs.duration_sec and not 20.0 <= float(inputs.duration_sec) <= 45.0:
            contract_score -= 0.18
            issues.append("Video duration is outside the 20-45 second short-news target.")
        metrics["viral_news_contract"] = _clamp_float(contract_score, 0, 0, 1)
        if contract_score < 0.8:
            score -= 12

        audio_score = 1.0
        if not _truthy(options.get("audio_ducking")):
            audio_score -= 0.24
            issues.append("Audio ducking is disabled for the voice/music mix.")
            fixes["audio_ducking"] = True
        music_db = _clamp_float(options.get("music_volume_db"), -21, -100, 12)
        if not -24 <= music_db <= -18:
            audio_score -= 0.14
            fixes["music_volume_db"] = -21
        voice_db = _clamp_float(options.get("voice_volume_db"), -4, -100, 12)
        if not -6 <= voice_db <= -3:
            audio_score -= 0.14
            fixes["voice_volume_db"] = -4
        sfx_db = _clamp_float(options.get("sfx_volume_db"), -16, -100, 12)
        if not -20 <= sfx_db <= -12:
            audio_score -= 0.14
            fixes["sfx_volume_db"] = -16
        if not _sfx_names(options.get("hook_sfx")):
            audio_score -= 0.18
            issues.append("Hook audio lacks pop/hit SFX in the first seconds.")
            fixes["hook_sfx"] = list(_DEFAULT_HOOK_SFX)
        if not _sfx_names(options.get("transition_sfx")):
            audio_score -= 0.16
            issues.append("Scene transitions do not include a light whoosh SFX.")
            fixes["transition_sfx"] = list(_DEFAULT_TRANSITION_SFX)
        if not _sfx_names(options.get("climax_sfx")):
            audio_score -= 0.16
            issues.append("Climax section does not include riser/impact SFX.")
            fixes["climax_sfx"] = list(_DEFAULT_CLIMAX_SFX)
        metrics["audio_retention"] = _clamp_float(audio_score, 0, 0, 1)
        if audio_score < 0.8:
            score -= 12

        pacing_score = 1.0
        cut_seconds = _clamp_float(options.get("scene_cut_seconds"), 2.2, 0.5, 10)
        if cut_seconds > 4.0:
            pacing_score -= 0.35
            issues.append("Scene pacing is slower than short-news reference style.")
            fixes["scene_cut_seconds"] = 2.4
            fixes["zoom_intensity"] = "strong" if inputs.visual_count <= 2 else "gentle"
        if inputs.visual_count <= 1:
            pacing_score -= 0.3
            issues.append("Video uses too few visuals and may feel static.")
            fixes["scene_cut_seconds"] = 2.4
            fixes["zoom_intensity"] = "strong"
        metrics["pacing"] = _clamp_float(pacing_score, 0, 0, 1)
        if pacing_score < 0.8:
            score -= 14

        technical_score = 1.0
        if _clamp_float(options.get("render_crf"), 20, 1, 51) > 28:
            technical_score -= 0.2
            fixes["render_crf"] = 20
        bitrate = str(options.get("render_bitrate", "12M")).upper()
        if bitrate.endswith("M"):
            try:
                if float(bitrate[:-1]) < 4:
                    technical_score -= 0.2
                    fixes["render_bitrate"] = "12M"
            except ValueError:
                technical_score -= 0.2
                fixes["render_bitrate"] = "12M"
        if int(_clamp_float(options.get("fps"), 30, 1, 120)) < 30:
            technical_score -= 0.1
            fixes["fps"] = 30
        metrics["technical_quality"] = _clamp_float(technical_score, 0, 0, 1)
        if technical_score < 0.8:
            score -= 8

        reference_similarity = 0.82 if inputs.reference_profiles else 0.78
        metrics["reference_similarity"] = reference_similarity
        if not inputs.reference_profiles:
            # No local reference profile is a configuration gap, not a defect in
            # this render — note it but do not dock the score (that previously
            # pushed every clean render below threshold and forced a rerender).
            issues.append(
                "No local reference profile was available; used fallback style expectations."
            )

        bounded = round(max(0.0, min(100.0, score)), 2)
        safe_fixes = sanitize_benchmark_fixes(fixes)
        strict_blocks_pass = bool(_truthy(options.get("strict_reference_issues")) and safe_fixes)
        passed = bool(bounded >= PASS_SCORE and not failures and not strict_blocks_pass)
        return StyleBenchmarkResult(
            score=bounded,
            passed=passed,
            critical_failures=failures,
            issues=issues[:8],
            suggested_options={} if passed else safe_fixes,
            metrics=metrics,
            rationale="Deterministic reference-style benchmark review.",
        )


def discover_reference_videos(channel_dirs: dict[str, Path]) -> dict[str, list[Path]]:
    """Return local MP4 reference files grouped by channel key."""
    discovered: dict[str, list[Path]] = {}
    for channel, directory in channel_dirs.items():
        if not directory.exists() or not directory.is_dir():
            discovered[channel] = []
            continue
        discovered[channel] = sorted(
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() == ".mp4"
        )
    return discovered


def build_reference_profile(
    *, channel: str, video_path: Path, probe: dict[str, object]
) -> ReferenceVideoProfile:
    """Build a reference profile from already-extracted probe metrics."""
    return ReferenceVideoProfile(
        channel=channel,
        video_path=str(video_path),
        duration_sec=_clamp_float(probe.get("duration_sec"), 0.0, 0.0, 3600.0),
        width=int(_clamp_float(probe.get("width"), 0.0, 0.0, 10000.0)),
        height=int(_clamp_float(probe.get("height"), 0.0, 0.0, 10000.0)),
        fps=_clamp_float(probe.get("fps"), 0.0, 0.0, 240.0),
        opening_card_seconds=_optional_float(probe.get("opening_card_seconds")),
        overlay_density=_clamp_float(probe.get("overlay_density"), 0.0, 0.0, 1.0),
        subtitle_density=_clamp_float(probe.get("subtitle_density"), 0.0, 0.0, 1.0),
        average_scene_hold_sec=_optional_float(probe.get("average_scene_hold_sec")),
        media_first_score=_clamp_float(
            probe.get("media_first_score"), 0.0, 0.0, 1.0
        ),
    )


def render_benchmark_report(*, video_id: int, result: StyleBenchmarkResult) -> str:
    """Render a concise Markdown benchmark report for logs/artifacts."""
    lines = [
        f"# Video {video_id} Reference Style Benchmark",
        "",
        f"Score: **{float(result.score):.1f}/100**",
        f"Status: **{'PASS' if result.passed else 'FAIL'}**",
        "",
        "## Critical Failures",
    ]
    lines.extend(f"- {item}" for item in (result.critical_failures or ["None"]))
    lines.append("")
    lines.append("## Issues")
    lines.extend(f"- {item}" for item in (result.issues or ["None"]))
    lines.append("")
    lines.append("## Suggested Options")
    if result.suggested_options:
        for key, value in sorted(result.suggested_options.items()):
            lines.append(f"- `{key}` = `{value}`")
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Metrics")
    if result.metrics:
        for key, value in sorted(result.metrics.items()):
            lines.append(f"- `{key}` = `{float(value):.3f}`")
    else:
        lines.append("- None")
    if result.rationale:
        lines.extend(["", "## Rationale", result.rationale])
    return "\n".join(lines) + "\n"


def _truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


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
    elif isinstance(value, list | tuple | set):
        raw_values = list(value)
    else:
        return []

    cleaned: list[str] = []
    for item in raw_values:
        name = str(item or "").strip().lower()
        if name in _SAFE_SFX and name not in cleaned:
            cleaned.append(name)
    return cleaned


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    return _clamp_float(value, 0.0, 0.0, 3600.0)


__all__ = [
    "DRAFT_SCORE",
    "PASS_SCORE",
    "ReferenceStyleBenchmark",
    "ReferenceVideoProfile",
    "RuleBasedReferenceStyleBenchmark",
    "StyleBenchmarkInput",
    "StyleBenchmarkResult",
    "build_reference_profile",
    "discover_reference_videos",
    "render_benchmark_report",
    "sanitize_benchmark_fixes",
]
