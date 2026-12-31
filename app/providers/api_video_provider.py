"""Real REST-API video generation provider.

This provider talks to an actual text→video / image→video HTTP API instead of
only dumping a prompt JSON like :class:`ManualBrowserVideoProvider`.

Expected API contract (generic, works with most async video APIs):

* Submit job   : ``POST {endpoint}/video/generations`` with a JSON body and a
  ``Authorization: Bearer <api_key>`` header. The response is JSON and may
  contain ``{"id": ..., "status": ...}`` and/or output URLs directly.
* Poll status  : ``GET {endpoint}/video/generations/{id}`` (or a ``status_url``
  returned by the submit call). Returns JSON with ``status`` and, when ready,
  output URL(s).
* Download      : ``GET <output_url>`` (streamed) → written into
  ``request.output_dir``.

The status / URL parsing is intentionally lenient so it can adapt to the small
shape differences between providers (``outputs``/``output``/``video_url``/...).

When the endpoint or API key is not configured the provider transparently falls
back to :class:`ManualBrowserVideoProvider` (writes the prompt JSON for manual
browser use), keeping the previous behaviour.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests

from app.core.http_retry import (
    is_retryable_http_status,
    response_retry_reason,
    run_with_retry,
)
from app.providers.manual_browser_provider import ManualBrowserVideoProvider
from app.providers.video_provider_base import (
    VideoGenerationRequest,
    VideoGenerationResult,
    VideoProviderBase,
)

_SUCCESS_STATES = {
    "succeeded",
    "success",
    "completed",
    "complete",
    "done",
    "finished",
    "ready",
    "ok",
}
_FAILURE_STATES = {
    "failed",
    "failure",
    "error",
    "errored",
    "cancelled",
    "canceled",
    "rejected",
    "timeout",
}

_VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")
_URL_KEYS = (
    "video_url",
    "videoUrl",
    "url",
    "output_url",
    "outputUrl",
    "download_url",
    "downloadUrl",
    "uri",
    "asset_url",
    "file_url",
    "signed_url",
    "mp4",
)
_NESTED_KEYS = (
    "outputs",
    "output",
    "assets",
    "results",
    "result",
    "videos",
    "video",
    "data",
    "files",
)
_POLL_URL_KEYS = ("status_url", "statusUrl", "poll_url", "pollUrl", "response_url")
_JOB_ID_KEYS = ("id", "job_id", "jobId", "task_id", "taskId", "request_id", "requestId")


@dataclass(slots=True)
class ApiVideoProviderConfig:
    endpoint: str = ""
    api_key: str = ""
    model: str = ""
    poll_interval_seconds: float = 5.0
    poll_timeout_seconds: float = 600.0
    request_timeout_seconds: float = 120.0
    # Number of attempts for transient HTTP failures (429/5xx/network). Each
    # network call (submit/poll/download) is retried with exponential backoff.
    retry_attempts: int = 3
    # Hard ceiling on a single downloaded video so a buggy/hostile API cannot
    # exhaust local disk via an unbounded stream. 0 disables the check.
    max_download_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GiB


def build_api_video_config(app_config=None) -> ApiVideoProviderConfig:
    """Build an :class:`ApiVideoProviderConfig` from ``AppConfig`` + env fallback."""

    endpoint = ""
    api_key = ""
    model = ""
    if app_config is not None:
        endpoint = getattr(app_config, "custom_video_endpoint", "") or ""
        model = getattr(app_config, "custom_video_model", "") or ""
        secrets = getattr(app_config, "secrets", None)
        if secrets is not None:
            api_key = getattr(secrets, "custom_video_api_key", "") or ""
    endpoint = (endpoint or os.getenv("REVIEWPHIM_VIDEO_API_ENDPOINT", "")).strip()
    api_key = (api_key or os.getenv("REVIEWPHIM_VIDEO_API_KEY", "")).strip()
    model = (model or os.getenv("REVIEWPHIM_VIDEO_API_MODEL", "")).strip()
    kwargs: dict[str, object] = {"endpoint": endpoint, "api_key": api_key, "model": model}
    max_bytes = _coerce_positive_int(os.getenv("REVIEWPHIM_VIDEO_API_MAX_DOWNLOAD_BYTES"))
    if max_bytes is not None:
        kwargs["max_download_bytes"] = max_bytes
    return ApiVideoProviderConfig(**kwargs)


def _coerce_positive_int(value: object) -> int | None:
    """Parse an optional non-negative int override (0 disables the cap)."""

    if value in (None, ""):
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _normalize_status(value) -> str:
    return str(value or "").strip().lower()


def _is_success(status: str) -> bool:
    return status in _SUCCESS_STATES


def _is_failure(status: str) -> bool:
    return status in _FAILURE_STATES


def _looks_like_video_url(value: str) -> bool:
    cleaned = value.split("?", 1)[0].lower()
    return cleaned.endswith(_VIDEO_EXTENSIONS)


def _collect_output_urls(node, urls: list[str]) -> list[str]:
    if isinstance(node, str):
        candidate = node.strip()
        if candidate.startswith("http") and _looks_like_video_url(candidate):
            urls.append(candidate)
        return urls
    if isinstance(node, dict):
        for key in _URL_KEYS:
            value = node.get(key)
            if isinstance(value, str) and value.strip().startswith("http"):
                urls.append(value.strip())
        for key in _NESTED_KEYS:
            if key in node:
                _collect_output_urls(node[key], urls)
        return urls
    if isinstance(node, list):
        for item in node:
            _collect_output_urls(item, urls)
    return urls


def _extract_poll_url(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    for key in _POLL_URL_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip().startswith("http"):
            return value.strip()
    urls = data.get("urls")
    if isinstance(urls, dict):
        for key in ("get", "status", "self"):
            value = urls.get(key)
            if isinstance(value, str) and value.strip().startswith("http"):
                return value.strip()
    return ""


def _extract_job_id(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    for key in _JOB_ID_KEYS:
        value = data.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _sanitize_filename(name: str) -> str:
    name = name.strip().split("?", 1)[0]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return name or "video.mp4"


class ApiVideoProvider(VideoProviderBase):
    """Generic REST video provider. Falls back to manual when not configured."""

    name = "api"
    style = ""
    default_model = ""

    def __init__(
        self,
        config: ApiVideoProviderConfig | None = None,
        fallback: VideoProviderBase | None = None,
    ) -> None:
        self.config = config or ApiVideoProviderConfig()
        self.fallback = fallback or ManualBrowserVideoProvider()

    def is_configured(self) -> bool:
        return bool(self.config.endpoint and self.config.api_key)

    def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        if not self.is_configured():
            return self.fallback.generate(request)

        Path(request.output_dir).mkdir(parents=True, exist_ok=True)

        data = self._read_json(self._submit(request))
        status = _normalize_status(data.get("status"))
        if _is_failure(status):
            raise RuntimeError(f"{self.name}: API báo job thất bại ngay khi gửi: {self._error_message(data)}")

        urls = _dedupe(_collect_output_urls(data, []))
        if not (urls and (_is_success(status) or not status)):
            poll_url = self._poll_url(data)
            if poll_url:
                data = self._poll(poll_url, request)
                urls = _dedupe(_collect_output_urls(data, []))
            elif not urls:
                raise RuntimeError(f"{self.name}: API không trả URL video lẫn job id/poll url để theo dõi.")

        if not urls:
            raise RuntimeError(f"{self.name}: API hoàn tất nhưng không tìm thấy URL video trong phản hồi.")

        paths = self._download(urls, request)
        return VideoGenerationResult(
            provider=self.name,
            status="done",
            output_paths=paths,
            message=f"Đã tạo {len(paths)} video qua API {self.name}.",
        )

    # -- HTTP steps -------------------------------------------------------

    def _request_with_retry(self, call: Callable[[], requests.Response], context: str) -> requests.Response:
        return run_with_retry(
            call,
            attempts=max(1, int(getattr(self.config, "retry_attempts", 3) or 1)),
            context=f"{self.name} {context}",
            should_retry_result=lambda resp: is_retryable_http_status(getattr(resp, "status_code", 0)),
            result_reason=response_retry_reason,
        )

    def _submit(self, request: VideoGenerationRequest) -> requests.Response:
        return self._request_with_retry(
            lambda: requests.post(
                self._submit_url(),
                headers=self._headers(json_body=True),
                json=self._build_payload(request),
                timeout=self.config.request_timeout_seconds,
            ),
            "submit",
        )

    def _poll(self, poll_url: str, request: VideoGenerationRequest) -> dict:
        deadline = time.monotonic() + self.config.poll_timeout_seconds
        while True:
            response = self._request_with_retry(
                lambda: requests.get(
                    poll_url,
                    headers=self._headers(),
                    timeout=self.config.request_timeout_seconds,
                ),
                "poll",
            )
            data = self._read_json(response)
            status = _normalize_status(data.get("status"))
            if _is_failure(status):
                raise RuntimeError(f"{self.name}: API báo job thất bại: {self._error_message(data)}")
            if _is_success(status) or _collect_output_urls(data, []):
                return data
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"{self.name}: Hết thời gian chờ {self.config.poll_timeout_seconds:.0f}s "
                    f"khi poll trạng thái job (status cuối: {status or 'unknown'})."
                )
            time.sleep(self.config.poll_interval_seconds)

    def _download(self, urls: list[str], request: VideoGenerationRequest) -> list[str]:
        out_dir = Path(request.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        max_bytes = int(getattr(self.config, "max_download_bytes", 0) or 0)
        paths: list[str] = []
        for index, url in enumerate(urls, start=1):
            response = self._request_with_retry(
                lambda url=url: requests.get(
                    url,
                    headers=self._download_headers(url),
                    stream=True,
                    timeout=self.config.request_timeout_seconds,
                ),
                "download",
            )
            status_code = getattr(response, "status_code", 200)
            if status_code >= 400:
                raise RuntimeError(f"{self.name}: Tải video thất bại HTTP {status_code}: {url}")
            self._guard_content_length(response, url, max_bytes)
            dest = out_dir / self._filename_for(url, index)
            # Stream into a temporary part-file then atomically rename so a
            # partial/aborted download never leaves a corrupt "complete" video.
            partial = dest.with_name(dest.name + ".part")
            written = 0
            try:
                with open(partial, "wb") as handle:
                    for chunk in response.iter_content(chunk_size=1 << 16):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if max_bytes and written > max_bytes:
                            raise RuntimeError(
                                f"{self.name}: Video tải về vượt giới hạn "
                                f"{max_bytes / (1024 * 1024):.0f}MB, đã hủy: {url}"
                            )
                        handle.write(chunk)
                if written == 0:
                    raise RuntimeError(f"{self.name}: API trả về file video rỗng: {url}")
                os.replace(partial, dest)
            except BaseException:
                partial.unlink(missing_ok=True)
                raise
            paths.append(str(dest))
        return paths

    @staticmethod
    def _guard_content_length(response: requests.Response, url: str, max_bytes: int) -> None:
        if not max_bytes:
            return
        headers = getattr(response, "headers", None)
        if not headers:
            return
        try:
            declared = int(headers.get("Content-Length") or headers.get("content-length") or 0)
        except (TypeError, ValueError):
            return
        if declared > max_bytes:
            raise RuntimeError(
                f"ApiVideoProvider: Content-Length {declared} vượt giới hạn "
                f"{max_bytes} bytes, từ chối tải: {url}"
            )

    # -- helpers ----------------------------------------------------------

    def _base_url(self) -> str:
        return self.config.endpoint.rstrip("/")

    def _submit_url(self) -> str:
        return f"{self._base_url()}/video/generations"

    def _status_url(self, job_id: str) -> str:
        return f"{self._base_url()}/video/generations/{job_id}"

    def _poll_url(self, data: dict) -> str:
        explicit = _extract_poll_url(data)
        if explicit:
            return explicit
        job_id = _extract_job_id(data)
        if job_id:
            return self._status_url(job_id)
        return ""

    def _headers(self, json_body: bool = False) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Accept": "application/json",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _download_headers(self, url: str) -> dict[str, str]:
        # Only send the API key when downloading from the API's own host, so we
        # never leak the secret to a third-party CDN / signed URL.
        try:
            same_host = urlparse(url).netloc == urlparse(self.config.endpoint).netloc
        except Exception:
            same_host = False
        if same_host:
            return {"Authorization": f"Bearer {self.config.api_key}"}
        return {}

    def _build_payload(self, request: VideoGenerationRequest) -> dict:
        payload: dict = {
            "mode": request.mode,
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "aspect_ratio": request.ratio,
            "duration_seconds": request.duration_seconds,
        }
        model = self.config.model or self.default_model
        if model:
            payload["model"] = model
        if self.style:
            payload["style"] = self.style
        if request.seed is not None:
            payload["seed"] = request.seed
        if request.mode == "image_to_video":
            payload.update(self._resolve_image(request))
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        extra = metadata.get("extra")
        if isinstance(extra, dict):
            payload.update(extra)
        return payload

    def _resolve_image(self, request: VideoGenerationRequest) -> dict:
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        image_url = metadata.get("image_url")
        if isinstance(image_url, str) and image_url.strip():
            return {"image_url": image_url.strip()}
        image_path = metadata.get("image_path") or metadata.get("image")
        if isinstance(image_path, str) and image_path.strip():
            path = Path(image_path)
            if not path.exists():
                raise RuntimeError(f"{self.name}: không tìm thấy ảnh đầu vào cho image_to_video: {image_path}")
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            mime = mimetypes.guess_type(path.name)[0] or "image/png"
            return {"image": encoded, "image_mime_type": mime}
        raise RuntimeError(f"{self.name}: mode image_to_video cần 'image_path' hoặc 'image_url' trong metadata.")

    def _read_json(self, response: requests.Response) -> dict:
        status_code = getattr(response, "status_code", 200)
        if status_code >= 400:
            text = getattr(response, "text", "") or ""
            raise RuntimeError(f"{self.name}: API HTTP {status_code}: {text[:500]}")
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001 - surface a clear message
            raise RuntimeError(f"{self.name}: Không đọc được JSON từ API: {exc}") from exc
        return data if isinstance(data, dict) else {"data": data}

    def _filename_for(self, url: str, index: int) -> str:
        name = Path(urlparse(url).path).name
        if not name or "." not in name:
            name = f"{self.name}_video_{index:02d}.mp4"
        return _sanitize_filename(name)

    def _error_message(self, data: dict) -> str:
        if isinstance(data, dict):
            for key in ("error", "message", "detail", "reason", "error_message"):
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("message") or value.get("detail") or json.dumps(value, ensure_ascii=False)
                if value:
                    return str(value)
        return "không có chi tiết"


class CustomApiVideoProvider(ApiVideoProvider):
    name = "custom"
