"""Crawl worker and scheduler (Requirement 4.2, 4.3, 4.7).

File: app/workers/crawl_worker.py
Purpose: Run the news crawler on a background QThread so a manual crawl never
    freezes the UI, emitting per-article progress to the News Feed page, and
    drive a periodic crawl every N minutes via APScheduler.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from PySide6.QtCore import QThread, Signal

from app_newsflow_legacy.core.constants import DEFAULT_CRAWL_INTERVAL_MINUTES
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.crawler_service import CrawlerService, CrawlSummary
from app_newsflow_legacy.services.extraction_stage import ArticleExtractionStage
from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettingsManager

logger = get_logger(__name__)

__all__ = ["CrawlScheduler", "ManualCrawlWorker"]


class ManualCrawlWorker(QThread):
    """Crawl all active sources on a background thread (Requirement 4.3).

    Emits :attr:`progress` as ``(parsed, total)`` per parsed article so the News
    Feed page can reflect crawl progress in real time (Requirement 4.7), and
    :attr:`finished_ok` with the total number of new articles on completion.

    When an :class:`~app.services.extraction_stage.ArticleExtractionStage` is
    provided, the worker runs a second phase after crawling that fetches the
    original HTML for newly-crawled (``NEW``) articles and extracts their full
    content, images, and metadata (``NEW`` → ``EXTRACTED``). Extraction progress
    is forwarded through the same :attr:`progress` signal.

    When a :class:`~app.services.news_feed_settings.NewsFeedSettingsManager` is
    provided, the crawl phase pulls only the sites/categories the operator chose
    in News Feed settings (capped per source); otherwise it crawls every active
    source (back-compatible behavior).
    """

    #: Emitted as ``(parsed_so_far, total)`` while crawling.
    progress = Signal(int, int)
    #: Emitted as ``(done_so_far, total)`` while extracting full article content.
    extract_progress = Signal(int, int)
    #: Emitted with the total number of newly created articles on success.
    finished_ok = Signal(int)
    #: Emitted with an error message on failure.
    error = Signal(str)

    def __init__(
        self,
        service: CrawlerService,
        *,
        extraction_stage: ArticleExtractionStage | None = None,
        feed_settings_manager: NewsFeedSettingsManager | None = None,
    ) -> None:
        """Initialize the worker.

        Args:
            service: The crawler service to invoke.
            extraction_stage: Optional extraction stage run after crawling to
                populate full article content (``NEW`` → ``EXTRACTED``). When
                omitted, the worker only crawls (back-compatible behavior).
            feed_settings_manager: Optional News Feed settings manager. When
                provided, only the operator-selected sites/categories are
                crawled; otherwise every active source is crawled.
        """
        super().__init__()
        self._service = service
        self._extraction_stage = extraction_stage
        self._feed_settings = feed_settings_manager

    def run(self) -> None:  # pragma: no cover - exercised via thread start
        """Crawl every active source on a private event loop."""
        logger.info("Manual crawl started (extraction=%s).", self._extraction_stage is not None)
        try:
            created = asyncio.run(self._crawl_and_extract())
        except Exception as exc:
            logger.exception("Manual crawl failed: %s", exc)
            self.error.emit(str(exc))
            return
        logger.info("Manual crawl finished: %d new article(s).", created)
        self.finished_ok.emit(created)

    async def _crawl_and_extract(self) -> int:
        """Crawl sources then extract just this run's new articles; return count."""
        summaries = await self._crawl()
        created = sum(s.created for s in summaries)
        new_ids = [aid for summary in summaries for aid in summary.new_article_ids]
        logger.info(
            "Crawl phase complete: %d source(s), %d new article(s).",
            len(summaries),
            created,
        )
        if self._extraction_stage is not None:
            await self._extract_new(new_ids)
        return created

    async def _extract_new(self, article_ids: list[int]) -> None:
        """Extract the freshly-crawled articles (by id), forwarding progress.

        Bounding extraction to this run's new articles (rather than every
        ``NEW`` row ever crawled) keeps the work proportional to the per-source
        article cap chosen in News Feed settings.
        """
        assert self._extraction_stage is not None

        def on_progress(done: int, total: int) -> None:
            self.extract_progress.emit(done, total)

        try:
            if article_ids:
                logger.info("Extraction stage started for %d article(s).", len(article_ids))
                await self._extraction_stage.extract_ids(article_ids, progress=on_progress)
            # Retry any article still stuck at NEW (its extraction failed during
            # an earlier crawl, e.g. a transient fetch error or a JS-rendered
            # page). Without this sweep such an article keeps only its raw RSS
            # summary forever, so the News Feed viewer shows the wrong body and
            # no images. Re-running the pending backlog self-heals it on the
            # next crawl; successfully-extracted rows are already EXTRACTED and
            # are skipped, so this is bounded to the leftover failures.
            await self._extraction_stage.run_pending(progress=on_progress)
        except Exception as exc:  # extraction must not fail the crawl result
            logger.exception("Extraction stage failed after crawl: %s", exc)
        else:
            logger.info("Extraction stage finished.")

    async def _crawl(self) -> list[CrawlSummary]:
        """Crawl the selected feeds (or all active sources), forwarding progress."""

        def on_progress(parsed: int, total: int) -> None:
            self.progress.emit(parsed, total)

        if self._feed_settings is not None:
            settings = await self._feed_settings.load()
            feeds = settings.resolve_feeds()
            if feeds:
                return await self._service.crawl_resolved_feeds(
                    feeds, progress=on_progress
                )
            logger.info("No feeds selected in News Feed settings; skipping crawl.")
            return []

        sources = await self._service.list_active_sources()
        logger.info("Crawling %d active source(s).", len(sources))
        summaries: list[CrawlSummary] = []
        for source in sources:
            try:
                summary = await self._service.crawl_source(source, progress=on_progress)
                logger.info(
                    "Crawled source '%s': %d new article(s).",
                    getattr(source, "name", getattr(source, "url", "?")),
                    summary.created,
                )
                summaries.append(summary)
            except Exception as exc:
                logger.exception("Source crawl failed: %s", exc)
        return summaries


