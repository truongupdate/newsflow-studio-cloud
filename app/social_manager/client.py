"""HTTP transport + client for the Postiz Public API.

``PostizHttpClient`` is the single place that talks HTTP. It joins the base URL,
applies the auth header, runs requests through the shared ``run_with_retry``
helper (exponential backoff + jitter + Retry-After), and maps status codes onto
the typed exception tree. The transport is hidden behind a ``Protocol`` so it can
be swapped (requests/httpx/fake) without touching the service layer (DIP).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.core.http_retry import (
    is_retryable_http_status,
    response_retry_reason,
    retry_after_seconds,
    run_with_retry,
)
from app.social_manager.auth import PostizAuth, mask_secret
from app.social_manager.exceptions import (
    PostizAuthError,
    PostizError,
    PostizNetworkError,
    PostizRateLimitError,
    PostizServerError,
    PostizValidationError,
)

logger = logging.getLogger(__name__)

# 404 on DELETE means "already gone" — treat as success (idempotent, R11.4).
NON_RETRYABLE_STATUSES = {400, 401, 403, 404, 413, 422}


@dataclass(slots=True)
class PostizResponse:
    status_code: int
    json_body: Any | None
    text: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


@runtime_checkable
class PostizTransport(Protocol):
    """Minimal HTTP surface the client depends on (Dependency Inversion)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout: tuple[float, float],
        json: Any | None = None,
        data: Any | None = None,
        files: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> PostizResponse: ...


class RequestsTransport:
    """``requests``-backed transport (default in production)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout: tuple[float, float],
        json: Any | None = None,
        data: Any | None = None,
        files: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> PostizResponse:
        import requests

        try:
            resp = requests.request(
                method,
                url,
                headers=headers,
                timeout=timeout,
                json=json,
                data=data,
                files=files,
                params=params,
            )
        except requests.Timeout as exc:
            raise PostizNetworkError(f"Hết thời gian chờ khi gọi {url}", endpoint=url) from exc
        except requests.ConnectionError as exc:
            raise PostizNetworkError(f"Lỗi kết nối khi gọi {url}", endpoint=url) from exc
        except requests.RequestException as exc:  # pragma: no cover - defensive
            raise PostizNetworkError(f"Lỗi mạng khi gọi {url}: {exc}", endpoint=url) from exc

        body: Any | None
        try:
            body = resp.json()
        except ValueError:
            body = None
        return PostizResponse(
            status_code=resp.status_code,
            json_body=body,
            text=resp.text,
            headers={str(k): str(v) for k, v in resp.headers.items()},
        )


@dataclass(slots=True)
class ApiCallLog:
    method: str
    endpoint: str
    status: int
    duration_ms: int
    attempts: int
    category: str
    message: str = ""


LogSink = Callable[[ApiCallLog], None]


class PostizHttpClient:
    """Calls Postiz endpoints with retry, timeout, logging and error mapping."""

    def __init__(
        self,
        base_url: str,
        auth: PostizAuth,
        *,
        transport: PostizTransport | None = None,
        connect_timeout: float = 10.0,
        read_timeout: float = 60.0,
        max_attempts: int = 4,
        on_log: LogSink | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth = auth
        self.transport: PostizTransport = transport or RequestsTransport()
        self.timeout = (connect_timeout, read_timeout)
        self.max_attempts = max(1, int(max_attempts))
        self._on_log = on_log

    # -- public verbs ------------------------------------------------------ #

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> PostizResponse:
        return self._call("GET", path, params=params)

    def post(
        self,
        path: str,
        *,
        json: Any | None = None,
        files: Any | None = None,
        data: Any | None = None,
        allow_retry: bool = True,
    ) -> PostizResponse:
        return self._call("POST", path, json=json, files=files, data=data, allow_retry=allow_retry)

    def put(self, path: str, *, json: Any | None = None) -> PostizResponse:
        return self._call("PUT", path, json=json)

    def delete(self, path: str) -> PostizResponse:
        # 404 is success for DELETE (idempotent); _raise_for_status handles it.
        return self._call("DELETE", path, idempotent_delete=True)

    # -- internals --------------------------------------------------------- #

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def _call(
        self,
        method: str,
        path: str,
        *,
        json: Any | None = None,
        files: Any | None = None,
        data: Any | None = None,
        params: dict[str, Any] | None = None,
        allow_retry: bool = True,
        idempotent_delete: bool = False,
    ) -> PostizResponse:
        url = self._url(path)
        headers = {**self.auth.auth_header()}
        started = time.monotonic()
        attempts_holder = {"n": 0}

        def _do_request() -> PostizResponse:
            attempts_holder["n"] += 1
            return self.transport.request(
                method,
                url,
                headers=headers,
                timeout=self.timeout,
                json=json,
                data=data,
                files=files,
                params=params,
            )

        # POST /posts must not auto-retry on a returned result to preserve
        # idempotency (R11.6) — only network-level retries (handled by run_with_retry's
        # exception path) apply when allow_retry is False.
        should_retry_result = (
            (lambda resp: is_retryable_http_status(resp.status_code)) if allow_retry else None
        )

        response: PostizResponse = run_with_retry(
            _do_request,
            attempts=self.max_attempts,
            context=f"postiz {method} {path}",
            should_retry_result=should_retry_result,
            result_reason=response_retry_reason,
            on_retry=lambda msg: logger.info(msg),
        )

        duration_ms = int((time.monotonic() - started) * 1000)
        self._log_call(method, path, response, duration_ms, attempts_holder["n"])
        self._raise_for_status(response, path, idempotent_delete=idempotent_delete)
        return response

    def _log_call(
        self, method: str, path: str, response: PostizResponse, duration_ms: int, attempts: int
    ) -> None:
        category = _status_category(response.status_code)
        record = ApiCallLog(
            method=method,
            endpoint=path,
            status=response.status_code,
            duration_ms=duration_ms,
            attempts=attempts,
            category=category,
        )
        # Never log the raw Authorization header / token.
        logger.debug(
            "postiz call method=%s path=%s status=%s ms=%s attempts=%s auth=%s",
            method,
            path,
            response.status_code,
            duration_ms,
            attempts,
            mask_secret(self.auth.token),
        )
        if self._on_log is not None:
            self._on_log(record)

    def _raise_for_status(
        self, response: PostizResponse, path: str, *, idempotent_delete: bool
    ) -> None:
        status = response.status_code
        if response.ok:
            return
        if status == 404 and idempotent_delete:
            return  # already deleted — success
        message = _error_message(response)
        if status in (401, 403):
            raise PostizAuthError(message, status=status, payload=response.json_body, endpoint=path)
        if status == 429:
            raise PostizRateLimitError(
                message,
                status=status,
                payload=response.json_body,
                endpoint=path,
                retry_after=retry_after_seconds(response),
            )
        if status in (400, 413, 422):
            raise PostizValidationError(
                message, status=status, payload=response.json_body, endpoint=path
            )
        if status >= 500:
            raise PostizServerError(
                message, status=status, payload=response.json_body, endpoint=path
            )
        raise PostizError(message, status=status, payload=response.json_body, endpoint=path)


def _status_category(status: int) -> str:
    if 200 <= status < 300:
        return "ok"
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status in (400, 413, 422):
        return "validation"
    if status >= 500:
        return "server"
    return "error"


def _error_message(response: PostizResponse) -> str:
    body = response.json_body
    if isinstance(body, dict):
        for key in ("message", "error", "error_description"):
            if body.get(key):
                return str(body[key])
    text = (response.text or "").strip()
    return text[:300] or f"Postiz trả về HTTP {response.status_code}"
