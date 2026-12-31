"""News crawler service (Requirement 4).

File: app/services/crawler_service.py
Purpose: Scan configured RSS sources, parse their feed entries, deduplicate
    against already-stored articles using a URL hash and a title-prefix hash,
    and persist new articles with ``status=new``. Network access is rate-limited
    to one request per second per source (Property 2) and wrapped in bounded
    exponential-backoff retries (Requirement 4.6). Crawling the same feed twice
    never creates duplicates (Property 1, Requirement 4.4).
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import feedparser
import httpx

from app_newsflow_legacy.core.constants import (
    MAX_CRAWL_RETRIES,
    MAX_REQUESTS_PER_SECOND_PER_SOURCE,
    ArticleStatus,
)
from app_newsflow_legacy.core.exceptions import CrawlError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.rate_limiter import RateLimiter
from app_newsflow_legacy.services.retry import retry_async

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_CRAWL_CONCURRENCY",
    "DEFAULT_SOURCES",
    "FEED_FETCH_TIMEOUT",
    "ArticleStore",
    "CrawlProgress",
    "CrawlSummary",
    "CrawlerService",
    "FeedEntry",
    "FeedSpec",
    "NewsSourceLike",
    "SourceStore",
    "compute_title_hash",
    "compute_url_hash",
    "create_httpx_fetcher",
    "normalize_entry_url",
]

# Number of leading title characters hashed for duplicate detection (Req 4.4).
TITLE_HASH_PREFIX = 100

# Default per-request timeout (seconds) when fetching a feed over HTTP.
FEED_FETCH_TIMEOUT = 30.0

# Number of independent feeds/sources crawled at once. Rate limiting still
# applies per source, so this speeds up unrelated outlets without hammering one.
DEFAULT_CRAWL_CONCURRENCY = 4

# A realistic User-Agent avoids outlets rejecting default client identifiers.
_FEED_USER_AGENT = "NewsFlowAI/1.0 (+https://newsflow.ai)"

# Progress callback receiving (parsed_so_far, total_entries).
CrawlProgress = Callable[[int, int], None]


# Default RSS sources shipped with the application (Requirement 4.1). Each tuple
# is (name, homepage_url, rss_url). Vietnamese outlets first, then international.
DEFAULT_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("VnExpress", "https://vnexpress.net", "https://vnexpress.net/rss/tin-moi-nhat.rss"),
    ("Dân Trí", "https://dantri.com.vn", "https://dantri.com.vn/rss/home.rss"),
    ("Thanh Niên", "https://thanhnien.vn", "https://thanhnien.vn/rss/home.rss"),
    ("Tuổi Trẻ", "https://tuoitre.vn", "https://tuoitre.vn/rss/tin-moi-nhat.rss"),
    ("Vietnamnet", "https://vietnamnet.vn", "https://vietnamnet.vn/rss/tin-moi-nhat.rss"),
    ("Kênh 14", "https://kenh14.vn", "https://kenh14.vn/rss/home.rss"),
    ("Znews", "https://znews.vn", "https://znews.vn/rss/thoi-su.rss"),
    ("Soha", "https://soha.vn", "https://soha.vn/rss/nhip-song-moi.rss"),
    (
        "Người Đưa Tin",
        "https://www.nguoiduatin.vn",
        "https://www.nguoiduatin.vn/rss/doi-song/cong-dong-mang.rss",
    ),
    (
        "Tiền Phong",
        "https://tienphong.vn",
        "https://tienphong.vn/rss/cong-dong-mang-26.rss",
    ),
    (
        "Người Lao Động",
        "https://nld.com.vn",
        "https://nld.com.vn/rss/truy-vet-mang-xa-hoi.rss",
    ),
    ("Reuters", "https://www.reuters.com", "https://www.reutersagency.com/feed/"),
    ("BBC", "https://www.bbc.com", "https://feeds.bbci.co.uk/news/rss.xml"),
    ("AP News", "https://apnews.com", "https://apnews.com/hub/ap-top-news/rss"),
)


def compute_url_hash(url: str) -> str:
    """Return a stable SHA-256 hash of an article URL.

    Args:
        url: The canonical article URL.

    Returns:
        A 64-character hex digest of the normalized URL.
    """
    return hashlib.sha256(url.strip().lower().encode("utf-8")).hexdigest()


def compute_title_hash(title: str) -> str:
    """Return a SHA-256 hash of the first 100 characters of a title.

    Hashing only the prefix lets near-identical headlines that diverge only in a
    trailing suffix collapse to the same key for duplicate detection (Req 4.4).

    Args:
        title: The article headline.

    Returns:
        A 64-character hex digest of the lowercased title prefix.
    """
    prefix = title.strip().lower()[:TITLE_HASH_PREFIX]
    return hashlib.sha256(prefix.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FeedEntry:
    """A single normalized RSS feed entry.

    Attributes:
        title: Entry headline.
        url: Canonical link to the article.
        summary: Short description/summary text, if present.
        author: Author name, if present.
        published: Publication timestamp, if parseable.
    """

    title: str
    url: str
    summary: str | None = None
    author: str | None = None
    published: datetime | None = None


@dataclass
class CrawlSummary:
    """Outcome of crawling one source.

    Attributes:
        source_id: The crawled source's id.
        parsed: Number of feed entries parsed.
        created: Number of new articles persisted.
        duplicates: Number of entries skipped as duplicates.
        errors: Number of entries that failed to persist.
    """

    source_id: int
    parsed: int = 0
    created: int = 0
    duplicates: int = 0
    errors: int = 0
    new_article_ids: list[int] = field(default_factory=list)


class NewsSourceLike(Protocol):
    """Structural shape of a news-source row needed by the crawler."""

    id: int
    name: str
    rss_url: str | None
    is_active: bool


class ArticleStore(Protocol):
    """Persistence port for article rows (satisfied by ``ArticleRepository``)."""

    async def exists_by_hash(self, url_hash: str, title_hash: str) -> bool:
        """Return whether an article with either hash already exists."""
        ...

    async def create(self, **fields: Any) -> Any:
        """Persist a new article row and return it."""
        ...


class SourceStore(Protocol):
    """Persistence port for news sources (satisfied by ``NewsSourceRepository``)."""

    async def create(self, **fields: Any) -> Any:
        """Persist a new news source and return it."""
        ...

    async def list_active(self) -> list[Any]:
        """Return active news sources."""
        ...


class FeedSpec(Protocol):
    """A resolved category feed to crawl (satisfied by ``ResolvedFeed``).

    Declared with read-only properties so a frozen dataclass like
    :class:`~app.services.news_feed_settings.ResolvedFeed` satisfies it.
    """

    @property
    def source_name(self) -> str:
        """Outlet name the crawled articles are attributed to."""
        ...

    @property
    def homepage(self) -> str:
        """Outlet homepage URL (used when creating the source row)."""
        ...

    @property
    def rss_url(self) -> str:
        """The category RSS feed URL to fetch."""
        ...

    @property
    def max_articles(self) -> int:
        """Max articles to keep from this feed (0 = no cap)."""
        ...

    @property
    def category(self) -> str | None:
        """Coarse category value attributed to articles from this feed."""
        ...


# Async function fetching the raw feed text for a URL. Injectable for tests.
FeedFetcher = Callable[[str], Awaitable[str]]


def create_httpx_fetcher(
    client: httpx.AsyncClient | None = None,
    *,
    timeout: float = FEED_FETCH_TIMEOUT,
) -> FeedFetcher:
    """Build a :data:`FeedFetcher` that retrieves feed text over HTTP.

    This is the production fetcher pairing ``httpx`` with ``feedparser`` (the
    parsing happens in :func:`parse_feed`). Network access is isolated behind the
    injectable :data:`FeedFetcher` port so unit tests can supply an in-memory
    fetcher instead.

    Args:
        client: An optional shared :class:`httpx.AsyncClient`. When omitted a
            short-lived client is created per request and closed afterwards.
        timeout: Per-request timeout in seconds (default 30s, Requirement 5.1
            aligned).

    Returns:
        An async callable returning the decoded feed text for a URL.

    Raises:
        CrawlError: If the request fails or returns a non-2xx status.
    """
    headers = {"User-Agent": _FEED_USER_AGENT}

    async def fetch(url: str) -> str:
        own_client = client is None
        active = client or httpx.AsyncClient(timeout=timeout, headers=headers)
        try:
            response = await active.get(url, headers=headers)
            response.raise_for_status()
            return response.text
        except httpx.HTTPError as exc:
            raise CrawlError(f"HTTP request for feed '{url}' failed: {exc}") from exc
        finally:
            if own_client:
                await active.aclose()

    return fetch


class CrawlerService:
    """Crawl RSS sources and persist new, de-duplicated articles (Req 4)."""

    def __init__(
        self,
        *,
        article_store: ArticleStore,
        source_store: SourceStore,
        fetcher: FeedFetcher | None = None,
        rate_limiter: RateLimiter | None = None,
        max_retries: int = MAX_CRAWL_RETRIES,
        crawl_concurrency: int = DEFAULT_CRAWL_CONCURRENCY,
    ) -> None:
        """Initialize the crawler.

        Args:
            article_store: Article persistence port.
            source_store: News-source persistence port.
            fetcher: Async callable returning raw feed text for a URL. Defaults
                to an ``httpx``-backed fetcher (feedparser over httpx) for
                production; tests inject an in-memory fetcher to stay decoupled
                from the network.
            rate_limiter: Per-source rate limiter; defaults to one request per
                second per source.
            max_retries: Maximum fetch attempts per source before failing.
            crawl_concurrency: Maximum independent sources or source groups to
                crawl at once. Values below 1 are clamped to 1.
        """
        self._articles = article_store
        self._sources = source_store
        self._fetch_raw = fetcher or create_httpx_fetcher()
        self._rate_limiter = rate_limiter or RateLimiter(
            MAX_REQUESTS_PER_SECOND_PER_SOURCE
        )
        self._max_retries = max_retries
        self._crawl_concurrency = max(1, int(crawl_concurrency))

    async def list_active_sources(self) -> list[Any]:
        """Return the active news sources to crawl.

        Returns:
            The active source rows from the source store.
        """
        return await self._sources.list_active()

    async def seed_default_sources(self) -> list[Any]:
        """Persist the built-in default sources missing from the store.

        Existing sources (matched by name) are left untouched, so seeding is
        idempotent.

        Returns:
            The list of newly created source rows.
        """
        existing = {getattr(s, "name", None) for s in await self._sources.list_active()}
        created: list[Any] = []
        for name, url, rss_url in DEFAULT_SOURCES:
            if name in existing:
                continue
            row = await self._sources.create(
                name=name, url=url, rss_url=rss_url, type="rss", is_active=True
            )
            created.append(row)
        logger.info("Seeded %d default sources", len(created))
        return created

    async def _fetch_feed_text(
        self, source: NewsSourceLike, *, rss_url: str | None = None
    ) -> str:
        """Fetch a source's feed text with rate limiting and retries.

        Args:
            source: The source to fetch.
            rss_url: Optional feed URL to fetch instead of ``source.rss_url``.

        Returns:
            The raw feed text.

        Raises:
            CrawlError: If the source has no RSS URL or fetching fails.
        """
        feed_url = rss_url or source.rss_url
        if not feed_url:
            raise CrawlError(f"Source '{source.name}' has no RSS URL configured.")

        await self._rate_limiter.acquire(str(source.id))

        @retry_async(attempts=self._max_retries)
        async def _do_fetch() -> str:
            return await self._fetch_raw(feed_url)

        try:
            return await _do_fetch()
        except Exception as exc:
            raise CrawlError(f"Failed to fetch feed for '{source.name}': {exc}") from exc

    async def crawl_source(
        self,
        source: NewsSourceLike,
        *,
        progress: CrawlProgress | None = None,
        rss_url: str | None = None,
        max_articles: int = 0,
        category: str | None = None,
    ) -> CrawlSummary:
        """Crawl a single source, persisting new articles and skipping dupes.

        Args:
            source: The source to crawl.
            progress: Optional callback invoked as ``(parsed, total)`` after each
                entry is processed (Requirement 4.7).
            rss_url: Optional RSS URL to crawl instead of ``source.rss_url`` (used
                to crawl a specific category feed while still attributing the
                articles to the outlet's source row).
            max_articles: Optional cap on the number of feed entries processed
                from this feed (0 means no cap). Lets the operator bound how many
                articles each source contributes per crawl.
            category: Optional category value attributed to every article from
                this feed. When the operator crawls a specific category feed this
                is authoritative (more reliable than per-page detection), so it
                is stored directly and not overwritten downstream.

        Returns:
            A :class:`CrawlSummary` of the crawl.

        Raises:
            CrawlError: If the feed cannot be fetched.
        """
        text = await self._fetch_feed_text(source, rss_url=rss_url)
        entries = parse_feed(text)
        if max_articles > 0:
            entries = entries[:max_articles]
        summary = CrawlSummary(source_id=source.id, parsed=0)
        total = len(entries)

        for index, entry in enumerate(entries, start=1):
            summary.parsed += 1
            try:
                await self._persist_entry(source, entry, summary, category=category)
            except Exception as exc:  # one bad entry must not abort the crawl
                summary.errors += 1
                logger.warning("Failed to persist entry %s: %s", entry.url, exc)
            if progress is not None:
                progress(index, total)

        logger.info(
            "Crawled '%s': parsed=%d created=%d duplicates=%d errors=%d",
            source.name,
            summary.parsed,
            summary.created,
            summary.duplicates,
            summary.errors,
        )
        return summary

    async def _persist_entry(
        self,
        source: NewsSourceLike,
        entry: FeedEntry,
        summary: CrawlSummary,
        *,
        category: str | None = None,
    ) -> None:
        """Persist one feed entry unless it is a duplicate.

        Args:
            source: The owning source.
            entry: The normalized feed entry.
            summary: The running crawl summary to update.
            category: Optional category attributed to the article from its feed.
        """
        url_hash = compute_url_hash(entry.url)
        title_hash = compute_title_hash(entry.title)
        if await self._articles.exists_by_hash(url_hash, title_hash):
            summary.duplicates += 1
            return
        row = await self._articles.create(
            source_id=source.id,
            title=entry.title,
            url=entry.url,
            author=entry.author,
            summary=entry.summary,
            images=[],
            publish_date=entry.published,
            category=category,
            status=ArticleStatus.NEW,
            url_hash=url_hash,
            title_hash=title_hash,
        )
        summary.created += 1
        row_id = getattr(row, "id", None)
        if isinstance(row_id, int):
            summary.new_article_ids.append(row_id)

    async def crawl_active_sources(
        self, *, progress: CrawlProgress | None = None
    ) -> list[CrawlSummary]:
        """Crawl every active source, isolating per-source failures.

        Args:
            progress: Optional callback reporting overall ``(done, total)``
                source progress.

        Returns:
            One :class:`CrawlSummary` per source successfully crawled.
        """
        sources = await self._sources.list_active()
        total = len(sources)
        completed = 0
        semaphore = asyncio.Semaphore(self._crawl_concurrency)

        def _emit_progress() -> None:
            nonlocal completed
            completed += 1
            if progress is not None:
                progress(completed, total)

        async def _crawl_one(source: Any) -> CrawlSummary | None:
            async with semaphore:
                try:
                    return await self.crawl_source(source)
                except CrawlError as exc:
                    logger.warning(
                        "Skipping source '%s': %s",
                        getattr(source, "name", "?"),
                        exc,
                    )
                    return None
                finally:
                    _emit_progress()

        results = await asyncio.gather(*(_crawl_one(source) for source in sources))
        return [summary for summary in results if summary is not None]

    async def _ensure_source(self, *, name: str, homepage: str) -> Any:
        """Return the outlet source row named ``name``, creating it if absent.

        Articles from every category feed of an outlet are attributed to a single
        ``news_sources`` row (the outlet), so the feed's per-category URL is used
        only for fetching, not for storage.

        Args:
            name: The outlet name (e.g. ``"VnExpress"``).
            homepage: The outlet homepage URL, used when creating the row.

        Returns:
            The existing or newly created source row.
        """
        for source in await self._sources.list_active():
            if getattr(source, "name", None) == name:
                return source
        return await self._sources.create(
            name=name, url=homepage, rss_url=None, type="rss", is_active=True
        )

    async def _crawl_resolved_feed_group(
        self,
        feeds: Sequence[tuple[int, FeedSpec]],
        *,
        on_progress: Callable[[], None],
    ) -> list[tuple[int, CrawlSummary]]:
        """Crawl one outlet's selected feeds sequentially.

        Feeds in the same source are kept sequential so one outlet is not hit
        with parallel category requests, while other outlets can run
        concurrently by the caller.
        """
        summaries: list[tuple[int, CrawlSummary]] = []
        for original_index, feed in feeds:
            try:
                source = await self._ensure_source(
                    name=feed.source_name, homepage=feed.homepage
                )
                summary = await self.crawl_source(
                    source,
                    rss_url=feed.rss_url,
                    max_articles=feed.max_articles,
                    category=feed.category,
                )
                summaries.append((original_index, summary))
            except CrawlError as exc:
                logger.warning("Skipping feed '%s': %s", getattr(feed, "rss_url", "?"), exc)
            finally:
                on_progress()
        return summaries

    async def crawl_resolved_feeds(
        self, feeds: Sequence[FeedSpec], *, progress: CrawlProgress | None = None
    ) -> list[CrawlSummary]:
        """Crawl an explicit list of category feeds chosen in News Feed settings.

        Each feed is fetched from its own category RSS URL but its articles are
        attributed to the outlet's single source row. Per-source failures are
        isolated so one broken feed never aborts the rest.

        Args:
            feeds: The resolved feeds to crawl (source name/homepage + RSS URL +
                per-feed article cap).
            progress: Optional ``(done, total)`` progress callback fired per feed.

        Returns:
            One :class:`CrawlSummary` per feed successfully crawled.
        """
        total = len(feeds)
        completed = 0
        grouped: dict[str, list[tuple[int, FeedSpec]]] = {}
        for original_index, feed in enumerate(feeds):
            grouped.setdefault(feed.source_name, []).append((original_index, feed))

        def _emit_progress() -> None:
            nonlocal completed
            completed += 1
            if progress is not None:
                progress(completed, total)

        semaphore = asyncio.Semaphore(self._crawl_concurrency)

        async def _crawl_group(
            group: Sequence[tuple[int, FeedSpec]],
        ) -> list[tuple[int, CrawlSummary]]:
            async with semaphore:
                return await self._crawl_resolved_feed_group(
                    group,
                    on_progress=_emit_progress,
                )

        grouped_results = await asyncio.gather(
            *(_crawl_group(group) for group in grouped.values())
        )
        indexed = [item for group in grouped_results for item in group]
        indexed.sort(key=lambda item: item[0])
        return [summary for _index, summary in indexed]


def _parse_published(entry: Any) -> datetime | None:
    """Extract a timezone-aware publish datetime from a feedparser entry."""
    parsed = getattr(entry, "published_parsed", None) or getattr(
        entry, "updated_parsed", None
    )
    if parsed is None:
        return None
    try:
        year, month, day, hour, minute, second = parsed[:6]
        return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None


# Some outlets publish RSS items pointing at internal dev/staging mirror hosts
# (e.g. Dan Tri leaks ``2022.dantri.dev`` links) that are unreachable from the
# public internet, causing the extraction stage to fail with connection errors.
# Rewrite those known mirror hosts back to their production host so the article
# is crawled and extracted normally.
_DEV_HOST_REWRITES: tuple[tuple[str, str], ...] = (
    ("2022.dantri.dev", "dantri.com.vn"),
    ("dantri.dev", "dantri.com.vn"),
)

def normalize_entry_url(url: str) -> str:
    """Rewrite known dev/staging mirror hosts in a feed URL to production.

    Args:
        url: The raw article link taken from an RSS entry.

    Returns:
        The URL with any known dev/staging host swapped for its production
        host; otherwise the input URL unchanged.
    """
    if not url:
        return url
    for dev_host, prod_host in _DEV_HOST_REWRITES:
        if dev_host in url:
            return url.replace(dev_host, prod_host, 1)
    return url

def parse_feed(text: str) -> list[FeedEntry]:
    """Parse raw RSS/Atom text into normalized :class:`FeedEntry` objects.

    Entries lacking both a title and a link are skipped as unusable.

    Args:
        text: Raw feed text (RSS or Atom XML).

    Returns:
        A list of normalized feed entries.
    """
    parsed = feedparser.parse(text)
    entries: list[FeedEntry] = []
    for raw in parsed.entries:
        title = (getattr(raw, "title", "") or "").strip()
        url = normalize_entry_url((getattr(raw, "link", "") or "").strip())
        if not title or not url:
            continue
        summary = getattr(raw, "summary", None)
        author = getattr(raw, "author", None)
        entries.append(
            FeedEntry(
                title=title,
                url=url,
                summary=summary.strip() if isinstance(summary, str) else None,
                author=author.strip() if isinstance(author, str) else None,
                published=_parse_published(raw),
            )
        )
    return entries
