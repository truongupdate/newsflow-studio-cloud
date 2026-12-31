from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.reup.campaigns import video_content_hash, video_identity_hash
from app.core.reup.models import ReupJob, ReupStatus
from app.core.reup.queue import ReupQueue
from app.core.reup.uploaders import ReupAuthError, ReupPermanentUploadError, ReupUploadError
from app.ui.reup_tab import ReupTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _shutdown_reup_tabs(monkeypatch):
    """Track and shut down every ReupTab built during a test.

    ReupTab.__init__ starts a 30s ``schedule_timer`` parented to the persistent
    QApplication. Tests rarely call ``tab.shutdown()``, so these timers leak and
    keep firing ``_run_due_scheduled_jobs``/``refresh_all`` during *later* tests,
    corrupting query-count assertions (flaky failures). Auto-shutting them down
    after each test stops the leak at the source.
    """
    created: list[ReupTab] = []
    original_init = ReupTab.__init__

    def tracking_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(ReupTab, "__init__", tracking_init)
    yield
    for tab in created:
        try:
            tab.shutdown()
        except Exception:
            pass


@pytest.fixture
def db(tmp_path):
    return AppDatabase(tmp_path / "reup_test.sqlite")


def _video(tmp_path: Path, name: str = "video.mp4", size: int = 16) -> str:
    path = tmp_path / name
    path.write_bytes(b"0" * size)
    return str(path)


def _job(tmp_path: Path, platform: str = "youtube", **overrides) -> ReupJob:
    payload = {
        "platform": platform,
        "account_id": "default",
        "video_path": _video(tmp_path, f"{platform}.mp4"),
        "title": f"{platform} title",
        "description": "desc",
        "tags": ["tag"],
        "privacy": "private",
        "options": {"rights_confirmed": True},
        "max_retries": 0,
    }
    payload.update(overrides)
    return ReupJob(**payload)


def _prepare_youtube_accounts(pane, account_ids: tuple[str, ...] = ("channel_a", "channel_b")) -> None:
    for account_id in account_ids:
        pane.vault.save_account(
            "youtube",
            account_id,
            {
                "access_token": f"token_{account_id}",
                "refresh_token": f"refresh_{account_id}",
                "display_name": account_id,
            },
        )
    pane.refresh_accounts()
    pane._refresh_bulk_channels()


def _check_bulk_channels(pane, account_ids: set[str]) -> None:
    for row in range(pane.bulk_channel_list.count()):
        item = pane.bulk_channel_list.item(row)
        account_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        item.setCheckState(Qt.CheckState.Checked if account_id in account_ids else Qt.CheckState.Unchecked)


def _add_bulk_videos(pane, *paths: str) -> None:
    from PySide6.QtWidgets import QListWidgetItem

    pane.bulk_video_list.clear()
    for path in paths:
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.ItemDataRole.UserRole, path)
        pane.bulk_video_list.addItem(item)


def _set_distribution_mode(pane, value: str) -> None:
    for button in pane.distribution_group.buttons():
        if str(button.property("distribution") or "") == value:
            button.setChecked(True)
            return
    raise AssertionError(f"missing distribution mode: {value}")


def test_reup_ui_switching_tabs_keeps_entered_data(qapp, db):
    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    tiktok = tab.panes[1]

    ytb.title_input.setText("Không mất title")
    ytb.description_input.setPlainText("Không mất mô tả")
    tab.tabs.setCurrentWidget(tiktok)
    qapp.processEvents()
    tab.tabs.setCurrentWidget(ytb)
    qapp.processEvents()

    assert ytb.title_input.text() == "Không mất title"
    assert ytb.description_input.toPlainText() == "Không mất mô tả"


