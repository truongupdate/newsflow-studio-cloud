"""News source repository.

File: app/repositories/news_source_repository.py
Purpose: Data access for configured news sources.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from app_newsflow_legacy.database.models.news_source import NewsSource
from app_newsflow_legacy.repositories.base import BaseRepository


class NewsSourceRepository(BaseRepository[NewsSource]):
    """Repository for :class:`NewsSource` rows."""

    model = NewsSource

    async def list_active(self) -> list[NewsSource]:
        """List sources that are active for crawling.

        Returns:
            Active news sources ordered by name.
        """
        return await self.list(filters={"is_active": True}, order_by="name")
