"""NewsSource ORM model.

File: app/database/models/news_source.py
Purpose: Persist a crawlable news outlet (RSS/API feed) and its active state.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article import Article


class NewsSource(Base, IntPKMixin, TimestampMixin):
    """A news outlet with an RSS/API feed that the crawler scans.

    Attributes:
        name: Human-readable outlet name (e.g. ``"VnExpress"``).
        url: Homepage URL of the outlet.
        rss_url: RSS/Atom feed URL used for crawling.
        type: Feed type discriminator (``"rss"`` or ``"api"``).
        is_active: Whether the crawler should scan this source.
        articles: Articles crawled from this source.
    """

    __tablename__ = "news_sources"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    rss_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="rss")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    articles: Mapped[list[Article]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