def test_reup_youtube_build_upload_jobs_for_all_4_modes(qapp, db, tmp_path):
    from PySide6.QtWidgets import QListWidgetItem

    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    _prepare_youtube_accounts(ytb)

    video_one = _video(tmp_path, "one.mp4")
    video_two = _video(tmp_path, "two.mp4")
    video_three = _video(tmp_path, "three.mp4")
    ytb.title_input.setText("Bulk title")
    ytb.description_input.setPlainText("Bulk description")
    ytb.tags_input.setText("tag1, tag2")
    ytb.rights_confirmed.setChecked(True)

    account_index = ytb.account.findData("channel_a")
    assert account_index >= 0
    ytb.account.setCurrentIndex(account_index)
    qapp.processEvents()

    ytb.set_video_path(video_one)
    jobs = ytb.build_upload_jobs()
    assert len(jobs) == 1
    assert jobs[0].video_path == video_one
    assert jobs[0].account_id == "channel_a"
    assert jobs[0].platform == "youtube"

    ytb.youtube_upload_modes["many_videos_one_channel"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.bulk_video_list.clear()
    for path in (video_one, video_two):
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.ItemDataRole.UserRole, path)
        ytb.bulk_video_list.addItem(item)
    jobs = ytb.build_upload_jobs()
    assert len(jobs) == 2
    assert {job.video_path for job in jobs} == {video_one, video_two}
    assert {job.account_id for job in jobs} == {"channel_a"}

    ytb.youtube_upload_modes["one_video_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.mapping_table.setRowCount(0)
    _check_bulk_channels(ytb, {"channel_a", "channel_b"})
    ytb.set_video_path(video_one)
    ytb._add_mapping_rows()
    jobs = ytb.build_upload_jobs()
    assert len(jobs) == 2
    assert {job.video_path for job in jobs} == {video_one}
    assert {job.account_id for job in jobs} == {"channel_a", "channel_b"}

    ytb.youtube_upload_modes["many_videos_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.mapping_table.setRowCount(0)
    ytb.bulk_video_list.clear()
    for path in (video_one, video_two, video_three):
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.ItemDataRole.UserRole, path)
        ytb.bulk_video_list.addItem(item)
    _check_bulk_channels(ytb, {"channel_a", "channel_b"})
    ytb._add_mapping_rows()
    jobs = ytb.build_upload_jobs()
    assert len(jobs) == 6
    assert {job.account_id for job in jobs} == {"channel_a", "channel_b"}
    assert {job.video_path for job in jobs} == {video_one, video_two, video_three}


def test_reup_youtube_one_video_many_channels_shows_oauth_state_and_blocks_unverified(qapp, db, tmp_path):
    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    _prepare_youtube_accounts(ytb, ("channel_ok",))
    ytb.vault.save_account("youtube", "channel_bad", {"display_name": "channel_bad"})
    ytb._refresh_bulk_channels()

    labels = [ytb.bulk_channel_list.item(row).text() for row in range(ytb.bulk_channel_list.count())]
    assert any("✓ xác thực" in label and "channel_ok" in label for label in labels)
    assert any("✗ chưa" in label and "channel_bad" in label for label in labels)

    ytb.youtube_upload_modes["one_video_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.set_video_path(_video(tmp_path, "single.mp4"))
    ytb.rights_confirmed.setChecked(True)

    _check_bulk_channels(ytb, {"channel_bad"})
    ytb.mapping_table.setRowCount(0)
    ytb._add_mapping_rows()

    with pytest.raises(ValueError, match="OAuth"):
        ytb.build_upload_jobs()


def test_reup_youtube_many_videos_many_channels_supports_distribution_modes(qapp, db, tmp_path):
    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    _prepare_youtube_accounts(ytb)
    ytb.youtube_upload_modes["many_videos_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.rights_confirmed.setChecked(True)

    root_one = _video(tmp_path, "root_one.mp4")
    root_two = _video(tmp_path, "root_two.mp4")
    root_three = _video(tmp_path, "root_three.mp4")
    _add_bulk_videos(ytb, root_one, root_two, root_three)
    _check_bulk_channels(ytb, {"channel_a", "channel_b"})

    _set_distribution_mode(ytb, "round_robin")
    ytb.mapping_table.setRowCount(0)
    ytb._add_mapping_rows()
    assert ytb.mapping_table.rowCount() == 3
    assert str(ytb.mapping_table.item(0, 2).data(Qt.ItemDataRole.UserRole)) == "channel_a"
    assert str(ytb.mapping_table.item(1, 2).data(Qt.ItemDataRole.UserRole)) == "channel_b"
    assert str(ytb.mapping_table.item(2, 2).data(Qt.ItemDataRole.UserRole)) == "channel_a"

    _set_distribution_mode(ytb, "random")
    ytb.mapping_table.setRowCount(0)
    ytb._add_mapping_rows()
    assert ytb.mapping_table.rowCount() == 2
    assert {
        str(ytb.mapping_table.item(row, 2).data(Qt.ItemDataRole.UserRole))
        for row in range(ytb.mapping_table.rowCount())
    } == {"channel_a", "channel_b"}
    assert {
        str(ytb.mapping_table.item(row, 1).data(Qt.ItemDataRole.UserRole))
        for row in range(ytb.mapping_table.rowCount())
    }.issubset({root_one, root_two, root_three})

    channel_a_dir = tmp_path / "channel_a"
    channel_b_dir = tmp_path / "channel_b"
    channel_a_dir.mkdir()
    channel_b_dir.mkdir()
    folder_a = _video(channel_a_dir, "clip_a.mp4")
    folder_b = _video(channel_b_dir, "clip_b.mp4")
    _add_bulk_videos(ytb, folder_a, folder_b)
    _set_distribution_mode(ytb, "folder_per_channel")
    ytb.mapping_table.setRowCount(0)
    ytb._add_mapping_rows()
    assert ytb.mapping_table.rowCount() == 2
    pairs = {
        (
            str(ytb.mapping_table.item(row, 1).data(Qt.ItemDataRole.UserRole)),
            str(ytb.mapping_table.item(row, 2).data(Qt.ItemDataRole.UserRole)),
        )
        for row in range(ytb.mapping_table.rowCount())
    }
    assert pairs == {(folder_a, "channel_a"), (folder_b, "channel_b")}


def test_reup_youtube_mapping_filters_and_reupload_published_job(qapp, db, tmp_path):
    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    _prepare_youtube_accounts(ytb)
    ytb.youtube_upload_modes["many_videos_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    ytb.rights_confirmed.setChecked(True)

    video_one = _video(tmp_path, "alpha.mp4")
    video_two = _video(tmp_path, "beta.mp4")
    _add_bulk_videos(ytb, video_one, video_two)
    _check_bulk_channels(ytb, {"channel_a"})
    _set_distribution_mode(ytb, "all_channels")
    ytb.mapping_table.setRowCount(0)
    ytb._add_mapping_rows()
    # Use dynamic future dates so the test does not rot once these days pass.
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    day_one = (datetime.now(tz) + timedelta(days=30)).date()
    day_two = day_one + timedelta(days=1)
    ytb.mapping_table.item(0, 9).setText(f"{day_one.isoformat()}T08:00:00+07:00")
    ytb.mapping_table.item(1, 9).setText(f"{day_two.isoformat()}T09:00:00+07:00")
    ytb._refresh_mapping_filter_options()

    channel_index = ytb.mapping_channel_filter.findData("channel_a")
    assert channel_index >= 0
    video_index = ytb.mapping_video_filter.findData(video_one)
    assert video_index >= 0
    date_index = ytb.mapping_date_filter.findData(day_one.isoformat())
    assert date_index >= 0

    ytb.mapping_video_filter.setCurrentIndex(video_index)
    ytb._apply_mapping_filter()
    assert ytb.mapping_table.isRowHidden(0) is False
    assert ytb.mapping_table.isRowHidden(1) is True

    ytb.mapping_video_filter.setCurrentIndex(0)
    ytb.mapping_date_filter.setCurrentIndex(date_index)
    ytb._apply_mapping_filter()
    assert ytb.mapping_table.isRowHidden(0) is False
    assert ytb.mapping_table.isRowHidden(1) is True

    ytb.mapping_date_filter.setCurrentIndex(0)
    ytb.mapping_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    tab.add_job_from_pane(ytb)
    job_id = str(ytb.mapping_table.item(0, 10).data(Qt.ItemDataRole.UserRole) or "")
    assert job_id

    db.update_reup_job(
        job_id,
        status=ReupStatus.PUBLISHED.value,
        progress=100,
        publish_url="https://example.test/published",
        remote_id="yt_remote_1",
    )
    ytb.refresh_history()
    assert ytb.mapping_table.item(0, 10).text() == ReupStatus.PUBLISHED.value
    assert ytb.mapping_table.item(0, 13).text() == "https://example.test/published"

    ytb._reupload_mapping_jobs()
    row = db.get_reup_job(job_id)
    assert row["status"] == ReupStatus.PENDING.value
    assert row["publish_url"] == ""
    assert row["remote_id"] == ""


def test_reup_folder_scan_marks_uploaded_and_running_status(qapp, db, tmp_path, monkeypatch):
    class Meta:
        duration = 42.0
        width = 1920
        height = 1080

    monkeypatch.setattr("app.ui.reup_tab.FfmpegService.probe_video", lambda self, path, require_audio=False: Meta())

    uploaded_path = Path(_video(tmp_path, "uploaded.mp4"))
    running_path = Path(_video(tmp_path, "running.mp4"))
    old_time = (uploaded_path.stat().st_atime - 60, uploaded_path.stat().st_mtime - 60)
    os.utime(uploaded_path, old_time)
    os.utime(running_path, old_time)

    db.add_uploaded_video_history(
        video_hash=video_content_hash(str(uploaded_path)),
        identity_hash=video_identity_hash(str(uploaded_path), duration=42.0),
        video_path=str(uploaded_path),
        platform="youtube",
        account_id="channel_a",
        remote_id="yt1",
        remote_url="https://example.test/1",
        publish_url="https://example.test/1",
        title="uploaded",
    )
    queue = ReupQueue(db)
    queue.add_job(_job(tmp_path, video_path=str(running_path), account_id="channel_a"))

    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    ytb.folder_skip_uploaded_check.setChecked(True)
    ytb._folder_scan_path = str(tmp_path)
    ytb._scan_video_folder()

    statuses = {
        str(ytb.folder_video_table.item(row, 0).data(Qt.ItemDataRole.UserRole)): ytb.folder_video_table.item(row, 5)
        .text()
        .lower()
        for row in range(ytb.folder_video_table.rowCount())
    }
    assert "đã đăng" in statuses[str(uploaded_path)]
    assert "đang đăng" in statuses[str(running_path)]


def test_reup_folder_queue_import_respects_format_filter_and_avoids_duplicates(qapp, db, tmp_path, monkeypatch):
    class Meta:
        duration = 15.0
        width = 1280
        height = 720

    monkeypatch.setattr("app.ui.reup_tab.FfmpegService.probe_video", lambda self, path, require_audio=False: Meta())

    mp4_path = Path(_video(tmp_path, "queue_me.mp4"))
    webm_path = Path(_video(tmp_path, "skip_me.webm"))
    old_time = (mp4_path.stat().st_atime - 60, mp4_path.stat().st_mtime - 60)
    os.utime(mp4_path, old_time)
    os.utime(webm_path, old_time)

    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    _prepare_youtube_accounts(ytb)
    ytb.youtube_upload_modes["many_videos_many_channels"].setChecked(True)
    ytb._on_youtube_mode_changed()
    _check_bulk_channels(ytb, {"channel_a", "channel_b"})

    ytb.folder_format_checks["webm"].setChecked(False)
    ytb._folder_scan_path = str(tmp_path)
    ytb._scan_video_folder()
    ytb._create_queue_from_folder()

    assert ytb.bulk_video_list.count() == 1
    assert ytb.mapping_table.rowCount() == 2
    assert str(ytb.bulk_video_list.item(0).data(Qt.ItemDataRole.UserRole)) == str(mp4_path)
    assert "đang đăng" in ytb.folder_video_table.item(0, 5).text().lower()

    ytb._create_queue_from_folder()
    assert ytb.bulk_video_list.count() == 1
    assert ytb.mapping_table.rowCount() == 2


def test_reup_queue_validates_required_rights_and_file_size(db, tmp_path):
    queue = ReupQueue(db)
    missing_rights = _job(tmp_path, options={"rights_confirmed": False})

    with pytest.raises(ValueError, match="xác nhận quyền"):
        queue.add_job(missing_rights)

    too_large = _job(tmp_path, options={"rights_confirmed": True, "max_file_size_mb": 0.000001})
    with pytest.raises(ValueError, match="File quá lớn"):
        queue.add_job(too_large)


def test_reup_queue_mock_uploads_all_platforms(db, tmp_path, monkeypatch):
    uploaded: list[str] = []

    class FakeUploader:
        def __init__(self, platform: str):
            self.platform = platform

        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            uploaded.append(job.platform)
            if on_log:
                on_log(f"mock upload {job.platform}")
            if on_progress:
                on_progress(50, "mock halfway")
                on_progress(100, "mock done")
            return {"remote_id": f"mock_{job.platform}", "publish_url": f"https://example.test/{job.platform}"}

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": FakeUploader(platform),
    )
    queue = ReupQueue(db, delay_seconds=0)
    ids = [queue.add_job(_job(tmp_path, platform)) for platform in ("youtube", "tiktok", "facebook-reels")]

    queue.run(ids)

    assert uploaded == ["youtube", "tiktok", "facebook-reels"]
    for job_id in ids:
        row = db.get_reup_job(job_id)
        assert row["status"] == ReupStatus.PUBLISHED.value
        assert row["progress"] == 100
        assert row["remote_id"].startswith("mock_")
        assert db.list_reup_logs(job_id)


def test_reup_queue_retries_network_error_then_publishes(db, tmp_path, monkeypatch):
    attempts = {"count": 0}

    class FlakyUploader:
        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise ReupUploadError("network lỗi tạm thời")
            if on_progress:
                on_progress(100, "done")
            return {"remote_id": "ok", "publish_url": ""}

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform", lambda platform, vault=None, account_id="default": FlakyUploader()
    )
    queue = ReupQueue(db, delay_seconds=0)
    job_id = queue.add_job(_job(tmp_path, max_retries=1, delay_seconds=0))

    queue.run([job_id])

    row = db.get_reup_job(job_id)
    assert attempts["count"] == 2
    assert row["status"] == ReupStatus.PUBLISHED.value
    assert row["attempts"] == 2


def test_reup_queue_marks_interrupted_upload_retryable_with_checkpoint(db, tmp_path):
    queue = ReupQueue(db, delay_seconds=0)
    job_id = queue.add_job(_job(tmp_path, max_retries=2))
    db.update_reup_job(job_id, status=ReupStatus.UPLOADING.value, progress=48, attempts=1)

    count = queue.mark_interrupted_running_jobs()

    row = db.get_reup_job(job_id)
    options = json.loads(row["options_json"])
    checkpoint = options["resume_checkpoint"]
    assert count == 1
    assert row["status"] == ReupStatus.RETRYING.value
    assert row["progress"] == 48
    assert "retryable" in row["error_message"]
    assert checkpoint["step"] == "interrupted"
    assert checkpoint["video_path"] == row["video_path"]


def test_reup_queue_records_auth_quota_and_missing_video_errors(db, tmp_path, monkeypatch):
    class AuthFailUploader:
        def checkAuth(self):
            raise ReupAuthError("token hết hạn")

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            raise AssertionError("should not upload")

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": AuthFailUploader(),
    )
    queue = ReupQueue(db, delay_seconds=0)
    auth_job_id = queue.add_job(_job(tmp_path))
    queue.run([auth_job_id])
    assert db.get_reup_job(auth_job_id)["status"] == ReupStatus.FAILED.value
    assert "token hết hạn" in db.get_reup_job(auth_job_id)["error_message"]

    missing = _job(tmp_path, video_path=str(tmp_path / "missing.mp4"))
    with pytest.raises(FileNotFoundError):
        queue.add_job(missing)

    class QuotaFailUploader:
        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            raise ReupUploadError("quota exceeded")

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": QuotaFailUploader(),
    )
    quota_job_id = queue.add_job(_job(tmp_path, "youtube", title="quota", video_path=_video(tmp_path, "quota.mp4")))
    queue.run([quota_job_id])
    assert db.get_reup_job(quota_job_id)["status"] == ReupStatus.FAILED.value
    assert "quota" in db.get_reup_job(quota_job_id)["error_message"]


