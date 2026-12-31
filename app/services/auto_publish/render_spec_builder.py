"""Build a :class:`RenderSpec` from Auto Publish job inputs + saved settings.

The Auto Publish pipeline used to call its own ``VideoRenderer`` (subprocess
FFmpeg with hardcoded codec/preset/resolution). To bring it onto the same
render path Video Studio uses, jobs now build a ``RenderSpec`` and hand it to
the shared ``RenderService``. This module does that mapping.

Inputs come from two places:

* The ``video`` payload persisted by ``AutoPublishSettingsDialog`` â€” the user's
  per-Auto-Publish overrides (resolution, codec, subtitle style, intro/outro,
  watermark, audio mix, template).
* When ``inherit_from_studio`` is set on the payload, the same module reads
  Video Studio's settings (``studio.*`` keys) instead, so Auto Publish runs
  with whatever the user already tuned in Studio.

Knobs that don't map onto :class:`RenderSpec` (intro/outro paths, container
mov/mkv, image_per_segment) are surfaced through ``warnings`` so the caller
can log them; the spec itself is built from what RenderSpec actually honors.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app_newsflow_legacy.services.render_service import (
    DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS,
    RESOLUTION_DRAFT,
    RESOLUTION_FINAL,
    RenderSpec,
    RenderStylePreset,
    SubtitleCue,
    RenderTemplate,
    apply_render_style_preset,
)
from app_newsflow_legacy.services.studio_render_options import (
    bool_setting,
    normalize_image_motion_style,
    normalize_zoom_intensity,
)

from app.services.auto_publish.studio_settings_reader import (
    load_studio_settings,
    studio_render_extras,
    studio_render_options,
)
from app.services.auto_publish.narration_sanitizer import (
    sanitize_narration_text,
    sanitize_subtitle_cue_text,
)

logger = logging.getLogger(__name__)

_TEMPLATE_BY_VALUE = {t.value: t for t in RenderTemplate}


def _coerce_template(value: Any) -> RenderTemplate:
    text = str(value or "").strip().lower()
    return _TEMPLATE_BY_VALUE.get(text, RenderTemplate.MODERN_NEWS)


def _resolution_label(width: int, height: int) -> str:
    """Pick the closest preset resolution label RenderService accepts."""
    if width and height:
        if (width, height) == (1080, 1920) or (width, height) == (1920, 1080):
            return RESOLUTION_FINAL
        if (width, height) == (720, 1280) or (width, height) == (1280, 720):
            return RESOLUTION_DRAFT
        # Anything else: pick FINAL for >=1080p, DRAFT below.
        return RESOLUTION_FINAL if max(width, height) >= 1080 else RESOLUTION_DRAFT
    return RESOLUTION_FINAL


def _normalise_subtitle_position(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"top", "center", "lower_safe"}:
        return text
    if text == "middle":
        return "center"
    if text == "bottom":
        return "lower_safe"
    return "lower_safe"


def _bitrate_label(kbps: Any) -> str:
    try:
        value = int(kbps or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "4M"
    if value >= 1000:
        return f"{value // 1000}M"
    return f"{value}k"


def _studio_options_to_cfg(options: dict[str, Any], extras: dict[str, Any]) -> dict[str, Any]:
    """Translate the shared ``build_render_options`` dict into the flat shape
    the rest of :func:`build_render_spec` reads (legacy AP key naming).

    Studio's options dict uses the same key names as ``RenderSpec`` fields
    (``subtitle_font_size``, ``render_crf``, ...) while the AP builder still
    reads legacy keys (``subtitle_size``, ``crf``, ...). This adapter keeps
    the builder unchanged: a new Studio knob added in
    ``build_render_options`` flows through without further edits here, as
    long as it appears under one of the names the builder already reads.
    """
    cfg: dict[str, Any] = {}

    # Geometry / template / voice come from extras (Studio's own combos).
    if "width" in extras:
        cfg["width"] = extras["width"]
    if "height" in extras:
        cfg["height"] = extras["height"]
    if "template" in extras:
        cfg["template"] = extras["template"]
    if "voice" in extras:
        cfg["voice"] = extras["voice"]

    # Direct passthroughs â€” same key name on both sides.
    for key in (
        "style_preset",
        "subtitle_style",
        "subtitle_position",
        "subtitle_max_lines",
        "subtitle_box",
        "subtitle_stroke",
        "subtitle_shadow",
        "subtitle_sync_lead_seconds",
        "subtitle_highlight_color",
        "subtitle_highlight_current_word",
        "karaoke_captions",
        "news_banner",
        "banner_style",
        "banner_color",
        "banner_max_chars",
        "banner_font_size",
        "source_bar_enabled",
        "source_bar_position",
        "source_bar_opacity",
        "source_bar_font_size",
        "progress_bar",
        "number_popups",
        "branded_overlay_enabled",
        "branded_overlay_style",
        "branded_overlay_label",
        "branded_overlay_color",
        "branded_overlay_date_badge",
        "branded_overlay_map_background",
        "image_fit_mode",
        "blur_background",
        "image_motion_enabled",
        "image_motion_style",
        "zoom_intensity",
        "scene_cut_seconds",
        "render_quality",
        "fps",
    ):
        if key in options:
            cfg[key] = options[key]

    # Renamed keys: Studio uses RenderSpec naming, AP builder uses legacy.
    if "subtitles_enabled" in options:
        cfg["subtitle_enabled"] = options["subtitles_enabled"]
    if "subtitle_font_size" in options:
        cfg["subtitle_size"] = options["subtitle_font_size"]
    if "subtitle_stroke_width" in options:
        cfg["subtitle_outline"] = options["subtitle_stroke_width"]
    if "render_crf" in options:
        cfg["crf"] = options["render_crf"]
    if "render_bitrate" in options:
        cfg["render_bitrate_label"] = options["render_bitrate"]
    if "ffmpeg_preset" in options:
        cfg["preset"] = options["ffmpeg_preset"]
    if "scene_cut_seconds" in options:
        cfg["image_per_segment"] = options["scene_cut_seconds"]

    # Audio mix.
    if "audio_ducking" in options:
        cfg["duck_music"] = options["audio_ducking"]

    return cfg


def resolve_video_cfg(auto_publish_video: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Pick the dict to drive the render from.

    Returns ``(cfg, inherited)``: ``inherited`` is True when the values come
    from Video Studio (inherit mode on, Studio settings present). Studio
    values flow through the shared ``build_render_options`` mapping so any
    new knob Studio adds is honored automatically.
    """
    if bool(auto_publish_video.get("inherit_from_studio")):
        studio = load_studio_settings()
        if studio:
            options = studio_render_options(studio)
            extras = studio_render_extras(studio)
            cfg = _studio_options_to_cfg(options, extras)
            # AP-only fields (intro/outro, container, watermark file path,
            # bgm file path, etc.) still come from the AP payload â€” Studio
            # never asks for them.
            for key in (
                "container",
                "intro_path",
                "outro_path",
                "intro_duration",
                "outro_duration",
                "watermark_path",
                "bgm_path",
                "bgm_volume",
                "bgm_fade",
            ):
                if key in auto_publish_video and key not in cfg:
                    cfg[key] = auto_publish_video[key]
            return cfg, True
        logger.info(
            "Auto Publish: inherit_from_studio=True but no Studio settings found, falling back to AP payload"
        )
    return dict(auto_publish_video), False


