from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        if isinstance(value, str) and value.strip().upper() in {"", "N/A", "NAN"}:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any, default: int | None = None) -> int | None:
    try:
        if value is None:
            return default
        if isinstance(value, str) and value.strip().upper() in {"", "N/A", "NAN"}:
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _first_float(*values: Any) -> float | None:
    for value in values:
        parsed = _safe_float(value)
        if parsed is not None:
            return parsed
    return None


def _parse_ratio(value: Any) -> float | None:
    if not value:
        return None
    raw_value = str(value).strip()
    if raw_value in {"0/0", "N/A"}:
        return None
    if "/" not in raw_value:
        return _safe_float(raw_value)
    numerator, denominator = raw_value.split("/", 1)
    denominator_value = _safe_float(denominator)
    numerator_value = _safe_float(numerator)
    if not denominator_value or numerator_value is None:
        return None
    return numerator_value / denominator_value


@dataclass(slots=True)
class VideoStream:
    index: int
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None

    @classmethod
    def from_stream(cls, stream: dict[str, Any]) -> "VideoStream":
        return cls(
            index=int(_safe_int(stream.get("index"), 0) or 0),
            codec=stream.get("codec_name"),
            width=_safe_int(stream.get("width")),
            height=_safe_int(stream.get("height")),
            fps=_parse_ratio(stream.get("avg_frame_rate") or stream.get("r_frame_rate")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AudioStream:
    index: int
    codec: str | None = None
    language: str | None = None
    channels: int | None = None

    @classmethod
    def from_stream(cls, stream: dict[str, Any]) -> "AudioStream":
        tags = stream.get("tags") or {}
        return cls(
            index=int(_safe_int(stream.get("index"), 0) or 0),
            codec=stream.get("codec_name"),
            language=tags.get("language"),
            channels=_safe_int(stream.get("channels")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SubtitleStream:
    index: int
    codec: str | None = None
    language: str | None = None
    title: str | None = None

    @classmethod
    def from_stream(cls, stream: dict[str, Any]) -> "SubtitleStream":
        tags = stream.get("tags") or {}
        return cls(
            index=int(_safe_int(stream.get("index"), 0) or 0),
            codec=stream.get("codec_name"),
            language=tags.get("language"),
            title=tags.get("title"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MediaMetadata:
    path: str
    duration: float = 0.0
    format_name: str | None = None
    bitrate: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_streams: list[VideoStream] | None = None
    audio_streams: list[AudioStream] | None = None
    subtitle_streams: list[SubtitleStream] | None = None

    @classmethod
    def from_ffprobe(cls, path: str, probe: dict[str, Any]) -> "MediaMetadata":
        streams = [item for item in probe.get("streams") or [] if isinstance(item, dict)]
        format_data = probe.get("format") if isinstance(probe.get("format"), dict) else {}
        video_streams = [VideoStream.from_stream(item) for item in streams if item.get("codec_type") == "video"]
        audio_streams = [AudioStream.from_stream(item) for item in streams if item.get("codec_type") == "audio"]
        subtitle_streams = [SubtitleStream.from_stream(item) for item in streams if item.get("codec_type") == "subtitle"]
        first_video = video_streams[0] if video_streams else None
        duration = _first_float(
            format_data.get("duration"),
            *(stream.get("duration") for stream in streams),
        ) or 0.0
        bitrate = _safe_int(format_data.get("bit_rate"))
        return cls(
            path=path,
            duration=duration,
            format_name=format_data.get("format_name"),
            bitrate=bitrate,
            width=first_video.width if first_video else None,
            height=first_video.height if first_video else None,
            fps=first_video.fps if first_video else None,
            video_streams=video_streams,
            audio_streams=audio_streams,
            subtitle_streams=subtitle_streams,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MediaMetadata":
        return cls(
            path=data.get("path", ""),
            duration=float(data.get("duration", 0) or 0),
            format_name=data.get("format_name"),
            bitrate=data.get("bitrate"),
            width=data.get("width"),
            height=data.get("height"),
            fps=data.get("fps"),
            video_streams=[VideoStream(**item) for item in data.get("video_streams") or []],
            audio_streams=[AudioStream(**item) for item in data.get("audio_streams") or []],
            subtitle_streams=[SubtitleStream(**item) for item in data.get("subtitle_streams") or []],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "duration": self.duration,
            "format_name": self.format_name,
            "bitrate": self.bitrate,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "video_streams": [item.to_dict() for item in self.video_streams or []],
            "audio_streams": [item.to_dict() for item in self.audio_streams or []],
            "subtitle_streams": [item.to_dict() for item in self.subtitle_streams or []],
        }

    @property
    def has_video(self) -> bool:
        return bool(self.video_streams)

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_streams)