def test_reup_queue_does_not_retry_permanent_upload_errors(db, tmp_path, monkeypatch):
    attempts = {"count": 0}

    class PermissionFailUploader:
        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            del job, on_progress, on_log
            attempts["count"] += 1
            raise ReupPermanentUploadError("HTTP 403 quotaExceeded permission denied")

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": PermissionFailUploader(),
    )
    queue = ReupQueue(db, delay_seconds=0)
    job_id = queue.add_job(_job(tmp_path, max_retries=5, delay_seconds=0))

    queue.run([job_id])

    row = db.get_reup_job(job_id)
    assert attempts["count"] == 1
    assert row["attempts"] == 1
    assert row["status"] == ReupStatus.FAILED.value
    assert "403" in row["error_message"]


def test_handle_queue_event_coalesces_progress_refreshes(qapp, db):
    """Per-chunk progress events must not trigger a full refresh each time.

    They are coalesced through a debounce timer; only lifecycle/terminal
    events refresh immediately. This guards against the refresh storm that
    used to run several full-table scans on the UI thread per progress tick.
    """
    tab = ReupTab(db, AppConfig())
    calls = {"count": 0}
    tab.refresh_all = lambda: calls.__setitem__("count", calls["count"] + 1)

    # A burst of progress events should not refresh synchronously...
    for percent in (10, 20, 30, 40, 50):
        tab.handle_queue_event({"type": "job_progress", "job_id": "j1", "progress": percent, "message": "up"})
    assert calls["count"] == 0
    assert tab._refresh_debounce.isActive()

    # ...but a lifecycle event refreshes right away.
    tab.handle_queue_event({"type": "job_finished", "job_id": "j1", "status": "published"})
    assert calls["count"] == 1


