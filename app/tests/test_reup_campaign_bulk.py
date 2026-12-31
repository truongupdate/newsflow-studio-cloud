from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core.accounts.account_manager import AccountManager
from app.core.database import AppDatabase
from app.core.reup.campaigns import (
    MetadataTemplate,
    ReupCampaign,
    ReupCampaignTarget,
    ReupVideoAsset,
    apply_metadata_template,
    video_asset_id,
    video_content_hash,
)
from app.core.reup.models import ReupJob, ReupStatus
from app.core.reup.preflight import ReupPreflightService
from app.core.reup.queue import ReupQueue
from app.core.reup.token_store import TokenVault
from app.core.services.ffmpeg_service import FfmpegService


def test_metadata_template_applies_bulk_variables():
    template = MetadataTemplate(
        name="Shorts",
        platform="youtube",
        title_template="{title} #shorts #{date}",
        description_template="Kênh: {channel}\nFile: {filename}",
        tag_template="review, {platform}, {index}",
        privacy="private",
    )

    rendered = apply_metadata_template(
        template,
        video={
            "path": "C:/videos/movie_clip.mp4",
            "title": "Cảnh phim hay",
            "duration": 61,
            "metadata": {"resolution": "1080x1920"},
        },
        platform="youtube",
        channel="Kenh Review",
        index=3,
    )

    assert rendered["title"].startswith("Cảnh phim hay #shorts")
    assert "Kenh Review" in rendered["description"]
    assert rendered["tags"] == ["review", "youtube", "3"]
    assert rendered["privacy"] == "private"


def test_reup_campaign_tables_roundtrip(tmp_path):
    database = AppDatabase(tmp_path / "bulk.sqlite")
    campaign = ReupCampaign(id="campaign_1", name="Bulk test", status="draft")
    video = ReupVideoAsset(
        id="video_1",
        campaign_id=campaign.id,
        path=str(tmp_path / "video.mp4"),
        title="Video 1",
        duration=12.0,
        size_bytes=1234,
        width=1080,
        height=1920,
    )
    target = ReupCampaignTarget(
        id="target_1",
        campaign_id=campaign.id,
        video_id=video.id,
        platform="youtube",
        account_id="channel_1",
        status="ready",
    )
    template = MetadataTemplate(id="template_1", name="Default", is_default=True)

    database.upsert_reup_campaign(campaign)
    database.upsert_reup_video(video)
    database.upsert_reup_campaign_target(target)
    database.save_metadata_template(template)

    assert database.get_reup_campaign("campaign_1")["name"] == "Bulk test"
    assert database.list_reup_videos("campaign_1")[0]["title"] == "Video 1"
    assert database.list_reup_campaign_targets("campaign_1")[0]["account_id"] == "channel_1"
    assert database.list_metadata_templates()[0]["name"] == "Default"


def test_reup_video_schema_stores_library_metadata(tmp_path):
    database = AppDatabase(tmp_path / "videos.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    asset = ReupVideoAsset(
        id=video_asset_id(str(video)),
        campaign_id="",
        path=str(video),
        title="Clip",
        duration=3.5,
        size_bytes=video.stat().st_size,
        width=1080,
        height=1920,
        status="OK",
        metadata={"ratio": "1080:1920", "resolution": "1080x1920", "codec": "h264", "video_hash": "hash_1"},
    )

    database.upsert_reup_video(asset)
    row = database.list_reup_videos(limit=1)[0]

    assert row["file_path"] == str(video)
    assert row["file_name"] == "clip.mp4"
    assert row["resolution"] == "1080x1920"
    assert row["codec"] == "h264"
    assert row["video_hash"] == "hash_1"


def test_preflight_detects_duplicate_history(generated_media, tmp_path):
    database = AppDatabase(tmp_path / "preflight.sqlite")
    video = generated_media.video("source.mp4", duration=1.0)
    digest = video_content_hash(str(video))
    database.add_uploaded_video_history(
        video_hash=digest,
        video_path=str(video),
        platform="youtube",
        account_id="legacy",
        remote_id="old",
        job_id="job_old",
        title="Old",
    )
    service = ReupPreflightService(
        database,
        ffmpeg=FfmpegService("ffmpeg", "ffprobe"),
        account_manager=AccountManager(database, legacy_vault=TokenVault(tmp_path / "accounts.json")),
    )

    result = service.check_job(
        ReupJob(
            platform="youtube",
            account_id="legacy",
            video_path=str(video),
            title="Title",
            options={"rights_confirmed": True},
        )
    )

    assert result.ok is True
    assert any(issue.code == "duplicate" for issue in result.warnings)


