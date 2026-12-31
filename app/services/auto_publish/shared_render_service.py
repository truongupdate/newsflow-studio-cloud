"""Shared RenderService factory.

Both Video Studio and Auto Publish encode through the same MoviePy/FFmpeg
backend. Letting each subsystem build its own backend would spawn duplicate
process pools that fight for the same CPU. This module hands out a single
lazy-initialised :class:`RenderService` everyone shares.

Thread-safe: the lazy init is guarded by a lock so the first concurrent
``get_shared_render_service`` calls do not race to create two services. The
shared MoviePy backend defaults to the CPU encoder so Studio and Auto Publish
do not diverge into GPU-specific behaviour on machines where FFmpeg advertises
hardware encoders.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from app_newsflow_legacy.core.config import OUTPUT_DIR, load_config
from app_newsflow_legacy.services.render_backend import (
    MoviePyRenderBackend,
    resolve_moviepy_video_encoder,
)
from app_newsflow_legacy.services.render_service import RenderService

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_instance: RenderService | None = None


def get_video_studio_output_dir() -> Path:
    """Return the directory Video Studio writes finished MP4s into.

    Bootstrap initialises the Studio :class:`RenderService` with
    ``Path(cfg.output_dir) / "videos"`` (see ``app_newsflow_legacy/bootstrap.py``).
    Auto Publish points at the same folder so its renders sit alongside the
    Studio outputs the user already knows — not in a parallel ``auto_publish``
    bucket.
    """
    try:
        cfg = load_config()
        base = Path(getattr(cfg, "output_dir", OUTPUT_DIR) or OUTPUT_DIR)
    except Exception:
        base = Path(OUTPUT_DIR)
    output_dir = base / "videos"
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def get_shared_render_service() -> RenderService:
    """Return the process-wide :class:`RenderService` instance.

    Initialised on first call with a MoviePy backend tuned for short-form
    output (CPU libx264, preset=ultrafast, crf=28 — same defaults Video
    Studio's bootstrap uses). Output goes to the same ``output/videos`` directory Video Studio
    writes into so Auto Publish renders are interchangeable with Studio ones.
    """
    global _instance
    if _instance is not None:
        return _instance
    with _lock:
        if _instance is not None:
            return _instance
        output_dir = get_video_studio_output_dir()
        try:
            cfg = load_config()
            ffmpeg_path = str(getattr(getattr(cfg, "tts", None), "ffmpeg", "ffmpeg") or "ffmpeg")
        except Exception:
            ffmpeg_path = "ffmpeg"
        encoder = resolve_moviepy_video_encoder(ffmpeg_path)
        backend = MoviePyRenderBackend(
            ffmpeg=ffmpeg_path,
            preset="ultrafast",
            crf=28,
            encoder=encoder,
        )
        _instance = RenderService(backend=backend, output_dir=output_dir)
        logger.info(
            "Shared RenderService initialised (output_dir=%s, encoder=%s)",
            output_dir,
            encoder,
        )
        return _instance


def reset_shared_render_service() -> None:
    """Drop the cached instance. Test-only — production code never calls this."""
    global _instance
    with _lock:
        _instance = None
