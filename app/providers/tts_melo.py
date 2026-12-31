from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from app.providers.tts_base import (
    FileBasedTtsProvider,
    TtsSynthesisRequest,
    TtsVoice,
    safe_error,
)


class MeloTtsVietnameseProvider(FileBasedTtsProvider):
    name = "melo"
    display_name = "MeloTTS Vietnamese"
    default_voice = "vi-VN-melo"
    file_extension = "wav"
    temp_prefix = "melo_tts_"

    def __init__(self, *, device: str = "auto", ffmpeg_path: str = "ffmpeg"):
        self.device = device or "auto"
        self.ffmpeg_path = ffmpeg_path
        self._model: Any | None = None
        self._speaker_ids: dict[str, int] = {}

    def _require_ready(self, request: TtsSynthesisRequest) -> None:
        if not request.text:
            raise ValueError("Khong co noi dung hop le de tao voice MeloTTS.")

    def _render_audio(self, request: TtsSynthesisRequest, tmp_path: Path) -> None:
        model = self._load_model()
        speaker_id = self._speaker_id(request.voice)
        try:
            model.tts_to_file(request.text, speaker_id, str(tmp_path), speed=request.speed)
        except TypeError:
            model.tts_to_file(request.text, speaker_id, str(tmp_path))

    def list_voices(self) -> list[TtsVoice]:
        voices = [
            TtsVoice(
                provider=self.name,
                voice="vi-VN-melo",
                label="[MeloTTS local] Vietnam - Vietnamese default",
                country="Vietnam",
                language="Vietnamese",
                locale="vi-VN",
            )
        ]
        with contextlib.suppress(Exception):
            model = self._load_model()
            speaker_map = getattr(getattr(model, "hps", None), "data", None)
            speaker_map = getattr(speaker_map, "spk2id", None) or {}
            for speaker_name in sorted(speaker_map):
                code = f"vi:{speaker_name}"
                voices.append(
                    TtsVoice(
                        provider=self.name,
                        voice=code,
                        label=f"[MeloTTS local] Vietnam - {speaker_name}",
                        country="Vietnam",
                        language="Vietnamese",
                        locale="vi-VN",
                    )
                )
        return voices

    def check_available(self) -> tuple[bool, str]:
        try:
            from melo.api import TTS  # noqa: F401
        except Exception as exc:
            return False, f"Chua cai MeloTTS hoac thieu dependency: {safe_error(exc)}"
        return True, "MeloTTS import OK. Model Vietnamese se duoc nap khi tao audio."

    def _load_model(self):
        if self._model is not None:
            return self._model
        try:
            from melo.api import TTS
        except Exception as exc:
            raise RuntimeError("Chua cai MeloTTS. Cai bang: python -m pip install MeloTTS") from exc
        last_error: Exception | None = None
        for language in ("VI", "vi", "VN"):
            try:
                self._model = TTS(language=language, device=self.device)
                speaker_map = getattr(getattr(self._model, "hps", None), "data", None)
                speaker_map = getattr(speaker_map, "spk2id", None) or {}
                self._speaker_ids = {str(key): int(value) for key, value in speaker_map.items()}
                return self._model
            except Exception as exc:
                last_error = exc
        raise RuntimeError(
            "MeloTTS da cai nhung khong nap duoc model Vietnamese. "
            "Neu ban dung fork/model VI, hay dam bao ngon ngu VI duoc ho tro. "
            f"Loi cuoi: {safe_error(last_error or '')}"
        ) from last_error

    def _speaker_id(self, voice: str) -> int:
        raw = str(voice or "").strip()
        if ":" in raw:
            raw = raw.split(":", 1)[1].strip()
        if raw in {"vi", "vi-VN", "vi-VN-melo"}:
            raw = ""
        if raw in self._speaker_ids:
            return self._speaker_ids[raw]
        with contextlib.suppress(ValueError):
            return int(raw)
        if self._speaker_ids:
            return next(iter(self._speaker_ids.values()))
        return 0
