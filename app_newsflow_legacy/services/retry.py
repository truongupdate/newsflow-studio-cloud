"""Asynchronous retry with exponential backoff.

File: app/services/retry.py
Purpose: Provide a reusable ``retry_async`` decorator implementing bounded
    retries with exponential backoff (and optional jitter) for I/O-bound async
    calls such as fetching RSS feeds or article HTML (Requirement 4.6).
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import functools
import random
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from app_newsflow_legacy.core.logging import get_logger

_LOG = get_logger(__name__)

P = ParamSpec("P")
R = TypeVar("R")

# Default async sleep used between attempts; injectable for deterministic tests.
AsyncSleep = Callable[[float], Awaitable[None]]


def compute_backoff(
    attempt: int,
    *,
    base_delay: float,
    factor: float,
    max_delay: float,
    jitter: float = 0.0,
    rng: Callable[[], float] = random.random,
) -> float:
    """Compute the backoff delay (seconds) before a given retry attempt.

    Args:
        attempt: Zero-based index of the *failed* attempt that just occurred
            (0 for the first failure, 1 for the second, ...).
        base_delay: Delay before the first retry, in seconds.
        factor: Multiplier applied per additional attempt (exponential base).
        max_delay: Upper bound clamp for the computed delay.
        jitter: Maximum random fraction (0..1) added to the delay to avoid
            thundering-herd synchronization.
        rng: Zero-argument callable returning a float in ``[0, 1)``; injectable
            for deterministic tests.

    Returns:
        The number of seconds to wait, clamped to ``max_delay``.
    """
    raw = base_delay * (factor**attempt)
    delay = min(raw, max_delay)
    if jitter > 0.0:
        delay += delay * jitter * rng()
    return delay


def retry_async(
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    factor: float = 2.0,
    max_delay: float = 30.0,
    jitter: float = 0.0,
    exceptions: tuple[type[Exception], ...] = (Exception,),
    sleep: AsyncSleep = asyncio.sleep,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Decorate an async function with bounded exponential-backoff retries.

    The wrapped coroutine is invoked up to ``attempts`` times in total. After
    each failing attempt (except the last) the decorator waits an exponentially
    increasing delay before retrying. The final exception is re-raised once all
    attempts are exhausted.

    Args:
        attempts: Total number of attempts including the first (must be >= 1).
        base_delay: Delay before the first retry, in seconds.
        factor: Exponential growth factor between retries.
        max_delay: Maximum delay between retries, in seconds.
        jitter: Random jitter fraction (0..1) added to each delay.
        exceptions: Exception types that trigger a retry. Others propagate
            immediately.
        sleep: Async sleep coroutine, injectable for tests.

    Returns:
        A decorator that wraps an async callable.

    Raises:
        ValueError: If ``attempts`` is less than 1.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            last_exc: Exception | None = None
            for attempt in range(attempts):
                try:
                    return await func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt + 1 >= attempts:
                        break
                    delay = compute_backoff(
                        attempt,
                        base_delay=base_delay,
                        factor=factor,
                        max_delay=max_delay,
                        jitter=jitter,
                    )
                    _LOG.warning(
                        "Attempt %d/%d of %s failed (%s); retrying in %.2fs",
                        attempt + 1,
                        attempts,
                        func.__name__,
                        exc,
                        delay,
                    )
                    await sleep(delay)
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator
