from __future__ import annotations

import math
import random
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Callable, Iterable

from app.core.media_scan import is_uploadable_media_path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
DEFAULT_TITLE_LIMIT = 100
DEFAULT_DESCRIPTION_LIMIT = 5000
DEFAULT_TAGS_LIMIT = 500
YOUTUBE_PRIVACY_VALUES = ("public", "unlisted", "private")


class ChannelStatus(StrEnum):
    READY = "Ready"
    NEED_LOGIN = "Need login"
    UPLOADING = "Uploading"
    COOLING_DOWN = "Cooling down"
    LIMITED = "Limited"
    ERROR = "Error"
    DISABLED = "Disabled"


class VideoStatus(StrEnum):
    IMPORTED = "Imported"
    PENDING = "Pending"
    ASSIGNED = "Assigned"
    SCHEDULED = "Scheduled"
    WAITING = "Waiting"
    UPLOADING = "Uploading"
    PROCESSING = "Processing"
    POSTED = "Posted"
    FAILED = "Failed"
    SKIPPED = "Skipped"
    CANCELLED = "Cancelled"


class JobStatus(StrEnum):
    DRAFT = "Draft"
    SCHEDULED = "Scheduled"
    WAITING = "Waiting"
    UPLOADING = "Uploading"
    PROCESSING = "Processing"
    POSTED = "Posted"
    FAILED = "Failed"
    RETRY = "Retry"
    SKIPPED = "Skipped"
    CANCELLED = "Cancelled"
    LOCKED = "Locked"


@dataclass(slots=True)
class VideoItem:
    video_id: str
    file_path: str
    file_name: str = ""
    thumbnail_path: str = ""
    duration: float = 0.0
    size_mb: float = 0.0
    width: int = 0
    height: int = 0
    source_folder: str = ""
    assigned_channel_id: str = ""
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    category_id: str = "22"
    privacy: str = "private"
    made_for_kids: bool = False
    schedule_time: datetime | None = None
    status: VideoStatus = VideoStatus.IMPORTED
    progress: int = 0
    last_error: str = ""
    log: list[str] = field(default_factory=list)

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        *,
        video_id: str | None = None,
        title: str = "",
        description: str = "",
        tags: Iterable[str] | None = None,
        category_id: str = "22",
        privacy: str = "private",
        made_for_kids: bool = False,
        thumbnail_path: str = "",
    ) -> VideoItem:
        file_path = Path(path)
        size_mb = 0.0
        if file_path.exists() and file_path.is_file():
            size_mb = file_path.stat().st_size / (1024 * 1024)
        return cls(
            video_id=video_id or f"yt_{uuid.uuid4().hex[:12]}",
            file_path=str(file_path),
            file_name=file_path.name,
            source_folder=str(file_path.parent),
            thumbnail_path=thumbnail_path,
            size_mb=size_mb,
            title=title or file_path.stem,
            description=description,
            tags=normalize_tags(list(tags or [])),
            category_id=category_id,
            privacy=normalize_privacy(privacy),
            made_for_kids=made_for_kids,
        )


@dataclass(slots=True)
class YouTubeChannelConfig:
    channel_id: str
    title: str = ""
    custom_url: str = ""
    avatar_url: str = ""
    status: ChannelStatus = ChannelStatus.READY
    daily_post_limit: int = 0
    min_gap_minutes: int = 0
    posted_today: int = 0
    can_custom_thumbnail: bool = True
    last_post_at: datetime | None = None
    note: str = ""
    group: str = ""
    oauth_tokens_path: str = ""

    @property
    def is_ready(self) -> bool:
        return self.status is ChannelStatus.READY

    @property
    def remaining_today(self) -> int | None:
        if self.daily_post_limit <= 0:
            return None
        return max(0, self.daily_post_limit - max(0, self.posted_today))


@dataclass(slots=True)
class UploadJob:
    job_id: str = field(default_factory=lambda: f"job_{uuid.uuid4().hex[:12]}")
    video_id: str = ""
    channel_id: str = ""
    schedule_time: datetime | None = None
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    category_id: str = "22"
    privacy: str = "private"
    made_for_kids: bool = False
    status: JobStatus = JobStatus.DRAFT
    progress: int = 0
    attempt: int = 0
    max_retry: int = 3
    last_error: str = ""
    posted_at: datetime | None = None
    post_url: str = ""


