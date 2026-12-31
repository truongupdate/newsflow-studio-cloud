"""ArticleAsset ORM model.

File: app/database/models/article_asset.py
Purpose: Persist a visual asset (image/video clip) tied to an article, tracking
    its origin (article/ai/stock) and media metadata.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app_newsflow_legacy.core.constants import AssetOrigin
from app_newsflow_legacy.database.base import Base, IntPKMixin, TimestampMixin
from app_newsflow_legacy.database.models._enum import str_enum_column

if TYPE_CHECKING:
    from app_newsflow_legacy.database.models.article import Article


class ArticleAsset(Base, IntPKMixin, TimestampMixin):
    """A visual asset associated with an article.

    Attributes:
        article_id: FK to the owning :class:`Article`.
        type: Media kind (``"image"`` or ``"video"``).
        origin: Where the asset came from (:class:`AssetOrigin`).
        url: Remote source URL, if any.
        local_path: Filesystem path once downloaded/generated.
        width: Pixel width, if known.
        height: Pixel height, if known.
        size_bytes: File size in bytes, if known.
        article: The owning article.
    """

    __tablename__ = "article_assets"

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="image")
    origin: Mapped[AssetOrigin] = mapped_column(
        str_enum_column(AssetOrigin),
        nullable=False,
        default=AssetOrigin.ARTICLE,
    )
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    local_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    article: Mapped[Article] = relationship(back_populates="assets")
