"""Normalize and merge per-account video branding overrides."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def profile_key(platform: object, account_id: object) -> str:
    """Return the canonical storage key used by schedule account profiles."""
    normalized_platform = str(platform or "").strip().lower()
    if normalized_platform == "facebook-reels":
        normalized_platform = "facebook"
    normalized_account = str(account_id or "").strip()
    return f"{normalized_platform}:{normalized_account}"


def _valid_color(value: object) -> str | None:
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            int(text[1:], 16)
        except ValueError:
            return None
        return text.lower()
    return None


def _existing_file(value: object) -> str | None:
    text = str(value or "").strip()
    return text if text and Path(text).is_file() else None


def merge_profile_into_overlay(
    global_options: dict[str, Any] | None,
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a copy of global render options with enabled account overrides."""
    result = dict(global_options or {})
    if not isinstance(profile, dict) or not bool(profile.get("enabled", False)):
        return result

    scalar_map = {
        "channel_name": "source_name",
        "font_family": "font_family",
        "transition": "transition",
    }
    for source_key, target_key in scalar_map.items():
        value = str(profile.get(source_key) or "").strip()
        if value:
            result[target_key] = value

    channel_name = str(profile.get("channel_name") or "").strip()
    brand_label = str(profile.get("brand_label") or "").strip()
    if brand_label:
        result["branded_overlay_label"] = brand_label
    elif channel_name:
        result["branded_overlay_label"] = channel_name

    for source_key, target_key in (
        ("primary_color", "branded_overlay_color"),
        ("banner_color", "banner_color"),
    ):
        color = _valid_color(profile.get(source_key))
        if color:
            result[target_key] = color
    for source_key, target_key in (
        ("source_bar_position", "source_bar_position"),
        ("opening_style", "branded_overlay_style"),
    ):
        value = str(profile.get(source_key) or "").strip()
        if value:
            result[target_key] = value
    primary_color = _valid_color(profile.get("primary_color"))
    if primary_color and not _valid_color(profile.get("banner_color")):
        result["banner_color"] = primary_color

    for source_key in ("font_size", "subtitle_font_size"):
        if source_key not in profile:
            continue
        try:
            value = max(10, min(96, int(profile[source_key])))
        except (TypeError, ValueError):
            continue
        result[source_key] = value
        if source_key == "font_size":
            result["banner_font_size"] = value
            result["subtitle_size"] = value
        else:
            result["subtitle_font_size"] = value

    subtitle_color = _valid_color(profile.get("subtitle_color"))
    if subtitle_color:
        result["subtitle_color"] = subtitle_color
        result["subtitle_highlight_color"] = subtitle_color
    if "subtitle_color" in profile:
        result["subtitle_color"] = subtitle_color or result.get("subtitle_color", "#FFFFFF")

    for key in (
        "outline_enabled",
        "shadow_enabled",
        "watermark_enabled",
        "branded_overlay_enabled",
        "date_badge_enabled",
        "source_bar_enabled",
    ):
        if key in profile:
            target_key = {
                "outline_enabled": "subtitle_stroke",
                "shadow_enabled": "subtitle_shadow",
                "date_badge_enabled": "branded_overlay_date_badge",
            }.get(key, key)
            result[target_key] = bool(profile[key])

    if bool(profile.get("intro_enabled")):
        path = _existing_file(profile.get("intro_path"))
        if path:
            result["intro_path"] = path
    if bool(profile.get("outro_enabled")):
        path = _existing_file(profile.get("outro_path"))
        if path:
            result["outro_path"] = path
    if bool(profile.get("watermark_enabled")):
        path = _existing_file(profile.get("watermark_path"))
        if path:
            result["watermark_path"] = path

    # The shared renderer expects this switch for its opening title card.
    if profile.get("opening_style"):
        result["branded_overlay_style"] = str(profile["opening_style"])
    if "opening_enabled" in profile:
        result["headline_card"] = bool(profile["opening_enabled"])
    if "source_bar_enabled" in profile:
        result["source_bar_enabled"] = bool(profile["source_bar_enabled"])

    if bool(profile.get("broll_enabled")):
        paths = [
            path
            for raw in profile.get("broll_paths", []) or []
            if (path := _existing_file(raw)) is not None
        ]
        result["broll_paths"] = paths

    return result
