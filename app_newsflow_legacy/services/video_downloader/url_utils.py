"""URL parsing helpers for the multi-platform downloader.

Pure functions used by the page, options builder, and queue manager. No yt-dlp
import required, so these helpers stay easy to unit test without network or
heavy optional dependencies.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlparse, urlunparse

_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)

_PLATFORM_HINTS: tuple[tuple[str, str], ...] = (
    ("youtube.com", "youtube"),
    ("youtu.be", "youtube"),
    ("tiktok.com", "tiktok"),
    ("facebook.com", "facebook"),
    ("fb.watch", "facebook"),
    ("instagram.com", "instagram"),
    ("twitter.com", "twitter"),
    ("x.com", "twitter"),
    ("vimeo.com", "vimeo"),
    ("dailymotion.com", "dailymotion"),
    ("twitch.tv", "twitch"),
    ("bilibili.com", "bilibili"),
    ("soundcloud.com", "soundcloud"),
    ("reddit.com", "reddit"),
    ("kick.com", "kick"),
)


def is_probable_url(text: str) -> bool:
    """Return True if ``text`` looks like an HTTP(S) URL."""
    text = text.strip()
    return bool(_URL_RE.match(text))


def normalize_url(url: str) -> str:
    """Return a canonical version of ``url`` for dedupe purposes.

    Strips fragments, lowercases the scheme/host, and removes trailing slashes
    on the path. Query parameters are kept since they distinguish video IDs
    on platforms like YouTube.
    """
    url = url.strip()
    if not is_probable_url(url):
        return url
    try:
        parsed = urlparse(url)
    except (ValueError, TypeError):
        return url
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/")
    if path == "":
        path = "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            netloc,
            path,
            "",
            parsed.query,
            "",
        )
    )


def parse_url_list(text: str) -> list[str]:
    """Split a multi-line URL blob into trimmed, non-empty lines.

    Lines that start with ``#`` or that are not URL-shaped are dropped so a
    user pasting a comment-mixed list does not poison the queue.
    """
    candidates: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if is_probable_url(line):
            candidates.append(line)
    return candidates


def deduplicate_urls(urls: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return ``(unique_urls, duplicates)`` preserving first-seen order."""
    unique: list[str] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for url in urls:
        key = normalize_url(url)
        if key in seen:
            duplicates.append(url)
            continue
        seen.add(key)
        unique.append(url)
    return unique, duplicates


def detect_platform(url: str) -> str:
    """Return a short platform label inferred from the URL, or ``"unknown"``."""
    url = url.lower()
    for needle, label in _PLATFORM_HINTS:
        if needle in url:
            return label
    try:
        host = urlparse(url).netloc.lower()
    except (ValueError, TypeError):
        return "unknown"
    if not host:
        return "unknown"
    parts = [part for part in host.split(".") if part not in {"www", "m", "mobile"}]
    return parts[0] if parts else "unknown"


__all__ = [
    "deduplicate_urls",
    "detect_platform",
    "is_probable_url",
    "normalize_url",
    "parse_url_list",
]
