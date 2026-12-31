"""Article ORM model.

File: app/database/models/article.py
Purpose: Persist a crawled and extracted news item plus its pipeline status,
    viral score, and fact-check outcome.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import ArticleStatus, FactCheckStatus
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin, UpdatedAtMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article_asset import ArticleAsset
    from app_newsflow_legacy.database.models.news_source import NewsSource
    from app_newsflow_legacy.database.models.script import Script
    from app_newsflow_legacy.database.models.video import Video


class Article(Base, IntPKMixin, TimestampMixin, UpdatedAtMixin):
    """A single crawled news article and its pipeline metadata.

    Attributes:
        source_id: FK to the originating :class:`NewsSource`.
        title: Article headline.
        url: Canonical article URL.
        author: Article author, if detected.
        content: Cleaned main body text.
        summary: Short summary used for scoring.
        images: List of image URLs/metadata (JSON).
        publish_date: Original publication timestamp, if known.
        category: Detected :class:`NewsCategory` value.
        language: Detected ISO language code.
        country: Detected country of origin/coverage, if any.
        tags: Free-form topical tags (JSON list).
        keywords: Extracted SEO keywords (JSON list).
        viral_score: 0-100 viral potential estimate.
        fact_check_status: Outcome of fact-check voting.
        status: Current pipeline :class:`ArticleStatus`.
        source: The originating news source.
        assets: Visual assets associated with the article.
        scripts: Generated scripts for the article.
        videos: Rendered videos for the article.
    """

    __tablename__ = "articles"
    __table_args__ = (
        Index("ix_articles_status", "status"),
        Index("ix_articles_viral_score", "viral_score"),
        Index("ix_articles_url_hash", "url_hash"),
        Index("ix_articles_title_hash", "title_hash"),
    )

    source_id: Mapped[int] = mapped_column(
        ForeignKey("news_sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    images: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    content_blocks: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    publish_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    language: Mapped[str | None] = mapped_column(String(8), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tags: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    keywords: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    viral_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    fact_check_status: Mapped[FactCheckStatus] = mapped_column(
        str_enum_column(FactCheckStatus),
        nullable=False,
        default=FactCheckStatus.PENDING,
    )
    status: Mapped[ArticleStatus] = mapped_column(
        str_enum_column(ArticleStatus),
        nullable=False,
        default=ArticleStatus.NEW,
    )
    url_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    source: Mapped[NewsSource] = relationship(back_populates="articles")
    assets: Mapped[list[ArticleAsset]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
    )
    scripts: Mapped[list[Script]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
    )
    videos: Mapped[list[Video]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
    )
