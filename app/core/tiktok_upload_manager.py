from __future__ import annotations

import copy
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
DEFAULT_CAPTION_LIMIT = 2200


class AccountStatus(StrEnum):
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


class PostKind(StrEnum):
    """Kind of TikTok publish surface a queue item targets."""

    POST = "Post"
    VIDEO = "Video"
    REEL = "Reel"


def _coerce_post_kind(value) -> PostKind | None:
    """Best-effort conversion of a value to ``PostKind`` (returns None if invalid)."""
    if value is None:
        return None
    if isinstance(value, PostKind):
        return value
    text = str(getattr(value, "value", value)).strip()
    if not text:
        return None
    for kind in PostKind:
        if kind.value.lower() == text.lower() or kind.name.lower() == text.lower():
            return kind
    return None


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
    assigned_account_id: str = ""
    caption: str = ""
    hashtags: list[str] = field(default_factory=list)
    privacy: str = "public"
    schedule_time: datetime | None = None
    status: VideoStatus = VideoStatus.IMPORTED
    progress: int = 0
    last_error: str = ""
    log: list[str] = field(default_factory=list)
    # Optional fields used by the TikTok manager UI (post-queue layer):
    kind: PostKind = PostKind.VIDEO
    title: str = ""
    message: str = ""
    link: str = ""
    metadata: dict = field(default_factory=dict)

    # ``item_id`` is the alias the UI/post-queue code uses everywhere; map it
    # onto ``video_id`` so both call styles work without diverging the model.
    @property
    def item_id(self) -> str:
        return self.video_id

    @item_id.setter
    def item_id(self, value: str) -> None:
        self.video_id = value

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        *,
        video_id: str | None = None,
        caption: str = "",
        hashtags: Iterable[str] | None = None,
        privacy: str = "public",
        thumbnail_path: str = "",
    ) -> VideoItem:
        file_path = Path(path)
        size_mb = 0.0
        if file_path.exists() and file_path.is_file():
            size_mb = file_path.stat().st_size / (1024 * 1024)
        return cls(
            video_id=video_id or f"vid_{uuid.uuid4().hex[:12]}",
            file_path=str(file_path),
            file_name=file_path.name,
            source_folder=str(file_path.parent),
            thumbnail_path=thumbnail_path,
            size_mb=size_mb,
            caption=caption,
            hashtags=normalize_hashtags(list(hashtags or [])),
            privacy=privacy,
        )


@dataclass(slots=True)
class TikTokAccountConfig:
    account_id: str
    username: str = ""
    profile_path: str = ""
    cookie_path: str = ""
    proxy: str = ""
    status: AccountStatus = AccountStatus.READY
    daily_post_limit: int = 0
    min_gap_minutes: int = 0
    posted_today: int = 0
    last_post_at: datetime | None = None
    note: str = ""
    # Fields the unified TikTok Manager UI expects on every account row.
    page_name: str = ""
    page_id: str = ""
    access_token: str = ""

    @property
    def is_ready(self) -> bool:
        return self.status is AccountStatus.READY

    @property
    def remaining_today(self) -> int | None:
        if self.daily_post_limit <= 0:
            return None
        return max(0, self.daily_post_limit - max(0, self.posted_today))


@dataclass(slots=True)
class UploadJob:
    job_id: str = field(default_factory=lambda: f"job_{uuid.uuid4().hex[:12]}")
    video_id: str = ""
    account_id: str = ""
    schedule_time: datetime | None = None
    caption: str = ""
    hashtags: list[str] = field(default_factory=list)
    privacy: str = "public"
    allow_comments: bool = True
    allow_duet: bool = False
    allow_stitch: bool = False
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
    account_id: str = ""


@dataclass(slots=True)
class PreflightResult:
    issues: list[PreflightIssue] = field(default_factory=list)
    plan_lines: list[str] = field(default_factory=list)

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


