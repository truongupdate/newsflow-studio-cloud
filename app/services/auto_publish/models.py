"""Auto Publish models and enums."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class JobStatus(str, Enum):
    """Job execution status."""
    PENDING = "pending"
    SCRAPING = "scraping"
    ANALYZING = "analyzing"
    WRITING_SCRIPT = "writing_script"
    RENDERING = "rendering"
    READY = "ready"
    SCHEDULED = "scheduled"
    POSTING = "posting"
    POSTED = "posted"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class PublishPlatform(str, Enum):
    """Supported publishing platforms."""
    TIKTOK = "tiktok"
    YOUTUBE = "youtube"
    FACEBOOK = "facebook"


@dataclass
class AutoPublishJob:
    """Auto publish job record."""
    id: str
    config: dict[str, Any]
    platforms: list[PublishPlatform]
    status: JobStatus = JobStatus.PENDING
    progress: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    scheduled_time: datetime | None = None
    output_path: str | None = None
    error_log: str | None = None
    video_url: str | None = None
    
    @property
    def error(self) -> str | None:
        """Get error message from log."""
        return self.error_log
    
    @property
    def video_path(self) -> str | None:
        """Alias for output_path."""
        return self.output_path
    
    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        return {
            "id": self.id,
            "config": self.config,
            "platforms": [p.value for p in self.platforms],
            "status": self.status.value,
            "progress": self.progress,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "scheduled_time": self.scheduled_time.isoformat() if self.scheduled_time else None,
            "output_path": self.output_path,
            "error_log": self.error_log,
            "video_url": self.video_url,
        }
    
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AutoPublishJob:
        """Create from dictionary."""
        return cls(
            id=data["id"],
            config=data["config"],
            platforms=[PublishPlatform(p) for p in data["platforms"]],
            status=JobStatus(data["status"]),
            progress=data["progress"],
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
            scheduled_time=datetime.fromisoformat(data["scheduled_time"]) if data.get("scheduled_time") else None,
            output_path=data.get("output_path"),
            error_log=data.get("error_log"),
            video_url=data.get("video_url"),
        )
