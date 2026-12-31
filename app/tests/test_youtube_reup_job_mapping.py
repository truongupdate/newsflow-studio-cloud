"""Tests for YouTubeUploadManagerWidget._reup_job_from_upload_job.

Verifies the mapping from a queued UploadJob (the manager's internal job
representation) to a ReupJob (the cross-platform reup queue's payload).
This is the exact handover point where YouTube-specific metadata (category,
made_for_kids) gets bundled into ReupJob.options for the worker to consume.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from app.core.reup.models import ReupJob
from app.core.youtube_upload_manager import (
    UploadJob,
    VideoItem,
    YouTubeUploadPlan,
)
from app.ui.youtube_upload_manager import YouTubeUploadManagerWidget


def _video(tmp_path: Path, name: str = "v.mp4", **overrides) -> VideoItem:
    path = tmp_path / name
    path.write_bytes(b"video")
    defaults = {
        "video_id": f"vid_{path.stem}",
        "title": "Built-in title",
        "tags": ["news", "vn"],
        "privacy": "public",
    }
    defaults.update(overrides)
    return VideoItem.from_path(path, **defaults)


def test_reup_job_uses_job_metadata_over_video(tmp_path: Path) -> None:
    """Job metadata (set during build_queue) wins over the underlying VideoItem."""
    video = _video(tmp_path)
    video.thumbnail_path = "/abs/thumb.png"
    job = UploadJob(
        video_id=video.video_id,
        channel_id="ch_alpha",
        title="Job title override",
        description="Job description",
        tags=["override", "tag"],
        category_id="24",
        privacy="unlisted",
        made_for_kids=True,
        max_retry=5,
    )

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)

    assert isinstance(reup, ReupJob)
    assert reup.platform == "youtube"
    assert reup.account_id == "ch_alpha"
    assert reup.video_path == video.file_path
    assert reup.title == "Job title override"
    assert reup.description == "Job description"
    assert reup.tags == ["override", "tag"]
    assert reup.thumbnail_path == "/abs/thumb.png"
    assert reup.privacy == "unlisted"
    assert reup.schedule_time == ""
    assert reup.options == {
        "rights_confirmed": True,
        "category_id": "24",
        "made_for_kids": True,
    }
    assert reup.max_retries == 5


def test_reup_job_falls_back_to_video_title(tmp_path: Path) -> None:
    """Empty job.title falls back to video.title, then to filename stem."""
    video = _video(tmp_path, name="my_clip.mp4", title="Video title")
    job = UploadJob(video_id=video.video_id, channel_id="ch_01", title="")

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)

    assert reup.title == "Video title"


def test_reup_job_uses_filename_when_no_title(tmp_path: Path) -> None:
    video = _video(tmp_path, name="story_42.mp4", title="")
    video.title = ""
    job = UploadJob(video_id=video.video_id, channel_id="ch_01", title="")

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)

    assert reup.title == "story_42"


def test_reup_job_serialises_schedule_time(tmp_path: Path) -> None:
    """schedule_time -> ISO string (minutes precision) for downstream worker."""
    video = _video(tmp_path)
    when = datetime(2026, 7, 15, 9, 30)
    job = UploadJob(
        video_id=video.video_id,
        channel_id="ch_01",
        title=video.title,
        schedule_time=when,
        privacy="private",
    )

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)

    assert reup.schedule_time == "2026-07-15T09:30"
    assert reup.privacy == "private"


def test_reup_job_includes_category_and_kids_flag(tmp_path: Path) -> None:
    video = _video(tmp_path)
    job = UploadJob(
        video_id=video.video_id,
        channel_id="ch_01",
        title=video.title,
        category_id="22",
        made_for_kids=False,
    )

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)

    assert reup.options["category_id"] == "22"
    assert reup.options["made_for_kids"] is False
    assert reup.options["rights_confirmed"] is True


def test_reup_job_copies_tags_defensively(tmp_path: Path) -> None:
    """Mutating ReupJob.tags must not affect the source UploadJob.tags."""
    video = _video(tmp_path)
    job = UploadJob(
        video_id=video.video_id,
        channel_id="ch_01",
        title=video.title,
        tags=["a", "b"],
    )

    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(job, video)
    reup.tags.append("c")

    assert job.tags == ["a", "b"]


def test_build_queue_then_reup_job_round_trip(tmp_path: Path) -> None:
    """End-to-end: build_queue -> _reup_job_from_upload_job for a scheduled video."""
    from app.core.youtube_upload_manager import (
        ChannelStatus,
        ScheduleRule,
        YouTubeChannelConfig,
    )

    video = _video(tmp_path, name="news.mp4", title="Breaking news")
    video.description = "Full description"
    video.category_id = "25"
    video.made_for_kids = False
    channel = YouTubeChannelConfig(
        channel_id="ch_main",
        title="Main channel",
        status=ChannelStatus.READY,
        daily_post_limit=10,
    )
    plan = YouTubeUploadPlan([video], [channel])
    plan.assign_channel([video.video_id], "ch_main")
    schedule_at = datetime(2026, 8, 1, 10, 0)
    plan.apply_schedule([video.video_id], ScheduleRule.fixed_gap(schedule_at, gap_minutes=0))
    jobs = plan.build_queue()

    assert len(jobs) == 1
    reup = YouTubeUploadManagerWidget._reup_job_from_upload_job(jobs[0], video)

    assert reup.platform == "youtube"
    assert reup.account_id == "ch_main"
    assert reup.title == "Breaking news"
    assert reup.description == "Full description"
    assert reup.privacy == "private"  # forced by schedule
    assert reup.schedule_time == "2026-08-01T10:00"
    assert reup.options["category_id"] == "25"
    assert reup.options["made_for_kids"] is False
