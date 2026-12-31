from __future__ import annotations

import copy
import math
import random
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from app.core.facebook_graph import FACEBOOK_GRAPH_VERSION
from app.core.media_scan import is_uploadable_media_path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS
DEFAULT_CAPTION_LIMIT = 63206  # Facebook post message hard limit.


class PostKind(StrEnum):
    """The kind of Facebook publish surface a post item targets."""

    POST = "Post"
    VIDEO = "Video"
    REEL = "Reel"
    STORY = "Story"


class AccountStatus(StrEnum):
    READY = "Ready"
    NEED_LOGIN = "Need login"
    UPLOADING = "Uploading"
    COOLING_DOWN = "Cooling down"
    LIMITED = "Limited"
    ERROR = "Error"
    DISABLED = "Disabled"


class ItemStatus(StrEnum):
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


# Which media a post kind requires. POST may carry zero or more images; VIDEO and
# REEL each require exactly one video file. STORY can be an image or a video.
KIND_REQUIRES_VIDEO = {PostKind.VIDEO, PostKind.REEL}
KIND_REQUIRES_MEDIA = {PostKind.VIDEO, PostKind.REEL, PostKind.STORY}


def normalize_hashtags(values: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in values:
        value = str(raw or "").strip().strip("#")
        if value and value not in cleaned:
            cleaned.append(value)
    return cleaned


@dataclass(slots=True)
class PostItem:
    """A single Facebook publish item (post, video, or reel)."""

    item_id: str
    kind: PostKind = PostKind.POST
    file_path: str = ""
    file_name: str = ""
    thumbnail_path: str = ""
    extra_media: list[str] = field(default_factory=list)
    duration: float = 0.0
    size_mb: float = 0.0
    width: int = 0
    height: int = 0
    source_folder: str = ""
    assigned_account_id: str = ""
    title: str = ""
    message: str = ""
    hashtags: list[str] = field(default_factory=list)
    link: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    schedule_time: datetime | None = None
    status: ItemStatus = ItemStatus.IMPORTED
    progress: int = 0
    last_error: str = ""
    log: list[str] = field(default_factory=list)

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        *,
        item_id: str | None = None,
        kind: PostKind | None = None,
        message: str = "",
        hashtags: Iterable[str] | None = None,
        thumbnail_path: str = "",
    ) -> PostItem:
        file_path = Path(path)
        size_mb = 0.0
        if file_path.exists() and file_path.is_file():
            size_mb = file_path.stat().st_size / (1024 * 1024)
        suffix = file_path.suffix.lower()
        resolved_kind = kind or (PostKind.VIDEO if suffix in VIDEO_EXTENSIONS else PostKind.POST)
        return cls(
            item_id=item_id or f"fb_{uuid.uuid4().hex[:12]}",
            kind=resolved_kind,
            file_path=str(file_path),
            file_name=file_path.name,
            source_folder=str(file_path.parent),
            thumbnail_path=thumbnail_path,
            size_mb=size_mb,
            title=file_path.stem,
            message=message,
            hashtags=normalize_hashtags(list(hashtags or [])),
        )

    @property
    def requires_video(self) -> bool:
        return self.kind in KIND_REQUIRES_VIDEO

    @property
    def requires_media(self) -> bool:
        return self.kind in KIND_REQUIRES_MEDIA


