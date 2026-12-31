from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.ai_video_provider import AiVideoProviderRegistry
from app.core.config import AppConfig
from app.providers.api_video_provider import (
    ApiVideoProvider,
    ApiVideoProviderConfig,
    CustomApiVideoProvider,
    build_api_video_config,
)
from app.providers.grok_style_provider import GrokStyleVideoProvider
from app.providers.veo_style_provider import VeoStyleVideoProvider
from app.providers.video_provider_base import VideoGenerationRequest


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, content: bytes | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""
        self._content = content or b""

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload

    def iter_content(self, chunk_size: int = 1 << 16):
        for start in range(0, len(self._content), chunk_size):
            yield self._content[start : start + chunk_size]


@pytest.fixture
def configured_provider() -> ApiVideoProvider:
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="secret-key",
        model="video-model-1",
        poll_interval_seconds=0.0,
        poll_timeout_seconds=5.0,
    )
    return ApiVideoProvider(config=config)


def _patch_http(monkeypatch, *, post, get):
    monkeypatch.setattr("app.providers.api_video_provider.requests.post", post)
    monkeypatch.setattr("app.providers.api_video_provider.requests.get", get)
    monkeypatch.setattr("app.providers.api_video_provider.time.sleep", lambda *_a, **_k: None)


def test_text_to_video_submit_poll_download(monkeypatch, tmp_path, configured_provider):
    calls = {"post": [], "get": []}

    def fake_post(url, **kwargs):
        calls["post"].append((url, kwargs))
        assert kwargs["headers"]["Authorization"] == "Bearer secret-key"
        body = kwargs["json"]
        assert body["prompt"] == "a cat surfing"
        assert body["mode"] == "text_to_video"
        assert body["model"] == "video-model-1"
        return FakeResponse(200, {"id": "job-123", "status": "queued"})

    def fake_get(url, **kwargs):
        calls["get"].append((url, kwargs))
        if url.endswith("/video/generations/job-123") and len(calls["get"]) == 1:
            return FakeResponse(200, {"status": "processing"})
        if url.endswith("/video/generations/job-123"):
            return FakeResponse(
                200,
                {"status": "succeeded", "outputs": [{"video_url": "https://cdn.example.com/out.mp4"}]},
            )
        if url == "https://cdn.example.com/out.mp4":
            return FakeResponse(200, content=b"MP4DATA")
        raise AssertionError(f"unexpected GET {url}")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    request = VideoGenerationRequest(prompt="a cat surfing", output_dir=str(tmp_path))
    result = configured_provider.generate(request)

    assert result.status == "done"
    assert len(result.output_paths) == 1
    out_file = Path(result.output_paths[0])
    assert out_file.exists()
    assert out_file.read_bytes() == b"MP4DATA"
    # Submitted once, polled twice (processing then succeeded).
    assert len(calls["post"]) == 1
    assert len([c for c in calls["get"] if "video/generations/job-123" in c[0]]) == 2


def test_inline_output_url_no_polling(monkeypatch, tmp_path, configured_provider):
    def fake_post(url, **kwargs):
        return FakeResponse(
            200,
            {"status": "succeeded", "video_url": "https://cdn.example.com/inline.mp4"},
        )

    def fake_get(url, **kwargs):
        assert url == "https://cdn.example.com/inline.mp4"
        return FakeResponse(200, content=b"INLINE")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    result = configured_provider.generate(VideoGenerationRequest(prompt="hi", output_dir=str(tmp_path)))
    assert result.status == "done"
    assert Path(result.output_paths[0]).read_bytes() == b"INLINE"


def test_image_to_video_encodes_local_image(monkeypatch, tmp_path, configured_provider):
    image = tmp_path / "frame.png"
    image.write_bytes(b"PNGBYTES")
    captured = {}

    def fake_post(url, **kwargs):
        captured["body"] = kwargs["json"]
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://cdn.example.com/iv.mp4"})

    def fake_get(url, **kwargs):
        return FakeResponse(200, content=b"IV")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    request = VideoGenerationRequest(
        prompt="animate this",
        output_dir=str(tmp_path / "out"),
        mode="image_to_video",
        metadata={"image_path": str(image)},
    )
    result = configured_provider.generate(request)

    assert result.status == "done"
    assert captured["body"]["mode"] == "image_to_video"
    assert "image" in captured["body"]
    assert captured["body"]["image_mime_type"] == "image/png"


def test_failure_status_raises(monkeypatch, tmp_path, configured_provider):
    def fake_post(url, **kwargs):
        return FakeResponse(200, {"id": "job-9", "status": "queued"})

    def fake_get(url, **kwargs):
        return FakeResponse(200, {"status": "failed", "error": {"message": "boom"}})

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        configured_provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "boom" in str(exc.value)


def test_http_error_on_submit_raises(monkeypatch, tmp_path, configured_provider):
    def fake_post(url, **kwargs):
        return FakeResponse(401, {"error": "unauthorized"})

    def fake_get(url, **kwargs):
        raise AssertionError("should not poll after submit error")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        configured_provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "401" in str(exc.value)


