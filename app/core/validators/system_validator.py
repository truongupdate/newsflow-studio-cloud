from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from app.config.settings import AppSettings
from app.core.models.errors import AppError
from app.core.services.ffmpeg_service import FfmpegService


@dataclass(slots=True)
class CheckResult:
    name: str
    ok: bool
    message: str


class SystemValidator:
    def __init__(self, settings: AppSettings):
        self.settings = settings
        self.ffmpeg = FfmpegService(settings.ffmpeg_path, settings.ffprobe_path)

    def run(self) -> list[CheckResult]:
        checks = [
            CheckResult("ffmpeg", self.ffmpeg.check_binary(self.settings.ffmpeg_path), self.settings.ffmpeg_path),
            CheckResult("ffprobe", self.ffmpeg.check_binary(self.settings.ffprobe_path), self.settings.ffprobe_path),
            CheckResult("PySide6", find_spec("PySide6") is not None, "Thư viện giao diện Qt"),
            CheckResult("faster-whisper", find_spec("faster_whisper") is not None, "Provider nhận diện lời nói local"),
            CheckResult("pysubs2", find_spec("pysubs2") is not None, "Nhập/xuất phụ đề"),
            CheckResult("pyttsx3", find_spec("pyttsx3") is not None, "Provider TTS offline"),
            CheckResult("edge-tts", find_spec("edge_tts") is not None, "Provider TTS tùy chọn"),
            CheckResult("thư mục xuất", Path(self.settings.output_dir).exists(), self.settings.output_dir),
            CheckResult("thư mục cache", Path(self.settings.cache_dir).exists(), self.settings.cache_dir),
        ]
        return checks

    def validate_media_input(self, path: str, *, require_audio: bool = False) -> CheckResult:
        try:
            metadata = self.ffmpeg.probe_video(path, require_audio=require_audio)
        except AppError as exc:
            detail = f" - {exc.details}" if getattr(exc, "details", None) else ""
            return CheckResult("video đầu vào", False, f"{exc.message}{detail}")
        except Exception as exc:
            return CheckResult("video đầu vào", False, str(exc))
        audio = "có audio" if metadata.audio_streams else "không có audio"
        return CheckResult(
            "video đầu vào",
            True,
            f"OK: {metadata.width}x{metadata.height}, {metadata.duration:.2f}s, {audio}",
        )
