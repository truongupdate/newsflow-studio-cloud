"""Voice ORM model.

File: app/database/models/voice.py
Purpose: Persist a synthesized narration audio track generated from a script,
    keyed by a text+voice hash for caching.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.script import Script
    from app_newsflow_legacy.database.models.video import Video


class Voice(Base, IntPKMixin, TimestampMixin):
    """A synthesized audio track for a script.

    Attributes:
        script_id: FK to the source :class:`Script`.
        provider: TTS provider identifier (e.g. ``"elevenlabs"``).
        voice_id: Provider-specific voice identifier.
        audio_path: Filesystem path to the generated MP3.
        duration_sec: Audio duration in seconds.
        size_bytes: File size in bytes.
        text_hash: ``sha256(text + voice_id)`` cache key.
        script: The source script.
        videos: Videos that use this voice track.
    """

    __tablename__ = "voices"

    script_id: Mapped[int] = mapped_column(
        ForeignKey("scripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    voice_id: Mapped[str] = mapped_column(String(128), nullable=False)
    audio_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    script: Mapped[Script] = relationship(back_populates="voices")
    videos: Mapped[list[Video]] = relationship(back_populates="voice")
