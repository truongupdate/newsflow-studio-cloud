from __future__ import annotations

import email.utils
import time

import app.core.http_retry as http_retry
from app.core.http_retry import (
    exception_retry_reason,
    redact_secrets,
    retry_after_seconds,
    retry_backoff_seconds,
    run_with_retry,
)


class _Resp:
    def __init__(self, status_code: int = 200, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self.headers = headers or {}


def test_retry_backoff_is_deterministic_without_jitter():
    assert retry_backoff_seconds(0, base=0.8, cap=8.0) == 0.8
    assert retry_backoff_seconds(1, base=0.8, cap=8.0) == 1.6
    assert retry_backoff_seconds(2, base=0.8, cap=8.0) == 3.2
    # Capped at max_delay.
    assert retry_backoff_seconds(10, base=0.8, cap=8.0) == 8.0


def test_retry_backoff_jitter_stays_within_bounds():
    full = retry_backoff_seconds(3, base=0.8, cap=8.0)
    for _ in range(200):
        delay = retry_backoff_seconds(3, base=0.8, cap=8.0, jitter=0.25)
        # Equal-jitter: result is in [full*(1-jitter), full].
        assert full * 0.75 - 1e-9 <= delay <= full + 1e-9


def test_retry_after_parses_numeric_seconds():
    assert retry_after_seconds(_Resp(429, {"Retry-After": "12"})) == 12.0
    # Case-insensitive header lookup.
    assert retry_after_seconds(_Resp(429, {"retry-after": "5"})) == 5.0


def test_retry_after_is_clamped():
    assert retry_after_seconds(_Resp(429, {"Retry-After": "99999"}), cap=60.0) == 60.0


def test_retry_after_parses_http_date():
    future = email.utils.formatdate(time.time() + 30, usegmt=True)
    parsed = retry_after_seconds(_Resp(429, {"Retry-After": future}), cap=120.0)
    assert parsed is not None
    # ~30s in the future, allow scheduling slack.
    assert 20.0 <= parsed <= 31.0


def test_retry_after_absent_or_garbage_returns_none():
    assert retry_after_seconds(_Resp(429, {})) is None
    assert retry_after_seconds(_Resp(429, {"Retry-After": "not-a-date"})) is None


def test_run_with_retry_honors_retry_after_over_backoff(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(http_retry.time, "sleep", slept.append)

    calls = {"n": 0}

    def call():
        calls["n"] += 1
        if calls["n"] == 1:
            return _Resp(429, {"Retry-After": "30"})
        return _Resp(200)

    result = run_with_retry(
        call,
        attempts=3,
        base_delay=0.8,
        max_delay=8.0,
        jitter=0.0,
        should_retry_result=lambda r: r.status_code == 429,
    )

    assert result.status_code == 200
    assert calls["n"] == 2
    # The server-requested 30s wins over the ~0.8s backoff.
    assert slept == [30.0]


def test_run_with_retry_uses_backoff_when_no_retry_after(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(http_retry.time, "sleep", slept.append)

    calls = {"n": 0}

    def call():
        calls["n"] += 1
        return _Resp(503) if calls["n"] == 1 else _Resp(200)

    result = run_with_retry(
        call,
        attempts=3,
        base_delay=0.8,
        max_delay=8.0,
        jitter=0.0,
        should_retry_result=lambda r: r.status_code >= 500,
    )

    assert result.status_code == 200
    assert slept == [0.8]


def test_redact_secrets_masks_token_query_params():
    url = "https://graph.facebook.com/v20.0/page_1?fields=id&access_token=SECRET123&x=1"
    redacted = redact_secrets(url)
    assert "SECRET123" not in redacted
    assert "access_token=[REDACTED]" in redacted
    # Non-secret params are preserved.
    assert "fields=id" in redacted
    assert "x=1" in redacted


def test_redact_secrets_masks_multiple_secret_keys():
    text = "client_secret=abc&refresh_token=def&token=ghi&password=jkl"
    redacted = redact_secrets(text)
    for leaked in ("abc", "def", "ghi", "jkl"):
        assert leaked not in redacted


def test_exception_retry_reason_redacts_token_in_url():
    exc = ConnectionError(
        "HTTPSConnectionPool: failed for url https://x.test/v1?access_token=TOPSECRET&a=1"
    )
    reason = exception_retry_reason(exc)
    assert "TOPSECRET" not in reason
    assert "[REDACTED]" in reason
