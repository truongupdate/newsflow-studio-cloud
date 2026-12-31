"""Article extraction stage: NEW → EXTRACTED (Requirement 5).

File: app/services/extraction_stage.py
Purpose: Drive full-article extraction as a distinct pipeline stage that runs
    after crawling. For each freshly-crawled article (status ``NEW``) it fetches
    the original HTML, runs the :class:`~app.services.extraction_service.ExtractionService`
    (trafilatura → newspaper3k with a quality gate), derives topical metadata
    (category/tags/keywords) via :mod:`app.services.article_metadata`, and
    persists the full ``content``, ``images``, ``language``, ``author``,
    ``publish_date``, ``category``, ``tags``, ``keywords`` onto the article,
    promoting its status to ``EXTRACTED``. Images are persisted as
    ``article_assets`` by the extraction service.

Why a separate stage:
    Crawling only records the RSS headline + link + summary (fast, rate-limited,
    dedupe-friendly). Extraction is slower (one HTTP fetch + parse per article)
    and must never block or abort the crawl. Splitting the two keeps each step
    single-purpose and lets extraction be retried independently. The crawler no
    longer stores the RSS ``summary`` as the article body — the body always comes
    from extracting the original HTML.

Design:
    Depends only on typed ports (an extraction service shape and an article
    store) so it is fully unit-testable without a database or the network. One
    article's failure is logged and isolated; it never aborts the batch.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import (
    DEFAULT_EXTRACTION_CONCURRENCY,
    ArticleStatus,
    NewsCategory,
)
from app_newsflow_legacy.core.exceptions import ExtractionError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.article_metadata import extract_article_metadata
from app_newsflow_legacy.services.extraction_service import ArticleExtractResult

logger = get_logger(__name__)

__all__ = [
    "ArticleExtractionStage",
    "Extracting",
    "ExtractionStageSummary",
    "ExtractionStore",
]

# Progress callback receiving (done_so_far, total).
ExtractionProgress = Callable[[int, int], None]


class Extracting(Protocol):
    """The extraction-service shape this stage depends on.

    Satisfied by :class:`~app.services.extraction_service.ExtractionService`.
    """

    async def extract(
        self, url: str, *, article_id: int | None = ...
    ) -> ArticleExtractResult:
        """Fetch and extract structured content for an article URL."""
        ...


class ExtractionStore(Protocol):
    """Persistence port for reading NEW articles and writing extracted fields.

    Satisfied by :class:`~app.repositories.article_repository.ArticleRepository`
    (``list_by_status`` + ``get`` + ``update`` from the base repository).
    """

    async def list_by_status(
        self, status: ArticleStatus, *, limit: int | None = ...
    ) -> list[Any]:
        """Return articles with the given pipeline status."""
        ...

    async def get(self, id_: int) -> Any:
        """Return an article row by id, or None when absent."""
        ...

    async def update(self, id_: int, **values: Any) -> Any:
        """Update an article row by id and return it (or None if absent)."""
        ...


@dataclass
class ExtractionStageSummary:
    """Outcome of running the extraction stage over a batch of articles.

    Attributes:
        total: Number of articles considered.
        extracted: Number successfully extracted and promoted to ``EXTRACTED``.
        failed: Number whose extraction failed (kept at their prior status).
    """

    total: int = 0
    extracted: int = 0
    failed: int = 0


class ArticleExtractionStage:
    """Extract full content for crawled articles and promote them to EXTRACTED."""

    def __init__(
        self,
        *,
        extraction_service: Extracting,
        article_store: ExtractionStore,
        concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
    ) -> None:
        """Initialize the stage.

        Args:
            extraction_service: The engine that fetches HTML and extracts
                structured content (and persists image assets).
            article_store: Port for reading NEW articles and updating them.
            concurrency: Maximum number of articles extracted in parallel.
                Extraction is network-bound, so a bounded worker pool speeds up
                large batches; clamped to at least 1.
        """
        self._extractor = extraction_service
        self._articles = article_store
        self._concurrency = max(1, concurrency)

    async def run_pending(
        self,
        *,
        limit: int | None = None,
        progress: ExtractionProgress | None = None,
    ) -> ExtractionStageSummary:
        """Extract every article currently in the ``NEW`` status.

        Args:
            limit: Optional cap on how many NEW articles to process this run.
            progress: Optional callback invoked as ``(done, total)`` after each
                article is processed (success or failure).

        Returns:
            An :class:`ExtractionStageSummary` describing the batch outcome.
        """
        pending = await self._articles.list_by_status(ArticleStatus.NEW, limit=limit)
        return await self.extract_articles(pending, progress=progress)

    async def extract_ids(
        self,
        article_ids: list[int],
        *,
        progress: ExtractionProgress | None = None,
    ) -> ExtractionStageSummary:
        """Extract a specific set of article ids (e.g. just-crawled articles).

        Used to bound extraction to the articles created by the current crawl
        run rather than the entire accumulated ``NEW`` backlog, so a per-source
        article cap is reflected in how much extraction work happens.

        Args:
            article_ids: The article ids to extract.
            progress: Optional ``(done, total)`` progress callback.

        Returns:
            An :class:`ExtractionStageSummary` describing the batch outcome.
        """
        rows = []
        for article_id in article_ids:
            row = await self._articles.get(article_id)
            if row is not None:
                rows.append(row)
        return await self.extract_articles(rows, progress=progress)

    async def extract_articles(
        self,
        articles: list[Any],
        *,
        progress: ExtractionProgress | None = None,
    ) -> ExtractionStageSummary:
        """Extract a list of article rows in parallel, isolating failures.

        Articles are processed by a bounded pool of :attr:`_concurrency` workers
        (extraction is network-bound, so this is far faster than serial fetches
        for a large batch). One article's failure never affects the others, and
        progress is reported as each article finishes.

        Args:
            articles: Article rows (each must expose ``id`` and ``url``).
            progress: Optional ``(done, total)`` progress callback fired once per
                completed article.

        Returns:
            An :class:`ExtractionStageSummary` describing the batch outcome.
        """
        summary = ExtractionStageSummary(total=len(articles))
        if not articles:
            return summary

        semaphore = asyncio.Semaphore(self._concurrency)
        done = 0

        async def _worker(article: Any) -> bool:
            nonlocal done
            async with semaphore:
                ok = await self._process_article(article)
            done += 1
            if progress is not None:
                progress(done, summary.total)
            return ok

        results = await asyncio.gather(
            *(_worker(article) for article in articles),
            return_exceptions=True,
        )
        for outcome in results:
            if outcome is True:
                summary.extracted += 1
            else:  # False or an unexpected exception from gather
                summary.failed += 1
        logger.info(
            "Extraction stage: total=%d extracted=%d failed=%d (concurrency=%d)",
            summary.total,
            summary.extracted,
            summary.failed,
            self._concurrency,
        )
        return summary

    async def _process_article(self, article: Any) -> bool:
        """Validate one row's id/url and extract it; return success.

        Args:
            article: An article row exposing ``id`` and ``url``.

        Returns:
            True when extraction succeeded and the row was updated.
        """
        article_id = getattr(article, "id", None)
        url = getattr(article, "url", None)
        if not (isinstance(article_id, int) and isinstance(url, str) and url):
            logger.warning("Skipping article with missing id/url: %r", article)
            return False
        existing_category = getattr(article, "category", None)
        return await self._extract_one(
            article_id, url, existing_category=existing_category
        )

    async def _extract_one(
        self, article_id: int, url: str, *, existing_category: str | None = None
    ) -> bool:
        """Extract one article and persist its fields; return success.

        A failure to extract (network error, quality gate not met) is logged and
        swallowed so the batch continues. The article keeps its existing
        ``summary`` and stays at ``NEW`` for a future retry.

        Args:
            article_id: The article id (used to persist image assets too).
            url: The original article URL to fetch and extract.

        Returns:
            True when extraction succeeded and the row was updated.
        """
        try:
            result = await self._extractor.extract(url, article_id=article_id)
        except ExtractionError as exc:
            logger.warning("Extraction failed for article %d (%s): %s", article_id, url, exc)
            return False
        except Exception as exc:  # never let one article abort the batch
            logger.warning(
                "Unexpected extraction error for article %d (%s): %s", article_id, url, exc
            )
            return False

        metadata = extract_article_metadata(result.raw_html, url)
        # A category assigned at crawl time from the chosen feed is authoritative
        # (e.g. VnExpress exposes no section meta, so per-page detection is weak).
        # Only fall back to detected metadata when the crawl left it unset/other.
        category = existing_category or ""
        if not category or category == NewsCategory.OTHER.value:
            category = metadata.category.value
        # Surface the human-readable section as the leading tag when available.
        tags = metadata.tags
        try:
            await self._articles.update(
                article_id,
                content=result.content,
                summary=_summary_excerpt(result.content),
                images=self._ordered_image_urls(result),
                content_blocks=result.content_blocks,
                author=result.author,
                publish_date=result.publish_date,
                language=result.language,
                category=category,
                tags=tags,
                keywords=metadata.keywords,
                status=ArticleStatus.EXTRACTED,
            )
        except Exception as exc:  # persistence failure is isolated per-article
            logger.warning("Failed to persist extracted article %d: %s", article_id, exc)
            return False
        return True

    @staticmethod
    def _ordered_image_urls(result: ArticleExtractResult) -> list[str]:
        """Return the result's image URLs, lead image first, de-duplicated.

        Args:
            result: The extraction result.

        Returns:
            An ordered, de-duplicated list of image URLs.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        candidates = (
            [result.lead_image, *result.images]
            if result.lead_image
            else list(result.images)
        )
        for url in candidates:
            if url and url not in seen:
                seen.add(url)
                ordered.append(url)
        return ordered


