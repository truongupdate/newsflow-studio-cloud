from __future__ import annotations

import pytest

from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import PostizHttpClient, PostizResponse
from app.social_manager.exceptions import PostizValidationError
from app.social_manager.media import MediaService, sniff_mime

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
TXT_BYTES = b"just some text not media"


class FakeTransport:
    def __init__(self, response: PostizResponse):
        self.response = response
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
        self.calls.append({"method": method, "url": url, "json": json, "files": files})
        return self.response


def _service(response: PostizResponse) -> tuple[MediaService, FakeTransport]:
    transport = FakeTransport(response)
    client = PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=transport)
    return MediaService(client), transport


def _media_response(media_id="m1"):
    return PostizResponse(
        status_code=200,
        json_body={"id": media_id, "path": f"https://uploads.postiz.com/{media_id}.png", "name": f"{media_id}.png"},
        text="",
        headers={},
    )


def test_sniff_mime_detects_known_types(tmp_path):
    png = tmp_path / "a.png"
    png.write_bytes(PNG_BYTES)
    mp4 = tmp_path / "b.mp4"
    mp4.write_bytes(MP4_BYTES)
    assert sniff_mime(png) == "image/png"
    assert sniff_mime(mp4) == "video/mp4"


def test_upload_file_sends_multipart_and_returns_media(tmp_path):
    img = tmp_path / "photo.png"
    img.write_bytes(PNG_BYTES)
    service, transport = _service(_media_response("img-1"))

    media = service.upload_file(img)

    assert media.id == "img-1"
    assert transport.calls[0]["method"] == "POST"
    assert transport.calls[0]["url"].endswith("/upload")
    assert transport.calls[0]["files"] is not None


def test_upload_file_rejects_disallowed_mime_before_sending(tmp_path):
    bad = tmp_path / "note.txt"
    bad.write_bytes(TXT_BYTES)
    service, transport = _service(_media_response())

    with pytest.raises(PostizValidationError):
        service.upload_file(bad)
    # No network call was made.
    assert transport.calls == []


def test_upload_file_rejects_missing_file(tmp_path):
    service, _ = _service(_media_response())
    with pytest.raises(PostizValidationError):
        service.upload_file(tmp_path / "nope.png")


def test_upload_from_url_requires_https(tmp_path):
    service, transport = _service(_media_response())
    with pytest.raises(PostizValidationError):
        service.upload_from_url("http://insecure.example/a.png")
    assert transport.calls == []


def test_upload_from_url_posts_json(tmp_path):
    service, transport = _service(_media_response("u1"))
    media = service.upload_from_url("https://cdn.example/a.png")
    assert media.id == "u1"
    assert transport.calls[0]["json"] == {"url": "https://cdn.example/a.png"}


def test_upload_many_reports_progress_per_file(tmp_path):
    files = []
    for i in range(3):
        f = tmp_path / f"img{i}.jpg"
        f.write_bytes(JPEG_BYTES)
        files.append(f)
    service, _ = _service(_media_response("m"))

    progress: list[tuple[int, int, str]] = []
    results = service.upload_many(files, max_workers=2, on_progress=lambda d, t, n: progress.append((d, t, n)))

    assert len(results) == 3
    assert progress[-1][0] == 3 and progress[-1][1] == 3


def test_upload_many_validates_all_before_uploading(tmp_path):
    good = tmp_path / "ok.png"
    good.write_bytes(PNG_BYTES)
    bad = tmp_path / "bad.txt"
    bad.write_bytes(TXT_BYTES)
    service, transport = _service(_media_response())

    with pytest.raises(PostizValidationError):
        service.upload_many([good, bad])
    # Rejected before any upload network call.
    assert transport.calls == []
