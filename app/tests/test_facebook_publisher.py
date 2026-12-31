from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.core.facebook_publisher import (
    FacebookPublishError,
    PublishResult,
    fetch_last_scheduled_post_time,
    publish_auto_news_comment_if_published,
    publish_job,
)
from app.core.facebook_upload_manager import (
    AccountStatus,
    FacebookAccountConfig,
    FacebookUploadPlan,
    PostKind,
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


def _account() -> FacebookAccountConfig:
    return FacebookAccountConfig(
        account_id="page_01",
        page_name="Page 01",
        page_id="100",
        access_token="token",
        status=AccountStatus.READY,
    )


def _video(tmp_path: Path, name: str = "clip.mp4") -> str:
    path = tmp_path / name
    path.write_bytes(b"video-bytes")
    return str(path)


def test_publish_text_post_calls_feed() -> None:
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_text_post("Hello")
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    session = _FakeSession([_FakeResponse({"id": "100_999"})])

    result = publish_job(job, item, plan.account_by_id["page_01"], session=session)

    assert isinstance(result, PublishResult)
    assert result.ok
    assert result.post_id == "100_999"
    assert session.calls[0].endswith("/100/feed")

def test_publish_auto_news_post_adds_comment() -> None:
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_text_post("Tieu de bai bao")
    item.metadata["auto_news_comment"] = "Noi dung bai bao\n\nNguon: VnExpress"
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    session = _FakeSession(
        [
            _FakeResponse({"id": "100_999"}),
            _FakeResponse({"id": "comment_1"}),
        ]
    )

    result = publish_job(job, item, plan.account_by_id["page_01"], session=session)

    assert result.ok
    assert result.raw is not None
    assert result.raw["comment"]["id"] == "comment_1"
    assert session.calls[0].endswith("/100/feed")
    assert session.calls[1].endswith("/100_999/comments")


def test_publish_video_calls_videos(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_items_from_paths([_video(tmp_path)], kind=PostKind.VIDEO)[0]
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    size = Path(item.file_path).stat().st_size
    session = _FakeSession(
        [
            _FakeResponse(
                {
                    "video_id": "vid_1",
                    "upload_session_id": "sess_1",
                    "start_offset": 0,
                    "end_offset": size,
                }
            ),
            _FakeResponse({"start_offset": size, "end_offset": size}),
            _FakeResponse({"success": True}),
            _FakeResponse({"post_id": "999", "status": {"video_status": "ready"}}),
        ]
    )

    result = publish_job(job, item, plan.account_by_id["page_01"], session=session)

    assert result.ok
    assert result.post_id == "100_999"
    assert session.calls[0].endswith("/100/videos")
    assert session.calls[1].endswith("/100/videos")
    assert session.calls[2].endswith("/100/videos")
    assert session.calls[3].endswith("/vid_1")


def test_publish_reel_runs_start_upload_finish(tmp_path: Path) -> None:
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_items_from_paths([_video(tmp_path, "reel.mp4")], kind=PostKind.REEL)[0]
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    session = _FakeSession(
        [
            _FakeResponse({"video_id": "reel_1", "upload_url": "https://rupload/x"}),
            _FakeResponse({"success": True}),
            _FakeResponse({"success": True}),
        ]
    )

    result = publish_job(job, item, plan.account_by_id["page_01"], session=session)

    assert result.ok
    assert result.post_id == "reel_1"
    assert result.post_url == "https://www.facebook.com/reel/reel_1"
    assert session.calls[0].endswith("/100/video_reels")
    assert session.calls[1] == "https://rupload/x"
    assert session.calls[2].endswith("/100/video_reels")


def test_publish_photo_story_uses_story_endpoint(tmp_path: Path) -> None:
    image = tmp_path / "story.jpg"
    image.write_bytes(b"jpg")
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_items_from_paths([image], kind=PostKind.STORY)[0]
    item.message = "Story caption"
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    session = _FakeSession(
        [
            _FakeResponse({"id": "photo_1"}),
            _FakeResponse({"post_id": "story_1"}),
        ]
    )

    result = publish_job(job, item, plan.account_by_id["page_01"], session=session)

    assert result.ok
    assert result.post_id == "story_1"
    assert session.calls[0].endswith("/100/photos")
    assert session.calls[1].endswith("/100/photo_stories")


def test_publish_raises_on_graph_error() -> None:
    plan = FacebookUploadPlan(accounts=[_account()])
    item = plan.add_text_post("Hello")
    plan.assign_account([item.item_id], "page_01")
    job = plan.build_queue()[0]
    session = _FakeSession([_FakeResponse({"error": {"message": "bad token"}}, status_code=400)])

    with pytest.raises(FacebookPublishError):
        publish_job(job, item, plan.account_by_id["page_01"], session=session)

def test_fetch_last_scheduled_post_time_reads_page_schedule() -> None:
    session = _FakeSession(
        [
            _FakeResponse(
                {
                    "data": [
                        {
                            "created_time": "2026-06-12T10:00:00+0000",
                            "scheduled_publish_time": "2026-06-12T11:00:00+00:00",
                        }
                    ]
                }
            )
        ]
    )

    result = fetch_last_scheduled_post_time(_account(), session=session)

    assert result is not None
    assert result.isoformat() == "2026-06-12T11:00:00+00:00"
    assert session.calls[0].endswith("/100/scheduled_posts")


def test_deferred_auto_news_comment_waits_until_scheduled_post_is_published() -> None:
    session = _FakeSession(
        [
            _FakeResponse(
                {
                    "id": "100_999",
                    "is_published": False,
                    "scheduled_publish_time": 1782313585,
                    "permalink_url": "https://facebook.test/post/999",
                }
            )
        ]
    )

    result = publish_auto_news_comment_if_published(
        "100_999",
        "Noi dung tom tat",
        _account(),
        session=session,
    )

    assert not result.ok
    assert result.message == "not_published"
    assert session.calls == ["https://graph.facebook.com/v25.0/100_999"]

def test_deferred_auto_news_comment_posts_when_scheduled_post_is_live() -> None:
    session = _FakeSession(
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

    result = publish_auto_news_comment_if_published(
        "100_999",
        "Noi dung tom tat",
        _account(),
        session=session,
    )

    assert result.ok
    assert result.post_id == "comment_1"
    assert session.calls[0].endswith("/100_999")
    assert session.calls[1].endswith("/100_999/comments")

def test_manager_start_queue_publishes_with_injected_session(tmp_path: Path) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    app = QApplication.instance()
    from app.ui.facebook_upload_manager import FacebookUploadManagerWidget

    widget = FacebookUploadManagerWidget(accounts=[_account()])
    widget._publish_session = _FakeSession([_FakeResponse({"id": "100_1"})])
    item = widget.add_blank_post()
    item.message = "Hello"
    widget.plan.assign_account([item.item_id], "page_01")
    widget.build_queue()

    widget.start_queue(publish=True)
    deadline = time.time() + 5
    while widget.plan.jobs[0].status.value != "Posted" and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert widget.plan.jobs[0].status.value == "Posted"
    assert widget.plan.items[0].status.value == "Posted"
