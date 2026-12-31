"""News Feed service (read-side aggregation for the article feed).

File: app/services/news_feed_service.py
Purpose: Power the News Feed page. This service turns the normalized
    ``articles`` table (plus its ``news_source`` outlet and ``article_assets``
    images) into flat, UI-ready :class:`ArticleFeedItem` DTOs for the feed table
    and :class:`ArticleDetail` DTOs for the detail / full-article panels, and
    exposes the filter/sort/pagination and lookup operations the page needs
    (distinct sources and languages for the filter bar, total counts for
    pagination, single-article detail).

Design:
    The service depends only on a repository *port* (a typed Protocol) so it is
    fully unit-testable without a database and adheres to Clean Architecture /
    Dependency Inversion. All DTOs are frozen dataclasses of plain values, so a
    row survives after the SQLAlchemy session closes and is safe to hand to a Qt
    model on the UI thread.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import ArticleStatus, NewsCategory
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.content_intelligence_service import ContentIntelligenceService
from app_newsflow_legacy.services.image_filter import (
    is_content_image,
    is_editorial_gif,
)

logger = get_logger(__name__)

__all__ = [
    "ArticleDetail",
    "ArticleFeedItem",
    "ArticleFeedStore",
    "FeedFilterOptions",
    "NewsFeedService",
    "SourceOption",
    "project_article",
]

# Default page size for the virtualized feed (rows fetched per scroll page).
FEED_PAGE_SIZE = 100


# --- Repository port ---------------------------------------------------------


class ArticleFeedStore(Protocol):
    """Read port for the News Feed (satisfied by ``ArticleRepository``)."""

    async def list_feed(
        self,
        *,
        search: str | None = ...,
        status: ArticleStatus | None = ...,
        category: NewsCategory | None = ...,
        source_id: int | None = ...,
        language: str | None = ...,
        country: str | None = ...,
        order_by: str = ...,
        descending: bool = ...,
        limit: int | None = ...,
        offset: int | None = ...,
    ) -> list[Any]:
        """Return feed articles with the source outlet eagerly loaded."""
        ...

    async def get_detailed(self, article_id: int) -> Any | None:
        """Return a single article with source/assets eagerly loaded."""
        ...

    async def count_feed(
        self,
        *,
        search: str | None = ...,
        status: ArticleStatus | None = ...,
        category: NewsCategory | None = ...,
        source_id: int | None = ...,
        language: str | None = ...,
        country: str | None = ...,
    ) -> int:
        """Count articles matching the feed filters."""
        ...

    async def delete_all(self) -> int:
        """Delete every article and return the number removed."""
        ...


# --- DTOs --------------------------------------------------------------------


@dataclass(frozen=True)
class SourceOption:
    """A selectable source outlet for the filter bar.

    Attributes:
        id: The source primary key.
        name: The human-readable outlet name.
    """

    id: int
    name: str

@dataclass(frozen=True)
class FeedFilterOptions:
    """Distinct option values used by the News Feed filter bar."""

    sources: tuple[SourceOption, ...] = ()
    languages: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArticleFeedItem:
    """A flat, UI-ready projection of an article for the feed table.

    Every field is a plain value (no ORM/lazy attributes) so the row survives
    after the database session closes and is safe to hand to a Qt model.
    """

    id: int
    title: str
    summary: str
    source_id: int | None
    source_name: str
    rss_source: str
    author: str
    url: str
    thumbnail: str | None
    category: str
    language: str
    country: str
    status: ArticleStatus
    viral_score: float | None
    fact_check_status: str
    word_count: int
    image_count: int
    published_at: datetime | None
    created_at: datetime | None
    opportunity_score: float | None = None
    opportunity_rationale: str = ""
    score_components: dict[str, str] = field(default_factory=dict)

    @property
    def status_label(self) -> str:
        """Return a human-readable label for the pipeline status."""
        return self.status.value.replace("_", " ").title()

    @property
    def viral_percent(self) -> int | None:
        """Return the viral score as a clamped integer, or None when unset."""
        if self.viral_score is None:
            return None
        return round(max(0.0, min(100.0, self.viral_score)))

    @property
    def opportunity_percent(self) -> int | None:
        """Return the unified opportunity score as a clamped integer."""
        if self.opportunity_score is None:
            return None
        return round(max(0.0, min(100.0, self.opportunity_score)))


@dataclass(frozen=True)
class ArticleDetail:
    """Full detail of a single article for the detail and viewer panels."""

    item: ArticleFeedItem
    content: str
    tags: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    content_blocks: list[dict[str, str]] = field(default_factory=list)
    video_urls: list[str] = field(default_factory=list)

    @property
    def lead_image(self) -> str | None:
        """Return the first available image, if any."""
        return self.images[0] if self.images else None


# --- Projection helpers ------------------------------------------------------


def _enum_value(value: object) -> str:
    """Return an enum's ``.value`` (or the stringified value, empty for None)."""
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _coalesce_str(value: object) -> str:
    """Return a trimmed string for a possibly-None value."""
    return "" if value is None else str(value).strip()


