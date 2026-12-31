from __future__ import annotations

from pathlib import Path

import requests

from app.providers.tts_base import (
    FileBasedTtsProvider,
    TtsSynthesisRequest,
    TtsVoice,
    retry_sleep,
    safe_error,
    valid_audio_file,
)

FPT_TTS_ENDPOINT = "https://api.fpt.ai/hmi/tts/v5"


class FptAiTtsProvider(FileBasedTtsProvider):
    name = "fpt"
    display_name = "FPT.AI"
    default_voice = "banmai"
    file_extension = "mp3"
    temp_prefix = "fpt_tts_"

    def __init__(
        self, api_key: str = "", *, endpoint: str = FPT_TTS_ENDPOINT, ffmpeg_path: str = "ffmpeg", timeout: int = 120
    ):
        self.api_key = (api_key or "").strip()
        self.endpoint = endpoint or FPT_TTS_ENDPOINT
        self.ffmpeg_path = ffmpeg_path
        self.timeout = max(15, int(timeout or 120))

    def _require_ready(self, request: TtsSynthesisRequest) -> None:
        if not self.api_key:
            raise RuntimeError("Thieu FPT_AI_API_KEY trong .env hoac bien moi truong.")

    def _render_audio(self, request: TtsSynthesisRequest, tmp_path: Path) -> None:
        headers = {
            "api-key": self.api_key,
            "voice": request.voice or self.default_voice,
            "speed": _fpt_speed(request.speed),
            "format": "mp3",
        }
        response = requests.post(
            self.endpoint, data=request.text.encode("utf-8"), headers=headers, timeout=self.timeout
        )
        if response.status_code >= 400:
            raise RuntimeError(f"FPT.AI TTS HTTP {response.status_code}: {safe_error(response.text)}")
        audio_url = _extract_audio_url(response)
        if not audio_url:
            raise RuntimeError(f"FPT.AI TTS khong tra ve audio URL: {safe_error(response.text)}")
        self._download_audio(audio_url, tmp_path)

    def list_voices(self) -> list[TtsVoice]:
        return [
            TtsVoice(
                "fpt",
                "banmai",
                "[FPT.AI online] Vietnam - Ban Mai (Northern female)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "lannhi",
                "[FPT.AI online] Vietnam - Lan Nhi (Southern female)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "leminh",
                "[FPT.AI online] Vietnam - Le Minh (Northern male)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Male",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "myan",
                "[FPT.AI online] Vietnam - My An (Central female)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "thuminh",
                "[FPT.AI online] Vietnam - Thu Minh",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "giahuy",
                "[FPT.AI online] Vietnam - Gia Huy",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Male",
                online=True,
            ),
            TtsVoice(
                "fpt",
                "linhsan",
                "[FPT.AI online] Vietnam - Linh San",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
            ),
        ]

    def check_available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "Chua co FPT_AI_API_KEY trong .env/bien moi truong."
        return True, "FPT.AI TTS da co API key. Provider online co the tinh phi/gioi han theo tai khoan."

    def _download_audio(self, url: str, target: Path) -> None:
        last_text = ""
        for attempt in range(1, 8):
            response = requests.get(url, timeout=self.timeout)
            content_type = response.headers.get("content-type", "")
            if response.status_code == 200 and response.content and "text/html" not in content_type.lower():
                target.write_bytes(response.content)
                if valid_audio_file(target):
                    return
            last_text = response.text[:300] if response.text else f"HTTP {response.status_code}"
            retry_sleep(attempt, base=1.0, cap=6.0)
        raise RuntimeError(f"FPT.AI audio chua san sang hoac download loi: {safe_error(last_text)}")


def _fpt_speed(speed: float) -> str:
    # FPT uses an integer-ish speed scale centered near 0. Keep conservative values.
    value = int(round((float(speed or 1.0) - 1.0) * 5))
    return str(max(-3, min(3, value)))


def _extract_audio_url(response: requests.Response) -> str:
    try:
        data = response.json()
    except Exception:
        return ""
    if isinstance(data, dict):
        for key in ("async", "url", "audio", "audio_url"):
            value = data.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return value
    return ""
