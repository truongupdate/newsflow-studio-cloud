"""Concrete MoviePy/FFmpeg render backend (Requirement 20.2, 20.3).

File: app/services/render_backend.py
Purpose: Provide a real :class:`~app.services.render_service.RenderBackend`
    implementation that turns a backend-agnostic :class:`CompositionPlan` into a
    9:16 H.264/AAC MP4 using MoviePy + FFmpeg: a background visual scaled to fill
    the frame, Ken Burns motion on still images, subtitle image clips timed from
    the plan, an optional watermark, a lower-third, and an audio mix of the
    voice track (plus optional background music). It also grabs a thumbnail at
    t=2s and validates output with ffprobe.

Design:
    All heavy MoviePy/FFmpeg work is isolated behind small methods so unit tests
    can exercise the pure planning logic (:func:`describe_clip_build`) and the
    ffprobe parsing (:meth:`MoviePyRenderBackend.probe_valid`) without encoding a
    real video. A gated integration test renders one real clip when FFmpeg is
    available (Requirement 17.6).
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

from app.core.render.ffmpeg_builder import (
    CPU_ENCODER_FALLBACK,
    gpu_encoder_family,
    normalize_encoder_preset,
    resolve_encoder_for_hardware_accel,
    video_encoder_quality_args,
)
from app.core.models.errors import OperationCancelledError
from app.core.services.process_control import cleanup_partial_file, kill_owned_media_processes

from app_newsflow_legacy.core.exceptions import RenderError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.render_service import (
    BODY_SUBTITLE_FONT_SIZE,
    BODY_SUBTITLE_MAX_LINES,
    BODY_SUBTITLE_STROKE_WIDTH,
    OPENING_OVERLAY_MAX_SECONDS,
    CompositionPlan,
    NumberPopup,
    RenderStyleProfile,
    SubtitleCue,
    VisualSegment,
    WordWindow,
)

logger = get_logger(__name__)
DEFAULT_CPU_ENCODE_CONCURRENCY = 1
DEFAULT_GPU_ENCODE_CONCURRENCY = 4


def _max_concurrent_encodes() -> int:
    """Return the configured encode concurrency cap.

    MoviePy compositing is CPU and memory heavy before ffmpeg receives frames.
    On social-news renders with 40+ layers, parallel encodes oversubscribe
    Python frame generation and x264 threads, which makes the PySide UI feel
    frozen even when the work technically runs in background threads. CPU
    renders therefore default to one lane; explicit GPU encoding keeps several
    lanes available. Operators can override with ``NEWSFLOW_MAX_CONCURRENT_ENCODES``
    after benchmarking on their machine.
    """
    cpu = max(1, os.cpu_count() or 1)
    default = min(
        cpu,
        DEFAULT_GPU_ENCODE_CONCURRENCY
        if _gpu_encode_requested_by_env()
        else DEFAULT_CPU_ENCODE_CONCURRENCY,
    )
    raw = os.environ.get("NEWSFLOW_MAX_CONCURRENT_ENCODES")
    if raw is None:
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        value = default
    return max(1, min(value, cpu))

def _gpu_encode_requested_by_env() -> bool:
    requested = str(os.environ.get("NEWSFLOW_RENDER_ENCODER", "") or "").strip()
    mode = str(os.environ.get("NEWSFLOW_RENDER_HARDWARE_ACCEL", "") or "").strip().lower()
    if mode in {"gpu", "cuda", "qsv", "amf", "nvenc"}:
        return True
    return bool(requested and gpu_encoder_family(requested))


MAX_CONCURRENT_ENCODES = _max_concurrent_encodes()
ENCODE_HEARTBEAT_SECONDS = 20.0

# Tracks how many MoviePy encodes are running concurrently in this process so
# each one can split the available CPU threads instead of every encode asking
# for all cores at once (which oversubscribes the CPU and makes parallel renders
# slower than running them one-by-one). Guarded by ``_ENCODE_LOCK``.
_ENCODE_LOCK = threading.Lock()
_ENCODE_GATE = threading.BoundedSemaphore(MAX_CONCURRENT_ENCODES)
_active_encodes = 0


def _acquire_encode_slot() -> int:
    """Register a starting encode and return the new active-encode count."""
    global _active_encodes
    if not _ENCODE_GATE.acquire(blocking=False):
        start = time.monotonic()
        logger.info(
            "Render step: waiting for encode slot (max %d concurrent encode).",
            MAX_CONCURRENT_ENCODES,
        )
        while not _ENCODE_GATE.acquire(timeout=ENCODE_HEARTBEAT_SECONDS):
            logger.info(
                "Render step: still waiting for encode slot (%ds elapsed).",
                int(time.monotonic() - start),
            )
    with _ENCODE_LOCK:
        _active_encodes += 1
        return _active_encodes


def _release_encode_slot() -> None:
    """Deregister a finished encode."""
    global _active_encodes
    with _ENCODE_LOCK:
        _active_encodes = max(0, _active_encodes - 1)
    _ENCODE_GATE.release()


def _encode_thread_count() -> int:
    """Return x264 threads to use, split across concurrent encodes.

    With N encodes running in parallel, handing each ``cpu_count`` threads
    oversubscribes the CPU and starves the GUI thread. Divide available cores,
    cap the per-encode budget, and leave headroom for Qt/SQLite/TTS.
    """
    cpu = max(1, os.cpu_count() or 4)
    with _ENCODE_LOCK:
        active = max(1, _active_encodes)
    usable = max(1, cpu - 2)
    return max(1, min(6, usable // active))


def resolve_moviepy_video_encoder(ffmpeg_path: str = "ffmpeg") -> str:
    """Resolve the encoder MoviePy should hand to FFmpeg for final MP4 output."""
    requested = str(os.environ.get("NEWSFLOW_RENDER_ENCODER", "")).strip() or None
    mode = str(os.environ.get("NEWSFLOW_RENDER_HARDWARE_ACCEL", "cpu") or "cpu")
    return resolve_encoder_for_hardware_accel(
        mode,
        ffmpeg_path,
        requested_encoder=requested,
    )


def _without_ffmpeg_option(args: list[str], option: str) -> list[str]:
    """Return ``args`` with one value-taking FFmpeg option removed."""
    cleaned: list[str] = []
    index = 0
    while index < len(args):
        if args[index] == option:
            index += 2
            continue
        cleaned.append(args[index])
        index += 1
    return cleaned


# x264 presets ordered slowest→fastest. Anything slower than ``veryfast`` on a
# news slideshow with 40+ static layers spends most of its CPU on motion search
# the source has zero of, so we cap draft/balanced renders here. ``high``
# quality keeps the user's chosen preset (delivery cuts deserve the extra
# fidelity).
_FAST_PRESET_FLOOR = "veryfast"
_PRESET_SPEED_RANK = {
    "placebo": 0,
    "veryslow": 1,
    "slower": 2,
    "slow": 3,
    "medium": 4,
    "fast": 5,
    "faster": 6,
    "veryfast": 7,
    "superfast": 8,
    "ultrafast": 9,
}


def _resolve_effective_preset(requested: str | None, render_quality: str | None) -> str:
    """Cap slow x264 presets on draft/balanced renders to keep encodes near realtime.

    Background: the dialog defaults to MoviePy's ``medium`` preset for users
    who tick "inherit from Studio" without realizing Studio's own default
    targets delivery quality. On a 12-core box, ``medium`` + 45 layers + a
    1920×1080 canvas takes ~3× realtime; ``veryfast`` cuts that to ~1× without
    a perceptible quality loss on still-image news content. Honor anything
    already faster (``superfast``/``ultrafast``) and skip the cap on
    ``high`` quality so manual overrides for delivery cuts still take effect.
    """
    raw = str(requested or "").strip().lower()
    quality = str(render_quality or "balanced").strip().lower()
    if quality not in {"draft", "balanced"}:
        return raw or "ultrafast"
    if not raw:
        return "ultrafast"
    requested_rank = _PRESET_SPEED_RANK.get(raw, _PRESET_SPEED_RANK["medium"])
    floor_rank = _PRESET_SPEED_RANK[_FAST_PRESET_FLOOR]
    if requested_rank >= floor_rank:
        return raw
    logger.info(
        "Render step: capping x264 preset %r to %r for %s quality (faster encode, "
        "negligible quality loss on news slideshow content).",
        raw,
        _FAST_PRESET_FLOOR,
        quality,
    )
    return _FAST_PRESET_FLOOR


class _EncodeHeartbeat:
    """Emit periodic app logs while MoviePy/FFmpeg is busy encoding."""

    def __init__(
        self,
        *,
        duration: float,
        layer_count: int,
        threads: int,
        interval_seconds: float = ENCODE_HEARTBEAT_SECONDS,
    ) -> None:
        self._duration = max(0.0, float(duration or 0.0))
        self._layer_count = max(0, int(layer_count or 0))
        self._threads = max(1, int(threads or 1))
        self._interval = max(0.01, float(interval_seconds or ENCODE_HEARTBEAT_SECONDS))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> _EncodeHeartbeat:
        started = time.monotonic()

        def run() -> None:
            while not self._stop.wait(self._interval):
                elapsed = int(time.monotonic() - started)
                logger.info(
                    "Render step: encoding still running (%ds elapsed, %.1fs video, "
                    "%d layer(s), %d thread(s)).",
                    elapsed,
                    self._duration,
                    self._layer_count,
                    self._threads,
                )

        self._thread = threading.Thread(
            target=run,
            name="newsflow-encode-heartbeat",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)


def _ensure_pillow_moviepy_compat() -> None:
    """Restore ``Image.ANTIALIAS`` for MoviePy 1.0.3 on Pillow 10+.

    Pillow 10 removed the ``Image.ANTIALIAS`` constant (use ``Image.LANCZOS``),
    but MoviePy 1.0.3's ``resize`` fx still references it, so every ``.resize()``
    raises ``AttributeError`` on Pillow 10/11. Aliasing the constant back keeps
    the pinned MoviePy working without downgrading Pillow.
    """
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is a hard dependency
        return
    if not hasattr(Image, "ANTIALIAS"):
        resampling = getattr(Image, "Resampling", Image)
        Image.ANTIALIAS = resampling.LANCZOS  # type: ignore[attr-defined]


_ensure_pillow_moviepy_compat()


def _load_concatenate_videoclips():
    """Load MoviePy ``concatenate_videoclips`` from the v1 or v2 API."""
    try:
        from moviepy.editor import concatenate_videoclips  # type: ignore[import-not-found]
    except ImportError:
        from moviepy import concatenate_videoclips  # type: ignore[import-not-found]
    return concatenate_videoclips


def _load_moviepy_classes() -> tuple[object, object, object, object, object, object]:
    """Load MoviePy clip classes from either the v1 or v2 public API."""
    try:
        from moviepy.editor import (  # type: ignore[import-not-found]
            AudioFileClip,
            ColorClip,
            CompositeAudioClip,
            CompositeVideoClip,
            ImageClip,
            VideoFileClip,
        )
    except ImportError:
        from moviepy import (  # type: ignore[import-not-found]
            AudioFileClip,
            ColorClip,
            CompositeAudioClip,
            CompositeVideoClip,
            ImageClip,
            VideoFileClip,
        )
    return (
        AudioFileClip,
        ColorClip,
        CompositeAudioClip,
        CompositeVideoClip,
        ImageClip,
        VideoFileClip,
    )


def _call_clip_method(
    clip: object,
    legacy_name: str,
    modern_name: str,
    *args: object,
    **kwargs: object,
) -> object:
    """Call a MoviePy v1/v2 clip method pair."""
    method = getattr(clip, legacy_name, None)
    if callable(method):
        return method(*args, **kwargs)
    method = getattr(clip, modern_name, None)
    if callable(method):
        return method(*args, **kwargs)
    raise AttributeError(
        f"MoviePy clip does not support {legacy_name!r} or {modern_name!r}."
    )


def _with_duration(clip: object, duration: float) -> object:
    return _call_clip_method(clip, "set_duration", "with_duration", duration)


def _with_start(clip: object, start: float) -> object:
    return _call_clip_method(clip, "set_start", "with_start", start)


def _with_end(clip: object, end: float) -> object:
    return _call_clip_method(clip, "set_end", "with_end", end)


def _with_position(clip: object, position: object) -> object:
    return _call_clip_method(clip, "set_position", "with_position", position)


def _with_audio(clip: object, audio: object) -> object:
    return _call_clip_method(clip, "set_audio", "with_audio", audio)


def _resized(clip: object, *args: object, **kwargs: object) -> object:
    return _call_clip_method(clip, "resize", "resized", *args, **kwargs)

def _video_crossfadein(clip: object, duration: float) -> object:
    """Fade a visual clip in over the previous scene when MoviePy supports it."""
    if duration <= 0:
        return clip
    method = getattr(clip, "crossfadein", None)
    if callable(method):
        return method(duration)
    fx = getattr(clip, "fx", None)
    if callable(fx):
        try:
            from moviepy.video.fx.fadein import fadein  # type: ignore[import-not-found]

            return fx(fadein, duration)
        except Exception:  # pragma: no cover - defensive for MoviePy variants
            return clip
    return clip

def _audio_volume(clip: object, factor: float) -> object:
    """Scale an audio clip's volume across MoviePy v1/v2 APIs."""
    method = getattr(clip, "volumex", None) or getattr(
        clip, "with_volume_scaled", None
    )
    if callable(method):
        return method(factor)
    fx = getattr(clip, "fx", None)
    if callable(fx):
        try:
            from moviepy.audio.fx.volumex import volumex  # type: ignore[import-not-found]

            return fx(volumex, factor)
        except Exception:  # pragma: no cover - defensive
            return clip
    return clip


def _audio_fadeout(clip: object, duration: float) -> object:
    """Apply an audio fade-out across MoviePy v1/v2 APIs."""
    if duration <= 0:
        return clip
    method = getattr(clip, "audio_fadeout", None)
    if callable(method):
        return method(duration)
    fx = getattr(clip, "fx", None)
    if callable(fx):
        try:
            from moviepy.audio.fx.audio_fadeout import (  # type: ignore[import-not-found]
                audio_fadeout,
            )

            return fx(audio_fadeout, duration)
        except Exception:  # pragma: no cover - defensive
            return clip
    return clip


def _audio_fadein(clip: object, duration: float) -> object:
    """Apply an audio fade-in across MoviePy v1/v2 APIs."""
    if duration <= 0:
        return clip
    method = getattr(clip, "audio_fadein", None)
    if callable(method):
        return method(duration)
    fx = getattr(clip, "fx", None)
    if callable(fx):
        try:
            from moviepy.audio.fx.audio_fadein import (  # type: ignore[import-not-found]
                audio_fadein,
            )

            return fx(audio_fadein, duration)
        except Exception:  # pragma: no cover - defensive
            return clip
    return clip


def _audio_subclip(clip: object, start: float, end: float) -> object:
    """Trim an audio clip across MoviePy v1/v2 APIs."""
    method = getattr(clip, "subclip", None) or getattr(clip, "subclipped", None)
    if callable(method):
        return method(start, end)
    return clip


def _video_transition_in(clip: object, duration: float, transition: str = "fade") -> object:
    """Apply the selected scene transition, with a fade fallback."""
    if duration <= 0:
        return clip
    name = str(transition or "fade").strip().lower()
    if name in {"none", "off", "cut"}:
        return clip
    if name in {"slide", "wipe"}:
        try:
            from moviepy.video.fx.slide_in import slide_in  # type: ignore[import-not-found]

            fx = getattr(clip, "fx", None)
            if callable(fx):
                return fx(slide_in, duration, side="right")
        except Exception:  # pragma: no cover - MoviePy variants differ
            pass
    return _video_crossfadein(clip, duration)


def _subclip_video(clip: object, start: float, end: float) -> object:
    """Trim a video clip across MoviePy v1/v2 APIs."""
    method = getattr(clip, "subclip", None) or getattr(clip, "subclipped", None)
    if callable(method):
        return method(start, end)
    return clip



SfxClipFactory = Callable[[str, float], object | None]


def _load_audio_array_clip_class() -> object | None:
    """Return MoviePy's AudioArrayClip class when available."""
    try:
        from moviepy.audio.AudioClip import AudioArrayClip  # type: ignore[import-not-found]
    except ImportError:
        try:
            from moviepy import AudioArrayClip  # type: ignore[import-not-found]
        except ImportError:
            return None
    return AudioArrayClip


def _procedural_sfx_clip(name: str, duration: float) -> object | None:
    """Create a short synthetic SFX clip without requiring external assets."""
    audio_array_clip = _load_audio_array_clip_class()
    if audio_array_clip is None:
        return None
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - numpy is a project dependency
        return None

    safe_duration = max(0.08, float(duration or 0.16))
    sample_rate = 44_100
    sample_count = max(1, int(safe_duration * sample_rate))
    t = np.linspace(0.0, safe_duration, sample_count, endpoint=False)
    key = name.lower()
    key = {
        "soft_hit": "hit_soft",
        "digital_pop": "pop",
        "soft_out": "impact_soft",
        "soft_pad": "whoosh_light",
    }.get(key, key)
    if "riser" in key:
        progress = t / safe_duration
        frequency = 220.0 + 760.0 * progress
        envelope = np.clip(progress, 0.0, 1.0)
        mono = np.sin(2.0 * np.pi * frequency * t) * envelope
    elif "whoosh" in key:
        seed = sum(ord(ch) for ch in key)
        noise = np.random.default_rng(seed).normal(0.0, 0.45, sample_count)
        sweep = np.sin(2.0 * np.pi * (180.0 + 620.0 * t / safe_duration) * t)
        envelope = np.sin(np.pi * t / safe_duration)
        mono = (0.58 * sweep + 0.42 * noise) * envelope
    elif "tick" in key:
        envelope = np.exp(-t * 42.0)
        mono = np.sin(2.0 * np.pi * 1_100.0 * t) * envelope
    elif "pop" in key:
        envelope = np.exp(-t * 32.0)
        mono = np.sin(2.0 * np.pi * 640.0 * t) * envelope
    else:
        envelope = np.exp(-t * 18.0)
        mono = np.sin(2.0 * np.pi * 140.0 * t) * envelope
    mono = np.clip(mono * 0.35, -0.8, 0.8)
    stereo = np.column_stack((mono, mono))
    return audio_array_clip(stereo, fps=sample_rate)  # type: ignore[operator]


def _image_transformed(clip: object, transform: Callable[[object], object]) -> object:
    return _call_clip_method(clip, "fl_image", "image_transform", transform)

# A callable resolving the background visual path for a plan.
BackgroundProvider = Callable[[CompositionPlan], "str | None"]

__all__ = [
    "MAX_FIT_BLUR_SCENES",
    "OPENING_HEADLINE_PANEL_RATIO",
    "OPENING_MAP_OPACITY",
    "BackgroundProvider",
    "ClipBuildSpec",
    "MoviePyRenderBackend",
    "_detect_letterbox_crop_box",
    "describe_clip_build",
    "parse_resolution",
]