def test_poll_timeout_raises(monkeypatch, tmp_path):
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="k",
        poll_interval_seconds=0.0,
        poll_timeout_seconds=-1.0,  # force immediate timeout
    )
    provider = ApiVideoProvider(config=config)

    def fake_post(url, **kwargs):
        return FakeResponse(200, {"id": "j", "status": "queued"})

    def fake_get(url, **kwargs):
        return FakeResponse(200, {"status": "processing"})

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "thời gian chờ" in str(exc.value) or "chờ" in str(exc.value)


def test_download_header_only_to_same_host(monkeypatch, tmp_path, configured_provider):
    seen = {}

    def fake_post(url, **kwargs):
        return FakeResponse(
            200,
            {
                "status": "succeeded",
                "outputs": [
                    {"video_url": "https://api.example.com/v1/files/a.mp4"},
                    {"video_url": "https://thirdparty-cdn.net/b.mp4"},
                ],
            },
        )

    def fake_get(url, **kwargs):
        seen[url] = kwargs.get("headers", {})
        return FakeResponse(200, content=b"DATA")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    configured_provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "Authorization" in seen["https://api.example.com/v1/files/a.mp4"]
    assert "Authorization" not in seen["https://thirdparty-cdn.net/b.mp4"]


def test_falls_back_to_manual_when_not_configured(tmp_path):
    provider = ApiVideoProvider(config=ApiVideoProviderConfig())
    assert provider.is_configured() is False
    result = provider.generate(VideoGenerationRequest(prompt="manual please", output_dir=str(tmp_path)))
    assert result.status == "manual_required"
    assert Path(result.output_paths[0]).name == "manual_video_prompt.json"


def test_grok_and_veo_send_style(monkeypatch, tmp_path):
    config = ApiVideoProviderConfig(endpoint="https://api.example.com", api_key="k")
    captured = {}

    def fake_post(url, **kwargs):
        captured["style"] = kwargs["json"].get("style")
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v.mp4"})

    def fake_get(url, **kwargs):
        return FakeResponse(200, content=b"V")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    GrokStyleVideoProvider(config=config).generate(
        VideoGenerationRequest(prompt="x", output_dir=str(tmp_path / "grok"))
    )
    assert captured["style"] == "grok"

    VeoStyleVideoProvider(config=config).generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path / "veo")))
    assert captured["style"] == "veo"


def test_grok_veo_fall_back_without_config(tmp_path):
    result = GrokStyleVideoProvider().generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path / "g")))
    assert result.status == "manual_required"


def test_build_api_video_config_from_app_config():
    config = AppConfig()
    config.custom_video_endpoint = "https://api.example.com/v1"
    config.custom_video_model = "model-x"
    config.secrets.custom_video_api_key = "abc"
    built = build_api_video_config(config)
    assert built.endpoint == "https://api.example.com/v1"
    assert built.api_key == "abc"
    assert built.model == "model-x"


def test_registry_wires_config(monkeypatch, tmp_path):
    config = AppConfig()
    config.custom_video_endpoint = "https://api.example.com/v1"
    config.secrets.custom_video_api_key = "abc"
    config.video_provider = "custom"
    registry = AiVideoProviderRegistry(config)
    provider = registry.get("custom")
    assert isinstance(provider, CustomApiVideoProvider)
    assert provider.is_configured() is True


def test_registry_custom_falls_back_without_config(tmp_path):
    registry = AiVideoProviderRegistry()
    result = registry.generate("custom", VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert result.status == "manual_required"


class _StreamResponse:
    """Response stub that streams a fixed number of bytes in small chunks and
    optionally advertises a Content-Length header."""

    def __init__(self, total_bytes: int, *, chunk: int = 1024, content_length: int | None = None):
        self.status_code = 200
        self.text = ""
        self._total = total_bytes
        self._chunk = chunk
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)

    def json(self) -> dict:  # pragma: no cover - not used on download path
        raise ValueError("no json body")

    def iter_content(self, chunk_size: int = 1 << 16):
        remaining = self._total
        block = b"x" * self._chunk
        while remaining > 0:
            piece = block[: min(self._chunk, remaining)]
            remaining -= len(piece)
            yield piece


def test_download_rejects_oversized_content_length(monkeypatch, tmp_path):
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="k",
        poll_interval_seconds=0.0,
        max_download_bytes=1024,
    )
    provider = ApiVideoProvider(config=config)

    def fake_post(url, **kwargs):
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v1/big.mp4"})

    def fake_get(url, **kwargs):
        # Server declares a 5KB file but the cap is 1KB.
        return _StreamResponse(5000, content_length=5000)

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "Content-Length" in str(exc.value) or "giới hạn" in str(exc.value)
    # No leftover .part files on rejection.
    assert list(tmp_path.glob("*.part")) == []
    assert list(tmp_path.glob("*.mp4")) == []


