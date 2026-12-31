from __future__ import annotations

import os
import json
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea

from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.reup.models import ReupJob
from app.core.youtube_upload_manager import ChannelStatus, YouTubeChannelConfig
from app.ui.reup_tab import ReupTab
from app.ui.youtube_upload_manager import (
    YOUTUBE_OAUTH_SCOPES,
    YouTubeUploadManagerWidget,
    _OAuthFlowWorker,
    _authorized_user_client_config,
    _credentials_json_with_requested_scopes,
    _missing_oauth_scopes,
    _youtube_oauth_worker_mode,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _video(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"video")
    return str(path)


def _channel(channel_id: str, *, status: ChannelStatus = ChannelStatus.READY) -> YouTubeChannelConfig:
    return YouTubeChannelConfig(
        channel_id=channel_id,
        title=channel_id,
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def test_youtube_authorized_user_token_missing_readonly_scope_is_detected() -> None:
    missing = _missing_oauth_scopes(
        {"scopes": ["https://www.googleapis.com/auth/youtube.upload"]},
        list(YOUTUBE_OAUTH_SCOPES),
    )

    assert missing == [
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/youtube.force-ssl",
    ]

def test_youtube_saved_credentials_json_includes_requested_scopes() -> None:
    class FakeCredentials:
        granted_scopes = None
        scopes = None

        def to_json(self) -> str:
            return json.dumps({"token": "access-token"})

    saved = _credentials_json_with_requested_scopes(
        FakeCredentials(),
        list(YOUTUBE_OAUTH_SCOPES),
    )

    blob = json.loads(saved)
    assert blob["scopes"] == list(YOUTUBE_OAUTH_SCOPES)

def test_youtube_authorized_user_token_can_build_reauth_client_config() -> None:
    config = _authorized_user_client_config(
        {
            "client_id": "client-id.apps.googleusercontent.com",
            "client_secret": "secret",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )

    assert config is not None
    installed = config["installed"]
    assert installed["client_id"] == "client-id.apps.googleusercontent.com"
    assert installed["client_secret"] == "secret"
    assert installed["redirect_uris"] == ["http://localhost"]

def test_youtube_authorized_user_token_with_client_secret_reopens_picker() -> None:
    assert _youtube_oauth_worker_mode(
        {
            "refresh_token": "refresh",
            "client_id": "client-id.apps.googleusercontent.com",
            "client_secret": "secret",
        }
    ) == "authorized_user_force"

    assert _youtube_oauth_worker_mode({"refresh_token": "refresh"}) == "authorized_user"
    assert _youtube_oauth_worker_mode({"installed": {}}) == "client_secret"

def test_oauth_worker_lists_all_paginated_mine_channels() -> None:
    class FakeRequest:
        def __init__(self, response: dict) -> None:
            self.response = response

        def execute(self) -> dict:
            return self.response

    class FakeChannels:
        def __init__(self) -> None:
            self.tokens: list[str | None] = []

        def list(self, **kwargs) -> FakeRequest:
            page_token = kwargs.get("pageToken")
            self.tokens.append(page_token)
            if page_token is None:
                return FakeRequest(
                    {
                        "items": [{"id": "UC1", "snippet": {"title": "Kenh 1"}}],
                        "nextPageToken": "next",
                    }
                )
            return FakeRequest({"items": [{"id": "UC2", "snippet": {"title": "Kenh 2"}}]})

    class FakeService:
        def __init__(self) -> None:
            self.channels_api = FakeChannels()

        def channels(self) -> FakeChannels:
            return self.channels_api

    service = FakeService()
    worker = _OAuthFlowWorker("unused.json", "client_secret", list(YOUTUBE_OAUTH_SCOPES))

    items = worker._list_mine_channels(service)

    assert [item["id"] for item in items] == ["UC1", "UC2"]
    assert service.channels_api.tokens == [None, "next"]

def test_oauth_success_imports_all_returned_channels(qapp, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    class FakeOwner:
        def __init__(self) -> None:
            self.saved: list[dict] = []

        def save_youtube_oauth_account(self, **kwargs) -> None:
            self.saved.append(kwargs)

    owner = FakeOwner()
    widget = YouTubeUploadManagerWidget(owner=owner)

    widget._on_oauth_success(
        {
            "creds_json": '{"token": "abc"}',
            "channels": [
                {"channel_id": "UC1", "title": "Kenh 1", "custom_url": "@kenh1"},
                {"channel_id": "UC2", "title": "Kenh 2", "custom_url": "@kenh2"},
            ],
        }
    )

    assert [channel.channel_id for channel in widget.plan.channels] == ["UC1", "UC2"]
    assert [channel.title for channel in widget.plan.channels] == ["Kenh 1", "Kenh 2"]
    assert len(owner.saved) == 2
    assert (tmp_path / "tokens" / "youtube_UC1.json").read_text(encoding="utf-8") == '{"token": "abc"}'
    assert (tmp_path / "tokens" / "youtube_UC2.json").read_text(encoding="utf-8") == '{"token": "abc"}'

def test_oauth_success_updates_existing_channel_without_duplicate(qapp, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("UC1")])

    widget._on_oauth_success(
        {
            "creds_json": '{"token": "new"}',
            "channels": [
                {"channel_id": "UC1", "title": "Kenh moi", "custom_url": "@new"},
                {"channel_id": "UC2", "title": "Kenh 2", "custom_url": "@kenh2"},
            ],
        }
    )

    assert [channel.channel_id for channel in widget.plan.channels] == ["UC1", "UC2"]
    assert widget.plan.channels[0].title == "Kenh moi"
    assert widget.plan.channels[0].custom_url == "@new"
    assert Path(widget.plan.channels[0].oauth_tokens_path).name == "youtube_UC1.json"

def test_widget_constructs_required_controls(qapp) -> None:
    widget = YouTubeUploadManagerWidget()

    for object_name in [
        "choose_folder_button",
        "add_videos_button",
        "reload_folder_button",
        "add_channel_button",
        "set_channel_button",
        "set_schedule_button",
        "build_queue_button",
        "dry_run_button",
        "start_button",
        "pause_button",
        "stop_button",
        "export_log_button",
    ]:
        assert widget.findChild(type(widget.choose_folder_button), object_name) is not None

    assert [widget.tabs.tabText(index) for index in range(widget.tabs.count())] == [
        "Kênh",
        "Quản lý đăng video",
        "Video dài tin tức",
        "Truyện audio",
        "Nhật ký",
        "Cài đặt",
    ]
    assert widget.video_table.columnCount() == 15
    assert widget.video_table.horizontalHeaderItem(7).text() == "Assigned channel"

def test_audio_story_tab_uses_accented_vietnamese_labels(qapp) -> None:
    widget = YouTubeUploadManagerWidget()

    label_texts = {label.text() for label in widget.findChildren(QLabel)}

    assert widget.tabs.tabText(3) == "Truyện audio"
    assert "Chủ đề kênh" in label_texts
    assert "Kênh YouTube" in label_texts
    assert "Giọng đọc" in label_texts
    assert "Cảm xúc" in label_texts
    assert "Thư mục xuất" in label_texts
    assert "Video nền" in label_texts
    assert "Thư mục ảnh" in label_texts
    assert "Audio có sẵn" in label_texts
    assert "Nhạc nền" in label_texts
    assert "Khung hình" in label_texts
    assert "Clone giọng" in label_texts
    assert "Prompt câu chuyện" in label_texts
    assert widget.audio_story_title_edit.placeholderText() == (
        "Tiêu đề gốc; để trống sẽ lấy dòng đầu"
    )
    assert widget.audio_story_channel_combo.itemText(0) == "Chưa gắn kênh"
    assert widget.audio_story_privacy_combo.itemText(0) == "Riêng tư"
    assert widget.audio_story_use_tts_check.text() == "Tạo voice từ text"
    assert widget.audio_story_subtitle_check.text() == "Đốt phụ đề"
    assert widget.audio_story_render_button.text() == "Tạo video audio"
    assert widget.audio_story_stop_button.text() == "Dừng"
    assert widget.audio_story_progress_label.text() == "Sẵn sàng"


def test_long_news_tab_builds_draft_and_queue_metadata(qapp, tmp_path: Path) -> None:
    from app.services.youtube_long_news import LongNewsArticle

    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_long")])
    output = tmp_path / "long_news.mp4"
    output.write_bytes(b"video")

    widget._long_news_articles = [
        LongNewsArticle(
            id=1,
            title="Tin nóng số một",
            content="Nội dung tin thứ nhất đủ để đọc trong bản tin.",
            source_name="VnExpress",
            category="Thời sự",
            publish_date="2026-06-24 08:00:00",
            tags=["metro"],
        ),
        LongNewsArticle(
            id=2,
            title="Tin nóng số hai",
            summary="Tóm tắt tin thứ hai.",
            source_name="Tuổi Trẻ",
            category="Kinh doanh",
            publish_date="2026-06-24 09:00:00",
            tags=["kinh tế"],
        ),
    ]
    widget._populate_long_news_table(widget._long_news_articles)
    channel_index = widget.long_news_channel_combo.findData("ch_long")
    widget.long_news_channel_combo.setCurrentIndex(channel_index)

    draft = widget.build_long_news_draft_from_ui()

    assert "Tin nóng số một" in draft.script_text
    assert "Tin nóng số hai" in draft.script_text
    assert widget.long_news_script_preview.toPlainText() == draft.script_text

    widget._on_long_news_completed(
        [
            {
                "output_path": str(output),
                "title": draft.title,
                "description": draft.description,
                "tags": ",".join(draft.tags),
                "category_id": "25",
                "privacy": "private",
                "channel_id": "ch_long",
            }
        ]
    )

    assert len(widget.plan.videos) == 1
    video = widget.plan.videos[0]
    assert video.file_path == str(output)
    assert video.assigned_channel_id == "ch_long"
    assert video.category_id == "25"
    assert video.tags

def test_long_news_auto_jobs_target_multiple_channels_without_reusing_articles(qapp) -> None:
    from app.services.youtube_long_news import LongNewsArticle

    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_news_a"), _channel("ch_news_b")])
    widget.long_news_count_spin.setValue(3)
    widget.long_news_auto_video_count_spin.setValue(2)
    for row in range(widget.long_news_channels_table.rowCount()):
        widget.long_news_channels_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    articles = [
        LongNewsArticle(id=1, title="Tin 1", content="Noi dung 1", url="https://example.com/1"),
        LongNewsArticle(id=2, title="Tin 2", content="Noi dung 2", url="https://example.com/2"),
        LongNewsArticle(id=3, title="Tin 3", content="Noi dung 3", url="https://example.com/3"),
        LongNewsArticle(id=4, title="Tin 4", content="Noi dung 4", url="https://example.com/4"),
        LongNewsArticle(id=5, title="Tin 5", content="Noi dung 5", url="https://example.com/5"),
        LongNewsArticle(id=6, title="Tin 6", content="Noi dung 6", url="https://example.com/6"),
    ]

    jobs, template, provider_code = widget._long_news_auto_jobs_from_articles(articles)

    assert provider_code
    assert template["width"] == 1920
    assert [job["channel_id"] for job in jobs] == ["ch_news_a", "ch_news_b"]
    assert [job["article_ids"] for job in jobs] == ["1,2,3", "4,5,6"]
    assert jobs[0]["story_text"] != jobs[1]["story_text"]
    assert "Tin 1" in jobs[0]["story_text"]
    assert "Tin 4" in jobs[1]["story_text"]

def test_audio_story_tab_builds_story_jobs_and_queue_metadata(qapp, tmp_path: Path) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_audio")])
    output = tmp_path / "story.mp4"
    output.write_bytes(b"video")

    widget.audio_story_text_edit.setPlainText("Cau chuyen thu nhat.\nNoi dung dai hon.")
    widget.audio_story_title_edit.setText("Dem mua")
    channel_index = widget.audio_story_channel_combo.findData("ch_audio")
    widget.audio_story_channel_combo.setCurrentIndex(channel_index)
    jobs = widget._audio_story_jobs_from_ui()

    assert len(jobs) == 1
    assert jobs[0]["channel_id"] == "ch_audio"
    assert "Dem mua" in jobs[0]["title"]
    assert "audio" in jobs[0]["tags"].lower()

    widget._on_audio_story_completed(
        [
            {
                "output_path": str(output),
                "title": jobs[0]["title"],
                "description": jobs[0]["description"],
                "tags": jobs[0]["tags"],
                "category_id": jobs[0]["category_id"],
                "privacy": jobs[0]["privacy"],
                "channel_id": jobs[0]["channel_id"],
            }
        ]
    )

    assert len(widget.plan.videos) == 1
    video = widget.plan.videos[0]
    assert video.file_path == str(output)
    assert video.assigned_channel_id == "ch_audio"
    assert video.category_id == jobs[0]["category_id"]
    assert video.tags

def test_audio_story_prompt_can_generate_editable_story_draft(qapp) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.audio_story_preset_combo.setCurrentIndex(
        widget.audio_story_preset_combo.findData("sleep")
    )
    widget.audio_story_prompt_edit.setPlainText("Mot cau chuyen nhe nhang ve nguoi me va con gai")
    widget.audio_story_title_edit.setText("")

    draft = widget.generate_audio_story_draft_from_prompt()

    assert "Mot cau chuyen nhe nhang" in draft
    assert "---VIDEO---" not in draft
    assert widget.audio_story_text_edit.toPlainText() == draft
    assert widget.audio_story_title_edit.text()

def test_audio_story_can_save_and_select_cloned_voice(qapp, tmp_path: Path, monkeypatch) -> None:
    from app.core.voice_clone_store import VoiceCloneStore

    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    monkeypatch.setattr("app.ui.youtube_upload_manager.VoiceCloneStore", lambda: store)
    widget = YouTubeUploadManagerWidget()
    sample = tmp_path / "sample.wav"
    sample.write_bytes(b"audio")
    widget.audio_story_clone_name_edit.setText("Giong truyen dem")
    widget.audio_story_clone_ref_audio_edit.setText(str(sample))
    widget.audio_story_clone_ref_text_edit.setText("Xin chao cac ban")
    widget.audio_story_clone_instruct_edit.setText("Vietnamese calm narrator")

    voice_choice = widget.save_audio_story_cloned_voice()

    assert voice_choice == "omnivoice:clone:giong-truyen-dem"
    assert widget.audio_story_voice_combo.text() == voice_choice
    assert store.get_profile("giong-truyen-dem") is not None

def test_audio_story_can_manage_saved_cloned_voices(qapp, tmp_path: Path, monkeypatch) -> None:
    from app.core.voice_clone_store import VoiceCloneStore

    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    store.upsert_profile(
        name="Giong nu am",
        ref_audio=str(tmp_path / "female.wav"),
        ref_text="Xin chao",
        instruct="Vietnamese warm storyteller",
    )
    monkeypatch.setattr("app.ui.youtube_upload_manager.VoiceCloneStore", lambda: store)
    widget = YouTubeUploadManagerWidget()

    index = widget.audio_story_clone_profile_combo.findData("giong-nu-am")
    assert index >= 0
    widget.audio_story_clone_profile_combo.setCurrentIndex(index)

    selected = widget.select_audio_story_cloned_voice()

    assert selected == "omnivoice:clone:giong-nu-am"
    assert widget.audio_story_voice_combo.text() == selected

    assert widget.delete_audio_story_cloned_voice() is True
    assert store.get_profile("giong-nu-am") is None
    assert widget.audio_story_clone_profile_combo.findData("giong-nu-am") < 0
    assert widget.audio_story_voice_combo.text() == "edge:vi-VN-NamMinhNeural"


def test_detail_panel_layout_stays_scrollable_in_narrow_view(qapp) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.resize(680, 520)
    qapp.processEvents()

    scroll_area = widget.findChild(QScrollArea, "youtube_detail_scroll_area")

    assert scroll_area is not None
    assert scroll_area.widgetResizable()
    assert widget.preview_label.maximumHeight() <= 150
    assert widget.detail_description_edit.minimumHeight() >= 90
    assert widget.detail_video_log.minimumHeight() >= 90
    assert widget.detail_file_label.wordWrap()


def test_youtube_account_guide_dialog_is_copyable(qapp) -> None:
    widget = YouTubeUploadManagerWidget()

    assert widget.findChild(QPushButton, "youtube_account_guide_button") is not None
    dialog = widget.create_youtube_account_guide_dialog()
    guide_text = dialog.findChild(QPlainTextEdit, "youtube_account_guide_text")
    copy_button = dialog.findChild(QPushButton, "youtube_account_guide_copy_button")

    assert guide_text is not None
    assert guide_text.isReadOnly()
    text = guide_text.toPlainText()
    assert "YouTube Data API v3" in text
    assert "http://127.0.0.1:8765/callback" in text
    assert "YOUTUBE_CLIENT_ID" in text
    assert "YOUTUBE_CLIENT_SECRET" in text
    assert "Test users" in text
    assert copy_button is not None

    QApplication.clipboard().clear()
    copy_button.click()

    assert QApplication.clipboard().text() == text

def test_add_paths_and_assign_ready_channel_to_many_rows(qapp, tmp_path: Path) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_01"), _channel("ch_bad", status=ChannelStatus.NEED_LOGIN)])
    paths = [_video(tmp_path, "one.mp4"), _video(tmp_path, "two.mp4")]

    added = widget.add_video_paths(paths)
    for row in range(widget.video_table.rowCount()):
        widget.video_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    changed = widget.assign_selected_to_channel("ch_01")

    assert len(added) == 2
    assert changed == 2
    assert widget.video_table.rowCount() == 2
    assert [video.assigned_channel_id for video in widget.plan.videos] == ["ch_01", "ch_01"]
    assert widget.video_table.item(0, 7).text() == "ch_01"


def test_widget_bulk_assignment_schedule_and_build_queue(qapp, tmp_path: Path) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_01"), _channel("ch_02")])
    paths = [_video(tmp_path, f"video_{index}.mp4") for index in range(4)]
    widget.add_video_paths(paths)
    widget.check_all_videos(True)

    changed = widget.bulk_assign_selected("round_robin", ["ch_01", "ch_02"])
    start_time = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 20:00")
    scheduled = widget.apply_fixed_gap_schedule_to_selected(start_time, 10)
    jobs = widget.build_queue()
    dry_run = widget.dry_run()

    assert changed == 4
    assert scheduled == 4
    assert len(jobs) == 4
    assert dry_run.ok
    assert [job.channel_id for job in jobs] == ["ch_01", "ch_02", "ch_01", "ch_02"]
    assert all(job.privacy == "private" for job in jobs)


def test_duplicate_video_rows_can_target_three_channels(qapp, tmp_path: Path) -> None:
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_channel("ch_01"), _channel("ch_02"), _channel("ch_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_video_paths([path])
    widget.video_table.selectRow(0)

    assert widget.duplicate_selected_videos() == 1
    assert widget.duplicate_selected_videos() == 1

    widget.check_all_videos(True)
    assert widget.bulk_assign_selected("round_robin", ["ch_01", "ch_02", "ch_03"]) == 3
    jobs = widget.build_queue()

    assert len(jobs) == 3
    assert [job.channel_id for job in jobs] == ["ch_01", "ch_02", "ch_03"]
    by_id = widget.plan.video_by_id
    assert [by_id[job.video_id].file_path for job in jobs] == [path, path, path]


def test_reup_youtube_manager_page_routes_to_unified_manager(qapp, tmp_path: Path) -> None:
    tab = ReupTab(AppDatabase(tmp_path / "reup.sqlite"), AppConfig())

    tab.select_page("youtube-manager")

    assert isinstance(tab.page_by_key["youtube-manager"], YouTubeUploadManagerWidget)
    assert isinstance(tab.tabs.currentWidget(), YouTubeUploadManagerWidget)
    tab.shutdown()

def test_reup_youtube_add_channel_opens_real_account_manager(qapp, tmp_path: Path, monkeypatch) -> None:
    tab = ReupTab(AppDatabase(tmp_path / "reup.sqlite"), AppConfig())
    tab.select_page("youtube-manager")
    widget = tab.page_by_key["youtube-manager"]
    assert isinstance(widget, YouTubeUploadManagerWidget)
    opened: list[str | None] = []

    monkeypatch.setattr(tab, "open_account_manager", lambda platform=None: opened.append(platform))

    widget.add_channel_button.click()

    assert opened == ["youtube"]
    assert widget.plan.channels == []
    tab.shutdown()

def test_start_queue_enqueues_real_youtube_reup_jobs(qapp, tmp_path: Path) -> None:
    class FakeQueue:
        def __init__(self) -> None:
            self.jobs: list[ReupJob] = []

        def add_job(self, job: ReupJob, *, draft: bool = False) -> str:
            assert draft is False
            self.jobs.append(job)
            return job.id

    class FakeOwner:
        def __init__(self) -> None:
            self.queue = FakeQueue()
            self.runs: list[list[str]] = []

        def run_jobs(self, job_ids: list[str]) -> None:
            self.runs.append(job_ids)

    owner = FakeOwner()
    widget = YouTubeUploadManagerWidget(owner=owner)
    widget.set_channels([_channel("youtube:chan_01")])
    path = _video(tmp_path, "real.mp4")
    widget.add_video_paths([path])
    widget.check_all_videos(True)
    widget.assign_selected_to_channel("youtube:chan_01")

    widget.start_queue()

    assert len(owner.queue.jobs) == 1
    job = owner.queue.jobs[0]
    assert job.platform == "youtube"
    assert job.account_id == "youtube:chan_01"
    assert job.video_path == path
    assert job.options["rights_confirmed"] is True
    assert owner.runs == [[job.id]]