def test_handle_queue_event_queue_finished_refreshes_and_stops_running(qapp, db):
    tab = ReupTab(db, AppConfig())
    calls = {"count": 0, "running": []}
    tab.refresh_all = lambda: calls.__setitem__("count", calls["count"] + 1)
    tab._set_running = lambda running: calls["running"].append(running)

    # Queue a pending debounce, then finish: the pending refresh is cancelled
    # and a single immediate refresh happens.
    tab.handle_queue_event({"type": "job_progress", "job_id": "j1", "progress": 90, "message": "up"})
    tab.handle_queue_event({"type": "queue_finished"})

    assert calls["count"] == 1
    assert tab._refresh_debounce.isActive() is False
    assert calls["running"] == [False]


def test_reup_tab_shutdown_stops_autosave_thread(qapp, db):
    # ReupTab starts a QueueManager autosave daemon thread on init. shutdown()
    # (and closeEvent) must stop it so it does not leak past widget lifetime.
    tab = ReupTab(db, AppConfig())
    manager = tab.upload_queue_manager
    autosave_thread = manager._autosave_thread

    assert autosave_thread is not None
    assert autosave_thread.is_alive()

    tab.shutdown()

    assert manager._autosave_stop_event.is_set()
    autosave_thread.join(timeout=3)
    assert not autosave_thread.is_alive()

    # shutdown must be idempotent (safe to call again, e.g. from closeEvent).
    tab.shutdown()