@dataclass(slots=True)
class FacebookAccountConfig:
    """A Facebook Page (or profile) target for publishing."""

    account_id: str
    page_name: str = ""
    page_id: str = ""
    access_token: str = ""
    graph_version: str = FACEBOOK_GRAPH_VERSION
    proxy: str = ""
    status: AccountStatus = AccountStatus.READY
    daily_post_limit: int = 0
    min_gap_minutes: int = 0
    posted_today: int = 0
    last_post_at: datetime | None = None
    note: str = ""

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
    job_id: str = field(default_factory=lambda: f"fbjob_{uuid.uuid4().hex[:12]}")
    item_id: str = ""
    account_id: str = ""
    kind: PostKind = PostKind.POST
    schedule_time: datetime | None = None
    message: str = ""
    hashtags: list[str] = field(default_factory=list)
    link: str = ""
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
    random_jitter_minutes: int = 0
    seed: int | None = None

    @classmethod
    def now(cls) -> ScheduleRule:
        return cls("now")

    @classmethod
    def fixed_gap(cls, start: datetime, *, gap_minutes: int) -> ScheduleRule:
        return cls("fixed_gap", start=start, gap_minutes=max(0, int(gap_minutes)))

    @classmethod
    def fixed_gap_random(
        cls,
        start: datetime,
        *,
        gap_minutes: int,
        random_jitter_minutes: int,
        seed: int | None = None,
    ) -> ScheduleRule:
        return cls(
            "fixed_gap_random",
            start=start,
            gap_minutes=max(0, int(gap_minutes)),
            random_jitter_minutes=max(0, int(random_jitter_minutes)),
            seed=seed,
        )

    @classmethod
    def random_range(
        cls,
        start: datetime,
        end: datetime,
        *,
        min_gap_minutes: int,
        seed: int | None = None,
    ) -> ScheduleRule:
        return cls(
            "random_range",
            start=start,
            end=end,
            min_gap_minutes=max(1, int(min_gap_minutes)),
            seed=seed,
        )


@dataclass(slots=True, frozen=True)
class PreflightIssue:
    level: str
    code: str
    message: str
    job_id: str = ""
    item_id: str = ""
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
        for issue in self.issues:
            lines.append(f"[{issue.level.upper()}] {issue.code}: {issue.message}")
        return "\n".join(lines)


@dataclass(slots=True)
class VerifyBeforeUploadResult:
    ok: bool
    message: str
    log_text: str

