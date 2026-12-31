from __future__ import annotations

import hashlib
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.reup.models import normalize_platform, normalize_tags


@dataclass(slots=True)
class ReupCampaign:
    id: str = field(default_factory=lambda: f"campaign_{uuid.uuid4().hex[:12]}")
    name: str = "Chiến dịch Reup"
    status: str = "draft"
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class ReupVideoAsset:
    id: str
    campaign_id: str
    path: str
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    duration: float = 0.0
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    status: str = "new"
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class ReupCampaignTarget:
    id: str = field(default_factory=lambda: f"target_{uuid.uuid4().hex[:12]}")
    campaign_id: str = ""
    video_id: str = ""
    platform: str = ""
    account_id: str = ""
    status: str = "draft"
    schedule_time: str = ""
    job_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def normalized(self) -> ReupCampaignTarget:
        self.platform = normalize_platform(self.platform)
        self.account_id = str(self.account_id or "").strip()
        return self


@dataclass(slots=True)
class MetadataTemplate:
    id: str = field(default_factory=lambda: f"template_{uuid.uuid4().hex[:12]}")
    name: str = "Mẫu metadata"
    platform: str = "all"
    title_template: str = "{title}"
    description_template: str = ""
    hashtag_template: str = ""
    tag_template: str = ""
    thumbnail_rule: str = ""
    category: str = ""
    privacy: str = "private"
    schedule_rule: str = ""
    is_default: bool = False
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> MetadataTemplate:
        return cls(
            id=str(row.get("id") or f"template_{uuid.uuid4().hex[:12]}"),
            name=str(row.get("name") or "Mẫu metadata"),
            platform=str(row.get("platform") or "all"),
            title_template=str(row.get("title_template") or "{title}"),
            description_template=str(row.get("description_template") or ""),
            hashtag_template=str(row.get("hashtag_template") or ""),
            tag_template=str(row.get("tag_template") or ""),
            thumbnail_rule=str(row.get("thumbnail_rule") or ""),
            category=str(row.get("category") or ""),
            privacy=str(row.get("privacy") or "private"),
            schedule_rule=str(row.get("schedule_rule") or ""),
            is_default=bool(row.get("is_default")),
            created_at=float(row.get("created_at") or time.time()),
            updated_at=float(row.get("updated_at") or time.time()),
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "platform": normalize_platform(self.platform) if self.platform != "all" else "all",
            "title_template": self.title_template,
            "description_template": self.description_template,
            "hashtag_template": self.hashtag_template,
            "tag_template": self.tag_template,
            "thumbnail_rule": self.thumbnail_rule,
            "category": self.category,
            "privacy": self.privacy,
            "schedule_rule": self.schedule_rule,
            "is_default": int(self.is_default),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def video_asset_id(path: str) -> str:
    source = Path(path)
    try:
        stat = source.stat()
        raw = f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
    except OSError:
        raw = str(source)
    return "video_" + hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def video_content_hash(path: str, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha1()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def video_identity_hash(path: str, *, duration: float = 0.0, chunk_size: int = 1024 * 1024) -> str:
    source = Path(path)
    stat = source.stat()
    digest = hashlib.md5()  # noqa: S324 - fingerprint only, not for security.
    with source.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return f"md5:{digest.hexdigest()}:{int(stat.st_size)}:{float(duration or 0):.3f}"


def apply_metadata_template(
    template: MetadataTemplate,
    *,
    video: dict[str, Any],
    platform: str,
    channel: str,
    index: int,
) -> dict[str, Any]:
    path = Path(str(video.get("path") or video.get("video_path") or ""))
    now = datetime.now()
    title = str(video.get("title") or path.stem or "Video")
    variables = {
        "filename": path.stem,
        "title": title,
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M"),
        "platform": platform,
        "channel": channel,
        "account": channel,
        "index": str(index),
        "random_number": str(random.randint(100, 999)),
        "random_keyword": random.choice(["review", "recap", "shorts", "viral", "video"]),
        "video_duration": _format_duration(float(video.get("duration") or 0)),
        "duration": _format_duration(float(video.get("duration") or 0)),
        "resolution": str(video.get("resolution") or video.get("metadata", {}).get("resolution") or ""),
    }
    rendered = {
        "title": _render_template(template.title_template, variables).strip() or title,
        "description": _render_template(template.description_template, variables).strip(),
        "tags": normalize_tags(_render_template(template.tag_template or template.hashtag_template, variables)),
        "privacy": template.privacy or "private",
        "category": template.category,
        "thumbnail_rule": template.thumbnail_rule,
        "schedule_rule": template.schedule_rule,
    }
    if not rendered["description"]:
        rendered["description"] = str(video.get("description") or "")
    if not rendered["tags"]:
        rendered["tags"] = normalize_tags(video.get("tags") or [])
    return rendered


_TEMPLATE_VAR_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _render_template(template: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        return variables.get(match.group(1), match.group(0))

    return _TEMPLATE_VAR_RE.sub(replace, template or "")


def _format_duration(value: float) -> str:
    seconds = max(0, int(value))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"
