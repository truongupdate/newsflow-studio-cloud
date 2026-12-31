"""Voice generation service (Requirement 9).

File: app/services/voice_service.py
Purpose: Convert a script's narration into a normalized MP3 narration track.
    Audio is cached by ``sha256(text + voice_id)`` so identical requests never
    re-synthesize (Property 6), normalized with FFmpeg to ~-14 LUFS / 128 kbps /
    44.1 kHz, probed for duration with ffprobe, and recorded in the voices table
    per article. A preview path produces a temporary MP3 for inline playback.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app_newsflow_legacy.core.exceptions import TTSProviderError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.audio_cache import AudioCache
from app_newsflow_legacy.services.providers.tts_provider import TTSRegistry, VoiceInfo

logger = get_logger(__name__)

__all__ = [
    "AudioNormalizer",
    "FfmpegNormalizer",
    "VoiceResult",
    "VoiceService",
    "VoiceStore",
    "compute_text_hash",
    "voice_pause_cache_text",
]

# Target loudness/encoding parameters (Requirement 9.2).
TARGET_LUFS = -14.0
TARGET_BITRATE = "128k"
TARGET_SAMPLE_RATE = 44100


def compute_text_hash(text: str, voice_id: str) -> str:
    """Return the cache key for a (text, voice_id) pair (Property 6).

    Delegates to :meth:`app.services.audio_cache.AudioCache.compute_key` so the
    voice service and the standalone audio cache share one hashing scheme.

    Args:
        text: The narration text.
        voice_id: The voice identifier.

    Returns:
        A 64-character SHA-256 hex digest of ``text + voice_id``.
    """
    return AudioCache.compute_key(text, voice_id)


def voice_pause_cache_text(
    headline_text: str,
    body_text: str,
    pause_seconds: float,
    *,
    body_start_seconds: float | None = None,
) -> str:
    """Return deterministic cache text for a headline/pause/body voice track."""
    headline = " ".join(str(headline_text or "").split())
    body = " ".join(str(body_text or "").split())
    try:
        pause = max(0.0, float(pause_seconds or 0.0))
    except (TypeError, ValueError):
        pause = 0.0
    try:
        body_start = (
            max(0.0, float(body_start_seconds))
            if body_start_seconds is not None
            else None
        )
    except (TypeError, ValueError):
        body_start = None
    if not headline:
        return body
    if not body or (pause <= 0.0 and body_start is None):
        return " ".join(part for part in (headline, body) if part).strip()
    pause_label = f"{pause:.3f}".rstrip("0").rstrip(".")
    marker = f"PAUSE_V2 {pause_label}s"
    if body_start is not None:
        body_start_label = f"{body_start:.3f}".rstrip("0").rstrip(".")
        marker = f"{marker}; BODY_START {body_start_label}s"
    return f"{headline}\n[{marker}]\n{body}"


@dataclass
class VoiceResult:
    """Outcome of synthesizing a narration track.

    Attributes:
        audio_path: Filesystem path to the normalized MP3.
        duration_sec: Detected duration in seconds.
        size_bytes: File size in bytes.
        text_hash: Cache key used.
        provider: Name of the TTS provider that produced the audio.
        cached: Whether the result was served from cache.
        body_start_seconds: Optional timestamp where body narration begins.
    """

    audio_path: Path
    duration_sec: float
    size_bytes: int
    text_hash: str
    provider: str
    cached: bool = False
    body_start_seconds: float | None = None


class AudioNormalizer(Protocol):
    """Port that normalizes raw audio bytes and probes duration."""

    async def normalize(self, raw: bytes, output_path: Path) -> None:
        """Normalize ``raw`` audio into ``output_path`` (MP3, -14 LUFS)."""
        ...

    async def probe_duration(self, path: Path) -> float:
        """Return the duration in seconds of an audio file."""
        ...

    async def concat_with_silence(
        self, audio_paths: list[Path], pause_seconds: float, output_path: Path
    ) -> None:
        """Concatenate two audio files with silence between them."""
        ...


class VoiceStore(Protocol):
    """Persistence port for voice rows (satisfied by ``VoiceRepository``)."""

    async def find_by_text_hash(self, text_hash: str) -> Any | None:
        """Return a cached voice row by its text hash, or None."""
        ...

    async def create(self, **fields: Any) -> Any:
        """Persist a new voice row and return it."""
        ...


class FfmpegNormalizer:
    """FFmpeg/ffprobe-backed :class:`AudioNormalizer`.

    Shells out to FFmpeg for loudness normalization and ffprobe for duration
    detection. Binary paths are configurable so a bundled or system FFmpeg can
    be used; in unit tests this class is replaced by a fake normalizer.
    """

    def __init__(self, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        """Initialize with binary names/paths.

        Args:
            ffmpeg: ``ffmpeg`` binary name or absolute path.
            ffprobe: ``ffprobe`` binary name or absolute path.
        """
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe

    async def normalize(self, raw: bytes, output_path: Path) -> None:
        """Normalize raw audio bytes to a loudness-normalized MP3.

        Args:
            raw: Raw input audio bytes (as returned by a TTS provider).
            output_path: Destination MP3 path.

        Raises:
            TTSProviderError: If FFmpeg is unavailable or returns an error.
        """
        if shutil.which(self._ffmpeg) is None:
            raise TTSProviderError(f"ffmpeg not found: {self._ffmpeg}")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        args = [
            self._ffmpeg,
            "-y",
            "-i",
            "pipe:0",
            "-af",
            f"loudnorm=I={TARGET_LUFS}:TP=-1.5:LRA=11",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-b:a",
            TARGET_BITRATE,
            str(output_path),
        ]
        proc = await asyncio.to_thread(
            subprocess.run,
            args,
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            raise TTSProviderError(
                f"ffmpeg normalization failed: {proc.stderr.decode(errors='ignore')[:300]}"
            )

    async def probe_duration(self, path: Path) -> float:
        """Return an audio file's duration in seconds via ffprobe.

        Args:
            path: Path to the audio file.

        Returns:
            Duration in seconds (0.0 if it cannot be parsed).

        Raises:
            TTSProviderError: If ffprobe is unavailable or fails.
        """
        if shutil.which(self._ffprobe) is None:
            raise TTSProviderError(f"ffprobe not found: {self._ffprobe}")
        args = [
            self._ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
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
            raise TTSProviderError(
                f"ffprobe failed: {proc.stderr.decode(errors='ignore')[:300]}"
            )
        try:
            return float(proc.stdout.decode().strip())
        except ValueError:
            return 0.0

    async def concat_with_silence(
        self, audio_paths: list[Path], pause_seconds: float, output_path: Path
    ) -> None:
        """Write headline + silence + body audio to ``output_path`` via FFmpeg."""
        if len(audio_paths) != 2:
            raise TTSProviderError("exactly two audio files are required for paused voice")
        if shutil.which(self._ffmpeg) is None:
            raise TTSProviderError(f"ffmpeg not found: {self._ffmpeg}")
        pause = max(0.0, float(pause_seconds or 0.0))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        filter_graph = (
            f"[0:a]aformat=sample_rates={TARGET_SAMPLE_RATE}:channel_layouts=stereo[a0];"
            f"[1:a]aformat=sample_rates={TARGET_SAMPLE_RATE}:channel_layouts=stereo[a1];"
            f"[2:a]aformat=sample_rates={TARGET_SAMPLE_RATE}:channel_layouts=stereo[a2];"
            "[a0][a1][a2]concat=n=3:v=0:a=1[a]"
        )
        args = [
            self._ffmpeg,
            "-y",
            "-i",
            str(audio_paths[0]),
            "-f",
            "lavfi",
            "-t",
            f"{pause:.3f}",
            "-i",
            f"anullsrc=r={TARGET_SAMPLE_RATE}:cl=stereo",
            "-i",
            str(audio_paths[1]),
            "-filter_complex",
            filter_graph,
            "-map",
            "[a]",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-b:a",
            TARGET_BITRATE,
            str(output_path),
        ]
        proc = await asyncio.to_thread(
            subprocess.run,
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            raise TTSProviderError(
                "ffmpeg paused voice concat failed: "
                f"{proc.stderr.decode(errors='ignore')[:300]}"
            )


# Progress callback for batch generation: (done, total).
BatchProgress = Callable[[int, int], None]


class VoiceService:
    """Generate, cache, normalize, and record narration audio (Req 9)."""

    def __init__(
        self,
        *,
        registry: TTSRegistry,
        normalizer: AudioNormalizer,
        output_dir: Path,
        store: VoiceStore | None = None,
    ) -> None:
        """Initialize the voice service.

        Args:
            registry: TTS provider registry (priority/fallback).
            normalizer: Audio normalizer/prober (FFmpeg in production).
            output_dir: Directory where generated MP3s are written.
            store: Optional voice persistence port for caching and history.
        """
        self._registry = registry
        self._normalizer = normalizer
        self._output_dir = output_dir
        self._store = store

    def list_voices(self) -> list[VoiceInfo]:
        """Return selectable voices supported by the configured TTS registry."""
        return self._registry.list_voices()

    def supports_voice(self, voice_id: str, *, provider_name: str | None = None) -> bool:
        """Return whether the active registry supports a voice/provider pair."""
        return self._registry.supports_voice(voice_id, provider_name=provider_name)

    async def generate(
        self, *, script_id: int, text: str, voice_id: str
    ) -> VoiceResult:
        """Generate (or reuse cached) narration audio for a script.

        Args:
            script_id: The source script id (recorded with the voice row).
            text: The narration text to synthesize.
            voice_id: The voice identifier.

        Returns:
            A :class:`VoiceResult`. When an identical (text, voice) was already
            generated, the cached file is returned without re-synthesizing
            (Property 6).

        Raises:
            TTSProviderError: If synthesis or normalization fails.
        """
        text_hash = compute_text_hash(text, voice_id)

        cached = await self._lookup_cache(text_hash)
        if cached is not None:
            return cached

        provider_name, raw = await self._registry.synthesize(text, voice_id)
        output_path = self._output_dir / f"{text_hash}.mp3"
        try:
            await self._normalizer.normalize(raw, output_path)
        except OSError as exc:
            output_path = self._raw_fallback_path(text_hash, raw)
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(raw)
            except OSError as write_exc:
                raise TTSProviderError(
                    f"Audio normalization failed and raw fallback could not be written: {write_exc}"
                ) from write_exc
            logger.warning(
                "Audio normalization failed; using raw TTS audio fallback: %s", exc
            )
        duration = await self._probe_duration_or_zero(output_path)
        size = output_path.stat().st_size if output_path.exists() else len(raw)

        await self._record(
            script_id=script_id,
            provider=provider_name,
            voice_id=voice_id,
            audio_path=output_path,
            duration=duration,
            size=size,
            text_hash=text_hash,
        )
        logger.info("Synthesized voice for script %s via %s", script_id, provider_name)
        return VoiceResult(
            audio_path=output_path,
            duration_sec=duration,
            size_bytes=size,
            text_hash=text_hash,
            provider=provider_name,
            cached=False,
        )

    async def generate_with_pause(
        self,
        *,
        script_id: int,
        headline_text: str,
        body_text: str,
        voice_id: str,
        pause_seconds: float,
        body_start_seconds: float | None = None,
    ) -> VoiceResult:
        """Generate headline and body separately, then insert real silence."""
        try:
            target_body_start = (
                max(0.0, float(body_start_seconds))
                if body_start_seconds is not None
                else None
            )
        except (TypeError, ValueError):
            target_body_start = None
        headline = " ".join(str(headline_text or "").split())
        body = " ".join(str(body_text or "").split())
        pause = max(0.0, float(pause_seconds or 0.0))
        if not headline or not body:
            cache_text = voice_pause_cache_text(
                headline,
                body,
                pause,
                body_start_seconds=target_body_start,
            )
            return await self.generate(script_id=script_id, text=cache_text, voice_id=voice_id)

        headline_result = await self.generate(
            script_id=script_id,
            text=headline,
            voice_id=voice_id,
        )
        effective_pause = max(0.0, pause)
        actual_body_start = headline_result.duration_sec + effective_pause
        cache_text = voice_pause_cache_text(
            headline,
            body,
            pause,
            body_start_seconds=actual_body_start,
        )
        text_hash = compute_text_hash(cache_text, voice_id)
        cached = await self._lookup_cache(text_hash)
        if cached is not None:
            cached.body_start_seconds = actual_body_start
            return cached

        body_result = await self.generate(
            script_id=script_id,
            text=body,
            voice_id=voice_id,
        )
        if effective_pause <= 0.0:
            joined = " ".join(part for part in (headline, body) if part).strip()
            return await self.generate(script_id=script_id, text=joined, voice_id=voice_id)
        output_path = self._output_dir / f"{text_hash}.mp3"
        concat = getattr(self._normalizer, "concat_with_silence", None)
        if not callable(concat):
            raise TTSProviderError("audio normalizer cannot concatenate paused voice")
        try:
            await concat(
                [Path(headline_result.audio_path), Path(body_result.audio_path)],
                effective_pause,
                output_path,
            )
        except OSError as exc:
            raise TTSProviderError(f"paused voice concat failed: {exc}") from exc

        duration = await self._probe_duration_or_zero(output_path)
        if duration <= 0.0:
            duration = headline_result.duration_sec + effective_pause + body_result.duration_sec
        size = output_path.stat().st_size if output_path.exists() else 0
        provider_name = headline_result.provider
        if body_result.provider != headline_result.provider:
            provider_name = f"{headline_result.provider}+{body_result.provider}"
        await self._record(
            script_id=script_id,
            provider=provider_name,
            voice_id=voice_id,
            audio_path=output_path,
            duration=duration,
            size=size,
            text_hash=text_hash,
        )
        logger.info("Synthesized paused voice for script %s via %s", script_id, provider_name)
        return VoiceResult(
            audio_path=output_path,
            duration_sec=duration,
            size_bytes=size,
            text_hash=text_hash,
            provider=provider_name,
            cached=False,
            body_start_seconds=actual_body_start,
        )

    def _raw_fallback_path(self, text_hash: str, raw: bytes) -> Path:
        """Return a cache path for raw TTS bytes when post-processing is blocked."""
        suffix = ".wav" if raw.startswith(b"RIFF") else ".audio"
        return self._output_dir / f"{text_hash}{suffix}"

    async def _probe_duration_or_zero(self, path: Path) -> float:
        """Probe audio duration without letting ffprobe issues block rendering."""
        try:
            return await self._normalizer.probe_duration(path)
        except Exception as exc:
            logger.warning("Audio duration probe failed for %s: %s", path, exc)
            return 0.0

    async def _lookup_cache(self, text_hash: str) -> VoiceResult | None:
        """Return a cached :class:`VoiceResult` for a hash, if present and valid."""
        if self._store is None:
            return None
        row = await self._store.find_by_text_hash(text_hash)
        if row is None:
            return None
        audio_path = Path(getattr(row, "audio_path", "") or "")
        if not audio_path.exists():
            return None
        duration = float(getattr(row, "duration_sec", 0.0) or 0.0)
        if duration <= 0.0:
            duration = await self._probe_duration_or_zero(audio_path)
        return VoiceResult(
            audio_path=audio_path,
            duration_sec=duration,
            size_bytes=int(getattr(row, "size_bytes", 0) or 0),
            text_hash=text_hash,
            provider=str(getattr(row, "provider", "cache")),
            cached=True,
        )

    async def _record(
        self,
        *,
        script_id: int,
        provider: str,
        voice_id: str,
        audio_path: Path,
        duration: float,
        size: int,
        text_hash: str,
    ) -> None:
        """Persist a voice row in the history table, if a store is configured."""
        if self._store is None:
            return
        await self._store.create(
            script_id=script_id,
            provider=provider,
            voice_id=voice_id,
            audio_path=str(audio_path),
            duration_sec=duration,
            size_bytes=size,
            text_hash=text_hash,
        )

    async def preview(self, *, text: str, voice_id: str, temp_dir: Path) -> Path:
        """Generate a temporary preview MP3 for inline playback (Req 9.4).

        The preview is not cached or recorded; it is written to ``temp_dir``.

        Args:
            text: The narration text to preview.
            voice_id: The voice identifier.
            temp_dir: Directory for the temporary preview file.

        Returns:
            Path to the generated preview MP3.

        Raises:
            TTSProviderError: If synthesis or normalization fails.
        """
        _provider, raw = await self._registry.synthesize(text, voice_id)
        temp_dir.mkdir(parents=True, exist_ok=True)
        preview_path = temp_dir / f"preview_{compute_text_hash(text, voice_id)[:12]}.mp3"
        await self._normalizer.normalize(raw, preview_path)
        return preview_path

    async def generate_batch(
        self,
        items: list[tuple[int, str, str]],
        *,
        progress: BatchProgress | None = None,
    ) -> list[VoiceResult]:
        """Generate voices for several scripts, reporting progress (Req 9.5).

        Args:
            items: List of ``(script_id, text, voice_id)`` tuples.
            progress: Optional callback invoked as ``(done, total)`` per item.

        Returns:
            The successful :class:`VoiceResult` objects. Individual failures are
            logged and skipped so one bad item does not abort the batch.
        """
        results: list[VoiceResult] = []
        total = len(items)
        for index, (script_id, text, voice_id) in enumerate(items, start=1):
            try:
                results.append(
                    await self.generate(script_id=script_id, text=text, voice_id=voice_id)
                )
            except TTSProviderError as exc:
                logger.warning("Batch voice item %s failed: %s", script_id, exc)
            if progress is not None:
                progress(index, total)
        return results


# Async fetcher type re-export point for callers wiring a real httpx fetch.
HttpFetch = Callable[[str], Awaitable[bytes]]
