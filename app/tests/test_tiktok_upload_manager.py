from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.tiktok_upload_manager import (
    AccountStatus,
    JobStatus,
    ScheduleRule,
    TikTokAccountConfig,
    TikTokPreflight,
    TikTokUploadPlan,
    UploadJob,
    VideoItem,
    verify_before_upload,
)


def _video(tmp_path: Path, name: str, *, caption: str = "caption", hashtags: list[str] | None = None) -> VideoItem:
    path = tmp_path / name
    path.write_bytes(b"video")
    return VideoItem.from_path(
        path,
        video_id=f"vid_{path.stem}",
        caption=caption,
        hashtags=hashtags or ["news"],
        privacy="public",
    )


def _account(
    account_id: str,
    *,
    username: str = "",
    status: AccountStatus = AccountStatus.READY,
    daily_post_limit: int = 10,
    posted_today: int = 0,
    min_gap_minutes: int = 0,
) -> TikTokAccountConfig:
    return TikTokAccountConfig(
        account_id=account_id,
        username=username or account_id,
        status=status,
        daily_post_limit=daily_post_limit,
        posted_today=posted_today,
        min_gap_minutes=min_gap_minutes,
    )


def test_assign_one_ready_account_to_many_videos(tmp_path: Path) -> None:
    videos = [_video(tmp_path, "one.mp4"), _video(tmp_path, "two.mp4")]
    plan = TikTokUploadPlan(videos, [_account("acc_01")])

    changed = plan.assign_account([video.video_id for video in videos], "acc_01")

    assert changed == 2
    assert [video.assigned_account_id for video in plan.videos] == ["acc_01", "acc_01"]


def test_assign_rejects_non_ready_account(tmp_path: Path) -> None:
    video = _video(tmp_path, "one.mp4")
    plan = TikTokUploadPlan([video], [_account("acc_bad", status=AccountStatus.NEED_LOGIN)])

    with pytest.raises(ValueError, match="not Ready"):
        plan.assign_account([video.video_id], "acc_bad")

    assert plan.videos[0].assigned_account_id == ""


def test_bulk_account_assignment_modes(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"video_{index}.mp4") for index in range(1, 7)]
    accounts = [_account("acc_01"), _account("acc_02"), _account("acc_03")]
    plan = TikTokUploadPlan(videos, accounts)

    plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="block")
    assert [v.assigned_account_id for v in plan.videos] == ["acc_01", "acc_01", "acc_02", "acc_02", "acc_03", "acc_03"]

    plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="round_robin")
    assert [v.assigned_account_id for v in plan.videos] == ["acc_01", "acc_02", "acc_03", "acc_01", "acc_02", "acc_03"]

    plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="random", seed=11)
    first = [v.assigned_account_id for v in plan.videos]
    plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="random", seed=11)
    assert [v.assigned_account_id for v in plan.videos] == first

def test_block_assignment_respects_account_daily_capacity(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"video_{index}.mp4") for index in range(1, 7)]
    accounts = [
        _account("acc_01", daily_post_limit=2, posted_today=1),
        _account("acc_02", daily_post_limit=10, posted_today=0),
    ]
    plan = TikTokUploadPlan(videos, accounts)

    changed = plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="block")

    assert changed == 4
    assert [v.assigned_account_id for v in plan.videos] == ["acc_01", "", "", "acc_02", "acc_02", "acc_02"]
    assert plan.videos[1].last_error == "No Ready account capacity remains."


def test_filename_assignment_uses_account_id_or_username(tmp_path: Path) -> None:
    videos = [_video(tmp_path, "acc01_clip.mp4"), _video(tmp_path, "daily_acc_02.mp4")]
    accounts = [_account("acc_01", username="acc01"), _account("acc_02", username="other")]
    plan = TikTokUploadPlan(videos, accounts)

    changed = plan.assign_accounts([v.video_id for v in videos], [a.account_id for a in accounts], mode="filename")

    assert changed == 2
    assert [v.assigned_account_id for v in plan.videos] == ["acc_01", "acc_02"]


def test_build_queue_snapshots_video_metadata(tmp_path: Path) -> None:
    start = datetime(2026, 6, 8, 20, 0)
    video = _video(tmp_path, "one.mp4", caption="first caption", hashtags=["news", "hot"])
    plan = TikTokUploadPlan([video], [_account("acc_01")], now_provider=lambda: datetime(2026, 6, 8, 8, 0))
    plan.assign_account([video.video_id], "acc_01")
    plan.apply_schedule([video.video_id], ScheduleRule.fixed_gap(start, gap_minutes=10))

    jobs = plan.build_queue()
    video.caption = "changed later"

    assert len(jobs) == 1
    assert jobs[0].video_id == video.video_id
    assert jobs[0].account_id == "acc_01"
    assert jobs[0].caption == "first caption"
    assert jobs[0].hashtags == ["news", "hot"]
    assert jobs[0].schedule_time == start
    assert jobs[0].status is JobStatus.SCHEDULED


def test_fanout_same_video_to_multiple_tiktok_accounts(tmp_path: Path) -> None:
    video = _video(tmp_path, "same-video.mp4")
    plan = TikTokUploadPlan(
        [video],
        [_account("acc_01"), _account("acc_02"), _account("acc_03")],
    )

    changed = plan.fanout_videos_to_accounts(
        [video.video_id],
        ["acc_01", "acc_02", "acc_03"],
    )
    jobs = plan.build_queue()

    assert changed == 3
    assert len(plan.videos) == 3
    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["acc_01", "acc_02", "acc_03"]
    assert [plan.video_by_id[job.video_id].file_path for job in jobs] == [video.file_path] * 3

    second = plan.fanout_videos_to_accounts(
        [row.video_id for row in plan.videos],
        ["acc_01", "acc_02", "acc_03"],
    )
    assert second == 3
    assert len(plan.videos) == 3