def _coerce_status(value: object) -> ArticleStatus:
    """Coerce a stored status value into an :class:`ArticleStatus`."""
    if isinstance(value, ArticleStatus):
        return value
    try:
        return ArticleStatus(str(getattr(value, "value", value)))
    except ValueError:
        return ArticleStatus.NEW


# Regex to detect VnExpress/VN CDN placeholder thumbnails (w=220, q=80, dpr=1)
# and upgrade them to full-resolution variants.
_VN_CDN_PLACEHOLDER_RE = re.compile(
    r"(https?://i\d+-vnexpress\.vnecdn\.net/.+?)\?w=\d+&h=\d+&q=\d+&dpr=\d+&fit=crop&s=\w+"
)
_VN_CDN_LOW_Q_RE = re.compile(r"[?&]w=(?:2[0-9]{2}|1[0-9]{2})(?:&|$)")


def _upgrade_image_url(url: str) -> str:
    """Upgrade low-res VnExpress CDN placeholder URLs to full resolution.

    VnExpress CDN serves the same image at multiple qualities via query params:
      - Placeholder: ?w=220&h=0&q=80&dpr=1&fit=crop&s=...  (14KB, blurry)
      - Full-res:    ?w=1200&h=0&q=100&dpr=1&fit=crop&s=... (800KB, sharp)

    For articles extracted before the fix (which captured the placeholder URL),
    this upgrades the URL by replacing the quality/size params. The CDN serves
    the same image regardless of the ``s=`` signature param (it's a cache key,
    not auth), so the upgraded URL downloads fine.

    Args:
        url: An image URL that may be a VnExpress CDN placeholder.

    Returns:
        The upgraded full-res URL, or the original URL unchanged if not a match.
    """
    if "vnecdn.net/" not in url:
        return url
    # Detect low-res params: w < 300
    if not _VN_CDN_LOW_Q_RE.search(url):
        return url
    # Replace query params for higher resolution
    upgraded = re.sub(r"([?&])w=\d+", r"\g<1>w=1200", url)
    upgraded = re.sub(r"([?&])q=\d+", r"\g<1>q=100", upgraded)
    upgraded = re.sub(r"([?&])dpr=\d+", r"\g<1>dpr=1", upgraded)
    return upgraded


def _image_urls(article: Any) -> list[str]:
    """Collect image URLs for an article from its JSON ``images`` and assets.

    Prefers the structured ``article_assets`` rows (persisted by the extraction
    stage) and falls back to / merges the raw ``images`` JSON column. The result
    is de-duplicated while preserving first-seen order so the lead image stays
    first.

    Args:
        article: The eagerly-loaded article row.

    Returns:
        An ordered, de-duplicated list of image URLs.
    """
    urls: list[str] = []
    seen: set[str] = set()

    def _add(candidate: object) -> None:
        if isinstance(candidate, str):
            url = candidate.strip()
        elif isinstance(candidate, dict):
            raw = candidate.get("url")
            url = raw.strip() if isinstance(raw, str) else ""
        else:
            url = ""
        if not url or url.startswith("data:"):
            return
        # Decode HTML entities (&amp; -> &) so the URL is a valid request target.
        # Extraction may persist URLs with escaped ampersands; left as-is they
        # break the VnExpress CDN signature param and yield a 401.
        url = html.unescape(url)
        if url in seen:
            return
        # Upgrade low-res VN CDN placeholders to full-resolution variants so
        # articles extracted before the fix still display sharp images.
        url = _upgrade_image_url(url)
        if url in seen:
            return
        # Defense-in-depth: drop site chrome (logos/icons/SVGs) that older
        # extractions persisted before the content-image filter existed, so the
        # feed never shows a VnExpress logo in place of the real article photo.
        # Editorial animated-GIF clips (Soha/Kenh14 ``GifPhoto`` figures) are
        # genuine article media; the shared filter rejects every ``.gif`` as
        # chrome, so re-admit them here to match the extraction engine and keep
        # such clips (the article's only photo on clip stories) from vanishing.
        if not is_content_image(url) and not is_editorial_gif(url):
            return
        seen.add(url)
        urls.append(url)

    raw_images = getattr(article, "images", None)
    if isinstance(raw_images, list):
        for entry in raw_images:
            _add(entry)

    for asset in getattr(article, "assets", []) or []:
        if _enum_value(getattr(asset, "type", "image")) in ("", "image"):
            _add(getattr(asset, "url", None))

    # Inline body images live only in ``content_blocks`` (the positioned
    # text/image stream from trafilatura XML extraction). Older feeds skipped
    # them, so the News Feed viewer showed blank gaps for photos that the
    # Content Studio (which reads content_blocks) rendered fine. Collect them
    # here so both surfaces expose the same complete image set.
    raw_blocks = getattr(article, "content_blocks", None)
    if isinstance(raw_blocks, list):
        for block in raw_blocks:
            if not isinstance(block, dict):
                continue
            if str(block.get("type", "")).lower() != "image":
                continue
            _add(block.get("url") or block.get("src") or block.get("local_path"))

    return urls

