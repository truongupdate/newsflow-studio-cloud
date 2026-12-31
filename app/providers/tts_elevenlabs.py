from __future__ import annotations

from pathlib import Path

import requests

from app.providers.tts_base import (
    FileBasedTtsProvider,
    TtsSynthesisRequest,
    TtsVoice,
    safe_error,
)

ELEVEN_TTS_BASE_URL = "https://api.elevenlabs.io/v1"
ELEVEN_DEFAULT_MODEL = "eleven_multilingual_v2"


class ElevenLabsTtsProvider(FileBasedTtsProvider):
    name = "elevenlabs"
    display_name = "ElevenLabs"
    default_voice = "21m00Tcm4TlvDq8ikWAM"
    file_extension = "mp3"
    temp_prefix = "eleven_tts_"

    def __init__(
        self,
        api_key: str = "",
        *,
        base_url: str = ELEVEN_TTS_BASE_URL,
        model_id: str = ELEVEN_DEFAULT_MODEL,
        ffmpeg_path: str = "ffmpeg",
        timeout: int = 120,
    ):
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or ELEVEN_TTS_BASE_URL).rstrip("/")
        self.model_id = model_id or ELEVEN_DEFAULT_MODEL
        self.ffmpeg_path = ffmpeg_path
        self.timeout = max(15, int(timeout or 120))

    def _require_ready(self, request: TtsSynthesisRequest) -> None:
        if not self.api_key:
            raise RuntimeError("Thieu ELEVENLABS_API_KEY trong .env hoac bien moi truong.")

    def _render_audio(self, request: TtsSynthesisRequest, tmp_path: Path) -> None:
        voice_id = request.voice or self.default_voice
        url = f"{self.base_url}/text-to-speech/{voice_id}"
        headers = {
            "xi-api-key": self.api_key,
            "accept": "audio/mpeg",
            "content-type": "application/json",
        }
        payload = {
            "text": request.text,
            "model_id": self.model_id,
            "voice_settings": {
                "stability": 0.45,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        }
        response = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
        if response.status_code >= 400:
            raise RuntimeError(f"ElevenLabs TTS HTTP {response.status_code}: {safe_error(response.text)}")
        tmp_path.write_bytes(response.content)

    def list_voices(self) -> list[TtsVoice]:
        voices = [
            TtsVoice(
                "elevenlabs",
                "21m00Tcm4TlvDq8ikWAM",
                "[ElevenLabs online] Multilingual - Rachel",
                "United States",
                "Multilingual",
                "multi",
                "Female",
                online=True,
            ),
            TtsVoice(
                "elevenlabs",
                "pNInz6obpgDQGcFmaJgB",
                "[ElevenLabs online] Multilingual - Adam",
                "United States",
                "Multilingual",
                "multi",
                "Male",
                online=True,
            ),
            TtsVoice(
                "elevenlabs",
                "EXAVITQu4vr4xnSDxMaL",
                "[ElevenLabs online] Multilingual - Bella",
                "United States",
                "Multilingual",
                "multi",
                "Female",
                online=True,
            ),
        ]
        if not self.api_key:
            return voices
        try:
            response = requests.get(f"{self.base_url}/voices", headers={"xi-api-key": self.api_key}, timeout=20)
            if response.status_code >= 400:
                return voices
            data = response.json()
            raw_voices = data.get("voices") if isinstance(data, dict) else None
            if not isinstance(raw_voices, list):
                return voices
            seen = {voice.voice for voice in voices}
            for item in raw_voices:
                if not isinstance(item, dict):
                    continue
                voice_id = str(item.get("voice_id") or "").strip()
                name = str(item.get("name") or voice_id).strip()
                if not voice_id or voice_id in seen:
                    continue
                seen.add(voice_id)
                labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
                gender = str(labels.get("gender") or "").title()
                accent = str(labels.get("accent") or "Multilingual").title()
                voices.append(
                    TtsVoice(
                        "elevenlabs",
                        voice_id,
                        f"[ElevenLabs online] {accent} - {name}",
                        accent,
                        "Multilingual",
                        "multi",
                        gender,
                        online=True,
                    )
                )
        except Exception:
            return voices
        return voices

    def check_available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "Chua co ELEVENLABS_API_KEY trong .env/bien moi truong."
        return True, "ElevenLabs da co API key. Provider online co quota/chi phi theo tai khoan."