def test_reup_tab_close_event_triggers_shutdown(qapp, db):
    tab = ReupTab(db, AppConfig())
    manager = tab.upload_queue_manager
    autosave_thread = manager._autosave_thread

    tab.close()

    assert manager._autosave_stop_event.is_set()
    if autosave_thread is not None:
        autosave_thread.join(timeout=3)
        assert not autosave_thread.is_alive()


def test_refresh_all_uses_single_jobs_query_snapshot(qapp, db):
    """refresh_all must not re-query reup_jobs/videos/accounts once per page/pane.

    Before the snapshot optimisation each of the ~5 consumers opened its own
    SQLite connection (and the vault re-read its file). Now a single query of
    each kind feeds them all.
    """
    tab = ReupTab(db, AppConfig())

    jobs_calls = {"count": 0}
    videos_calls = {"count": 0}
    accounts_calls = {"count": 0}
    vault_calls = {"count": 0}
    real_jobs = db.list_reup_jobs
    real_videos = db.list_reup_videos
    real_accounts = tab.account_manager.list_accounts
    real_vault = tab.vault.list_accounts

    def counting_jobs(*args, **kwargs):
        jobs_calls["count"] += 1
        return real_jobs(*args, **kwargs)

    def counting_videos(*args, **kwargs):
        videos_calls["count"] += 1
        return real_videos(*args, **kwargs)

    def counting_accounts(*args, **kwargs):
        accounts_calls["count"] += 1
        return real_accounts(*args, **kwargs)

    def counting_vault(*args, **kwargs):
        vault_calls["count"] += 1
        return real_vault(*args, **kwargs)

    db.list_reup_jobs = counting_jobs
    db.list_reup_videos = counting_videos
    tab.account_manager.list_accounts = counting_accounts
    tab.vault.list_accounts = counting_vault
    try:
        tab.refresh_all()
    finally:
        db.list_reup_jobs = real_jobs
        db.list_reup_videos = real_videos
        tab.account_manager.list_accounts = real_accounts
        tab.vault.list_accounts = real_vault

    # Exactly one jobs query and one videos query for the whole fan-out.
    assert jobs_calls["count"] == 1
    assert videos_calls["count"] == 1
    # One social-account query; vault read once per platform (3) only.
    assert accounts_calls["count"] == 1
    assert vault_calls["count"] == 3
    # Snapshot is cleared after the cycle so standalone calls stay live.
    assert tab._jobs_snapshot is None
    assert tab._videos_snapshot is None
    assert tab._social_accounts_snapshot is None
    assert tab._vault_accounts_snapshot is None


