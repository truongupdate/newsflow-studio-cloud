"""Production auto-publish orchestrator with retry and webhooks."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from app.services.auto_publish.reddit_scraper import RedditScraper
from app.services.auto_publish.scheduler import AutoPublishScheduler
from app.services.auto_publish.webhook import WebhookNotifier
from app.services.auto_publish.retry import retry_with_backoff
from app.services.publishers.factory import PublisherFactory

logger = logging.getLogger(__name__)


class AutoPublishOrchestrator:
    """Orchestrates automated content collection and publishing."""
    
    def __init__(self, cache_dir: Path, webhook_url: str | None = None):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.reddit = RedditScraper()
        self.scheduler = AutoPublishScheduler()
        self.publisher_factory = PublisherFactory()
        self.webhook = WebhookNotifier(webhook_url or os.getenv("AUTOPUBLISH_WEBHOOK_URL"))
        self.jobs: dict[str, dict[str, Any]] = {}