@dataclass(slots=True, frozen=True)
class ScheduleRule:
    mode: str
    start: datetime | None = None
    end: datetime | None = None
    gap_minutes: int = 0
    min_gap_minutes: int = 0
    seed: int | None = None

    @classmethod
    def now(cls) -> ScheduleRule:
        return cls("now")

    @classmethod
    def fixed_gap(cls, start: datetime, *, gap_minutes: int) -> ScheduleRule:
        return cls("fixed_gap", start=start, gap_minutes=max(0, int(gap_minutes)))

    @classmethod
    def random_range(
        cls,
        start: datetime,
        end: datetime,
        *,
        min_gap_minutes: int,
        seed: int | None = None,
    ) -> ScheduleRule:
        return cls("random_range", start=start, end=end, min_gap_minutes=max(1, int(min_gap_minutes)), seed=seed)


@dataclass(slots=True, frozen=True)
class PreflightIssue:
    level: str
    code: str
    message: str
    job_id: str = ""
    video_id: str = ""
    channel_id: str = ""


@dataclass(slots=True)
class PreflightResult:
    plan_lines: list[str] = field(default_factory=list)
    issues: list[PreflightIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(issue.level == "error" for issue in self.issues)

    @property
    def summary(self) -> str:
        lines = list(self.plan_lines)
        lines.extend(f"{issue.level.upper()} {issue.code}: {issue.message}" for issue in self.issues)
        return "\n".join(lines)


@dataclass(slots=True, frozen=True)
class VerifyBeforeUploadResult:
    ok: bool
    message: str
    log_text: str

class YouTubeUploadPlan:
    def __init__(
        self,
        videos: Iterable[VideoItem] | None = None,
        channels: Iterable[YouTubeChannelConfig] | None = None,
        *,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.videos = list(videos or [])
        self.channels = list(channels or [])
        self.jobs: list[UploadJob] = []
        self._now_provider = now_provider or datetime.now

    def now(self) -> datetime:
        return self._now_provider()

    def add_videos_from_paths(self, paths: Iterable[str | Path]) -> list[VideoItem]:
        added: list[VideoItem] = []
        for path in paths:
            item = VideoItem.from_path(path)
            self.videos.append(item)
            added.append(item)
        return added

    def scan_folder(self, folder: str | Path, *, recursive: bool = False) -> list[VideoItem]:
        root = Path(folder)
        iterator = root.rglob("*") if recursive else root.glob("*")
        paths = sorted(path for path in iterator if is_uploadable_media_path(path, VIDEO_EXTENSIONS))
        return self.add_videos_from_paths(paths)

    def assign_channel(self, video_ids: Iterable[str], channel_id: str) -> int:
        channel = self._channel(channel_id)
        if not channel.is_ready:
            raise ValueError(f"Channel {channel.channel_id} is not Ready: {channel.status.value}")
        changed = 0
        for video in self._selected_videos(video_ids):
            video.assigned_channel_id = channel.channel_id
            video.status = VideoStatus.ASSIGNED if not video.schedule_time else VideoStatus.SCHEDULED
            video.last_error = ""
            changed += 1
        return changed

    def assign_channels(
        self,
        video_ids: Iterable[str],
        channel_ids: Iterable[str],
        *,
        mode: str,
        seed: int | None = None,
    ) -> int:
        videos = self._selected_videos(video_ids)
        channels = self._ready_channels(channel_ids)
        if not videos or not channels:
            return 0
        mode = str(mode or "round_robin").strip().lower()
        if mode == "block":
            return self._assign_block(videos, channels)
        if mode == "round_robin":
            return self._assign_round_robin(videos, channels)
        if mode == "random":
            return self._assign_random(videos, channels, seed=seed)
        if mode == "filename":
            return self._assign_filename(videos, channels)
        raise ValueError(f"Unsupported assignment mode: {mode}")

    def apply_schedule(self, video_ids: Iterable[str], rule: ScheduleRule) -> int:
        videos = self._selected_videos(video_ids)
        if not videos:
            return 0
        if rule.mode == "now":
            schedule_times: list[datetime | None] = [None for _ in videos]
        elif rule.mode == "fixed_gap":
            if rule.start is None:
                raise ValueError("fixed_gap schedule requires start")
            schedule_times = [rule.start + timedelta(minutes=rule.gap_minutes * index) for index, _ in enumerate(videos)]
        elif rule.mode == "random_range":
            schedule_times = list(self._random_schedule(videos, rule))
        else:
            raise ValueError(f"Unsupported schedule mode: {rule.mode}")
        for video, schedule_time in zip(videos, schedule_times, strict=True):
            video.schedule_time = schedule_time
            if schedule_time is not None:
                video.privacy = "private"
            video.status = VideoStatus.SCHEDULED if video.assigned_channel_id and schedule_time else (
                VideoStatus.ASSIGNED if video.assigned_channel_id else VideoStatus.PENDING
            )
            video.last_error = ""
        return len(videos)

    def build_queue(self, video_ids: Iterable[str] | None = None) -> list[UploadJob]:
        selected = self._selected_videos(video_ids or [video.video_id for video in self.videos])
        jobs: list[UploadJob] = []
        for video in selected:
            error = self._build_error(video)
            if error:
                video.last_error = error
                video.status = VideoStatus.FAILED
                continue
            privacy = "private" if video.schedule_time else video.privacy
            job = UploadJob(
                video_id=video.video_id,
                channel_id=video.assigned_channel_id,
                schedule_time=video.schedule_time,
                title=video.title,
                description=video.description,
                tags=list(video.tags),
                category_id=video.category_id,
                privacy=privacy,
                made_for_kids=video.made_for_kids,
                status=JobStatus.SCHEDULED if video.schedule_time else JobStatus.DRAFT,
            )
            jobs.append(job)
            video.last_error = ""
            video.status = VideoStatus.SCHEDULED if video.schedule_time else VideoStatus.PENDING
        self.jobs = jobs
        return jobs

    def dry_run(self, jobs: Iterable[UploadJob] | None = None) -> PreflightResult:
        target_jobs = list(jobs if jobs is not None else self.jobs)
        return YouTubePreflight(now_provider=self.now).validate(self.videos, self.channels, target_jobs)

    def _build_error(self, video: VideoItem) -> str:
        if not video.file_path:
            return "Video file path is missing."
        if not Path(video.file_path).is_file():
            return f"Video file does not exist: {video.file_path}"
        if not video.assigned_channel_id:
            return "Assigned channel is missing."
        channel = self.channel_by_id.get(video.assigned_channel_id)
        if channel is None:
            return f"Assigned channel does not exist: {video.assigned_channel_id}"
        if not channel.is_ready:
            return f"Assigned channel is not Ready: {channel.status.value}"
        if not video.title.strip():
            return "Title is required."
        if len(video.title) > DEFAULT_TITLE_LIMIT:
            return "Title is too long (max 100 characters)."
        if len(video.description) > DEFAULT_DESCRIPTION_LIMIT:
            return "Description is too long (max 5000 characters)."
        return ""

    @property
    def video_by_id(self) -> dict[str, VideoItem]:
        return {video.video_id: video for video in self.videos}

    @property
    def channel_by_id(self) -> dict[str, YouTubeChannelConfig]:
        return {channel.channel_id: channel for channel in self.channels}

    def _channel(self, channel_id: str) -> YouTubeChannelConfig:
        channel = self.channel_by_id.get(str(channel_id or ""))
        if channel is None:
            raise ValueError(f"Unknown channel: {channel_id}")
        return channel

    def _selected_videos(self, video_ids: Iterable[str]) -> list[VideoItem]:
        wanted = {str(video_id) for video_id in video_ids}
        return [video for video in self.videos if video.video_id in wanted]

    def _ready_channels(self, channel_ids: Iterable[str]) -> list[YouTubeChannelConfig]:
        channels: list[YouTubeChannelConfig] = []
        for channel_id in channel_ids:
            channel = self.channel_by_id.get(str(channel_id))
            if channel and channel.is_ready and channel.remaining_today != 0:
                channels.append(channel)
        return channels

    def _assign_block(self, videos: list[VideoItem], channels: list[YouTubeChannelConfig]) -> int:
        changed = 0
        usage = {channel.channel_id: 0 for channel in channels}
        block_size = math.ceil(len(videos) / len(channels))
        for index, video in enumerate(videos):
            channel = channels[min(index // block_size, len(channels) - 1)]
            if self._has_capacity(channel, usage[channel.channel_id]):
                self._assign_video(video, channel)
                usage[channel.channel_id] += 1
                changed += 1
            else:
                video.last_error = "No Ready channel capacity remains."
        return changed

    def _assign_round_robin(self, videos: list[VideoItem], channels: list[YouTubeChannelConfig]) -> int:
        changed = 0
        usage = {channel.channel_id: 0 for channel in channels}
        channel_index = 0
        for video in videos:
            assigned = False
            for _ in channels:
                channel = channels[channel_index % len(channels)]
                channel_index += 1
                if self._has_capacity(channel, usage[channel.channel_id]):
                    self._assign_video(video, channel)
                    usage[channel.channel_id] += 1
                    changed += 1
                    assigned = True
                    break
            if not assigned:
                video.last_error = "No Ready channel capacity remains."
        return changed

    def _assign_random(self, videos: list[VideoItem], channels: list[YouTubeChannelConfig], *, seed: int | None) -> int:
        rng = random.Random(seed)
        usage = {channel.channel_id: 0 for channel in channels}
        changed = 0
        for video in videos:
            candidates = [channel for channel in channels if self._has_capacity(channel, usage[channel.channel_id])]
            if not candidates:
                video.last_error = "No Ready channel capacity remains."
                continue
            channel = rng.choice(candidates)
            self._assign_video(video, channel)
            usage[channel.channel_id] += 1
            changed += 1
        return changed

    def _assign_filename(self, videos: list[VideoItem], channels: list[YouTubeChannelConfig]) -> int:
        changed = 0
        for video in videos:
            file_key = _compact(video.file_name)
            matched = None
            for channel in channels:
                keys = {_compact(channel.channel_id), _compact(channel.title), _compact(channel.custom_url)}
                if any(key and key in file_key for key in keys):
                    matched = channel
                    break
            if matched:
                self._assign_video(video, matched)
                changed += 1
            else:
                video.last_error = "No channel id or title matched file name."
        return changed

    @staticmethod
    def _assign_video(video: VideoItem, channel: YouTubeChannelConfig) -> None:
        video.assigned_channel_id = channel.channel_id
        video.status = VideoStatus.ASSIGNED if not video.schedule_time else VideoStatus.SCHEDULED
        video.last_error = ""

    @staticmethod
    def _has_capacity(channel: YouTubeChannelConfig, planned_count: int) -> bool:
        remaining = channel.remaining_today
        return remaining is None or planned_count < remaining

    def _random_schedule(self, videos: list[VideoItem], rule: ScheduleRule) -> list[datetime]:
        if rule.start is None or rule.end is None:
            raise ValueError("random_range schedule requires start and end")
        if rule.start >= rule.end:
            raise ValueError("Schedule start must be before end")
        step = timedelta(minutes=max(1, rule.min_gap_minutes))
        slots: list[datetime] = []
        current = rule.start
        while current <= rule.end:
            slots.append(current)
            current += step
        if len(slots) < len(videos):
            raise ValueError("Not enough schedule slots in selected range")
        rng = random.Random(rule.seed)
        selected = sorted(rng.sample(slots, len(videos)))
        return selected


def normalize_tags(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in values:
        for part in str(raw).replace("\n", ",").split(","):
            value = part.strip().strip("#")
            if value and value not in result:
                result.append(value)
    return result


def normalize_privacy(value: str) -> str:
    text = str(value or "").strip().lower()
    if text in YOUTUBE_PRIVACY_VALUES:
        return text
    if text in {"friends", "unlist"}:
        return "unlisted"
    return "private"


class YouTubePreflight:
    def __init__(
        self,
        *,
        now_provider: Callable[[], datetime] | None = None,
        title_limit: int = DEFAULT_TITLE_LIMIT,
    ) -> None:
        self._now_provider = now_provider or datetime.now
        self.title_limit = title_limit

    def now(self) -> datetime:
        return self._now_provider()

    def validate(
        self,
        videos: Iterable[VideoItem],
        channels: Iterable[YouTubeChannelConfig],
        jobs: Iterable[UploadJob],
    ) -> PreflightResult:
        video_by_id = {video.video_id: video for video in videos}
        channel_by_id = {channel.channel_id: channel for channel in channels}
        result = PreflightResult()
        jobs_list = list(jobs)
        planned_by_channel: dict[str, list[UploadJob]] = {}
        for job in jobs_list:
            video = video_by_id.get(job.video_id)
            channel = channel_by_id.get(job.channel_id)
            result.plan_lines.append(self._plan_line(job, video, channel))
            if video is None:
                result.issues.append(_issue("missing_video", f"Missing video_id {job.video_id}", job))
            if channel is None:
                result.issues.append(_issue("missing_channel", f"Missing channel_id {job.channel_id}", job, video))
            else:
                if not channel.is_ready:
                    result.issues.append(
                        _issue("channel_not_ready", f"Channel {channel.channel_id} is {channel.status.value}", job, video, channel)
                    )
                remaining = channel.remaining_today
                if remaining is not None and remaining <= 0:
                    result.issues.append(_issue("daily_limit", f"Channel {channel.channel_id} reached daily limit", job, video, channel))
                planned_by_channel.setdefault(channel.channel_id, []).append(job)
            if not job.title.strip():
                result.issues.append(_issue("missing_title", f"Job {job.job_id} has no title", job, video))
            elif len(job.title) > self.title_limit:
                result.issues.append(_issue("title_too_long", f"Job {job.job_id} title exceeds {self.title_limit} chars", job, video))
            if job.schedule_time and job.schedule_time < self.now():
                result.issues.append(_issue("past_schedule", f"Schedule is in the past for job {job.job_id}", job, video, channel))
            if job.schedule_time and job.privacy != "private":
                result.issues.append(
                    PreflightIssue(
                        level="warning",
                        code="schedule_privacy",
                        message=f"Job {job.job_id} scheduled but privacy is {job.privacy}; YouTube forces private until publishAt.",
                        job_id=job.job_id,
                    )
                )
        self._check_channel_spacing(result, planned_by_channel, channel_by_id)
        return result

    def _plan_line(self, job: UploadJob, video: VideoItem | None, channel: YouTubeChannelConfig | None) -> str:
        video_name = video.file_name if video else f"missing:{job.video_id}"
        channel_name = channel.title if channel else f"missing:{job.channel_id}"
        schedule = job.schedule_time.isoformat(sep=" ", timespec="minutes") if job.schedule_time else "now"
        return f"{job.job_id}: {video_name} -> {channel_name} at {schedule}"

    def _check_channel_spacing(
        self,
        result: PreflightResult,
        planned_by_channel: dict[str, list[UploadJob]],
        channel_by_id: dict[str, YouTubeChannelConfig],
    ) -> None:
        for channel_id, jobs in planned_by_channel.items():
            channel = channel_by_id[channel_id]
            scheduled = sorted((job for job in jobs if job.schedule_time), key=lambda item: item.schedule_time or self.now())
            remaining = channel.remaining_today
            if remaining is not None and len(jobs) > remaining:
                result.issues.append(
                    PreflightIssue(
                        level="error",
                        code="daily_limit",
                        message=f"Channel {channel_id} has {len(jobs)} planned jobs but only {remaining} slots left",
                        channel_id=channel_id,
                    )
                )
            if channel.min_gap_minutes <= 0:
                continue
            min_gap = timedelta(minutes=channel.min_gap_minutes)
            for previous, current in zip(scheduled, scheduled[1:], strict=False):
                if previous.schedule_time and current.schedule_time and current.schedule_time - previous.schedule_time < min_gap:
                    result.issues.append(
                        PreflightIssue(
                            level="error",
                            code="schedule_gap",
                            message=f"Jobs {previous.job_id} and {current.job_id} are too close for channel {channel_id}",
                            job_id=current.job_id,
                            channel_id=channel_id,
                        )
                    )


def verify_before_upload(job: UploadJob, video: VideoItem, channel: YouTubeChannelConfig) -> VerifyBeforeUploadResult:
    lines = [
        "[VERIFY BEFORE UPLOAD]",
        f"job_id: {job.job_id}",
        f"video_id: {job.video_id}",
        f"file: {video.file_path}",
        f"video.assigned_channel_id: {video.assigned_channel_id}",
        f"channel_id: {job.channel_id}",
        f"title: {channel.title}",
        f"schedule: {job.schedule_time.isoformat(sep=' ', timespec='minutes') if job.schedule_time else 'now'}",
    ]
    message = "OK"
    ok = True
    if job.video_id != video.video_id:
        ok = False
        message = f"job.video_id does not match video.video_id: {job.video_id} != {video.video_id}"
    elif job.channel_id != video.assigned_channel_id:
        ok = False
        message = f"job.channel_id does not match video.assigned_channel_id: {job.channel_id} != {video.assigned_channel_id}"
    elif job.channel_id != channel.channel_id:
        ok = False
        message = f"job.channel_id does not match channel.channel_id: {job.channel_id} != {channel.channel_id}"
    elif not channel.is_ready:
        ok = False
        message = f"channel.status is not Ready: {channel.status.value}"
    elif not Path(video.file_path).is_file():
        ok = False
        message = f"video file does not exist: {video.file_path}"
    elif not job.title.strip():
        ok = False
        message = "video title is required"
    elif job.status in {JobStatus.POSTED, JobStatus.CANCELLED, JobStatus.LOCKED}:
        ok = False
        message = f"job status is not runnable: {job.status.value}"
    lines.append(f"result: {message}")
    return VerifyBeforeUploadResult(ok=ok, message=message, log_text="\n".join(lines))


def _issue(
    code: str,
    message: str,
    job: UploadJob,
    video: VideoItem | None = None,
    channel: YouTubeChannelConfig | None = None,
) -> PreflightIssue:
    return PreflightIssue(
        level="error",
        code=code,
        message=message,
        job_id=job.job_id,
        video_id=video.video_id if video else job.video_id,
        channel_id=channel.channel_id if channel else job.channel_id,
    )


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())
