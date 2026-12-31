from __future__ import annotations

import tempfile
from pathlib import Path

from app.providers.tts_base import (
    TtsVoice,
    finalize_audio_output,
    parse_synthesize_request,
    safe_error,
    valid_audio_file,
)
from modules.nghitts_adapter import NghiTtsAdapter

class NghiTtsProvider:
    name = "nghitts"
    display_name = "NGHI-TTS offline"
    default_voice = "calmwoman3688"

    def __init__(
        self,
        *,
        enabled: bool = True,
        mode: str = "local",
        base_url: str = "http://localhost:5173",
        model_dir: str = "third_party/nghitts/public/tts-model/vi",
        fallback_edge_tts: bool = True,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        piper_path: str = "piper",
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.adapter = NghiTtsAdapter(
            enabled=enabled,
            mode=mode,
            base_url=base_url,
            model_dir=model_dir,
            fallback_edge_tts=fallback_edge_tts,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            piper_path=piper_path,
        )

    def synthesize(self, text: str, *args, **kwargs) -> str:
        request = parse_synthesize_request(text, args, kwargs, default_voice=self.default_voice)
        if not request.output_path:
            raise ValueError("Thieu output_path cho NGHI-TTS.")
        if not request.text:
            raise ValueError("Khong co noi dung hop le de tao voice NGHI-TTS.")
        output = Path(request.output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        model = _clean_nghitts_voice(request.voice or self.default_voice)
        with tempfile.TemporaryDirectory(prefix="nghitts_provider_") as tmp_dir:
            tmp_wav = Path(tmp_dir) / "nghitts.wav"
            self.adapter.synthesize_text(request.text, model, request.speed, tmp_wav)
            if not valid_audio_file(tmp_wav):
                raise RuntimeError("NGHI-TTS khong tao file audio hop le.")
            return finalize_audio_output(tmp_wav, output, ffmpeg_path=self.ffmpeg_path)

    def list_voices(self) -> list[TtsVoice]:
        voices: list[TtsVoice] = []
        for item in self.adapter.list_models():
            name = str(item.get("name") or "")
            model_id = str(item.get("id") or name)
            if not name:
                continue
            label = f"[NGHI-TTS offline] {item.get('country') or item.get('language') or 'Local'} - {name}"
            if item.get("celebrity"):
                label += " [celebrity]"
            voices.append(
                TtsVoice(
                    provider=self.name,
                    voice=model_id,
                    label=label,
                    country=str(item.get("country") or ""),
                    language=str(item.get("language") or ""),
                    locale=str(item.get("locale") or ""),
                    gender=str(item.get("gender") or ""),
                )
            )
        return voices

    def check_available(self) -> tuple[bool, str]:
        try:
            status = self.adapter.check_connection()
        except Exception as exc:
            hint = ""
            try:
                hint = self.adapter.runtime_hint()
            except Exception:
                pass
            return False, f"{safe_error(exc)} {hint}".strip()
        if "ready_for_synthesis" in status:
            ready = bool(status.get("ready_for_synthesis"))
        else:
            ready = bool(status.get("ok"))
        message = str(status.get("message") or "")
        if not ready:
            hint = ""
            try:
                hint = self.adapter.runtime_hint()
            except Exception:
                pass
            message = " ".join(part for part in [message, hint] if part)
        return ready, message or ("NGHI-TTS OK" if ready else "NGHI-TTS chua san sang")

def _clean_nghitts_voice(voice: str) -> str:
    raw = str(voice or "").strip()
    if raw.lower().startswith("nghitts:"):
        return raw.split(":", 1)[1].strip() or "calmwoman3688"
    return raw or "calmwoman3688"