def _video_urls(article: Any) -> list[str]:
    """Collect crawled article video URLs from persisted video assets.

    Video assets are intentionally kept separate from image URLs so feed
    thumbnails and the render pipeline do not try to decode video links as
    still images.
    """
    urls: list[str] = []
    seen: set[str] = set()
    for asset in getattr(article, "assets", []) or []:
        if _enum_value(getattr(asset, "type", "")) != "video":
            continue
        raw = getattr(asset, "url", None) or getattr(asset, "local_path", None)
        if not isinstance(raw, str):
            continue
        url = html.unescape(raw.strip())
        if not url or url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


def _word_count(article: Any) -> int:
    """Return an approximate word count from the article's content/summary."""
    content = getattr(article, "content", None) or getattr(article, "summary", None)
    if not isinstance(content, str) or not content.strip():
        return 0
    return len(content.split())


def _datetime_sort_key(value: datetime | None) -> str:
    """Return a sortable timestamp key that avoids naive/aware comparisons."""
    return value.isoformat() if isinstance(value, datetime) else ""

def project_article(
    article: Any,
    *,
    intelligence_service: ContentIntelligenceService | None = None,
    peer_articles: Sequence[Any] | None = None,
) -> ArticleFeedItem:
    """Project an eagerly-loaded article row into an :class:`ArticleFeedItem`.

    Args:
        article: An article row with ``source`` and ``assets`` loaded.

    Returns:
        A flat, session-independent DTO for the feed table.
    """
    source = getattr(article, "source", None)
    images = _image_urls(article)
    opportunity_score: float | None = None
    opportunity_rationale = ""
    score_components: dict[str, str] = {}
    try:
        intelligence = intelligence_service or ContentIntelligenceService()
        score = intelligence.score_article(article, peer_articles=peer_articles or [])
        opportunity_score = score.total
        opportunity_rationale = score.rationale
        score_components = {
            key: f"{component.score:.1f}: {component.rationale}"
            for key, component in score.components.items()
        }
    except Exception as exc:  # defensive: feed projection must not fail on scoring
        logger.warning(
            "Opportunity scoring failed for article %s: %s",
            getattr(article, "id", ""),
            exc,
        )
    return ArticleFeedItem(
        id=int(getattr(article, "id", 0) or 0),
        title=_coalesce_str(getattr(article, "title", "")),
        summary=_coalesce_str(getattr(article, "summary", "")),
        source_id=getattr(source, "id", None),
        source_name=_coalesce_str(getattr(source, "name", "")),
        rss_source=_coalesce_str(getattr(source, "rss_url", "")),
        author=_coalesce_str(getattr(article, "author", "")),
        url=_coalesce_str(getattr(article, "url", "")),
        thumbnail=images[0] if images else None,
        category=_enum_value(getattr(article, "category", None)),
        language=_coalesce_str(getattr(article, "language", "")),
        country=_coalesce_str(getattr(article, "country", "")),
        status=_coerce_status(getattr(article, "status", None)),
        viral_score=getattr(article, "viral_score", None),
        opportunity_score=opportunity_score,
        opportunity_rationale=opportunity_rationale,
        score_components=score_components,
        fact_check_status=_enum_value(getattr(article, "fact_check_status", None)),
        word_count=_word_count(article),
        image_count=len(images),
        published_at=getattr(article, "publish_date", None),
        created_at=getattr(article, "created_at", None),
    )