def test_cached_reup_jobs_falls_back_to_live_query_outside_refresh(qapp, db, tmp_path):
    """Outside a refresh cycle, cached_reup_jobs must hit the DB (live data)."""
    tab = ReupTab(db, AppConfig())
    calls = {"count": 0}
    real_jobs = db.list_reup_jobs

    def counting_jobs(*args, **kwargs):
        calls["count"] += 1
        return real_jobs(*args, **kwargs)

    db.list_reup_jobs = counting_jobs
    try:
        tab.cached_reup_jobs(platform="youtube")
    finally:
        db.list_reup_jobs = real_jobs
    assert calls["count"] == 1


def test_cached_reup_jobs_platform_filter_matches_db(qapp, db, tmp_path, monkeypatch):
    """The snapshot platform filter must return the same rows as a DB platform query."""

    class FakeUploader:
        def __init__(self, platform):
            self.platform = platform

        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            return {"remote_id": "x", "publish_url": ""}

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": FakeUploader(platform),
    )
    queue = ReupQueue(db, delay_seconds=0)
    queue.add_job(_job(tmp_path, "youtube", video_path=_video(tmp_path, "y.mp4")))
    queue.add_job(_job(tmp_path, "tiktok", video_path=_video(tmp_path, "t.mp4")))

    tab = ReupTab(db, AppConfig())
    tab._begin_refresh_snapshot()
    try:
        snap_youtube = tab.cached_reup_jobs(platform="youtube")
    finally:
        tab._end_refresh_snapshot()

    live_youtube = db.list_reup_jobs(platform="youtube", limit=5000)
    assert [j["id"] for j in snap_youtube] == [j["id"] for j in live_youtube]
    assert all(j["platform"] == "youtube" for j in snap_youtube)


