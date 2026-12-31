from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.core.reup.upload_queue import JobStorage, JobUpload, QueueManager


def _job(tmp_path, *, account_id: str = "channel_1", title: str = "Video", status: str = "pending") -> JobUpload:
    video = tmp_path / f"{title.lower().replace(' ', '_')}.mp4"
    video.write_bytes(b"video")
    return JobUpload(
        video_path=str(video),
        platform="youtube",
        account_id=account_id,
        title=title,
        description="Desc",
        tags=["tag1", "#tag2"],
        thumbnail_path="",
        schedule_time=None,
        privacy="private",
        status=status,
    )


def _manager(tmp_path, **kwargs) -> QueueManager:
    storage = JobStorage(tmp_path / "jobs.json")
    return QueueManager(
        storage,
        auto_save_path=tmp_path / "queue_snapshot.json",
        auto_save_enabled=False,
        **kwargs,
    )


def test_queue_manager_adds_and_removes_job(tmp_path):
    manager = _manager(tmp_path)
    job = _job(tmp_path, title="Add Remove")

    job_id = manager.add_job(job)

    assert job_id == job.job_id
    assert manager.get_jobs({"status": "pending"})[0].job_id == job_id
    assert manager.remove_job(job_id) is True
    assert manager.get_jobs({}) == []
    assert JobStorage(tmp_path / "jobs.json").load_jobs() == []


def test_queue_manager_pause_resume_stop_flags(tmp_path):
    manager = _manager(tmp_path)

    manager.pause_queue()
    assert manager.is_paused is True
    assert manager.claim_next_jobs() == []

    manager.resume_queue()
    assert manager.is_paused is False
    assert manager.is_stopped is False

    manager.stop_queue()
    assert manager.is_stopped is True
    assert manager.claim_next_jobs() == []


def test_queue_manager_enforces_concurrent_limits(tmp_path):
    manager = _manager(tmp_path, max_concurrent_jobs=2, max_concurrent_per_channel=1)
    first = _job(tmp_path, account_id="channel_1", title="First")
    second_same_channel = _job(tmp_path, account_id="channel_1", title="Second")
    third_other_channel = _job(tmp_path, account_id="channel_2", title="Third")
    fourth_other_channel = _job(tmp_path, account_id="channel_3", title="Fourth")
    for job in (first, second_same_channel, third_other_channel, fourth_other_channel):
        manager.add_job(job)

    manager.update_status(first.job_id, "uploading", progress=10)
    with pytest.raises(RuntimeError, match="account/channel"):
        manager.update_status(second_same_channel.job_id, "uploading")

    manager.update_status(third_other_channel.job_id, "uploading", progress=20)
    with pytest.raises(RuntimeError, match="concurrent job"):
        manager.update_status(fourth_other_channel.job_id, "uploading")

    running = manager.get_jobs({"status": "uploading"})
    assert {job.job_id for job in running} == {first.job_id, third_other_channel.job_id}


def test_queue_manager_restores_after_restart(tmp_path):
    scheduled_at = datetime(2026, 5, 2, 9, 30, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    first = _manager(
        tmp_path, now_provider=lambda _tz: datetime(2026, 5, 1, 9, 30, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    )
    job = _job(tmp_path, account_id="channel_restore", title="Restore")
    job.schedule_time = scheduled_at
    job.status = "scheduled"
    job.privacy = "public"
    first.add_job(job)
    first.auto_save()

    second = _manager(tmp_path)
    restored = second.restore_queue()

    assert len(restored) == 1
    restored_job = restored[0]
    assert restored_job.job_id == job.job_id
    assert restored_job.status == "scheduled"
    assert restored_job.privacy == "public"
    assert restored_job.schedule_time == scheduled_at
    assert second.get_jobs({"account_id": "channel_restore"})[0].title == "Restore"


def test_job_storage_queries_status_account_and_date_range(tmp_path):
    storage = JobStorage(tmp_path / "jobs.json")
    old_job = _job(tmp_path, account_id="a", title="Old")
    new_job = _job(tmp_path, account_id="b", title="New")
    old_job.created_at = datetime(2026, 5, 1, 8, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    new_job.created_at = datetime(2026, 5, 2, 8, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    new_job.status = "failed"
    storage.save_job(old_job)
    storage.save_job(new_job)

    assert [job.job_id for job in storage.query({"status": "failed"})] == [new_job.job_id]
    assert [job.job_id for job in storage.query({"account_id": "a"})] == [old_job.job_id]
    assert [job.job_id for job in storage.query({"date_from": "2026-05-02T00:00:00+07:00"})] == [new_job.job_id]
