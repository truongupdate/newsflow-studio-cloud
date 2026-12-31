from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.models.errors import AppError, ValidationError

logger = logging.getLogger("ai_video_factory.media_probe")


@dataclass(slots=True)
class MediaInfo:
    path: str
    duration: float = 0.0
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    audio_codec: str = ""
    audio_sample_rate: int | None = None
    audio_channels: int | None = None
    video_codec: str = ""
    source: str = "local"
    has_audio: bool = False
    has_video: bool = False

    @property
    def resolution(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return "unknown"


class MediaProbe:
    def __init__(self, ffprobe_path: str = "ffprobe"):
        self.ffprobe_path = ffprobe_path

    def validate(self) -> None:
        if not Path(self.ffprobe_path).exists() and shutil.which(self.ffprobe_path) is None:
            raise ValidationError("Không tìm thấy FFprobe, vui lòng cấu hình đường dẫn trong Settings.")

    def validate_input_file(self, path: str, *, min_size_bytes: int = 1) -> Path:
        if not str(path or "").strip():
            raise ValidationError("Chưa chọn file media đầu vào.")
        source = Path(path).expanduser()
        if not source.exists():
            raise ValidationError(f"File media không tồn tại: {path}")
        if not source.is_file():
            raise ValidationError(f"Đường dẫn không phải file media: {path}")
        if source.stat().st_size < max(0, int(min_size_bytes)):
            raise ValidationError(f"File media rỗng hoặc quá nhỏ để xử lý: {path}")
        return source

    def probe(self, path: str) -> MediaInfo:
        source = self.validate_input_file(path)
        self.validate()
        args = [
            self.ffprobe_path,
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(source),
        ]
        logger.info("Probe media: %s", subprocess.list2cmdline(args))
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=90,
        )
        if completed.returncode != 0:
            raise AppError(
                "FFprobe đọc metadata thất bại.", details=completed.stderr.strip() or completed.stdout.strip()
            )
        if not (completed.stdout or "").strip():
            raise AppError("FFprobe không trả về JSON metadata.", details=completed.stderr.strip() or "stdout rỗng")
        try:
            data = json.loads(completed.stdout or "{}")
        except (json.JSONDecodeError, TypeError) as exc:
            raise AppError("Không đọc được kết quả FFprobe.", details=(completed.stdout or "")[:1000]) from exc
        info = media_info_from_ffprobe(str(source), data)
        self.validate_media_info(info, require_video=False)
        return info

    def probe_video(self, path: str, *, require_audio: bool = False) -> MediaInfo:
        info = self.probe(path)
        self.validate_media_info(info, require_video=True, require_audio=require_audio)
        return info

    def duration(self, path: str) -> float:
        return self.probe(path).duration

    def dimensions(self, path: str) -> tuple[int, int]:
        info = self.probe(path)
        return int(info.width or 0), int(info.height or 0)

    def validate_media_info(
        self,
        info: MediaInfo,
        *,
        require_video: bool = True,
        require_audio: bool = False,
        min_duration_seconds: float = 0.05,
    ) -> None:
        if require_video and not info.has_video:
            raise ValidationError("File đã chọn không có luồng video hợp lệ.")
        if info.has_video and not _valid_codec(info.video_codec):
            raise ValidationError("Không đọc được codec video hợp lệ. File có thể hỏng hoặc codec không được hỗ trợ.")
        if info.has_video and (not info.width or not info.height or int(info.width) <= 0 or int(info.height) <= 0):
            raise ValidationError("Không đọc được độ phân giải video. File có thể hỏng hoặc codec không được hỗ trợ.")
        if info.duration <= 0 or info.duration < min_duration_seconds:
            raise ValidationError("Không đọc được thời lượng media hợp lệ. File có thể hỏng, rỗng hoặc sai định dạng.")
        if require_audio and not info.has_audio:
            raise ValidationError("Video không có luồng audio. Chức năng STT/lồng tiếng cần audio đầu vào.")
        if require_audio and not _valid_codec(info.audio_codec):
            raise ValidationError(
                "Không đọc được codec audio hợp lệ. File có thể hỏng hoặc codec audio không được hỗ trợ."
            )


def media_info_from_ffprobe(path: str, data: dict[str, Any]) -> MediaInfo:
    streams = data.get("streams") or []
    format_data = data.get("format") or {}
    video = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio = next((item for item in streams if item.get("codec_type") == "audio"), {})
    return MediaInfo(
        path=path,
        duration=_float(format_data.get("duration")) or _float(video.get("duration")) or 0.0,
        width=_int(video.get("width")),
        height=_int(video.get("height")),
        fps=_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        audio_codec=str(audio.get("codec_name") or ""),
        audio_sample_rate=_int(audio.get("sample_rate")),
        audio_channels=_int(audio.get("channels")),
        video_codec=str(video.get("codec_name") or ""),
        has_audio=bool(audio),
        has_video=bool(video),
    )


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fps(value: Any) -> float | None:
    if not value or value == "0/0":
        return None
    if isinstance(value, str) and "/" in value:
        left, right = value.split("/", 1)
        denominator = _float(right)
        if not denominator:
            return None
        numerator = _float(left)
        return round((numerator or 0.0) / denominator, 3)
    return _float(value)


def _valid_codec(codec: str | None) -> bool:
    return bool(str(codec or "").strip()) and str(codec or "").strip().lower() not in {"unknown", "none", "n/a"}
