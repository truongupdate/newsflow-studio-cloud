from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.youtube_upload_manager import (
    ChannelStatus,
    ScheduleRule,
    UploadJob,
    VideoItem,
    YouTubeChannelConfig,
    YouTubeUploadPlan,
    normalize_privacy,
    normalize_tags,
    verify_before_upload,
)


def _video(tmp_path: Path, name: str, *, title: str = "", tags: list[str] | None = None, privacy: str = "public") -> VideoItem:
    path = tmp_path / name
    path.write_bytes(b"video")
    return VideoItem.from_path(
        path,
        video_id=f"vid_{path.stem}",
        title=title or path.stem,
        tags=tags or ["news"],
        privacy=privacy,
    )


def _channel(
    channel_id: str,
    *,
    title: str = "",
    status: ChannelStatus = ChannelStatus.READY,
    daily_post_limit: int = 10,
    posted_today: int = 0,
    min_gap_minutes: int = 0,
) -> YouTubeChannelConfig:
    return YouTubeChannelConfig(
        channel_id=channel_id,
        title=title or channel_id,
        status=status,
        daily_post_limit=daily_post_limit,
        posted_today=posted_today,
        min_gap_minutes=min_gap_minutes,
    )


def test_assign_one_ready_channel_to_many_videos(tmp_path: Path) -> None:
    videos = [_video(tmp_path, "one.mp4"), _video(tmp_path, "two.mp4")]
    plan = YouTubeUploadPlan(videos, [_channel("ch_01")])

    changed = plan.assign_channel([video.video_id for video in videos], "ch_01")

    assert changed == 2
    assert [video.assigned_channel_id for video in plan.videos] == ["ch_01", "ch_01"]


def test_assign_channel_rejects_non_ready(tmp_path: Path) -> None:
    videos = [_video(tmp_path, "one.mp4")]
    plan = YouTubeUploadPlan(videos, [_channel("ch_bad", status=ChannelStatus.NEED_LOGIN)])

    with pytest.raises(ValueError):
        plan.assign_channel([videos[0].video_id], "ch_bad")


def test_round_robin_assignment_respects_capacity(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"v{i}.mp4") for i in range(4)]
    channels = [_channel("ch_01", daily_post_limit=2), _channel("ch_02", daily_post_limit=2)]
    plan = YouTubeUploadPlan(videos, channels)

    changed = plan.assign_channels([v.video_id for v in videos], ["ch_01", "ch_02"], mode="round_robin")

    assert changed == 4
    assert [v.assigned_channel_id for v in plan.videos] == ["ch_01", "ch_02", "ch_01", "ch_02"]


def test_fixed_gap_schedule_forces_private(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"v{i}.mp4", privacy="public") for i in range(3)]
    plan = YouTubeUploadPlan(videos, [_channel("ch_01")])
    plan.assign_channel([v.video_id for v in videos], "ch_01")
    start = datetime.now() + timedelta(days=1)

    changed = plan.apply_schedule([v.video_id for v in videos], ScheduleRule.fixed_gap(start, gap_minutes=10))

    assert changed == 3
    assert [v.privacy for v in plan.videos] == ["private", "private", "private"]
    assert plan.videos[1].schedule_time == start + timedelta(minutes=10)


def test_build_queue_and_dry_run_ok(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"v{i}.mp4") for i in range(2)]
    channels = [_channel("ch_01"), _channel("ch_02")]
    plan = YouTubeUploadPlan(videos, channels)
    plan.assign_channels([v.video_id for v in videos], ["ch_01", "ch_02"], mode="round_robin")
    start = datetime.now() + timedelta(days=1)
    plan.apply_schedule([v.video_id for v in videos], ScheduleRule.fixed_gap(start, gap_minutes=30))

    jobs = plan.build_queue()
    result = plan.dry_run()

    assert len(jobs) == 2
    assert all(job.privacy == "private" for job in jobs)
    assert result.ok, result.summary


def test_scan_folder_skips_temporary_render_files(tmp_path: Path) -> None:
    (tmp_path / "final_20260618_004206.mp4").write_bytes(b"video")
    (tmp_path / "video_123_1080x1920.tmp.abc123.mp4").write_bytes(b"partial")
    (tmp_path / "video_123_1080x1920TEMP_MPY_wvf_snd.mp4").write_bytes(b"partial")
    (tmp_path / "download.mp4.part").write_bytes(b"partial")

    scanned = YouTubeUploadPlan().scan_folder(tmp_path)

    assert [video.file_name for video in scanned] == ["final_20260618_004206.mp4"]


def test_build_queue_requires_title(tmp_path: Path) -> None:
    video = _video(tmp_path, "v.mp4")
    video.title = ""
    plan = YouTubeUploadPlan([video], [_channel("ch_01")])
    plan.assign_channel([video.video_id], "ch_01")

    jobs = plan.build_queue()

    assert jobs == []
    assert plan.videos[0].last_error == "Title is required."


def test_dry_run_flags_daily_limit(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"v{i}.mp4") for i in range(3)]
    channels = [_channel("ch_01", daily_post_limit=2)]
    plan = YouTubeUploadPlan(videos, channels)
    for video in videos:
        video.assigned_channel_id = "ch_01"
    jobs = [
        UploadJob(video_id=video.video_id, channel_id="ch_01", title=video.title)
        for video in videos
    ]
    plan.jobs = jobs

    result = plan.dry_run()

    assert not result.ok
    assert any(issue.code == "daily_limit" for issue in result.issues)


def test_verify_before_upload_detects_mismatch(tmp_path: Path) -> None:
    video = _video(tmp_path, "v.mp4")
    video.assigned_channel_id = "ch_01"
    channel = _channel("ch_01")
    job = UploadJob(video_id=video.video_id, channel_id="ch_02", title=video.title)

    result = verify_before_upload(job, video, channel)

    assert not result.ok
    assert "does not match" in result.message


def test_normalize_helpers() -> None:
    assert normalize_tags(["#a", "b, c", "a"]) == ["a", "b", "c"]
    assert normalize_privacy("PUBLIC") == "public"
    assert normalize_privacy("friends") == "unlisted"
    assert normalize_privacy("weird") == "private"