def test_preflight_blocks_account_daily_limit(generated_media, tmp_path):
    database = AppDatabase(tmp_path / "limit.sqlite")
    video = generated_media.video("limit.mp4", duration=1.0)
    database.upsert_social_account(
        {
            "id": "youtube:chan_limit",
            "platform": "youtube",
            "display_name": "Channel",
            "account_id": "chan_limit",
            "channel_id": "chan_limit",
            "status": "connected",
            "scopes": ["https://www.googleapis.com/auth/youtube.upload"],
            "metadata": {"can_post": True, "daily_limit": 1, "posted_today": 1},
        }
    )
    service = ReupPreflightService(
        database,
        ffmpeg=FfmpegService("ffmpeg", "ffprobe"),
        account_manager=AccountManager(database, legacy_vault=TokenVault(tmp_path / "accounts.json")),
    )

    result = service.check_job(
        ReupJob(
            platform="youtube",
            account_id="youtube:chan_limit",
            video_path=str(video),
            title="Title",
            options={"rights_confirmed": True},
        ),
        check_account=False,
    )

    assert result.ok is False
    assert any(issue.code == "daily_limit" for issue in result.errors)


def test_bulk_campaign_jobs_can_be_added_to_existing_queue(tmp_path):
    database = AppDatabase(tmp_path / "queue.sqlite")
    vault = TokenVault(tmp_path / "accounts.json")
    queue = ReupQueue(database, vault=vault)
    videos = []
    for index in range(2):
        path = tmp_path / f"video_{index}.mp4"
        path.write_bytes(b"video bytes")
        videos.append(path)

    campaign_id = "campaign_queue"
    job_ids = []
    for video_index, video in enumerate(videos):
        for platform, account_id in [("youtube", "yt_1"), ("tiktok", "tt_1")]:
            job_id = queue.add_job(
                ReupJob(
                    platform=platform,
                    account_id=account_id,
                    video_path=str(video),
                    title=f"Video {video_index}",
                    options={
                        "rights_confirmed": True,
                        "campaign_id": campaign_id,
                        "video_id": video_asset_id(str(video)),
                    },
                )
            )
            job_ids.append(job_id)

    rows = database.list_reup_jobs(limit=20)
    assert len(job_ids) == 4
    assert {row["status"] for row in rows} == {ReupStatus.PENDING.value}
    assert all(campaign_id in (row.get("options_json") or "") for row in rows)


def test_reup_job_bulk_columns_can_be_updated(tmp_path):
    database = AppDatabase(tmp_path / "job_columns.sqlite")
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    queue = ReupQueue(database, vault=TokenVault(tmp_path / "accounts.json"))
    job_id = queue.add_job(
        ReupJob(
            platform="youtube",
            account_id="yt",
            video_path=str(video),
            title="Title",
            options={"rights_confirmed": True},
        )
    )

    database.update_reup_job(
        job_id,
        campaign_id="campaign_1",
        video_id="video_1",
        channel_id="channel_1",
        processed_video_path=str(video),
        retry_count=2,
        remote_url="https://example.test/video",
        started_at=1.0,
        finished_at=2.0,
    )
    row = database.get_reup_job(job_id)

    assert row["campaign_id"] == "campaign_1"
    assert row["video_id"] == "video_1"
    assert row["channel_id"] == "channel_1"
    assert row["retry_count"] == 2
    assert row["remote_url"] == "https://example.test/video"


def test_reup_queue_pause_resume_state(tmp_path):
    database = AppDatabase(tmp_path / "pause.sqlite")
    queue = ReupQueue(database, vault=TokenVault(tmp_path / "accounts.json"))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    job_id = queue.add_job(
        ReupJob(
            platform="youtube",
            account_id="yt_1",
            video_path=str(video),
            title="Video",
            options={"rights_confirmed": True},
        )
    )

    queue.pause()
    assert queue.pause_event.is_set()
    queue.resume()
    assert not queue.pause_event.is_set()
    logs = "\n".join(row["message"] for row in database.list_reup_logs(job_id))
    assert "tạm dừng" in logs
    assert "tiếp tục" in logs


def test_legacy_uploaded_history_migration_adds_identity_hash_before_index(tmp_path):
    db_path = tmp_path / "legacy_uploaded_history.sqlite"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            """
            CREATE TABLE uploaded_video_history (
                id TEXT PRIMARY KEY,
                video_hash TEXT NOT NULL,
                video_path TEXT NOT NULL DEFAULT '',
                platform TEXT NOT NULL,
                account_id TEXT NOT NULL,
                remote_id TEXT NOT NULL DEFAULT '',
                remote_url TEXT NOT NULL DEFAULT '',
                publish_url TEXT NOT NULL DEFAULT '',
                campaign_id TEXT NOT NULL DEFAULT '',
                job_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                uploaded_at REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        connection.commit()
    finally:
        connection.close()

    database = AppDatabase(db_path)
    with database.connect() as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(uploaded_video_history)").fetchall()}
        indexes = {row["name"] for row in db.execute("PRAGMA index_list(uploaded_video_history)").fetchall()}

    assert "identity_hash" in columns
    assert "idx_uploaded_history_identity_lookup" in indexes