def _project_detail(article: Any, item: ArticleFeedItem) -> ArticleDetail:
    """Project a fully-loaded article row into an :class:`ArticleDetail`."""
    content = _coalesce_str(getattr(article, "content", "")) or item.summary

    tags: list[str] = []
    raw_tags = getattr(article, "tags", None)
    if isinstance(raw_tags, list):
        tags = [str(t) for t in raw_tags if t]

    keywords: list[str] = []
    raw_keywords = getattr(article, "keywords", None)
    if isinstance(raw_keywords, list):
        keywords = [str(k) for k in raw_keywords if k]

    content_blocks: list[dict[str, str]] = []
    raw_blocks = getattr(article, "content_blocks", None)
    if isinstance(raw_blocks, list):
        content_blocks = []
        for b in raw_blocks:
            if not isinstance(b, dict) or "type" not in b:
                continue
            # Upgrade old placeholder image URLs in content_blocks too.
            if b.get("type") == "image" and b.get("url"):
                b = dict(b)  # shallow copy to avoid mutating DB row
                b["url"] = _upgrade_image_url(b["url"])
            content_blocks.append(b)

    return ArticleDetail(
        item=item,
        content=content,
        tags=tags,
        keywords=keywords,
        images=_image_urls(article),
        video_urls=_video_urls(article),
        content_blocks=content_blocks,
    )


# --- Service -----------------------------------------------------------------