# Default frame rate for rendered video. Reference TikTok/news clips are mostly
# 30fps, so keep generated exports aligned unless the operator overrides it.
DEFAULT_FPS = 30
# Fast internal canvas downscales the MoviePy composite so we move ~3x fewer
# pixels through compositing/encoding, then ffmpeg upscales the final mp4 back
# to the requested output. Two presets so 9:16 (TikTok/Reels/Shorts) and 16:9
# (YouTube long/landscape) both benefit — landscape was previously rendering
# at full 1920x1080 which made each 60s clip take ~3x realtime to encode.
FAST_INTERNAL_RENDER_WIDTH = 576
FAST_INTERNAL_RENDER_HEIGHT = 1024
FAST_INTERNAL_RENDER_WIDTH_LANDSCAPE = 1024
FAST_INTERNAL_RENDER_HEIGHT_LANDSCAPE = 576
# Ken Burns zoom factor applied across a still's duration. Keep it subtle so
# shorter article-image scenes do not feel like a fast punch-in.
KEN_BURNS_ZOOM = 1.055
# Karaoke captions render one image clip per word, which is great for short
# clips but explodes the layer count (and render time) on long narrations.
# Cap conservatively for performance: a 60s news script at 2.6 words/s ≈ 156
# words; capping at 140 keeps render time under 5 minutes while covering
# most short-form news. Longer scripts fall back to per-cue subtitles.
MAX_KARAOKE_WORDS = 140


def _should_render_word_timed_captions(
    spec: ClipBuildSpec, word_count: int
) -> bool:
    """Return whether the backend should render per-word timing.

    Manual ``karaoke`` and ``word_by_word`` selections must always honor the
    selected mode. The word-count cap only applies to the implicit faster path
    for classic cue subtitles using the legacy karaoke toggle.
    """
    if not spec.subtitles_enabled or not spec.karaoke_captions:
        return False
    if word_count <= 0:
        return False
    subtitle_style = str(spec.subtitle_style or "").strip().lower()
    if subtitle_style in {"karaoke", "word_by_word"}:
        return True
    return word_count <= MAX_KARAOKE_WORDS
# Fit-blur jump cuts use one fitted foreground plus a blurred fill layer for
# every scene after the intro. Cap high enough for 60s clips to keep the
# 3.5-4.5s sample rhythm, while still bounding MoviePy layer count.
MAX_FIT_BLUR_SCENES = 14
# Non-native source images/screenshots need fit+blur so text and product shots
# stay readable; true 9:16 portrait sources can still be cover-cropped.
FIT_BLUR_WIDE_RATIO_FACTOR = 1.6
FIT_BLUR_SAFE_RATIO_DELTA = 0.18
FIT_BLUR_FALLBACK_PERIOD = 2
LOW_RES_SAFE_FRAME_WIDTH = 900
LARGE_FACE_FRAME_RATIO = 0.50
SCREENSHOT_VISUAL_KEYWORDS = (
    "screenshot",
    "screen_shot",
    "article",
    "browser",
    "capture",
    "webpage",
    "web_page",
    "page_capture",
    "bai_bao",
)
WORLD_MAP_ASSET_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "world_map_land_cyan.png"
)
OPENING_HEADLINE_PANEL_RATIO = 0.46
OPENING_MAP_OPACITY = 0.18
OPENING_MAP_TOP_RATIO = 0.62
# Stronger zoom used for per-scene motion variety, still kept calm at scene cuts.
SCENE_ZOOM_STRONG = 1.04
MOTION_SAFETY_NORMAL = "normal"
MOTION_SAFETY_SAFE = "safe"
MOTION_SAFETY_PRESERVE = "preserve"
# Short overlap between still-image scenes. This keeps the news pacing quick
# while avoiding a hard visual jump when each new photo starts moving.
SCENE_CROSSFADE_SECONDS = 0.26
# Dynamic MoviePy resize callbacks are expensive at 1080x1920. Balanced/draft
# zoom+slide renders keep slide motion on every still but only run per-frame
# zoom on a regular subset of scenes; high quality and explicit zoom-only keep
# full dynamic zoom.
BALANCED_DYNAMIC_ZOOM_PERIOD = 2
DRAFT_DYNAMIC_ZOOM_PERIOD = 3
# Embedded cinematic/landscape source clips often arrive with black bars baked
# into the media itself. Cropping those bars before fit/cover resize gives the
# renderer more useful image area and avoids obvious letterbox bands in TikTok
# frames.
LETTERBOX_DARK_MEAN = 18.0
LETTERBOX_DARK_P95 = 42.0
LETTERBOX_MIN_BAR_RATIO = 0.045
# Audio mix tuning for short-form news. Background music sits well under the
# voice so narration stays intelligible, and music fades out cleanly at the end.
# TTS voice loudness is normalized earlier by ``FfmpegNormalizer``; MoviePy's
# final mux step stream-copies generated audio, so render params must stay
# video-only.
MUSIC_FADE_IN_SECONDS = 0.8
MUSIC_FADE_OUT_SECONDS = 1.2
AUDIO_FADE_OUT_SECONDS = 0.35


def _db_to_volume_factor(db_value: float) -> float:
    """Convert a decibel gain value into a MoviePy volume multiplier."""
    return 10 ** (float(db_value) / 20.0)


_SFX_DURATIONS = {
    "hit_soft": 0.18,
    "soft_hit": 0.18,
    "pop": 0.14,
    "digital_pop": 0.14,
    "tick": 0.12,
    "whoosh_light": 0.26,
    "riser_short": 0.45,
    "impact_soft": 0.22,
    "soft_out": 0.22,
    "soft_pad": 0.3,
}
_MAX_TRANSITION_SFX = 8


def parse_resolution(resolution: str) -> tuple[int, int]:
    """Parse a ``WxH`` resolution label into an ``(int, int)`` pair.

    Args:
        resolution: A label such as ``"1080x1920"``.

    Returns:
        The ``(width, height)`` tuple.

    Raises:
        RenderError: If the label is not a valid ``WxH`` form.
    """
    try:
        width_str, height_str = resolution.lower().split("x", 1)
        width, height = int(width_str), int(height_str)
    except (ValueError, AttributeError) as exc:
        raise RenderError(f"Invalid resolution label: {resolution!r}") from exc
    if width <= 0 or height <= 0:
        raise RenderError(f"Resolution must be positive: {resolution!r}")
    return width, height


@dataclass
class ClipBuildSpec:
    """A resolved, MoviePy-agnostic description of how to build a video.

    This is the pure output of :func:`describe_clip_build`; it lists every
    decision the backend will realize with MoviePy. Keeping it separate makes the
    compositing logic unit-testable without encoding real video.

    Attributes:
        width: Output width in pixels.
        height: Output height in pixels.
        duration: Total video duration in seconds.
        background: Background visual path (image or clip), if any.
        ken_burns: Whether Ken Burns motion applies to a still background.
        subtitle_count: Number of timed subtitle cues to render.
        watermark: Whether a watermark layer is composited.
        lower_third: The lower-third text, if present.
        audio_tracks: Ordered audio track paths (voice first, then music).
        fps: Frames per second.
    """

    width: int
    height: int
    duration: float
    background: str | None
    ken_burns: bool
    subtitle_count: int
    watermark: bool
    lower_third: str
    watermark_path: str | None = None
    intro_path: str | None = None
    intro_duration: float | None = None
    outro_path: str | None = None
    outro_duration: float | None = None
    audio_tracks: list[str] = field(default_factory=list)
    audio_start_seconds: float = 0.0
    audio_ducking: bool = True
    music_volume_db: int = -24
    voice_volume_db: int = -3
    sfx_volume_db: int = -40
    hook_sfx: list[str] = field(default_factory=list)
    transition_sfx: list[str] = field(default_factory=list)
    climax_sfx: list[str] = field(default_factory=list)
    fps: int = DEFAULT_FPS
    # Short-news overlays (free, Pillow-drawn).
    karaoke_captions: bool = False
    subtitle_style: str = "classic"
    subtitle_position: str = "lower_safe"
    subtitle_font_size: int = BODY_SUBTITLE_FONT_SIZE
    subtitle_max_lines: int = BODY_SUBTITLE_MAX_LINES
    subtitle_box: bool = False
    subtitle_stroke: bool = True
    subtitle_stroke_width: int = BODY_SUBTITLE_STROKE_WIDTH
    subtitle_shadow: bool = True
    subtitle_highlight_color: str = "#ffd60a"
    subtitle_color: str = "#FFFFFF"
    font_family: str = ""
    transition: str = "fade"
    subtitle_highlight_current_word: bool = False
    subtitles_enabled: bool = True
    news_banner: bool = True
    banner_style: str = "compact"
    banner_color: str = "#e91e63"
    banner_max_chars: int = 54
    banner_font_size: int = 34
    source_bar_enabled: bool = True
    source_bar_position: str = "top_left"
    source_bar_opacity: float = 0.0
    source_bar_font_size: int = 12
    progress_bar: bool = True
    branded_overlay_enabled: bool = True
    branded_overlay_style: str = "brand_bug"
    branded_overlay_label: str = "NEWSFLOW"
    branded_overlay_color: str = "#e91e63"
    branded_overlay_date_badge: bool = False
    branded_overlay_map_background: bool = False
    headline: str = ""
    headline_card: bool = False
    opening_overlay_end: float = OPENING_OVERLAY_MAX_SECONDS
    style_profile: RenderStyleProfile = field(default_factory=RenderStyleProfile)
    # Ordered visual paths for jump-cut backgrounds (local files only).
    visuals: list[str] = field(default_factory=list)
    # Full-length source clips appended (played in full) after the body.
    tail_videos: list[str] = field(default_factory=list)
    # Timed bold number callouts (figures emphasized as spoken).
    number_popups: list[NumberPopup] = field(default_factory=list)
    image_fit_mode: str = "cover_crop"
    # Whether non-9:16 media gets a blurred full-frame fill behind foreground.
    blur_background: bool = False
    image_motion_enabled: bool = False
    image_motion_style: str = "zoom_slide"
    zoom_intensity: str = "strong"
    scene_cut_seconds: float = 4.0
    use_all_visuals_before_repeat: bool = False
    render_quality: str = "balanced"
    render_crf: int = 26
    render_bitrate: str = "4M"
    ffmpeg_preset: str = "ultrafast"


def describe_clip_build(
    plan: CompositionPlan,
    *,
    background: str | None,
    watermark_path: str | None,
    fps: int | None = None,
) -> ClipBuildSpec:
    """Resolve a :class:`CompositionPlan` into a concrete :class:`ClipBuildSpec`.

    This is the pure, testable core of the backend: it computes the output
    dimensions, total duration (the end of the last subtitle cue, or a small
    floor when there are no cues), and which layers will be present, without
    invoking MoviePy.

    Args:
        plan: The backend-agnostic composition plan.
        background: The resolved background visual path (image/clip), if any.
        watermark_path: The resolved watermark image path, if any.
        fps: Frames per second for the output.

    Returns:
        A :class:`ClipBuildSpec` describing the build.
    """
    width, height = parse_resolution(plan.resolution)
    audio_start = max(0.0, float(getattr(plan, "audio_start_seconds", 0.0) or 0.0))
    duration = _plan_duration_with_delayed_audio(plan, _plan_duration(plan.subtitles), audio_start)
    has_watermark = plan.watermark and watermark_path is not None
    # Usable jump-cut visuals are local files that exist on disk (MoviePy cannot
    # open remote URLs). When the caller did not inject a background, the first
    # usable visual becomes the background so article images are actually shown.
    usable_visuals = [v for v in plan.visuals if _is_local_visual(v)]
    usable_tail_videos = [
        v for v in getattr(plan, "tail_videos", []) if _is_local_visual(v) and _is_video_file(v)
    ]
    resolved_background = background or (usable_visuals[0] if usable_visuals else None)
    resolved_fps = int(fps if fps is not None else getattr(plan, "fps", DEFAULT_FPS))
    return ClipBuildSpec(
        width=width,
        height=height,
        duration=duration,
        background=resolved_background,
        ken_burns=plan.ken_burns and resolved_background is not None,
        subtitle_count=len(plan.subtitles),
        watermark=has_watermark,
        watermark_path=watermark_path if has_watermark else None,
        intro_path=getattr(plan, "intro_path", None),
        intro_duration=getattr(plan, "intro_duration", None),
        outro_path=getattr(plan, "outro_path", None),
        outro_duration=getattr(plan, "outro_duration", None),
        lower_third=plan.lower_third,
        audio_tracks=list(plan.audio_tracks),
        audio_start_seconds=audio_start,
        audio_ducking=plan.audio_ducking,
        music_volume_db=plan.music_volume_db,
        voice_volume_db=plan.voice_volume_db,
        sfx_volume_db=plan.sfx_volume_db,
        hook_sfx=list(plan.hook_sfx),
        transition_sfx=list(plan.transition_sfx),
        climax_sfx=list(plan.climax_sfx),
        fps=resolved_fps,
        karaoke_captions=plan.karaoke_captions,
        subtitle_style=plan.subtitle_style,
        subtitle_position=plan.subtitle_position,
        subtitle_font_size=plan.subtitle_font_size,
        subtitle_max_lines=plan.subtitle_max_lines,
        subtitle_box=plan.subtitle_box,
        subtitle_stroke=plan.subtitle_stroke,
        subtitle_stroke_width=plan.subtitle_stroke_width,
        subtitle_shadow=plan.subtitle_shadow,
        subtitle_highlight_color=plan.subtitle_highlight_color,
        subtitle_color=plan.subtitle_color,
        font_family=plan.font_family,
        transition=plan.transition,
        subtitle_highlight_current_word=plan.subtitle_highlight_current_word,
        subtitles_enabled=plan.subtitles_enabled,
        news_banner=plan.news_banner,
        banner_style=plan.banner_style,
        banner_color=plan.banner_color,
        banner_max_chars=plan.banner_max_chars,
        banner_font_size=plan.banner_font_size,
        source_bar_enabled=plan.source_bar_enabled,
        source_bar_position=plan.source_bar_position,
        source_bar_opacity=plan.source_bar_opacity,
        source_bar_font_size=plan.source_bar_font_size,
        progress_bar=plan.progress_bar,
        branded_overlay_enabled=plan.branded_overlay_enabled,
        branded_overlay_style=plan.branded_overlay_style,
        branded_overlay_label=plan.branded_overlay_label,
        branded_overlay_color=plan.branded_overlay_color,
        branded_overlay_date_badge=plan.branded_overlay_date_badge,
        branded_overlay_map_background=plan.branded_overlay_map_background,
        headline=plan.headline,
        headline_card=plan.headline_card,
        opening_overlay_end=_clamp_opening_overlay_end(
            getattr(plan, "opening_overlay_end", OPENING_OVERLAY_MAX_SECONDS),
            duration,
        ),
        style_profile=plan.style_profile,
        visuals=usable_visuals,
        tail_videos=usable_tail_videos,
        number_popups=list(plan.number_popups),
        image_fit_mode=plan.image_fit_mode,
        blur_background=plan.blur_background,
        image_motion_enabled=plan.image_motion_enabled,
        image_motion_style=plan.image_motion_style,
        zoom_intensity=plan.zoom_intensity,
        scene_cut_seconds=plan.scene_cut_seconds,
        use_all_visuals_before_repeat=bool(
            getattr(plan, "use_all_visuals_before_repeat", False)
        ),
        render_quality=plan.render_quality,
        render_crf=plan.render_crf,
        render_bitrate=plan.render_bitrate,
        ffmpeg_preset=plan.ffmpeg_preset,
    )


def _sfx_duration(name: str) -> float:
    """Return a readable but short duration for a named procedural SFX."""
    return _SFX_DURATIONS.get(name.lower(), 0.18)


def _build_sfx_timeline(spec: ClipBuildSpec) -> list[tuple[str, float, float]]:
    """Build sparse hook/transition/climax SFX cues for the final audio mix."""
    duration = max(0.0, float(spec.duration or 0.0))
    if duration <= 0.05:
        return []

    cues: list[tuple[str, float, float]] = []

    def add(name: str, start: float) -> None:
        label = str(name or "").strip()
        if not label:
            return
        cue_duration = _sfx_duration(label)
        safe_start = max(0.0, min(float(start), max(duration - cue_duration, 0.0)))
        cues.append((label, round(safe_start, 3), cue_duration))

    for index, name in enumerate(spec.hook_sfx[:2]):
        add(name, 0.08 + index * 0.42)

    transition_step = max(2.0, min(4.0, float(spec.scene_cut_seconds or 2.4)))
    transition_start = max(3.0, transition_step)
    emitted = 0
    while transition_start < duration - 1.0 and emitted < _MAX_TRANSITION_SFX:
        for name in spec.transition_sfx[:1]:
            add(name, transition_start)
            emitted += 1
        transition_start += transition_step

    climax_start = max(3.0, min(duration * 0.62, duration - 0.7))
    for name in spec.climax_sfx[:2]:
        add(name, climax_start - 0.45 if "riser" in name.lower() else climax_start)
    return cues


def _plan_duration(subtitles: list[SubtitleCue]) -> float:
    """Return the total duration implied by the subtitle cues.

    Args:
        subtitles: The timed subtitle cues.

    Returns:
        The end time of the last cue, or a 1.0s floor when there are no cues.
    """
    if not subtitles:
        return 1.0
    return max(cue.end for cue in subtitles)


def _plan_duration_with_delayed_audio(
    plan: CompositionPlan,
    subtitle_duration: float,
    audio_start_seconds: float,
) -> float:
    """Keep delayed narration from being clipped by an unshifted subtitle plan."""
    duration = max(1.0, float(subtitle_duration or 0.0))
    audio_start = max(0.0, float(audio_start_seconds or 0.0))
    if audio_start <= 0.0 or not plan.audio_tracks:
        return duration
    if not plan.subtitles:
        return round(duration + audio_start, 3)
    first_subtitle_start = min(cue.start for cue in plan.subtitles)
    if first_subtitle_start < audio_start - 0.01:
        return round(duration + audio_start, 3)
    return duration

