from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import Any

import requests

from app.config.secrets import get_env_secret
from app.core.config import USER_HOME
from app.core.models.errors import ProviderError
from modules.nghitts_adapter import NghiTtsAdapter, NghiTtsError

logger = logging.getLogger(__name__)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PIPER_MODEL_DIR = PROJECT_ROOT / "models" / "piper"
PROVIDER_CACHE_DIR = USER_HOME / "cache" / "tts_provider"

MELO_PROVIDER = "melo"
PIPER_PROVIDER = "piper"
EDGE_PROVIDER = "edge"
NGHITTS_PROVIDER = "nghitts"
FPT_PROVIDER = "fpt"
ELEVENLABS_PROVIDER = "elevenlabs"
OMNIVOICE_PROVIDER = "omnivoice"
SYSTEM_PROVIDER = "system"
CUSTOM_PROVIDER = "custom"

LOCAL_FIRST_PROVIDER_ORDER = (
    MELO_PROVIDER,
    PIPER_PROVIDER,
    NGHITTS_PROVIDER,
    EDGE_PROVIDER,
    FPT_PROVIDER,
    ELEVENLABS_PROVIDER,
)


@dataclass(frozen=True, slots=True)
class ProviderAvailability:
    available: bool
    message: str = ""


@dataclass(frozen=True, slots=True)
class TtsVoice:
    id: str
    name: str
    language: str = ""
    country: str = ""
    gender: str = ""
    provider: str = ""
    local: bool = False
    recommended: bool = False

    @property
    def label(self) -> str:
        parts = [self.name]
        meta = []
        if self.country:
            meta.append(self.country)
        if self.gender:
            meta.append(self.gender)
        if meta:
            parts.append(f"({', '.join(meta)})")
        return " ".join(parts)


class TtsProvider(ABC):
    provider_id = ""
    display_name = ""
    file_extension = "wav"
    local = False
    experimental = False

    @abstractmethod
    def check_available(self) -> ProviderAvailability:
        raise NotImplementedError

    @abstractmethod
    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        raise NotImplementedError

    @abstractmethod
    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        raise NotImplementedError


class MeloTtsVietnameseProvider(TtsProvider):
    provider_id = MELO_PROVIDER
    display_name = "MeloTTS Vietnamese"
    file_extension = "wav"
    local = True

    _model_lock = Lock()
    _model_cache: dict[str, Any] = {}

    def check_available(self) -> ProviderAvailability:
        if not _module_available("melo.api"):
            return ProviderAvailability(False, "ChÆa cài MeloTTS/melo.api.")
        return ProviderAvailability(True, "MeloTTS local sẵn sàng.")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        del country, language
        return [
            TtsVoice(
                id="vi-VN-melo",
                name="MeloTTS Vietnamese",
                language="vi",
                country="Viểt Nam",
                gender="auto",
                provider=self.provider_id,
                local=True,
                recommended=True,
            )
        ]

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        del kwargs
        normalized = normalize_tts_text(text, max_chars=0)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo MeloTTS.")
        if len(normalized) > 8000:
            logger.warning(
                "MeloTTS local đang xử làtext dài %s kà tự; máy yá¿u cà thề chạy chậm.", len(normalized)
            )

        availability = self.check_available()
        if not availability.available:
            raise ProviderError(availability.message)

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        temp_wav = _temporary_wav_for(output)
        try:
            model, speaker_ids = self._load_model()
            speaker_id = _pick_melo_speaker_id(speaker_ids, voice)
            self._tts_to_file(model, normalized, speaker_id, temp_wav, speed=max(0.55, min(1.8, float(speed or 1.0))))
            _finalize_audio(temp_wav, output)
        finally:
            _remove_if_temp(temp_wav, output)
        _ensure_audio_file(output, "MeloTTS")
        return str(output)

    def _load_model(self) -> tuple[Any, dict[str, Any]]:
        cache_key = "VI"
        with self._model_lock:
            if cache_key in self._model_cache:
                return self._model_cache[cache_key]
            from melo.api import TTS  # type: ignore[import-not-found]

            model = TTS(language="VI", device="auto")
            speaker_ids = getattr(getattr(getattr(model, "hps", None), "data", None), "spk2id", None) or {}
            if not isinstance(speaker_ids, dict):
                speaker_ids = {}
            payload = (model, speaker_ids)
            self._model_cache[cache_key] = payload
            return payload

    def _tts_to_file(self, model: Any, text: str, speaker_id: Any, output_path: Path, *, speed: float) -> None:
        try:
            model.tts_to_file(text, speaker_id, str(output_path), speed=speed, quiet=True)
        except TypeError:
            model.tts_to_file(text, speaker_id, str(output_path), speed=speed)