class NewsFeedService:
    """Project articles into UI DTOs and answer the feed's read queries.

    The service is intentionally thin: it delegates persistence to the injected
    :class:`ArticleFeedStore` port and owns only the row → DTO projection and the
    derivation of filter-bar option lists. It performs no Qt work, so it is unit
    testable against an in-memory fake store.
    """

    def __init__(
        self,
        *,
        article_store: ArticleFeedStore,
        intelligence_service: ContentIntelligenceService | None = None,
    ) -> None:
        """Initialize the service.

        Args:
            article_store: Port for reading articles (the article repository).
        """
        self._articles = article_store
        self._intelligence = intelligence_service or ContentIntelligenceService()

    async def list_items(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        category: NewsCategory | None = None,
        source_id: int | None = None,
        language: str | None = None,
        country: str | None = None,
        order_by: str = "created_at",
        descending: bool = True,
        min_opportunity_score: float | None = None,
        limit: int | None = FEED_PAGE_SIZE,
        offset: int | None = None,
    ) -> list[ArticleFeedItem]:
        """List feed items projected from detailed article rows.

        Args:
            search: Optional title/summary/author search term.
            status: Optional pipeline-status filter.
            category: Optional category filter.
            source_id: Optional source-outlet filter.
            language: Optional ISO language-code filter.
            country: Optional country filter.
            order_by: Article column to order by.
            descending: Whether to order descending.
            limit: Page size for pagination.
            offset: Row offset for pagination.

        Returns:
            UI-ready :class:`ArticleFeedItem` DTOs.
        """
        computed_order = order_by == "opportunity_score"
        computed_filter = min_opportunity_score is not None
        repository_order_by = "created_at" if computed_order or computed_filter else order_by
        repository_limit = None if computed_order or computed_filter else limit
        repository_offset = None if computed_order or computed_filter else offset
        rows = await self._articles.list_feed(
            search=search,
            status=status,
            category=category,
            source_id=source_id,
            language=language,
            country=country,
            order_by=repository_order_by,
            descending=descending,
            limit=repository_limit,
            offset=repository_offset,
        )
        items = self._project_rows(rows)
        if min_opportunity_score is not None:
            threshold = float(min_opportunity_score)
            items = [
                item for item in items
                if item.opportunity_score is not None and item.opportunity_score >= threshold
            ]
        if computed_order:
            items.sort(
                key=lambda item: (
                    item.opportunity_score if item.opportunity_score is not None else -1.0,
                    _datetime_sort_key(item.created_at),
                    item.id,
                ),
                reverse=descending,
            )
        if computed_order or computed_filter:
            start = offset or 0
            end = None if limit is None else start + limit
            items = items[start:end]
        return items

    async def count_items(
        self,
        *,
        search: str | None = None,
        status: ArticleStatus | None = None,
        category: NewsCategory | None = None,
        source_id: int | None = None,
        language: str | None = None,
        country: str | None = None,
        min_opportunity_score: float | None = None,
    ) -> int:
        """Return the number of articles matching the given filters.

        Args:
            search: Optional search term.
            status: Optional pipeline-status filter.
            category: Optional category filter.
            source_id: Optional source-outlet filter.
            language: Optional ISO language-code filter.
            country: Optional country filter.

        Returns:
            The total matching row count (drives pagination).
        """
        if min_opportunity_score is not None:
            rows = await self._articles.list_feed(
                search=search,
                status=status,
                category=category,
                source_id=source_id,
                language=language,
                country=country,
                order_by="created_at",
                descending=True,
            )
            items = self._project_rows(rows)
            threshold = float(min_opportunity_score)
            return len([
                item for item in items
                if item.opportunity_score is not None and item.opportunity_score >= threshold
            ])
        return await self._articles.count_feed(
            search=search,
            status=status,
            category=category,
            source_id=source_id,
            language=language,
            country=country,
        )

    async def get_detail(self, article_id: int) -> ArticleDetail | None:
        """Return the full detail projection for an article, or None.

        Args:
            article_id: The article id to load.

        Returns:
            An :class:`ArticleDetail`, or None when the article does not exist.
        """
        article = await self._articles.get_detailed(article_id)
        if article is None:
            return None
        return _project_detail(
            article,
            project_article(article, intelligence_service=self._intelligence),
        )

    async def clear_articles(self) -> int:
        """Delete every stored article and return the number removed.

        Lets the operator reset the accumulated feed backlog and re-crawl with
        their current site/category selection.

        Returns:
            The number of articles deleted.
        """
        return await self._articles.delete_all()

    async def filter_options(self) -> FeedFilterOptions:
        """Return all filter option lists using one feed scan.

        The UI needs source, language, and country options together. Deriving
        them in one pass avoids three repeated full-feed reads on page load.

        Returns:
            Distinct source/language/country option values sorted for display.
        """
        rows = await self._articles.list_feed(order_by="created_at", descending=True)
        return self._filter_options_from_rows(rows)

    @staticmethod
    def _filter_options_from_rows(rows: Sequence[Any]) -> FeedFilterOptions:
        """Derive all feed filter option lists from loaded article rows."""
        seen_sources: dict[int, str] = {}
        languages: set[str] = set()
        countries: set[str] = set()

        for row in rows:
            source = getattr(row, "source", None)
            sid = getattr(source, "id", None)
            name = _coalesce_str(getattr(source, "name", ""))
            if isinstance(sid, int) and sid not in seen_sources:
                seen_sources[sid] = name or f"Source #{sid}"

            language = _coalesce_str(getattr(row, "language", ""))
            if language:
                languages.add(language)

            country = _coalesce_str(getattr(row, "country", ""))
            if country:
                countries.add(country)

        return FeedFilterOptions(
            sources=tuple(
                SourceOption(id=sid, name=name)
                for sid, name in sorted(seen_sources.items(), key=lambda kv: kv[1].lower())
            ),
            languages=tuple(sorted(languages)),
            countries=tuple(sorted(countries)),
        )

    async def list_sources(self) -> list[SourceOption]:
        """Return distinct source outlets present in the feed, for filtering.

        Derived from the stored articles (rather than the source table) so the
        filter only ever offers outlets that actually have articles.

        Returns:
            Distinct :class:`SourceOption` values ordered by name.
        """
        return list((await self.filter_options()).sources)

    async def list_languages(self) -> list[str]:
        """Return the distinct, non-empty language codes present in the feed.

        Returns:
            Sorted ISO language codes for the language filter.
        """
        return list((await self.filter_options()).languages)

    async def list_countries(self) -> list[str]:
        """Return the distinct, non-empty country values present in the feed.

        Returns:
            Sorted country values for the country filter.
        """
        return list((await self.filter_options()).countries)

    @staticmethod
    def project(rows: Sequence[Any]) -> list[ArticleFeedItem]:
        """Project a sequence of article rows into feed items.

        Args:
            rows: Article rows to project.

        Returns:
            The projected feed items.
        """
        return [
            project_article(
                row,
                peer_articles=[other for other in rows if other is not row],
            )
            for row in rows
        ]

    def _project_rows(self, rows: Sequence[Any]) -> list[ArticleFeedItem]:
        """Project rows with shared peer context for opportunity scoring."""
        return [
            project_article(
                row,
                intelligence_service=self._intelligence,
                peer_articles=[other for other in rows if other is not row],
            )
            for row in rows
        ]
