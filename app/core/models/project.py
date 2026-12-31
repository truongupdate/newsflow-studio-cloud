from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.core.models.media import MediaMetadata
from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.models.subtitle import SubtitleTrack


SCHEMA_VERSION = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class Project:
    name: str = "Dự án chưa đặt tên"
    project_id: str = field(default_factory=lambda: str(uuid4()))
    schema_version: int = SCHEMA_VERSION
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    source_video: str = ""
    metadata: MediaMetadata | None = None
    subtitles: dict[str, SubtitleTrack] = field(default_factory=dict)
    video_transform: VideoTransformConfig = field(default_factory=VideoTransformConfig)
    audio_mix: AudioMixConfig = field(default_factory=AudioMixConfig)
    render_config: RenderConfig = field(default_factory=RenderConfig)
    presets: dict[str, Any] = field(default_factory=dict)
    timeline: dict[str, Any] = field(default_factory=lambda: {"in_ms": 0, "out_ms": None})
    project_path: str = ""

    def touch(self) -> None:
        self.updated_at = utc_now()

    def set_media(self, metadata: MediaMetadata) -> None:
        self.source_video = metadata.path
        self.metadata = metadata
        self.touch()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "source_video": self.source_video,
            "metadata": self.metadata.to_dict() if self.metadata else None,
            "subtitles": {key: track.to_dict() for key, track in self.subtitles.items()},
            "video_transform": self.video_transform.to_dict(),
            "audio_mix": self.audio_mix.to_dict(),
            "render_config": self.render_config.to_dict(),
            "presets": self.presets,
            "timeline": self.timeline,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Project":
        metadata_data = data.get("metadata")
        project = cls(
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
            project_id=data.get("project_id") or str(uuid4()),
            name=data.get("name") or "Dự án chưa đặt tên",
            created_at=data.get("created_at") or utc_now(),
            updated_at=data.get("updated_at") or utc_now(),
            source_video=data.get("source_video") or "",
            metadata=MediaMetadata.from_dict(metadata_data) if metadata_data else None,
            subtitles={key: SubtitleTrack.from_dict(value) for key, value in (data.get("subtitles") or {}).items()},
            video_transform=VideoTransformConfig.from_dict(data.get("video_transform") or {}),
            audio_mix=AudioMixConfig.from_dict(data.get("audio_mix") or {}),
            render_config=RenderConfig.from_dict(data.get("render_config") or {}),
            presets=data.get("presets") or {},
            timeline=data.get("timeline") or {"in_ms": 0, "out_ms": None},
        )
        return project
