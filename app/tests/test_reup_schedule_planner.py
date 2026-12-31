from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from app.core.reup.schedule_planner import (
    SchedulePlanner,
    generate_fixed_schedule,
    generate_schedule_by_range,
    schedule_warnings,
)
from app.core.reup.upload_queue import JobStorage, QueueManager


def test_fixed_schedule_spreads_10_videos_across_5_days():
    videos = [f"video_{index}.mp4" for index in range(10)]

    jobs = generate_fixed_schedule(
        videos,
        "youtube_channel_1",
        date(2030, 1, 1),
        [time(8, 0), time(18, 0)],
        max_per_day=2,
        min_gap_minutes=0,
        timezone="Asia/Ho_Chi_Minh",
    )

    assert len(jobs) == 10
    assert jobs[0].schedule_time == datetime(2030, 1, 1, 8, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    assert jobs[1].schedule_time == datetime(2030, 1, 1, 18, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    assert jobs[8].schedule_time == datetime(2030, 1, 5, 8, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    assert jobs[9].schedule_time == datetime(2030, 1, 5, 18, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    assert {job.status for job in jobs} == {"scheduled"}


def test_schedule_warnings_detect_duplicate_times():
    jobs = generate_fixed_schedule(
        ["a.mp4", "b.mp4"],
        "youtube_channel_1",
        date(2030, 1, 1),
        [time(8, 0), time(8, 0)],
        max_per_day=2,
        min_gap_minutes=0,
        timezone="Asia/Ho_Chi_Minh",
    )

    warnings = schedule_warnings(jobs, now=datetime(2029, 12, 31, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")))

    assert any(warning.code == "duplicate_time" for warning in warnings)


def test_past_schedule_is_not_added_to_queue(tmp_path):
    planner = SchedulePlanner(now=datetime(2030, 1, 2, 0, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")))
    jobs = planner.generate_fixed_schedule(
        ["past.mp4"],
        "youtube_channel_1",
        date(2030, 1, 1),
        [time(8, 0)],
        max_per_day=1,
        min_gap_minutes=0,
        timezone="Asia/Ho_Chi_Minh",
    )
    manager = QueueManager(
        JobStorage(tmp_path / "jobs.json"),
        auto_save_path=tmp_path / "queue_snapshot.json",
        auto_save_enabled=False,
        now_provider=planner.now,
    )

    with pytest.raises(ValueError, match="Gio dang da qua"):
        manager.add_job(jobs[0])


def test_scheduled_job_claims_only_after_due_time(tmp_path):
    scheduled_at = datetime(2030, 1, 1, 8, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    now_value = {"value": datetime(2030, 1, 1, 7, 59, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))}
    manager = QueueManager(
        JobStorage(tmp_path / "jobs.json"),
        auto_save_path=tmp_path / "queue_snapshot.json",
        auto_save_enabled=False,
        now_provider=lambda timezone_name: now_value["value"].astimezone(ZoneInfo(timezone_name)),
    )
    job = generate_fixed_schedule(
        ["due.mp4"],
        "youtube_channel_1",
        date(2030, 1, 1),
        [time(8, 0)],
        max_per_day=1,
        min_gap_minutes=0,
        timezone="Asia/Ho_Chi_Minh",
    )[0]

    manager.add_job(job)
    assert manager.claim_next_jobs() == []

    now_value["value"] = scheduled_at
    claimed = manager.claim_next_jobs()

    assert len(claimed) == 1
    assert claimed[0].status == "uploading"


def test_range_schedule_10_videos_in_one_day_even():
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    jobs = generate_schedule_by_range(
        [f"video_{index}.mp4" for index in range(10)],
        datetime(2030, 1, 1, 8, 0, tzinfo=zone),
        datetime(2030, 1, 1, 22, 0, tzinfo=zone),
        "even",
        gap_minutes=60,
        max_per_day=10,
        blocked_hours=[],
    )

    assert len(jobs) == 10
    assert len({job.schedule_time for job in jobs}) == 10
    assert all(job.schedule_time.date() == date(2030, 1, 1) for job in jobs if job.schedule_time)


def test_range_schedule_100_videos_in_7_days():
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    jobs = generate_schedule_by_range(
        [f"video_{index}.mp4" for index in range(100)],
        datetime(2030, 1, 1, 8, 0, tzinfo=zone),
        datetime(2030, 1, 7, 22, 0, tzinfo=zone),
        "even",
        gap_minutes=60,
        max_per_day=20,
        blocked_hours=[],
    )

    assert len(jobs) == 100
    per_day: dict[date, int] = {}
    for job in jobs:
        assert job.schedule_time is not None
        per_day[job.schedule_time.date()] = per_day.get(job.schedule_time.date(), 0) + 1
    assert max(per_day.values()) <= 20


def test_range_schedule_respects_blocked_hours():
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    jobs = generate_schedule_by_range(
        [f"video_{index}.mp4" for index in range(8)],
        datetime(2030, 1, 1, 0, 0, tzinfo=zone),
        datetime(2030, 1, 1, 23, 59, tzinfo=zone),
        "even",
        gap_minutes=60,
        max_per_day=8,
        blocked_hours=[(time(0, 0), time(6, 0))],
    )

    assert jobs
    assert all(job.schedule_time and job.schedule_time.time() >= time(6, 0) for job in jobs)


def test_range_schedule_start_time_past_reports_warning():
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    jobs = generate_schedule_by_range(
        ["past.mp4"],
        datetime(2030, 1, 1, 8, 0, tzinfo=zone),
        datetime(2030, 1, 1, 9, 0, tzinfo=zone),
        "even",
        gap_minutes=60,
        max_per_day=1,
        blocked_hours=[],
    )

    warnings = schedule_warnings(jobs, now=datetime(2030, 1, 1, 10, 0, tzinfo=zone))

    assert any(warning.code == "past_time" for warning in warnings)


def test_range_schedule_random_has_no_duplicate_times():
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    jobs = generate_schedule_by_range(
        [f"video_{index}.mp4" for index in range(30)],
        datetime(2030, 1, 1, 8, 0, tzinfo=zone),
        datetime(2030, 1, 3, 22, 0, tzinfo=zone),
        "random",
        gap_minutes=60,
        max_per_day=20,
        blocked_hours=[],
    )

    times = [job.schedule_time for job in jobs]
    assert len(times) == len(set(times))
