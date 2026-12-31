"""Adapter layer wrapping the official ``yt-dlp`` Python API.

Centralizes import of ``yt_dlp`` so the rest of the app can target a stable
service interface even when the dependency is missing in dev installs. The
service offers blocking calls (``analyze_url``, ``download_job``); the queue
manager threads multiple jobs together with cancellation hooks.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.video_downloader.error_classifier import (
    ClassifiedError,
    classify_error,
    redact_sensitive,
)
from app_newsflow_legacy.services.video_downloader.options_builder import (
    DownloadConfig,
    build_yt_dlp_options,
)
from app_newsflow_legacy.services.video_downloader.url_utils import detect_platform, normalize_url

logger = get_logger(__name__)

AUDIO_REQUIRED_FORMAT_SELECTOR = (
    "bv*[vcodec!=none]+ba[acodec!=none]/best*[vcodec!=none][acodec!=none]"
)
TIKTOK_AUDIO_SAFE_FORMAT_SELECTOR = (
    "best*[vcodec^=h264][acodec!=none]/"
    "best*[vcodec!=none][acodec!=none]/"
    "bv*[vcodec!=none]+ba[acodec!=none]"
)

# yt-dlp is imported lazily so importing this module never fails when the
# dependency is missing. The first call to a service method that needs it will
# raise a clear DependencyError instead of an ImportError surfaced from a deep
# call site.
_YTDLP_MODULE: Any | None = None
_YTDLP_IMPORT_ERROR: BaseException | None = None


def _load_yt_dlp() -> Any:
    """Import yt-dlp on demand and cache the module."""
    global _YTDLP_MODULE, _YTDLP_IMPORT_ERROR
    if _YTDLP_MODULE is not None:
        return _YTDLP_MODULE
    if _YTDLP_IMPORT_ERROR is not None:
        raise _YTDLP_IMPORT_ERROR
    try:
        import yt_dlp  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - environment dependent
        _YTDLP_IMPORT_ERROR = exc
        raise
    _YTDLP_MODULE = yt_dlp
    return yt_dlp


@dataclass(frozen=True)
class DependencyStatus:
    """Snapshot of the runtime tooling the downloader relies on."""

    ytdlp_available: bool
    ytdlp_version: str | None
    ffmpeg_available: bool
    ffmpeg_path: str | None
    ffprobe_available: bool
    ffprobe_path: str | None
    js_runtime_available: bool


@dataclass
class ProgressEvent:
    """One progress tick emitted by yt-dlp."""

    job_id: int | None
    status: str
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    speed: float | None = None
    eta: int | None = None
    filename: str | None = None
    raw: dict[str, Any] | None = None


class YtDlpDependencyError(RuntimeError):
    """Raised when a yt-dlp call cannot proceed because of missing tooling."""


class _YtDlpLoggerAdapter:
    """Forwards yt-dlp messages to the application logger with redaction."""

    def __init__(self, logger_name: str = "video_downloader") -> None:
        self._logger = logging.getLogger(logger_name)

    def debug(self, msg: str) -> None:
        if msg.startswith("[debug] "):
            self._logger.debug(redact_sensitive(msg))
        else:
            self._logger.info(redact_sensitive(msg))

    def info(self, msg: str) -> None:
        self._logger.info(redact_sensitive(msg))

    def warning(self, msg: str) -> None:
        self._logger.warning(redact_sensitive(msg))

    def error(self, msg: str) -> None:
        self._logger.error(redact_sensitive(msg))


class YtDlpService:
    """Wrap the official yt-dlp API with cancellation, hooks, and logging."""

    def __init__(self, *, ffmpeg_path: str | None = None) -> None:
        self._ffmpeg_path = ffmpeg_path
        self._cancel_events: dict[int, threading.Event] = {}
        self._cancel_lock = threading.Lock()

    # --- Public introspection ------------------------------------------------

    def check_dependencies(self) -> DependencyStatus:
        """Return a :class:`DependencyStatus` describing the local toolchain."""
        ytdlp_version = self._get_yt_dlp_version()
        ffmpeg_path = self._resolve_executable(self._ffmpeg_path, "ffmpeg")
        ffprobe_path = self._resolve_sibling_tool(ffmpeg_path, "ffprobe")
        if ffprobe_path is None:
            ffprobe_path = self._resolve_executable(None, "ffprobe")
        js_runtime = bool(shutil.which("node") or shutil.which("deno"))
        return DependencyStatus(
            ytdlp_available=ytdlp_version is not None,
            ytdlp_version=ytdlp_version,
            ffmpeg_available=ffmpeg_path is not None,
            ffmpeg_path=ffmpeg_path,
            ffprobe_available=ffprobe_path is not None,
            ffprobe_path=ffprobe_path,
            js_runtime_available=js_runtime,
        )

    def _get_yt_dlp_version(self) -> str | None:
        try:
            module = _load_yt_dlp()
            return getattr(getattr(module, "version", None), "__version__", None)
        except Exception:
            return None

    def get_version(self) -> str | None:
        """Return the installed yt-dlp version string, or ``None``."""
        return self._get_yt_dlp_version()

    # --- Analysis ------------------------------------------------------------

    def analyze_url(
        self,
        url: str,
        config: DownloadConfig | None = None,
        *,
        max_entries: int | None = None,
    ) -> dict[str, Any]:
        """Return raw metadata for ``url`` without downloading.

        ``max_entries`` constrains expansion of large playlists/channels. The
        returned dict is the *sanitized* yt-dlp info dict so it can be
        serialized into the database.
        """
        try:
            yt_dlp = _load_yt_dlp()
        except Exception as exc:
            raise YtDlpDependencyError("yt-dlp is not installed.") from exc
        opts = build_yt_dlp_options(
            config or DownloadConfig(),
            logger=_YtDlpLoggerAdapter(),
        )
        self._apply_runtime_tools(opts)
        opts.update(
            {
                "quiet": True,
                "skip_download": True,
                "extract_flat": "in_playlist",
            }
        )
        if max_entries is not None and max_entries > 0:
            opts["playlistend"] = int(max_entries)

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                sanitized = ydl.sanitize_info(info)
        except Exception as exc:
            raise self._wrap_error(exc) from exc

        sanitized.setdefault("normalized_url", normalize_url(url))
        sanitized.setdefault(
            "platform", sanitized.get("extractor_key") or detect_platform(url)
        )
        return sanitized

    # --- Download ------------------------------------------------------------

    def download(
        self,
        url: str,
        config: DownloadConfig,
        *,
        job_id: int | None = None,
        output_dir: str | Path | None = None,
        output_template: str | None = None,
        progress_callback: Callable[[ProgressEvent], None] | None = None,
        postprocessor_callback: Callable[[ProgressEvent], None] | None = None,
    ) -> dict[str, Any]:
        """Download ``url`` synchronously and return yt-dlp's final info dict.

        The call respects cooperative cancellation via :meth:`cancel`. The
        resulting info dict is sanitized so it round-trips to JSON safely.
        """
        try:
            yt_dlp = _load_yt_dlp()
        except Exception as exc:
            raise YtDlpDependencyError("yt-dlp is not installed.") from exc

        cancel_event = self._register_cancel(job_id)

        def _progress_hook(d: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise _CancelledByUser()
            if progress_callback is None:
                return
            event = ProgressEvent(
                job_id=job_id,
                status=str(d.get("status", "")),
                downloaded_bytes=int(d.get("downloaded_bytes") or 0),
                total_bytes=_safe_int(d.get("total_bytes") or d.get("total_bytes_estimate")),
                speed=_safe_float(d.get("speed")),
                eta=_safe_int(d.get("eta")),
                filename=d.get("filename"),
                raw=d,
            )
            progress_callback(event)

        def _post_hook(d: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise _CancelledByUser()
            if postprocessor_callback is None:
                return
            postprocessor_callback(
                ProgressEvent(
                    job_id=job_id,
                    status=str(d.get("status", "")),
                    filename=d.get("filename") or d.get("info_dict", {}).get("filepath"),
                    raw=d,
                )
            )

        try:
            config = self._audio_safe_config_for_url(url, config)
            sanitized = self._download_with_options(
                yt_dlp,
                url,
                config,
                output_dir=output_dir,
                output_template=output_template,
                progress_hook=_progress_hook,
                postprocessor_hook=_post_hook,
            )
            if self._download_needs_audio_retry(config, sanitized):
                final_path = self._final_filepath(sanitized)
                logger.warning(
                    "Downloaded video has no audio stream; retrying with audio-required format. file=%s",
                    final_path,
                )
                retry_config = replace(
                    config,
                    custom_format_selector=self._audio_safe_selector_for_url(url),
                    duplicate_policy="overwrite",
                    no_overwrites=False,
                    output_format=(
                        "mp4"
                        if (config.output_format or "auto").lower() in {"", "auto"}
                        else config.output_format
                    ),
                    download_archive=None,
                )
                sanitized = self._download_with_options(
                    yt_dlp,
                    url,
                    retry_config,
                    output_dir=output_dir,
                    output_template=output_template,
                    progress_hook=_progress_hook,
                    postprocessor_hook=_post_hook,
                )
                if self._download_needs_audio_retry(config, sanitized):
                    retry_path = self._final_filepath(sanitized)
                    raise RuntimeError(
                        f"Downloaded file still has no audio stream after retry: {retry_path}"
                    )
        except _CancelledByUser:
            raise
        except Exception as exc:
            raise self._wrap_error(exc) from exc
        finally:
            self._clear_cancel(job_id)

        return sanitized

    def _audio_safe_config_for_url(self, url: str, config: DownloadConfig) -> DownloadConfig:
        if config.audio_only or config.custom_format_selector:
            return config
        selector = self._audio_safe_selector_for_url(url)
        if selector == AUDIO_REQUIRED_FORMAT_SELECTOR:
            return config
        return replace(config, custom_format_selector=selector)

    @staticmethod
    def _audio_safe_selector_for_url(url: str) -> str:
        if detect_platform(url) in {"tiktok", "douyin"}:
            return TIKTOK_AUDIO_SAFE_FORMAT_SELECTOR
        return AUDIO_REQUIRED_FORMAT_SELECTOR

    def _download_with_options(
        self,
        yt_dlp: Any,
        url: str,
        config: DownloadConfig,
        *,
        output_dir: str | Path | None,
        output_template: str | None,
        progress_hook: Callable[[dict[str, Any]], None],
        postprocessor_hook: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        opts = build_yt_dlp_options(
            config,
            output_dir=output_dir,
            output_template=output_template,
            progress_hook=progress_hook,
            postprocessor_hook=postprocessor_hook,
            logger=_YtDlpLoggerAdapter(),
        )
        self._apply_runtime_tools(opts)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            return ydl.sanitize_info(info)

    def cancel(self, job_id: int) -> bool:
        """Request cooperative cancellation of a running download.

        Returns True if a job with the given id was registered; False
        otherwise. The actual yt-dlp call exits at the next progress hook
        invocation by raising :class:`_CancelledByUser`.
        """
        with self._cancel_lock:
            event = self._cancel_events.get(job_id)
        if event is None:
            return False
        event.set()
        return True

    # --- Internals -----------------------------------------------------------

    def _register_cancel(self, job_id: int | None) -> threading.Event:
        event = threading.Event()
        if job_id is not None:
            with self._cancel_lock:
                self._cancel_events[job_id] = event
        return event

    def _clear_cancel(self, job_id: int | None) -> None:
        if job_id is None:
            return
        with self._cancel_lock:
            self._cancel_events.pop(job_id, None)

    def _wrap_error(self, exc: BaseException) -> Exception:
        classified = classify_error(exc)
        return YtDlpDownloadError(classified, str(exc))

    def _download_needs_audio_retry(self, config: DownloadConfig, info: dict[str, Any]) -> bool:
        if config.audio_only:
            return False
        final_path = self._final_filepath(info)
        if not final_path:
            return False
        has_audio = self._has_audio_stream(final_path)
        return has_audio is False

    @staticmethod
    def _final_filepath(info: dict[str, Any]) -> str | None:
        requested = info.get("requested_downloads") or []
        if isinstance(requested, list):
            for item in requested:
                if not isinstance(item, dict):
                    continue
                for key in ("filepath", "filename", "_filename"):
                    value = item.get(key)
                    if value:
                        return str(value)
        for key in ("filepath", "filename", "_filename"):
            value = info.get(key)
            if value:
                return str(value)
        return None

    def _has_audio_stream(self, path: str | Path) -> bool | None:
        media_path = Path(path)
        if not media_path.exists():
            return None
        ffmpeg_path = self._resolve_executable(self._ffmpeg_path, "ffmpeg")
        ffprobe_path = self._resolve_sibling_tool(ffmpeg_path, "ffprobe")
        if ffprobe_path is None:
            ffprobe_path = self._resolve_executable(None, "ffprobe")
        if not ffprobe_path:
            return None
        try:
            result = subprocess.run(
                [
                    ffprobe_path,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "csv=p=0",
                    str(media_path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort validation
            logger.warning("ffprobe audio validation failed for %s: %s", media_path, exc)
            return None
        if result.returncode != 0:
            logger.warning(
                "ffprobe could not inspect audio for %s: %s",
                media_path,
                redact_sensitive(result.stderr.strip()),
            )
            return None
        return bool(result.stdout.strip())

    @staticmethod
    def classify(exc: BaseException) -> ClassifiedError:
        """Public wrapper for :func:`classify_error` (mirrors spec naming)."""
        return classify_error(exc)

    @staticmethod
    def _resolve_executable(configured: str | None, executable: str) -> str | None:
        """Return an existing executable path for a configured command/path."""
        raw = str(configured or "").strip()
        if raw:
            path = Path(raw).expanduser()
            if path.exists():
                return str(path)
            resolved = shutil.which(raw)
            if resolved:
                return resolved
            return None
        return shutil.which(executable)

    @staticmethod
    def _resolve_sibling_tool(ffmpeg_path: str | None, executable: str) -> str | None:
        """Resolve ffprobe next to a configured ffmpeg executable when possible."""
        if not ffmpeg_path:
            return None
        base = Path(ffmpeg_path)
        candidates = [base.with_name(executable), base.with_name(f"{executable}.exe")]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
        return None

    def _apply_runtime_tools(self, opts: dict[str, Any]) -> None:
        """Inject local FFmpeg and JS runtime paths for yt-dlp."""
        ffmpeg_path = self._resolve_executable(self._ffmpeg_path, "ffmpeg")
        if ffmpeg_path:
            opts.setdefault("ffmpeg_location", ffmpeg_path)

        js_runtimes = self._resolve_js_runtimes()
        if js_runtimes:
            opts.setdefault("js_runtimes", js_runtimes)

    @staticmethod
    def _resolve_js_runtimes() -> dict[str, dict[str, str]]:
        """Return yt-dlp js_runtimes entries for installed local runtimes."""
        runtimes: dict[str, dict[str, str]] = {}
        for name in ("deno", "node", "quickjs", "bun"):
            path = shutil.which(name)
            if path:
                runtimes[name] = {"path": path}
        return runtimes


class YtDlpDownloadError(RuntimeError):
    """A yt-dlp call failed; carries a classified error for the UI."""

    def __init__(self, classified: ClassifiedError, original_message: str) -> None:
        super().__init__(classified.title)
        self.classified = classified
        self.original_message = redact_sensitive(original_message)


class _CancelledByUser(Exception):
    """Internal sentinel used to bubble out of yt-dlp's progress hook."""


def _safe_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def open_in_file_manager(path: str | Path) -> bool:
    """Open ``path`` in the OS file manager. Returns True on success."""
    try:
        target = Path(path)
        if not target.exists():
            target = target.parent
        if not target.exists():
            return False
        import os
        import sys

        if sys.platform.startswith("win"):
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", str(target)], check=False)
        else:
            subprocess.run(["xdg-open", str(target)], check=False)
        return True
    except Exception as exc:  # pragma: no cover - desktop integration
        logger.warning("Failed to open path in file manager: %s", exc)
        return False


__all__ = [
    "DependencyStatus",
    "ProgressEvent",
    "YtDlpDependencyError",
    "YtDlpDownloadError",
    "YtDlpService",
    "open_in_file_manager",
]
