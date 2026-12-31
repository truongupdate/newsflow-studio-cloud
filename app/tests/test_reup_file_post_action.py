from __future__ import annotations

from pathlib import Path

from app.core.database import AppDatabase
from app.core.reup.file_post_action import FilePostActionService
from app.core.reup.models import ReupJob, ReupStatus


def _job(tmp_path: Path, **overrides) -> ReupJob:
    video = tmp_path / f"{overrides.get('name', 'video')}.mp4"
    video.write_bytes(b"video")
    payload = {
        "platform": "youtube",
        "account_id": "channel_1",
        "video_path": str(video),
        "title": "title",
        "options": {"rights_confirmed": True, "post_upload_file_action": "move_done"},
        "status": ReupStatus.PUBLISHED.value,
    }
    payload.update(overrides)
    return ReupJob(**payload)


def test_file_action_processes_single_published_job(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    job = _job(tmp_path)
    db.upsert_reup_job(job)
    service = FilePostActionService(db)

    result = service.handle_after_publish(job)

    assert result.status == "done"
    assert not Path(job.video_path).exists()
    assert (tmp_path / "Done" / Path(job.video_path).name).exists()
    assert db.get_reup_job(job.id)["file_action"] == "move_done:done"


def test_file_action_waits_for_all_related_jobs(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    video = tmp_path / "shared.mp4"
    video.write_bytes(b"video")
    first = ReupJob(
        platform="youtube",
        account_id="a",
        video_path=str(video),
        title="one",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": True},
        status=ReupStatus.PUBLISHED.value,
    )
    second = ReupJob(
        platform="youtube",
        account_id="b",
        video_path=str(video),
        title="two",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": True},
        status=ReupStatus.PENDING.value,
    )
    db.upsert_reup_job(first)
    db.upsert_reup_job(second)
    service = FilePostActionService(db)

    result = service.handle_after_publish(first)

    assert result.status == "pending"
    assert video.exists()


def test_file_action_multi_channel_always_waits_until_all_published(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    video = tmp_path / "shared_wait.mp4"
    video.write_bytes(b"video")
    first = ReupJob(
        platform="youtube",
        account_id="a",
        video_path=str(video),
        title="one",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": False},
        status=ReupStatus.PUBLISHED.value,
    )
    second = ReupJob(
        platform="youtube",
        account_id="b",
        video_path=str(video),
        title="two",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": False},
        status=ReupStatus.PENDING.value,
    )
    db.upsert_reup_job(first)
    db.upsert_reup_job(second)
    service = FilePostActionService(db)

    result = service.handle_after_publish(first)

    assert result.status == "pending"
    assert video.exists()


def test_file_action_skips_when_any_related_job_failed(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    video = tmp_path / "shared.mp4"
    video.write_bytes(b"video")
    first = ReupJob(
        platform="youtube",
        account_id="a",
        video_path=str(video),
        title="one",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": True},
        status=ReupStatus.PUBLISHED.value,
    )
    second = ReupJob(
        platform="youtube",
        account_id="b",
        video_path=str(video),
        title="two",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_wait_all": True},
        status=ReupStatus.FAILED.value,
    )
    db.upsert_reup_job(first)
    db.upsert_reup_job(second)
    service = FilePostActionService(db)

    result = service.handle_after_publish(first)

    assert result.status == "skipped"
    assert video.exists()


def test_file_action_writes_upload_log_with_channels_and_remote_urls(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    video = tmp_path / "log_me.mp4"
    video.write_bytes(b"video")
    job = ReupJob(
        platform="youtube",
        account_id="channel_1",
        video_path=str(video),
        title="title",
        publish_url="https://example.test/video",
        options={"rights_confirmed": True, "post_upload_file_action": "move_done", "post_upload_write_log": True},
        status=ReupStatus.PUBLISHED.value,
    )
    db.upsert_reup_job(job)
    service = FilePostActionService(db)

    result = service.handle_after_publish(job)

    assert result.status == "done"
    log_path = tmp_path / "log_me.upload.txt"
    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    assert "channels=channel_1" in content
    assert "remote_urls=" in content
    assert "action=move_done" in content


def test_file_action_requires_confirm_before_permanent_delete(tmp_path):
    db = AppDatabase(tmp_path / "db.sqlite")
    video = tmp_path / "delete_me.mp4"
    video.write_bytes(b"video")
    job = ReupJob(
        platform="youtube",
        account_id="channel_1",
        video_path=str(video),
        title="title",
        options={
            "rights_confirmed": True,
            "post_upload_file_action": "delete",
            "post_upload_require_confirm": True,
            "post_upload_delete_confirmed": False,
        },
        status=ReupStatus.PUBLISHED.value,
    )
    db.upsert_reup_job(job)
    service = FilePostActionService(db)

    result = service.handle_after_publish(job)

    assert result.status == "skipped"
    assert video.exists()