def _coerce_subtitle_cues(values: list[Any] | None) -> list[SubtitleCue]:
    cues: list[SubtitleCue] = []
    for index, value in enumerate(values or [], start=1):
        if isinstance(value, SubtitleCue):
            cues.append(value)
            continue
        if not isinstance(value, dict):
            continue
        try:
            start = float(value.get("start"))
            end = float(value.get("end"))
        except (TypeError, ValueError):
            continue
        text = sanitize_subtitle_cue_text(value.get("text") or value.get("caption") or "")
        if not text:
            continue
        cues.append(SubtitleCue(index=int(value.get("index") or index), start=start, end=end, text=text))
    return cues

def _optional_seconds(value: Any, *, minimum: float = 0.0, maximum: float = 30.0) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0.0:
        return None
    return max(minimum, min(maximum, seconds))

def build_render_spec(
    *,
    video_id: int,
    images: list[Path],
    script: dict[str, Any],
    voice_path: Path | None,
    voice_duration: float,
    auto_publish_video: dict[str, Any],
    output_dir: Path,
    source_name: str = "",
    subtitle_cues: list[Any] | None = None,
) -> tuple[RenderSpec, str, list[str]]:
    """Map Auto Publish inputs to a :class:`RenderSpec`.

    Returns ``(spec, resolution_label, warnings)``. ``warnings`` lists knobs
    we couldn't map so the caller can log/show them.
    """
    cfg, inherited = resolve_video_cfg(auto_publish_video)
    account_profile = auto_publish_video.get("_account_video_profile")
    if isinstance(account_profile, dict):
        from app_newsflow_legacy.services.account_video_profile import merge_profile_into_overlay

        cfg = merge_profile_into_overlay(cfg, account_profile)
    warnings: list[str] = []

    # ---- Resolution ----
    width = int(cfg.get("width") or 720)
    height = int(cfg.get("height") or 1280)
    resolution = _resolution_label(width, height)
    if (width, height) not in {(1080, 1920), (1920, 1080), (720, 1280), (1280, 720)}:
        warnings.append(
            f"Resolution {width}x{height} khÃ´ng khá»›p preset RenderService â€” Ä‘Ã£ dÃ¹ng {resolution}."
        )

    # ---- Container ----
    container = str(cfg.get("container") or "mp4").lstrip(".").lower()
    if container != "mp4":
        warnings.append(
            f"Container '{container}' khÃ´ng há»— trá»£ á»Ÿ RenderService â€” Ä‘Ã£ Ã©p vá» mp4."
        )

    # ---- Optional intro/outro ----
    intro_path = cfg.get("intro_path") or None
    outro_path = cfg.get("outro_path") or None

    # ---- Visual paths ----
    visuals = [str(p) for p in images]

    # ---- Narration ----
    raw_narration_text = str(
        script.get("script") or script.get("hook") or script.get("title") or ""
    ).strip()
    narration_text = sanitize_narration_text(
        raw_narration_text,
        fallback=str(script.get("title") or script.get("hook") or "").strip(),
    )
    spoken_headline = sanitize_narration_text(
        script.get("spoken_headline") or script.get("hook") or script.get("title") or "",
        fallback=str(script.get("title") or "").strip(),
    )
    hook_transition_seconds = _optional_seconds(
        script.get("hook_transition_seconds") or script.get("body_start_seconds"),
        minimum=1.8,
        maximum=max(1.8, float(voice_duration or 0.0) - 0.5),
    )
    voice_path_str = str(voice_path) if voice_path else ""

    # ---- scene_cut_seconds: prefer fast-cut override (down to 1.8s) ----
    try:
        scene_cut = float(cfg.get("scene_cut_seconds") or cfg.get("image_per_segment") or 3.0)
    except (TypeError, ValueError):
        scene_cut = 3.0
    scene_cut = max(1.8, min(15.0, scene_cut))

    # ---- Subtitle knobs ----
    subtitles_enabled = bool(cfg.get("subtitle_enabled", True))
    subtitle_style = str(cfg.get("subtitle_style") or "classic").strip().lower()
    subtitle_position = _normalise_subtitle_position(cfg.get("subtitle_position"))
    try:
        subtitle_font_size = int(cfg.get("subtitle_size") or 40)
    except (TypeError, ValueError):
        subtitle_font_size = 40
    try:
        subtitle_outline = int(cfg.get("subtitle_outline") or 2)
    except (TypeError, ValueError):
        subtitle_outline = 2
    try:
        subtitle_max_lines = int(cfg.get("subtitle_max_lines") or 2)
    except (TypeError, ValueError):
        subtitle_max_lines = 2
    karaoke = bool(cfg.get("karaoke_captions", False))

    # ---- Audio mix ----
    background_music = cfg.get("bgm_path") or None
    if cfg.get("background_music") is False:
        background_music = None

    # ---- Encode ----
    preset = str(cfg.get("preset") or "ultrafast").strip().lower()
    try:
        crf = int(cfg.get("crf") or 26)
    except (TypeError, ValueError):
        crf = 26
    raw_bitrate_label = cfg.get("render_bitrate_label")
    bitrate_label = (
        str(raw_bitrate_label) if raw_bitrate_label else _bitrate_label(cfg.get("bitrate_kbps"))
    )
    try:
        fps = int(cfg.get("fps") or 30)
    except (TypeError, ValueError):
        fps = 30
    try:
        subtitle_sync_lead_seconds = float(
            cfg.get("subtitle_sync_lead_seconds", DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS)
        )
    except (TypeError, ValueError):
        subtitle_sync_lead_seconds = DEFAULT_SUBTITLE_SYNC_LEAD_SECONDS
    subtitle_sync_lead_seconds = max(0.0, min(0.5, subtitle_sync_lead_seconds))
    render_quality = str(cfg.get("render_quality") or "balanced").strip().lower()

    # ---- Template ----
    template_value = (
        cfg.get("template")
        or cfg.get("template_label")
        or auto_publish_video.get("template")
    )
    template = _coerce_template(template_value)

    # ---- Watermark ----
    watermark_path = cfg.get("watermark_path") or None
    if cfg.get("watermark_enabled") is False:
        watermark_path = None

    # ---- Style preset ----
    style_preset_value = str(cfg.get("style_preset") or "newsflow_viral_news")
    try:
        style_preset = RenderStylePreset(style_preset_value)
    except ValueError:
        style_preset = RenderStylePreset.NEWSFLOW_VIRAL_NEWS

    # ---- Motion / image fit ----
    image_fit_mode = str(cfg.get("image_fit_mode") or "cover_crop").strip().lower()
    blur_background = bool(cfg.get("blur_background", False))
    if "ken_burns" in cfg:
        if bool_setting(cfg.get("ken_burns"), default=True):
            image_motion_enabled = True
            image_motion_style = normalize_image_motion_style(
                cfg.get("image_motion_style") or "Zoom + Slide"
            )
            if image_motion_style == "none":
                image_motion_style = "zoom_slide"
            zoom_intensity = normalize_zoom_intensity(cfg.get("zoom_intensity") or "Strong")
            if zoom_intensity == "off":
                zoom_intensity = "strong"
        else:
            image_motion_enabled = False
            image_motion_style = "none"
            zoom_intensity = "off"
    else:
        image_motion_enabled = bool_setting(cfg.get("image_motion_enabled"), default=True)
        image_motion_style = normalize_image_motion_style(
            cfg.get("image_motion_style") or "Zoom + Slide"
        )
        zoom_intensity = normalize_zoom_intensity(cfg.get("zoom_intensity") or "Gentle")

    render_source_name = str(cfg.get("source_name") or source_name or "")
    spec = RenderSpec(
        video_id=video_id,
        template=template,
        visuals=visuals,
        voice_path=voice_path_str,
        narration=narration_text,
        voice_duration=float(voice_duration or 0.0),
        subtitle_narration=narration_text,
        watermark_path=str(watermark_path) if watermark_path else None,
        intro_path=str(intro_path) if intro_path else None,
        intro_duration=float(cfg.get("intro_duration") or 0.0) or None,
        outro_path=str(outro_path) if outro_path else None,
        outro_duration=float(cfg.get("outro_duration") or 0.0) or None,
        source_name=render_source_name,
        background_music_path=str(background_music) if background_music else None,
        audio_ducking=bool(cfg.get("duck_music", True)),
        output_dir=str(output_dir),
        style_preset=style_preset,
        # Subtitle
        karaoke_captions=karaoke,
        subtitle_style=subtitle_style,
        subtitle_position=subtitle_position,
        subtitle_font_size=subtitle_font_size,
        subtitle_max_lines=subtitle_max_lines,
        subtitle_box=bool(cfg.get("subtitle_box", False)),
        subtitle_stroke=bool(cfg.get("subtitle_stroke", True)),
        subtitle_stroke_width=subtitle_outline,
        subtitle_shadow=bool(cfg.get("subtitle_shadow", True)),
        subtitle_sync_lead_seconds=subtitle_sync_lead_seconds,
        subtitle_cues=_coerce_subtitle_cues(subtitle_cues),
        subtitle_color=str(cfg.get("subtitle_color") or "#FFFFFF"),
        font_family=str(cfg.get("font_family") or ""),
        transition=str(cfg.get("transition") or "fade"),
        subtitle_highlight_color=str(cfg.get("subtitle_highlight_color") or cfg.get("subtitle_color") or "#ffd60a"),
        subtitle_highlight_current_word=bool(
            cfg.get("subtitle_highlight_current_word", False)
        ),
        subtitles_enabled=subtitles_enabled,
        # Banner / news_banner
        news_banner=bool(cfg.get("news_banner", True)),
        banner_style=str(cfg.get("banner_style") or "compact"),
        banner_color=str(cfg.get("banner_color") or "#e91e63"),
        banner_max_chars=int(cfg.get("banner_max_chars") or 54),
        banner_font_size=int(cfg.get("banner_font_size") or 34),
        # Source bar
        source_bar_enabled=bool(cfg.get("source_bar_enabled", True)),
        source_bar_position=str(cfg.get("source_bar_position") or "top_left"),
        source_bar_opacity=float(cfg.get("source_bar_opacity") or 0.0),
        source_bar_font_size=int(cfg.get("source_bar_font_size") or 12),
        # Other overlays
        progress_bar=bool(cfg.get("progress_bar", True)),
        number_popups=bool(cfg.get("number_popups", True)),
        # Branded overlay
        branded_overlay_enabled=bool(cfg.get("branded_overlay_enabled", True)),
        branded_overlay_style=str(cfg.get("branded_overlay_style") or "brand_bug"),
        branded_overlay_label=str(cfg.get("branded_overlay_label") or "NEWSFLOW"),
        branded_overlay_color=str(cfg.get("branded_overlay_color") or "#e91e63"),
        branded_overlay_date_badge=bool(cfg.get("branded_overlay_date_badge", True)),
        branded_overlay_map_background=bool(
            cfg.get("branded_overlay_map_background", False)
        ),
        # Motion
        image_fit_mode=image_fit_mode,
        blur_background=blur_background,
        image_motion_enabled=image_motion_enabled,
        image_motion_style=image_motion_style,
        zoom_intensity=zoom_intensity,
        scene_cut_seconds=scene_cut,
        use_all_visuals_before_repeat=True,
        # Encode
        render_quality=render_quality,
        render_crf=crf,
        render_bitrate=bitrate_label,
        ffmpeg_preset=preset,
        fps=fps,
        headline=str(script.get("title") or ""),
        spoken_headline=spoken_headline,
        body_start_seconds=hook_transition_seconds,
    )

    # Mirror Studio's render path: apply the style preset (sets headline_card,
    # style_profile, banner defaults) THEN re-apply user's dialog choices on
    # top so per-field customisations still win. Without this step
    # ``headline_card`` stays False and the opening "GIá»šI THIá»†U / NGUá»’N /
    # NGÃ€Y ÄÄ‚NG" card never renders, which is the visible gap between AP and
    # Video Studio output.
    apply_render_style_preset(spec, style_preset)
    spec.subtitles_enabled = subtitles_enabled
    spec.spoken_headline = spoken_headline
    spec.body_start_seconds = hook_transition_seconds
    spec.subtitle_style = subtitle_style
    spec.subtitle_position = subtitle_position
    spec.subtitle_font_size = subtitle_font_size
    spec.subtitle_max_lines = subtitle_max_lines
    spec.subtitle_stroke_width = subtitle_outline
    spec.subtitle_box = bool(cfg.get("subtitle_box", False))
    spec.subtitle_stroke = bool(cfg.get("subtitle_stroke", True))
    spec.subtitle_shadow = bool(cfg.get("subtitle_shadow", True))
    spec.subtitle_color = str(cfg.get("subtitle_color") or "#FFFFFF")
    spec.font_family = str(cfg.get("font_family") or "")
    spec.transition = str(cfg.get("transition") or "fade")
    spec.subtitle_sync_lead_seconds = subtitle_sync_lead_seconds
    spec.subtitle_highlight_color = str(cfg.get("subtitle_highlight_color") or "#ffd60a")
    spec.subtitle_highlight_current_word = bool(
        cfg.get("subtitle_highlight_current_word", False)
    )
    spec.karaoke_captions = karaoke
    if "news_banner" in cfg:
        spec.news_banner = bool(cfg.get("news_banner"))
    if "banner_style" in cfg:
        spec.banner_style = str(cfg.get("banner_style") or "compact")
    if "banner_color" in cfg:
        spec.banner_color = str(cfg.get("banner_color") or "#e91e63")
    if "banner_max_chars" in cfg:
        spec.banner_max_chars = int(cfg.get("banner_max_chars") or 54)
    if "banner_font_size" in cfg:
        spec.banner_font_size = int(cfg.get("banner_font_size") or 34)
    if "source_bar_enabled" in cfg:
        spec.source_bar_enabled = bool(cfg.get("source_bar_enabled"))
    if "source_bar_position" in cfg:
        spec.source_bar_position = str(cfg.get("source_bar_position") or "top_left")
    if "source_bar_opacity" in cfg:
        spec.source_bar_opacity = float(cfg.get("source_bar_opacity") or 0.0)
    if "source_bar_font_size" in cfg:
        spec.source_bar_font_size = int(cfg.get("source_bar_font_size") or 12)
    if "progress_bar" in cfg:
        spec.progress_bar = bool(cfg.get("progress_bar"))
    if "number_popups" in cfg:
        spec.number_popups = bool(cfg.get("number_popups"))
    if "branded_overlay_enabled" in cfg:
        spec.branded_overlay_enabled = bool(cfg.get("branded_overlay_enabled"))
    if "branded_overlay_style" in cfg:
        spec.branded_overlay_style = str(cfg.get("branded_overlay_style") or "brand_bug")
    if "branded_overlay_label" in cfg:
        spec.branded_overlay_label = str(cfg.get("branded_overlay_label") or "NEWSFLOW")
        # Ensure the opening card also uses this dynamic label instead of defaulting to NEWS
        if spec.style_profile:
            import dataclasses
            spec.style_profile = dataclasses.replace(spec.style_profile, banner_label=spec.branded_overlay_label)
    if "branded_overlay_color" in cfg:
        color_str = str(cfg.get("branded_overlay_color") or "#e91e63").strip()
        spec.branded_overlay_color = color_str
        if spec.style_profile and len(color_str) == 7 and color_str.startswith("#"):
            try:
                rgb = (int(color_str[1:3], 16), int(color_str[3:5], 16), int(color_str[5:7], 16))
                import dataclasses
                spec.style_profile = dataclasses.replace(spec.style_profile, accent_color=rgb)
            except ValueError:
                pass
    if "branded_overlay_date_badge" in cfg:
        spec.branded_overlay_date_badge = bool(cfg.get("branded_overlay_date_badge"))
    if "branded_overlay_map_background" in cfg:
        spec.branded_overlay_map_background = bool(cfg.get("branded_overlay_map_background"))
    if "image_fit_mode" in cfg:
        spec.image_fit_mode = image_fit_mode
    if "blur_background" in cfg:
        spec.blur_background = blur_background and spec.image_fit_mode == "fit_blur"
    spec.image_motion_enabled = image_motion_enabled
    spec.image_motion_style = image_motion_style
    spec.zoom_intensity = zoom_intensity
    if "image_per_segment" in cfg or "scene_cut_seconds" in cfg:
        spec.scene_cut_seconds = scene_cut
    if "render_quality" in cfg:
        spec.render_quality = render_quality
    if "crf" in cfg or "render_crf" in cfg:
        spec.render_crf = crf
    if "render_bitrate_label" in cfg or "bitrate_kbps" in cfg:
        spec.render_bitrate = bitrate_label
    if "preset" in cfg or "ffmpeg_preset" in cfg:
        spec.ffmpeg_preset = preset
    if "fps" in cfg:
        spec.fps = fps
    if "duck_music" in cfg or "audio_ducking" in cfg:
        spec.audio_ducking = bool(cfg.get("duck_music", cfg.get("audio_ducking", True)))
    if voice_path_str:
        if "voice_volume_db" in cfg:
            try:
                spec.voice_volume_db = int(cfg.get("voice_volume_db"))
            except (TypeError, ValueError):
                spec.voice_volume_db = 0
        else:
            spec.voice_volume_db = 0

    if inherited:
        logger.info(
            "Auto Publish: render spec built from Studio settings (style=%s, motion=%s, subtitle=%s, headline_card=%s)",
            style_preset.value,
            spec.image_motion_style,
            spec.subtitle_style,
            spec.headline_card,
        )
    return spec, resolution, warnings



