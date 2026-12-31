from __future__ import annotations

import email.utils
import random
import re
import time
from collections.abc import Callable
from typing import Any

RETRYABLE_HTTP_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}

# Client errors that are never worth retrying (caller bug / hard rejection).
NON_RETRYABLE_HTTP_STATUSES = {400, 401, 403, 404, 413, 422}

# Query-string secrets that must never reach logs (some APIs, e.g. Meta Graph, put the
# access token in the URL, which can then surface inside requests' exception messages).
_SECRET_QUERY_RE = re.compile(
    r"((?:access_token|token|client_secret|refresh_token|api_key|key|password|secret)=)[^&\s\"']+",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Mask secret-bearing query params (e.g. ``access_token=...``) in a string.

    Used before any URL/exception text is written to logs so tokens passed as query
    parameters can never leak into retry/diagnostic output.
    """
    if not text:
        return text
    return _SECRET_QUERY_RE.sub(r"\1[REDACTED]", str(text))


def is_retryable_http_status(status_code: int | str | None) -> bool:
    try:
        status = int(status_code or 0)
    except (TypeError, ValueError):
        return False
    return status in RETRYABLE_HTTP_STATUSES


def is_retryable_exception(exc: BaseException) -> bool:
    try:
        import requests
    except ImportError:
        requests = None  # type: ignore[assignment]
    if requests is not None and isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        return True
    if requests is not None and isinstance(exc, requests.RequestException):
        response = getattr(exc, "response", None)
        if response is None:
            return True
        return is_retryable_http_status(getattr(response, "status_code", 0))
    return False


def retry_backoff_seconds(
    attempt_index: int,
    *,
    base: float = 0.8,
    cap: float = 8.0,
    jitter: float = 0.0,
) -> float:
    """Exponential backoff delay for a given (zero-based) attempt index.

    ``jitter`` adds up to ``jitter`` fraction of full random jitter (decorrelated)
    to avoid synchronised retries (thundering herd) across concurrent uploads.
    Defaults to ``0.0`` so existing callers keep deterministic behaviour.
    """
    delay = min(cap, base * (2 ** max(0, int(attempt_index))))
    if jitter > 0:
        # "Equal jitter": keep half the backoff, randomise the other half.
        spread = delay * min(1.0, float(jitter))
        delay = (delay - spread) + random.uniform(0.0, spread)
    return max(0.0, delay)


def retry_after_seconds(response: Any, *, cap: float = 60.0) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date) if present.

    Returns ``None`` when the header is absent or unparseable. The result is
    clamped to ``cap`` so a hostile/huge value cannot stall the queue forever.
    """
    headers = getattr(response, "headers", None) or {}
    raw = ""
    try:
        raw = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
    except AttributeError:
        return None
    if not raw:
        return None
    # Form 1: an integer/float number of seconds.
    try:
        return max(0.0, min(cap, float(raw)))
    except (TypeError, ValueError):
        pass
    # Form 2: an HTTP-date; convert to a delay relative to now.
    try:
        retry_dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if retry_dt is None:
        return None
    delta = retry_dt.timestamp() - time.time()
    return max(0.0, min(cap, delta))


def response_retry_reason(response: Any) -> str:
    status = int(getattr(response, "status_code", 0) or 0)
    if status == 429:
        return "HTTP 429 rate limit"
    if status >= 500:
        return f"HTTP {status} server error"
    return f"HTTP {status}"


def exception_retry_reason(exc: BaseException) -> str:
    name = exc.__class__.__name__
    message = redact_secrets(str(exc).strip())
    if not message:
        return name
    return f"{name}: {message[:180]}"


def run_with_retry(
    call: Callable[[], Any],
    *,
    attempts: int = 3,
    base_delay: float = 0.8,
    max_delay: float = 8.0,
    context: str = "api",
    jitter: float = 0.25,
    honor_retry_after: bool = True,
    should_retry_result: Callable[[Any], bool] | None = None,
    result_reason: Callable[[Any], str] | None = None,
    on_retry: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Any:
    max_attempts = max(1, int(attempts or 1))
    last_exc: BaseException | None = None
    sleeper = sleep or time.sleep
    for attempt in range(1, max_attempts + 1):
        try:
            result = call()
        except Exception as exc:
            last_exc = exc
            if attempt >= max_attempts or not is_retryable_exception(exc):
                raise
            delay = retry_backoff_seconds(attempt - 1, base=base_delay, cap=max_delay, jitter=jitter)
            if on_retry:
                on_retry(
                    f"[retry] context={context} attempt={attempt + 1}/{max_attempts} "
                    f"sleep={delay:.1f}s reason={exception_retry_reason(exc)}"
                )
            sleeper(delay)
            continue

        if should_retry_result and should_retry_result(result) and attempt < max_attempts:
            delay = retry_backoff_seconds(attempt - 1, base=base_delay, cap=max_delay, jitter=jitter)
            reason = result_reason(result) if result_reason else response_retry_reason(result)
            # Respect a server-provided Retry-After (e.g. on HTTP 429) when it
            # asks us to wait longer than our computed backoff.
            if honor_retry_after:
                server_delay = retry_after_seconds(result, cap=max(max_delay, 60.0))
                if server_delay is not None and server_delay > delay:
                    delay = server_delay
                    reason = f"{reason} (Retry-After={server_delay:.1f}s)"
            if on_retry:
                on_retry(
                    f"[retry] context={context} attempt={attempt + 1}/{max_attempts} sleep={delay:.1f}s reason={reason}"
                )
            sleeper(delay)
            continue
        return result
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"{context} retry failed without response")
