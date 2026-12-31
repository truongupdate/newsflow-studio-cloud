"""SQLAlchemy ORM models, one module per entity.

Importing this package registers every model on the shared ``Base.metadata`` so
Alembic autogeneration and ``create_all`` see the full schema.
"""

from __future__ import annotations

from app_newsflow_legacy.database.base import Base
from app_newsflow_legacy.database.models.article import Article
from app_newsflow_legacy.database.models.article_asset import ArticleAsset
from app_newsflow_legacy.database.models.content_job import ContentJob
from app_newsflow_legacy.database.models.download_job import (
    DownloadHistory,
    DownloadJob,
    DownloadPreset,
    DownloadSource,
)
from app_newsflow_legacy.database.models.job import Job, JobDependency, ResourceLock
from app_newsflow_legacy.database.models.log_entry import LogEntry
from app_newsflow_legacy.database.models.news_source import NewsSource
from app_newsflow_legacy.database.models.script import Script
from app_newsflow_legacy.database.models.setting import Setting
from app_newsflow_legacy.database.models.thumbnail import Thumbnail
from app_newsflow_legacy.database.models.tiktok_account import TikTokAccount
from app_newsflow_legacy.database.models.tiktok_scheduled_post import TikTokScheduledPost
from app_newsflow_legacy.database.models.tiktok_upload_history import TikTokUploadHistory
from app_newsflow_legacy.database.models.tiktok_upload_queue import TikTokUploadQueue
from app_newsflow_legacy.database.models.tiktok_video import TikTokVideo
from app_newsflow_legacy.database.models.video import Video
from app_newsflow_legacy.database.models.video_render_log import VideoRenderLog
from app_newsflow_legacy.database.models.voice import Voice

__all__ = [
    "Article",
    "ArticleAsset",
    "Base",
    "ContentJob",
    "DownloadHistory",
    "DownloadJob",
    "DownloadPreset",
    "DownloadSource",
    "Job",
    "JobDependency",
    "LogEntry",
    "NewsSource",
    "ResourceLock",
    "Script",
    "Setting",
    "Thumbnail",
    "TikTokAccount",
    "TikTokScheduledPost",
    "TikTokUploadHistory",
    "TikTokUploadQueue",
    "TikTokVideo",
    "Video",
    "VideoRenderLog",
    "Voice",
]