# Maximum characters of extracted content mirrored into the ``summary`` column
# so the feed search/preview has a real excerpt (replacing the RSS description).
_SUMMARY_LIMIT = 500
_SUMMARY_TARGET_MIN = 280
_SUMMARY_TARGET_MAX = 420
_SUMMARY_SENTENCE_RE = re.compile(r"[^.!?…]+[.!?…]+(?:[\"')\]]+)?", re.UNICODE)


def _summary_excerpt(
    content: str,
    *,
    target_min: int = _SUMMARY_TARGET_MIN,
    target_max: int = _SUMMARY_TARGET_MAX,
    hard_limit: int = _SUMMARY_LIMIT,
) -> str:
    """Build a readable extracted-content excerpt for article previews."""
    clean = " ".join((content or "").split()).strip()
    if len(clean) <= hard_limit:
        return clean

    sentences = [
        sentence.strip()
        for sentence in _SUMMARY_SENTENCE_RE.findall(clean)
        if sentence.strip()
    ]
    excerpt = ""
    for sentence in sentences:
        if len(sentence) > hard_limit:
            return _truncate_at_word(clean, hard_limit)
        candidate = f"{excerpt} {sentence}".strip() if excerpt else sentence
        if len(candidate) > hard_limit:
            break
        if excerpt and len(excerpt) >= target_min and len(candidate) > target_max:
            break
        excerpt = candidate
        if len(excerpt) >= target_min:
            break

    if excerpt:
        return excerpt
    return _truncate_at_word(clean, hard_limit)


def _truncate_at_word(text: str, hard_limit: int) -> str:
    """Truncate at a word boundary and keep room for an ellipsis."""
    if len(text) <= hard_limit:
        return text
    cut_limit = max(0, hard_limit - 3)
    cut = text[:cut_limit].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= max(40, cut_limit // 2):
        cut = cut[:last_space].rstrip()
    return f"{cut}..." if cut else ""