class CrawlScheduler:
    """Drive a periodic crawl of all active sources every N minutes (Req 4.2)."""

    def __init__(
        self,
        service: CrawlerService,
        *,
        interval_minutes: int = DEFAULT_CRAWL_INTERVAL_MINUTES,
        scheduler: BackgroundScheduler | None = None,
        extraction_stage: ArticleExtractionStage | None = None,
        feed_settings_manager: NewsFeedSettingsManager | None = None,
    ) -> None:
        """Initialize the scheduler.

        Args:
            service: The crawler service to invoke periodically.
            interval_minutes: Minutes between crawls (default 15).
            scheduler: Optional pre-built scheduler (injected in tests).
            extraction_stage: Optional extraction stage run after each periodic
                crawl to populate full content for new articles.
            feed_settings_manager: Optional News Feed settings manager; when set,
                only the operator-selected sites/categories are crawled.
        """
        self._service = service
        self._interval_minutes = interval_minutes
        self._scheduler = scheduler or BackgroundScheduler()
        self._extraction_stage = extraction_stage
        self._feed_settings = feed_settings_manager
        self._job_id = "crawl-active-sources"

    def _run_crawl(self) -> None:
        """Execute one crawl cycle (and extraction) on a private event loop."""
        logger.info("Scheduled crawl cycle started.")
        try:
            asyncio.run(self._crawl_then_extract())
        except Exception as exc:  # pragma: no cover - defensive logging
            logger.exception("Scheduled crawl failed: %s", exc)
        else:
            logger.info("Scheduled crawl cycle finished.")

    async def _crawl_then_extract(self) -> None:
        """Crawl selected feeds (or all active sources), then extract new ids."""
        summaries = await self._run_scheduled_crawl()
        if self._extraction_stage is None:
            return
        new_ids = [aid for summary in summaries for aid in summary.new_article_ids]
        logger.info("Scheduled extraction started for %d article(s).", len(new_ids))
        try:
            if new_ids:
                await self._extraction_stage.extract_ids(new_ids)
            # Heal articles left at NEW by an earlier failed extraction so they
            # stop rendering only their raw RSS summary (see ManualCrawlWorker).
            await self._extraction_stage.run_pending()
        except Exception as exc:  # pragma: no cover - defensive logging
            logger.exception("Scheduled extraction failed: %s", exc)
        else:
            logger.info("Scheduled extraction finished for %d article(s).", len(new_ids))

    async def _run_scheduled_crawl(self) -> list[CrawlSummary]:
        """Crawl using the operator's feed selection when configured."""
        if self._feed_settings is not None:
            settings = await self._feed_settings.load()
            feeds = settings.resolve_feeds()
            if feeds:
                return await self._service.crawl_resolved_feeds(feeds)
            logger.info("No feeds selected in News Feed settings; skipping scheduled crawl.")
            return []
        return await self._service.crawl_active_sources()

    def start(self) -> None:
        """Register the periodic job and start the scheduler if needed."""
        self._scheduler.add_job(
            self._run_crawl,
            trigger=IntervalTrigger(minutes=self._interval_minutes),
            id=self._job_id,
            replace_existing=True,
        )
        if not self._scheduler.running:
            self._scheduler.start()
        logger.info("Crawl scheduler started (every %sm)", self._interval_minutes)

    def stop(self) -> None:
        """Shut down the scheduler without waiting for running jobs."""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
        logger.info("Crawl scheduler stopped")