def test_shutdown_stops_timers(qapp, db):
    """shutdown() must stop UI timers so they don't fire after the tab closes."""
    tab = ReupTab(db, AppConfig())
    # schedule_timer starts in __init__; debounce starts on demand.
    tab._refresh_debounce.start()
    assert tab.schedule_timer.isActive()
    assert tab._refresh_debounce.isActive()

    tab.shutdown()

    assert tab.schedule_timer.isActive() is False
    assert tab._refresh_debounce.isActive() is False
    # Idempotent: a second call must not raise.
    tab.shutdown()


def test_refresh_history_preserves_checked_jobs(qapp, db, tmp_path, monkeypatch):
    """A user's checked jobs must survive a history refresh (queue events
    refresh the table mid-upload; the selection must not be wiped)."""

    class FakeUploader:
        def __init__(self, platform):
            self.platform = platform

        def checkAuth(self):
            return True

        def uploadVideo(self, job, *, on_progress=None, on_log=None):
            return {"remote_id": "x", "publish_url": ""}

    monkeypatch.setattr(
        "app.core.reup.queue.uploader_for_platform",
        lambda platform, vault=None, account_id="default": FakeUploader(platform),
    )
    queue = ReupQueue(db, delay_seconds=0)
    job_a = queue.add_job(_job(tmp_path, "youtube", video_path=_video(tmp_path, "a.mp4")))
    queue.add_job(_job(tmp_path, "youtube", video_path=_video(tmp_path, "b.mp4")))

    tab = ReupTab(db, AppConfig())
    ytb = tab.panes[0]
    ytb.refresh_history()

    # Check job_a's row.
    row = ytb.job_rows[job_a]
    ytb.history.item(row, 0).setCheckState(Qt.CheckState.Checked)
    assert job_a in ytb._checked_job_ids()

    # A refresh (as happens on queue events) must keep job_a checked.
    ytb.refresh_history()
    assert job_a in ytb._checked_job_ids()
    assert ytb.history.item(ytb.job_rows[job_a], 0).checkState() == Qt.CheckState.Checked