class PiperTtsLocalProvider(TtsProvider):
    provider_id = PIPER_PROVIDER
    display_name = "Piper TTS"
    file_extension = "wav"
    local = True

    def __init__(self, piper_path: str = "piper", model_path: str = "", model_dir: Path | None = None):
        self.piper_path = piper_path or "piper"
        self.model_path = model_path or ""
        self.model_dir = model_dir or DEFAULT_PIPER_MODEL_DIR

    def check_available(self) -> ProviderAvailability:
        if not _executable_available(self.piper_path):
            return ProviderAvailability(False, f"KhÃng tìm thấy Piper binary: {self.piper_path}")
        model = self._resolve_model(self.model_path)
        if not model:
            return ProviderAvailability(False, f"ChÆa cà Piper model .onnx trong {self.model_dir}")
        return ProviderAvailability(True, f"Piper local sẵn sàng: {model}")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        voices = []
        for path in self._model_candidates():
            lower = path.name.lower()
            lang = "vi" if lower.startswith("vi") or "vietnam" in lower else ""
            country_name = "Viểt Nam" if lang == "vi" else ""
            if not _voice_matches_filter(country_name, lang, country, language):
                continue
            voices.append(
                TtsVoice(
                    id=str(path),
                    name=f"Piper {path.stem}",
                    language=lang,
                    country=country_name,
                    provider=self.provider_id,
                    local=True,
                    recommended=lang == "vi",
                )
            )
        return voices

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        del kwargs
        normalized = normalize_tts_text(text, max_chars=0)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo Piper TTS.")
        if len(normalized) > 12000:
            logger.warning(
                "Piper local đang xử làtext dài %s kà tự; máy yá¿u cà thề chạy chậm.", len(normalized)
            )

        model = self._resolve_model(voice or self.model_path)
        if not model:
            raise ProviderError("ChÆa cấu hình Piper model .onnx.")
        if not _executable_available(self.piper_path):
            raise ProviderError(f"KhÃng tìm thấy Piper binary: {self.piper_path}")

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        temp_wav = _temporary_wav_for(output)
        command = [
            self.piper_path,
            "--model",
            str(model),
            "--output_file",
            str(temp_wav),
        ]
        length_scale = _piper_length_scale(speed)
        command.extend(["--length_scale", f"{length_scale:.3f}"])
        process = subprocess.run(
            command,
            input=normalized,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if process.returncode != 0:
            for alt_args in (["--length-scale", f"{length_scale:.3f}"], []):
                retry_command = [
                    self.piper_path,
                    "--model",
                    str(model),
                    "--output_file",
                    str(temp_wav),
                    *alt_args,
                ]
                process = subprocess.run(
                    retry_command,
                    input=normalized,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                if process.returncode == 0:
                    break
        if process.returncode != 0:
            _remove_if_temp(temp_wav, output)
            raise ProviderError(process.stderr.strip() or "Piper TTS thất bại.")
        try:
            _finalize_audio(temp_wav, output)
        finally:
            _remove_if_temp(temp_wav, output)
        _ensure_audio_file(output, "Piper TTS")
        return str(output)

    def _model_candidates(self) -> list[Path]:
        candidates: list[Path] = []
        if self.model_path:
            model = self._resolve_model(self.model_path)
            if model:
                candidates.append(model)
        if self.model_dir.exists():
            for path in sorted(self.model_dir.rglob("*.onnx")):
                if path.name.endswith(".onnx.json") or path in candidates:
                    continue
                candidates.append(path)
        return candidates

    def _resolve_model(self, value: str) -> Path | None:
        raw = str(value or "").strip()
        if raw.lower().startswith("piper:"):
            raw = raw.split(":", 1)[1].strip()
        if raw:
            path = Path(raw)
            if path.exists() and path.suffix.lower() == ".onnx":
                return path
            if not path.is_absolute():
                for base in (self.model_dir, PROJECT_ROOT):
                    candidate = (base / raw).resolve()
                    if candidate.exists() and candidate.suffix.lower() == ".onnx":
                        return candidate
        if self.model_dir.exists():
            vietnamese = [
                path
                for path in sorted(self.model_dir.rglob("*.onnx"))
                if path.name.lower().startswith("vi") or "vietnam" in path.name.lower()
            ]
            if vietnamese:
                return vietnamese[0]
            candidates = [
                path for path in sorted(self.model_dir.rglob("*.onnx")) if not path.name.endswith(".onnx.json")
            ]
            if candidates:
                return candidates[0]
        return None


class NghiTtsLocalProvider(TtsProvider):
    provider_id = NGHITTS_PROVIDER
    display_name = "NGHI-TTS / Giọng đọc offline"
    file_extension = "wav"
    local = True

    def __init__(
        self,
        *,
        enabled: bool = False,
        mode: str = "local",
        base_url: str = "http://localhost:5173",
        model_dir: str = "third_party/nghitts/public/tts-model/vi",
        fallback_edge_tts: bool = True,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        piper_path: str = "piper",
    ):
        self.enabled = bool(enabled)
        self.adapter = NghiTtsAdapter(
            enabled=enabled,
            mode=mode,
            base_url=base_url,
            model_dir=model_dir,
            fallback_edge_tts=fallback_edge_tts,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            piper_path=piper_path,
            on_log=lambda line: logger.info("NGHI-TTS: %s", line),
        )

    def check_available(self) -> ProviderAvailability:
        if not self.enabled:
            return ProviderAvailability(
                False, "NGHI-TTS đang tắt. Hãy bật NGHITTS_ENABLED hoặc checkbox trong Settings."
            )
        models = self.adapter.list_models()
        if not models:
            return ProviderAvailability(
                False,
                f"Thiá¿u model `.onnx` + `.onnx.json` trong {self.adapter.model_dir}",
            )
        runtime = self.adapter.runtime_status()
        if not runtime.get("ready_for_synthesis"):
            return ProviderAvailability(False, self.adapter.runtime_hint())
        return ProviderAvailability(True, f"NGHI-TTS sẵn sàng với {len(models)} model local.")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        voices: list[TtsVoice] = []
        for model in self.adapter.list_models():
            language_family = str(model.get("language_family") or "")
            country_name = str(model.get("country") or model.get("language") or "")
            if not _voice_matches_filter(country_name, language_family, country, language):
                continue
            gender = str(model.get("gender") or "")
            suffix = " [celebrity]" if model.get("celebrity") else ""
            voices.append(
                TtsVoice(
                    id=str(model.get("id") or model.get("name") or ""),
                    name=f"NGHI-TTS {model.get('name')}{suffix}",
                    language=language_family,
                    country=country_name,
                    gender=gender,
                    provider=self.provider_id,
                    local=True,
                    recommended=bool(model.get("recommended")),
                )
            )
        if not voices:
            for fallback_name, gender in (("calmwoman3688", "nữ"), ("deepman3909", "nam")):
                voices.append(
                    TtsVoice(
                        id=fallback_name,
                        name=f"NGHI-TTS {fallback_name}",
                        language="vi",
                        country="Viểt Nam",
                        gender=gender,
                        provider=self.provider_id,
                        local=True,
                        recommended=True,
                    )
                )
        return voices

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        del kwargs
        availability = self.check_available()
        if not availability.available:
            raise ProviderError(availability.message)
        normalized = normalize_tts_text(text, max_chars=0)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo NGHI-TTS.")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        model = (voice or self.adapter.get_default_model()).strip()
        try:
            actual_output = (
                output if output.suffix.lower() == ".wav" else output.with_name(f"{output.stem}_nghitts_tmp.wav")
            )
            self.adapter.synthesize_text(normalized, model, speed, actual_output)
            if actual_output != output:
                try:
                    _finalize_audio(actual_output, output)
                finally:
                    _remove_if_temp(actual_output, output)
            _ensure_audio_file(output, self.display_name)
            return str(output)
        except NghiTtsError as exc:
            raise ProviderError(str(exc)) from exc


def provider_parallelism_limit(provider_id: str) -> int:
    provider = canonical_provider_id(provider_id)
    if provider == EDGE_PROVIDER:
        return 3
    if provider == NGHITTS_PROVIDER:
        cpu_count = max(1, int(os.cpu_count() or 4))
        return max(2, min(6, cpu_count // 2))
    if provider in {MELO_PROVIDER, PIPER_PROVIDER}:
        return 2
    return 1


class EdgeTtsOnlineProvider(TtsProvider):
    provider_id = EDGE_PROVIDER
    display_name = "Edge TTS (experimental/free online)"
    file_extension = "mp3"
    local = False
    experimental = True
    max_retries = 3
    _network_semaphore = BoundedSemaphore(3)

    def check_available(self) -> ProviderAvailability:
        if not _module_available("edge_tts"):
            return ProviderAvailability(False, "ChÆa cài edge-tts.")
        return ProviderAvailability(True, "edge-tts online sẵn sàng ná¿u cà mạng.")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        voices = [
            TtsVoice("vi-VN-HoaiMyNeural", "Hoài My", "vi", "Viểt Nam", "nữ", self.provider_id, recommended=True),
            TtsVoice("vi-VN-NamMinhNeural", "Nam Minh", "vi", "Viểt Nam", "nam", self.provider_id, recommended=True),
            TtsVoice("en-US-JennyNeural", "Jenny", "en", "United States", "nữ", self.provider_id),
            TtsVoice("en-US-GuyNeural", "Guy", "en", "United States", "nam", self.provider_id),
            TtsVoice("en-GB-SoniaNeural", "Sonia", "en", "United Kingdom", "nữ", self.provider_id),
            TtsVoice("en-GB-RyanNeural", "Ryan", "en", "United Kingdom", "nam", self.provider_id),
            TtsVoice("ja-JP-NanamiNeural", "Nanami", "ja", "Japan", "nữ", self.provider_id),
            TtsVoice("ja-JP-KeitaNeural", "Keita", "ja", "Japan", "nam", self.provider_id),
            TtsVoice("ko-KR-SunHiNeural", "SunHi", "ko", "Korea", "nữ", self.provider_id),
            TtsVoice("ko-KR-InJoonNeural", "InJoon", "ko", "Korea", "nam", self.provider_id),
            TtsVoice("zh-CN-XiaoxiaoNeural", "Xiaoxiao", "zh", "China", "nữ", self.provider_id),
            TtsVoice("zh-CN-YunxiNeural", "Yunxi", "zh", "China", "nam", self.provider_id),
            TtsVoice("fr-FR-DeniseNeural", "Denise", "fr", "France", "nữ", self.provider_id),
            TtsVoice("fr-FR-HenriNeural", "Henri", "fr", "France", "nam", self.provider_id),
            TtsVoice("de-DE-KatjaNeural", "Katja", "de", "Germany", "nữ", self.provider_id),
            TtsVoice("de-DE-ConradNeural", "Conrad", "de", "Germany", "nam", self.provider_id),
            TtsVoice("es-ES-ElviraNeural", "Elvira", "es", "Spain", "nữ", self.provider_id),
            TtsVoice("es-ES-AlvaroNeural", "Alvaro", "es", "Spain", "nam", self.provider_id),
            TtsVoice("th-TH-PremwadeeNeural", "Premwadee", "th", "Thailand", "nữ", self.provider_id),
            TtsVoice("th-TH-NiwatNeural", "Niwat", "th", "Thailand", "nam", self.provider_id),
            TtsVoice("id-ID-GadisNeural", "Gadis", "id", "Indonesia", "nữ", self.provider_id),
            TtsVoice("id-ID-ArdiNeural", "Ardi", "id", "Indonesia", "nam", self.provider_id),
        ]
        return [voice for voice in voices if _voice_matches_filter(voice.country, voice.language, country, language)]

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        normalized = normalize_tts_text(text, max_chars=4500)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo Edge TTS.")
        availability = self.check_available()
        if not availability.available:
            raise ProviderError(availability.message)
        import edge_tts

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        download_path = output if output.suffix.lower() == ".mp3" else output.with_name(f"{output.stem}_edge_tmp.mp3")
        active_voice = _edge_voice_or_default(voice)
        rate = kwargs.get("rate")
        pitch = str(kwargs.get("pitch") or "+0Hz")
        edge_rate = str(rate or speed_to_rate(speed))

        async def _run() -> None:
            communicate = edge_tts.Communicate(normalized, voice=active_voice, rate=edge_rate, pitch=pitch)
            await communicate.save(str(download_path))

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                with self._network_semaphore:
                    _remove_existing_audio(download_path)
                    if download_path != output:
                        _remove_existing_audio(output)
                    asyncio.run(_run())
                    if download_path != output:
                        try:
                            _finalize_audio(download_path, output)
                        finally:
                            _remove_if_temp(download_path, output)
                    _ensure_audio_file(output, "Edge TTS")
                    return str(output)
            except Exception as exc:
                last_error = exc
                _remove_broken_audio(download_path)
                if download_path != output:
                    _remove_broken_audio(output)
                if attempt >= self.max_retries:
                    break
                delay = _edge_retry_delay_seconds(attempt)
                logger.warning(
                    "edge-tts retry %s/%s voice=%s chars=%s sleep=%.2fs reason=%s",
                    attempt,
                    self.max_retries,
                    active_voice,
                    len(normalized),
                    delay,
                    _safe_text(str(exc)),
                )
                time.sleep(delay)
        raise ProviderError(
            f"Edge TTS loi sau {self.max_retries} lan thu: {_safe_text(str(last_error))}"
        ) from last_error


class FptAiTtsProvider(TtsProvider):
    provider_id = FPT_PROVIDER
    display_name = "FPT.AI"
    file_extension = "mp3"

    endpoint = "https://api.fpt.ai/hmi/tts/v5"

    def __init__(self, api_key: str = "", timeout: int = 180):
        self.api_key = (
            api_key
            or get_env_secret("FPT_AI_API_KEY", "")
            or get_env_secret("FPTAI_API_KEY", "")
            or os.environ.get("FPT_AI_API_KEY")
            or os.environ.get("FPTAI_API_KEY")
            or ""
        )
        self.timeout = max(30, int(timeout or 180))

    def check_available(self) -> ProviderAvailability:
        if not self.api_key:
            return ProviderAvailability(False, "ChÆa cà FPT_AI_API_KEY trong biá¿n mÃi trÆáng.")
        return ProviderAvailability(True, "FPT.AI sẵn sàng ná¿u API key hợp lể.")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        voices = [
            TtsVoice("banmai", "Ban Mai", "vi", "Viểt Nam", "nữ", self.provider_id, recommended=True),
            TtsVoice("lannhi", "Lan Nhi", "vi", "Viểt Nam", "nữ", self.provider_id, recommended=True),
            TtsVoice("leminh", "LÃ Minh", "vi", "Viểt Nam", "nam", self.provider_id, recommended=True),
            TtsVoice("myan", "Má¹ An", "vi", "Viểt Nam", "nữ", self.provider_id),
            TtsVoice("giahuy", "Gia Huy", "vi", "Viểt Nam", "nam", self.provider_id),
        ]
        return [voice for voice in voices if _voice_matches_filter(voice.country, voice.language, country, language)]

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        del kwargs
        normalized = normalize_tts_text(text, max_chars=5000)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo FPT.AI TTS.")
        availability = self.check_available()
        if not availability.available:
            raise ProviderError(availability.message)
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        audio_path = output if output.suffix.lower() == ".mp3" else output.with_name(f"{output.stem}_fpt_tmp.mp3")
        headers = {
            "api-key": self.api_key,
            "voice": voice or "banmai",
            "speed": _fpt_speed(speed),
        }
        response = requests.post(self.endpoint, data=normalized.encode("utf-8"), headers=headers, timeout=self.timeout)
        if response.status_code >= 400:
            raise ProviderError(f"FPT.AI HTTP {response.status_code}: {_safe_text(response.text)}")
        if _looks_like_audio(response.content):
            audio_path.write_bytes(response.content)
            if audio_path != output:
                try:
                    _finalize_audio(audio_path, output)
                finally:
                    _remove_if_temp(audio_path, output)
            _ensure_audio_file(output, "FPT.AI")
            return str(output)
        try:
            payload = response.json()
        except Exception as exc:
            raise ProviderError("FPT.AI khÃng trả audio hoặc URL audio hợp lể.") from exc
        audio_url = str(payload.get("async") or payload.get("url") or payload.get("audio") or "").strip()
        if not audio_url:
            raise ProviderError(
                f"FPT.AI khÃng trả URL audio hợp lể: {_safe_text(json.dumps(payload, ensure_ascii=False))}"
            )
        _download_audio_with_retry(audio_url, audio_path, timeout=self.timeout)
        if audio_path != output:
            try:
                _finalize_audio(audio_path, output)
            finally:
                _remove_if_temp(audio_path, output)
        _ensure_audio_file(output, "FPT.AI")
        return str(output)


class ElevenLabsTtsProvider(TtsProvider):
    provider_id = ELEVENLABS_PROVIDER
    display_name = "ElevenLabs"
    file_extension = "mp3"

    def __init__(self, api_key: str = "", timeout: int = 180):
        self.api_key = api_key or get_env_secret("ELEVENLABS_API_KEY", "") or os.environ.get("ELEVENLABS_API_KEY") or ""
        self.timeout = max(30, int(timeout or 180))

    def check_available(self) -> ProviderAvailability:
        if not self.api_key:
            return ProviderAvailability(False, "ChÆa cà ELEVENLABS_API_KEY trong biá¿n mÃi trÆáng.")
        return ProviderAvailability(True, "ElevenLabs sẵn sàng ná¿u API key hợp lể.")

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        if (
            country
            and "vi" not in country.lower()
            and "vietnam" not in country.lower()
            and "viểt" not in country.lower()
        ):
            return []
        default = [
            TtsVoice("21m00Tcm4TlvDq8ikWAM", "Rachel", "multi", "", "nữ", self.provider_id),
            TtsVoice("eleven_multilingual_v2", "Nhập voice id ElevenLabs", "multi", "", "", self.provider_id),
        ]
        if not self.api_key:
            return default
        try:
            response = requests.get(
                "https://api.elevenlabs.io/v1/voices",
                headers={"xi-api-key": self.api_key},
                timeout=20,
            )
            if response.status_code >= 400:
                return default
            payload = response.json()
        except Exception:
            logger.debug("Remote voices fetch failed; using default voice list.", exc_info=True)
            return default
        voices = []
        for item in payload.get("voices", []) if isinstance(payload, dict) else []:
            voice_id = str(item.get("voice_id") or "").strip()
            name = str(item.get("name") or voice_id).strip()
            if voice_id:
                voices.append(TtsVoice(voice_id, name, "multi", "", "", self.provider_id))
        return voices or default

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        del kwargs
        normalized = normalize_tts_text(text, max_chars=5000)
        if not normalized:
            raise ProviderError("KhÃng cà nứi dung hợp lể đề tạo ElevenLabs TTS.")
        availability = self.check_available()
        if not availability.available:
            raise ProviderError(availability.message)
        voice_id = (voice or "21m00Tcm4TlvDq8ikWAM").strip()
        if voice_id == "eleven_multilingual_v2":
            voice_id = "21m00Tcm4TlvDq8ikWAM"
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        audio_path = (
            output if output.suffix.lower() == ".mp3" else output.with_name(f"{output.stem}_elevenlabs_tmp.mp3")
        )
        response = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            headers={
                "xi-api-key": self.api_key,
                "accept": "audio/mpeg",
                "content-type": "application/json",
            },
            json={
                "text": normalized,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {
                    "stability": 0.45,
                    "similarity_boost": 0.75,
                    "style": 0.15,
                    "use_speaker_boost": True,
                    "speed": max(0.7, min(1.2, float(speed or 1.0))),
                },
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise ProviderError(f"ElevenLabs HTTP {response.status_code}: {_safe_text(response.text)}")
        audio_path.write_bytes(response.content)
        if audio_path != output:
            try:
                _finalize_audio(audio_path, output)
            finally:
                _remove_if_temp(audio_path, output)
        _ensure_audio_file(output, "ElevenLabs")
        return str(output)


class OmniVoiceRuntimeProvider(TtsProvider):
    provider_id = OMNIVOICE_PROVIDER
    display_name = "OmniVoice voice clone"
    file_extension = "mp3"
    local = True
    experimental = True

    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"

    def check_available(self) -> ProviderAvailability:
        try:
            from app.providers.tts_omnivoice import OmniVoiceTtsProvider

            ok, message = OmniVoiceTtsProvider(ffmpeg_path=self.ffmpeg_path).check_available()
            return ProviderAvailability(bool(ok), message)
        except Exception as exc:
            return ProviderAvailability(False, _safe_text(str(exc)))

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        del country, language
        try:
            from app.providers.tts_omnivoice import OmniVoiceTtsProvider

            voices = []
            for voice in OmniVoiceTtsProvider(ffmpeg_path=self.ffmpeg_path).list_voices():
                voices.append(
                    TtsVoice(
                        id=voice.choice,
                        name=voice.label,
                        language=voice.language or "Vietnamese",
                        country=voice.country or "Vietnam",
                        gender=voice.gender or "auto",
                        provider=self.provider_id,
                        local=True,
                        recommended=voice.voice == "auto",
                    )
                )
            return voices
        except Exception:
            logger.exception("Không liệt kê được voice OmniVoice")
            return []

    def synthesize(self, text: str, voice: str, speed: float, output_path: str, **kwargs: Any) -> str:
        from app.providers.tts_omnivoice import OmniVoiceTtsProvider

        provider = OmniVoiceTtsProvider(ffmpeg_path=self.ffmpeg_path)
        return provider.synthesize(
            text,
            output_path,
            voice=voice or "omnivoice:auto",
            speed=speed,
            rate=str(kwargs.get("rate") or "+0%"),
            pitch=str(kwargs.get("pitch") or "+0Hz"),
        )

class FallbackTtsRuntimeProvider:
    """Compatibility adapter for older UI code that calls synthesize(text, output_path, ...)."""

    def __init__(
        self,
        preferred_provider: str = "",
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
        enable_cache: bool = True,
    ):
        self.preferred_provider = canonical_provider_id(preferred_provider or MELO_PROVIDER)
        self.piper_path = piper_path or "piper"
        self.piper_model_path = piper_model_path or ""
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.nghitts_enabled = bool(nghitts_enabled)
        self.nghitts_mode = str(nghitts_mode or "local")
        self.nghitts_url = nghitts_url or "http://localhost:5173"
        self.nghitts_model_dir = nghitts_model_dir or "third_party/nghitts/public/tts-model/vi"
        self.nghitts_fallback_edge_tts = bool(nghitts_fallback_edge_tts)
        self.fpt_api_key = fpt_api_key
        self.elevenlabs_api_key = elevenlabs_api_key
        self.enable_cache = enable_cache
        self.provider_parallelism_limit = provider_parallelism_limit(self.preferred_provider)
        self._last_provider_id = self.preferred_provider
        self._cache_lock = Lock()
        self._disabled_provider_ids: set[str] = set()
        self._disabled_lock = Lock()

    @property
    def name(self) -> str:
        return self._last_provider_id or self.preferred_provider

    def synthesize(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        speed: float | None = None,
    ) -> str:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        resolved_speed = float(speed if speed is not None else rate_to_speed(rate))
        cache_path = self._cache_path(
            text, voice=voice, rate=rate, pitch=pitch, speed=resolved_speed, extension=output.suffix
        )
        if self.enable_cache and _valid_audio_file(cache_path):
            shutil.copy2(cache_path, output)
            return str(output)

        last_error: Exception | None = None
        provider_errors: list[str] = []
        for provider_id, provider, provider_voice in self._provider_chain(voice):
            if self._provider_disabled(provider_id):
                provider_errors.append(f"{provider_id}: disabled after previous failure")
                continue
            availability = provider.check_available()
            if not availability.available:
                last_error = ProviderError(availability.message)
                provider_errors.append(f"{provider_id}: {_safe_text(availability.message)}")
                first_disabled = self._disable_provider(provider_id)
                if first_disabled:
                    logger.info("TTS provider %s unavailable: %s", provider_id, availability.message)
                continue
            try:
                provider.synthesize(text, provider_voice, resolved_speed, str(output), rate=rate, pitch=pitch)
                _ensure_audio_file(output, provider.display_name)
                self._last_provider_id = provider_id
                if self.enable_cache:
                    with self._cache_lock:
                        cache_path.parent.mkdir(parents=True, exist_ok=True)
                        if not _valid_audio_file(cache_path):
                            shutil.copy2(output, cache_path)
                return str(output)
            except Exception as exc:
                last_error = exc
                provider_errors.append(f"{provider_id}: {_safe_text(str(exc))}")
                first_disabled = False
                if _should_disable_runtime_provider_after_error(provider_id, exc):
                    first_disabled = self._disable_provider(provider_id)
                with contextlib.suppress(Exception):
                    output.unlink()
                if first_disabled:
                    logger.warning("TTS provider %s failed, trying fallback: %s", provider_id, _safe_text(str(exc)))
        detail = "; ".join(provider_errors) or _safe_text(str(last_error))
        raise ProviderError(f"Tất cả TTS provider đáu lỗi: {detail}") from last_error

    def list_voices(self, country: str = "", language: str = "") -> list[TtsVoice]:
        voices: list[TtsVoice] = []
        for provider_id in LOCAL_FIRST_PROVIDER_ORDER:
            provider = self._make_provider(provider_id)
            voices.extend(provider.list_voices(country=country, language=language))
        return _sort_voices(voices)

    def check_available(self) -> ProviderAvailability:
        messages = []
        for provider_id, provider, _voice in self._provider_chain(""):
            availability = provider.check_available()
            if availability.available:
                return ProviderAvailability(True, f"{provider.display_name}: {availability.message}")
            messages.append(f"{provider_id}: {availability.message}")
        return ProviderAvailability(False, "; ".join(messages))

    def describe_chain(self, voice: str) -> list[dict[str, Any]]:
        details: list[dict[str, Any]] = []
        for provider_id, provider, provider_voice in self._provider_chain(voice):
            if self._provider_disabled(provider_id):
                availability = ProviderAvailability(False, "Disabled sau loi truoc do trong phien TTS nay.")
            else:
                availability = provider.check_available()
            details.append(
                {
                    "provider_id": provider_id,
                    "display_name": provider.display_name,
                    "voice": provider_voice,
                    "available": availability.available,
                    "message": availability.message,
                }
            )
        return details

    def resolve_first_available(self, voice: str) -> dict[str, Any] | None:
        for item in self.describe_chain(voice):
            if item["available"]:
                return item
        return None

    def _provider_disabled(self, provider_id: str) -> bool:
        with self._disabled_lock:
            return provider_id in self._disabled_provider_ids

    def _disable_provider(self, provider_id: str) -> bool:
        with self._disabled_lock:
            if provider_id in self._disabled_provider_ids:
                return False
            self._disabled_provider_ids.add(provider_id)
            return True

    def _provider_chain(self, voice: str) -> list[tuple[str, TtsProvider, str]]:
        source, raw_voice = split_voice_reference(voice)
        preferred = source or self.preferred_provider
        ordered = [preferred]
        ordered.extend(provider_id for provider_id in LOCAL_FIRST_PROVIDER_ORDER if provider_id not in ordered)
        chain: list[tuple[str, TtsProvider, str]] = []
        for provider_id in ordered:
            if provider_id == EDGE_PROVIDER and preferred == NGHITTS_PROVIDER and not self.nghitts_fallback_edge_tts:
                continue
            provider = self._make_provider(provider_id)
            chain.append(
                (
                    provider_id,
                    provider,
                    raw_voice if provider_id == preferred else default_voice_for_provider(provider_id),
                )
            )
        return chain

    def _make_provider(self, provider_id: str) -> TtsProvider:
        return make_tts_provider(
            provider_id,
            piper_path=self.piper_path,
            piper_model_path=self.piper_model_path,
            ffmpeg_path=self.ffmpeg_path,
            ffprobe_path=self.ffprobe_path,
            nghitts_enabled=self.nghitts_enabled,
            nghitts_mode=self.nghitts_mode,
            nghitts_url=self.nghitts_url,
            nghitts_model_dir=self.nghitts_model_dir,
            nghitts_fallback_edge_tts=self.nghitts_fallback_edge_tts,
            fpt_api_key=self.fpt_api_key,
            elevenlabs_api_key=self.elevenlabs_api_key,
        )

    def _cache_path(self, text: str, *, voice: str, rate: str, pitch: str, speed: float, extension: str) -> Path:
        payload = {
            "text": " ".join(str(text or "").split()),
            "voice": voice,
            "rate": rate,
            "pitch": pitch,
            "speed": round(float(speed or 1.0), 4),
            "provider": self.preferred_provider,
            "nghitts_enabled": self.nghitts_enabled,
            "nghitts_mode": self.nghitts_mode,
            "nghitts_model_dir": self.nghitts_model_dir,
            "fallback_order": LOCAL_FIRST_PROVIDER_ORDER,
            "extension": extension.lower() or ".wav",
            "version": 2,
        }
        signature = hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        suffix = extension if extension.startswith(".") else f".{extension or 'wav'}"
        return PROVIDER_CACHE_DIR / f"{signature}{suffix}"


def make_tts_runtime_provider(
    preferred_provider: str = "",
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
    enable_cache: bool = True,
) -> FallbackTtsRuntimeProvider:
    return FallbackTtsRuntimeProvider(
        preferred_provider,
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
        enable_cache=enable_cache,
    )


def _should_disable_runtime_provider_after_error(provider_id: str, exc: Exception) -> bool:
    provider = canonical_provider_id(provider_id)
    if provider in {MELO_PROVIDER, PIPER_PROVIDER, NGHITTS_PROVIDER}:
        return True
    text = _safe_text(str(exc)).casefold()
    if provider in {FPT_PROVIDER, ELEVENLABS_PROVIDER}:
        return any(token in text for token in {"api key", "401", "403", "unauthorized", "forbidden"})
    return False


def make_tts_provider(
    provider_id: str,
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
) -> TtsProvider:
    provider = canonical_provider_id(provider_id)
    if provider == MELO_PROVIDER:
        return MeloTtsVietnameseProvider()
    if provider == PIPER_PROVIDER:
        return PiperTtsLocalProvider(piper_path=piper_path, model_path=piper_model_path)
    if provider == NGHITTS_PROVIDER:
        return NghiTtsLocalProvider(
            enabled=nghitts_enabled,
            mode=nghitts_mode,
            base_url=nghitts_url,
            model_dir=nghitts_model_dir,
            fallback_edge_tts=nghitts_fallback_edge_tts,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            piper_path=piper_path,
        )
    if provider == EDGE_PROVIDER:
        return EdgeTtsOnlineProvider()
    if provider == FPT_PROVIDER:
        return FptAiTtsProvider(api_key=fpt_api_key)
    if provider == ELEVENLABS_PROVIDER:
        return ElevenLabsTtsProvider(api_key=elevenlabs_api_key)
    if provider == OMNIVOICE_PROVIDER:
        return OmniVoiceRuntimeProvider(ffmpeg_path=ffmpeg_path)
    raise ProviderError(f"Provider TTS khÃng hỗ trợ: {provider_id}")


def list_provider_voices(
    provider_id: str = "",
    *,
    country: str = "",
    language: str = "",
    piper_path: str = "piper",
    piper_model_path: str = "",
    nghitts_enabled: bool = False,
    nghitts_mode: str = "local",
    nghitts_url: str = "http://localhost:5173",
    nghitts_model_dir: str = "third_party/nghitts/public/tts-model/vi",
) -> list[TtsVoice]:
    providers = [canonical_provider_id(provider_id)] if provider_id else list(LOCAL_FIRST_PROVIDER_ORDER)
    voices: list[TtsVoice] = []
    for item in providers:
        with contextlib.suppress(Exception):
            voices.extend(
                make_tts_provider(
                    item,
                    piper_path=piper_path,
                    piper_model_path=piper_model_path,
                    nghitts_enabled=nghitts_enabled,
                    nghitts_mode=nghitts_mode,
                    nghitts_url=nghitts_url,
                    nghitts_model_dir=nghitts_model_dir,
                ).list_voices(
                    country=country,
                    language=language,
                )
            )
    return _sort_voices(voices)


def canonical_provider_id(value: str) -> str:
    normalized = (value or "").strip().lower()
    normalized = normalized.replace("_", "-").replace(" ", "-")
    aliases = {
        "melotts": MELO_PROVIDER,
        "melo-tts": MELO_PROVIDER,
        "melo": MELO_PROVIDER,
        "melotts-vietnamese": MELO_PROVIDER,
        "melotts-vietnamese-local": MELO_PROVIDER,
        "piper-tts": PIPER_PROVIDER,
        "piper-local": PIPER_PROVIDER,
        "piper": PIPER_PROVIDER,
        "nghitts": NGHITTS_PROVIDER,
        "nghi-tts": NGHITTS_PROVIDER,
        "nghi_tts": NGHITTS_PROVIDER,
        "nghi": NGHITTS_PROVIDER,
        "edge-tts": EDGE_PROVIDER,
        "edge": EDGE_PROVIDER,
        "edge-online": EDGE_PROVIDER,
        "microsoft-edge": EDGE_PROVIDER,
        "fpt.ai": FPT_PROVIDER,
        "fpt-ai": FPT_PROVIDER,
        "fpt": FPT_PROVIDER,
        "eleven-labs": ELEVENLABS_PROVIDER,
        "elevenlabs": ELEVENLABS_PROVIDER,
        "11labs": ELEVENLABS_PROVIDER,
        "omnivoice": OMNIVOICE_PROVIDER,
        "omni-voice": OMNIVOICE_PROVIDER,
        "omnivoice-clone": OMNIVOICE_PROVIDER,
        "system": SYSTEM_PROVIDER,
        "pyttsx3": SYSTEM_PROVIDER,
        "custom": CUSTOM_PROVIDER,
    }
    return aliases.get(normalized, normalized or MELO_PROVIDER)


def split_voice_reference(choice: str) -> tuple[str, str]:
    value = (choice or "").strip()
    for prefix in (
        MELO_PROVIDER,
        PIPER_PROVIDER,
        NGHITTS_PROVIDER,
        EDGE_PROVIDER,
        FPT_PROVIDER,
        ELEVENLABS_PROVIDER,
        OMNIVOICE_PROVIDER,
        SYSTEM_PROVIDER,
        CUSTOM_PROVIDER,
    ):
        marker = f"{prefix}:"
        if value.lower().startswith(marker):
            return prefix, value[len(marker) :].strip()
    if value.count("-") >= 2 and value.endswith("Neural"):
        return EDGE_PROVIDER, value
    return "", value


def default_voice_for_provider(provider_id: str) -> str:
    provider = canonical_provider_id(provider_id)
    if provider == MELO_PROVIDER:
        return "vi-VN-melo"
    if provider == PIPER_PROVIDER:
        return ""
    if provider == NGHITTS_PROVIDER:
        with contextlib.suppress(Exception):
            adapter = NghiTtsAdapter(enabled=True)
            return adapter.get_default_model()
        return "calmwoman3688"
    if provider == EDGE_PROVIDER:
        return "vi-VN-NamMinhNeural"
    if provider == FPT_PROVIDER:
        return "leminh"
    if provider == ELEVENLABS_PROVIDER:
        return "21m00Tcm4TlvDq8ikWAM"
    if provider == OMNIVOICE_PROVIDER:
        return "omnivoice:auto"
    return ""


def rate_to_speed(rate: str) -> float:
    value = str(rate or "").strip()
    match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", value)
    if not match:
        return 1.0
    return max(0.45, min(2.0, 1.0 + float(match.group(1)) / 100.0))


def speed_to_rate(speed: float) -> str:
    value = max(0.45, min(2.0, float(speed or 1.0)))
    percent = int(round((value - 1.0) * 100))
    return f"{percent:+d}%"


def normalize_tts_text(text: str, *, max_chars: int = 4500) -> str:
    value = str(text or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", value)
    value = value.replace("…", ".")
    
    # Vietnamese specific TTS fixes
    value = re.sub(r"\b9\.999\b", "9999", value)  # Vàng 4 số 9
    value = re.sub(r"\bDOJI\b", "Đô-zi", value, flags=re.IGNORECASE)
    value = re.sub(r"\bgram\b", "gam", value, flags=re.IGNORECASE)
    
    # Dates: 23/8 -> ngày 23 tháng 8
    value = re.sub(r"\b(\d{1,2})/(\d{1,2})\b", r"ngày \1 tháng \2", value)
    
    # Ranges: 14,46 - 14,76 -> từ 14,46 đến 14,76
    value = re.sub(r"\b(\d+(?:,\d+)?)\s*-\s*(\d+(?:,\d+)?)\b", r"từ \1 đến \2", value)
    
    value = " ".join(value.split())
    if not any(char.isalnum() for char in value):
        return ""
    if max_chars and len(value) > max_chars:
        return value[:max_chars].strip()
    return value.strip()


def _sort_voices(voices: list[TtsVoice]) -> list[TtsVoice]:
    return sorted(
        voices,
        key=lambda voice: (
            0 if voice.language == "vi" or "viểt" in voice.country.lower() else 1,
            0 if voice.local else 1,
            0 if voice.recommended else 1,
            voice.provider,
            voice.name.lower(),
        ),
    )


def _voice_matches_filter(country_name: str, language: str, country: str, language_filter: str) -> bool:
    country_value = (country or "").strip().lower()
    language_value = (language_filter or "").strip().lower()
    country_text = (country_name or "").strip().lower()
    lang = (language or "").strip().lower()
    if country_value in {"", "all", "*"} and language_value in {"", "all", "*"}:
        return True
    if country_value in {"vi", "vi-vn", "vn", "vietnam", "viet nam", "viểt nam"}:
        return lang == "vi" or "viểt" in country_text or "vietnam" in country_text
    if language_value:
        return lang == language_value or lang.startswith(f"{language_value}-")
    return country_value in country_text or country_value == lang


def _pick_melo_speaker_id(speaker_ids: dict[str, Any], voice: str) -> Any:
    if not speaker_ids:
        return 0
    requested = (voice or "").strip()
    for candidate in (requested, requested.upper(), requested.lower(), "VI", "vi", "Vietnamese", "vietnamese"):
        if candidate in speaker_ids:
            return speaker_ids[candidate]
    return next(iter(speaker_ids.values()))


def _piper_length_scale(speed: float) -> float:
    return max(0.45, min(2.2, 1.0 / max(0.45, min(2.0, float(speed or 1.0)))))


def _fpt_speed(speed: float) -> str:
    # FPT accepts integer speed around -3..3. Keep requests in a natural range.
    value = max(0.7, min(1.3, float(speed or 1.0)))
    return str(int(round((value - 1.0) * 10)))


def _edge_voice_or_default(voice: str) -> str:
    value = (voice or "").strip()
    if value in {"vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"}:
        return value
    if value.count("-") >= 2 and value.endswith("Neural"):
        return value
    return "vi-VN-NamMinhNeural"


def _executable_available(command: str) -> bool:
    value = (command or "").strip()
    if not value:
        return False
    path = Path(value)
    return path.exists() or shutil.which(value) is not None


def _module_available(module_name: str) -> bool:
    try:
        return find_spec(module_name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _temporary_wav_for(output: Path) -> Path:
    if output.suffix.lower() == ".wav":
        return output
    temp_dir = output.parent
    temp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f"{output.stem}_", suffix=".wav", dir=str(temp_dir))
    os.close(fd)
    return Path(name)


def _remove_if_temp(path: Path, output: Path) -> None:
    if path != output:
        with contextlib.suppress(Exception):
            path.unlink()


def _remove_existing_audio(path: Path) -> None:
    with contextlib.suppress(Exception):
        if path.exists():
            path.unlink()


def _remove_broken_audio(path: Path) -> None:
    with contextlib.suppress(Exception):
        if path.exists() and not _valid_audio_file(path):
            path.unlink()


def _edge_retry_delay_seconds(attempt: int) -> float:
    return min(4.0, 0.75 * (2 ** max(0, int(attempt) - 1)))


def _finalize_audio(source: Path, output: Path) -> None:
    if source == output:
        return
    if source.suffix.lower() == output.suffix.lower():
        shutil.copy2(source, output)
        return
    if output.suffix.lower() == ".wav":
        codec_args = ["-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le"]
    elif output.suffix.lower() == ".mp3":
        codec_args = ["-c:a", "libmp3lame"]
    else:
        codec_args = ["-c:a", "aac"]
    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-vn",
        *codec_args,
        str(output),
    ]
    process = subprocess.run(command, capture_output=True, text=True, check=False)
    if process.returncode != 0:
        raise ProviderError(process.stderr.strip() or f"KhÃng convert đÆợc audio sang {output.suffix}")


def _ensure_audio_file(path: Path, provider_name: str) -> None:
    if not _valid_audio_file(path):
        raise ProviderError(f"{provider_name} khÃng tạo đÆợc audio hợp lể: {path}")


def _valid_audio_file(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 128


def _looks_like_audio(content: bytes) -> bool:
    return content.startswith((b"ID3", b"RIFF", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")) or len(content) > 2048


def _download_audio_with_retry(url: str, output: Path, *, timeout: int) -> None:
    last_error: Exception | None = None
    for _attempt in range(12):
        try:
            response = requests.get(url, timeout=timeout)
            if response.status_code == 200 and _looks_like_audio(response.content):
                output.write_bytes(response.content)
                return
            last_error = ProviderError(f"HTTP {response.status_code}: {_safe_text(response.text)}")
        except Exception as exc:
            last_error = exc
        time.sleep(1.5)
    raise ProviderError(f"KhÃng tải đÆợc audio TTS: {_safe_text(str(last_error))}") from last_error


def _safe_text(text: str) -> str:
    value = str(text or "")
    value = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", value, flags=re.IGNORECASE)
    value = re.sub(r"(api[_-]?key|token|secret)=([^\s&]+)", r"\1=***", value, flags=re.IGNORECASE)
    value = re.sub(r"(xi-api-key|api-key):\s*[A-Za-z0-9._~+/=-]+", r"\1: ***", value, flags=re.IGNORECASE)
    return value[:500]
