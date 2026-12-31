"""Optional VietNormalizer integration for Vietnamese TTS text.

The third-party ``vietnormalizer`` package is a deterministic Vietnamese text
normalizer intended for TTS.  Keep it behind a tiny adapter so the desktop app
can still run in older environments where the dependency has not been installed
yet; callers can fall back to the local rule-based normalizer.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.vietnamese_normalizer import expand_abbreviations

logger = get_logger(__name__)

__all__ = ["normalize_with_vietnormalizer"]

_SPACED_THOUSANDS_RE = re.compile(r"\b\d{1,3}(?:\s+\d{3})+(?:,\d+)?\b")
_HOUR_MINUTE_RE = re.compile(r"\b([01]?\d|2[0-3])\s*h\s*([0-5]?\d)\b", re.IGNORECASE)


def _prepare_text(text: str) -> str:
    source = expand_abbreviations(text)
    source = _HOUR_MINUTE_RE.sub(r"\1:\2", source)
    return _SPACED_THOUSANDS_RE.sub(
        lambda match: re.sub(r"\s+", "", match.group(0)),
        source,
    )


@lru_cache(maxsize=1)
def _normalizer() -> Any | None:
    try:
        from vietnormalizer import VietnameseNormalizer
    except Exception as exc:  # pragma: no cover - depends on optional install
        logger.info("vietnormalizer unavailable, using local fallback: %s", exc)
        return None
    try:
        return VietnameseNormalizer()
    except Exception as exc:  # pragma: no cover - defensive for package changes
        logger.warning("Failed to initialize vietnormalizer: %s", exc)
        return None


def normalize_with_vietnormalizer(text: str) -> str | None:
    """Return text normalized by ``vietnormalizer``, or ``None`` on fallback.

    Args:
        text: Raw Vietnamese narration text.

    Returns:
        The normalized spoken text when the package is available and produces a
        non-empty string; otherwise ``None`` so callers can use their fallback.
    """
    source = str(text or "")
    if not source.strip():
        return ""
    source = _prepare_text(source)
    normalizer = _normalizer()
    if normalizer is None:
        return None
    normalize = getattr(normalizer, "normalize", None)
    if not callable(normalize):
        logger.warning("vietnormalizer object has no callable normalize method.")
        return None
    try:
        result = str(normalize(source) or "").strip()
    except Exception as exc:  # pragma: no cover - defensive for package edge cases
        logger.warning("vietnormalizer failed, using local fallback: %s", exc)
        return None
    return result or None