def test_accounts_page_preserves_checked_accounts_across_refresh(qapp, db):
    """ReupAccountsPage must keep ticked rows after a refresh (queue events
    refresh the whole tab; selection must survive)."""
    db.upsert_social_account(
        {
            "id": "youtube:chan_x",
            "platform": "youtube",
            "account_id": "chan_x",
            "display_name": "Channel X",
            "status": "connected",
        }
    )
    db.upsert_social_account(
        {
            "id": "youtube:chan_y",
            "platform": "youtube",
            "account_id": "chan_y",
            "display_name": "Channel Y",
            "status": "connected",
        }
    )
    tab = ReupTab(db, AppConfig())

    page = tab.accounts_page
    page.refresh()
    assert page.table.rowCount() >= 1

    # Tick the first row.
    page.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    before = set(page.selected_accounts())
    assert before

    page.refresh()
    after = set(page.selected_accounts())
    assert after == before


def test_video_library_preserves_checked_videos_across_refresh(qapp, db, tmp_path):
    """ReupVideoLibraryPage must keep ticked videos after a refresh."""
    from app.core.reup.campaigns import ReupVideoAsset

    for name in ("v1.mp4", "v2.mp4"):
        db.upsert_reup_video(
            ReupVideoAsset(
                id=f"vid_{name}",
                campaign_id="c",
                path=str(tmp_path / name),
                title=name,
            )
        )
    tab = ReupTab(db, AppConfig())
    page = tab.video_library_page
    page.refresh()
    assert page.table.rowCount() == 2

    page.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    checked_before = set(page._selected_video_ids())
    assert checked_before

    page.refresh()
    assert set(page._selected_video_ids()) == checked_before