class TikTokUploadPlan:
    def __init__(
        self,
        videos: Iterable[VideoItem] | None = None,
        accounts: Iterable[TikTokAccountConfig] | None = None,
        *,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.videos = list(videos or [])
        self.accounts = list(accounts or [])
        self.jobs: list[UploadJob] = []
        self._now_provider = now_provider or datetime.now

    def now(self) -> datetime:
        return self._now_provider()

    @property
    def items(self) -> list[VideoItem]:
        return self.videos

    @items.setter
    def items(self, value: list[VideoItem]) -> None:
        self.videos = value

    @property
    def item_by_id(self) -> dict[str, VideoItem]:
        return {video.video_id: video for video in self.videos}

    def add_videos_from_paths(self, paths: Iterable[str | Path]) -> list[VideoItem]:
        added: list[VideoItem] = []
        for path in paths:
            item = VideoItem.from_path(path)
            self.videos.append(item)
            added.append(item)
        return added

    def add_items_from_paths(
        self, paths: Iterable[str | Path], *, kind: VideoStatus | PostKind | None = None
    ) -> list[VideoItem]:
        added = self.add_videos_from_paths(paths)
        resolved = _coerce_post_kind(kind)
        if resolved is not None:
            for item in added:
                item.kind = resolved
        return added

    def add_text_post(self, message: str = "") -> VideoItem:
        item = VideoItem(
            video_id=f"tt_{uuid.uuid4().hex[:12]}",
            file_path="",
            kind=PostKind.POST,
            message=message,
        )
        self.videos.append(item)
        return item

    def set_kind(self, item_ids: Iterable[str], kind: VideoStatus | PostKind) -> int:
        resolved = _coerce_post_kind(kind) or PostKind.VIDEO
        wanted = {str(i) for i in item_ids}
        changed = 0
        for item in self.videos:
            if item.video_id in wanted:
                item.kind = resolved
                changed += 1
        return changed

    def scan_folder(self, folder: str | Path, *, recursive: bool = False) -> list[VideoItem]:
        root = Path(folder)
        iterator = root.rglob("*") if recursive else root.glob("*")
        paths = sorted(path for path in iterator if is_uploadable_media_path(path, VIDEO_EXTENSIONS))
        return self.add_videos_from_paths(paths)

    def assign_account(self, video_ids: Iterable[str], account_id: str) -> int:
        account = self._account(account_id)
        if not account.is_ready:
            raise ValueError(f"Account {account.account_id} is not Ready: {account.status.value}")
        changed = 0
        for video in self._selected_videos(video_ids):
            video.assigned_account_id = account.account_id
            video.status = VideoStatus.ASSIGNED if not video.schedule_time else VideoStatus.SCHEDULED
            video.last_error = ""
            changed += 1
        return changed

    def assign_accounts(
        self,
        video_ids: Iterable[str],
        account_ids: Iterable[str],
        *,
        mode: str,
        seed: int | None = None,
    ) -> int:
        videos = self._selected_videos(video_ids)
        accounts = self._ready_accounts(account_ids)
        if not videos or not accounts:
            return 0
        mode = str(mode or "round_robin").strip().lower()
        if mode == "block":
            return self._assign_block(videos, accounts)
        if mode == "round_robin":
            return self._assign_round_robin(videos, accounts)
        if mode == "random":
            return self._assign_random(videos, accounts, seed=seed)
        if mode == "filename":
            return self._assign_filename(videos, accounts)
        raise ValueError(f"Unsupported assignment mode: {mode}")

    def fanout_videos_to_accounts(
        self,
        video_ids: Iterable[str],
        account_ids: Iterable[str],
    ) -> int:
        """Create one queue row per selected video/account pair.

        ``VideoItem`` stores a single assigned account. When the user ticks
        multiple TikTok accounts for one video, sibling rows must point to the
        same file. The operation is idempotent so repeated Build/Start clicks
        reuse existing siblings instead of cloning forever.
        """
        videos = [
            video
            for video in self._selected_videos(video_ids)
            if str(video.metadata.get("fanout_clone") or "") != "1"
        ]
        accounts = self._ready_accounts(account_ids)
        if not videos or not accounts:
            return 0

        by_source_account: dict[tuple[str, str], VideoItem] = {}
        for video in self.videos:
            source_id = str(video.metadata.get("fanout_source_id") or video.video_id)
            account_id = str(video.metadata.get("fanout_account_id") or video.assigned_account_id)
            if source_id and account_id:
                by_source_account[(source_id, account_id)] = video

        new_videos: list[VideoItem] = []
        touched = 0
        selected_account_ids = {account.account_id for account in accounts}
        for source in videos:
            source_id = str(source.metadata.get("fanout_source_id") or source.video_id)
            source.metadata["fanout_source_id"] = source_id
            for account in accounts:
                key = (source_id, account.account_id)
                target = by_source_account.get(key)
                if target is None:
                    current_account = str(
                        source.metadata.get("fanout_account_id")
                        or source.assigned_account_id
                        or ""
                    )
                    if not current_account or current_account not in selected_account_ids:
                        target = source
                    else:
                        target = copy.deepcopy(source)
                        target.video_id = f"vid_{uuid.uuid4().hex[:12]}"
                        target.metadata = dict(source.metadata)
                        target.metadata["fanout_clone"] = "1"
                        target.log = list(source.log)
                        new_videos.append(target)
                    by_source_account[key] = target

                target.assigned_account_id = account.account_id
                target.metadata["fanout_source_id"] = source_id
                target.metadata["fanout_account_id"] = account.account_id
                target.status = (
                    VideoStatus.SCHEDULED if target.schedule_time else VideoStatus.ASSIGNED
                )
                target.last_error = ""
                touched += 1

        if new_videos:
            self.videos.extend(new_videos)
        return touched

    def apply_schedule(self, video_ids: Iterable[str], rule: ScheduleRule) -> int:
        videos = self._selected_videos(video_ids)
        if not videos:
            return 0
        if rule.mode == "now":
            schedule_times = [self.now() for _ in videos]
        elif rule.mode == "fixed_gap":
            if rule.start is None:
                raise ValueError("fixed_gap schedule requires start")
            schedule_times = [rule.start + timedelta(minutes=rule.gap_minutes * index) for index, _ in enumerate(videos)]
        elif rule.mode == "random_range":
            schedule_times = self._random_schedule(videos, rule)
        else:
            raise ValueError(f"Unsupported schedule mode: {rule.mode}")
        for video, schedule_time in zip(videos, schedule_times, strict=True):
            video.schedule_time = schedule_time
            video.status = VideoStatus.SCHEDULED if video.assigned_account_id else VideoStatus.PENDING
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
            job = UploadJob(
                video_id=video.video_id,
                account_id=video.assigned_account_id,
                schedule_time=video.schedule_time,
                caption=video.caption,
                hashtags=list(video.hashtags),
                privacy=video.privacy,
                status=JobStatus.SCHEDULED if video.schedule_time else JobStatus.DRAFT,
            )
            jobs.append(job)
            video.last_error = ""
            video.status = VideoStatus.SCHEDULED if video.schedule_time else VideoStatus.PENDING
        self.jobs = jobs
        return jobs

    def dry_run(self, jobs: Iterable[UploadJob] | None = None) -> PreflightResult:
        target_jobs = list(jobs if jobs is not None else self.jobs)
        return TikTokPreflight(now_provider=self.now).validate(self.videos, self.accounts, target_jobs)

    def _build_error(self, video: VideoItem) -> str:
        if not video.file_path:
            return "Video file path is missing."
        if not Path(video.file_path).is_file():
            return f"Video file does not exist: {video.file_path}"
        if not video.assigned_account_id:
            return "Assigned account is missing."
        account = self.account_by_id.get(video.assigned_account_id)
        if account is None:
            return f"Assigned account does not exist: {video.assigned_account_id}"
        if not account.is_ready:
            return f"Assigned account is not Ready: {account.status.value}"
        if len(video.caption) > DEFAULT_CAPTION_LIMIT:
            return "Caption is too long."
        return ""

    @property
    def video_by_id(self) -> dict[str, VideoItem]:
        return {video.video_id: video for video in self.videos}

    @property
    def account_by_id(self) -> dict[str, TikTokAccountConfig]:
        return {account.account_id: account for account in self.accounts}

    def _account(self, account_id: str) -> TikTokAccountConfig:
        account = self.account_by_id.get(str(account_id or ""))
        if account is None:
            raise ValueError(f"Unknown account: {account_id}")
        return account

    def _selected_videos(self, video_ids: Iterable[str]) -> list[VideoItem]:
        wanted = {str(video_id) for video_id in video_ids}
        return [video for video in self.videos if video.video_id in wanted]

    def _ready_accounts(self, account_ids: Iterable[str]) -> list[TikTokAccountConfig]:
        accounts: list[TikTokAccountConfig] = []
        for account_id in account_ids:
            account = self.account_by_id.get(str(account_id))
            if account and account.is_ready and account.remaining_today != 0:
                accounts.append(account)
        return accounts

    def _assign_block(self, videos: list[VideoItem], accounts: list[TikTokAccountConfig]) -> int:
        changed = 0
        usage = {account.account_id: 0 for account in accounts}
        block_size = math.ceil(len(videos) / len(accounts))
        for index, video in enumerate(videos):
            account = accounts[min(index // block_size, len(accounts) - 1)]
            if self._has_capacity(account, usage[account.account_id]):
                self._assign_video(video, account)
                usage[account.account_id] += 1
                changed += 1
            else:
                video.last_error = "No Ready account capacity remains."
        return changed

    def _assign_round_robin(self, videos: list[VideoItem], accounts: list[TikTokAccountConfig]) -> int:
        changed = 0
        usage = {account.account_id: 0 for account in accounts}
        account_index = 0
        for video in videos:
            assigned = False
            for _ in accounts:
                account = accounts[account_index % len(accounts)]
                account_index += 1
                if self._has_capacity(account, usage[account.account_id]):
                    self._assign_video(video, account)
                    usage[account.account_id] += 1
                    changed += 1
                    assigned = True
                    break
            if not assigned:
                video.last_error = "No Ready account capacity remains."
        return changed

    def _assign_random(self, videos: list[VideoItem], accounts: list[TikTokAccountConfig], *, seed: int | None) -> int:
        rng = random.Random(seed)
        usage = {account.account_id: 0 for account in accounts}
        changed = 0
        for video in videos:
            candidates = [account for account in accounts if self._has_capacity(account, usage[account.account_id])]
            if not candidates:
                video.last_error = "No Ready account capacity remains."
                continue
            account = rng.choice(candidates)
            self._assign_video(video, account)
            usage[account.account_id] += 1
            changed += 1
        return changed

    def _assign_filename(self, videos: list[VideoItem], accounts: list[TikTokAccountConfig]) -> int:
        changed = 0
        for video in videos:
            file_key = _compact(video.file_name)
            matched = None
            for account in accounts:
                keys = {_compact(account.account_id), _compact(account.username)}
                if any(key and key in file_key for key in keys):
                    matched = account
                    break
            if matched:
                self._assign_video(video, matched)
                changed += 1
            else:
                video.last_error = "No account id or username matched file name."
        return changed

    def _assign_video_if_capacity(self, video: VideoItem, account: TikTokAccountConfig) -> bool:
        if not self._has_capacity(account, 0):
            video.last_error = "No Ready account capacity remains."
            return False
        self._assign_video(video, account)
        return True

    @staticmethod
    def _assign_video(video: VideoItem, account: TikTokAccountConfig) -> None:
        video.assigned_account_id = account.account_id
        video.status = VideoStatus.ASSIGNED if not video.schedule_time else VideoStatus.SCHEDULED
        video.last_error = ""

    @staticmethod
    def _has_capacity(account: TikTokAccountConfig, planned_count: int) -> bool:
        remaining = account.remaining_today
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


def normalize_hashtags(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in values:
        for part in str(raw).replace("\n", ",").split(","):
            value = part.strip().strip("#")
            if value and value not in result:
                result.append(value)
    return result


class TikTokPreflight:
    def __init__(self, *, now_provider: Callable[[], datetime] | None = None, caption_limit: int = DEFAULT_CAPTION_LIMIT) -> None:
        self._now_provider = now_provider or datetime.now
        self.caption_limit = caption_limit

    def now(self) -> datetime:
        return self._now_provider()

    def validate(
        self,
        videos: Iterable[VideoItem],
        accounts: Iterable[TikTokAccountConfig],
        jobs: Iterable[UploadJob],
    ) -> PreflightResult:
        video_by_id = {video.video_id: video for video in videos}
        account_by_id = {account.account_id: account for account in accounts}
        result = PreflightResult()
        jobs_list = list(jobs)
        planned_by_account: dict[str, list[UploadJob]] = {}
        for job in jobs_list:
            video = video_by_id.get(job.video_id)
            account = account_by_id.get(job.account_id)
            result.plan_lines.append(self._plan_line(job, video, account))
            if video is None:
                result.issues.append(_issue("missing_video", f"Missing video_id {job.video_id}", job))
            else:
                if not Path(video.file_path).is_file():
                    result.issues.append(_issue("missing_file", f"Missing file for video {video.video_id}", job, video))
                if len(video.caption) > self.caption_limit or len(job.caption) > self.caption_limit:
                    result.issues.append(_issue("caption_too_long", f"Caption too long for video {video.video_id}", job, video))
                if job.account_id != video.assigned_account_id:
                    result.issues.append(
                        _issue(
                            "mapping_mismatch",
                            f"Job account {job.account_id} does not match video assigned_account_id {video.assigned_account_id}",
                            job,
                            video,
                            account,
                        )
                    )
            if account is None:
                result.issues.append(_issue("missing_account", f"Missing account_id {job.account_id}", job, video))
            else:
                if not account.is_ready:
                    result.issues.append(_issue("account_not_ready", f"Account {account.account_id} is {account.status.value}", job, video, account))
                remaining = account.remaining_today
                if remaining is not None and remaining <= 0:
                    result.issues.append(_issue("daily_limit", f"Account {account.account_id} reached daily limit", job, video, account))
                planned_by_account.setdefault(account.account_id, []).append(job)
            if job.schedule_time and job.schedule_time < self.now():
                result.issues.append(_issue("past_schedule", f"Schedule is in the past for job {job.job_id}", job, video, account))
        self._check_account_spacing(result, planned_by_account, account_by_id)
        return result

    def _plan_line(self, job: UploadJob, video: VideoItem | None, account: TikTokAccountConfig | None) -> str:
        video_name = video.file_name if video else f"missing:{job.video_id}"
        account_name = account.username if account else f"missing:{job.account_id}"
        schedule = job.schedule_time.isoformat(sep=" ", timespec="minutes") if job.schedule_time else "now"
        return f"{job.job_id}: {video_name} -> {account_name} at {schedule}"

    def _check_account_spacing(
        self,
        result: PreflightResult,
        planned_by_account: dict[str, list[UploadJob]],
        account_by_id: dict[str, TikTokAccountConfig],
    ) -> None:
        for account_id, jobs in planned_by_account.items():
            account = account_by_id[account_id]
            scheduled = sorted((job for job in jobs if job.schedule_time), key=lambda item: item.schedule_time or self.now())
            remaining = account.remaining_today
            if remaining is not None and len(jobs) > remaining:
                result.issues.append(
                    PreflightIssue(
                        level="error",
                        code="daily_limit",
                        message=f"Account {account_id} has {len(jobs)} planned jobs but only {remaining} slots left",
                        account_id=account_id,
                    )
                )
            if account.min_gap_minutes <= 0:
                continue
            min_gap = timedelta(minutes=account.min_gap_minutes)
            for previous, current in zip(scheduled, scheduled[1:], strict=False):
                if previous.schedule_time and current.schedule_time and current.schedule_time - previous.schedule_time < min_gap:
                    result.issues.append(
                        PreflightIssue(
                            level="error",
                            code="schedule_gap",
                            message=f"Jobs {previous.job_id} and {current.job_id} are too close for account {account_id}",
                            job_id=current.job_id,
                            account_id=account_id,
                        )
                    )


def verify_before_upload(job: UploadJob, video: VideoItem, account: TikTokAccountConfig) -> VerifyBeforeUploadResult:
    lines = [
        "[VERIFY BEFORE UPLOAD]",
        f"job_id: {job.job_id}",
        f"video_id: {job.video_id}",
        f"file: {video.file_path}",
        f"video.assigned_account_id: {video.assigned_account_id}",
        f"account_id: {job.account_id}",
        f"username: {account.username}",
        f"schedule: {job.schedule_time.isoformat(sep=' ', timespec='minutes') if job.schedule_time else 'now'}",
    ]
    message = "OK"
    ok = True
    if job.video_id != video.video_id:
        ok = False
        message = f"job.video_id does not match video.video_id: {job.video_id} != {video.video_id}"
    elif job.account_id != video.assigned_account_id:
        ok = False
        message = f"job.account_id does not match video.assigned_account_id: {job.account_id} != {video.assigned_account_id}"
    elif job.account_id != account.account_id:
        ok = False
        message = f"job.account_id does not match account.account_id: {job.account_id} != {account.account_id}"
    elif not account.is_ready:
        ok = False
        message = f"account.status is not Ready: {account.status.value}"
    elif not Path(video.file_path).is_file():
        ok = False
        message = f"video file does not exist: {video.file_path}"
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
    account: TikTokAccountConfig | None = None,
) -> PreflightIssue:
    return PreflightIssue(
        level="error",
        code=code,
        message=message,
        job_id=job.job_id,
        video_id=video.video_id if video else job.video_id,
        account_id=account.account_id if account else job.account_id,
    )


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())
