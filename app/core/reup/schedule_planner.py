from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.reup.upload_queue import DEFAULT_TIMEZONE, JobUpload


@dataclass(slots=True, frozen=True)
class ScheduleWarning:
    level: str
    code: str
    message: str
    job_ids: tuple[str, ...] = ()


class SchedulePlanner:
    def __init__(self, *, now: datetime | None = None):
        self._now = now

    def now(self, timezone: str = DEFAULT_TIMEZONE) -> datetime:
        zone = _zone(timezone)
        if self._now is None:
            return datetime.now(zone)
        if self._now.tzinfo is None:
            return self._now.replace(tzinfo=zone)
        return self._now.astimezone(zone)

    def generate_fixed_schedule(
        self,
        videos: list[Any],
        channel_id: str,
        start_date: date,
        daily_times: list[time],
        max_per_day: int,
        min_gap_minutes: int,
        timezone: str,
    ) -> list[JobUpload]:
        return generate_fixed_schedule(
            videos,
            channel_id,
            start_date,
            daily_times,
            max_per_day,
            min_gap_minutes,
            timezone,
        )

    def generate_schedule_by_range(
        self,
        videos: list[Any],
        start_time: datetime,
        end_time: datetime,
        mode: str,
        gap_minutes: int,
        max_per_day: int,
        blocked_hours: list[tuple[Any, Any]],
        jitter_minutes: int = 0,
    ) -> list[JobUpload]:
        return generate_schedule_by_range(
            videos,
            start_time,
            end_time,
            mode,
            gap_minutes,
            max_per_day,
            blocked_hours,
            jitter_minutes,
        )

    def warnings_for(self, jobs: list[JobUpload]) -> list[ScheduleWarning]:
        return schedule_warnings(jobs, now=self.now(jobs[0].timezone if jobs else DEFAULT_TIMEZONE))


def generate_fixed_schedule(
    videos: list[Any],
    channel_id: str,
    start_date: date,
    daily_times: list[time],
    max_per_day: int,
    min_gap_minutes: int,
    timezone: str,
) -> list[JobUpload]:
    if not videos:
        return []
    channel_id = str(channel_id or "").strip()
    if not channel_id:
        raise ValueError("channel_id khong duoc de trong")
    zone = _zone(timezone)
    times = _valid_daily_times(daily_times, min_gap_minutes)
    if not times:
        raise ValueError("Chua co gio dang hop le")
    max_per_day = max(1, int(max_per_day or 1))
    capacity = min(max_per_day, len(times))
    current_date = start_date
    jobs: list[JobUpload] = []
    slot_index = 0
    day_index = 0
    for video_index, raw_video in enumerate(videos):
        if slot_index >= capacity:
            slot_index = 0
            day_index += 1
        current_date = start_date + timedelta(days=day_index)
        schedule_at = datetime.combine(current_date, times[slot_index], tzinfo=zone)
        slot_index += 1
        video = _video_payload(raw_video)
        video_path = str(video.get("video_path") or video.get("path") or raw_video)
        title = str(video.get("title") or Path(video_path).stem or f"Video {video_index + 1}")
        tags = video.get("tags") or video.get("hashtags") or []
        if isinstance(tags, str):
            tags = [part.strip().strip("#") for part in tags.replace("\n", ",").split(",") if part.strip()]
        jobs.append(
            JobUpload(
                video_path=video_path,
                platform="youtube",
                account_id=channel_id,
                title=title,
                description=str(video.get("description") or ""),
                tags=list(tags),
                thumbnail_path=str(video.get("thumbnail_path") or video.get("thumbnail") or ""),
                schedule_time=schedule_at,
                timezone=timezone,
                privacy=str(video.get("privacy") or "private"),
                status="scheduled",
            )
        )
    return jobs


