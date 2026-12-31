from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import random
import re
import shutil
import time
import wave
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from app.core.models.errors import AppError, ProviderError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.tts_provider_system import (
    EDGE_PROVIDER,
    ELEVENLABS_PROVIDER,
    FPT_PROVIDER,
    MELO_PROVIDER,
    NGHITTS_PROVIDER,
    PIPER_PROVIDER,
    FallbackTtsRuntimeProvider,
    canonical_provider_id,
    provider_parallelism_limit,
    rate_to_speed,
)

logger = logging.getLogger(__name__)


class TtsService(ABC):
    file_extension = "wav"
    min_audio_bytes = 128
    provider_parallelism_limit = 1

    @abstractmethod
    def synthesize_text(
        self, text: str, output_path: str, *, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz"
    ) -> str:
        raise NotImplementedError

    def _segment_text(self, segment: SubtitleSegment, *, use_translation: bool) -> str:
        return segment.translation if use_translation and segment.translation else segment.text

    def _cache_signature(self, text: str, *, voice: str, rate: str, pitch: str) -> str:
        payload = json.dumps(
            {
                "text": " ".join(str(text or "").split()),
                "voice": str(voice or ""),
                "rate": str(rate or "+0%"),
                "pitch": str(pitch or "+0Hz"),
                "provider": self.__class__.__name__,
                "extension": self.file_extension,
                "version": 2,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()

    def _load_manifest(self, output: Path) -> dict[str, str]:
        manifest_path = output / ".tts_manifest.json"
        if not manifest_path.exists():
            return {}
        with contextlib.suppress(Exception):
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(key): str(value) for key, value in data.items()}
        return {}

    def _save_manifest(self, output: Path, manifest: dict[str, str]) -> None:
        manifest_path = output / ".tts_manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    def _cache_valid(
        self,
        path: Path,
        signature: str,
        manifest: dict[str, str],
        *,
        reuse_cache: bool,
    ) -> bool:
        return reuse_cache and self._valid_audio_file(path) and manifest.get(path.name) == signature

    def _content_cache_path(self, output: Path, signature: str) -> Path:
        return output / ".tts_cache" / f"{signature}.{self.file_extension}"

    def _valid_audio_file(self, path: Path) -> bool:
        if not path.exists() or path.stat().st_size <= self.min_audio_bytes:
            return False
        if path.suffix.lower() == ".wav":
            try:
                with wave.open(str(path), "rb") as wav:
                    return wav.getnchannels() >= 1 and wav.getframerate() > 0 and wav.getnframes() > 0
            except Exception:
                return False
        return True

    def _discard_bad_cache(self, path: Path) -> None:
        with contextlib.suppress(Exception):
            if path.exists():
                path.unlink()

    def _reuse_cached_segment(
        self,
        output: Path,
        segment_path: Path,
        signature: str,
        manifest: dict[str, str],
        *,
        reuse_cache: bool,
    ) -> bool:
        if not reuse_cache:
            self._discard_bad_cache(segment_path)
            return False
        if self._cache_valid(segment_path, signature, manifest, reuse_cache=True):
            return True
        if segment_path.exists():
            logger.info("TTS segment cache invalid: %s", segment_path)
            self._discard_bad_cache(segment_path)

        content_path = self._content_cache_path(output, signature)
        if self._valid_audio_file(content_path):
            segment_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(content_path, segment_path)
            manifest[segment_path.name] = signature
            logger.info("TTS content cache reused: %s -> %s", content_path, segment_path)
            return True
        if content_path.exists():
            logger.info("TTS content cache invalid: %s", content_path)
            self._discard_bad_cache(content_path)
        return False

    def _store_segment_cache(
        self,
        output: Path,
        segment_path: Path,
        signature: str,
        manifest: dict[str, str],
    ) -> None:
        if not self._valid_audio_file(segment_path):
            self._discard_bad_cache(segment_path)
            raise ProviderError(f"TTS không tạo được file audio hợp lệ: {segment_path}")
        content_path = self._content_cache_path(output, signature)
        content_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._valid_audio_file(content_path):
            tmp_path = content_path.with_name(f"{content_path.name}.{segment_path.stem}.tmp")
            shutil.copy2(segment_path, tmp_path)
            with contextlib.suppress(FileExistsError):
                tmp_path.replace(content_path)
            self._discard_bad_cache(tmp_path)
        manifest[segment_path.name] = signature

    def synthesize_track(
        self,
        track: SubtitleTrack,
        output_dir: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        use_translation: bool = True,
        parallelism: int | None = None,
        reuse_cache: bool = True,
        on_progress: Callable[[int, int, float], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[str]:
        del parallelism
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        manifest = self._load_manifest(output)
        total = len(track.segments)
        started_at = time.monotonic()
        if on_progress:
            on_progress(0, total, 0.0)
        for index, segment in enumerate(track.segments, start=1):
            if should_cancel and should_cancel():
                raise AppError("Đã hủy tạo giọng đọc")
            text = self._segment_text(segment, use_translation=use_translation)
            segment_path = output / f"tts_{index:04}.{self.file_extension}"
            signature = self._cache_signature(text, voice=voice, rate=rate, pitch=pitch)
            if not self._reuse_cached_segment(output, segment_path, signature, manifest, reuse_cache=reuse_cache):
                self.synthesize_text(text, str(segment_path), voice=voice, rate=rate, pitch=pitch)
                self._store_segment_cache(output, segment_path, signature, manifest)
            paths.append(str(segment_path))
            if on_progress:
                on_progress(index, total, time.monotonic() - started_at)
        self._save_manifest(output, manifest)
        return paths


class EdgeTtsService(TtsService):
    file_extension = "mp3"
    parallelism = 4
    provider_parallelism_limit = 8
    max_retries = 3

    async def _save_edge_audio(
        self,
        edge_tts,
        text: str,
        output_path: str,
        *,
        voice: str,
        rate: str,
        pitch: str,
        should_cancel: Callable[[], bool] | None = None,
    ) -> None:
        output = Path(output_path)
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            if should_cancel and should_cancel():
                raise AppError("Đã hủy tạo giọng đọc")
            try:
                communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch)
                await communicate.save(output_path)
                if output.exists() and output.stat().st_size > 128:
                    return
                raise ProviderError("edge-tts không trả về dữ liệu audio hợp lệ")
            except Exception as exc:
                last_error = exc
                with contextlib.suppress(Exception):
                    if output.exists() and output.stat().st_size <= 128:
                        output.unlink()
                if attempt >= self.max_retries:
                    break
                delay = _retry_backoff_seconds(attempt)
                logger.warning(
                    "edge-tts retry %s/%s voice=%s chars=%s sleep=%.2fs reason=%s",
                    attempt,
                    self.max_retries,
                    voice,
                    len(text),
                    delay,
                    _safe_error(exc),
                )
                await asyncio.sleep(delay)
        if last_error is not None:
            raise last_error
        raise ProviderError("edge-tts không trả về audio")

    def synthesize_text(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "vi-VN-NamMinhNeural",
        rate: str = "+12%",
        pitch: str = "+4Hz",
    ) -> str:
        try:
            import edge_tts
        except ImportError as exc:
            raise ProviderError("Chưa cài edge-tts") from exc

        async def _run() -> None:
            await self._save_edge_audio(
                edge_tts,
                text,
                output_path,
                voice=voice,
                rate=rate,
                pitch=pitch,
            )

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        asyncio.run(_run())
        return output_path

    def synthesize_track(
        self,
        track: SubtitleTrack,
        output_dir: str,
        *,
        voice: str = "vi-VN-NamMinhNeural",
        rate: str = "+12%",
        pitch: str = "+4Hz",
        use_translation: bool = True,
        parallelism: int | None = None,
        reuse_cache: bool = True,
        on_progress: Callable[[int, int, float], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[str]:
        try:
            import edge_tts
        except ImportError as exc:
            raise ProviderError("Chưa cài edge-tts") from exc

        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        total = len(track.segments)
        started_at = time.monotonic()
        paths = [str(output / f"tts_{index:04}.{self.file_extension}") for index in range(1, total + 1)]
        manifest = self._load_manifest(output)
        signatures: list[str] = []
        pending: list[tuple[int, SubtitleSegment, str]] = []
        for index, segment in enumerate(track.segments):
            if should_cancel and should_cancel():
                raise AppError("Đã hủy tạo giọng đọc")
            text = self._segment_text(segment, use_translation=use_translation)
            signature = self._cache_signature(text, voice=voice, rate=rate, pitch=pitch)
            signatures.append(signature)
            path = Path(paths[index])
            if not self._reuse_cached_segment(output, path, signature, manifest, reuse_cache=reuse_cache):
                pending.append((index, segment, text))
        if on_progress:
            on_progress(0, total, 0.0)

        async def _run_all() -> None:
            requested_workers = int(parallelism or self.parallelism)
            worker_count = max(1, min(requested_workers, self.provider_parallelism_limit))
            semaphore = asyncio.Semaphore(worker_count)
            completed = total - len(pending)
            if completed and on_progress:
                on_progress(completed, total, time.monotonic() - started_at)

            async def _run_one(index: int, text: str) -> None:
                nonlocal completed
                async with semaphore:
                    await self._save_edge_audio(
                        edge_tts,
                        text,
                        paths[index],
                        voice=voice,
                        rate=rate,
                        pitch=pitch,
                        should_cancel=should_cancel,
                    )
                    self._store_segment_cache(output, Path(paths[index]), signatures[index], manifest)
                completed += 1
                if on_progress:
                    on_progress(completed, total, time.monotonic() - started_at)

            await asyncio.gather(*(_run_one(index, text) for index, _segment, text in pending))

        asyncio.run(_run_all())
        self._save_manifest(output, manifest)
        return paths


class Pyttsx3TtsService(TtsService):
    def synthesize_text(
        self, text: str, output_path: str, *, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz"
    ) -> str:
        try:
            import pyttsx3
        except ImportError as exc:
            raise ProviderError("Chưa cài pyttsx3") from exc
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        engine = pyttsx3.init()
        if voice:
            with contextlib.suppress(Exception):
                engine.setProperty("voice", voice)
        with contextlib.suppress(Exception):
            rate_value = int(rate.replace("%", "").replace("+", "")) if rate else 0
            current_rate = int(engine.getProperty("rate") or 200)
            engine.setProperty("rate", max(80, current_rate + rate_value))
        engine.save_to_file(text, output_path)
        engine.runAndWait()
        return output_path

    def synthesize_track(
        self,
        track: SubtitleTrack,
        output_dir: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        use_translation: bool = True,
        parallelism: int | None = None,
        reuse_cache: bool = True,
        on_progress: Callable[[int, int, float], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[str]:
        del parallelism
        try:
            import pyttsx3
        except ImportError as exc:
            raise ProviderError("Chưa cài pyttsx3") from exc

        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        total = len(track.segments)
        started_at = time.monotonic()
        manifest = self._load_manifest(output)
        if on_progress:
            on_progress(0, total, 0.0)

        engine = pyttsx3.init()
        if voice:
            with contextlib.suppress(Exception):
                engine.setProperty("voice", voice)
        with contextlib.suppress(Exception):
            rate_value = int(rate.replace("%", "").replace("+", "")) if rate else 0
            current_rate = int(engine.getProperty("rate") or 200)
            engine.setProperty("rate", max(80, current_rate + rate_value))

        paths: list[str] = []
        for index, segment in enumerate(track.segments, start=1):
            if should_cancel and should_cancel():
                raise AppError("Đã hủy tạo giọng đọc")
            text = self._segment_text(segment, use_translation=use_translation)
            segment_path = output / f"tts_{index:04}.{self.file_extension}"
            signature = self._cache_signature(text, voice=voice, rate=rate, pitch=pitch)
            if not self._reuse_cached_segment(output, segment_path, signature, manifest, reuse_cache=reuse_cache):
                engine.save_to_file(text, str(segment_path))
                engine.runAndWait()
                self._store_segment_cache(output, segment_path, signature, manifest)
            paths.append(str(segment_path))
            if on_progress:
                on_progress(index, total, time.monotonic() - started_at)
        with contextlib.suppress(Exception):
            engine.stop()
        self._save_manifest(output, manifest)
        return paths


class SilentWavTtsService(TtsService):
    """Provider dự phòng offline để giữ timing khi chưa có TTS thật."""

    def synthesize_text(
        self, text: str, output_path: str, *, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz"
    ) -> str:
        del text, voice, rate, pitch
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with wave.open(output_path, "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 16000)
        return output_path


class ProviderBackedTtsService(TtsService):
    """TtsService adapter backed by the shared provider/fallback system."""

    def __init__(
        self,
        preferred_provider: str = MELO_PROVIDER,
        *,
        piper_path: str = "piper",
        piper_model_path: str = "",
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        nghitts_enabled: bool = False,
        nghitts_mode: str = "local",
        nghitts_url: str = "http://localhost:5173",
        nghitts_model_dir: str = "third_party/nghitts/public/tts-model/vi",
        nghitts_fallback_edge_tts: bool = True,
        fpt_api_key: str = "",
        elevenlabs_api_key: str = "",
    ):
        self.preferred_provider = canonical_provider_id(preferred_provider or MELO_PROVIDER)
        self.runtime_provider = FallbackTtsRuntimeProvider(
            self.preferred_provider,
            piper_path=piper_path,
            piper_model_path=piper_model_path,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            nghitts_enabled=nghitts_enabled,
            nghitts_mode=nghitts_mode,
            nghitts_url=nghitts_url,
            nghitts_model_dir=nghitts_model_dir,
            nghitts_fallback_edge_tts=nghitts_fallback_edge_tts,
            fpt_api_key=fpt_api_key,
            elevenlabs_api_key=elevenlabs_api_key,
            enable_cache=False,
        )
        self.file_extension = (
            "mp3" if self.preferred_provider in {EDGE_PROVIDER, FPT_PROVIDER, ELEVENLABS_PROVIDER} else "wav"
        )
        self.provider_parallelism_limit = provider_parallelism_limit(self.preferred_provider)

    def synthesize(
        self,
        text: str,
        voice: str,
        speed: float,
        output_path: str,
        *,
        rate: str = "",
        pitch: str = "+0Hz",
    ) -> str:
        return self.runtime_provider.synthesize(
            text,
            output_path,
            voice=voice,
            rate=rate or _rate_from_speed(speed),
            pitch=pitch,
            speed=speed,
        )

    def synthesize_text(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
    ) -> str:
        return self.synthesize(text, voice, rate_to_speed(rate), output_path, rate=rate, pitch=pitch)

    def _cache_signature(self, text: str, *, voice: str, rate: str, pitch: str) -> str:
        payload = json.dumps(
            {
                "text": " ".join(str(text or "").split()),
                "voice": str(voice or ""),
                "rate": str(rate or "+0%"),
                "pitch": str(pitch or "+0Hz"),
                "provider": self.preferred_provider,
                "fallback": [MELO_PROVIDER, PIPER_PROVIDER, EDGE_PROVIDER, FPT_PROVIDER, ELEVENLABS_PROVIDER],
                "extension": self.file_extension,
                "version": 1,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def make_tts_service(name: str, **provider_kwargs: object) -> TtsService:
    provider = canonical_provider_id(name or MELO_PROVIDER)
    if provider in {MELO_PROVIDER, PIPER_PROVIDER, NGHITTS_PROVIDER, EDGE_PROVIDER, FPT_PROVIDER, ELEVENLABS_PROVIDER}:
        return ProviderBackedTtsService(provider, **provider_kwargs)
    if name == "edge-tts-legacy":
        return EdgeTtsService()
    if name == "silent":
        return SilentWavTtsService()
    return Pyttsx3TtsService()


def _rate_from_speed(speed: float) -> str:
    percent = int(round((float(speed or 1.0) - 1.0) * 100))
    return f"{percent:+d}%"


def _retry_backoff_seconds(attempt: int, *, base: float = 0.75, cap: float = 6.0, jitter: float = 0.25) -> float:
    delay = min(cap, base * (2 ** max(0, int(attempt) - 1)))
    if jitter <= 0:
        return delay
    return delay + random.uniform(0.0, jitter)


def _safe_error(exc: Exception) -> str:
    text = str(exc)
    text = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", text, flags=re.IGNORECASE)
    text = re.sub(r"(api[_-]?key|token|secret)=([^\s&]+)", r"\1=***", text, flags=re.IGNORECASE)
    return text[:300]
