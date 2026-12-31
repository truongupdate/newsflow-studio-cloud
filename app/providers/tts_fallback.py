from __future__ import annotations

import logging
import shutil
from pathlib import Path

from app.providers.tts_base import (
    TtsVoice,
    content_cache_key,
    parse_synthesize_request,
    provider_cache_dir,
    safe_error,
    valid_audio_file,
)

logger = logging.getLogger("ai_video_factory.tts_fallback")


class FallbackTtsProvider:
    name = "fallback"
    display_name = "Fallback TTS"

    def __init__(
        self,
        providers: list[object],
        *,
        selected_voice: str = "",
        reuse_cache: bool = True,
    ):
        self.providers = [provider for provider in providers if provider is not None]
        self.selected_voice = selected_voice
        self.reuse_cache = reuse_cache
        self.last_provider_name = ""

    def synthesize(self, text: str, *args, **kwargs) -> str:
        request = parse_synthesize_request(text, args, kwargs, default_voice=self.selected_voice)
        if not request.output_path:
            raise ValueError("Thieu output_path cho TTS fallback.")
        output = Path(request.output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        cache_path = self._cache_path(request)
        if self.reuse_cache and valid_audio_file(cache_path):
            shutil.copy2(cache_path, output)
            self.last_provider_name = "cache"
            return str(output)

        errors: list[str] = []
        for provider in self.providers:
            provider_name = str(getattr(provider, "name", provider.__class__.__name__))
            voice = self._voice_for_provider(provider, request.voice)
            try:
                provider.synthesize(
                    request.text,
                    voice=voice,
                    speed=request.speed,
                    output_path=str(output),
                    rate=request.rate,
                    pitch=request.pitch,
                )
                if not valid_audio_file(output):
                    raise RuntimeError(f"{provider_name} did not create valid audio: {output}")
                self.last_provider_name = provider_name
                if self.reuse_cache:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    if not valid_audio_file(cache_path):
                        shutil.copy2(output, cache_path)
                return str(output)
            except Exception as exc:
                with contextlib_suppress_unlink(output):
                    pass
                errors.append(f"{provider_name}: {safe_error(exc, limit=260)}")
        raise RuntimeError("Tat ca TTS provider deu loi, khong tao duoc audio. " + " | ".join(errors[-5:]))

    def list_voices(self) -> list[TtsVoice]:
        voices: list[TtsVoice] = []
        seen: set[str] = set()
        for provider in self.providers:
            method = getattr(provider, "list_voices", None)
            if not callable(method):
                continue
            try:
                for voice in method() or []:
                    key = voice.choice
                    if key in seen:
                        continue
                    seen.add(key)
                    voices.append(voice)
            except Exception as exc:
                # Liệt kê voice của một provider lỗi không nên chặn các provider khác;
                # ghi log để debug rồi bỏ qua provider này.
                provider_label = str(getattr(provider, "name", provider.__class__.__name__))
                logger.warning("Không liệt kê được voice từ provider %s: %s", provider_label, safe_error(exc))
                continue
        return voices

    def check_available(self) -> tuple[bool, str]:
        messages: list[str] = []
        for provider in self.providers:
            provider_name = str(
                getattr(provider, "display_name", getattr(provider, "name", provider.__class__.__name__))
            )
            method = getattr(provider, "check_available", None)
            if not callable(method):
                continue
            try:
                ok, message = method()
            except Exception as exc:
                ok, message = False, safe_error(exc)
            messages.append(f"{provider_name}: {'OK' if ok else 'NO'} - {message}")
            if ok:
                return True, " | ".join(messages)
        return False, " | ".join(messages) if messages else "Khong co TTS provider nao duoc cau hinh."

    def _voice_for_provider(self, provider: object, requested_voice: str) -> str:
        provider_name = str(getattr(provider, "name", "")).lower()
        source, raw_voice = _split_voice_choice(requested_voice or self.selected_voice)
        if source and source == provider_name and raw_voice:
            return raw_voice
        if not source and requested_voice and provider is self.providers[0]:
            return requested_voice
        return str(getattr(provider, "default_voice", "") or "")

    def _cache_path(self, request) -> Path:
        chain = [str(getattr(provider, "name", provider.__class__.__name__)) for provider in self.providers]
        suffix = Path(request.output_path).suffix.lower() or ".wav"
        key = content_cache_key(
            provider_chain=chain,
            text=request.text,
            voice=request.voice or self.selected_voice,
            rate=request.rate,
            pitch=request.pitch,
            output_suffix=suffix,
        )
        return provider_cache_dir(request.output_path) / f"{key}{suffix}"


class contextlib_suppress_unlink:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.path.exists():
                self.path.unlink()
        except OSError:
            # Dọn file audio lỗi là best-effort; bỏ qua lỗi filesystem
            # (file đang mở/đã bị xóa) để không che lỗi gốc của provider.
            pass
        return False


def _split_voice_choice(choice: str) -> tuple[str, str]:
    value = str(choice or "").strip()
    if ":" not in value:
        return "", value
    source, raw = value.split(":", 1)
    return source.strip().lower(), raw.strip()
