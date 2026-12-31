"""Exception hierarchy for the Postiz integration.

A single base ``PostizError`` lets callers catch everything, while the typed
subclasses let the UI/service layers react differently (retry vs. surface the
error vs. prompt re-auth). The HTTP client maps status codes to these.
"""
from __future__ import annotations

from typing import Any


class PostizError(Exception):
    """Base error for all Postiz client/service failures."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        payload: Any | None = None,
        endpoint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.payload = payload
        self.endpoint = endpoint

    def __str__(self) -> str:  # pragma: no cover - trivial
        parts = [self.message]
        if self.status is not None:
            parts.append(f"(HTTP {self.status})")
        if self.endpoint:
            parts.append(f"[{self.endpoint}]")
        return " ".join(parts)


class PostizAuthError(PostizError):
    """401/403 — API key/OAuth token missing, invalid, or not authorised."""


class PostizValidationError(PostizError):
    """400/422 or client-side validation — malformed request / missing fields."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        payload: Any | None = None,
        endpoint: str | None = None,
        field: str | None = None,
    ) -> None:
        super().__init__(message, status=status, payload=payload, endpoint=endpoint)
        self.field = field


class PostizRateLimitError(PostizError):
    """429 — too many requests; carries an optional ``retry_after`` (seconds)."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = 429,
        payload: Any | None = None,
        endpoint: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, status=status, payload=payload, endpoint=endpoint)
        self.retry_after = retry_after


class PostizServerError(PostizError):
    """5xx — server-side failure; safe to retry with backoff."""


class PostizNetworkError(PostizError):
    """Connection/timeout failure before a response was received."""