def _build_visual_segments_for_spec(
    spec: ClipBuildSpec,
    subtitles: list[SubtitleCue],
    min_segment_seconds: float,
    *,
    max_segment_seconds: float | None = None,
) -> list[VisualSegment]:
    """Build visual segments while holding the intro image through the title."""
    from app_newsflow_legacy.services.render_service import build_visual_segments

    segment_visuals = _visuals_for_segmenting(
        spec.visuals,
        duration=spec.duration,
        min_segment_seconds=min_segment_seconds,
        spec=spec,
    )
    intro_end = round(
        max(0.0, min(float(spec.opening_overlay_end or 0.0), spec.duration)), 3
    )
    if (
        intro_end <= 0.05
        or len(segment_visuals) < 2
        or not spec.headline
        or not spec.headline_card
    ):
        return build_visual_segments(
            segment_visuals,
            subtitles,
            spec.duration,
            min_segment_seconds=min_segment_seconds,
            max_segment_seconds=max_segment_seconds,
            use_all_visuals_before_repeat=spec.use_all_visuals_before_repeat,
        )
    if intro_end >= spec.duration - 0.05:
        return [VisualSegment(visual=spec.visuals[0], start=0.0, end=spec.duration)]

    body_duration = round(spec.duration - intro_end, 3)
    body_cues: list[SubtitleCue] = []
    for cue in subtitles:
        if cue.end <= intro_end:
            continue
        start = round(max(0.0, cue.start - intro_end), 3)
        end = round(max(start + 0.001, cue.end - intro_end), 3)
        body_cues.append(
            SubtitleCue(
                index=cue.index,
                start=start,
                end=min(end, body_duration),
                text=cue.text,
            )
        )

    body_visuals = _visuals_for_segmenting(
        spec.visuals[1:] or spec.visuals,
        duration=body_duration,
        min_segment_seconds=min_segment_seconds,
        spec=spec,
    )
    body_segments = build_visual_segments(
        body_visuals,
        body_cues,
        body_duration,
        min_segment_seconds=min_segment_seconds,
        max_segment_seconds=max_segment_seconds,
        use_all_visuals_before_repeat=spec.use_all_visuals_before_repeat,
    )
    segments = [VisualSegment(visual=spec.visuals[0], start=0.0, end=intro_end)]
    segments.extend(
        VisualSegment(
            visual=segment.visual,
            start=round(segment.start + intro_end, 3),
            end=round(segment.end + intro_end, 3),
        )
        for segment in body_segments
    )
    return segments