def test_scan_folder_skips_temporary_render_files(tmp_path: Path) -> None:
    (tmp_path / "final_20260618_004206.mp4").write_bytes(b"video")
    (tmp_path / "video_123_1080x1920.tmp.abc123.mp4").write_bytes(b"partial")
    (tmp_path / "video_123_1080x1920TEMP_MPY_wvf_snd.mp4").write_bytes(b"partial")
    (tmp_path / "download.mp4.part").write_bytes(b"partial")

    scanned = TikTokUploadPlan().scan_folder(tmp_path)

    assert [video.file_name for video in scanned] == ["final_20260618_004206.mp4"]


def test_build_queue_marks_invalid_rows_without_creating_jobs(tmp_path: Path) -> None:
    video = _video(tmp_path, "missing_account.mp4")
    plan = TikTokUploadPlan([video], [_account("acc_01")])

    jobs = plan.build_queue()

    assert jobs == []
    assert "account" in plan.videos[0].last_error.lower()


def test_fixed_gap_and_random_range_schedule(tmp_path: Path) -> None:
    videos = [_video(tmp_path, f"video_{index}.mp4") for index in range(3)]
    plan = TikTokUploadPlan(videos, [_account("acc_01")], now_provider=lambda: datetime(2026, 6, 8, 8, 0))
    ids = [v.video_id for v in videos]
    start = datetime(2026, 6, 8, 20, 0)

    plan.apply_schedule(ids, ScheduleRule.fixed_gap(start, gap_minutes=15))
    assert [v.schedule_time for v in plan.videos] == [start, start + timedelta(minutes=15), start + timedelta(minutes=30)]

    plan.apply_schedule(ids, ScheduleRule.random_range(start, start + timedelta(hours=2), min_gap_minutes=20, seed=5))
    first = [v.schedule_time for v in plan.videos]
    plan.apply_schedule(ids, ScheduleRule.random_range(start, start + timedelta(hours=2), min_gap_minutes=20, seed=5))
    assert [v.schedule_time for v in plan.videos] == first
    assert all(first[index + 1] - first[index] >= timedelta(minutes=20) for index in range(len(first) - 1))


def test_preflight_reports_mapping_file_and_schedule_errors(tmp_path: Path) -> None:
    now = datetime(2026, 6, 8, 8, 0)
    video = _video(tmp_path, "one.mp4")
    missing = VideoItem.from_path(tmp_path / "missing.mp4", video_id="vid_missing")
    accounts = [
        _account("acc_01", daily_post_limit=1, posted_today=1),
        _account("acc_bad", status=AccountStatus.DISABLED),
    ]
    jobs = [
        UploadJob(job_id="job_1", video_id=video.video_id, account_id="acc_01", schedule_time=now + timedelta(hours=1)),
        UploadJob(job_id="job_2", video_id=missing.video_id, account_id="acc_bad", schedule_time=now - timedelta(hours=1)),
        UploadJob(job_id="job_3", video_id="unknown", account_id="missing", schedule_time=now + timedelta(hours=1)),
    ]

    result = TikTokPreflight(now_provider=lambda: now).validate([video, missing], accounts, jobs)

    assert not result.ok
    codes = {issue.code for issue in result.issues}
    assert {"daily_limit", "missing_file", "account_not_ready", "past_schedule", "missing_video", "missing_account"} <= codes
    assert "job_1" in result.summary


def test_verify_before_upload_blocks_wrong_mapping_and_missing_file(tmp_path: Path) -> None:
    video = _video(tmp_path, "one.mp4")
    account = _account("acc_01")
    video.assigned_account_id = account.account_id
    wrong_account_job = UploadJob(job_id="job_1", video_id=video.video_id, account_id="acc_02")

    wrong = verify_before_upload(wrong_account_job, video, account)

    assert not wrong.ok
    assert "account_id" in wrong.message
    assert "[VERIFY BEFORE UPLOAD]" in wrong.log_text

    missing_video = VideoItem.from_path(tmp_path / "missing.mp4", video_id="vid_missing")
    missing_video.assigned_account_id = account.account_id
    missing_job = UploadJob(job_id="job_2", video_id=missing_video.video_id, account_id=account.account_id)
    missing = verify_before_upload(missing_job, missing_video, account)
    assert not missing.ok
    assert "file" in missing.message.lower()

def test_verify_before_upload_blocks_video_account_mapping_mismatch(tmp_path: Path) -> None:
    video = _video(tmp_path, "one.mp4")
    video.assigned_account_id = "acc_02"
    account = _account("acc_01")
    job = UploadJob(job_id="job_1", video_id=video.video_id, account_id="acc_01")

    result = verify_before_upload(job, video, account)

    assert not result.ok
    assert "assigned_account_id" in result.message

def test_preflight_reports_video_account_mapping_mismatch(tmp_path: Path) -> None:
    now = datetime(2026, 6, 8, 8, 0)
    video = _video(tmp_path, "one.mp4")
    video.assigned_account_id = "acc_02"
    account = _account("acc_01")
    job = UploadJob(job_id="job_1", video_id=video.video_id, account_id="acc_01", schedule_time=now)

    result = TikTokPreflight(now_provider=lambda: now).validate([video], [account], [job])

    assert not result.ok
    assert "mapping_mismatch" in {issue.code for issue in result.issues}
