from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import QApplication, QScrollArea

from app.core.accounts.models import SocialAccount, SocialAccountStatus
from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.facebook_upload_manager import (
    AccountStatus,
    FacebookAccountConfig,
    ItemStatus,
    JobStatus,
    PostKind,
)
from app.core.i18n import current_language, set_language
from app.ui.facebook_upload_manager import FacebookUploadManagerWidget
from app.ui.reup_tab import ReupTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _video(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"video")
    return str(path)


def _account(
    account_id: str,
    *,
    status: AccountStatus = AccountStatus.READY,
) -> FacebookAccountConfig:
    return FacebookAccountConfig(
        account_id=account_id,
        page_name=account_id,
        page_id=f"{account_id}-id",
        access_token="token",
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )

class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload

class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def post(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append(url)
        return self._responses.pop(0)

    def get(self, url: str, **kwargs) -> _FakeResponse:
        self.calls.append(url)
        return self._responses.pop(0)

def _wait_until(qapp, predicate, *, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    qapp.processEvents()


def test_widget_constructs_required_controls(qapp) -> None:
    widget = FacebookUploadManagerWidget()

    for object_name in [
        "choose_folder_button",
        "add_media_button",
        "add_post_button",
        "reload_folder_button",
        "add_account_button",
        "set_account_button",
        "set_kind_button",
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
        "Pages",
        "Post Manager",
        "Auto News Posts",
        "Logs",
        "Settings",
    ]
    assert widget.item_table.columnCount() == 13
    assert widget.item_table.horizontalHeaderItem(2).text() == "Type"
    assert widget.item_table.horizontalHeaderItem(7).text() == "Assigned page"


def test_auto_news_settings_are_kept_in_settings_surface(qapp) -> None:
    widget = FacebookUploadManagerWidget()

    assert widget.auto_news_inline_settings.isHidden()
    assert widget.auto_news_pages_table.isHidden()
    assert widget.auto_news_publish_kind_combo.findData(PostKind.STORY.value) >= 0
    assert "Setting:" in widget.auto_news_setting_summary.text()

def test_auto_news_settings_persist_after_reopening_tool(qapp) -> None:
    class _MemoryConfig:
        def __init__(self) -> None:
            self.ui_tab_settings: dict[str, dict] = {}
            self.save_count = 0

        def save(self) -> None:
            self.save_count += 1

    config = _MemoryConfig()

    class _Owner:
        def __init__(self, config) -> None:
            self.config = config

    widget = FacebookUploadManagerWidget(owner=_Owner(config))
    widget.set_accounts([_account("page_01"), _account("page_02")])
    for row in range(widget.auto_news_pages_table.rowCount()):
        account_id = widget.auto_news_pages_table.item(row, 2).text().replace("-id", "")
        widget.auto_news_pages_table.item(row, 0).setCheckState(
            Qt.CheckState.Checked if account_id == "page_02" else Qt.CheckState.Unchecked
        )
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_02"))
    widget.auto_news_limit_spin.setValue(7)
    widget.auto_news_gap_spin.setValue(45)
    widget.auto_news_start_edit.setDateTime(QDateTime(2026, 6, 25, 10, 5, 0))
    widget.auto_news_publish_kind_combo.setCurrentIndex(
        widget.auto_news_publish_kind_combo.findData(PostKind.STORY.value)
    )
    widget.auto_news_include_comment_checkbox.setChecked(False)
    widget.auto_news_fallback_to_post_checkbox.setChecked(False)
    widget.auto_news_use_feed_settings_checkbox.setChecked(False)

    widget._save_auto_news_settings()

    reopened = FacebookUploadManagerWidget(owner=_Owner(config))
    reopened.set_accounts([_account("page_01"), _account("page_02")])

    assert config.save_count == 1
    assert reopened._selected_auto_news_account_ids() == ["page_02"]
    assert reopened.auto_news_page_combo.currentData() == "page_02"
    assert reopened.auto_news_limit_spin.value() == 7
    assert reopened.auto_news_gap_spin.value() == 45
    assert reopened.auto_news_start_edit.dateTime().toString("yyyy-MM-dd HH:mm") == "2026-06-25 10:05"
    assert reopened.auto_news_publish_kind_combo.currentData() == PostKind.STORY.value
    assert not reopened.auto_news_include_comment_checkbox.isChecked()
    assert not reopened.auto_news_fallback_to_post_checkbox.isChecked()
    assert not reopened.auto_news_use_feed_settings_checkbox.isChecked()

def test_auto_news_settings_persist_without_owner_config(qapp, monkeypatch) -> None:
    from app.ui import facebook_upload_manager as manager_module

    class _MemoryConfig:
        def __init__(self) -> None:
            self.ui_tab_settings: dict[str, dict] = {}
            self.save_count = 0

        def save(self) -> None:
            self.save_count += 1

    config = _MemoryConfig()
    monkeypatch.setattr(manager_module.AppConfig, "load", classmethod(lambda cls: config))

    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02")])
    for row in range(widget.auto_news_pages_table.rowCount()):
        account_id = widget.auto_news_pages_table.item(row, 2).text().replace("-id", "")
        widget.auto_news_pages_table.item(row, 0).setCheckState(
            Qt.CheckState.Checked if account_id == "page_02" else Qt.CheckState.Unchecked
        )
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_02"))
    widget.auto_news_limit_spin.setValue(9)
    widget.auto_news_gap_spin.setValue(35)
    widget.auto_news_use_feed_settings_checkbox.setChecked(False)

    assert widget._save_auto_news_settings()

    reopened = FacebookUploadManagerWidget()
    reopened.set_accounts([_account("page_01"), _account("page_02")])

    assert config.save_count == 1
    assert reopened._selected_auto_news_account_ids() == ["page_02"]
    assert reopened.auto_news_limit_spin.value() == 9
    assert reopened.auto_news_gap_spin.value() == 35
    assert not reopened.auto_news_use_feed_settings_checkbox.isChecked()

def test_widget_facebook_tabs_use_accented_vietnamese_when_language_is_vi(qapp) -> None:
    previous_language = current_language()
    try:
        set_language("vi")
        widget = FacebookUploadManagerWidget()

        assert widget.tabs.tabText(1) == "Quản lý bài đăng"
        assert widget.tabs.tabText(2) == "Tin tự động"
    finally:
        set_language(previous_language)

def test_auto_news_tab_builds_article_posts_and_queue(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02")])
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_01"))
    widget.auto_news_gap_spin.setValue(20)
    widget.auto_news_limit_spin.setValue(2)
    widget.auto_news_start_edit.setDateTime(QDateTime(2026, 6, 23, 20, 0, 0))

    added = widget.create_auto_news_posts_from_articles(
        [
            {
                "id": 1,
                "title": "TPHCM mở thêm tuyến metro",
                "content": "Nội dung bài báo thứ nhất.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "published_at": datetime(2026, 6, 23, 8, 30),
                "url": "https://example.com/a",
            },
            {
                "id": 2,
                "title": "Hà Nội mưa lớn",
                "summary": "Tóm tắt bài báo thứ hai.",
                "source_name": "Dân Trí",
                "category": "xa-hoi",
                "publish_date": "2026-06-23 09:00:00",
                "url": "https://example.com/b",
            },
        ]
    )
    jobs = widget.build_queue()

    assert len(added) == 2
    assert widget.item_table.rowCount() == 2
    assert widget.plan.items[0].title == "TPHCM mở thêm tuyến metro"
    assert widget.plan.items[0].message == "TPHCM mở thêm tuyến metro"
    assert "Nội dung bài báo thứ nhất." in widget.plan.items[0].metadata["auto_news_comment"]
    assert "Nguồn: VnExpress" in widget.plan.items[0].metadata["auto_news_comment"]
    assert widget.plan.items[0].assigned_account_id == "page_01"
    assert widget.plan.items[0].schedule_time is not None
    assert widget.plan.items[0].schedule_time > datetime.now()
    assert widget.plan.items[1].schedule_time == widget.plan.items[0].schedule_time + timedelta(minutes=20)
    assert len(jobs) == 2

def test_auto_news_start_posts_one_latest_article_now_and_keeps_auto_loop(qapp, monkeypatch) -> None:
    from app.ui import facebook_upload_manager as manager_module

    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_01"))
    widget.auto_news_gap_spin.setValue(30)
    widget.auto_news_limit_spin.setValue(2)
    loads = [
        [
            {
                "id": "fresh-1",
                "title": "Tin moi nhat lan 1",
                "content": "Noi dung bai bao.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/fresh-1",
            }
        ],
        [
            {
                "id": "fresh-2",
                "title": "Tin moi nhat lan 2",
                "content": "Noi dung bai bao 2.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/fresh-2",
            },
            {
                "id": "fresh-1",
                "title": "Tin moi nhat lan 1",
                "content": "Da dang roi nen bo qua.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/fresh-1",
            },
        ],
    ]
    load_calls: list[tuple[int, bool]] = []

    def fake_load_news_articles_for_facebook(*, limit: int, use_news_feed_settings: bool):
        load_calls.append((limit, use_news_feed_settings))
        return loads.pop(0)

    calls: list[tuple[bool | None, bool, list[str]]] = []
    monkeypatch.setattr(
        manager_module,
        "load_news_articles_for_facebook",
        fake_load_news_articles_for_facebook,
    )
    widget.start_queue = (  # type: ignore[method-assign]
        lambda *, publish=None, rebuild=True: calls.append(
            (publish, rebuild, [job.item_id for job in widget.plan.jobs])
        )
    )

    widget.start_auto_news_posts()
    _wait_until(qapp, lambda: len(calls) == 1)
    widget._run_auto_news_cycle()
    _wait_until(qapp, lambda: len(calls) == 2)
    widget.stop_auto_news_posts()

    assert load_calls == [(50, True), (50, True)]
    assert [call[0:2] for call in calls] == [(True, False), (True, False)]
    assert len(widget.plan.items) == 2
    assert [item.message for item in widget.plan.items] == [
        "Tin moi nhat lan 1",
        "Tin moi nhat lan 2",
    ]
    assert all(item.schedule_time is None for item in widget.plan.items)
    assert all(job.schedule_time is None for job in widget.plan.jobs)
    assert not widget._auto_news_running

def test_auto_news_start_uses_gap_minutes_schedule(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_01"))
    widget.auto_news_gap_spin.setValue(30)
    widget.auto_news_limit_spin.setValue(2)
    widget.auto_news_start_edit.setDateTime(QDateTime(2026, 6, 23, 20, 0, 0))
    widget._auto_news_articles = [
        {
            "id": 1,
            "title": "Tin đăng ngay",
            "content": "Nội dung bài báo.",
            "source_name": "VnExpress",
            "category": "thoi-su",
            "url": "https://example.com/scheduled-1",
        },
        {
            "id": 2,
            "title": "Tin theo lich 2",
            "content": "Noi dung bai bao 2.",
            "source_name": "VnExpress",
            "category": "thoi-su",
            "url": "https://example.com/scheduled-2",
        },
    ]
    calls: list[bool | None] = []
    widget.start_queue = lambda *, publish=None, rebuild=True: calls.append(publish)  # type: ignore[method-assign]

    added = widget.create_auto_news_posts(start_immediately=False, reload_articles=False)

    assert calls == []
    assert len(added) == 2
    assert len(widget.plan.items) == 2
    assert widget.plan.items[0].status is ItemStatus.SCHEDULED
    assert widget.plan.items[0].schedule_time is not None
    assert widget.plan.items[1].schedule_time == widget.plan.items[0].schedule_time + timedelta(minutes=30)
    assert widget.plan.jobs[0].schedule_time == widget.plan.items[0].schedule_time
    assert widget.plan.jobs[1].schedule_time == widget.plan.items[1].schedule_time

def test_auto_news_start_reloads_articles_and_publishes_only_new_jobs(qapp, monkeypatch) -> None:
    from app.ui import facebook_upload_manager as manager_module

    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_01"))
    widget.auto_news_limit_spin.setValue(1)

    stale_item = widget.plan.add_text_post("Tin cu trong queue")
    stale_item.assigned_account_id = "page_01"
    stale_item.metadata.update(
        {
            "auto_news_post": "1",
            "source_article_id": "old",
            "source_article_url": "https://example.com/old",
        }
    )
    widget.build_queue([stale_item.item_id], allow_fanout=False)
    old_job_id = widget.plan.jobs[0].job_id
    widget._auto_news_articles = [
        {
            "id": "cached",
            "title": "Tin cache cu",
            "content": "Khong duoc dung cache nay.",
            "url": "https://example.com/cached",
        }
    ]

    def fake_load_news_articles_for_facebook(*, limit: int, use_news_feed_settings: bool):
        assert limit >= 50
        return [
            {
                "id": "old",
                "title": "Tin cu trong queue",
                "content": "Bi trung nen bo qua.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/old",
            },
            {
                "id": "fresh",
                "title": "Tin moi can dang",
                "content": "Noi dung moi.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/fresh",
            },
        ]

    calls: list[tuple[bool | None, bool, list[str]]] = []
    monkeypatch.setattr(
        manager_module,
        "load_news_articles_for_facebook",
        fake_load_news_articles_for_facebook,
    )
    widget.start_queue = (  # type: ignore[method-assign]
        lambda *, publish=None, rebuild=True: calls.append(
            (publish, rebuild, [job.item_id for job in widget.plan.jobs])
        )
    )

    widget.start_auto_news_posts()
    _wait_until(qapp, lambda: bool(calls))
    widget.stop_auto_news_posts()

    assert calls == [(True, False, [widget.plan.items[-1].item_id])]
    assert widget.plan.items[-1].message == "Tin moi can dang"
    assert widget.plan.items[-1].metadata["source_article_url"] == "https://example.com/fresh"
    assert all(job.job_id != old_job_id for job in widget.plan.jobs)
    assert all(job.status is JobStatus.DRAFT for job in widget.plan.jobs)
    assert all(job.schedule_time is None for job in widget.plan.jobs)

def test_auto_news_start_refreshes_sources_before_loading_articles(qapp, monkeypatch) -> None:
    from app.ui import facebook_upload_manager as manager_module

    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    widget.auto_news_page_combo.setCurrentIndex(widget.auto_news_page_combo.findData("page_01"))

    calls: list[str] = []
    refresh_started = threading.Event()
    refresh_continue = threading.Event()

    def fake_refresh(self) -> int:
        calls.append("refresh")
        refresh_started.set()
        refresh_continue.wait(timeout=2)
        return 2

    def fake_load_news_articles_for_facebook(*, limit: int, use_news_feed_settings: bool):
        calls.append("load")
        return [
            {
                "id": "fresh",
                "title": "Tin moi sau khi crawl",
                "content": "Noi dung moi.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/fresh",
            }
        ]

    monkeypatch.setattr(
        manager_module.FacebookUploadManagerWidget,
        "_refresh_auto_news_sources_for_auto_news",
        fake_refresh,
        raising=False,
    )
    monkeypatch.setattr(
        manager_module,
        "load_news_articles_for_facebook",
        fake_load_news_articles_for_facebook,
    )
    widget.start_queue = lambda *, publish=None, rebuild=True: calls.append("publish")  # type: ignore[method-assign]

    widget.start_auto_news_posts()
    _wait_until(qapp, lambda: refresh_started.is_set())
    assert calls == ["refresh"]
    refresh_continue.set()
    _wait_until(qapp, lambda: "publish" in calls)
    widget.stop_auto_news_posts()

    assert calls[:2] == ["refresh", "load"]
    assert calls[-1] == "publish"

def test_auto_news_posts_deferred_comment_for_scheduled_live_post(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    item = widget.plan.add_text_post("Tin hen gio")
    item.assigned_account_id = "page_01"
    item.schedule_time = datetime.now() - timedelta(minutes=5)
    item.metadata.update(
        {
            "auto_news_post": "1",
            "auto_news_comment": "Noi dung tom tat bai bao\n\nNguon: VnExpress",
            "auto_news_comment_pending": "1",
            "auto_news_comment_status": "pending",
            "auto_news_comment_due_at": item.schedule_time.isoformat(),
            "facebook_post_id": "100_999",
        }
    )
    widget._publish_session = _FakeSession(
        [
            _FakeResponse(
                {
                    "id": "100_999",
                    "is_published": True,
                    "permalink_url": "https://facebook.test/post/999",
                }
            ),
            _FakeResponse({"id": "comment_1"}),
        ]
    )

    posted = widget.process_due_auto_news_comments()

    assert posted == 1
    assert item.metadata["auto_news_comment_status"] == "posted"
    assert item.metadata["auto_news_comment_pending"] == "0"
    assert item.metadata["auto_news_comment_id"] == "comment_1"
    assert widget._publish_session.calls[0].endswith("/100_999")
    assert widget._publish_session.calls[1].endswith("/100_999/comments")

def test_auto_news_immediate_post_marks_comment_posted(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    widget._publish_session = _FakeSession(
        [_FakeResponse({"id": "100_999"}), _FakeResponse({"id": "comment_1"})]
    )
    item = widget.plan.add_text_post("Tin dang ngay")
    item.metadata["auto_news_comment"] = "Noi dung tom tat bai bao\n\nNguon: VnExpress"
    widget.plan.assign_account([item.item_id], "page_01")
    widget.build_queue([item.item_id], allow_fanout=False)

    widget.start_queue(publish=True, rebuild=False)
    _wait_until(qapp, lambda: widget.plan.jobs[0].status is JobStatus.POSTED)

    assert widget.plan.jobs[0].status is JobStatus.POSTED
    assert item.status is ItemStatus.POSTED
    assert item.metadata["facebook_post_id"] == "100_999"
    assert item.metadata["auto_news_comment_status"] == "posted"
    assert item.metadata["auto_news_comment_id"] == "comment_1"
    assert widget._publish_session.calls[0].endswith("/page_01-id/feed")
    assert widget._publish_session.calls[1].endswith("/100_999/comments")

def test_auto_news_comment_timer_runs_scan_in_background_thread(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    main_thread = threading.current_thread().name
    seen_threads: list[str] = []

    def fake_scan() -> int:
        seen_threads.append(threading.current_thread().name)
        return 0

    widget.process_due_auto_news_comments = fake_scan  # type: ignore[method-assign]

    assert widget.process_due_auto_news_comments_async()
    _wait_until(qapp, lambda: not widget._auto_news_comment_running)

    assert seen_threads
    assert seen_threads[0] != main_thread

def test_auto_news_tab_can_target_multiple_pages(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02")])
    widget.auto_news_gap_spin.setValue(15)
    widget.auto_news_limit_spin.setValue(1)
    widget.auto_news_start_edit.setDateTime(QDateTime(2026, 6, 23, 20, 0, 0))
    for row in range(widget.auto_news_pages_table.rowCount()):
        widget.auto_news_pages_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    added = widget.create_auto_news_posts_from_articles(
        [
            {
                "id": 1,
                "title": "Tin rieng page 1",
                "content": "Noi dung bai bao page 1.",
                "source_name": "VnExpress",
                "category": "thoi-su",
                "url": "https://example.com/a",
            },
            {
                "id": 2,
                "title": "Tin rieng page 2",
                "content": "Noi dung bai bao page 2.",
                "source_name": "Dan Tri",
                "category": "xa-hoi",
                "url": "https://example.com/b",
            },
        ]
    )

    assert len(added) == 2
    assert [item.assigned_account_id for item in added] == ["page_01", "page_02"]
    assert [item.message for item in added] == ["Tin rieng page 1", "Tin rieng page 2"]
    assert [item.metadata["source_article_url"] for item in added] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert "Noi dung bai bao page 1." in added[0].metadata["auto_news_comment"]
    assert "Noi dung bai bao page 2." in added[1].metadata["auto_news_comment"]


def test_detail_panel_layout_stays_scrollable_in_narrow_view(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    widget.resize(680, 520)
    qapp.processEvents()

    scroll_area = widget.findChild(QScrollArea, "facebook_detail_scroll_area")

    assert scroll_area is not None
    assert scroll_area.widgetResizable()
    assert widget.preview_label.maximumHeight() <= 150
    assert widget.detail_message_edit.minimumHeight() >= 90
    assert widget.detail_item_log.minimumHeight() >= 90
    assert widget.detail_file_label.wordWrap()


def test_supports_post_video_and_reel_kinds(qapp) -> None:
    widget = FacebookUploadManagerWidget()
    assert {widget.kind_filter.itemData(i) for i in range(widget.kind_filter.count())} >= {
        "",
        PostKind.POST.value,
        PostKind.VIDEO.value,
        PostKind.REEL.value,
    }
    post = widget.add_blank_post()
    assert post.kind is PostKind.POST


def test_add_media_assign_schedule_and_build_reel_queue(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02")])
    paths = [_video(tmp_path, f"clip_{index}.mp4") for index in range(4)]
    widget.add_media_paths(paths)
    widget.check_all_items(True)
    widget.apply_kind_to_selected(PostKind.REEL)

    changed = widget.bulk_assign_selected("round_robin", ["page_01", "page_02"])
    start_time = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 20:00")
    scheduled = widget.apply_fixed_gap_schedule_to_selected(start_time, 30)
    jobs = widget.build_queue()
    dry_run = widget.dry_run()

    assert changed == 4
    assert scheduled == 4
    assert len(jobs) == 4
    assert dry_run.ok
    assert all(job.kind is PostKind.REEL for job in jobs)
    assert [job.account_id for job in jobs] == ["page_01", "page_02", "page_01", "page_02"]


def test_random_gap_schedule_from_widget_keeps_posts_spaced(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01")])
    paths = [_video(tmp_path, f"random_reel_{index}.mp4") for index in range(3)]
    widget.add_media_paths(paths)
    widget.check_all_items(True)

    start = datetime(2026, 6, 25, 22, 0)
    scheduled = widget.apply_fixed_gap_random_schedule_to_selected(
        start,
        gap_minutes=20,
        random_jitter_minutes=5,
        seed=9,
    )
    times = [item.schedule_time for item in widget.plan.items]

    assert scheduled == 3
    assert times[0] == start
    assert all(
        later is not None and earlier is not None and later - earlier >= timedelta(minutes=20)
        for earlier, later in zip(times, times[1:], strict=False)
    )


def test_duplicate_item_rows_can_target_three_accounts(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02"), _account("page_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.item_table.selectRow(0)

    assert widget.duplicate_selected_items() == 1
    assert widget.duplicate_selected_items() == 1

    widget.check_all_items(True)
    widget.apply_kind_to_selected(PostKind.REEL)
    assert widget.bulk_assign_selected("round_robin", ["page_01", "page_02", "page_03"]) == 3
    jobs = widget.build_queue()

    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["page_01", "page_02", "page_03"]
    by_id = widget.plan.item_by_id
    assert [by_id[job.item_id].file_path for job in jobs] == [path, path, path]


def test_checked_pages_fanout_single_video_when_building_queue(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02"), _account("page_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.check_all_items(True)
    widget.apply_kind_to_selected(PostKind.REEL)
    for row in range(widget.account_table.rowCount()):
        widget.account_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    jobs = widget.build_queue()

    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["page_01", "page_02", "page_03"]
    by_id = widget.plan.item_by_id
    assert [by_id[job.item_id].file_path for job in jobs] == [path, path, path]


def test_start_queue_rebuilds_after_pages_are_checked(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_account("page_01"), _account("page_02"), _account("page_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.check_all_items(True)
    widget.apply_kind_to_selected(PostKind.REEL)
    widget.assign_selected_to_account("page_01")
    widget.build_queue()

    for row in range(widget.account_table.rowCount()):
        widget.account_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
    widget.start_queue(publish=False)

    assert [job.account_id for job in widget.plan.jobs] == ["page_01", "page_02", "page_03"]


def test_assign_ready_page_to_many_rows(qapp, tmp_path: Path) -> None:
    widget = FacebookUploadManagerWidget()
    accounts = [_account("page_01"), _account("page_bad", status=AccountStatus.NEED_LOGIN)]
    widget.set_accounts(accounts)
    paths = [_video(tmp_path, "one.mp4"), _video(tmp_path, "two.mp4")]

    added = widget.add_media_paths(paths)
    for row in range(widget.item_table.rowCount()):
        widget.item_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    changed = widget.assign_selected_to_account("page_01")

    assert len(added) == 2
    assert changed == 2
    assert widget.item_table.rowCount() == 2
    assert [item.assigned_account_id for item in widget.plan.items] == ["page_01", "page_01"]
    assert widget.item_table.item(0, 7).text() == "page_01"

def test_refresh_accounts_from_owner_merges_real_page_token(qapp) -> None:
    class Owner:
        def cached_social_accounts(self, platform: str = "") -> list[SocialAccount]:
            assert platform == "facebook"
            return [
                SocialAccount(
                    id="facebook-reels:123",
                    platform="facebook-reels",
                    display_name="Real Page",
                    account_id="123",
                    page_id="123",
                    status=SocialAccountStatus.CONNECTED.value,
                    metadata={"graph_version": "v20.0", "can_post": True},
                )
            ]

        def cached_vault_accounts(self, platform: str) -> list[str]:
            assert platform == "facebook"
            return ["facebook-reels:123"]

        def load_facebook_account_secret(self, account_id: str) -> dict:
            assert account_id == "facebook-reels:123"
            return {"page_access_token": "real-token", "page_id": "123", "graph_version": "v20.0"}

    widget = FacebookUploadManagerWidget(owner=Owner())

    widget.refresh_accounts_from_owner()

    assert len(widget.plan.accounts) == 1
    account = widget.plan.accounts[0]
    assert account.page_name == "Real Page"
    assert account.page_id == "123"
    assert account.access_token == "real-token"
    assert account.graph_version == "v25.0"
    assert widget.account_table.item(0, 4).text() == "OK"


def test_reup_facebook_manager_page_routes_to_unified_manager(qapp, tmp_path: Path) -> None:
    tab = ReupTab(AppDatabase(tmp_path / "reup.sqlite"), AppConfig())

    tab.select_page("facebook-manager")

    assert isinstance(tab.page_by_key["facebook-manager"], FacebookUploadManagerWidget)
    assert isinstance(tab.tabs.currentWidget(), FacebookUploadManagerWidget)
    tab.shutdown()