def _visuals_for_segmenting(
    visuals: list[str],
    *,
    duration: float,
    min_segment_seconds: float,
    spec: ClipBuildSpec,
) -> list[str]:
    """Repeat a sparse still so the backend can create visible reframed cuts."""
    if len(visuals) != 1:
        return visuals
    visual = visuals[0]
    if not _single_still_reframes_enabled(visual, duration, spec):
        return visuals
    min_seg = max(0.8, float(min_segment_seconds or 0.0))
    scene_count = max(2, min(MAX_FIT_BLUR_SCENES, int(max(duration, min_seg) // min_seg)))
    return [visual] * scene_count

def _single_still_reframes_enabled(
    visual: str,
    duration: float,
    spec: ClipBuildSpec,
) -> bool:
    """Return whether one still should be cut into multiple motion variants."""
    return bool(
        visual
        and duration >= 2.0
        and _image_motion_enabled(spec)
        and not _is_video_file(visual)
    )


def _clamp_opening_overlay_end(value: object, duration: float) -> float:
    """Clamp opening title overlay duration to the video duration."""
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = OPENING_OVERLAY_MAX_SECONDS
    return round(max(0.0, min(parsed, duration)), 3)


def _compose_spec_for_encode(spec: ClipBuildSpec) -> ClipBuildSpec:
    """Return the MoviePy composition spec, downscaled for fast social renders."""
    target = _fast_internal_canvas_size(spec)
    if target is None:
        return spec
    target_w, target_h = target
    scale = target_w / float(max(spec.width, 1))
    return replace(
        spec,
        width=target_w,
        height=target_h,
        subtitle_font_size=_scale_canvas_px(spec.subtitle_font_size, scale, minimum=6),
        subtitle_stroke_width=_scale_canvas_px(
            spec.subtitle_stroke_width,
            scale,
            minimum=1,
        ),
        banner_font_size=_scale_canvas_px(spec.banner_font_size, scale, minimum=6),
        source_bar_font_size=_scale_canvas_px(spec.source_bar_font_size, scale, minimum=6),
    )

def _scale_canvas_px(value: int, scale: float, *, minimum: int) -> int:
    """Scale a pixel knob for fast internal canvas composition."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 0
    if parsed <= 0:
        return 0
    return max(minimum, int(round(parsed * scale)))


def _fast_internal_canvas_size(spec: ClipBuildSpec) -> tuple[int, int] | None:
    """Return (width, height) of the fast composite canvas, or None to keep full size.

    Returns the preset 9:16 size for vertical 720p/1080p outputs and the preset
    16:9 size for horizontal 1920x1080 outputs. Other aspect ratios fall back
    to full-resolution composition so we don't accidentally distort or crop.
    """
    disabled = str(os.environ.get("NEWSFLOW_DISABLE_FAST_INTERNAL_CANVAS", "")).strip().lower()
    if disabled in {"1", "true", "yes", "on"}:
        return None
    quality = str(spec.render_quality or "balanced").strip().lower()
    if quality not in {"draft", "balanced"}:
        return None
    if (spec.width, spec.height) in {(720, 1280), (1080, 1920)}:
        return FAST_INTERNAL_RENDER_WIDTH, FAST_INTERNAL_RENDER_HEIGHT
    if spec.width == 1920 and spec.height == 1080:
        return FAST_INTERNAL_RENDER_WIDTH_LANDSCAPE, FAST_INTERNAL_RENDER_HEIGHT_LANDSCAPE
    return None


def _uses_fast_internal_canvas(spec: ClipBuildSpec) -> bool:
    """Return whether MoviePy should composite fewer pixels and let ffmpeg upscale."""
    return _fast_internal_canvas_size(spec) is not None


class MoviePyRenderBackend:
    """MoviePy/FFmpeg-backed :class:`RenderBackend` producing 9:16 MP4s.

    The backend composes a vertical video from the plan's background, Ken Burns
    motion on stills, timed subtitle clips, an optional watermark, a lower-third,
    and an audio mix, then encodes H.264/AAC. Heavy MoviePy/FFmpeg work runs in
    the process pool driven by :class:`~app.workers.render_worker.RenderWorker`.
    """

    def __init__(
        self,
        *,
        background_provider: BackgroundProvider | None = None,
        watermark_path: str | None = None,
        ffmpeg: str = "ffmpeg",
        ffprobe: str = "ffprobe",
        encoder: str = CPU_ENCODER_FALLBACK,
        fps: int = DEFAULT_FPS,
        preset: str = "ultrafast",
        crf: int = 28,
    ) -> None:
        """Initialize the backend.

        Args:
            background_provider: Optional callable returning the background visual
                path for a plan (defaults to the plan's first audio-independent
                visual passed via the spec). When omitted, a solid color is used.
            watermark_path: Optional watermark/logo image path.
            ffmpeg: ``ffmpeg`` binary name or absolute path, used for encoder
                capability probing by the service factory.
            ffprobe: ``ffprobe`` binary name or absolute path.
            encoder: FFmpeg video encoder, e.g. ``libx264`` or ``h264_nvenc``.
            fps: Frames per second for the output.
        """
        self._background_provider = background_provider
        self._watermark_path = watermark_path
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe
        self._encoder = (encoder or CPU_ENCODER_FALLBACK).strip() or CPU_ENCODER_FALLBACK
        self._fps = fps
        self._preset = preset
        self._crf = crf

    async def encode(
        self,
        plan: CompositionPlan,
        output_path: Path,
        *,
        cancel_event: threading.Event | None = None,
    ) -> float:
        """Encode the composition to ``output_path`` and return its duration.

        Args:
            plan: The composition plan.
            output_path: Destination MP4 path.

        Returns:
            The output duration in seconds.

        Raises:
            RenderError: If MoviePy is unavailable or encoding fails.
        """
        background = (
            self._background_provider(plan) if self._background_provider else None
        )
        spec = describe_clip_build(
            plan,
            background=background,
            watermark_path=getattr(plan, "watermark_path", None) or self._watermark_path,
        )
        # Run the blocking MoviePy encode in a thread so the event loop is free.
        return await asyncio.to_thread(
            self._encode_sync,
            plan,
            spec,
            output_path,
            cancel_event,
        )

    def _encode_sync(
        self,
        plan: CompositionPlan,
        spec: ClipBuildSpec,
        output_path: Path,
        cancel_event: threading.Event | None = None,
    ) -> float:
        """Build the MoviePy composition and write the file (blocking).

        Args:
            plan: The composition plan (for subtitle cues and lower-third).
            spec: The resolved clip-build spec.
            output_path: Destination MP4 path.

        Returns:
            The output duration in seconds.

        Raises:
            RenderError: If MoviePy is not installed or encoding fails.
        """
        try:
            (
                AudioFileClip,  # noqa: N806
                ColorClip,  # noqa: N806
                CompositeAudioClip,  # noqa: N806
                CompositeVideoClip,  # noqa: N806
                ImageClip,  # noqa: N806
                VideoFileClip,  # noqa: N806
            ) = _load_moviepy_classes()
        except ImportError as exc:  # pragma: no cover - moviepy always installed
            raise RenderError("moviepy is not installed.") from exc

        output_spec = spec
        spec = _compose_spec_for_encode(output_spec)
        if spec is not output_spec:
            logger.info(
                "Render step: fast internal canvas %dx%d -> output %dx%d.",
                spec.width,
                spec.height,
                output_spec.width,
                output_spec.height,
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        layers: list[object] = []
        slot_acquired = False
        try:
            self._raise_if_cancelled(cancel_event, output_path)
            active = _acquire_encode_slot()
            slot_acquired = True
            threads = _encode_thread_count()
            if active > 1:
                logger.info(
                    "Render step: %d concurrent encode(s); using %d thread(s) each.",
                    active,
                    threads,
                )
            logger.info("Render step: building background visuals…")
            jumpcuts = self._build_jumpcut_backgrounds(
                spec, plan.subtitles, image_clip=ImageClip, video_clip=VideoFileClip
            )
            self._raise_if_cancelled(cancel_event, output_path)
            if jumpcuts:
                logger.info("Render step: %d jump-cut scenes.", len(jumpcuts))
                # A solid base clip guarantees full-frame coverage behind the
                # jump-cut sequence (segments are centered and may letterbox).
                layers.append(
                    _solid_color_clip(
                        spec.width,
                        spec.height,
                        (15, 18, 28),
                        spec.duration,
                        image_clip=ImageClip,
                    )
                )
                layers.extend(jumpcuts)
            else:
                layers.extend(
                    self._build_background_layers(
                        spec,
                        color_clip=ColorClip,
                        image_clip=ImageClip,
                        video_clip=VideoFileClip,
                    )
                )
            self._raise_if_cancelled(cancel_event, output_path)
            if spec.branded_overlay_enabled:
                logger.info("Render step: branded news graphic package.")
                layers.append(
                    self._build_branded_news_overlay(spec, image_clip=ImageClip)
                )
            # Permanent bottom gradient (Kenh14-style) improves subtitle
            # readability regardless of background brightness.
            logger.info("Render step: bottom gradient overlay.")
            layers.append(
                self._build_bottom_gradient(spec, image_clip=ImageClip)
            )
            if spec.news_banner:
                logger.info("Render step: news banner.")
                layers.append(self._build_news_banner(spec, image_clip=ImageClip))
            if not spec.subtitles_enabled:
                logger.info('Render step: subtitle overlays disabled.')
            elif _should_render_word_timed_captions(spec, len(plan.word_windows)):
                logger.info(
                    "Render step: karaoke captions (%d words).",
                    len(plan.word_windows),
                )
                if spec.subtitle_style == "word_by_word":
                    layers.extend(
                        self._build_word_by_word_clips(
                            plan.word_windows, spec, image_clip=ImageClip
                        )
                    )
                else:
                    layers.extend(
                        self._build_karaoke_clips(
                            plan.word_windows, spec, image_clip=ImageClip
                        )
                    )
            else:
                if (
                    spec.karaoke_captions
                    and plan.word_windows
                    and len(plan.word_windows) > MAX_KARAOKE_WORDS
                    and str(spec.subtitle_style or "").strip().lower()
                    not in {"karaoke", "word_by_word"}
                ):
                    logger.info(
                        "Render step: %d words exceeds karaoke limit %d; using "
                        "per-cue subtitles for speed.",
                        len(plan.word_windows),
                        MAX_KARAOKE_WORDS,
                    )
                logger.info(
                    "Render step: subtitles (%d cues).", len(plan.subtitles)
                )
                layers.extend(
                    self._build_subtitle_clips(
                        plan.subtitles, spec, image_clip=ImageClip
                    )
                )
            if spec.headline and spec.headline_card:
                logger.info("Render step: headline card.")
                layers.append(self._build_headline_card(spec, image_clip=ImageClip))
            if spec.number_popups:
                logger.info(
                    "Render step: %d number popup(s).", len(spec.number_popups)
                )
                layers.extend(
                    self._build_number_popups(spec, image_clip=ImageClip)
                )
            if spec.lower_third:
                logger.info("Render step: lower-third.")
                layers.append(self._build_lower_third(spec, image_clip=ImageClip))
            if spec.progress_bar:
                logger.info("Render step: progress bar.")
                layers.extend(
                    self._build_progress_bar(spec, color_clip=ColorClip)
                )
            watermark_path = getattr(spec, "watermark_path", None) or self._watermark_path
            if spec.watermark and watermark_path:
                logger.info("Render step: watermark.")
                layers.append(
                    _with_position(
                        _resized(
                            _with_duration(ImageClip(watermark_path), spec.duration),
                            width=spec.width // 5,
                        ),
                        ("right", "top"),
                    )
                )

            logger.info("Render step: compositing %d layers…", len(layers))
            self._raise_if_cancelled(cancel_event, output_path)
            composite = CompositeVideoClip(layers, size=(spec.width, spec.height))
            composite = _with_duration(composite, spec.duration)
            audio = self._build_audio(
                spec, audio_clip=AudioFileClip, composite_audio=CompositeAudioClip
            )
            if audio is not None:
                composite = _with_audio(composite, audio)

            tail_clips = self._build_tail_video_clips(spec, video_clip=VideoFileClip)
            sequence: list[object] = [composite, *tail_clips]
            custom_intro = self._build_custom_media_clip(
                getattr(spec, "intro_path", None),
                getattr(spec, "intro_duration", None),
                spec,
                image_clip=ImageClip,
                video_clip=VideoFileClip,
            )
            custom_outro = self._build_custom_media_clip(
                getattr(spec, "outro_path", None),
                getattr(spec, "outro_duration", None),
                spec,
                image_clip=ImageClip,
                video_clip=VideoFileClip,
            )
            if custom_intro is not None:
                sequence.insert(0, custom_intro)
            if custom_outro is not None:
                sequence.append(custom_outro)
            if len(sequence) > 1:
                logger.info(
                    "Render step: concatenating custom media and %d tail video(s).",
                    len(tail_clips),
                )
                concatenate = _load_concatenate_videoclips()
                composite = concatenate(sequence, method="compose")

            logger.info(
                "Render step: encoding H.264/AAC %dx%d, %.1fs with %s…",
                spec.width,
                spec.height,
                spec.duration,
                self._encoder,
            )
            effective_preset = self._effective_encoder_preset(
                self._encoder,
                spec,
            )
            with _EncodeHeartbeat(
                duration=spec.duration,
                layer_count=len(layers),
                threads=threads,
            ):
                self._write_videofile(
                    composite,
                    output_path,
                    spec=spec,
                    output_spec=output_spec,
                    encoder=self._encoder,
                    preset=effective_preset,
                    threads=threads,
                    cancel_event=cancel_event,
                )
            self._raise_if_cancelled(cancel_event, output_path)
            logger.info("Render step: encode complete -> %s", output_path)
            return float(composite.duration or spec.duration)
        except OperationCancelledError:
            cleanup_partial_file(output_path)
            raise
        except RenderError:
            raise
        except Exception as exc:
            raise RenderError(f"MoviePy encode failed: {exc}") from exc
        finally:
            if slot_acquired:
                _release_encode_slot()

    def _build_custom_media_clip(
        self,
        path: str | None,
        duration: float | None,
        spec: ClipBuildSpec,
        *,
        image_clip: object,
        video_clip: object,
    ) -> object | None:
        """Load an optional account intro/outro and normalize it to the canvas."""
        if not path or not Path(path).is_file():
            return None
        try:
            suffix = Path(path).suffix.lower()
            if suffix in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
                clip = image_clip(path)  # type: ignore[operator]
                clip = _with_duration(clip, max(0.5, float(duration or 2.0)))
            else:
                clip = video_clip(path)  # type: ignore[operator]
                if duration and float(duration) > 0:
                    clip = _with_duration(
                        _subclip_video(clip, 0.0, float(duration)),
                        float(duration),
                    )
            clip = _crop_embedded_letterbox(clip)
            clip = _resize_clip_to_cover(clip, spec)
            return _with_position(clip, "center")
        except Exception as exc:  # pragma: no cover - defensive around user media
            logger.warning("Skipping optional custom media %s: %s", path, exc)
            return None

    def _effective_encoder_preset(
        self,
        encoder: str,
        spec: ClipBuildSpec,
    ) -> str:
        requested = spec.ffmpeg_preset or self._preset
        if gpu_encoder_family(encoder):
            return normalize_encoder_preset(encoder, requested)
        return _resolve_effective_preset(requested, spec.render_quality)

    def _write_videofile(
        self,
        composite: object,
        output_path: Path,
        *,
        spec: ClipBuildSpec,
        output_spec: ClipBuildSpec,
        encoder: str,
        preset: str,
        threads: int,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Write the composite with GPU→CPU fallback for delivery safety."""
        stop_watchdog = threading.Event()
        watchdog: threading.Thread | None = None
        if cancel_event is not None:

            def _watch_cancel() -> None:
                while not stop_watchdog.is_set():
                    if cancel_event.wait(0.1):
                        kill_owned_media_processes(grace_seconds=1)
                        cleanup_partial_file(output_path)
                        return

            watchdog = threading.Thread(
                target=_watch_cancel,
                name="moviepy-ffmpeg-cancel-watch",
                daemon=True,
            )
            watchdog.start()
        safe_fps = int(spec.fps) if getattr(spec, "fps", None) and int(spec.fps) > 0 else 30
        if getattr(composite, "fps", None) is None:
            try:
                composite.fps = safe_fps
            except Exception:
                pass
        try:
            composite.write_videofile(
                str(output_path),
                fps=safe_fps,
                codec=encoder,
                audio_codec="aac",
                preset=preset,
                threads=threads,
                audio_bitrate="192k",
                ffmpeg_params=self._encode_ffmpeg_params(
                    output_spec,
                    input_size=(spec.width, spec.height),
                    encoder=encoder,
                    preset=preset,
                ),
                logger=None,
            )
        except Exception as exc:
            self._raise_if_cancelled(cancel_event, output_path)
            if not gpu_encoder_family(encoder):
                raise
            logger.warning(
                "Render step: GPU encoder %s failed; retrying with libx264 (%s).",
                encoder,
                exc,
            )
            output_path.unlink(missing_ok=True)
            cpu_preset = self._effective_encoder_preset(CPU_ENCODER_FALLBACK, spec)
            composite.write_videofile(
                str(output_path),
                fps=safe_fps,
                codec=CPU_ENCODER_FALLBACK,
                audio_codec="aac",
                preset=cpu_preset,
                threads=threads,
                audio_bitrate="192k",
                ffmpeg_params=self._encode_ffmpeg_params(
                    output_spec,
                    input_size=(spec.width, spec.height),
                    encoder=CPU_ENCODER_FALLBACK,
                    preset=cpu_preset,
                ),
                logger=None,
            )
        finally:
            if watchdog is not None:
                stop_watchdog.set()
                watchdog.join(timeout=1)
        self._raise_if_cancelled(cancel_event, output_path)

    def _raise_if_cancelled(
        self,
        cancel_event: threading.Event | None,
        output_path: Path | None = None,
    ) -> None:
        if cancel_event is not None and cancel_event.is_set():
            cleanup_partial_file(output_path)
            raise OperationCancelledError("Render cancelled by user")

    def _encode_ffmpeg_params(
        self,
        spec: ClipBuildSpec,
        *,
        input_size: tuple[int, int] | None = None,
        encoder: str = CPU_ENCODER_FALLBACK,
        preset: str | None = None,
    ) -> list[str]:
        """Return explicit FFmpeg quality params for TikTok/Reels outputs.

        Draft/balanced renders use capped-CRF (constant quality with a bitrate
        ceiling) for speed. High delivery renders add a bitrate floor so static
        1080p news clips do not underflow into visibly thin files after upload.
        """
        if gpu_encoder_family(encoder):
            params = _without_ffmpeg_option(
                video_encoder_quality_args(
                    encoder,
                    spec.render_crf or self._crf,
                    preset or spec.ffmpeg_preset or self._preset,
                ),
                "-preset",
            )
        else:
            params = ["-crf", str(spec.render_crf or self._crf)]
        bitrate = _normalize_bitrate(spec.render_bitrate)
        if bitrate:
            if str(spec.render_quality or "").strip().lower() == "high":
                params.extend(
                    [
                        "-b:v",
                        bitrate,
                        "-minrate",
                        _scale_bitrate(bitrate, 0.5),
                    ]
                )
            params.extend(
                [
                    "-maxrate",
                    bitrate,
                    "-bufsize",
                    _scale_bitrate(bitrate, 2.0),
                ]
            )
        if input_size is not None and tuple(input_size) != (spec.width, spec.height):
            params.extend(
                [
                    "-vf",
                    f"scale={spec.width}:{spec.height}:flags=bicubic,setsar=1",
                ]
            )
        params.extend(
            [
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
            ]
        )
        if not gpu_encoder_family(encoder):
            params.extend(
                [
                # Minimal x264 overhead for fast short-form news renders:
                # - rc-lookahead=10: halved from 20, less CPU buffering
                # - ref=1: single reference frame (ultrafast default, explicit)
                # - bframes=0: no B-frames, faster encode for still-image content
                # - tune=stillimage: optimizes for still/slideshow content
                "-x264-params",
                "rc-lookahead=10:ref=1:bframes=0",
                "-tune",
                "stillimage",
                ]
            )
        return params

    def _build_background_layers(
        self,
        spec: ClipBuildSpec,
        *,
        color_clip: object,
        image_clip: object,
        video_clip: object,
    ) -> list[object]:
        """Build one or more full-duration background layers."""
        if (
            spec.background is None
            or not spec.blur_background
            or spec.image_fit_mode != "fit_blur"
        ):
            return [
                self._build_background(
                    spec,
                    color_clip=color_clip,
                    image_clip=image_clip,
                    video_clip=video_clip,
                )
            ]
        path = spec.background
        if _is_video_file(path):
            base = _with_duration(video_clip(path), spec.duration)  # type: ignore[operator]
            foreground = _with_duration(video_clip(path), spec.duration)  # type: ignore[operator]
            base = _crop_embedded_letterbox(base)
            foreground = _crop_embedded_letterbox(foreground)
            base_is_preblurred = False
        else:
            combined = _build_static_fit_blur_scene_clip(
                path, spec, image_clip=image_clip, duration=spec.duration
            )
            if combined is not None:
                return [
                    _apply_still_image_motion(
                        combined,
                        spec,
                        index=0,
                        duration=spec.duration,
                        visual_path=path,
                    )
                ]
            base = _build_static_blur_fill_clip(
                path, spec, image_clip=image_clip, duration=spec.duration
            )
            base_is_preblurred = base is not None
            if base is None:
                base = _with_duration(image_clip(path), spec.duration)  # type: ignore[operator]
                base = _crop_embedded_letterbox(base)
            foreground = _with_duration(image_clip(path), spec.duration)  # type: ignore[operator]
            foreground = _crop_embedded_letterbox(foreground)
        if not base_is_preblurred:
            base = _image_transformed(
                _with_position(_resize_clip_to_cover(base, spec), "center"),
                _blur_frame,
            )
        foreground = _resize_clip_to_fit(foreground, spec)
        if not _is_video_file(path):
            foreground = _apply_still_image_motion(
                foreground,
                spec,
                index=0,
                duration=spec.duration,
                visual_path=path,
            )
        else:
            foreground = _with_position(foreground, "center")
        return [base, foreground]

    def _build_background(
        self,
        spec: ClipBuildSpec,
        *,
        color_clip: object,
        image_clip: object,
        video_clip: object,
    ) -> object:
        """Build the background clip sized to fill the 9:16 frame.

        Args:
            spec: The resolved clip-build spec.
            color_clip: MoviePy ``ColorClip`` class.
            image_clip: MoviePy ``ImageClip`` class.
            video_clip: MoviePy ``VideoFileClip`` class.

        Returns:
            The background MoviePy clip.
        """
        size = (spec.width, spec.height)
        if spec.background is None:
            return _solid_color_clip(
                size[0],
                size[1],
                (15, 18, 28),
                spec.duration,
                image_clip=image_clip,
            )
        path = spec.background
        if _is_video_file(path):
            clip = _with_duration(video_clip(path), spec.duration)  # type: ignore[operator]
            clip = _crop_embedded_letterbox(clip)
            clip = (
                _resize_clip_to_cover(clip, spec)
                if spec.image_fit_mode == "cover_crop"
                else _resize_clip_to_fit(clip, spec)
            )
            return _with_position(clip, "center")
        clip = _with_duration(image_clip(path), spec.duration)  # type: ignore[operator]
        clip = _crop_embedded_letterbox(clip)
        clip = (
            _resize_clip_to_cover(clip, spec)
            if spec.image_fit_mode == "cover_crop"
            else _resize_clip_to_fit(clip, spec)
        )
        return _apply_still_image_motion(
            clip,
            spec,
            index=0,
            duration=spec.duration,
            visual_path=path,
        )

    def _build_jumpcut_backgrounds(
        self,
        spec: ClipBuildSpec,
        subtitles: list[SubtitleCue],
        *,
        image_clip: object,
        video_clip: object,
        min_segment_seconds: float | None = None,
    ) -> list[object]:
        """Build a sequence of background clips cut on the narration rhythm.

        Each :class:`VisualSegment` becomes one timed background clip (image or
        video), scaled to fill the frame, with Ken Burns motion applied to still
        images. A single still can be repeated as several reframed scenes so a
        sparse story does not become one long static background.

        Args:
            spec: The resolved clip-build spec (carries the usable visuals).
            subtitles: The timed subtitle cues providing cut points.
            image_clip: MoviePy ``ImageClip`` class.
            video_clip: MoviePy ``VideoFileClip`` class.
            min_segment_seconds: Optional minimum scene length before a cut.
                Defaults to the render-service default (calmer pacing).

        Returns:
            An ordered list of timed background clips (possibly empty).
        """
        if len(spec.visuals) < 2 and not (
            spec.visuals
            and _single_still_reframes_enabled(spec.visuals[0], spec.duration, spec)
        ):
            return []
        explicit_min_segment = min_segment_seconds is not None
        if explicit_min_segment:
            min_seg = min_segment_seconds
        elif spec.scene_cut_seconds > 0:
            min_seg = spec.scene_cut_seconds
        else:
            min_seg = max(2.5, min(4.5, spec.duration / 14.0))
        min_seg = max(0.5, min_seg)
        if not explicit_min_segment:
            if spec.use_all_visuals_before_repeat:
                min_seg = max(1.8, min(min_seg, 4.5))
            else:
                min_seg = max(6.0, min_seg)
        if (
            spec.blur_background
            and spec.image_fit_mode == "fit_blur"
            and spec.duration > 0
            and not spec.use_all_visuals_before_repeat
        ):
            min_seg = max(min_seg, spec.duration / MAX_FIT_BLUR_SCENES)
        segments = _build_visual_segments_for_spec(
            spec,
            subtitles,
            min_seg,
            max_segment_seconds=(6.5 if spec.use_all_visuals_before_repeat else None),
        )
        # Motion is applied after each still is fit/cropped so the final resize
        # step cannot cancel it out. Slide-only motion stays cheap on larger
        # jump-cut sequences while zoom can still be disabled from settings.
        animate = _image_motion_enabled(spec)
        blur_fill_clips = (
            self._build_blur_fill_jumpcut_layers(
                segments,
                spec,
                image_clip=image_clip,
                video_clip=video_clip,
                animate=animate,
            )
            if spec.blur_background and spec.image_fit_mode == "fit_blur"
            else []
        )
        if blur_fill_clips:
            return blur_fill_clips
        clips: list[object] = []
        for index, segment in enumerate(segments):
            seg_duration = max(segment.end - segment.start, 0.05)
            transition = _scene_crossfade_seconds(segment.start, seg_duration, spec)
            clip_duration = seg_duration + transition
            if _is_video_file(segment.visual):
                clip = video_clip(segment.visual)  # type: ignore[operator]
                clip = _with_duration(clip, clip_duration)
                clip = _crop_embedded_letterbox(clip)
                clip = _resized(clip, height=spec.height)
                clip = _with_position(clip, "center")
            else:
                clip = image_clip(segment.visual)  # type: ignore[operator]
                clip = _with_duration(clip, clip_duration)
                clip = _crop_embedded_letterbox(clip)
                clip = _resized(clip, height=spec.height)
                clip = (
                    _apply_still_image_motion(
                        clip,
                        spec,
                        index=index,
                        duration=clip_duration,
                        visual_path=segment.visual,
                    )
                    if animate
                    else _with_position(clip, "center")
                )
            clips.append(_with_scene_start(clip, segment.start, transition, spec.transition))
        return clips

    def _build_blur_fill_jumpcut_layers(
        self,
        segments: list[VisualSegment],
        spec: ClipBuildSpec,
        *,
        image_clip: object,
        video_clip: object,
        animate: bool,
    ) -> list[object]:
        '''Build blur-filled scene pairs for non-9:16 source media.

        The opening scene (index 0 — the intro/thumb image) is always shown
        full-frame (cover-crop, no blur) so the first thing viewers see fills
        the screen. Every later scene keeps the blurred fill behind fitted
        foreground media when blur is enabled.
        '''
        clips: list[object] = []
        for index, segment in enumerate(segments):
            seg_duration = max(segment.end - segment.start, 0.05)
            transition = _scene_crossfade_seconds(segment.start, seg_duration, spec)
            clip_duration = seg_duration + transition
            # Opening scene fills the frame for native portrait/person photos;
            # screenshots and very wide sources preserve all content over blur.
            if index == 0 and not _scene_prefers_fit_blur(index, segment.visual, spec):
                clips.append(
                    _with_scene_start(
                        self._build_cover_scene_clip(
                            segment,
                            spec,
                            clip_duration,
                            index=index,
                            image_clip=image_clip,
                            video_clip=video_clip,
                            animate=animate,
                        ),
                        segment.start,
                        transition,
                        spec.transition,
                    )
                )
                continue
            if not _scene_prefers_fit_blur(index, segment.visual, spec):
                clips.append(
                    _with_scene_start(
                        self._build_cover_scene_clip(
                            segment,
                            spec,
                            clip_duration,
                            index=index,
                            image_clip=image_clip,
                            video_clip=video_clip,
                            animate=animate,
                        ),
                        segment.start,
                        transition,
                        spec.transition,
                    )
                )
                continue
            if _is_video_file(segment.visual):
                base = _with_duration(video_clip(segment.visual), clip_duration)  # type: ignore[operator]
                foreground = _with_duration(video_clip(segment.visual), clip_duration)  # type: ignore[operator]
                base = _crop_embedded_letterbox(base)
                foreground = _crop_embedded_letterbox(foreground)
                base_is_preblurred = False
            else:
                combined = _build_static_fit_blur_scene_clip(
                    segment.visual,
                    spec,
                    image_clip=image_clip,
                    duration=clip_duration,
                )
                if combined is not None:
                    scene = combined
                    if animate:
                        scene = _apply_still_image_motion(
                            scene,
                            spec,
                            index=index,
                            duration=clip_duration,
                            visual_path=segment.visual,
                        )
                    clips.append(_with_scene_start(scene, segment.start, transition, spec.transition))
                    continue
                base = _build_static_blur_fill_clip(
                    segment.visual,
                    spec,
                    image_clip=image_clip,
                    duration=clip_duration,
                )
                base_is_preblurred = base is not None
                if base is None:
                    base = _with_duration(image_clip(segment.visual), clip_duration)  # type: ignore[operator]
                    base = _crop_embedded_letterbox(base)
                foreground = _with_duration(image_clip(segment.visual), clip_duration)  # type: ignore[operator]
                foreground = _crop_embedded_letterbox(foreground)
            if not base_is_preblurred:
                base = _image_transformed(
                    _with_position(_resize_clip_to_cover(base, spec), 'center'),
                    _blur_frame,
                )
            foreground = _resize_clip_to_fit(foreground, spec)
            if not _is_video_file(segment.visual) and animate:
                foreground = _apply_still_image_motion(
                    foreground,
                    spec,
                    index=index,
                    duration=clip_duration,
                    visual_path=segment.visual,
                )
            else:
                foreground = _with_position(foreground, 'center')
            clips.append(_with_scene_start(base, segment.start, transition, spec.transition))
            clips.append(_with_scene_start(foreground, segment.start, transition, spec.transition))
        return clips

    def _build_cover_scene_clip(
        self,
        segment: VisualSegment,
        spec: ClipBuildSpec,
        seg_duration: float,
        *,
        index: int,
        image_clip: object,
        video_clip: object,
        animate: bool,
    ) -> object:
        '''Build one full-frame (cover-crop) scene clip with no blur fill.'''
        if _is_video_file(segment.visual):
            clip = _with_duration(video_clip(segment.visual), seg_duration)  # type: ignore[operator]
            clip = _crop_embedded_letterbox(clip)
            return _with_position(_resize_clip_to_cover(clip, spec), 'center')
        visual_uses_fit_blur = _visual_prefers_fit_blur(segment.visual, spec)
        if visual_uses_fit_blur:
            combined = _build_static_fit_blur_scene_clip(
                segment.visual,
                spec,
                image_clip=image_clip,
                duration=seg_duration,
            )
            if combined is not None:
                return combined
        clip = _with_duration(image_clip(segment.visual), seg_duration)  # type: ignore[operator]
        clip = _crop_embedded_letterbox(clip)
        clip = (
            _resize_clip_to_fit(clip, spec)
            if visual_uses_fit_blur
            else _resize_clip_to_cover(clip, spec)
        )
        if animate:
            return _apply_still_image_motion(
                clip,
                spec,
                index=index,
                duration=seg_duration,
                visual_path=segment.visual,
            )
        return _with_position(clip, 'center')

    def _build_subtitle_clips(
        self, subtitles: list[SubtitleCue], spec: ClipBuildSpec, *, image_clip: object
    ) -> list[object]:
        """Build timed subtitle image clips positioned in the lower third.

        Args:
            subtitles: The timed subtitle cues.
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A list of positioned, timed subtitle clips.
        """
        clips: list[object] = []
        stroke_width = max(0, int(spec.subtitle_stroke_width)) if spec.subtitle_stroke else 0
        stroke_fill = (0, 0, 0, 255) if stroke_width > 0 else None
        background = (0, 0, 0, 120) if spec.subtitle_box else (0, 0, 0, 0)
        intro_end = _caption_intro_hold_for_subtitles(spec, subtitles)
        for cue in subtitles:
            if cue.end <= intro_end:
                continue
            start = max(cue.start, intro_end)
            image = _render_text_image(
                cue.text,
                width=int(spec.width * 0.92),
                font_size=spec.subtitle_font_size,
                align="center",
                fill=_parse_hex_color(spec.subtitle_color, (255, 255, 255, 255)),
                stroke_fill=stroke_fill,
                stroke_width=stroke_width,
                padding=20,
                background=background,
                max_lines=spec.subtitle_max_lines,
                shadow=spec.subtitle_shadow,
                requested_font=spec.font_family,
            )
            clip = image_clip(image)  # type: ignore[operator]
            clip = _with_start(clip, start)
            clip = _with_end(clip, cue.end)
            clip = _with_position(clip, ("center", _subtitle_y(spec)))
            clips.append(clip)
        return clips

    def _build_karaoke_clips(
        self, word_windows: list[WordWindow], spec: ClipBuildSpec, *, image_clip: object
    ) -> list[object]:
        """Build per-cue karaoke caption clips with a moving word highlight.

        For each subtitle cue, one image clip is produced per word window: the
        whole cue line is drawn, with the current word painted in an accent
        color. The clips are timed to each word window so the highlight advances
        with the narration — the short-news "word-by-word" caption look,
        rendered entirely with Pillow (no paid service).

        Args:
            word_windows: Flat list of :class:`WordWindow` in reading order.
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A list of positioned, timed caption clips.
        """
        # Group word windows by their parent cue, preserving order.
        cues: dict[int, list[WordWindow]] = {}
        intro_end = _caption_intro_hold_for_words(spec, word_windows)
        for window in word_windows:
            if window.end <= intro_end:
                continue
            cues.setdefault(window.cue_index, []).append(window)

        clips: list[object] = []
        font_size = spec.subtitle_font_size
        base_fill = _parse_hex_color(spec.subtitle_color, (255, 255, 255, 255))
        active_fill = (
            _parse_hex_color(spec.subtitle_highlight_color, (255, 214, 10, 255))
            if spec.subtitle_highlight_current_word
            else base_fill
        )
        stroke_width = max(0, int(spec.subtitle_stroke_width)) if spec.subtitle_stroke else 0
        stroke_fill = (0, 0, 0, 255) if stroke_width > 0 else None
        background = (0, 0, 0, 120) if spec.subtitle_box else (0, 0, 0, 0)
        for windows in cues.values():
            words = [w.text for w in windows]
            for active, window in enumerate(windows):
                image = _render_highlight_image(
                    words,
                    active_index=active,
                    width=int(spec.width * 0.92),
                    font_size=font_size,
                    base_fill=base_fill,
                    active_fill=active_fill,
                    stroke_fill=stroke_fill,
                    stroke_width=stroke_width,
                    padding=20,
                    background=background,
                    max_lines=spec.subtitle_max_lines,
                    shadow=spec.subtitle_shadow,
                    requested_font=spec.font_family,
                )
                clip = image_clip(image)  # type: ignore[operator]
                clip = _with_start(clip, max(window.start, intro_end))
                clip = _with_end(clip, window.end)
                clip = _with_position(clip, ("center", _subtitle_y(spec)))
                clips.append(clip)
        return clips

    def _build_word_by_word_clips(
        self, word_windows: list[WordWindow], spec: ClipBuildSpec, *, image_clip: object
    ) -> list[object]:
        """Build phrase-context clips that advance one highlighted word at a time."""
        return self._build_karaoke_clips(word_windows, spec, image_clip=image_clip)

    def _build_branded_news_overlay(
        self, spec: ClipBuildSpec, *, image_clip: object
    ) -> object:
        """Build a branded news graphic package overlay for the whole video."""
        if spec.branded_overlay_style == "brand_bug":
            image = _render_brand_bug_image(
                label=spec.branded_overlay_label,
                width=max(104, int(spec.width * 0.13)),
                accent_color=_parse_hex_color(
                    spec.branded_overlay_color,
                    (16, 166, 106, 255),
                )[:3],
            )
            image_width = int(getattr(image, "shape", (0, 0))[1] or int(spec.width * 0.13))
            return _with_position(
                _with_duration(image_clip(image), spec.duration),  # type: ignore[operator]
                (
                    spec.width - image_width - int(spec.width * 0.035),
                    int(spec.height * 0.035),
                ),
            )
        image = _render_branded_news_overlay_image(
            headline=spec.headline.strip(),
            label=spec.branded_overlay_label,
            width=spec.width,
            height=spec.height,
            accent_color=_parse_hex_color(
                spec.branded_overlay_color,
                (16, 166, 106, 255),
            )[:3],
            style=spec.branded_overlay_style,
            show_date_badge=spec.branded_overlay_date_badge,
            show_map_background=spec.branded_overlay_map_background,
        )
        return _with_position(
            _with_duration(image_clip(image), spec.opening_overlay_end),  # type: ignore[operator]
            ("center", "center"),
        )

    def _build_news_banner(self, spec: ClipBuildSpec, *, image_clip: object) -> object:
        """Build a sleek major-media Sticky Top Broadcast Banner shown after the opener."""
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont

        headline = " ".join(_normalize_draw_text(spec.headline.strip() or spec.style_profile.banner_label).split())
        headline = _clip_text(headline, max(84, int(spec.banner_max_chars or 84))).upper()
        accent = _parse_hex_color(
            spec.banner_color,
            (*spec.style_profile.accent_color, 255),
        )[:3]
        label = _normalize_draw_text(spec.branded_overlay_label or spec.style_profile.banner_label or "TIN NÓNG 24H").strip().upper()[:20]

        card_w = int(spec.width * 0.92)
        pad_x = max(18, card_w // 32)
        pad_y = max(14, card_w // 42)
        stripe_w = max(6, card_w // 100)
        radius = max(16, card_w // 36)

        probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        pill_font = _load_font(max(16, card_w // 34), image_font=ImageFont)
        title_size = max(24, min(32, card_w // 21))
        title_font = _load_font(title_size, image_font=ImageFont)

        text_x = pad_x + stripe_w + 12
        max_tw = max(80, card_w - text_x - pad_x)
        lines: list[str] = []
        line_h = title_size + 4
        for _ in range(6):
            title_font = _load_font(title_size, image_font=ImageFont)
            lines = _wrap_text(headline, max_tw, draw=probe, font=title_font)[:2]
            line_h = _text_bbox("Ay", draw=probe, font=title_font, stroke_width=0)[1]
            if len(_wrap_text(headline, max_tw, draw=probe, font=title_font)) <= 2 or title_size <= 20:
                break
            title_size -= 2

        pw, ph, *_ = _text_bbox(label, draw=probe, font=pill_font, stroke_width=0)
        pill_h = ph + 10
        pill_w = pw + 28
        line_gap = 6
        card_h = pad_y * 2 + pill_h + 10 + line_h * max(1, len(lines)) + line_gap * max(0, len(lines) - 1)

        img = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Sleek dark frosted broadcast card with hairline highlight border
        draw.rounded_rectangle((0, 0, card_w - 1, card_h - 1), radius=radius, fill=(12, 14, 22, 222), outline=(255, 255, 255, 42), width=1)
        # Brand accent vertical stripe on left
        draw.rounded_rectangle((pad_x // 2, pad_y, pad_x // 2 + stripe_w, card_h - pad_y), radius=3, fill=(*accent, 255))
        # Live accent pill with pulsing-style red/white dot
        draw.rounded_rectangle((text_x, pad_y, text_x + pill_w, pad_y + pill_h), radius=pill_h // 2, fill=(*accent, 245))
        dot_r = max(3, pill_h // 6)
        dot_cy = pad_y + pill_h // 2
        draw.ellipse((text_x + 9, dot_cy - dot_r, text_x + 9 + dot_r * 2, dot_cy + dot_r), fill=(255, 255, 255, 255))
        draw.text((text_x + 9 + dot_r * 2 + 6, pad_y + 4), label, font=pill_font, fill=(255, 255, 255, 255))

        y = pad_y + pill_h + 10
        for line in lines:
            draw.text((text_x, y), line, font=title_font, fill=(255, 255, 255, 250))
            y += line_h + line_gap

        clip = image_clip(np.array(img))  # type: ignore[operator]
        start_at = max(0.0, float(spec.opening_overlay_end or 0.0)) if (spec.headline_card or spec.branded_overlay_enabled) else 0.0
        if start_at > 0.0 and start_at < spec.duration - 0.5:
            clip = _with_start(clip, start_at)
            clip = _with_end(clip, spec.duration)
        else:
            clip = _with_duration(clip, spec.duration)
        return _with_position(clip, ("center", int(spec.height * 0.075)))

    def _build_headline_card(self, spec: ClipBuildSpec, *, image_clip: object) -> object:
        """Build a Kenh14-style full-width opening headline card.

        Kenh14's opening uses a bold gradient bar at the bottom with large
        headline text, a small category pill, and the brand accent color.
        Positioned to cover the lower portion of the frame during the hook
        window, then disappears to reveal captions.

        Args:
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A positioned, time-limited headline-card clip.
        """
        image = _render_kenh14_headline_card(
            spec.headline.strip(),
            label=spec.style_profile.banner_label,
            width=spec.width,
            height=int(spec.height * OPENING_HEADLINE_PANEL_RATIO),
            accent_color=spec.style_profile.accent_color,
            source_text=spec.lower_third,
        )
        hook_end = spec.opening_overlay_end
        clip = image_clip(image)  # type: ignore[operator]
        clip = _with_start(clip, 0.0)
        clip = _with_end(clip, hook_end)
        panel_height = int(spec.height * OPENING_HEADLINE_PANEL_RATIO)
        return _with_position(clip, ("center", spec.height - panel_height))

    def _build_hook_overlay(self, spec: ClipBuildSpec, *, image_clip: object) -> object:
        """Build a large centered headline shown only in the opening seconds.

        Kenh14-style: bold white text with thick stroke centered in the upper
        middle area of the frame, immediately grabbing attention. Only visible
        for the hook window (~3s).

        Args:
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A positioned, time-limited hook clip.
        """
        image = _render_text_image(
            spec.headline.strip(),
            width=int(spec.width * 0.88),
            font_size=max(48, spec.width // 12),
            align="center",
            fill=(255, 255, 255, 255),
            stroke_fill=(0, 0, 0, 255),
            stroke_width=4,
            padding=28,
            background=(0, 0, 0, 0),
            shadow=True,
        )
        hook_end = spec.opening_overlay_end
        clip = image_clip(image)  # type: ignore[operator]
        clip = _with_start(clip, 0.0)
        clip = _with_end(clip, hook_end)
        return _with_position(clip, ("center", int(spec.height * 0.35)))

    def _build_number_popups(
        self, spec: ClipBuildSpec, *, image_clip: object
    ) -> list[object]:
        """Build bold number callout clips timed to when each figure is spoken.

        Each :class:`NumberPopup` becomes a large, accent-colored figure shown
        in the upper-middle of the frame for its window, emphasizing key numbers
        (years, areas, percentages) the way short-form news channels do. Drawn
        with Pillow; positioned to avoid the banner (top) and captions (lower).

        Args:
            spec: The resolved clip-build spec (carries the popups).
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A list of positioned, timed popup clips.
        """
        clips: list[object] = []
        accent = spec.style_profile.accent_color
        for popup in spec.number_popups:
            image = _render_text_image(
                popup.text,
                width=int(spec.width * 0.8),
                font_size=max(64, spec.width // 8),
                align="center",
                fill=(*accent, 255),
                stroke_fill=(0, 0, 0, 255),
                stroke_width=6,
                padding=18,
            )
            clip = image_clip(image)  # type: ignore[operator]
            clip = _with_start(clip, popup.start)
            clip = _with_end(clip, popup.end)
            clip = _with_position(clip, ("center", int(spec.height * 0.30)))
            clips.append(clip)
        return clips

    def _build_progress_bar(
        self, spec: ClipBuildSpec, *, color_clip: object
    ) -> list[object]:
        """Build a thin progress bar that grows across the bottom of the frame.

        Approximated with a handful of stepped ``ColorClip`` segments (no
        per-frame callback needed) so it stays cheap and backend-agnostic.

        Args:
            spec: The resolved clip-build spec.
            color_clip: MoviePy ``ColorClip`` class.

        Returns:
            A list of timed bar segments composited at the bottom edge.
        """
        bar_height = max(4, spec.height // 240)
        steps = 24
        segments: list[object] = []
        for step in range(1, steps + 1):
            width = max(1, int(spec.width * step / steps))
            start = spec.duration * (step - 1) / steps
            end = spec.duration * step / steps
            segment = color_clip(size=(width, bar_height), color=(255, 214, 10))  # type: ignore[operator]
            segment = _with_start(segment, round(start, 3))
            segment = _with_end(segment, round(end, 3))
            segment = _with_position(segment, ("left", spec.height - bar_height))
            segments.append(segment)
        return segments

    def _build_bottom_gradient(
        self, spec: ClipBuildSpec, *, image_clip: object
    ) -> object:
        """Build a permanent bottom-to-transparent gradient (Kenh14-style).

        A dark gradient covering the lower ~40% of the frame ensures subtitle
        text remains readable regardless of the background image brightness.
        This is a key visual element of professional news TikTok channels like
        Kenh14: it anchors the captions and provides consistent readability.

        Args:
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A positioned, full-duration gradient clip.
        """
        try:
            import numpy as np
        except ImportError as exc:  # pragma: no cover
            raise RenderError("numpy is required.") from exc

        # Gradient covers bottom 45% of the frame for good caption contrast.
        gradient_height = int(spec.height * 0.45)
        # Build the gradient using numpy vectorized ops (fast, no pixel loop).
        alpha_col = np.linspace(0, 1, gradient_height, dtype=np.float32) ** 2 * 180
        alpha_layer = np.tile(alpha_col[:, np.newaxis], (1, spec.width)).astype(np.uint8)
        arr = np.zeros((gradient_height, spec.width, 4), dtype=np.uint8)
        arr[:, :, 3] = alpha_layer  # Only alpha channel; RGB stays 0 (black).

        clip = image_clip(arr)  # type: ignore[operator]
        clip = _with_duration(clip, spec.duration)
        clip = _with_position(clip, ("center", spec.height - gradient_height))
        return clip

    def _build_lower_third(self, spec: ClipBuildSpec, *, image_clip: object) -> object:
        """Build the lower-third (source + datetime) image clip.

        Args:
            spec: The resolved clip-build spec.
            image_clip: MoviePy ``ImageClip`` class.

        Returns:
            A positioned, full-duration lower-third clip.
        """
        image = _render_text_image(
            spec.lower_third,
            width=int(
                spec.width
                * (0.48 if spec.source_bar_position in {"top", "top_left"} else 0.9)
            ),
            font_size=spec.source_bar_font_size,
            align="left",
            fill=(255, 255, 255, 255),
            stroke_fill=(0, 0, 0, 170) if spec.source_bar_opacity <= 0.01 else None,
            stroke_width=1 if spec.source_bar_opacity <= 0.01 else 0,
            padding=16,
            background=(0, 0, 0, int(255 * spec.source_bar_opacity)),
            max_lines=1,
            shadow=spec.source_bar_opacity <= 0.01,
        )
        if spec.source_bar_position in {"top", "top_left"}:
            position: object = (int(spec.width * 0.035), int(spec.height * 0.035))
        else:
            position = ("center", int(spec.height * 0.88))
        return _with_position(
            _with_duration(image_clip(image), spec.duration),  # type: ignore[operator]
            position,
        )

    def _build_tail_video_clips(
        self, spec: ClipBuildSpec, *, video_clip: object
    ) -> list[object]:
        """Prepare full-length source clips appended after the narrated body.

        Each clip plays in full (its own audio kept) and is scaled to cover
        the output frame, so a source video is shown to the end at the tail
        rather than sliced into a short mid-timeline segment.
        """
        clips: list[object] = []
        for path in getattr(spec, "tail_videos", []) or []:
            if not path or not _is_video_file(path):
                continue
            try:
                clip = video_clip(path)  # type: ignore[operator]
                clip = _crop_embedded_letterbox(clip)
                clip = _resize_clip_to_cover(clip, spec)
                clip = _with_position(clip, "center")
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Skipping tail video %s: %s", path, exc)
                continue
            clips.append(clip)
        return clips

    def _build_audio(
        self,
        spec: ClipBuildSpec,
        *,
        audio_clip: object,
        composite_audio: object,
        sfx_clip_factory: SfxClipFactory | None = None,
    ) -> object | None:
        """Build the audio mix from the voice (and optional background music).

        Args:
            spec: The resolved clip-build spec.
            audio_clip: MoviePy ``AudioFileClip`` class.
            composite_audio: MoviePy ``CompositeAudioClip`` class.

        Returns:
            The composited audio clip, or None when there are no audio tracks.
        """
        tracks = _usable_audio_tracks(spec.audio_tracks)
        layers: list[object] = []

        if not tracks:
            layers.extend(self._build_sfx_layers(spec, sfx_clip_factory=sfx_clip_factory))
            if not layers:
                return None
            return _audio_fadeout(composite_audio(layers), AUDIO_FADE_OUT_SECONDS)  # type: ignore[operator]

        # The first track is always the narration (voice); any following track
        # is background music that must duck under the voice.
        voice = audio_clip(tracks[0])  # type: ignore[operator]
        voice = _audio_volume(voice, _db_to_volume_factor(spec.voice_volume_db))
        voice_start = max(0.0, float(getattr(spec, "audio_start_seconds", 0.0) or 0.0))
        voice_duration = float(getattr(voice, "duration", 0.0) or spec.duration)
        max_voice_duration = max(0.0, float(spec.duration or 0.0) - voice_start)
        if voice_duration > max_voice_duration > 0:
            voice = _audio_subclip(voice, 0.0, max_voice_duration)
            voice_duration = float(max_voice_duration)
        if voice_start > 0.0:
            voice = _with_start(voice, voice_start)
        layers.append(voice)
        for music_path in tracks[1:]:
            music = audio_clip(music_path)  # type: ignore[operator]
            music_duration = float(getattr(music, "duration", 0.0) or 0.0)
            # Clamp music to the narration so the mix never runs past the voice.
            if music_duration > voice_duration > 0:
                music = _audio_subclip(music, 0.0, voice_duration)
            music_db = spec.music_volume_db if spec.audio_ducking else 0
            music = _audio_volume(music, _db_to_volume_factor(music_db))
            music = _audio_fadein(music, MUSIC_FADE_IN_SECONDS)
            music = _audio_fadeout(music, MUSIC_FADE_OUT_SECONDS)
            layers.append(music)
        layers.extend(self._build_sfx_layers(spec, sfx_clip_factory=sfx_clip_factory))
        if len(layers) == 1 and voice_start <= 0.0:
            result: object = voice
        else:
            result = composite_audio(layers)  # type: ignore[operator]
        # A short tail fade avoids an abrupt audio cut at the end of the clip.
        result = _audio_fadeout(result, AUDIO_FADE_OUT_SECONDS)
        return result

    def _build_sfx_layers(
        self,
        spec: ClipBuildSpec,
        *,
        sfx_clip_factory: SfxClipFactory | None = None,
    ) -> list[object]:
        """Build timed procedural SFX layers from the render contract."""
        factory = sfx_clip_factory or _procedural_sfx_clip
        layers: list[object] = []
        for name, start, duration in _build_sfx_timeline(spec):
            clip = factory(name, duration)
            if clip is None:
                continue
            clip = _with_start(clip, start)
            clip = _audio_volume(clip, _db_to_volume_factor(spec.sfx_volume_db))
            clip = _audio_fadeout(clip, min(0.06, duration / 2.0))
            layers.append(clip)
        return layers

    async def grab_frame(
        self, video_path: Path, time_sec: float, out_path: Path
    ) -> None:
        """Grab a single frame at ``time_sec`` into ``out_path``.

        Args:
            video_path: The source video file.
            time_sec: The timestamp to grab.
            out_path: The destination image path.

        Raises:
            RenderError: If MoviePy is unavailable or the grab fails.
        """
        await asyncio.to_thread(self._grab_frame_sync, video_path, time_sec, out_path)

    def _grab_frame_sync(
        self, video_path: Path, time_sec: float, out_path: Path
    ) -> None:
        """Grab a frame synchronously via MoviePy (blocking).

        Args:
            video_path: The source video file.
            time_sec: The timestamp to grab.
            out_path: The destination image path.

        Raises:
            RenderError: If MoviePy is unavailable or the grab fails.
        """
        try:
            VideoFileClip = _load_moviepy_classes()[-1]  # noqa: N806
        except ImportError as exc:  # pragma: no cover - moviepy always installed
            raise RenderError("moviepy is not installed.") from exc
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with VideoFileClip(str(video_path)) as clip:
                grab_at = min(time_sec, max(float(clip.duration) - 0.05, 0.0))
                clip.save_frame(str(out_path), t=grab_at)
        except Exception as exc:
            raise RenderError(f"Thumbnail grab failed: {exc}") from exc

    async def probe_valid(self, path: Path) -> bool:
        """Return whether ``path`` is a valid media file with a video stream.

        Runs ``ffprobe`` and checks for at least one video stream. A missing
        ffprobe binary or a non-zero exit is treated as invalid.

        Args:
            path: The media file to validate.

        Returns:
            True if ffprobe reports a video stream, False otherwise.
        """
        if not path.exists() or path.stat().st_size == 0:
            return False
        if shutil.which(self._ffprobe) is None:  # pragma: no cover - env dependent
            raise RenderError(f"ffprobe not found: {self._ffprobe}")
        args = [
            self._ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
        proc = await asyncio.to_thread(
            subprocess.run,
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            return False
        return "video" in proc.stdout.decode(errors="ignore")


def _is_video_file(path: str) -> bool:
    """Return whether a path looks like a video file by extension.

    Args:
        path: The file path to inspect.

    Returns:
        True if the extension is a known video container.
    """
    return Path(path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"}


def _scene_zoom(
    index: int,
    duration: float,
    intensity: str = "gentle",
    safety: str = MOTION_SAFETY_NORMAL,
    *,
    fps: int = DEFAULT_FPS,
) -> Callable[[float], float]:
    """Return a per-scene Ken Burns zoom callable for MoviePy ``resize``.

    Cycles through zoom-in, zoom-out, and strong-in motions by scene index so
    consecutive scenes feel different — turning one static flycam shot into a
    sequence that keeps moving. A short "zoom punch" is layered on the first
    fraction of every scene as a lightweight pattern interrupt.

    Args:
        index: 0-based scene index (drives the motion variant).
        duration: Scene duration in seconds.

    Returns:
        A callable ``t -> scale`` for ``clip.resize(...)``.
    """
    dur = max(duration, 0.05)
    resolved_fps = max(1, int(fps or DEFAULT_FPS))
    frame_count = max(1, int(round(dur * resolved_fps)))
    variant = index % 4
    if intensity == "strong" and safety == MOTION_SAFETY_PRESERVE:
        strong_zoom = 1.055
        gentle_zoom = 1.035
    elif intensity == "strong" and safety == MOTION_SAFETY_SAFE:
        strong_zoom = 1.08
        gentle_zoom = 1.055
    elif intensity == "strong":
        strong_zoom = 1.12
        gentle_zoom = 1.08
    else:
        strong_zoom = SCENE_ZOOM_STRONG
        gentle_zoom = KEN_BURNS_ZOOM

    def zoom(t: float) -> float:
        frame = min(max(int(float(t or 0.0) * resolved_fps + 1e-6), 0), frame_count)
        raw = frame / frame_count
        # Strong motion uses constant per-frame velocity. MoviePy 1.x rounds
        # resized dimensions to whole pixels; easing near zero velocity made
        # frames hold and then jump, which looked like camera shake.
        progress = raw if intensity == "strong" else raw * raw * (3.0 - 2.0 * raw)
        if variant == 1:  # zoom out
            base = strong_zoom - (strong_zoom - 1.0) * progress
        elif variant == 2 or intensity == "strong":  # strong zoom in
            base = 1.0 + (strong_zoom - 1.0) * progress
        else:  # gentle / slow zoom in
            base = 1.0 + (gentle_zoom - 1.0) * progress
        return base

    return zoom

def _scene_crossfade_seconds(
    start: float, duration: float, spec: ClipBuildSpec | None = None
) -> float:
    """Return a short visual overlap for softer scene changes."""
    if start <= 0.05 or duration <= 0.5:
        return 0.0
    if spec is not None and start <= _caption_intro_hold_until(spec) + 0.05:
        return 0.0
    transition_name = str(getattr(spec, "transition", "fade") or "fade").strip().lower()
    if transition_name in {"none", "off", "cut"}:
        return 0.0
    if transition_name in {"slide", "wipe"}:
        # MoviePy's crossfade is the safe common denominator; slide/wipe
        # profiles still receive a distinct, slightly longer scene overlap.
        return round(max(0.0, min(SCENE_CROSSFADE_SECONDS * 1.35, duration * 0.25, start)), 3)
    return round(max(0.0, min(SCENE_CROSSFADE_SECONDS, duration * 0.2, start)), 3)

def _with_scene_start(
    clip: object, start: float, transition: float, transition_name: str = "fade"
) -> object:
    """Position a scene clip, overlapping it slightly with the previous scene."""
    if transition > 0:
        clip = _video_transition_in(clip, transition, transition_name)
    return _with_start(clip, max(0.0, float(start or 0.0) - transition))


def _image_motion_enabled(spec: ClipBuildSpec) -> bool:
    """Return whether still-image motion should be applied."""
    return bool(
        spec.ken_burns
        and spec.image_motion_enabled
        and str(spec.image_motion_style or "").lower() != "none"
    )


def _scene_prefers_fit_blur(
    index: int,
    visual_path: str | None = None,
    spec: ClipBuildSpec | None = None,
) -> bool:
    """Return whether a jump-cut scene should preserve the full source frame.

    Reference-style news edits are mixed: native portrait shots look best as
    full-frame crops, while wide photos/screenshots should stay intact over a
    blurred fill. When dimensions cannot be read, keep a sparse fallback rhythm
    so the video still alternates styles without doubling every scene's layer
    count.
    """
    scene_index = int(index)
    if not _fit_blur_allowed(spec):
        return False
    # Scraped article videos always play full-frame with no blurred fill: a
    # video is its own background, so a blur layer behind it only adds cost.
    if _is_video_file(visual_path or ""):
        return False
    if _visual_prefers_fit_blur(visual_path, spec):
        return True
    ratio = _static_visual_ratio(visual_path)
    if ratio is not None:
        frame_ratio = _frame_ratio(spec)
        return ratio >= frame_ratio * FIT_BLUR_WIDE_RATIO_FACTOR
    if scene_index <= 0:
        return False
    return scene_index % FIT_BLUR_FALLBACK_PERIOD == 1


def _fit_blur_allowed(spec: ClipBuildSpec | None) -> bool:
    """Return whether the current render style can preserve media over blur."""
    return spec is None or str(getattr(spec, "image_fit_mode", "fit_blur")) == "fit_blur"

def _visual_prefers_fit_blur(path, spec):
    '''Return whether the source frame should be preserved over blur (small/low-res = compact, large HD = full-screen).'''
    if not path or _is_video_file(path):
        return False
    if _visual_looks_like_screenshot(path):
        return True
    size = _static_visual_size(path)
    if size is not None:
        w, h = size
        # Small/low-res photos stay in crisp compact card mode; large HD photos fill the screen.
        if w < 800 or h < 680:
            return True
        ratio = _static_visual_ratio(path)
        if ratio is not None and ratio >= _frame_ratio(spec) * 2.2:
            return True
        return False
    ratio = _static_visual_ratio(path)
    if ratio is not None:
        frame_ratio = _frame_ratio(spec)
        if ratio >= frame_ratio * FIT_BLUR_WIDE_RATIO_FACTOR:
            return True
    return _largest_face_frame_ratio(path) > LARGE_FACE_FRAME_RATIO


def _visual_needs_safe_framing(path: str | None) -> bool:
    """Return whether extra zoom/slide risks magnifying or cutting the subject."""
    if not path or _is_video_file(path):
        return False
    size = _static_visual_size(path)
    if size is not None and size[0] < LOW_RES_SAFE_FRAME_WIDTH:
        return True
    return _largest_face_frame_ratio(path) > LARGE_FACE_FRAME_RATIO

def _motion_safety_for_visual(path: str | None) -> str:
    """Return how aggressively a still visual can move without hurting content."""
    if _visual_looks_like_screenshot(path):
        return MOTION_SAFETY_PRESERVE
    if _visual_needs_safe_framing(path):
        return MOTION_SAFETY_SAFE
    return MOTION_SAFETY_NORMAL


def _visual_looks_like_screenshot(path: str | None) -> bool:
    """Return whether the visual filename looks like a web/article screenshot."""
    if not path:
        return False
    stem = Path(str(path)).stem.lower().replace("-", "_").replace(" ", "_")
    return any(keyword in stem for keyword in SCREENSHOT_VISUAL_KEYWORDS)


@lru_cache(maxsize=512)
def _static_visual_size(path: str | None) -> tuple[int, int] | None:
    """Return image dimensions for a readable still path."""
    if not path or _is_video_file(path):
        return None
    try:
        with Path(path).open("rb") as handle:
            from PIL import Image

            with Image.open(handle) as image:
                width, height = image.size
    except (OSError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


@lru_cache(maxsize=256)
def _largest_face_frame_ratio(path: str | None) -> float:
    """Return the largest detected face size as a fraction of the image frame."""
    if not path or _is_video_file(path):
        return 0.0
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception:
        return 0.0
    try:
        image = cv2.imread(str(path))
        if image is None:
            return 0.0
        height, width = image.shape[:2]
        if width <= 0 or height <= 0:
            return 0.0
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        detector = cv2.CascadeClassifier(str(cascade_path))
        if detector.empty():
            return 0.0
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        min_size = max(24, min(width, height) // 10)
        faces = detector.detectMultiScale(
            gray,
            scaleFactor=1.08,
            minNeighbors=4,
            minSize=(min_size, min_size),
        )
    except Exception:
        return 0.0
    if faces is None or len(faces) == 0:
        return 0.0
    largest = 0.0
    frame_area = float(width * height)
    for _x, _y, face_w, face_h in faces:
        width_ratio = float(face_w) / float(width)
        height_ratio = float(face_h) / float(height)
        area_ratio = float(face_w * face_h) / frame_area
        largest = max(largest, width_ratio, height_ratio, area_ratio)
    return round(largest, 4)


def _static_visual_ratio(path: str | None) -> float | None:
    """Return width/height for a readable still image path."""
    size = _static_visual_size(path)
    if size is None:
        return None
    width, height = size
    return float(width) / float(height)

def _frame_ratio(spec: ClipBuildSpec | None) -> float:
    """Return the output frame aspect ratio, defaulting to 9:16."""
    if spec is None:
        return 9.0 / 16.0
    return float(spec.width) / max(float(spec.height), 1.0)


def _apply_still_image_motion(
    clip: object,
    spec: ClipBuildSpec,
    *,
    index: int,
    duration: float,
    visual_path: str | None = None,
) -> object:
    """Apply configured zoom/pan motion to a prepared still-image clip."""
    if not _image_motion_enabled(spec):
        return _with_position(clip, "center")
    safety = _motion_safety_for_visual(visual_path)
    style = str(spec.image_motion_style or "zoom_slide").lower()
    uses_slide = style in {
        "zoom_slide",
        "slide",
        "slide_left",
        "slide_right",
        "slide_up",
        "slide_down",
    }
    uses_zoom = style in {"zoom_slide", "zoom"} and spec.zoom_intensity != "off"
    if style == "zoom_slide" and spec.zoom_intensity == "strong":
        # Strong per-frame resize and per-frame pan use separate integer pixel
        # grids in MoviePy 1.x. Alternating them preserves energetic motion
        # without the two rounded transforms producing visible jitter.
        uses_zoom = int(index) % 2 == 0
        uses_slide = not uses_zoom
    if not uses_slide and not uses_zoom:
        return _with_position(clip, "center")
    if uses_slide:
        clip = _resized(clip, _slide_overscale(spec.zoom_intensity, safety))
    if uses_zoom and _dynamic_zoom_enabled_for_scene(index, spec):
        clip = _resized(
            clip,
            _scene_zoom(
                index,
                duration,
                spec.zoom_intensity,
                safety,
                fps=spec.fps,
            ),
        )
    if uses_slide:
        return _with_position(
            clip,
            _scene_slide_position(index, duration, spec, clip, style, safety=safety),
        )
    return _with_position(clip, _scene_center_position)


def _scene_center_position(_time: float) -> tuple[str, str]:
    """Keep a dynamically resized frame centered on every output frame."""
    return ("center", "center")


def _dynamic_zoom_enabled_for_scene(index: int, spec: ClipBuildSpec) -> bool:
    """Return whether zoom+slide should use per-frame resize for this scene."""
    quality = str(spec.render_quality or "balanced").strip().lower()
    intensity = str(spec.zoom_intensity or "gentle").strip().lower()
    if quality == "high" or intensity == "strong":
        return True
    period = DRAFT_DYNAMIC_ZOOM_PERIOD if quality == "draft" else BALANCED_DYNAMIC_ZOOM_PERIOD
    return int(index) % max(1, period) == 0

def _slide_overscale(intensity: str, safety: str = MOTION_SAFETY_NORMAL) -> float:
    """Small constant scale that gives pan/slide room without heavy cropping."""
    if intensity == "strong":
        if safety == MOTION_SAFETY_PRESERVE:
            return 1.045
        if safety == MOTION_SAFETY_SAFE:
            return 1.08
        return 1.10
    if intensity == "off":
        return 1.008
    return 1.065


def _scene_slide_position(
    index: int,
    duration: float,
    spec: ClipBuildSpec,
    clip: object,
    style: str,
    safety: str = MOTION_SAFETY_NORMAL,
) -> Callable[[float], tuple[int, int]]:
    """Return a MoviePy position callback for gentle per-scene panning."""
    direction = _slide_direction(style, index)
    clip_width = _clip_dimension(clip, "w", spec.width)
    clip_height = _clip_dimension(clip, "h", spec.height)
    x_min, x_max = _axis_motion_range(spec.width, clip_width, safety=safety)
    y_min, y_max = _axis_motion_range(spec.height, clip_height, safety=safety)
    x_center = (x_min + x_max) / 2.0
    y_center = (y_min + y_max) / 2.0
    dur = max(float(duration or 0.0), 0.05)

    if direction == "left":
        start = (x_max, y_center)
        end = (x_min, y_center)
    elif direction == "right":
        start = (x_min, y_center)
        end = (x_max, y_center)
    elif direction == "up":
        start = (x_center, y_max)
        end = (x_center, y_min)
    else:
        start = (x_center, y_min)
        end = (x_center, y_max)

    def position(t: float) -> tuple[float, float]:
        raw = min(max(float(t or 0.0) / dur, 0.0), 1.0)
        # Smootherstep easing keeps the pan velocity near-zero at both
        # ends, so scene starts/cuts do not look like a sudden jerk.
        progress = raw * raw * raw * (raw * (raw * 6.0 - 15.0) + 10.0)
        x = start[0] + (end[0] - start[0]) * progress
        y = start[1] + (end[1] - start[1]) * progress
        # Return floats (not int-rounded) so MoviePy renders sub-pixel
        # motion; integer rounding per frame is what made pans stutter.
        return (x, y)

    return position

def _slide_direction(style: str, index: int) -> str:
    if style in {"slide_left", "slide_right", "slide_up", "slide_down"}:
        return style.removeprefix("slide_")
    return ("left", "right", "up", "down")[index % 4]

def _clip_dimension(clip: object, attr: str, fallback: int) -> float:
    try:
        value = float(getattr(clip, attr, 0.0) or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    return value if value > 0 else float(fallback)

def _axis_motion_range(
    frame_size: int,
    clip_size: float,
    *,
    safety: str = MOTION_SAFETY_NORMAL,
) -> tuple[float, float]:
    frame = float(max(1, frame_size))
    clip = max(1.0, float(clip_size))
    center = (frame - clip) / 2.0
    if clip >= frame:
        # Cap pan travel around center so wide landscape images glide calmly
        # instead of racing across the entire excess width in 2-3 seconds.
        max_travel = min((clip - frame) / 2.0, frame * 0.10)
        return (center - max_travel, center + max_travel)
    amplitude_ratio = 0.05
    if safety == MOTION_SAFETY_PRESERVE:
        amplitude_ratio = 0.035
    elif safety == MOTION_SAFETY_SAFE:
        amplitude_ratio = 0.05
    else:
        amplitude_ratio = 0.07
    amplitude = min(frame * amplitude_ratio, center)
    return (center - amplitude, center + amplitude)

def _resize_clip_to_cover(clip: object, spec: ClipBuildSpec) -> object:
    '''Resize a clip to cover the full vertical frame.'''
    frame_ratio = spec.width / max(spec.height, 1)
    if _clip_ratio(clip, frame_ratio) >= frame_ratio:
        return _resized(clip, height=spec.height)
    return _resized(clip, width=spec.width)

def _resize_clip_to_fit(clip: object, spec: ClipBuildSpec) -> object:
    '''Resize a clip to fit inside the frame without cropping.'''
    frame_ratio = spec.width / max(spec.height, 1)
    if _clip_ratio(clip, frame_ratio) >= frame_ratio:
        return _resized(clip, width=spec.width)
    return _resized(clip, height=spec.height)

def _clip_ratio(clip: object, fallback: float) -> float:
    '''Return clip width/height ratio, falling back to the frame ratio.'''
    width = float(getattr(clip, 'w', 0.0) or 0.0)
    height = float(getattr(clip, 'h', 0.0) or 0.0)
    if width <= 0 or height <= 0:
        return fallback
    return width / height

def _crop_embedded_letterbox(clip: object) -> object:
    """Crop obvious black matte bars baked into a clip, when detectable."""
    box = _letterbox_crop_box_from_clip(clip)
    if box is None:
        return clip
    x1, y1, x2, y2 = box
    try:
        return _call_clip_method(
            clip,
            "crop",
            "cropped",
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
        )
    except AttributeError:
        return clip
    except Exception as exc:  # pragma: no cover - defensive, media-specific
        logger.warning("Could not crop embedded letterbox bars: %s", exc)
        return clip

def _letterbox_crop_box_from_clip(clip: object) -> tuple[int, int, int, int] | None:
    """Sample a clip frame and return a crop box for embedded matte bars."""
    get_frame = getattr(clip, "get_frame", None)
    if not callable(get_frame):
        return None
    duration = _clip_duration(clip)
    sample_times = _letterbox_sample_times(duration)
    for time_sec in sample_times:
        try:
            frame = get_frame(time_sec)
        except Exception:
            continue
        box = _detect_letterbox_crop_box(frame)
        if box is not None:
            return box
    return None

def _clip_duration(clip: object) -> float:
    try:
        return max(0.0, float(getattr(clip, "duration", 0.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0

def _letterbox_sample_times(duration: float) -> list[float]:
    if duration <= 0:
        return [0.0]
    candidates = [0.05, min(duration * 0.2, 0.75), min(duration * 0.5, 1.5)]
    last_safe = max(0.0, duration - 0.05)
    times: list[float] = []
    for value in candidates:
        time_sec = round(min(last_safe, max(0.0, value)), 3)
        if time_sec not in times:
            times.append(time_sec)
    return times or [0.0]

def _detect_letterbox_crop_box(frame: object) -> tuple[int, int, int, int] | None:
    """Return ``(x1, y1, x2, y2)`` for clear black matte bars in a frame.

    The detector is intentionally conservative: it only trims continuous dark
    bands at the frame edges and refuses to crop when the whole frame is dark or
    when the remaining content would be suspiciously small.
    """
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - numpy is a hard dependency
        raise RenderError("numpy is required for letterbox detection.") from exc

    array = np.asarray(frame)
    if array.ndim < 2:
        return None
    if array.ndim == 2:
        luma = array.astype("float32", copy=False)
    else:
        channels = array[..., :3].astype("float32", copy=False)
        luma = channels.mean(axis=2)
    height, width = luma.shape[:2]
    if height < 24 or width < 24:
        return None

    dark_rows = _dark_edge_mask(luma, axis=1)
    top = _leading_true_count(dark_rows)
    bottom = _trailing_true_count(dark_rows)
    if top + bottom >= int(height * 0.75):
        return None
    min_y_bar = max(2, int(height * LETTERBOX_MIN_BAR_RATIO))
    y1 = top if top >= min_y_bar else 0
    y2 = height - bottom if bottom >= min_y_bar else height
    if y2 - y1 < int(height * 0.38):
        return None

    cropped_luma = luma[y1:y2, :]
    dark_cols = _dark_edge_mask(cropped_luma, axis=0)
    left = _leading_true_count(dark_cols)
    right = _trailing_true_count(dark_cols)
    if left + right >= int(width * 0.75):
        return None
    min_x_bar = max(2, int(width * LETTERBOX_MIN_BAR_RATIO))
    x1 = left if left >= min_x_bar else 0
    x2 = width - right if right >= min_x_bar else width
    if x2 - x1 < int(width * 0.38):
        return None
    if x1 == 0 and y1 == 0 and x2 == width and y2 == height:
        return None
    return (int(x1), int(y1), int(x2), int(y2))

def _dark_edge_mask(luma: object, *, axis: int) -> object:
    """Return a boolean mask for dark rows or columns in a luma frame."""
    import numpy as np

    mean = np.mean(luma, axis=axis)
    p95 = np.percentile(luma, 95, axis=axis)
    return (mean <= LETTERBOX_DARK_MEAN) & (p95 <= LETTERBOX_DARK_P95)

def _leading_true_count(mask: object) -> int:
    count = 0
    for value in mask:
        if not bool(value):
            break
        count += 1
    return count

def _trailing_true_count(mask: object) -> int:
    count = 0
    for value in reversed(mask):
        if not bool(value):
            break
        count += 1
    return count

def _solid_color_clip(
    width: int,
    height: int,
    color: tuple[int, int, int],
    duration: float,
    *,
    image_clip: object,
) -> object:
    """Build a solid RGB clip without MoviePy ColorClip's int64 frame array."""
    return _with_duration(
        image_clip(_solid_color_frame(width, height, color)),  # type: ignore[operator]
        duration,
    )

def _solid_color_frame(
    width: int, height: int, color: tuple[int, int, int]
) -> object:
    """Return one full-frame RGB image as uint8 to keep memory bounded."""
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - numpy is a hard dependency
        raise RenderError("numpy is required for render background frames.") from exc

    safe_width = max(1, int(width))
    safe_height = max(1, int(height))
    rgb = tuple(max(0, min(255, int(channel))) for channel in color[:3])
    frame = np.empty((safe_height, safe_width, 3), dtype=np.uint8)
    frame[:, :] = rgb
    return frame

def _subtitle_y(spec: ClipBuildSpec) -> int:
    """Return the caption baseline y position for the selected safe zone."""
    if spec.subtitle_position == "top":
        return int(spec.height * 0.18)
    if spec.subtitle_position == "center":
        return int(spec.height * 0.50)
    return int(spec.height * 0.76)

def _caption_intro_hold_until(spec: ClipBuildSpec) -> float:
    '''Return the opening window during which normal captions stay hidden.'''
    if not spec.headline:
        return 0.0
    has_opening_title_graphic = bool(
        spec.headline_card
        or (spec.branded_overlay_enabled and spec.branded_overlay_style != "brand_bug")
    )
    if not has_opening_title_graphic:
        return 0.0
    return max(0.0, float(spec.opening_overlay_end or 0.0))

def _caption_intro_hold_for_subtitles(
    spec: ClipBuildSpec, subtitles: list[SubtitleCue]
) -> float:
    """Keep captions aligned to their audio timestamps during the opener."""
    return _caption_intro_hold_until(spec)

def _caption_intro_hold_for_words(
    spec: ClipBuildSpec, word_windows: list[WordWindow]
) -> float:
    """Keep karaoke words aligned to their audio timestamps during the opener."""
    return _caption_intro_hold_until(spec)

def _parse_hex_color(
    value: str, fallback: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    """Parse #rrggbb into RGBA, falling back on malformed input."""
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            return (
                int(text[1:3], 16),
                int(text[3:5], 16),
                int(text[5:7], 16),
                255,
            )
        except ValueError:
            return fallback
    return fallback

_BITRATE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)([kKmM]?)\s*$")

def _normalize_bitrate(value: object) -> str:
    """Return a clean FFmpeg bitrate string, or empty when disabled."""
    text = str(value or "").strip()
    if not text or text.lower() in {"0", "none", "auto"}:
        return ""
    match = _BITRATE_RE.match(text)
    if not match:
        return text
    amount, unit = match.groups()
    suffix = unit.upper() if unit else "M"
    number = float(amount)
    rendered = str(int(number)) if number.is_integer() else str(number).rstrip("0")
    return f"{rendered}{suffix}"

def _scale_bitrate(value: str, factor: float) -> str:
    """Scale a simple FFmpeg bitrate string while preserving its unit."""
    match = _BITRATE_RE.match(value)
    if not match:
        return value
    amount, unit = match.groups()
    scaled = float(amount) * factor
    rendered = str(int(scaled)) if scaled.is_integer() else str(round(scaled, 2))
    return f"{rendered}{unit.upper() if unit else 'M'}"

def _clip_text(text: str, max_chars: int) -> str:
    """Trim text to a readable maximum without cutting mid-word when possible."""
    clean = " ".join(str(text or "").split())
    if max_chars <= 0 or len(clean) <= max_chars:
        return clean
    clipped = clean[:max_chars].rsplit(" ", 1)[0].strip()
    return clipped or clean[:max_chars].strip()

def _limit_lines(lines: list[str], max_lines: int | None) -> list[str]:
    """Limit wrapped text lines for compact mobile overlays."""
    if max_lines is None or max_lines <= 0 or len(lines) <= max_lines:
        return lines
    return lines[:max_lines]

def _blur_frame(frame: object) -> object:
    '''Apply a soft blur to a MoviePy frame for background fill.'''
    try:
        import numpy as np
        from PIL import Image, ImageFilter
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError('Pillow and numpy are required for blur fill.') from exc

    return np.array(Image.fromarray(frame).filter(ImageFilter.GaussianBlur(18)))

def _build_static_blur_fill_clip(
    path: str,
    spec: ClipBuildSpec,
    *,
    image_clip: object,
    duration: float,
) -> object | None:
    """Build a pre-blurred full-frame image layer for a still visual.

    The previous implementation used MoviePy's per-frame ``fl_image`` hook for
    still images, which re-ran a 1080x1920 Gaussian blur for every output frame.
    Pre-rendering the blur once keeps long no-audio/news renders from spending
    most of their time recomputing an identical background.
    """
    frame = _static_blur_fill_frame(path, spec)
    if frame is None:
        return None
    return _with_position(
        _with_duration(image_clip(frame), duration),  # type: ignore[operator]
        "center",
    )

def _build_static_fit_blur_scene_clip(
    path: str,
    spec: ClipBuildSpec,
    *,
    image_clip: object,
    duration: float,
) -> object | None:
    """Build one precomposed fit-over-blur still scene clip.

    Merging the blurred full-frame fill and fitted foreground before MoviePy
    compositing removes one active layer per still-image blur scene while
    preserving the reference-style fit-over-blur look.
    """
    try:
        import numpy as np
        from PIL import Image, ImageFilter, ImageOps
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for blur fill.") from exc

    try:
        with Image.open(path) as image:
            from PIL import ImageDraw

            resampling = getattr(Image, "Resampling", Image)
            source = _crop_pillow_embedded_letterbox(image.convert("RGB"))
            fitted = ImageOps.fit(
                source,
                (spec.width, spec.height),
                method=resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            # Deep dark-studio blur so background adds moody atmosphere without distracting double-faces
            canvas = fitted.filter(ImageFilter.GaussianBlur(28)).convert("RGBA")
            dark_veil = Image.new("RGBA", (spec.width, spec.height), (9, 11, 18, 165))
            canvas.alpha_composite(dark_veil, (0, 0))

            source_width, source_height = source.size
            frame_ratio = spec.width / max(spec.height, 1)
            source_ratio = float(source_width) / max(float(source_height), 1.0)
            margin_x = int(spec.width * 0.04) if source_ratio >= 0.95 else 0
            avail_w = max(120, spec.width - margin_x * 2)
            avail_h = int(spec.height * 0.56) if source_ratio >= 0.95 else spec.height
            if source_ratio >= (avail_w / max(avail_h, 1)):
                fg_width = avail_w
                fg_height = max(1, int(round(fg_width / max(source_ratio, 1e-6))))
            else:
                fg_height = avail_h
                fg_width = max(1, int(round(fg_height * source_ratio)))

            foreground = source.resize((fg_width, fg_height), resampling.LANCZOS).convert("RGBA")
            left = max(0, int(round((spec.width - fg_width) / 2.0)))
            # Position cleanly in the studio media window (between top banner and bottom captions)
            top = max(0, int(round((spec.height - fg_height) * (0.48 if source_ratio >= 0.95 else 0.50))))

            if margin_x > 0:
                radius = max(16, spec.width // 32)
                # Soft drop shadow behind framed broadcast photo
                shadow = Image.new("RGBA", (spec.width, spec.height), (0, 0, 0, 0))
                sdraw = ImageDraw.Draw(shadow)
                sdraw.rounded_rectangle(
                    (left - 2, top + 8, left + fg_width + 2, top + fg_height + 14),
                    radius=radius,
                    fill=(0, 0, 0, 145),
                )
                shadow = shadow.filter(ImageFilter.GaussianBlur(12))
                canvas.alpha_composite(shadow, (0, 0))

                # Rounded mask on foreground photo + crisp glass hairline rim
                mask = Image.new("L", (fg_width, fg_height), 0)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, fg_width - 1, fg_height - 1), radius=radius, fill=255)
                foreground.putalpha(mask)
                canvas.alpha_composite(foreground, (left, top))
                rim = ImageDraw.Draw(canvas)
                rim.rounded_rectangle(
                    (left, top, left + fg_width - 1, top + fg_height - 1),
                    radius=radius,
                    outline=(255, 255, 255, 64),
                    width=2,
                )
            else:
                canvas.alpha_composite(foreground, (left, top))
            frame = np.array(canvas)
    except (OSError, ValueError):
        return None

    return _with_position(
        _with_duration(image_clip(frame), duration),  # type: ignore[operator]
        "center",
    )

def _static_blur_fill_frame(path: str, spec: ClipBuildSpec) -> object | None:
    """Return a full-frame blurred numpy image for a still path, if readable."""
    try:
        import numpy as np
        from PIL import Image, ImageFilter, ImageOps
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for blur fill.") from exc

    try:
        with Image.open(path) as image:
            resampling = getattr(Image, "Resampling", Image)
            source = _crop_pillow_embedded_letterbox(image.convert("RGB"))
            fitted = ImageOps.fit(
                source,
                (spec.width, spec.height),
                method=resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            blurred = fitted.filter(ImageFilter.GaussianBlur(18))
            return np.array(blurred)
    except (OSError, ValueError):
        return None

def _crop_pillow_embedded_letterbox(image: object) -> object:
    """Crop embedded black matte bars from a Pillow image when clear."""
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - numpy is a hard dependency
        raise RenderError("numpy is required for letterbox detection.") from exc

    frame = np.asarray(image)
    box = _detect_letterbox_crop_box(frame)
    if box is None:
        return image
    return image.crop(box)  # type: ignore[attr-defined]

def _usable_audio_tracks(tracks: list[str]) -> list[str]:
    """Return non-empty audio paths, preserving order."""
    return [str(track).strip() for track in tracks if str(track or "").strip()]

def _is_local_visual(path: str) -> bool:
    """Return whether a visual is a usable local file (not a remote URL).

    MoviePy cannot open ``http(s)://`` resources directly, so only existing
    local files are used as jump-cut backgrounds.

    Args:
        path: The visual path or URL.

    Returns:
        True if ``path`` is a local file that exists.
    """
    if not path or path.lower().startswith(("http://", "https://")):
        return False
    try:
        return Path(path).is_file()
    except OSError:  # pragma: no cover - defensive against odd paths
        return False


def _render_highlight_image(
    words: list[str],
    *,
    active_index: int,
    width: int,
    font_size: int,
    base_fill: tuple[int, int, int, int],
    active_fill: tuple[int, int, int, int],
    stroke_fill: tuple[int, int, int, int] | None,
    stroke_width: int,
    padding: int,
    background: tuple[int, int, int, int] = (0, 0, 0, 0),
    max_lines: int | None = None,
    shadow: bool = False,
    requested_font: str = "",
) -> object:
    """Render a caption line with one word highlighted (karaoke effect).

    Words are wrapped to fit ``width`` and drawn run-by-run so the active word
    can use a different fill color. Returns an RGBA numpy array — no ImageMagick
    or paid service required.

    Args:
        words: The words of the cue, in reading order.
        active_index: 0-based index of the word to highlight.
        width: Image width in pixels.
        font_size: Font size in points.
        base_fill: RGBA color for inactive words.
        active_fill: RGBA color for the highlighted word.
        stroke_fill: Optional stroke color.
        stroke_width: Stroke width in pixels.
        padding: Inner padding in pixels.

    Returns:
        An RGBA numpy array for use as a MoviePy ImageClip.
    """
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for text rendering.") from exc

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    requested_font_size = max(1, int(font_size or 1))
    min_font_size = max(24, int(requested_font_size * 0.72))
    active_font_size = requested_font_size

    while True:
        font = _load_font(active_font_size, image_font=ImageFont, requested_font=requested_font)
        space_w = _text_bbox(" ", draw=probe, font=font, stroke_width=stroke_width)[0]
        shadow_offset = max(2, active_font_size // 18) if shadow else 0
        max_text_width = max(1, width - padding * 2 - shadow_offset)
        line_gap = max(4, active_font_size // 5)

        # Greedily wrap words into lines, tracking each word's global index.
        lines: list[list[tuple[str, int]]] = [[]]
        line_width = 0
        for index, word in enumerate(words):
            word_w = _text_bbox(word, draw=probe, font=font, stroke_width=stroke_width)[0]
            addition = word_w if not lines[-1] else word_w + space_w
            if lines[-1] and line_width + addition > max_text_width:
                lines.append([])
                line_width = 0
                addition = word_w
            lines[-1].append((word, index))
            line_width += addition
        if max_lines is None or max_lines <= 0 or len(lines) <= max_lines:
            break
        if active_font_size <= min_font_size:
            break
        active_font_size = max(min_font_size, active_font_size - 2)

    line_h = _text_bbox("Ay", draw=probe, font=font, stroke_width=stroke_width)[1]
    text_block = line_h * len(lines) + line_gap * (len(lines) - 1)
    height = max(active_font_size + padding * 2, text_block + padding * 2 + shadow_offset)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if background[3] > 0:
        # Tight rounded frosted pill backdrop around caption lines instead of full-width box
        max_line_w = 0
        for line in lines:
            rw = 0
            for pos, (word, _idx) in enumerate(line):
                ww = _text_bbox(word, draw=probe, font=font, stroke_width=stroke_width)[0]
                rw += ww if pos == 0 else ww + space_w
            max_line_w = max(max_line_w, rw)
        pill_pad_x = max(20, padding)
        pill_left = max(0, (width - max_line_w) // 2 - pill_pad_x)
        pill_right = min(width - 1, (width + max_line_w) // 2 + pill_pad_x)
        pill_bg = (10, 12, 18, max(185, int(background[3])))
        draw.rounded_rectangle(
            (pill_left, 2, pill_right, height - 3),
            radius=max(16, height // 4),
            fill=pill_bg,
            outline=(255, 255, 255, 38),
            width=1,
        )

    y = padding
    for line in lines:
        run_width = 0
        for position, (word, _idx) in enumerate(line):
            word_w = _text_bbox(word, draw=probe, font=font, stroke_width=stroke_width)[0]
            run_width += word_w if position == 0 else word_w + space_w
        x = (width - run_width) // 2
        for word, global_index in line:
            color = active_fill if global_index == active_index else base_fill
            if shadow:
                draw.text(
                    (x + shadow_offset, y + shadow_offset),
                    word,
                    font=font,  # type: ignore[arg-type]
                    fill=(0, 0, 0, 150),
                    stroke_width=stroke_width,
                    stroke_fill=stroke_fill,
                )
            draw.text(
                (x, y),
                word,
                font=font,  # type: ignore[arg-type]
                fill=color,
                stroke_width=stroke_width,
                stroke_fill=stroke_fill,
            )
            word_w = _text_bbox(word, draw=probe, font=font, stroke_width=stroke_width)[0]
            x += word_w + space_w
        y += line_h + line_gap

    return np.array(image)


def _render_headline_card_image(
    text: str,
    *,
    label: str,
    width: int,
    accent_color: tuple[int, int, int],
) -> object:
    """Render a rounded white opening headline card as an RGBA array."""
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for text rendering.") from exc

    card_width = max(320, width)
    padding = max(24, card_width // 28)
    radius = max(20, card_width // 32)
    label_font = _load_font(max(22, card_width // 36), image_font=ImageFont)
    headline_font = _load_font(max(42, card_width // 16), image_font=ImageFont)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    max_text_width = max(1, card_width - padding * 2)
    lines = _wrap_text(_normalize_draw_text(text), max_text_width, draw=probe, font=headline_font)
    line_heights = [
        _text_bbox(line or " ", draw=probe, font=headline_font, stroke_width=0)[1]
        for line in lines
    ]
    line_gap = max(8, card_width // 64)
    label_text = _normalize_draw_text(label or "TIN NHANH").upper()
    label_w, label_h, *_ = _text_bbox(
        label_text, draw=probe, font=label_font, stroke_width=0
    )
    label_pad_x = max(14, card_width // 56)
    label_pad_y = max(8, card_width // 96)
    label_box_h = label_h + label_pad_y * 2
    text_block_h = sum(line_heights) + line_gap * max(0, len(lines) - 1)
    card_height = padding * 2 + label_box_h + max(16, card_width // 48) + text_block_h

    image = Image.new("RGBA", (card_width, card_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    shadow_offset = max(6, card_width // 90)
    draw.rounded_rectangle(
        (shadow_offset, shadow_offset, card_width, card_height),
        radius=radius,
        fill=(0, 0, 0, 65),
    )
    draw.rounded_rectangle(
        (0, 0, card_width - shadow_offset, card_height - shadow_offset),
        radius=radius,
        fill=(255, 255, 255, 245),
    )

    label_x = padding
    label_y = padding
    label_box_w = label_w + label_pad_x * 2
    draw.rounded_rectangle(
        (label_x, label_y, label_x + label_box_w, label_y + label_box_h),
        radius=max(10, radius // 2),
        fill=(*accent_color, 255),
    )
    draw.text(
        (label_x + label_pad_x, label_y + label_pad_y),
        label_text,
        font=label_font,  # type: ignore[arg-type]
        fill=(255, 255, 255, 255),
    )

    y = label_y + label_box_h + max(16, card_width // 48)
    for index, line in enumerate(lines):
        fill = (*accent_color, 255) if index == 0 else (18, 18, 22, 255)
        draw.text(
            (padding, y),
            line,
            font=headline_font,  # type: ignore[arg-type]
            fill=fill,
        )
        y += line_heights[index] + line_gap

    return np.array(image)


@lru_cache(maxsize=1)
def _load_world_map_asset() -> object | None:
    """Load the bundled world-map bitmap used by the opening news card."""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow is required for opener map rendering.") from exc
    if not WORLD_MAP_ASSET_PATH.is_file():
        return None
    try:
        with Image.open(WORLD_MAP_ASSET_PATH) as image:
            return image.convert("RGBA")
    except (OSError, ValueError):
        return None

def _paste_world_map_asset(
    image: object, *, width: int, height: int, opacity: float = OPENING_MAP_OPACITY
) -> None:
    """Paste the bundled world-map PNG into the lower opener panel."""
    asset = _load_world_map_asset()
    if asset is None:
        return
    from PIL import Image

    resampling = getattr(Image, "Resampling", Image)
    map_width = max(1, int(width * 1.04))
    aspect = max(0.1, float(asset.width) / max(float(asset.height), 1.0))  # type: ignore[attr-defined]
    map_height = max(1, int(map_width / aspect))
    resized = asset.resize((map_width, map_height), resampling.LANCZOS)  # type: ignore[attr-defined]
    alpha = resized.getchannel("A").point(
        lambda value: int(max(0, min(255, value * opacity)))
    )
    resized.putalpha(alpha)
    left = int((width - map_width) / 2)
    top = int(height * OPENING_MAP_TOP_RATIO)
    image.alpha_composite(resized, (left, top))  # type: ignore[attr-defined]

def _normalize_draw_text(value: object) -> str:
    return unicodedata.normalize('NFC', str(value or ''))

def _opening_metadata_text(source_text: object = '', *, date_text: str | None = None) -> str:
    from datetime import datetime

    clean_source = ' '.join(_normalize_draw_text(source_text).split()).upper()[:48]
    resolved_date = date_text or datetime.now().astimezone().strftime('%d/%m/%Y')
    meta_parts: list[str] = []
    if clean_source:
        meta_parts.append(f'NGU\u1ed2N: {clean_source}')
    meta_parts.append(f'NG\u00c0Y \u0110\u0102NG: {resolved_date}')
    return '  /  '.join(meta_parts)

def _render_kenh14_headline_card(
    text: str,
    *,
    label: str,
    width: int,
    height: int,
    accent_color: tuple[int, int, int],
    source_text: str = "",
) -> object:
    """Render a Kenh14-style full-width opening card as an RGBA array.

    This produces a gradient overlay (transparent at top, dark at bottom) with:
    - A small label pill in the upper-left of the card
    - A compact source/date metadata line above the headline
    - Large bold uppercase headline text in the lower portion

    The style mimics Kenh14's TikTok opening frames: bold, high-contrast text
    over a dark gradient so the headline is immediately readable over any image.
    """
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover
        raise RenderError("Pillow and numpy are required for text rendering.") from exc

    card_width = max(320, width)
    card_height = max(200, height)
    padding = max(32, card_width // 20)

    # Sleek modern dark-obsidian upper -> 100% vivid brand accent in lower panel (preserves crisp world map)
    arr = np.zeros((card_height, card_width, 4), dtype=np.uint8)
    progress = np.linspace(0, 1, card_height, dtype=np.float32)
    mix = np.clip(progress / 0.68, 0.0, 1.0) ** 1.4
    base_dark = np.array([12.0, 14.0, 22.0], dtype=np.float32)
    acc_rgb = np.array([float(accent_color[0]), float(accent_color[1]), float(accent_color[2])], dtype=np.float32)
    for ch in range(3):
        col = base_dark[ch] * (1.0 - mix) + acc_rgb[ch] * mix
        arr[:, :, ch] = np.tile(col[:, np.newaxis], (1, card_width)).astype(np.uint8)
    alpha_col = np.minimum(240, 18 + (progress ** 0.52 * 224))
    arr[:, :, 3] = np.tile(alpha_col[:, np.newaxis], (1, card_width)).astype(np.uint8)

    image = Image.fromarray(arr, "RGBA")
    draw = ImageDraw.Draw(image)

    # Use a bundled bitmap world map in the lower panel, matching the reference
    # opener style without drawing ad-hoc continent shapes in code.
    _paste_world_map_asset(image, width=card_width, height=card_height)

    # Category pill (small rounded rect with accent color).
    label_font = _load_font(max(22, card_width // 42), image_font=ImageFont)
    small_font = _load_font(max(20, card_width // 44), image_font=ImageFont)
    headline_size = max(46, card_width // 20)
    headline_font = _load_font(headline_size, image_font=ImageFont)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    label_text = _normalize_draw_text(label or "TIN NHANH").strip().upper()[:20]
    label_w, label_h, *_ = _text_bbox(
        label_text, draw=probe, font=label_font, stroke_width=0
    )
    pill_pad_x = max(16, card_width // 50)
    pill_pad_y = max(8, card_width // 100)
    pill_y = int(card_height * 0.12)
    pill_box = (
        padding,
        pill_y,
        padding + label_w + pill_pad_x * 2,
        pill_y + label_h + pill_pad_y * 2,
    )
    draw.rounded_rectangle(
        pill_box,
        radius=max(12, (pill_box[3] - pill_box[1]) // 2),
        fill=(255, 255, 255, 245),
    )
    draw.text(
        (pill_box[0] + pill_pad_x, pill_box[1] + pill_pad_y),
        label_text,
        font=label_font,  # type: ignore[arg-type]
        fill=(*accent_color, 255),
    )

    meta_text = _opening_metadata_text(source_text)
    meta_y = pill_box[3] + max(16, card_height // 28)
    draw.text(
        (padding, meta_y),
        meta_text,
        font=small_font,  # type: ignore[arg-type]
        fill=(255, 255, 255, 230),
        stroke_width=1,
        stroke_fill=(*accent_color, 160),
    )

    # Accent line separator.
    _meta_w, meta_h, *_ = _text_bbox(meta_text, draw=probe, font=small_font, stroke_width=1)
    line_y = meta_y + meta_h + max(18, card_height // 28)
    draw.rectangle(
        (padding, line_y, padding + int(card_width * 0.12), line_y + 4),
        fill=(*accent_color, 220),
    )

    # Headline text (large, bold, white with shadow).
    max_text_width = max(1, card_width - padding * 2)
    headline_text = " ".join(_normalize_draw_text(text).split()).upper()
    text_y = line_y + max(28, card_height // 18)
    bottom_padding = max(26, card_height // 18)
    lines: list[str] = []
    line_heights: list[int] = []
    line_gap = max(8, card_width // 60)
    max_headline_lines = 4
    for _attempt in range(10):
        headline_font = _load_font(headline_size, image_font=ImageFont)
        lines = _wrap_text(headline_text, max_text_width, draw=probe, font=headline_font)
        line_heights = [
            _text_bbox(line or " ", draw=probe, font=headline_font, stroke_width=0)[1]
            for line in lines
        ]
        block_height = sum(line_heights) + line_gap * max(0, len(lines) - 1)
        if len(lines) <= max_headline_lines and text_y + block_height <= card_height - bottom_padding:
            break
        headline_size = max(34, int(headline_size * 0.92))

    if lines and text_y + block_height > card_height - bottom_padding:
        text_y = max(
            line_y + max(18, card_height // 24),
            card_height - bottom_padding - block_height,
        )

    for index, line in enumerate(lines):
        # Text shadow for depth.
        shadow_offset = max(3, card_width // 200)
        draw.text(
            (padding + shadow_offset, text_y + shadow_offset),
            line,
            font=headline_font,  # type: ignore[arg-type]
            fill=(0, 0, 0, 140),
        )
        draw.text(
            (padding, text_y),
            line,
            font=headline_font,  # type: ignore[arg-type]
            fill=(255, 255, 255, 255),
            stroke_width=2,
            stroke_fill=(0, 0, 0, 100),
        )
        text_y += line_heights[index] + line_gap

    return np.array(image)


def _render_brand_bug_image(
    *, label: str, width: int, accent_color: tuple[int, int, int]
) -> object:
    '''Render a compact top-right username-style watermark as an RGBA array.'''
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError('Pillow and numpy are required for overlay rendering.') from exc

    clean = "".join((label or "NEWSFLOW").strip().upper().split())[:18]
    text = clean if clean.startswith("@") else f"@{clean or 'NEWS'}"
    target_width = max(96, width)
    probe = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    font_size = max(17, target_width // 6)
    font = _load_font(font_size, image_font=ImageFont)
    pad_x = max(6, target_width // 20)
    pad_y = max(3, target_width // 42)
    for _attempt in range(8):
        font = _load_font(font_size, image_font=ImageFont)
        text_w, text_h, *_ = _text_bbox(text, draw=probe, font=font, stroke_width=0)
        if text_w + pad_x * 2 <= target_width:
            break
        font_size = max(13, int(font_size * 0.9))
    text_w, text_h, *_ = _text_bbox(text, draw=probe, font=font, stroke_width=0)
    image_w = min(target_width, text_w + pad_x * 2)
    image_h = text_h + pad_y * 2
    image = Image.new('RGBA', (image_w, image_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    x = max(0, image_w - text_w - pad_x)
    y = pad_y
    draw.text(
        (x + 1, y + 1),
        text,
        font=font,  # type: ignore[arg-type]
        fill=(0, 0, 0, 90),
    )
    draw.text(
        (x, y),
        text,
        font=font,  # type: ignore[arg-type]
        fill=(255, 255, 255, 220),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 85),
    )
    return np.array(image)

def _render_branded_news_overlay_image(
    *,
    headline: str,
    label: str,
    width: int,
    height: int,
    accent_color: tuple[int, int, int],
    style: str,
    show_date_badge: bool,
    show_map_background: bool,
) -> object:
    """Render a transparent branded news package overlay as an RGBA array."""
    try:
        from datetime import datetime

        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for overlay rendering.") from exc

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    compact = style == "compact_brand_strip"
    accent = accent_color

    if show_map_background:
        _draw_map_pattern(draw, width=width, height=height, accent_color=accent)

    band_top = int(height * (0.74 if compact else 0.62))
    band_height = max(1, height - band_top)
    for offset in range(band_height):
        ratio = offset / max(band_height - 1, 1)
        alpha = int((55 if compact else 35) + ratio * (170 if compact else 205))
        y = band_top + offset
        draw.line((0, y, width, y), fill=(*accent, min(alpha, 235)))

    top_pad = max(22, width // 28)
    logo_font = _load_font(max(24, width // 28), image_font=ImageFont)
    small_font = _load_font(max(18, width // 44), image_font=ImageFont)
    label_text = _normalize_draw_text(label or "NEWSFLOW").strip().upper()[:18]
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    label_w, label_h, *_ = _text_bbox(
        label_text, draw=probe, font=logo_font, stroke_width=0
    )
    pill_pad_x = max(18, width // 48)
    pill_pad_y = max(10, width // 90)
    pill = (
        top_pad,
        top_pad,
        top_pad + label_w + pill_pad_x * 2,
        top_pad + label_h + pill_pad_y * 2,
    )
    draw.rounded_rectangle(
        pill,
        radius=max(16, (pill[3] - pill[1]) // 2),
        fill=(*accent, 242),
    )
    draw.text(
        (pill[0] + pill_pad_x, pill[1] + pill_pad_y),
        label_text,
        font=logo_font,  # type: ignore[arg-type]
        fill=(255, 255, 255, 255),
    )

    if show_date_badge:
        date_text = datetime.now().astimezone().strftime("%d/%m/%Y")
        date_w, date_h, *_ = _text_bbox(
            date_text, draw=probe, font=small_font, stroke_width=0
        )
        date_pad_x = max(14, width // 64)
        date_pad_y = max(8, width // 120)
        bottom_pad = max(22, width // 28)
        badge = (
            bottom_pad,
            height - bottom_pad - date_h - date_pad_y * 2,
            bottom_pad + date_w + date_pad_x * 2,
            height - bottom_pad,
        )
        draw.rounded_rectangle(
            badge,
            radius=max(12, (badge[3] - badge[1]) // 2),
            fill=(255, 255, 255, 225),
        )
        draw.text(
            (badge[0] + date_pad_x, badge[1] + date_pad_y),
            date_text,
            font=small_font,  # type: ignore[arg-type]
            fill=(*accent, 255),
        )

    headline_text = " ".join(_normalize_draw_text(headline or label_text).split()).upper()
    max_text_width = int(width * 0.86)
    font_size = max(44, width // (15 if compact else 12))
    max_lines = 2 if compact else 3
    lines: list[str] = []
    headline_font = _load_font(font_size, image_font=ImageFont)
    for _ in range(8):
        headline_font = _load_font(font_size, image_font=ImageFont)
        lines = _wrap_text(headline_text, max_text_width, draw=probe, font=headline_font)
        too_wide = any(
            _text_bbox(line, draw=probe, font=headline_font, stroke_width=0)[0]
            > max_text_width
            for line in lines
        )
        if len(lines) <= max_lines and not too_wide:
            break
        font_size = max(34, int(font_size * 0.9))
    lines = lines or [label_text]
    line_heights = [
        _text_bbox(line or " ", draw=probe, font=headline_font, stroke_width=0)[1]
        for line in lines
    ]
    gap = max(8, font_size // 5)
    block_h = sum(line_heights) + gap * max(0, len(lines) - 1)
    y = band_top + max(24, int((band_height - block_h) * (0.45 if compact else 0.38)))
    x = (width - max_text_width) // 2
    draw.line(
        (x, max(band_top + 18, y - gap), x + max_text_width, max(band_top + 18, y - gap)),
        fill=(255, 255, 255, 135),
        width=max(3, width // 220),
    )
    for index, line in enumerate(lines):
        draw.text(
            (x, y),
            line,
            font=headline_font,  # type: ignore[arg-type]
            fill=(255, 255, 255, 255),
            stroke_width=max(1, width // 360),
            stroke_fill=(0, 0, 0, 125),
        )
        y += line_heights[index] + gap

    return np.array(image)

def _draw_map_pattern(
    draw: object,
    *,
    width: int,
    height: int,
    accent_color: tuple[int, int, int],
) -> None:
    """Draw a subtle abstract world-map/globe pattern on the overlay."""
    line = (*accent_color, 38)
    thin = max(1, width // 420)
    center_x = int(width * 0.62)
    center_y = int(height * 0.28)
    globe_w = int(width * 0.72)
    globe_h = int(height * 0.30)
    left = center_x - globe_w // 2
    top = center_y - globe_h // 2
    right = center_x + globe_w // 2
    bottom = center_y + globe_h // 2

    draw.ellipse((left, top, right, bottom), outline=line, width=thin)  # type: ignore[attr-defined]
    for idx in range(1, 4):
        inset_x = int(globe_w * idx / 10)
        draw.arc(
            (left + inset_x, top, right - inset_x, bottom),
            start=90,
            end=270,
            fill=line,
            width=thin,
        )  # type: ignore[attr-defined]
        draw.arc(
            (left + inset_x, top, right - inset_x, bottom),
            start=-90,
            end=90,
            fill=line,
            width=thin,
        )  # type: ignore[attr-defined]
    for idx in range(1, 4):
        y = top + int(globe_h * idx / 4)
        draw.arc(
            (left, y - globe_h // 6, right, y + globe_h // 6),
            start=0,
            end=360,
            fill=line,
            width=thin,
        )  # type: ignore[attr-defined]

    land = (*accent_color, 30)
    shapes = (
        ((left + int(globe_w * 0.18), top + int(globe_h * 0.35)), 42),
        ((left + int(globe_w * 0.38), top + int(globe_h * 0.50)), 34),
        ((left + int(globe_w * 0.62), top + int(globe_h * 0.42)), 48),
        ((left + int(globe_w * 0.76), top + int(globe_h * 0.56)), 28),
    )
    for (cx, cy), radius in shapes:
        rx = max(10, int(radius * width / 1080))
        ry = max(8, int(rx * 0.58))
        draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=land)  # type: ignore[attr-defined]

def _render_text_image(
    text: str,
    *,
    width: int,
    font_size: int,
    align: str,
    fill: tuple[int, int, int, int],
    stroke_fill: tuple[int, int, int, int] | None,
    stroke_width: int,
    padding: int,
    background: tuple[int, int, int, int] = (0, 0, 0, 0),
    max_lines: int | None = None,
    shadow: bool = False,
    requested_font: str = "",
) -> object:
    """Render wrapped text to an RGBA numpy array without ImageMagick."""
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - dependencies are installed
        raise RenderError("Pillow and numpy are required for text rendering.") from exc

    text = _normalize_draw_text(text)

    draw_probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    requested_font_size = max(1, int(font_size or 1))
    min_font_size = max(24, int(requested_font_size * 0.72))
    active_font_size = requested_font_size
    while True:
        font = _load_font(active_font_size, image_font=ImageFont, requested_font=requested_font)
        shadow_offset = max(2, active_font_size // 18) if shadow else 0
        max_text_width = max(1, width - padding * 2 - shadow_offset)
        lines = _wrap_text(text, max_text_width, draw=draw_probe, font=font)
        if max_lines is None or max_lines <= 0 or len(lines) <= max_lines:
            lines = _limit_lines(lines, max_lines)
            break
        if active_font_size <= min_font_size:
            break
        active_font_size = max(min_font_size, active_font_size - 2)
    line_heights = [
        _text_bbox(line or " ", draw=draw_probe, font=font, stroke_width=stroke_width)[1]
        for line in lines
    ]
    line_gap = max(4, active_font_size // 5)
    text_height = sum(line_heights) + line_gap * max(0, len(lines) - 1)
    height = max(active_font_size + padding * 2, text_height + padding * 2 + shadow_offset)
    image = Image.new("RGBA", (width, height), background)
    draw = ImageDraw.Draw(image)

    y = padding
    for index, line in enumerate(lines):
        text_width = _text_bbox(
            line or " ", draw=draw, font=font, stroke_width=stroke_width
        )[0]
        x = (width - text_width) // 2 if align == "center" else padding
        if shadow:
            draw.text(
                (x + shadow_offset, y + shadow_offset),
                line,
                font=font,  # type: ignore[arg-type]
                fill=(0, 0, 0, 150),
                stroke_width=stroke_width,
                stroke_fill=stroke_fill,
            )
        draw.text(
            (x, y),
            line,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
        )
        y += line_heights[index] + line_gap

    return np.array(image)


def _load_font(font_size: int, *, image_font: object, requested_font: str = "") -> object:
    """Load a bold TrueType font optimized for Vietnamese news captions."""
    candidates = []
    if requested_font:
        candidates.append(requested_font)
    candidates.extend([
        # Prefer bold Vietnamese-friendly fonts for Kenh14-style captions.
        "C:/Windows/Fonts/Montserrat-Bold.ttf",
        "C:/Windows/Fonts/Montserrat-ExtraBold.ttf",
        "C:/Windows/Fonts/BeVietnamPro-Bold.ttf",
        "C:/Windows/Fonts/BeVietnamPro-ExtraBold.ttf",
        "C:/Windows/Fonts/NotoSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "DejaVuSans-Bold.ttf",
        "arial.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ])
    for candidate in candidates:
        try:
            return image_font.truetype(candidate, font_size)  # type: ignore[attr-defined]
        except OSError:
            continue
    return image_font.load_default()  # type: ignore[attr-defined]


def _wrap_text(text: str, max_width: int, *, draw: object, font: object) -> list[str]:
    """Greedily wrap text to fit ``max_width`` pixels."""
    text = _normalize_draw_text(text)
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if _text_bbox(candidate, draw=draw, font=font, stroke_width=0)[0] <= max_width:
            current = candidate
            continue
        lines.append(current)
        current = word
    lines.append(current)
    return lines


def _text_bbox(
    text: str, *, draw: object, font: object, stroke_width: int
) -> tuple[int, int, int, int]:
    """Return text width, height, x offset, and y offset."""
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)  # type: ignore[attr-defined]
    return (
        int(bbox[2] - bbox[0]),
        int(bbox[3] - bbox[1]),
        int(bbox[0]),
        int(bbox[1]),
    )








