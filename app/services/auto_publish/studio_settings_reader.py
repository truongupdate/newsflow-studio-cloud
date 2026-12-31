"""Read Video Studio settings synchronously from the SQLite settings table.

Auto Publish needs the same render configuration the user picked in Video
Studio. Studio uses an async ``SettingsManager`` backed by the ``settings``
table; this module reads the same table sync (Auto Publish runs on a worker
thread) and then **delegates the actual mapping** to the shared
:func:`app_newsflow_legacy.services.studio_render_options.build_render_options`
helper. That keeps Auto Publish in lockstep with Studio: when Studio adds a
new ``studio.*`` knob, this reader picks it up automatically.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from app_newsflow_legacy.services.studio_render_options import build_render_options

logger = logging.getLogger(__name__)

_TRUE_STRINGS = {"true", "1", "yes", "on"}


def _deserialize(value: str, type_tag: str) -> Any:
    if type_tag == "bool":
        return value.strip().lower() in _TRUE_STRINGS
    if type_tag == "int":
        try:
            return int(value)
        except ValueError:
            return 0
    if type_tag == "float":
        try:
            return float(value)
        except ValueError:
            return 0.0
    if type_tag == "json":
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return None
    return value


def _candidate_db_paths() -> list[Path]:
    return [
        Path("data/newsflow.db"),
        Path.cwd() / "data" / "newsflow.db",
    ]


def load_studio_settings() -> dict[str, Any]:
    """Return all ``studio.*`` settings from the DB. Empty dict on failure."""
    db_path = next((p for p in _candidate_db_paths() if p.exists()), None)
    if db_path is None:
        logger.info("Studio settings DB not found at %s", _candidate_db_paths()[0])
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT key, value, type FROM settings WHERE key LIKE 'studio.%'"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Failed to read studio settings: %s", exc)
        return {}
    return {
        row["key"]: _deserialize(row["value"], row["type"] or "str") for row in rows
    }


def studio_render_options(studio: dict[str, Any]) -> dict[str, object]:
    """Return the same render-options dict :py:meth:`VideoStudioPage.overlay_options`
    produces, but built from a plain settings dict (no Qt).

    Auto Publish hands this dict straight to :func:`build_render_spec` so
    every ``studio.*`` knob Studio honors flows into the Auto Publish render
    too — the mapping logic is owned by ``build_render_options``.
    """
    return build_render_options(studio)


def studio_render_extras(studio: dict[str, Any]) -> dict[str, Any]:
    """Return the few render inputs Studio reads OUTSIDE ``overlay_options``.

    Studio's page resolves resolution/template/voice from its own combo boxes
    (see ``selected_resolution`` / ``selected_template`` / ``selected_voice``).
    Those values are still persisted under ``studio.*`` so Auto Publish can
    pick them up here.
    """
    extras: dict[str, Any] = {}

    res = str(studio.get("studio.video.resolution") or "").strip()
    if "x" in res:
        try:
            w_s, h_s = res.split("x", 1)
            extras["width"] = int(w_s)
            extras["height"] = int(h_s)
            extras["resolution"] = res
        except ValueError:
            pass

    template = studio.get("studio.template.template")
    if template:
        extras["template"] = str(template)

    voice = studio.get("studio.voice.voice")
    if voice:
        extras["voice"] = str(voice)

    return extras


def studio_summary_lines(studio: dict[str, Any]) -> list[tuple[str, str]]:
    """Return ``(label, value)`` pairs for the read-only Studio summary panel."""
    lines: list[tuple[str, str]] = []
    res = str(studio.get("studio.video.resolution") or "—")
    fps = str(studio.get("studio.video.fps") or "30")
    lines.append(("Độ phân giải / FPS", f"{res} @ {fps} fps"))
    lines.append(("Template", str(studio.get("studio.template.template") or "—")))
    lines.append(
        (
            "Style preset",
            str(studio.get("studio.video.style_preset") or "—"),
        )
    )
    lines.append(
        (
            "Encode",
            f"preset={studio.get('studio.render.ffmpeg_preset', '—')}, "
            f"bitrate={studio.get('studio.render.bitrate', '—')}, "
            f"quality={studio.get('studio.render.quality_preset', '—')}",
        )
    )
    lines.append(("Voice", str(studio.get("studio.voice.voice") or "—")))
    lines.append(
        (
            "Motion",
            f"style={studio.get('studio.motion.image_motion_style', '—')}, "
            f"zoom={studio.get('studio.motion.zoom_intensity', '—')}, "
            f"cut={studio.get('studio.motion.scene_cut_seconds', '—')}s",
        )
    )
    lines.append(
        (
            "Subtitle",
            f"{studio.get('studio.subtitle.style', '—')} @ "
            f"{studio.get('studio.subtitle.position', '—')}, "
            f"size={studio.get('studio.subtitle.font_size', '—')}",
        )
    )
    flags = []
    for key, label in (
        ("studio.subtitle.enabled", "Subtitle"),
        ("studio.visuals.watermark", "Watermark"),
        ("studio.visuals.lower_third", "Lower-third"),
        ("studio.overlay.banner_enabled", "News banner"),
        ("studio.overlay.progress_bar", "Progress bar"),
        ("studio.overlay.number_popups", "Number popups"),
        ("studio.overlay.branded_overlay_enabled", "Branded overlay"),
        ("studio.overlay.source_bar_enabled", "Source bar"),
        ("studio.visuals.background_music", "Background music"),
    ):
        if studio.get(key):
            flags.append(label)
    lines.append(("Hiệu ứng đang bật", ", ".join(flags) if flags else "(không có)"))
    return lines
