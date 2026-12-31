"""Repository layer: generic and per-entity data access via the ORM.

This package is the single import surface other streams should use. Every
repository takes a ``session_factory: Callable[[], AsyncSession]`` in its
constructor (see :class:`app.repositories.base.BaseRepository`).

Example:
    from app_newsflow_legacy.repositories import ArticleRepository
    repo = ArticleRepository(session_manager.session_factory)
"""

from __future__ import annotations

from app_newsflow_legacy.repositories.article_repository import ArticleRepository
from app_newsflow_legacy.repositories.base import BaseRepository
from app_newsflow_legacy.repositories.download_repository import (
    DownloadHistoryRepository,
    DownloadJobRepository,
    DownloadPresetRepository,
    DownloadSourceRepository,
)
from app_newsflow_legacy.repositories.entity_repositories import (
    ArticleAssetRepository,
    LogRepository,
    ScriptRepository,
    SettingRepository,
    ThumbnailRepository,
    TikTokAccountRepository,
    TikTokScheduledPostRepository,
    TikTokUploadHistoryRepository,
    TikTokUploadQueueRepository,
    TikTokVideoRepository,
    VideoRenderLogRepository,
    VideoRepository,
    VoiceRepository,
)
from app_newsflow_legacy.repositories.news_source_repository import NewsSourceRepository

__all__ = [
    "ArticleAssetRepository",
    "ArticleRepository",
    "BaseRepository",
    "DownloadHistoryRepository",
    "DownloadJobRepository",
    "DownloadPresetRepository",
    "DownloadSourceRepository",
    "LogRepository",
    "NewsSourceRepository",
    "ScriptRepository",
    "SettingRepository",
    "ThumbnailRepository",
    "TikTokAccountRepository",
    "TikTokScheduledPostRepository",
    "TikTokUploadHistoryRepository",
    "TikTokUploadQueueRepository",
    "TikTokVideoRepository",
    "VideoRenderLogRepository",
    "VideoRepository",
    "VoiceRepository",
]
