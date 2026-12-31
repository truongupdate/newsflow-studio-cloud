from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from app.social_manager.auth import PostizCredentials, PostizCredentialStore
from app.social_manager.client import PostizResponse
from app.social_manager.queue_store import PostQueueStore
from app.social_manager.service import SocialManagerService
from app.ui.social.logs_panel import SocialLogsPanel
from app.ui.social.social_manager_tab import SocialManagerTab


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        for key, resp in self.responses.items():
            m, _, frag = key.partition(" ")
            if method == m and frag in url:
                return resp
        return PostizResponse(404, {"message": "no stub"}, "", {})


def _make_tab(tmp_path, responses):
    store = PostizCredentialStore(env_path=tmp_path / ".env")
    store.save_api_key("test-key")
    queue = PostQueueStore(tmp_path / "q.sqlite")

    def factory(creds: PostizCredentials) -> SocialManagerService:
        return SocialManagerService(creds, transport=FakeTransport(responses), queue_store=queue)

    return SocialManagerTab(credential_store=store, queue_store=queue, service_factory=factory)


def _drain(qapp, predicate, *, timeout_s: float = 5.0) -> None:
    """Pump the Qt event loop until ``predicate`` holds or timeout elapses."""
    import time as _time

    deadline = _time.monotonic() + timeout_s
    while _time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        _time.sleep(0.01)
    qapp.processEvents()


def test_tab_constructs_with_four_areas(qapp, tmp_path):
    tab = _make_tab(tmp_path, {})
    try:
        assert tab.tabs.count() == 4
        assert tab.tabs.tabText(0) == "Tài khoản"
        assert tab.tabs.tabText(3) == "Log"
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_logs_panel_filters_by_level(qapp):
    panel = SocialLogsPanel()
    panel.append("info message", "INFO")
    panel.append("error message", "ERROR")

    panel.level_box.setCurrentText("ERROR")
    qapp.processEvents()
    text = panel.view.toPlainText()
    assert "error message" in text
    assert "info message" not in text


def test_connect_loads_integrations_via_worker(qapp, tmp_path):
    responses = {
        "GET /is-connected": PostizResponse(200, {"connected": True}, "", {}),
        "GET /integrations": PostizResponse(
            200,
            [
                {"id": "1", "name": "My TikTok", "identifier": "tiktok", "profile": "me"},
                {"id": "2", "name": "Old FB", "identifier": "facebook", "disabled": True},
            ],
            "",
            {},
        ),
    }
    tab = _make_tab(tmp_path, responses)
    try:
        # Drive the refresh handler directly and wait for the worker to finish.
        tab._on_refresh_integrations()
        _drain(qapp, lambda: tab.integrations_table.rowCount() >= 2)
        assert tab.integrations_table.rowCount() == 2
        # Disabled integration is listed but not selectable as a target.
        assert tab.target_list.count() == 2
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_submit_without_target_logs_warning(qapp, tmp_path):
    tab = _make_tab(tmp_path, {})
    try:
        tab.content_input.setPlainText("hello world")
        tab._on_submit_post()
        qapp.processEvents()
        assert "chọn ít nhất một tài khoản" in tab.logs.view.toPlainText().lower()
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_char_count_warns_over_limit(qapp, tmp_path):
    tab = _make_tab(tmp_path, {})
    try:
        tab.content_input.setPlainText("x" * 300)
        qapp.processEvents()
        assert "vượt giới hạn" in tab.char_count_label.text()
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_add_media_from_url_attaches_ref(qapp, tmp_path):
    responses = {
        "POST /upload-from-url": PostizResponse(
            200, {"id": "m1", "path": "https://uploads.postiz.com/a.png", "name": "a.png"}, "", {}
        ),
    }
    tab = _make_tab(tmp_path, responses)
    try:
        tab.media_url_input.setText("https://cdn.example/a.png")
        tab._on_add_media_url()
        _drain(qapp, lambda: tab.media_list.count() >= 1)
        assert tab.media_list.count() == 1
        assert len(tab._uploaded_media) == 1
        assert tab._uploaded_media[0].id == "m1"
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_submit_post_includes_uploaded_media(qapp, tmp_path):
    captured = {}

    responses = {
        "GET /integrations": PostizResponse(
            200, [{"id": "t1", "name": "TT", "identifier": "tiktok"}], "", {}
        ),
        "POST /posts": PostizResponse(200, [{"postId": "p1", "integration": "t1"}], "", {}),
    }

    class CapturingTransport(FakeTransport):
        def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
            if method == "POST" and url.endswith("/posts"):
                captured["json"] = json
            return super().request(method, url, headers=headers, timeout=timeout, json=json, data=data, files=files, params=params)

    store = PostizCredentialStore(env_path=tmp_path / ".env")
    store.save_api_key("test-key")
    queue = PostQueueStore(tmp_path / "q.sqlite")
    tab = SocialManagerTab(
        credential_store=store,
        queue_store=queue,
        service_factory=lambda c: SocialManagerService(c, transport=CapturingTransport(responses), queue_store=queue),
    )
    try:
        tab._on_refresh_integrations()
        _drain(qapp, lambda: tab.target_list.count() >= 1)
        tab.target_list.item(0).setSelected(True)
        tab.content_input.setPlainText("hello with media")
        # Inject an already-uploaded media ref.
        from app.social_manager.models import MediaRef

        tab._uploaded_media = [MediaRef(id="m1", path="https://uploads.postiz.com/a.mp4")]
        tab._on_submit_post()
        _drain(qapp, lambda: "json" in captured and tab._uploaded_media == [])

        image = captured["json"]["posts"][0]["value"][0]["image"]
        assert image and image[0]["id"] == "m1"
        # Media list cleared after successful post.
        assert tab._uploaded_media == []
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_delete_selected_post_calls_service(qapp, tmp_path):
    from app.social_manager.models import QueueItem

    queue = PostQueueStore(tmp_path / "q.sqlite")
    queue.upsert(QueueItem(post_id="p1", platform="x", content="bye"))
    store = PostizCredentialStore(env_path=tmp_path / ".env")
    store.save_api_key("test-key")
    responses = {"DELETE /posts/": PostizResponse(200, {"id": "p1"}, "", {})}
    tab = SocialManagerTab(
        credential_store=store,
        queue_store=queue,
        service_factory=lambda c: SocialManagerService(c, transport=FakeTransport(responses), queue_store=queue),
    )
    try:
        tab._render_queue_from_store()
        tab.queue_table.setCurrentCell(0, 0)
        tab._on_delete_selected_post()
        _drain(qapp, lambda: tab.queue_table.rowCount() == 0)
        assert tab.queue_table.rowCount() == 0
        assert queue.list() == []
    finally:
        tab.deleteLater()
        qapp.processEvents()


def test_delete_without_selection_warns(qapp, tmp_path):
    tab = _make_tab(tmp_path, {})
    try:
        tab._on_delete_selected_post()
        qapp.processEvents()
        assert "chọn một bài" in tab.logs.view.toPlainText().lower()
    finally:
        tab.deleteLater()
        qapp.processEvents()
