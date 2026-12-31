"""Script ORM model.

File: app/database/models/script.py
Purpose: Persist an AI-generated narration script (hook/body/ending plus
    publishing metadata) for an article in a given duration format and variant.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import ScriptDuration
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article import Article
    from app_newsflow_legacy.database.models.voice import Voice


class Script(Base, IntPKMixin, TimestampMixin):
    """An AI-generated video script variant for an article.

    Attributes:
        article_id: FK to the source :class:`Article`.
        duration_type: Length preset (:class:`ScriptDuration`).
        hook: Opening attention-grabbing line.
        body: Main narration body.
        ending: Closing call-to-action / sign-off.
        title: Suggested video title (<= 60 chars).
        caption: Suggested social caption.
        hashtags: List of hashtags (JSON).
        keywords: List of SEO keywords (JSON).
        version: A/B variant index (1-based).
        ai_model: Identifier of the AI model used.
        word_count: Total word count of the script.
        estimated_duration: Estimated narration duration in seconds.
        quality_score: Computed 0-10 quality score for the generated variant.
        article: The source article.
        voices: Voices synthesized from this script.
    """

    __tablename__ = "scripts"

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
    )
    duration_type: Mapped[ScriptDuration] = mapped_column(
        str_enum_column(ScriptDuration),
        nullable=False,
    )
    hook: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    ending: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(String(60), nullable=False)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    keywords: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    word_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    article: Mapped[Article] = relationship(back_populates="scripts")
    voices: Mapped[list[Voice]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
    )
