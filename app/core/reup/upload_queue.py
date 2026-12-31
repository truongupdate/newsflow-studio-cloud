from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config.paths import STORAGE_DIR

DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"
VALID_UPLOAD_PLATFORMS = {"youtube", "tiktok", "facebook"}
PLATFORM_ALIASES = {
    "ytb": "youtube",
    "youtube": "youtube",
    "tiktok": "tiktok",
    "tik-tok": "tiktok",
    "facebook": "facebook",
    "fb": "facebook",
    "facebook-reel": "facebook",
    "facebook-reels": "facebook",
}
VALID_UPLOAD_PRIVACY = {"public", "private", "unlisted"}
VALID_UPLOAD_STATUSES = {"pending", "scheduled", "uploading", "published", "failed", "skipped"}
RUNNING_UPLOAD_STATUSES = {"uploading"}


@dataclass(slots=True)
class JobUpload:
    video_path: str
    platform: str
    account_id: str
    title: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    thumbnail_path: str = ""
    schedule_time: datetime | None = None
    timezone: str = DEFAULT_TIMEZONE
    privacy: str = "private"
    status: str = "pending"
    progress: int = 0
    error: str | None = None
    remote_url: str | None = None
    job_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(default_factory=lambda: _now(DEFAULT_TIMEZONE))
    updated_at: datetime = field(default_factory=lambda: _now(DEFAULT_TIMEZONE))

    def __post_init__(self) -> None:
        self.normalize()

    def normalize(self) -> JobUpload:
        self.job_id = str(self.job_id or uuid.uuid4()).strip()
        self.video_path = str(Path(str(self.video_path)).expanduser()) if self.video_path else ""
        self.thumbnail_path = str(Path(str(self.thumbnail_path)).expanduser()) if self.thumbnail_path else ""
        self.platform = _normalize_platform(self.platform)
        if self.platform not in VALID_UPLOAD_PLATFORMS:
            raise ValueError(f"Platform khong hop le: {self.platform}")
        self.account_id = str(self.account_id or "").strip()
        self.title = str(self.title or "").strip()
        self.description = str(self.description or "").strip()
        self.tags = _normalize_tags(self.tags)
        self.timezone = _normalize_timezone(self.timezone)
        self.schedule_time = _normalize_datetime(self.schedule_time, self.timezone) if self.schedule_time else None
        self.privacy = str(self.privacy or "private").strip().lower()
        if self.privacy not in VALID_UPLOAD_PRIVACY:
            raise ValueError(f"Privacy khong hop le: {self.privacy}")
        self.status = str(self.status or "pending").strip().lower()
        if self.status not in VALID_UPLOAD_STATUSES:
            raise ValueError(f"Status khong hop le: {self.status}")
        self.progress = max(0, min(100, int(self.progress or 0)))
        self.error = str(self.error).strip() if self.error else None
        self.remote_url = str(self.remote_url).strip() if self.remote_url else None
        self.created_at = _normalize_datetime(self.created_at, self.timezone)
        self.updated_at = _normalize_datetime(self.updated_at, self.timezone)
        return self

    def touch(self) -> None:
        self.updated_at = _now(self.timezone)

    def to_dict(self) -> dict[str, Any]:
        self.normalize()
        return {
            "job_id": self.job_id,
            "video_path": self.video_path,
            "platform": self.platform,
            "account_id": self.account_id,
            "title": self.title,
            "description": self.description,
            "tags": list(self.tags),
            "thumbnail_path": self.thumbnail_path,
            "schedule_time": _datetime_to_json(self.schedule_time),
            "timezone": self.timezone,
            "privacy": self.privacy,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "remote_url": self.remote_url,
            "created_at": _datetime_to_json(self.created_at),
            "updated_at": _datetime_to_json(self.updated_at),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> JobUpload:
        return cls(
            job_id=str(payload.get("job_id") or uuid.uuid4()),
            video_path=str(payload.get("video_path") or ""),
            platform=str(payload.get("platform") or ""),
            account_id=str(payload.get("account_id") or ""),
            title=str(payload.get("title") or ""),
            description=str(payload.get("description") or ""),
            tags=_normalize_tags(payload.get("tags") or []),
            thumbnail_path=str(payload.get("thumbnail_path") or ""),
            schedule_time=_parse_datetime(
                payload.get("schedule_time"), str(payload.get("timezone") or DEFAULT_TIMEZONE)
            ),
            timezone=str(payload.get("timezone") or DEFAULT_TIMEZONE),
            privacy=str(payload.get("privacy") or "private"),
            status=str(payload.get("status") or "pending"),
            progress=int(payload.get("progress") or 0),
            error=str(payload.get("error")).strip() if payload.get("error") else None,
            remote_url=str(payload.get("remote_url")).strip() if payload.get("remote_url") else None,
            created_at=_parse_datetime(payload.get("created_at"), str(payload.get("timezone") or DEFAULT_TIMEZONE))
            or _now(DEFAULT_TIMEZONE),
            updated_at=_parse_datetime(payload.get("updated_at"), str(payload.get("timezone") or DEFAULT_TIMEZONE))
            or _now(DEFAULT_TIMEZONE),
        )


class JobStorage:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else STORAGE_DIR / "reup_upload_jobs.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def save_job(self, job: JobUpload) -> str:
        job.normalize()
        job.touch()
        with self._lock:
            jobs = self._read_jobs_map()
            jobs[job.job_id] = job
            self._write_jobs_map(jobs)
        return job.job_id

    def load_jobs(self, filters: dict[str, Any] | None = None) -> list[JobUpload]:
        return self.query(filters or {})

    def delete_job(self, job_id: str) -> bool:
        with self._lock:
            jobs = self._read_jobs_map()
            existed = str(job_id) in jobs
            jobs.pop(str(job_id), None)
            self._write_jobs_map(jobs)
            return existed

    def query(self, filters: dict[str, Any] | None = None) -> list[JobUpload]:
        filters = filters or {}
        with self._lock:
            jobs = list(self._read_jobs_map().values())
        jobs = [job for job in jobs if _matches_filters(job, filters)]
        jobs.sort(key=lambda item: item.created_at)
        return jobs

    def _read_jobs_map(self) -> dict[str, JobUpload]:
        if not self.path.exists():
            return {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
            raw_jobs = payload["jobs"]
        elif isinstance(payload, list):
            raw_jobs = payload
        else:
            raw_jobs = []
        jobs: dict[str, JobUpload] = {}
        for item in raw_jobs:
            if not isinstance(item, dict):
                continue
            try:
                job = JobUpload.from_dict(item)
            except ValueError:
                continue
            jobs[job.job_id] = job
        return jobs

    def _write_jobs_map(self, jobs: dict[str, JobUpload]) -> None:
        payload = {
            "version": 1,
            "saved_at": _datetime_to_json(_now(DEFAULT_TIMEZONE)),
            "jobs": [job.to_dict() for job in sorted(jobs.values(), key=lambda item: item.created_at)],
        }
        _atomic_write_json(self.path, payload)


class QueueManager:
    def __init__(
        self,
        storage: JobStorage | None = None,
        *,
        max_concurrent_jobs: int = 2,
        max_concurrent_per_channel: int = 1,
        auto_save_path: str | Path | None = None,
        auto_save_interval: int = 30,
        auto_save_enabled: bool = True,
        now_provider: Callable[[str], datetime] | None = None,
    ):
        self.storage = storage or JobStorage()
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs or 2))
        self.max_concurrent_per_channel = max(1, int(max_concurrent_per_channel or 1))
        self.auto_save_path = (
            Path(auto_save_path) if auto_save_path else STORAGE_DIR / "reup_upload_queue_snapshot.json"
        )
        self.auto_save_interval = max(1, int(auto_save_interval or 30))
        self._lock = RLock()
        self._pause_event = Event()
        self._stop_event = Event()
        self._autosave_stop_event = Event()
        self._autosave_thread: Thread | None = None
        self._now_provider = now_provider
        self._jobs: dict[str, JobUpload] = {job.job_id: job for job in self.storage.load_jobs()}
        if auto_save_enabled:
            self.start_auto_save()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def add_job(self, job: JobUpload) -> str:
        job.normalize()
        if job.schedule_time:
            now = self._now(job.timezone)
            scheduled = (
                job.schedule_time
                if job.schedule_time.tzinfo
                else job.schedule_time.replace(tzinfo=ZoneInfo(job.timezone))
            )
            if scheduled <= now:
                raise ValueError(
                    "Gio dang da qua, khong them vao queue hen gio. Hay chon Dang ngay neu muon upload ngay."
                )
            job.status = "scheduled"
        with self._lock:
            self._jobs[job.job_id] = job
            self.storage.save_job(job)
            self.auto_save()
        return job.job_id

    def remove_job(self, job_id: str) -> bool:
        with self._lock:
            existed = str(job_id) in self._jobs
            self._jobs.pop(str(job_id), None)
            deleted = self.storage.delete_job(str(job_id))
            self.auto_save()
            return existed or deleted

    def get_jobs(self, filter: dict[str, Any] | None = None) -> list[JobUpload]:  # noqa: A002 - requested API name
        with self._lock:
            jobs = list(self._jobs.values())
        jobs = [job for job in jobs if _matches_filters(job, filter or {})]
        jobs.sort(key=lambda item: item.created_at)
        return jobs

    def update_status(self, job_id: str, status: str, **kwargs: Any) -> JobUpload:
        next_status = str(status or "").strip().lower()
        if next_status not in VALID_UPLOAD_STATUSES:
            raise ValueError(f"Status khong hop le: {status}")
        with self._lock:
            job = self._require_job(job_id)
            if next_status in RUNNING_UPLOAD_STATUSES and job.status not in RUNNING_UPLOAD_STATUSES:
                self._ensure_can_start(job)
            self._apply_updates(job, kwargs)
            job.status = next_status
            job.touch()
            job.normalize()
            self._jobs[job.job_id] = job
            self.storage.save_job(job)
            self.auto_save()
            return job

    def pause_queue(self) -> None:
        self._pause_event.set()

    def resume_queue(self) -> None:
        self._stop_event.clear()
        self._pause_event.clear()

    def stop_queue(self) -> None:
        self._stop_event.set()

    def restore_queue(self) -> list[JobUpload]:
        with self._lock:
            restored = {job.job_id: job for job in self.storage.load_jobs()}
            for job in self._read_auto_save_jobs():
                restored[job.job_id] = job
                self.storage.save_job(job)
            self._jobs = restored
            return sorted(self._jobs.values(), key=lambda item: item.created_at)

    def auto_save(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "saved_at": _datetime_to_json(_now(DEFAULT_TIMEZONE)),
                "queue": {
                    "paused": self.is_paused,
                    "stopped": self.is_stopped,
                    "max_concurrent_jobs": self.max_concurrent_jobs,
                    "max_concurrent_per_channel": self.max_concurrent_per_channel,
                },
                "jobs": [job.to_dict() for job in sorted(self._jobs.values(), key=lambda item: item.created_at)],
            }
        _atomic_write_json(self.auto_save_path, payload)

    def start_auto_save(self) -> None:
        if self._autosave_thread and self._autosave_thread.is_alive():
            return
        self._autosave_stop_event.clear()
        self._autosave_thread = Thread(target=self._auto_save_loop, name="ReupUploadQueueAutoSave", daemon=True)
        self._autosave_thread.start()

    def stop_auto_save(self) -> None:
        self._autosave_stop_event.set()
        if self._autosave_thread and self._autosave_thread.is_alive():
            self._autosave_thread.join(timeout=2)

    def close(self) -> None:
        self.stop_auto_save()
        self.auto_save()

    def claim_next_jobs(self, limit: int | None = None) -> list[JobUpload]:
        if self.is_paused or self.is_stopped:
            return []
        claimed: list[JobUpload] = []
        max_to_claim = max(1, int(limit or self.max_concurrent_jobs))
        with self._lock:
            for job in sorted(self._jobs.values(), key=lambda item: item.created_at):
                if len(claimed) >= max_to_claim:
                    break
                if job.status not in {"pending", "scheduled"}:
                    continue
                if job.status == "scheduled" and job.schedule_time:
                    scheduled = (
                        job.schedule_time
                        if job.schedule_time.tzinfo
                        else job.schedule_time.replace(tzinfo=ZoneInfo(job.timezone))
                    )
                    if scheduled > self._now(job.timezone):
                        continue
                try:
                    self._ensure_can_start(job)
                except RuntimeError:
                    continue
                job.status = "uploading"
                job.progress = max(job.progress, 1)
                job.touch()
                claimed.append(job)
                self.storage.save_job(job)
            if claimed:
                self.auto_save()
        return claimed

    def _auto_save_loop(self) -> None:
        while not self._autosave_stop_event.wait(self.auto_save_interval):
            self.auto_save()

    def _require_job(self, job_id: str) -> JobUpload:
        job = self._jobs.get(str(job_id))
        if not job:
            raise KeyError(f"Khong tim thay job upload: {job_id}")
        return job

    def _ensure_can_start(self, job: JobUpload) -> None:
        running = [item for item in self._jobs.values() if item.status in RUNNING_UPLOAD_STATUSES]
        if len(running) >= self.max_concurrent_jobs:
            raise RuntimeError(f"Vuot gioi han concurrent job: {self.max_concurrent_jobs}")
        same_channel = [item for item in running if item.account_id == job.account_id]
        if len(same_channel) >= self.max_concurrent_per_channel:
            raise RuntimeError(
                f"Vuot gioi han concurrent cho account/channel {job.account_id}: {self.max_concurrent_per_channel}"
            )

    def _apply_updates(self, job: JobUpload, values: dict[str, Any]) -> None:
        allowed = {
            "video_path",
            "platform",
            "account_id",
            "title",
            "description",
            "tags",
            "thumbnail_path",
            "schedule_time",
            "timezone",
            "privacy",
            "progress",
            "error",
            "remote_url",
        }
        for key, value in values.items():
            if key not in allowed:
                raise ValueError(f"Khong ho tro update field: {key}")
            if key == "schedule_time":
                value = _parse_datetime(value, job.timezone) if value else None
            setattr(job, key, value)

    def _read_auto_save_jobs(self) -> list[JobUpload]:
        if not self.auto_save_path.exists():
            return []
        try:
            payload = json.loads(self.auto_save_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        raw_jobs = payload.get("jobs") if isinstance(payload, dict) else []
        jobs: list[JobUpload] = []
        for item in raw_jobs or []:
            if not isinstance(item, dict):
                continue
            try:
                jobs.append(JobUpload.from_dict(item))
            except ValueError:
                continue
        return jobs

    def _now(self, timezone_name: str = DEFAULT_TIMEZONE) -> datetime:
        if self._now_provider:
            value = self._now_provider(timezone_name)
            if value.tzinfo is None:
                return value.replace(tzinfo=ZoneInfo(_normalize_timezone(timezone_name)))
            return value.astimezone(ZoneInfo(_normalize_timezone(timezone_name)))
        return _now(timezone_name)


def _normalize_platform(value: str) -> str:
    key = str(value or "").strip().lower().replace("_", "-")
    return PLATFORM_ALIASES.get(key, key)


def _normalize_tags(value: object) -> list[str]:
    if isinstance(value, str):
        raw = value.replace("\n", ",").split(",")
    elif isinstance(value, list):
        raw = []
        for item in value:
            raw.extend(str(item).replace("\n", ",").split(","))
    else:
        raw = []
    tags: list[str] = []
    for item in raw:
        tag = str(item).strip().strip("#")
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _normalize_timezone(value: str) -> str:
    candidate = str(value or DEFAULT_TIMEZONE).strip()
    try:
        ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        return DEFAULT_TIMEZONE
    return candidate


def _now(timezone_name: str) -> datetime:
    return datetime.now(ZoneInfo(_normalize_timezone(timezone_name)))


def _normalize_datetime(value: datetime, timezone_name: str) -> datetime:
    if not isinstance(value, datetime):
        parsed = _parse_datetime(value, timezone_name)
        if parsed:
            return parsed
        return _now(timezone_name)
    zone = ZoneInfo(_normalize_timezone(timezone_name))
    if value.tzinfo is None:
        return value.replace(tzinfo=zone)
    return value.astimezone(zone)


def _parse_datetime(value: object, timezone_name: str = DEFAULT_TIMEZONE) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _normalize_datetime(value, timezone_name)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _normalize_datetime(parsed, timezone_name)


def _datetime_to_json(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _matches_filters(job: JobUpload, filters: dict[str, Any]) -> bool:
    if not filters:
        return True
    if filters.get("job_id") and job.job_id != str(filters["job_id"]):
        return False
    if filters.get("status"):
        statuses = filters["status"]
        statuses = {statuses} if isinstance(statuses, str) else {str(item) for item in statuses}
        if job.status not in statuses:
            return False
    if filters.get("account_id") and job.account_id != str(filters["account_id"]):
        return False
    if filters.get("platform") and job.platform != _normalize_platform(str(filters["platform"])):
        return False
    if filters.get("privacy") and job.privacy != str(filters["privacy"]).lower():
        return False
    date_field = str(filters.get("date_field") or "created_at")
    value = getattr(job, date_field, job.created_at)
    if isinstance(value, datetime):
        date_from = _parse_datetime(filters.get("date_from"), job.timezone) if filters.get("date_from") else None
        date_to = _parse_datetime(filters.get("date_to"), job.timezone) if filters.get("date_to") else None
        if date_from and value < date_from:
            return False
        if date_to and value > date_to:
            return False
    return True


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        Path(temp_name).replace(path)
    except Exception:
        try:
            Path(temp_name).unlink(missing_ok=True)
        finally:
            raise