def generate_schedule_by_range(
    videos: list[Any],
    start_time: datetime,
    end_time: datetime,
    mode: str,
    gap_minutes: int,
    max_per_day: int,
    blocked_hours: list[tuple[Any, Any]],
    jitter_minutes: int = 0,
) -> list[JobUpload]:
    if not videos:
        return []
    start_at, end_at, timezone = _normalize_range(start_time, end_time)
    if start_at >= end_at:
        raise ValueError("start_time phai nho hon end_time")
    mode = str(mode or "even").strip().lower()
    if mode not in {"even", "random", "fixed_gap"}:
        raise ValueError(f"Kieu chia lich khong hop le: {mode}")
    max_per_day = max(1, int(max_per_day or 1))
    blocked = _blocked_ranges(blocked_hours)
    slots = _available_slots(start_at, end_at, max_per_day=max_per_day, blocked_hours=blocked)
    if not slots:
        raise ValueError("Khong co slot dang hop le trong khoang thoi gian da chon")
    if mode == "fixed_gap":
        selected = _fixed_gap_slots(start_at, end_at, max(1, int(gap_minutes or 1)), max_per_day, blocked)
    elif mode == "random":
        selected = random.sample(slots, k=min(len(videos), len(slots)))
        selected.sort()
    else:
        selected = _even_slots(slots, min(len(videos), len(slots)))
    selected = _apply_jitter(selected, set(slots), max(0, int(jitter_minutes or 0)))
    selected = selected[: len(videos)]
    jobs: list[JobUpload] = []
    for index, (raw_video, schedule_at) in enumerate(zip(videos, selected, strict=False)):
        video = _video_payload(raw_video)
        video_path = str(video.get("video_path") or video.get("path") or raw_video)
        title = str(video.get("title") or Path(video_path).stem or f"Video {index + 1}")
        tags = video.get("tags") or video.get("hashtags") or []
        if isinstance(tags, str):
            tags = [part.strip().strip("#") for part in tags.replace("\n", ",").split(",") if part.strip()]
        jobs.append(
            JobUpload(
                video_path=video_path,
                platform=str(video.get("platform") or "youtube"),
                account_id=str(video.get("account_id") or video.get("channel_id") or "default"),
                title=title,
                description=str(video.get("description") or ""),
                tags=list(tags),
                thumbnail_path=str(video.get("thumbnail_path") or video.get("thumbnail") or ""),
                schedule_time=schedule_at,
                timezone=timezone,
                privacy=str(video.get("privacy") or "private"),
                status="scheduled",
            )
        )
    return jobs


def schedule_warnings(jobs: list[JobUpload], *, now: datetime | None = None) -> list[ScheduleWarning]:
    if not jobs:
        return []
    timezone = jobs[0].timezone or DEFAULT_TIMEZONE
    current = now or datetime.now(_zone(timezone))
    if current.tzinfo is None:
        current = current.replace(tzinfo=_zone(timezone))
    by_time: dict[str, list[str]] = {}
    warnings: list[ScheduleWarning] = []
    for job in jobs:
        if not job.schedule_time:
            continue
        scheduled = job.schedule_time
        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=_zone(job.timezone))
        scheduled = scheduled.astimezone(_zone(job.timezone))
        key = scheduled.isoformat()
        by_time.setdefault(key, []).append(job.job_id)
        if scheduled <= current.astimezone(_zone(job.timezone)):
            warnings.append(
                ScheduleWarning(
                    level="error",
                    code="past_time",
                    message=f"Gio dang da qua: {scheduled.isoformat()}",
                    job_ids=(job.job_id,),
                )
            )
    for scheduled_at, job_ids in by_time.items():
        if len(job_ids) > 1:
            warnings.append(
                ScheduleWarning(
                    level="warning",
                    code="duplicate_time",
                    message=f"Co {len(job_ids)} video trung gio dang {scheduled_at}",
                    job_ids=tuple(job_ids),
                )
            )
    return warnings


def _normalize_range(start_time: datetime, end_time: datetime) -> tuple[datetime, datetime, str]:
    if not isinstance(start_time, datetime) or not isinstance(end_time, datetime):
        raise ValueError("start_time/end_time phai la datetime")
    zone = start_time.tzinfo or end_time.tzinfo or _zone(DEFAULT_TIMEZONE)
    start_time = start_time.replace(tzinfo=zone) if start_time.tzinfo is None else start_time.astimezone(zone)
    end_time = end_time.replace(tzinfo=zone) if end_time.tzinfo is None else end_time.astimezone(zone)
    return (
        start_time.replace(second=0, microsecond=0),
        end_time.replace(second=0, microsecond=0),
        getattr(zone, "key", DEFAULT_TIMEZONE),
    )