class FacebookUploadPlan:
    def __init__(
        self,
        items: Iterable[PostItem] | None = None,
        accounts: Iterable[FacebookAccountConfig] | None = None,
        *,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.items = list(items or [])
        self.accounts = list(accounts or [])
        self.jobs: list[UploadJob] = []
        self._now_provider = now_provider or datetime.now

    def now(self) -> datetime:
        return self._now_provider()

    def add_items_from_paths(
        self, paths: Iterable[str | Path], *, kind: PostKind | None = None
    ) -> list[PostItem]:
        added: list[PostItem] = []
        for path in paths:
            item = PostItem.from_path(path, kind=kind)
            self.items.append(item)
            added.append(item)
        return added

    def add_text_post(self, message: str = "") -> PostItem:
        item = PostItem(
            item_id=f"fb_{uuid.uuid4().hex[:12]}",
            kind=PostKind.POST,
            message=message,
        )
        self.items.append(item)
        return item

    def scan_folder(
        self,
        folder: str | Path,
        *,
        recursive: bool = False,
        kind: PostKind | None = None,
    ) -> list[PostItem]:
        root = Path(folder)
        iterator = root.rglob("*") if recursive else root.glob("*")
        extensions = VIDEO_EXTENSIONS if kind in KIND_REQUIRES_VIDEO else MEDIA_EXTENSIONS
        paths = sorted(
            path
            for path in iterator
            if is_uploadable_media_path(path, extensions)
        )
        return self.add_items_from_paths(paths, kind=kind)

    def assign_account(self, item_ids: Iterable[str], account_id: str) -> int:
        account = self._account(account_id)
        if not account.is_ready:
            raise ValueError(f"Account {account.account_id} is not Ready: {account.status.value}")
        changed = 0
        for item in self._selected_items(item_ids):
            item.assigned_account_id = account.account_id
            item.status = ItemStatus.ASSIGNED if not item.schedule_time else ItemStatus.SCHEDULED
            item.last_error = ""
            changed += 1
        return changed

    def assign_accounts(
        self,
        item_ids: Iterable[str],
        account_ids: Iterable[str],
        *,
        mode: str,
        seed: int | None = None,
    ) -> int:
        items = self._selected_items(item_ids)
        accounts = self._ready_accounts(account_ids)
        if not items or not accounts:
            return 0
        mode = str(mode or "round_robin").strip().lower()
        if mode == "block":
            return self._assign_block(items, accounts)
        if mode == "round_robin":
            return self._assign_round_robin(items, accounts)
        if mode == "random":
            return self._assign_random(items, accounts, seed=seed)
        if mode == "filename":
            return self._assign_filename(items, accounts)
        raise ValueError(f"Unsupported assignment mode: {mode}")

    def fanout_items_to_accounts(
        self,
        item_ids: Iterable[str],
        account_ids: Iterable[str],
    ) -> int:
        """Create one publish row per selected item/account pair.

        The manager UI has checkboxes for many target pages. A single item can
        only hold one ``assigned_account_id``, so posting the same video to 3
        pages requires 3 rows. This helper makes that expansion idempotent so
        pressing Build/Start twice does not keep cloning rows.
        """
        items = [
            item
            for item in self._selected_items(item_ids)
            if str(item.metadata.get("fanout_clone") or "") != "1"
        ]
        accounts = self._ready_accounts(account_ids)
        if not items or not accounts:
            return 0

        by_source_account: dict[tuple[str, str], PostItem] = {}
        for item in self.items:
            source_id = str(item.metadata.get("fanout_source_id") or item.item_id)
            account_id = str(item.metadata.get("fanout_account_id") or item.assigned_account_id)
            if source_id and account_id:
                by_source_account[(source_id, account_id)] = item

        new_items: list[PostItem] = []
        touched = 0
        selected_account_ids = {account.account_id for account in accounts}
        for source in items:
            source_id = str(source.metadata.get("fanout_source_id") or source.item_id)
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
                        target.item_id = f"fb_{uuid.uuid4().hex[:12]}"
                        target.metadata = dict(source.metadata)
                        target.metadata["fanout_clone"] = "1"
                        target.log = list(source.log)
                        new_items.append(target)
                    by_source_account[key] = target

                target.assigned_account_id = account.account_id
                target.metadata["fanout_source_id"] = source_id
                target.metadata["fanout_account_id"] = account.account_id
                target.status = (
                    ItemStatus.SCHEDULED if target.schedule_time else ItemStatus.ASSIGNED
                )
                target.last_error = ""
                touched += 1

        if new_items:
            self.items.extend(new_items)
        return touched

    def set_kind(self, item_ids: Iterable[str], kind: PostKind) -> int:
        changed = 0
        for item in self._selected_items(item_ids):
            item.kind = kind
            changed += 1
        return changed

    def apply_schedule(self, item_ids: Iterable[str], rule: ScheduleRule) -> int:
        items = self._selected_items(item_ids)
        if not items:
            return 0
        if rule.mode == "now":
            schedule_times = [self.now() for _ in items]
        elif rule.mode == "fixed_gap":
            if rule.start is None:
                raise ValueError("fixed_gap schedule requires start")
            schedule_times = [
                rule.start + timedelta(minutes=rule.gap_minutes * index)
                for index, _ in enumerate(items)
            ]
        elif rule.mode == "fixed_gap_random":
            schedule_times = self._fixed_gap_random_schedule(items, rule)
        elif rule.mode == "random_range":
            schedule_times = self._random_schedule(items, rule)
        else:
            raise ValueError(f"Unsupported schedule mode: {rule.mode}")
        for item, schedule_time in zip(items, schedule_times, strict=True):
            item.schedule_time = schedule_time
            item.status = ItemStatus.SCHEDULED if item.assigned_account_id else ItemStatus.PENDING
            item.last_error = ""
        return len(items)

    def build_queue(self, item_ids: Iterable[str] | None = None) -> list[UploadJob]:
        selected = self._selected_items(item_ids or [item.item_id for item in self.items])
        jobs: list[UploadJob] = []
        for item in selected:
            error = self._build_error(item)
            if error:
                item.last_error = error
                item.status = ItemStatus.FAILED
                continue
            job = UploadJob(
                item_id=item.item_id,
                account_id=item.assigned_account_id,
                kind=item.kind,
                schedule_time=item.schedule_time,
                message=item.message,
                hashtags=list(item.hashtags),
                link=item.link,
                status=JobStatus.SCHEDULED if item.schedule_time else JobStatus.DRAFT,
            )
            jobs.append(job)
            item.last_error = ""
            item.status = ItemStatus.SCHEDULED if item.schedule_time else ItemStatus.PENDING
        self.jobs = jobs
        return jobs

    def dry_run(self, jobs: Iterable[UploadJob] | None = None) -> PreflightResult:
        target_jobs = list(jobs if jobs is not None else self.jobs)
        return FacebookPreflight(now_provider=self.now).validate(
            self.items, self.accounts, target_jobs
        )

    def _build_error(self, item: PostItem) -> str:
        if item.requires_video:
            if not item.file_path:
                return f"{item.kind.value} requires a video file."
            if not Path(item.file_path).is_file():
                return f"Video file does not exist: {item.file_path}"
            if Path(item.file_path).suffix.lower() not in VIDEO_EXTENSIONS:
                return f"{item.kind.value} requires a video file, got {item.file_name}."
        if item.kind is PostKind.STORY:
            path = Path(item.file_path or "")
            if not item.file_path:
                return "Story needs an image or video file."
            if not path.is_file():
                return f"Story media file does not exist: {item.file_path}"
            if path.suffix.lower() not in MEDIA_EXTENSIONS:
                return f"Story needs an image or video file, got {item.file_name}."
        if item.kind is PostKind.POST and not item.message.strip() and not item.file_path and not item.extra_media:
            return "Post needs a message or at least one media file."
        if not item.assigned_account_id:
            return "No account assigned."
        account = self.account_by_id.get(item.assigned_account_id)
        if account is None:
            return f"Assigned account does not exist: {item.assigned_account_id}"
        if not account.is_ready:
            return f"Assigned account is not Ready: {account.status.value}"
        if len(item.message) > DEFAULT_CAPTION_LIMIT:
            return "Message is too long."
        return ""

    @property
    def item_by_id(self) -> dict[str, PostItem]:
        return {item.item_id: item for item in self.items}

    @property
    def account_by_id(self) -> dict[str, FacebookAccountConfig]:
        return {account.account_id: account for account in self.accounts}

    def _account(self, account_id: str) -> FacebookAccountConfig:
        account = self.account_by_id.get(str(account_id or ""))
        if account is None:
            raise ValueError(f"Unknown account: {account_id}")
        return account

    def _selected_items(self, item_ids: Iterable[str]) -> list[PostItem]:
        wanted = {str(item_id) for item_id in item_ids}
        return [item for item in self.items if item.item_id in wanted]

    def _ready_accounts(self, account_ids: Iterable[str]) -> list[FacebookAccountConfig]:
        accounts: list[FacebookAccountConfig] = []
        for account_id in account_ids:
            account = self.account_by_id.get(str(account_id))
            if account and account.is_ready and account.remaining_today != 0:
                accounts.append(account)
        return accounts

    def _assign_video(self, item: PostItem, account: FacebookAccountConfig) -> None:
        item.assigned_account_id = account.account_id
        item.status = ItemStatus.ASSIGNED if not item.schedule_time else ItemStatus.SCHEDULED
        item.last_error = ""

    def _has_capacity(self, account: FacebookAccountConfig, used: int) -> bool:
        remaining = account.remaining_today
        if remaining is None:
            return True
        return used < remaining

    def _assign_block(self, items: list[PostItem], accounts: list[FacebookAccountConfig]) -> int:
        changed = 0
        usage = {account.account_id: 0 for account in accounts}
        block_size = math.ceil(len(items) / len(accounts))
        for index, item in enumerate(items):
            account = accounts[min(index // block_size, len(accounts) - 1)]
            if self._has_capacity(account, usage[account.account_id]):
                self._assign_video(item, account)
                usage[account.account_id] += 1
                changed += 1
            else:
                item.last_error = "No Ready account capacity remains."
        return changed

    def _assign_round_robin(self, items: list[PostItem], accounts: list[FacebookAccountConfig]) -> int:
        changed = 0
        usage = {account.account_id: 0 for account in accounts}
        account_index = 0
        for item in items:
            assigned = False
            for _ in accounts:
                account = accounts[account_index % len(accounts)]
                account_index += 1
                if self._has_capacity(account, usage[account.account_id]):
                    self._assign_video(item, account)
                    usage[account.account_id] += 1
                    changed += 1
                    assigned = True
                    break
            if not assigned:
                item.last_error = "No Ready account capacity remains."
        return changed

    def _assign_random(
        self, items: list[PostItem], accounts: list[FacebookAccountConfig], *, seed: int | None
    ) -> int:
        rng = random.Random(seed)
        usage = {account.account_id: 0 for account in accounts}
        changed = 0
        for item in items:
            candidates = [a for a in accounts if self._has_capacity(a, usage[a.account_id])]
            if not candidates:
                item.last_error = "No Ready account capacity remains."
                continue
            account = rng.choice(candidates)
            self._assign_video(item, account)
            usage[account.account_id] += 1
            changed += 1
        return changed

    def _assign_filename(self, items: list[PostItem], accounts: list[FacebookAccountConfig]) -> int:
        changed = 0
        for item in items:
            file_key = _compact(item.file_name)
            matched = None
            for account in accounts:
                keys = {_compact(account.account_id), _compact(account.page_name)}
                if any(key and key in file_key for key in keys):
                    matched = account
                    break
            if matched:
                self._assign_video(item, matched)
                changed += 1
            else:
                item.last_error = "No account id or page name matched file name."
        return changed

    def _random_schedule(self, items: list[PostItem], rule: ScheduleRule) -> list[datetime]:
        if rule.start is None or rule.end is None:
            raise ValueError("random_range schedule requires start and end")
        if rule.end <= rule.start:
            raise ValueError("random_range schedule requires end after start")
        rng = random.Random(rule.seed)
        span = int((rule.end - rule.start).total_seconds())
        min_gap = max(1, rule.min_gap_minutes) * 60
        picks: list[int] = []
        attempts = 0
        while len(picks) < len(items) and attempts < len(items) * 200:
            candidate = rng.randint(0, span)
            if all(abs(candidate - existing) >= min_gap for existing in picks):
                picks.append(candidate)
            attempts += 1
        while len(picks) < len(items):
            picks.append(min(span, (picks[-1] if picks else 0) + min_gap))
        picks.sort()
        return [rule.start + timedelta(seconds=offset) for offset in picks]

    def _fixed_gap_random_schedule(self, items: list[PostItem], rule: ScheduleRule) -> list[datetime]:
        if rule.start is None:
            raise ValueError("fixed_gap_random schedule requires start")
        rng = random.Random(rule.seed)
        current = rule.start
        schedule_times: list[datetime] = []
        for index, _item in enumerate(items):
            if index == 0:
                schedule_times.append(current)
                continue
            jitter = rng.randint(0, max(0, rule.random_jitter_minutes))
            current = current + timedelta(minutes=max(0, rule.gap_minutes) + jitter)
            schedule_times.append(current)
        return schedule_times


class FacebookPreflight:
    def __init__(self, *, now_provider: Callable[[], datetime] | None = None) -> None:
        self._now_provider = now_provider or datetime.now

    def now(self) -> datetime:
        return self._now_provider()

    def validate(
        self,
        items: Iterable[PostItem],
        accounts: Iterable[FacebookAccountConfig],
        jobs: Iterable[UploadJob],
    ) -> PreflightResult:
        result = PreflightResult()
        item_by_id = {item.item_id: item for item in items}
        account_by_id = {account.account_id: account for account in accounts}
        planned_by_account: dict[str, list[UploadJob]] = {}
        for job in jobs:
            item = item_by_id.get(job.item_id)
            account = account_by_id.get(job.account_id)
            result.plan_lines.append(self._plan_line(job, item, account))
            if item is None:
                result.issues.append(_issue("missing_item", f"Item not found: {job.item_id}", job))
                continue
            if account is None:
                result.issues.append(
                    _issue("missing_account", f"Account not found: {job.account_id}", job, item)
                )
                continue
            if not account.is_ready:
                result.issues.append(
                    _issue("account_not_ready", f"Account {account.account_id} is not Ready", job, item, account)
                )
            if job.kind in KIND_REQUIRES_VIDEO and not Path(item.file_path or "").is_file():
                result.issues.append(
                    _issue("missing_video", f"{job.kind.value} needs a video file", job, item, account)
                )
            if job.kind is PostKind.STORY:
                path = Path(item.file_path or "")
                if (
                    not path.is_file()
                    or path.suffix.lower() not in MEDIA_EXTENSIONS
                ):
                    result.issues.append(
                        _issue("missing_story_media", "Story needs an image or video file", job, item, account)
                    )
            remaining = account.remaining_today
            if remaining is not None and remaining <= 0:
                result.issues.append(
                    _issue("daily_limit", f"Account {account.account_id} reached daily limit", job, item, account)
                )
            planned_by_account.setdefault(account.account_id, []).append(job)
            if job.schedule_time and job.schedule_time < self.now():
                result.issues.append(
                    _issue("past_schedule", f"Schedule is in the past for job {job.job_id}", job, item, account)
                )
        self._check_account_spacing(result, planned_by_account, account_by_id)
        return result

    def _plan_line(
        self, job: UploadJob, item: PostItem | None, account: FacebookAccountConfig | None
    ) -> str:
        item_name = item.file_name or (item.message[:24] if item else "") if item else f"missing:{job.item_id}"
        account_name = account.page_name if account else f"missing:{job.account_id}"
        schedule = job.schedule_time.isoformat(sep=" ", timespec="minutes") if job.schedule_time else "now"
        return f"{job.job_id} [{job.kind.value}]: {item_name} -> {account_name} at {schedule}"

    def _check_account_spacing(
        self,
        result: PreflightResult,
        planned_by_account: dict[str, list[UploadJob]],
        account_by_id: dict[str, FacebookAccountConfig],
    ) -> None:
        for account_id, jobs in planned_by_account.items():
            account = account_by_id[account_id]
            scheduled = sorted(
                (job for job in jobs if job.schedule_time),
                key=lambda item: item.schedule_time or self.now(),
            )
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
                if (
                    previous.schedule_time
                    and current.schedule_time
                    and current.schedule_time - previous.schedule_time < min_gap
                ):
                    result.issues.append(
                        PreflightIssue(
                            level="error",
                            code="schedule_gap",
                            message=f"Jobs {previous.job_id} and {current.job_id} are too close for account {account_id}",
                            job_id=current.job_id,
                            account_id=account_id,
                        )
                    )


def verify_before_upload(
    job: UploadJob, item: PostItem, account: FacebookAccountConfig
) -> VerifyBeforeUploadResult:
    lines = [
        "[VERIFY BEFORE UPLOAD]",
        f"job_id: {job.job_id}",
        f"item_id: {job.item_id}",
        f"kind: {job.kind.value}",
        f"file: {item.file_path or '(text only)'}",
        f"item.assigned_account_id: {item.assigned_account_id}",
        f"account_id: {job.account_id}",
        f"page: {account.page_name}",
        f"schedule: {job.schedule_time.isoformat(sep=' ', timespec='minutes') if job.schedule_time else 'now'}",
    ]
    message = "OK"
    ok = True
    if job.item_id != item.item_id:
        ok = False
        message = f"job.item_id does not match item.item_id: {job.item_id} != {item.item_id}"
    elif job.account_id != item.assigned_account_id:
        ok = False
        message = (
            f"job.account_id does not match item.assigned_account_id: "
            f"{job.account_id} != {item.assigned_account_id}"
        )
    elif job.account_id != account.account_id:
        ok = False
        message = f"job.account_id does not match account.account_id: {job.account_id} != {account.account_id}"
    elif not account.is_ready:
        ok = False
        message = f"account.status is not Ready: {account.status.value}"
    elif job.kind in KIND_REQUIRES_VIDEO and not Path(item.file_path or "").is_file():
        ok = False
        message = f"video file does not exist: {item.file_path}"
    elif job.kind is PostKind.STORY:
        path = Path(item.file_path or "")
        if not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS:
            ok = False
            message = f"story media file does not exist: {item.file_path}"
    elif job.status in {JobStatus.POSTED, JobStatus.CANCELLED, JobStatus.LOCKED}:
        ok = False
        message = f"job status is not runnable: {job.status.value}"
    lines.append(f"result: {message}")
    return VerifyBeforeUploadResult(ok=ok, message=message, log_text="\n".join(lines))


def _issue(
    code: str,
    message: str,
    job: UploadJob,
    item: PostItem | None = None,
    account: FacebookAccountConfig | None = None,
) -> PreflightIssue:
    return PreflightIssue(
        level="error",
        code=code,
        message=message,
        job_id=job.job_id,
        item_id=item.item_id if item else job.item_id,
        account_id=account.account_id if account else job.account_id,
    )


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())
