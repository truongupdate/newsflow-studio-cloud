"""Translate GUI download settings into yt-dlp option dictionaries.

Single source of truth for the mapping between user-facing controls and yt-dlp
``YoutubeDL`` options. Keeping this in one place avoids the option keys leaking
into many UI files and lets us unit-test the conversion without touching the
network or yt-dlp.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --- Quality presets -------------------------------------------------------

QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "best": {
        "format": "bv*[vcodec!=none]+ba[acodec!=none]/best*[vcodec!=none][acodec!=none]"
    },
    "4k": {
        "format": "bv*[height<=2160][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=2160][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "2k": {
        "format": "bv*[height<=1440][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=1440][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "1080p": {
        "format": "bv*[height<=1080][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=1080][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "720p": {
        "format": "bv*[height<=720][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=720][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "480p": {
        "format": "bv*[height<=480][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=480][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "360p": {
        "format": "bv*[height<=360][vcodec!=none]+ba[acodec!=none]/"
        "best*[height<=360][vcodec!=none][acodec!=none]/"
        "best*[vcodec!=none][acodec!=none]"
    },
    "worst": {
        "format": "wv*[vcodec!=none]+wa[acodec!=none]/worst*[vcodec!=none][acodec!=none]"
    },
    "audio": {"format": "ba/b"},
}

OUTPUT_FORMATS = ("auto", "mp4", "mkv", "webm")
AUDIO_FORMATS = ("mp3", "m4a", "wav", "flac", "opus")
ORDER_CHOICES = ("newest", "oldest", "original")
DUPLICATE_POLICY_CHOICES = ("skip", "overwrite", "rename")
COOKIE_BROWSER_CHOICES = (
    "chrome",
    "edge",
    "firefox",
    "brave",
    "chromium",
    "opera",
    "safari",
)


@dataclass
class DownloadConfig:
    """User-facing download configuration shared across UI tabs.

    Only fields the user can actually toggle live here; computed/internal
    fields (output dir per-source, source identity) are passed alongside when
    we build the final option dict.
    """

    quality: str = "best"
    output_format: str = "auto"
    audio_only: bool = False
    audio_format: str = "mp3"
    max_fps: int | None = None
    codec_priority: str | None = None
    embed_thumbnail: bool = False
    write_thumbnail: bool = False
    embed_metadata: bool = True
    write_metadata_json: bool = False
    embed_chapters: bool = False
    write_description: bool = False
    write_subtitles: bool = False
    embed_subtitles: bool = False
    auto_subtitles: bool = False
    subtitle_languages: list[str] = field(default_factory=lambda: ["vi", "en"])
    convert_subtitles_to_srt: bool = True
    keep_temp: bool = False
    cleanup_on_success: bool = True
    output_template: str = "%(title).200s [%(id)s].%(ext)s"
    output_dir: str = ""
    duplicate_policy: str = "skip"
    skip_existing: bool = True
    continue_partial: bool = True
    retries: int = 10
    fragment_retries: int = 10
    concurrent_fragments: int = 4
    max_filesize_mb: int | None = None
    rate_limit_kib: int | None = None
    proxy: str | None = None
    cookie_strategy: str = "none"
    cookie_browser: str | None = None
    cookies_file: str | None = None
    user_agent: str | None = None
    sleep_seconds: float | None = None
    sleep_between_videos: float | None = None
    download_archive: str | None = None
    no_overwrites: bool = True
    socket_timeout: int = 30
    custom_format_selector: str | None = None
    extra_options: dict[str, Any] = field(default_factory=dict)


def _ensure_dir(path: str | Path) -> str:
    """Coerce ``path`` to an absolute string path with parents created."""
    p = Path(path).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


def build_yt_dlp_options(
    config: DownloadConfig,
    *,
    output_dir: str | Path | None = None,
    output_template: str | None = None,
    progress_hook: Any | None = None,
    postprocessor_hook: Any | None = None,
    logger: Any | None = None,
) -> dict[str, Any]:
    """Return the kwargs we will pass to ``yt_dlp.YoutubeDL``.

    Args:
        config: User-facing options.
        output_dir: Override directory; when omitted falls back to config.
        output_template: Override template; when omitted falls back to config.
        progress_hook: Callable accepting a yt-dlp progress dict.
        postprocessor_hook: Callable accepting a postprocessor dict.
        logger: yt-dlp-compatible logger (debug / info / warning / error).

    Returns:
        A plain dict of yt-dlp options. Only keys that are actually needed are
        emitted so the resulting ``YoutubeDL`` instance is minimal.
    """
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": False,
        "noplaylist": False,
        "retries": int(config.retries),
        "fragment_retries": int(config.fragment_retries),
        "concurrent_fragment_downloads": max(1, int(config.concurrent_fragments)),
        "continuedl": bool(config.continue_partial),
        "overwrites": not config.no_overwrites and config.duplicate_policy == "overwrite",
        "nooverwrites": config.duplicate_policy == "skip",
        "socket_timeout": int(config.socket_timeout),
    }

    target_dir = _ensure_dir(output_dir or config.output_dir or "downloads")
    options["paths"] = {"home": target_dir}
    options["outtmpl"] = output_template or config.output_template

    selector = _resolve_format(config)
    if selector:
        options["format"] = selector
    sort_keys = _resolve_format_sort(config)
    if sort_keys:
        options["format_sort"] = sort_keys

    merge_format = _resolve_merge_format(config)
    if merge_format:
        options["merge_output_format"] = merge_format

    if config.audio_only:
        options.setdefault("postprocessors", []).append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": config.audio_format,
                "preferredquality": "192",
            }
        )

    if config.embed_metadata:
        options.setdefault("postprocessors", []).append(
            {"key": "FFmpegMetadata", "add_metadata": True}
        )
    if config.embed_chapters:
        options.setdefault("postprocessors", []).append(
            {"key": "FFmpegMetadata", "add_chapters": True}
        )
    if config.embed_thumbnail:
        options.setdefault("postprocessors", []).append({"key": "EmbedThumbnail"})
    if config.write_thumbnail:
        options["writethumbnail"] = True
    if config.write_metadata_json:
        options["writeinfojson"] = True
    if config.write_description:
        options["writedescription"] = True

    if config.write_subtitles or config.embed_subtitles or config.auto_subtitles:
        options["writesubtitles"] = bool(config.write_subtitles or config.embed_subtitles)
        options["writeautomaticsub"] = bool(config.auto_subtitles)
        options["subtitleslangs"] = list(config.subtitle_languages or ["vi", "en"])
        if config.convert_subtitles_to_srt:
            options.setdefault("postprocessors", []).append(
                {"key": "FFmpegSubtitlesConvertor", "format": "srt"}
            )
        if config.embed_subtitles:
            options.setdefault("postprocessors", []).append({"key": "FFmpegEmbedSubtitle"})

    if config.cleanup_on_success and not config.keep_temp:
        options["clean_infojson"] = True
        options["keepvideo"] = False
    elif config.keep_temp:
        options["keepvideo"] = True

    if config.max_filesize_mb is not None and config.max_filesize_mb > 0:
        options["max_filesize"] = int(config.max_filesize_mb) * 1024 * 1024
    if config.rate_limit_kib is not None and config.rate_limit_kib > 0:
        options["ratelimit"] = int(config.rate_limit_kib) * 1024
    if config.sleep_seconds:
        options["sleep_interval_requests"] = float(config.sleep_seconds)
    if config.sleep_between_videos:
        options["sleep_interval"] = float(config.sleep_between_videos)

    if config.proxy:
        options["proxy"] = config.proxy
    if config.user_agent:
        options.setdefault("http_headers", {})["User-Agent"] = config.user_agent

    if config.cookie_strategy == "browser" and config.cookie_browser:
        options["cookiesfrombrowser"] = (config.cookie_browser, None, None, None)
    elif config.cookie_strategy == "file" and config.cookies_file:
        options["cookiefile"] = config.cookies_file

    if config.download_archive:
        options["download_archive"] = config.download_archive

    if progress_hook is not None:
        options["progress_hooks"] = [progress_hook]
    if postprocessor_hook is not None:
        options["postprocessor_hooks"] = [postprocessor_hook]
    if logger is not None:
        options["logger"] = logger

    if config.extra_options:
        for key, value in config.extra_options.items():
            options.setdefault(key, value)

    return options


def _resolve_format(config: DownloadConfig) -> str | None:
    """Return the yt-dlp ``format`` selector for ``config``."""
    if config.custom_format_selector:
        return config.custom_format_selector
    if config.audio_only:
        return "ba/b"
    preset = QUALITY_PRESETS.get(config.quality)
    return preset.get("format") if preset else None


def _resolve_format_sort(config: DownloadConfig) -> list[str]:
    """Return a yt-dlp ``format_sort`` list reflecting codec / fps prefs."""
    sort: list[str] = []
    if config.codec_priority:
        codec = config.codec_priority.lower()
        codec_map = {
            "h264": "vcodec:h264",
            "h265": "vcodec:h265",
            "hevc": "vcodec:h265",
            "av1": "vcodec:av01",
        }
        mapped = codec_map.get(codec)
        if mapped:
            sort.append(mapped)
    if config.max_fps:
        sort.append(f"fps:{int(config.max_fps)}")
    return sort


def _resolve_merge_format(config: DownloadConfig) -> str | None:
    """Return the merge container override, or ``None`` to let yt-dlp decide."""
    if config.audio_only:
        return None
    fmt = (config.output_format or "auto").lower()
    if fmt in ("", "auto"):
        return None
    if fmt not in OUTPUT_FORMATS:
        return None
    return fmt


# ---------------------------------------------------------------------------
# Built-in presets that the UI exposes as one-click buttons. Each preset is a
# partial dict applied on top of the current ``DownloadConfig`` via
# ``apply_preset``.
# ---------------------------------------------------------------------------

BUILTIN_PRESETS: dict[str, dict[str, Any]] = {
    "high_quality_video": {
        "quality": "best",
        "output_format": "mp4",
        "embed_metadata": True,
        "embed_thumbnail": True,
    },
    "video_1080p": {
        "quality": "1080p",
        "output_format": "mp4",
    },
    "small_size_video": {
        "quality": "480p",
        "output_format": "mp4",
        "codec_priority": "h264",
    },
    "audio_mp3": {
        "audio_only": True,
        "audio_format": "mp3",
        "embed_thumbnail": True,
        "embed_metadata": True,
    },
    "channel_latest": {
        "quality": "best",
        "skip_existing": True,
        "output_format": "mp4",
    },
    "channel_archive": {
        "quality": "best",
        "write_metadata_json": True,
        "write_thumbnail": True,
        "write_subtitles": True,
        "auto_subtitles": True,
        "embed_metadata": True,
    },
}


def apply_preset(config: DownloadConfig, preset_name: str) -> DownloadConfig:
    """Return a new ``DownloadConfig`` with the named preset applied on top."""
    overrides = BUILTIN_PRESETS.get(preset_name, {})
    if not overrides:
        return config
    data = config.__dict__.copy()
    data.update(overrides)
    return DownloadConfig(**data)


__all__ = [
    "AUDIO_FORMATS",
    "BUILTIN_PRESETS",
    "COOKIE_BROWSER_CHOICES",
    "DUPLICATE_POLICY_CHOICES",
    "DownloadConfig",
    "ORDER_CHOICES",
    "OUTPUT_FORMATS",
    "QUALITY_PRESETS",
    "apply_preset",
    "build_yt_dlp_options",
]