def _blocked_ranges(values: list[tuple[Any, Any]]) -> list[tuple[time, time]]:
    ranges: list[tuple[time, time]] = []
    for item in values or []:
        if not isinstance(item, tuple) or len(item) != 2:
            continue
        start = _parse_time(item[0])
        end = _parse_time(item[1])
        if start and end and start != end:
            ranges.append((start, end))
    return ranges


def _parse_time(value: Any) -> time | None:
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    try:
        return time.fromisoformat(str(value).strip()).replace(second=0, microsecond=0)
    except ValueError:
        return None


def _is_blocked(value: datetime, blocked_hours: list[tuple[time, time]]) -> bool:
    current = value.time().replace(second=0, microsecond=0)
    for start, end in blocked_hours:
        if start < end:
            if start <= current < end:
                return True
        elif current >= start or current < end:
            return True
    return False


def _available_slots(
    start_at: datetime,
    end_at: datetime,
    *,
    max_per_day: int,
    blocked_hours: list[tuple[time, time]],
) -> list[datetime]:
    by_day: dict[date, list[datetime]] = {}
    current = start_at
    while current <= end_at:
        if not _is_blocked(current, blocked_hours):
            by_day.setdefault(current.date(), []).append(current)
        current += timedelta(minutes=1)
    slots: list[datetime] = []
    for day in sorted(by_day):
        slots.extend(_even_slots(by_day[day], min(max_per_day, len(by_day[day]))))
    return slots


def _fixed_gap_slots(
    start_at: datetime,
    end_at: datetime,
    gap_minutes: int,
    max_per_day: int,
    blocked_hours: list[tuple[time, time]],
) -> list[datetime]:
    by_day: dict[date, list[datetime]] = {}
    current = start_at
    while current <= end_at:
        if not _is_blocked(current, blocked_hours):
            by_day.setdefault(current.date(), []).append(current)
        current += timedelta(minutes=gap_minutes)
    slots: list[datetime] = []
    for day in sorted(by_day):
        slots.extend(by_day[day][:max_per_day])
    return slots


def _even_slots(slots: list[datetime], count: int) -> list[datetime]:
    if count <= 0:
        return []
    if count == 1:
        return [slots[0]]
    if count >= len(slots):
        return list(slots)
    result: list[datetime] = []
    last_index = len(slots) - 1
    for index in range(count):
        slot_index = round(index * last_index / (count - 1))
        result.append(slots[slot_index])
    return result


def _apply_jitter(slots: list[datetime], available: set[datetime], jitter_minutes: int) -> list[datetime]:
    if jitter_minutes <= 0:
        return slots
    result: list[datetime] = []
    used: set[datetime] = set()
    for slot in slots:
        candidates = [
            slot + timedelta(minutes=offset)
            for offset in range(-jitter_minutes, jitter_minutes + 1)
            if slot + timedelta(minutes=offset) in available and slot + timedelta(minutes=offset) not in used
        ]
        chosen = random.choice(candidates) if candidates else slot
        if chosen in used:
            continue
        used.add(chosen)
        result.append(chosen)
    result.sort()
    return result


def _valid_daily_times(values: list[time], min_gap_minutes: int) -> list[time]:
    times = sorted(value.replace(second=0, microsecond=0) for value in values if isinstance(value, time))
    if min_gap_minutes <= 0:
        return times
    accepted: list[time] = []
    for item in times:
        if not accepted:
            accepted.append(item)
            continue
        previous = datetime.combine(date(2000, 1, 1), accepted[-1])
        current = datetime.combine(date(2000, 1, 1), item)
        if (current - previous).total_seconds() >= min_gap_minutes * 60:
            accepted.append(item)
    return accepted


def _video_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {"video_path": str(value)}


def _zone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(str(value or DEFAULT_TIMEZONE))
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_TIMEZONE)
