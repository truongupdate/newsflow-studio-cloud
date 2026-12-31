from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class SubtitleSegment:
    start_ms: int
    end_ms: int
    text: str
    translation: str = ""

    def __post_init__(self) -> None:
        if self.start_ms < 0:
            self.start_ms = 0
        if self.end_ms < self.start_ms:
            self.end_ms = self.start_ms + 500

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubtitleSegment":
        return cls(
            start_ms=int(data.get("start_ms", 0)),
            end_ms=int(data.get("end_ms", 0)),
            text=str(data.get("text", "")),
            translation=str(data.get("translation", "")),
        )


@dataclass(slots=True)
class SubtitleTrack:
    language: str = "und"
    name: str = "Bản gốc"
    segments: list[SubtitleSegment] = field(default_factory=list)
    style: dict[str, Any] = field(default_factory=dict)

    def sorted_segments(self) -> list[SubtitleSegment]:
        return sorted(self.segments, key=lambda item: (item.start_ms, item.end_ms))

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "name": self.name,
            "segments": [segment.to_dict() for segment in self.segments],
            "style": self.style,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubtitleTrack":
        return cls(
            language=data.get("language", "und"),
            name=data.get("name", "Bản gốc"),
            segments=[SubtitleSegment.from_dict(item) for item in data.get("segments") or []],
            style=data.get("style") or {},
        )
