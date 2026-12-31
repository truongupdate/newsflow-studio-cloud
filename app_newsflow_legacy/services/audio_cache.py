"""Hash-based audio cache for synthesized narration (Requirement 9.3).

File: app/services/audio_cache.py
Purpose: Provide a small, dependency-free content-addressed cache for TTS audio.
    Audio is keyed by ``sha256(text + voice_id)`` so an identical (text, voice)
    request resolves to the same file on disk and never triggers a second
    synthesis (Property 6). The cache is deliberately independent of the TTS
    provider abstraction and the database so it can be unit-tested in isolation
    and reused by :class:`~app.services.voice_service.VoiceService`.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = ["AudioCache"]


class AudioCache:
    """A hash-based filesystem cache for synthesized audio (Requirement 9.3).

    Each entry is stored as ``<cache_dir>/<sha256(text + voice_id)><suffix>``.
    Because the filename is fully derived from the request, identical requests
    map to the same path: a present file is a cache *hit* and an absent file is a
    cache *miss*. The cache never re-encodes or mutates audio; callers store the
    final bytes they want to serve.
    """

    def __init__(self, cache_dir: Path, *, suffix: str = ".mp3") -> None:
        """Initialize the cache.

        Args:
            cache_dir: Directory under which cached audio files are stored. It is
                created lazily on the first :meth:`put`.
            suffix: File extension for cached entries (default ``".mp3"``).
        """
        self._cache_dir = cache_dir
        self._suffix = suffix

    @property
    def cache_dir(self) -> Path:
        """Return the directory backing this cache."""
        return self._cache_dir

    @staticmethod
    def compute_key(text: str, voice_id: str) -> str:
        """Return the cache key for a ``(text, voice_id)`` pair (Property 6).

        A NUL separator prevents collisions between adjacent fields (e.g.
        ``("ab", "c")`` and ``("a", "bc")`` hash differently).

        Args:
            text: The narration text.
            voice_id: The voice identifier.

        Returns:
            A 64-character SHA-256 hex digest of ``text + voice_id``.
        """
        return hashlib.sha256(f"{text}\x00{voice_id}".encode()).hexdigest()

    def path_for(self, text: str, voice_id: str) -> Path:
        """Return the deterministic on-disk path for a ``(text, voice_id)``.

        The path is computed without touching the filesystem, so it is valid
        whether or not the entry currently exists.

        Args:
            text: The narration text.
            voice_id: The voice identifier.

        Returns:
            The absolute/relative path where the entry is (or would be) stored.
        """
        return self._cache_dir / f"{self.compute_key(text, voice_id)}{self._suffix}"

    def has(self, text: str, voice_id: str) -> bool:
        """Return whether a cached entry exists for ``(text, voice_id)``."""
        return self.path_for(text, voice_id).is_file()

    def get(self, text: str, voice_id: str) -> Path | None:
        """Return the cached audio path on a hit, or ``None`` on a miss.

        Args:
            text: The narration text.
            voice_id: The voice identifier.

        Returns:
            The path to the cached file when present, otherwise ``None``.
        """
        path = self.path_for(text, voice_id)
        if path.is_file():
            logger.debug("Audio cache hit for %s", path.name)
            return path
        logger.debug("Audio cache miss for %s", path.name)
        return None

    def put(self, text: str, voice_id: str, audio: bytes) -> Path:
        """Store ``audio`` for ``(text, voice_id)`` and return its path.

        Writing is idempotent: storing the same request again overwrites the
        entry in place and yields the same path. The cache directory is created
        on demand.

        Args:
            text: The narration text.
            voice_id: The voice identifier.
            audio: The audio bytes to cache.

        Returns:
            The path the audio was written to.
        """
        path = self.path_for(text, voice_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(audio)
        logger.debug("Audio cache stored %s (%d bytes)", path.name, len(audio))
        return path
