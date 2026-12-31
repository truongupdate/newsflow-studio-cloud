from __future__ import annotations

import json
import logging

import pytest

import app.core.http_retry as http_retry
from app.core.accounts import facebook_account
from app.core.reup.models import ReupJob
from app.core.reup.token_store import TokenVault
from app.core.reup.uploaders import ReupPermanentUploadError, TikTokUploader, YouTubeUploader


class FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = "", headers: dict[str, str] | None = None):
        self.payload = payload if payload is not None else {}
        self.status_code = status_code
        self.text = text
        self.content = b"{}" if payload is not None else b""
        self.headers: dict[str, str] = headers or {}

    def json(self):
        return self.payload


def test_account_graph_get_json_retries_500_then_succeeds(monkeypatch, caplog):
    calls = {"count": 0}

    def fake_request(method, url, *, timeout, **kwargs):
        del method, url, timeout, kwargs
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResponse({"error": "server"}, status_code=500, text="server")
        return FakeResponse({"id": "page_1", "name": "Page Test"})

    monkeypatch.setattr(facebook_account.requests, "request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)
    caplog.set_level(logging.INFO)

    data = facebook_account._get_json(
        "https://graph.facebook.com/v20.0/page_1",
        params={"access_token": "token"},
        timeout=3,
        context="Facebook Page info",
    )

    assert data["id"] == "page_1"
    assert calls["count"] == 2
    assert "HTTP 500 server error" in caplog.text


def test_reup_tiktok_upload_retries_500_init_then_continues(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account("tiktok", "default", {"access_token": "token", "expires_at": 0})
    uploader = TikTokUploader(vault, timeout=3)
    job = ReupJob(
        platform="tiktok",
        account_id="default",
        video_path=str(video),
        title="Title",
        description="Desc",
        tags=["tag"],
        privacy="SELF_ONLY",
        options={"rights_confirmed": True, "tiktok_chunk_size": 8},
    )
    calls = {"init": 0, "upload": 0, "status": 0}
    logs: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout, kwargs
        if str(url).endswith("/post/publish/video/init/"):
            calls["init"] += 1
            if calls["init"] == 1:
                return FakeResponse({"error": {"code": "internal_error"}}, status_code=500, text="server")
            return FakeResponse({"data": {"upload_url": "https://upload.test/file", "publish_id": "pub_1"}})
        if url == "https://upload.test/file" and method == "PUT":
            calls["upload"] += 1
            return FakeResponse({})
        if str(url).endswith("/post/publish/status/fetch/"):
            calls["status"] += 1
            return FakeResponse({"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    result = uploader.uploadVideo(job, on_log=logs.append)

    assert result["remote_id"] == "pub_1"
    assert calls == {"init": 2, "upload": 1, "status": 1}
    assert any("context=TikTok video/init" in item and "HTTP 500" in item for item in logs)


def test_youtube_resumable_upload_resumes_after_500(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    uploader = YouTubeUploader(vault, timeout=3)
    upload_ranges: list[str] = []
    calls = {"upload": 0, "query": 0}
    logs: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout
        assert method == "PUT"
        content_range = kwargs.get("headers", {}).get("Content-Range", "")
        if content_range.startswith("bytes */"):
            calls["query"] += 1
            response = FakeResponse({}, status_code=308)
            response.headers["Range"] = "bytes=0-15"
            return response
        upload_ranges.append(content_range)
        calls["upload"] += 1
        if calls["upload"] <= 3:
            return FakeResponse({"error": "server"}, status_code=500, text="server")
        return FakeResponse({"id": "yt_1"}, status_code=200)

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr("app.core.reup.uploaders.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    result = uploader._put_resumable_file(
        "https://upload.youtube.test/session",
        video,
        token="token",
        mime_type="video/mp4",
        on_progress=None,
        on_log=logs.append,
    )

    assert result["id"] == "yt_1"
    assert calls == {"upload": 4, "query": 1}
    assert upload_ranges[-1] == "bytes 16-31/32"
    assert any("resume" in item.lower() for item in logs)


def test_youtube_resumable_upload_retries_429_then_succeeds(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    uploader = YouTubeUploader(vault, timeout=3)
    calls = {"upload": 0}
    logs: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del method, url, timeout, kwargs
        calls["upload"] += 1
        if calls["upload"] == 1:
            return FakeResponse({"error": "rate limit"}, status_code=429, text="rate limit")
        return FakeResponse({"id": "yt_429"}, status_code=200)

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    result = uploader._put_resumable_file(
        "https://upload.youtube.test/session",
        video,
        token="token",
        mime_type="video/mp4",
        on_progress=None,
        on_log=logs.append,
    )

    assert result["id"] == "yt_429"
    assert calls["upload"] == 2
    assert any("HTTP 429 rate limit" in item for item in logs)


def test_youtube_upload_does_not_retry_401_or_403(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account(
        "youtube",
        "default",
        {
            "access_token": "token",
            "expires_at": 9999999999,
            "refresh_token": "refresh",
            "client_id": "cid",
            "client_secret": "secret",
        },
    )
    uploader = YouTubeUploader(vault, timeout=3)

    def run_case(status_code: int, text: str):
        calls = {"start": 0}

        def fake_request(method, url, *, timeout, **kwargs):
            del method, timeout, kwargs
            assert str(url).startswith("https://www.googleapis.com/upload/youtube/v3/videos")
            calls["start"] += 1
            return FakeResponse({"error": text}, status_code=status_code, text=text)

        monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
        job = ReupJob(
            platform="youtube",
            account_id="default",
            video_path=str(video),
            title="Title",
            options={"rights_confirmed": True},
        )
        with pytest.raises(ReupPermanentUploadError):
            uploader.uploadVideo(job)
        assert calls["start"] == 1

    run_case(401, "invalid token")
    run_case(403, "quotaExceeded permission denied")


def test_youtube_upload_adds_shorts_hashtag_to_title(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account(
        "youtube",
        "default",
        {
            "access_token": "token",
            "expires_at": 9999999999,
            "refresh_token": "refresh",
            "client_id": "cid",
            "client_secret": "secret",
        },
    )
    uploader = YouTubeUploader(vault, timeout=3)
    captured: dict[str, object] = {}

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout
        url = str(url)
        if method == "POST" and url.startswith("https://www.googleapis.com/upload/youtube/v3/videos"):
            captured["body"] = json.loads(kwargs["data"].decode("utf-8"))
            return FakeResponse({}, headers={"Location": "https://upload.youtube.test/session"})
        if method == "PUT" and url == "https://upload.youtube.test/session":
            return FakeResponse({"id": "yt_ok_1"}, status_code=200)
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    uploader.uploadVideo(
        ReupJob(
            platform="youtube",
            account_id="default",
            video_path=str(video),
            title="Breaking title",
            description="Desc",
            tags=["tag"],
            privacy="public",
            options={"rights_confirmed": True},
        )
    )

    assert captured["body"]["snippet"]["title"] == "Breaking title #shorts"
def test_youtube_thumbnail_403_does_not_fail_published_upload(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    thumbnail = tmp_path / "thumb.jpg"
    thumbnail.write_bytes(b"jpeg")
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account(
        "youtube",
        "default",
        {
            "access_token": "token",
            "expires_at": 9999999999,
            "refresh_token": "refresh",
            "client_id": "cid",
            "client_secret": "secret",
        },
    )
    uploader = YouTubeUploader(vault, timeout=3)
    logs: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout, kwargs
        url = str(url)
        if method == "POST" and url.startswith("https://www.googleapis.com/upload/youtube/v3/videos"):
            return FakeResponse({}, headers={"Location": "https://upload.youtube.test/session"})
        if method == "PUT" and url == "https://upload.youtube.test/session":
            return FakeResponse({"id": "yt_ok_1"}, status_code=200)
        if method == "POST" and url.startswith("https://www.googleapis.com/upload/youtube/v3/thumbnails/set"):
            return FakeResponse(
                {"error": {"code": 403, "message": "forbidden"}},
                status_code=403,
                text='{"error":{"code":403,"message":"The authenticated user doesn\'t have permissions to upload and set custom video thumbnails.","errors":[{"domain":"youtube.thumbnail","reason":"forbidden"}]}}',
            )
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr("app.core.reup.uploaders.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    result = uploader.uploadVideo(
        ReupJob(
            platform="youtube",
            account_id="default",
            video_path=str(video),
            title="Title",
            description="Desc",
            tags=["tag"],
            thumbnail_path=str(thumbnail),
            privacy="public",
            options={"rights_confirmed": True},
        ),
        on_log=logs.append,
    )

    assert result["remote_id"] == "yt_ok_1"
    assert result["publish_url"].endswith("yt_ok_1")
    assert result["thumbnail"]["skipped"] is True
    assert any("video vẫn đã đăng thành công" in item for item in logs)


def test_uploader_uses_short_timeout_for_metadata_and_long_for_upload(monkeypatch, tmp_path):
    # Metadata/init requests should use the short timeout; the large file PUT should use
    # the longer upload_timeout so a big upload is not killed prematurely.
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 32)
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account("tiktok", "default", {"access_token": "token", "expires_at": 0})
    uploader = TikTokUploader(vault, timeout=15, upload_timeout=300)
    job = ReupJob(
        platform="tiktok",
        account_id="default",
        video_path=str(video),
        title="Title",
        description="Desc",
        tags=["tag"],
        privacy="SELF_ONLY",
        options={"rights_confirmed": True, "tiktok_chunk_size": 8},
    )
    seen: dict[str, int] = {}

    def fake_request(method, url, *, timeout, **kwargs):
        del kwargs
        url = str(url)
        if url.endswith("/post/publish/video/init/"):
            seen["init"] = timeout
            return FakeResponse({"data": {"upload_url": "https://upload.test/file", "publish_id": "pub_1"}})
        if url == "https://upload.test/file" and method == "PUT":
            seen["upload"] = timeout
            return FakeResponse({})
        if url.endswith("/post/publish/status/fetch/"):
            seen["status"] = timeout
            return FakeResponse({"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    uploader.uploadVideo(job)

    assert seen["init"] == 15
    assert seen["status"] == 15
    assert seen["upload"] == 300


def test_uploader_retry_log_includes_account_context(monkeypatch, tmp_path):
    # Retry log lines must carry the account for triage; never the token.
    video = tmp_path / "video.mp4"
    video.write_bytes(b"0" * 16)
    vault = TokenVault(tmp_path / "accounts.json")
    vault.save_account("tiktok", "acc_42", {"access_token": "supersecrettoken", "expires_at": 0})
    uploader = TikTokUploader(vault, account_id="acc_42", timeout=3)
    job = ReupJob(
        platform="tiktok",
        account_id="acc_42",
        video_path=str(video),
        title="Title",
        options={"rights_confirmed": True, "tiktok_chunk_size": 8},
    )
    logs: list[str] = []
    calls = {"init": 0}

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout, kwargs
        url = str(url)
        if url.endswith("/post/publish/video/init/"):
            calls["init"] += 1
            if calls["init"] == 1:
                return FakeResponse({"error": {"code": "internal_error"}}, status_code=503, text="busy")
            return FakeResponse({"data": {"upload_url": "https://upload.test/file", "publish_id": "pub_1"}})
        if url == "https://upload.test/file" and method == "PUT":
            return FakeResponse({})
        if url.endswith("/post/publish/status/fetch/"):
            return FakeResponse({"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    uploader.uploadVideo(job, on_log=logs.append)

    assert any("account=acc_42" in item and "context=TikTok video/init" in item for item in logs)
    # The access token must never appear in any log line.
    assert all("supersecrettoken" not in item for item in logs)
