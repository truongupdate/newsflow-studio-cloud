from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config.secrets import get_env_secret
from app.providers.tts_edge import EdgeTtsProvider
from app.providers.tts_elevenlabs import ElevenLabsTtsProvider
from app.providers.tts_fallback import FallbackTtsProvider
from app.providers.tts_fpt import FptAiTtsProvider
from app.providers.tts_melo import MeloTtsVietnameseProvider
from app.providers.tts_nghitts import NghiTtsProvider
from app.providers.tts_omnivoice import OmniVoiceTtsProvider
from app.providers.tts_piper import PiperTtsProvider

TTS_PROVIDER_CHOICES: list[tuple[str, str]] = [
    ("OmniVoice clone/custom", "omnivoice"),
    ("MeloTTS Vietnamese", "melo"),
    ("Piper TTS", "piper"),
    ("NGHI-TTS / Giọng đọc offline", "nghitts"),
    ("Edge TTS (experimental/free online)", "edge"),
    ("FPT.AI", "fpt"),
    ("ElevenLabs", "elevenlabs"),
]

_ALIASES = {
    "melotts vietnamese": "melo",
    "melotts": "melo",
    "melo": "melo",
    "piper tts": "piper",
    "piper local": "piper",
    "piper": "piper",
    "nghi-tts / giọng đọc offline": "nghitts",
    "nghitts": "nghitts",
    "nghi-tts": "nghitts",
    "nghi_tts": "nghitts",
    "nghi": "nghitts",
    "edge tts": "edge",
    "edge tts (experimental/free online)": "edge",
    "edge-tts": "edge",
    "edge": "edge",
    "fpt.ai": "fpt",
    "fpt": "fpt",
    "elevenlabs": "elevenlabs",
    "eleven labs": "elevenlabs",
    "eleven": "elevenlabs",
    "omnivoice": "omnivoice",
    "omni voice": "omnivoice",
    "omnivoice clone": "omnivoice",
}


def normalize_tts_provider_name(value: str) -> str:
    key = str(value or "").strip().lower()
    return _ALIASES.get(key, key or "melo")


def provider_display_name(value: str) -> str:
    normalized = normalize_tts_provider_name(value)
    for label, code in TTS_PROVIDER_CHOICES:
        if code == normalized:
            return label
    return value or "MeloTTS Vietnamese"


def provider_order(selected: str) -> list[str]:
    selected_code = normalize_tts_provider_name(selected)
    base = ["melo", "piper", "nghitts", "edge", "fpt", "elevenlabs", "omnivoice"]
    if selected_code in base:
        return [selected_code] + [item for item in base if item != selected_code]
    return base


def make_provider_chain(
    selected: str = "melo",
    *,
    config: Any | None = None,
    selected_voice: str = "",
    reuse_cache: bool = True,
    ffmpeg_path: str = "ffmpeg",
) -> FallbackTtsProvider:
    providers = [
        make_single_provider(code, config=config, ffmpeg_path=ffmpeg_path) for code in provider_order(selected)
    ]
    return FallbackTtsProvider(providers, selected_voice=selected_voice, reuse_cache=reuse_cache)


def make_single_provider(code: str, *, config: Any | None = None, ffmpeg_path: str = "ffmpeg"):
    normalized = normalize_tts_provider_name(code)
    if normalized == "melo":
        return MeloTtsVietnameseProvider(ffmpeg_path=ffmpeg_path)
    if normalized == "omnivoice":
        return OmniVoiceTtsProvider(ffmpeg_path=ffmpeg_path)
    if normalized == "piper":
        piper_path = str(getattr(config, "piper_path", "piper") or "piper")
        piper_model = str(getattr(config, "piper_model_path", "") or "")
        return PiperTtsProvider(piper_path, piper_model, ffmpeg_path=ffmpeg_path)
    if normalized == "edge":
        return EdgeTtsProvider(ffmpeg_path=ffmpeg_path)
    if normalized == "nghitts":
        return NghiTtsProvider(
            enabled=True,
            mode=str(getattr(config, "nghitts_mode", "local") or "local"),
            base_url=str(getattr(config, "nghitts_url", "http://localhost:5173") or "http://localhost:5173"),
            model_dir=str(getattr(config, "nghitts_model_dir", "third_party/nghitts/public/tts-model/vi") or "third_party/nghitts/public/tts-model/vi"),
            fallback_edge_tts=bool(getattr(config, "nghitts_fallback_edge_tts", True)),
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=str(getattr(config, "ffprobe_path", "ffprobe") or "ffprobe"),
            piper_path=str(getattr(config, "piper_path", "piper") or "piper"),
        )
    if normalized == "fpt":
        return FptAiTtsProvider(get_env_secret("FPT_AI_API_KEY", ""), ffmpeg_path=ffmpeg_path)
    if normalized == "elevenlabs":
        return ElevenLabsTtsProvider(get_env_secret("ELEVENLABS_API_KEY", ""), ffmpeg_path=ffmpeg_path)
    return MeloTtsVietnameseProvider(ffmpeg_path=ffmpeg_path)


def provider_output_extension(selected: str) -> str:
    normalized = normalize_tts_provider_name(selected)
    if normalized in {"melo", "piper"}:
        return "wav"
    return "mp3"


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]
