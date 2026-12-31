from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


class ReupStatus(StrEnum):
    DRAFT = "draft"
    READY = "ready"
    WAITING_SCHEDULE = "waiting_schedule"
    PREFLIGHT_CHECKING = "preflight_checking"
    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSING_VIDEO = "processing_video"
    UPLOADING = "uploading"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    RETRYING = "retrying"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


RUNNABLE_REUP_STATUSES = {
    ReupStatus.READY.value,
    ReupStatus.WAITING_SCHEDULE.value,
    ReupStatus.PENDING.value,
    ReupStatus.FAILED.value,
    ReupStatus.RETRYING.value,
}
TERMINAL_REUP_STATUSES = {
    ReupStatus.PUBLISHED.value,
    ReupStatus.FAILED.value,
    ReupStatus.CANCELLED.value,
    ReupStatus.DRAFT.value,
    ReupStatus.SKIPPED.value,
}


@dataclass(slots=True)
class ReupJob:
    platform: str
    account_id: str
    video_path: str
    title: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    thumbnail_path: str = ""
    privacy: str = "private"
    schedule_time: str = ""
    status: str = ReupStatus.PENDING.value
    progress: int = 0
    error_message: str = ""
    id: str = field(default_factory=lambda: f"reup_{uuid.uuid4().hex[:12]}")
    options: dict[str, Any] = field(default_factory=dict)
    max_retries: int = 3
    attempts: int = 0
    delay_seconds: int = 5
    remote_id: str = ""
    publish_url: str = ""
    file_action: str = ""
    log_path: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def normalized(self) -> ReupJob:
        self.platform = normalize_platform(self.platform)
        self.account_id = (self.account_id or "default").strip()
        self.video_path = str(Path(self.video_path).expanduser()) if self.video_path else ""
        self.thumbnail_path = str(Path(self.thumbnail_path).expanduser()) if self.thumbnail_path else ""
        self.title = self.title.strip()
        self.description = self.description.strip()
        self.privacy = (self.privacy or "private").strip()
        self.status = (self.status or ReupStatus.PENDING.value).strip()
        self.progress = max(0, min(100, int(self.progress or 0)))
        self.max_retries = max(0, int(self.max_retries or 0))
        self.attempts = max(0, int(self.attempts or 0))
        self.delay_seconds = max(0, int(self.delay_seconds or 0))
        self.tags = normalize_tags(self.tags)
        return self

    @property
    def consent_confirmed(self) -> bool:
        return bool(self.options.get("rights_confirmed"))

    @property
    def should_schedule(self) -> bool:
        return bool(parse_schedule_time(self.schedule_time))

    def to_db_tuple(self) -> tuple[Any, ...]:
        self.normalized()
        now = time.time()
        if not self.created_at:
            self.created_at = now
        self.updated_at = now
        return (
            self.id,
            self.platform,
            self.account_id,
            self.video_path,
            self.title,
            self.description,
            json.dumps(self.tags, ensure_ascii=False),
            self.thumbnail_path,
            self.privacy,
            self.schedule_time,
            self.status,
            self.progress,
            self.error_message,
            json.dumps(self.options, ensure_ascii=False),
            self.max_retries,
            self.attempts,
            self.delay_seconds,
            self.remote_id,
            self.publish_url,
            self.file_action,
            self.log_path,
            self.created_at,
            self.updated_at,
        )

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> ReupJob:
        raw_tags = row.get("tags_json") or row.get("tags") or "[]"
        raw_options = row.get("options_json") or row.get("options") or "{}"
        try:
            tags = json.loads(raw_tags) if isinstance(raw_tags, str) else list(raw_tags)
        except Exception:
            tags = normalize_tags(str(raw_tags))
        try:
            options = json.loads(raw_options) if isinstance(raw_options, str) else dict(raw_options)
        except Exception:
            options = {}
        return cls(
            id=str(row.get("id") or row.get("job_id") or f"reup_{uuid.uuid4().hex[:12]}"),
            platform=str(row.get("platform") or ""),
            account_id=str(row.get("account_id") or "default"),
            video_path=str(row.get("video_path") or ""),
            title=str(row.get("title") or ""),
            description=str(row.get("description") or ""),
            tags=normalize_tags(tags),
            thumbnail_path=str(row.get("thumbnail_path") or ""),
            privacy=str(row.get("privacy") or "private"),
            schedule_time=str(row.get("schedule_time") or ""),
            status=str(row.get("status") or ReupStatus.PENDING.value),
            progress=int(row.get("progress") or 0),
            error_message=str(row.get("error_message") or ""),
            options=options,
            max_retries=int(row.get("max_retries") or 3),
            attempts=int(row.get("attempts") or 0),
            delay_seconds=int(row.get("delay_seconds") or 5),
            remote_id=str(row.get("remote_id") or ""),
            publish_url=str(row.get("publish_url") or ""),
            file_action=str(row.get("file_action") or ""),
            log_path=str(row.get("log_path") or ""),
            created_at=float(row.get("created_at") or time.time()),
            updated_at=float(row.get("updated_at") or time.time()),
        ).normalized()


def normalize_platform(platform: str) -> str:
    value = (platform or "").strip().lower().replace("_", "-")
    aliases = {
        "ytb": "youtube",
        "youtube": "youtube",
        "reup-ytb": "youtube",
        "tiktok": "tiktok",
        "tik-tok": "tiktok",
        "fb": "facebook-reels",
        "facebook": "facebook-reels",
        "facebook-reel": "facebook-reels",
        "facebook-reels": "facebook-reels",
    }
    return aliases.get(value, value)


def normalize_tags(tags: list[str] | str) -> list[str]:
    if isinstance(tags, str):
        raw = tags.replace("\n", ",").split(",")
    else:
        raw = []
        for item in tags:
            raw.extend(str(item).replace("\n", ",").split(","))
    normalized: list[str] = []
    for item in raw:
        value = item.strip().strip("#")
        if value and value not in normalized:
            normalized.append(value)
    return normalized


def caption_with_tags(title: str, description: str, tags: list[str]) -> str:
    tag_text = " ".join(f"#{tag.strip().strip('#')}" for tag in normalize_tags(tags))
    parts = [part.strip() for part in (title, description, tag_text) if part and part.strip()]
    return "\n\n".join(parts)


def parse_schedule_time(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        normalized = raw.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def schedule_time_to_rfc3339(value: str) -> str:
    parsed = parse_schedule_time(value)
    if not parsed:
        return ""
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
