from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app.providers.tts_base import (
    FileBasedTtsProvider,
    TtsSynthesisRequest,
    TtsVoice,
    infer_country_from_locale,
    piper_model_candidates,
    safe_error,
)


class PiperTtsProvider(FileBasedTtsProvider):
    name = "piper"
    display_name = "Piper TTS"
    default_voice = ""
    file_extension = "wav"
    temp_prefix = "piper_tts_"

    def __init__(self, piper_path: str = "piper", model_path: str = "", *, ffmpeg_path: str = "ffmpeg"):
        self.piper_path = piper_path
        self.model_path = model_path
        self.ffmpeg_path = ffmpeg_path

    def _resolve_voice(self, request: TtsSynthesisRequest) -> TtsSynthesisRequest:
        model_path = str(request.voice or self.model_path or self._first_model_path() or "").strip()
        request.voice = model_path
        return request

    def _require_ready(self, request: TtsSynthesisRequest) -> None:
        if not request.voice:
            raise RuntimeError(
                "Chua cau hinh Piper model. Dat file .onnx trong models/piper hoac nhap duong dan voice."
            )

    def _render_audio(self, request: TtsSynthesisRequest, tmp_path: Path) -> None:
        self._run_piper_cli(request.text, request.voice, tmp_path, speed=request.speed)

    def list_voices(self) -> list[TtsVoice]:
        voices: list[TtsVoice] = []
        for path in piper_model_candidates(Path(__file__).resolve().parents[2]):
            stem = path.stem
            locale = _infer_locale(stem)
            country = infer_country_from_locale(locale)
            language = "Vietnamese" if locale.lower().startswith("vi") else locale[:2].upper()
            voices.append(
                TtsVoice(
                    provider=self.name,
                    voice=str(path),
                    label=f"[Piper local] {country or 'Local'} - {stem}",
                    country=country,
                    language=language,
                    locale=locale,
                )
            )
        return voices

    def check_available(self) -> tuple[bool, str]:
        if not shutil.which(self.piper_path) and not Path(self.piper_path).exists():
            return (
                False,
                f"Khong tim thay Piper executable: {self.piper_path}. Cai bang: python -m pip install piper-tts",
            )
        models = piper_model_candidates(Path(__file__).resolve().parents[2])
        if not (self.model_path or models):
            return False, "Piper da cai nhung chua co model .onnx trong models/piper."
        return True, f"Piper OK, tim thay {len(models)} model local."

    def _run_piper_cli(self, text: str, model_path: str, output_path: Path, *, speed: float) -> None:
        length_scale = max(0.2, min(4.0, 1.0 / max(0.25, float(speed or 1.0))))
        command = [self.piper_path, "--model", model_path, "--output_file", str(output_path)]
        if abs(length_scale - 1.0) > 0.01:
            command.extend(["--length-scale", f"{length_scale:.4f}"])
        process = subprocess.run(
            command,
            input=text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if process.returncode != 0 and "--length-scale" in command:
            command = [self.piper_path, "--model", model_path, "--output_file", str(output_path)]
            process = subprocess.run(
                command,
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        if process.returncode != 0:
            raise RuntimeError(safe_error(process.stderr.strip() or "Piper TTS failed."))

    def _first_model_path(self) -> str:
        candidates = piper_model_candidates(Path(__file__).resolve().parents[2])
        vietnamese = [path for path in candidates if path.stem.lower().startswith(("vi_", "vi-", "vi-vn", "vi_vn"))]
        return str((vietnamese or candidates)[0]) if candidates else ""


def _infer_locale(stem: str) -> str:
    lowered = stem.lower().replace("-", "_")
    if lowered.startswith("vi_vn") or lowered.startswith("vi_"):
        return "vi-VN"
    parts = lowered.split("_")
    if len(parts) >= 2 and len(parts[0]) == 2 and len(parts[1]) == 2:
        return f"{parts[0]}-{parts[1].upper()}"
    return parts[0] if parts else ""