def test_download_aborts_when_stream_exceeds_cap_without_header(monkeypatch, tmp_path):
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="k",
        poll_interval_seconds=0.0,
        max_download_bytes=2048,
    )
    provider = ApiVideoProvider(config=config)

    def fake_post(url, **kwargs):
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v1/stream.mp4"})

    def fake_get(url, **kwargs):
        # No Content-Length header; stream grows past the 2KB cap mid-download.
        return _StreamResponse(10000, chunk=512, content_length=None)

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "giới hạn" in str(exc.value) or "vượt" in str(exc.value)
    # Atomic write: the partial file is cleaned up, no complete file remains.
    assert list(tmp_path.glob("*.part")) == []
    assert list(tmp_path.glob("*.mp4")) == []


def test_download_rejects_empty_video(monkeypatch, tmp_path):
    provider = ApiVideoProvider(
        config=ApiVideoProviderConfig(endpoint="https://api.example.com/v1", api_key="k", poll_interval_seconds=0.0)
    )

    def fake_post(url, **kwargs):
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v1/empty.mp4"})

    def fake_get(url, **kwargs):
        return _StreamResponse(0)

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError) as exc:
        provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert "rỗng" in str(exc.value)
    assert list(tmp_path.glob("*.part")) == []


def test_download_within_cap_writes_complete_file(monkeypatch, tmp_path):
    provider = ApiVideoProvider(
        config=ApiVideoProviderConfig(
            endpoint="https://api.example.com/v1",
            api_key="k",
            poll_interval_seconds=0.0,
            max_download_bytes=1 << 20,
        )
    )

    def fake_post(url, **kwargs):
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v1/ok.mp4"})

    def fake_get(url, **kwargs):
        return _StreamResponse(4096, chunk=1000, content_length=4096)

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    result = provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert result.status == "done"
    out = Path(result.output_paths[0])
    assert out.exists()
    assert out.read_bytes() == b"x" * 4096
    # No temp artifacts after a successful atomic rename.
    assert list(tmp_path.glob("*.part")) == []


def test_build_api_video_config_reads_max_download_bytes_env(monkeypatch):
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_ENDPOINT", "https://api.example.com/v1")
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_KEY", "k")
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_MAX_DOWNLOAD_BYTES", "1048576")
    built = build_api_video_config(None)
    assert built.max_download_bytes == 1048576


def test_build_api_video_config_defaults_max_download_bytes(monkeypatch):
    monkeypatch.delenv("REVIEWPHIM_VIDEO_API_MAX_DOWNLOAD_BYTES", raising=False)
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_ENDPOINT", "https://api.example.com/v1")
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_KEY", "k")
    built = build_api_video_config(None)
    # Defaults to the 2 GiB ceiling, never None/unbounded.
    assert built.max_download_bytes == 2 * 1024 * 1024 * 1024


def test_build_api_video_config_ignores_invalid_max_download_bytes(monkeypatch):
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_ENDPOINT", "https://api.example.com/v1")
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_KEY", "k")
    monkeypatch.setenv("REVIEWPHIM_VIDEO_API_MAX_DOWNLOAD_BYTES", "not-a-number")
    built = build_api_video_config(None)
    assert built.max_download_bytes == 2 * 1024 * 1024 * 1024


def test_submit_retries_on_transient_503_then_succeeds(monkeypatch, tmp_path):
    # A transient 503 on submit should be retried (not surfaced as a hard error).
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="k",
        poll_interval_seconds=0.0,
        retry_attempts=3,
    )
    provider = ApiVideoProvider(config=config)
    calls = {"post": 0}

    def fake_post(url, **kwargs):
        calls["post"] += 1
        if calls["post"] == 1:
            return FakeResponse(503, {"error": "temporarily unavailable"})
        return FakeResponse(200, {"status": "succeeded", "video_url": "https://api.example.com/v1/ok.mp4"})

    def fake_get(url, **kwargs):
        return FakeResponse(200, content=b"RETRIED")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    result = provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert result.status == "done"
    assert calls["post"] == 2  # one failed (503) + one success
    assert Path(result.output_paths[0]).read_bytes() == b"RETRIED"


def test_submit_does_not_retry_on_non_retryable_401(monkeypatch, tmp_path):
    # Auth failures must fail fast without burning retry attempts.
    config = ApiVideoProviderConfig(
        endpoint="https://api.example.com/v1",
        api_key="bad",
        poll_interval_seconds=0.0,
        retry_attempts=3,
    )
    provider = ApiVideoProvider(config=config)
    calls = {"post": 0}

    def fake_post(url, **kwargs):
        calls["post"] += 1
        return FakeResponse(401, {"error": "unauthorized"})

    def fake_get(url, **kwargs):
        raise AssertionError("should not poll/download after auth failure")

    _patch_http(monkeypatch, post=fake_post, get=fake_get)

    with pytest.raises(RuntimeError):
        provider.generate(VideoGenerationRequest(prompt="x", output_dir=str(tmp_path)))
    assert calls["post"] == 1  # no retry on 401
