"""Pure mapping from persisted ``studio.*`` settings → render options dict.

Both Video Studio's ``VideoStudioPage.overlay_options`` and Auto Publish's
``studio_settings_reader`` need to translate the same ``studio.<section>.<control>``
keys into the same render-time dictionary. This module owns that logic ONCE
so both call sites stay in lockstep — Auto Publish never drifts behind Studio
when a new knob is added.

The function is Qt-free: it takes a plain ``dict[str, object]`` (live panel
values from Studio, or rows loaded from the SQLite ``settings`` table for
Auto Publish) and returns the same dict shape ``overlay_options()`` used to
build by hand.

Normalisers and clamp helpers are also exported so the few sites that need to
sanitise individual values (e.g. style-preset reset shortcuts) can reuse them.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from app_newsflow_legacy.services.render_service import (
    BODY_SUBTITLE_FONT_SIZE,
    BODY_SUBTITLE_MAX_LINES,
    BODY_SUBTITLE_STROKE_WIDTH,
    DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
    RenderStylePreset,
    SAMPLE_NEWS_BRAND_COLOR,
    SAMPLE_NEWS_BRAND_LABEL,
)

__all__ = [
    "build_render_options",
    "normalize_ai_edit_mode",
    "normalize_banner_style",
    "normalize_branded_overlay_style",
    "normalize_choice_key",
    "normalize_fit_mode",
    "normalize_image_motion_style",
    "normalize_key",
    "normalize_quality",
    "normalize_source_position",
    "normalize_style_preset",
    "normalize_subtitle_position",
    "normalize_subtitle_style",
    "normalize_voice_emotion_profile",
    "normalize_zoom_intensity",
    "bool_setting",
    "color_value",
    "float_value",
    "int_value",
]


# ---------------------------------------------------------------------------
# Normalisers and clamp helpers (lifted verbatim from VideoStudioPage so this
# module is the single source of truth).
# ---------------------------------------------------------------------------


def normalize_choice_key(value: object) -> str:
    """Fold display labels into a stable ASCII key for option matching."""
    text = str(value or "").strip().lower().replace("đ", "d")
    folded = unicodedata.normalize("NFD", text)
    ascii_text = "".join(char for char in folded if unicodedata.category(char) != "Mn")
    return re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")


def normalize_key(value: object) -> str:
    """Normalize a display label into a lower snake-ish key."""
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def normalize_subtitle_style(value: object) -> str:
    n = normalize_choice_key(value or "classic")
    if n in {"word_by_word", "wordbyword", "tung_tu", "tungtu"}:
        return "word_by_word"
    if n == "karaoke":
        return "karaoke"
    return "classic"


def normalize_subtitle_position(value: object) -> str:
    n = normalize_key(value)
    if n in {"top", "center"}:
        return n
    return "lower_safe"


def normalize_banner_style(value: object) -> str:
    n = normalize_key(value)
    if n in {"full_width", "none"}:
        return n
    return "compact"


def normalize_source_position(value: object) -> str:
    n = normalize_key(value)
    if n in {"top", "top_left", "hidden"}:
        return n
    return "bottom"


def normalize_branded_overlay_style(value: object) -> str:
    n = normalize_key(value)
    if n in {"brand_bug", "bug", "logo_bug"}:
        return "brand_bug"
    if n in {"compact_brand_strip", "compact"}:
        return "compact_brand_strip"
    return "news_graphic_package"


def normalize_fit_mode(value: object) -> str:
    n = normalize_key(value)
    if n in {"cover", "cover_crop", "crop"}:
        return "cover_crop"
    return "fit_blur"


def normalize_zoom_intensity(value: object) -> str:
    n = normalize_key(value)
    if n in {"strong", "off"}:
        return n
    return "gentle"


def normalize_image_motion_style(value: object) -> str:
    n = normalize_key(value)
    if n in {"none", "off", "static", "no_motion"}:
        return "none"
    if n in {"zoom", "zoom_only", "ken_burns", "kenburns"}:
        return "zoom"
    if n in {"slide", "pan", "slide_alternate", "alternate"}:
        return "slide"
    if n in {"slide_left", "pan_left", "left"}:
        return "slide_left"
    if n in {"slide_right", "pan_right", "right"}:
        return "slide_right"
    if n in {"slide_up", "pan_up", "up"}:
        return "slide_up"
    if n in {"slide_down", "pan_down", "down"}:
        return "slide_down"
    return "zoom_slide"


def normalize_quality(value: object) -> str:
    n = normalize_key(value)
    if n in {"draft", "balanced"}:
        return n
    return "high"


def normalize_ai_edit_mode(value: object) -> str:
    n = normalize_key(value)
    if n in {"safe", "balanced", "aggressive"}:
        return n
    return "balanced"


def normalize_voice_emotion_profile(value: object) -> str:
    n = normalize_key(value)
    if n in {"urgent", "warm", "serious", "dramatic", "calm_explainer"}:
        return n
    return "auto"


def normalize_style_preset(value: object) -> str:
    n = normalize_key(value)
    if n in {"sample_news_style", "sample_style", "sample", "local_sample"}:
        return RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value
    if n in {"clean_editorial", "clean"}:
        return RenderStylePreset.CLEAN_EDITORIAL.value
    if n in {"classic", "legacy"}:
        return RenderStylePreset.CLASSIC.value
    return RenderStylePreset.NEWSFLOW_VIRAL_NEWS.value


_TRUE_STRINGS = {"1", "true", "yes", "on"}


def bool_setting(value: object, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_STRINGS
    return default


def int_value(value: object, default: int, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def float_value(value: object, default: float, *, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def color_value(value: object, default: str) -> str:
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            int(text[1:], 16)
        except ValueError:
            return default
        return text.lower()
    return default


# ---------------------------------------------------------------------------
# The mapping function — single source of truth for `studio.* -> options`.
# ---------------------------------------------------------------------------


def build_render_options(values: dict[str, Any]) -> dict[str, object]:
    """Translate ``studio.*`` settings into the render-options dict.

    Mirrors what :py:meth:`VideoStudioPage.overlay_options` used to compute
    inline. Pass either a live ``SettingsPanel.values()`` dict (Studio) or a
    persisted ``settings`` row mapping (Auto Publish) — the keys are the same.
    """
    def _value(key: str, default: object) -> object:
        v = values.get(key)
        return default if v is None else v

    def _flag(key: str, default: bool = True, *, fallback_key: str | None = None) -> bool:
        v = values.get(key)
        if v is None and fallback_key is not None:
            v = values.get(fallback_key)
        return bool_setting(v, default=default)

    style_preset = normalize_style_preset(
        _value("studio.video.style_preset", "NewsFlow Viral News")
    )
    subtitles_enabled = _flag("studio.subtitle.enabled", True)
    subtitle_style = normalize_subtitle_style(values.get("studio.subtitle.style", "Classic"))
    karaoke_enabled = subtitles_enabled and subtitle_style in {"karaoke", "word_by_word"}
    highlight_words = _flag("studio.subtitle.highlight_current_word", False) or (
        subtitles_enabled and subtitle_style == "karaoke"
    )
    banner_style = normalize_banner_style(_value("studio.overlay.banner_style", "Compact"))
    news_banner = (
        _flag(
            "studio.overlay.banner_enabled",
            False,
            fallback_key="studio.visuals.news_banner",
        )
        and banner_style != "none"
    )
    image_fit_mode = normalize_fit_mode(
        _value("studio.motion.image_fit_mode", "Fit with blur background")
    )
    blur_background = image_fit_mode == "fit_blur" and _flag(
        "studio.video.blur_background", True
    )
    render_quality = normalize_quality(_value("studio.render.quality_preset", "Balanced"))
    default_crf = {"draft": 28, "balanced": 26, "high": 20}[render_quality]
    # User-facing settings should always produce visible still-image motion.
    # Older saved configs may contain Image Motion=False, Motion=None, or Zoom=Off;
    # those values made Auto Publish/Studio render static image scenes.
    image_motion_enabled = True
    image_motion_style = "zoom_slide"
    zoom_intensity = normalize_zoom_intensity(
        _value("studio.motion.zoom_intensity", "Gentle")
    )
    if zoom_intensity == "off":
        zoom_intensity = "gentle"

    return {
        "style_preset": style_preset,
        "subtitles_enabled": subtitles_enabled,
        "subtitle_style": subtitle_style,
        "karaoke_captions": karaoke_enabled,
        "subtitle_highlight_current_word": highlight_words,
        "subtitle_position": normalize_subtitle_position(
            _value("studio.subtitle.position", "Lower safe")
        ),
        "subtitle_font_size": int_value(
            _value("studio.subtitle.font_size", BODY_SUBTITLE_FONT_SIZE),
            BODY_SUBTITLE_FONT_SIZE,
            minimum=8,
            maximum=200,
        ),
        "subtitle_max_lines": int_value(
            _value("studio.subtitle.max_lines", BODY_SUBTITLE_MAX_LINES),
            BODY_SUBTITLE_MAX_LINES,
            minimum=1,
            maximum=4,
        ),
        "subtitle_box": _flag("studio.subtitle.box", False),
        "subtitle_stroke": _flag("studio.subtitle.stroke", True),
        "subtitle_stroke_width": int_value(
            _value("studio.subtitle.stroke_width", BODY_SUBTITLE_STROKE_WIDTH),
            BODY_SUBTITLE_STROKE_WIDTH,
            minimum=0,
            maximum=12,
        ),
        "subtitle_shadow": _flag("studio.subtitle.shadow", True),
        "subtitle_sync_lead_seconds": float_value(
            _value("studio.subtitle.sync_lead_seconds", DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS),
            DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
            minimum=0.0,
            maximum=0.5,
        ),
        "subtitle_highlight_color": color_value(
            _value("studio.subtitle.highlight_color", "#ffd60a"), "#ffd60a"
        ),
        "news_banner": news_banner,
        "banner_style": banner_style,
        "banner_color": color_value(
            _value("studio.overlay.banner_color", "#ff7a00"), "#ff7a00"
        ),
        "banner_max_chars": int_value(
            _value("studio.overlay.banner_max_chars", 54), 54, minimum=20, maximum=140
        ),
        "banner_font_size": int_value(
            _value("studio.overlay.banner_font_size", 30), 30, minimum=12, maximum=96
        ),
        "source_bar_enabled": _flag("studio.overlay.source_bar_enabled", True),
        "source_bar_position": normalize_source_position(
            _value("studio.overlay.source_bar_position", "Top left")
        ),
        "source_bar_opacity": float_value(
            _value("studio.overlay.source_bar_opacity", 0.0), 0.0, minimum=0.0, maximum=1.0
        ),
        "source_bar_font_size": int_value(
            _value("studio.overlay.source_bar_font_size", 12), 12, minimum=10, maximum=64
        ),
        "progress_bar": _flag(
            "studio.overlay.progress_bar",
            False,
            fallback_key="studio.visuals.progress_bar",
        ),
        "number_popups": _flag(
            "studio.overlay.number_popups",
            False,
            fallback_key="studio.visuals.number_popups",
        ),
        "branded_overlay_enabled": _flag("studio.overlay.branded_overlay_enabled", True),
        "branded_overlay_style": normalize_branded_overlay_style(
            _value("studio.overlay.branded_overlay_style", "Brand Bug")
        ),
        "branded_overlay_label": str(
            _value("studio.overlay.branded_overlay_label", SAMPLE_NEWS_BRAND_LABEL)
        ).strip()
        or SAMPLE_NEWS_BRAND_LABEL,
        "branded_overlay_color": color_value(
            _value("studio.overlay.branded_overlay_color", SAMPLE_NEWS_BRAND_COLOR),
            SAMPLE_NEWS_BRAND_COLOR,
        ),
        "branded_overlay_date_badge": _flag("studio.overlay.branded_overlay_date_badge", False),
        "branded_overlay_map_background": _flag(
            "studio.overlay.branded_overlay_map_background", False
        ),
        "image_fit_mode": image_fit_mode,
        "blur_background": blur_background,
        "image_motion_enabled": image_motion_enabled,
        "image_motion_style": image_motion_style,
        "zoom_intensity": zoom_intensity,
        "scene_cut_seconds": float_value(
            _value("studio.motion.scene_cut_seconds", 6.0), 6.0, minimum=6.0, maximum=12.0
        ),
        "render_quality": render_quality,
        "render_crf": int_value(
            _value("studio.render.crf", default_crf), default_crf, minimum=16, maximum=32
        ),
        "render_bitrate": str(_value("studio.render.bitrate", "4M")),
        "ffmpeg_preset": str(_value("studio.render.ffmpeg_preset", "ultrafast")),
        "fps": int_value(_value("studio.video.fps", 30), 30, minimum=1, maximum=60),
        "audio_ducking": True,
        "music_volume_db": -24,
        "voice_volume_db": -3,
        "sfx_volume_db": -40,
        "hook_sfx": [],
        "transition_sfx": [],
        "climax_sfx": [],
        "voice_emotion_ai": _flag("studio.script.voice_emotion_ai", True),
        "voice_emotion_profile": normalize_voice_emotion_profile(
            _value("studio.script.voice_emotion_profile", "auto")
        ),
        "ai_features_enabled": _flag("studio.edit.ai_features_enabled", True),
        "ai_auto_edit_enabled": _flag("studio.edit.ai_auto_edit_enabled", True),
        "ai_auto_edit_mode": normalize_ai_edit_mode(
            _value("studio.edit.ai_auto_edit_mode", "balanced")
        ),
        "ai_auto_edit_timeout_sec": int_value(
            _value("studio.edit.ai_auto_edit_timeout_sec", 45), 45, minimum=5, maximum=180
        ),
        "ai_review_after_render": _flag("studio.edit.ai_review_after_render", False),
        "ai_review_frame_count": int_value(
            _value("studio.edit.ai_review_frame_count", 8), 8, minimum=1, maximum=12
        ),
        "ai_quality_threshold": int_value(
            _value("studio.edit.ai_quality_threshold", 78), 78, minimum=50, maximum=100
        ),
        "ai_rerender_attempts": int_value(
            _value("studio.edit.ai_rerender_attempts", 0), 0, minimum=0, maximum=3
        ),
    }


