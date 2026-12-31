"""Per-source asynchronous token-bucket rate limiter.

File: app/services/rate_limiter.py
Purpose: Enforce a maximum request rate per news source (default 1 request per
    second per source) so crawling never overloads an outlet (Requirement 4.5,
    Correctness Property 2 — rate-limit bound).
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

# Monotonic clock and async sleep are injectable so tests can drive time
# deterministically without real waiting.
Clock = Callable[[], float]
AsyncSleep = Callable[[float], Awaitable[None]]


class TokenBucket:
    """A single token bucket limiting events to ``rate`` per second.

    Tokens refill continuously at ``rate`` tokens/second up to ``capacity``.
    Acquiring a token when none are available waits for the bucket to refill.

    Attributes:
        rate: Sustained token refill rate (tokens per second).
        capacity: Maximum number of tokens the bucket can hold (burst size).
    """

    def __init__(
        self,
        rate: float,
        *,
        capacity: float | None = None,
        clock: Clock = time.monotonic,
        sleep: AsyncSleep = asyncio.sleep,
    ) -> None:
        """Initialize the bucket.

        Args:
            rate: Tokens added per second (must be > 0).
            capacity: Maximum tokens (burst). Defaults to ``rate`` (no burst
                beyond one second's worth), giving a strict steady-state bound.
            clock: Monotonic time source, injectable for tests.
            sleep: Async sleep coroutine, injectable for tests.

        Raises:
            ValueError: If ``rate`` is not positive.
        """
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self._rate = rate
        self._capacity = capacity if capacity is not None else rate
        self._clock = clock
        self._sleep = sleep
        self._tokens = self._capacity
        self._updated = clock()
        self._lock = asyncio.Lock()

    @property
    def rate(self) -> float:
        """Return the configured refill rate (tokens/second)."""
        return self._rate

    @property
    def capacity(self) -> float:
        """Return the bucket capacity (maximum tokens)."""
        return self._capacity

    def _refill(self) -> None:
        """Add tokens accrued since the last update, clamped to capacity."""
        now = self._clock()
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._updated = now

    async def acquire(self, tokens: float = 1.0) -> None:
        """Acquire ``tokens`` from the bucket, waiting if necessary.

        Args:
            tokens: Number of tokens to consume (default 1).

        Raises:
            ValueError: If ``tokens`` exceeds the bucket capacity (would block
                forever).
        """
        if tokens > self._capacity:
            raise ValueError(
                f"Requested {tokens} tokens exceeds capacity {self._capacity}"
            )
        async with self._lock:
            while True:
                self._refill()
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return
                deficit = tokens - self._tokens
                wait = deficit / self._rate
                await self._sleep(wait)


class RateLimiter:
    """Manages one :class:`TokenBucket` per source key.

    A new bucket is created lazily on first use for each distinct key (a source
    id or name), so each source is independently rate-limited.
    """

    def __init__(
        self,
        rate: float = 1.0,
        *,
        capacity: float | None = None,
        clock: Clock = time.monotonic,
        sleep: AsyncSleep = asyncio.sleep,
    ) -> None:
        """Initialize the limiter.

        Args:
            rate: Per-source sustained rate (tokens/second). Default 1.0.
            capacity: Per-source burst capacity. Defaults to ``rate``.
            clock: Monotonic time source, injectable for tests.
            sleep: Async sleep coroutine, injectable for tests.
        """
        self._rate = rate
        self._capacity = capacity
        self._clock = clock
        self._sleep = sleep
        self._buckets: dict[str, TokenBucket] = {}

    def _bucket_for(self, key: str) -> TokenBucket:
        """Return the bucket for ``key``, creating it on first access."""
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(
                self._rate,
                capacity=self._capacity,
                clock=self._clock,
                sleep=self._sleep,
            )
            self._buckets[key] = bucket
        return bucket

    async def acquire(self, key: str, tokens: float = 1.0) -> None:
        """Acquire tokens for a given source key, waiting if necessary.

        Args:
            key: Identifier of the source being rate-limited.
            tokens: Number of tokens to consume (default 1).
        """
        await self._bucket_for(key).acquire(tokens)
