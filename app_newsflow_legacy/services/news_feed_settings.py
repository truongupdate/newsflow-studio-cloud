"""News Feed crawl settings: which sites/categories to crawl and how many.

File: app/services/news_feed_settings.py
Purpose: Model the operator's News Feed preferences — which outlets are enabled,
    which categories ("chuyên mục") to pull from each, and the maximum number of
    articles to keep per source per crawl — and persist them via the settings
    table. Also resolves the selected categories into the concrete list of RSS
    feeds the crawler should scan.
Design:
    Pure, serializable dataclasses plus a thin manager over the async
    ``SettingsManager``. The defaults mirror today's behavior (every catalogued
    site enabled, "latest" category) so an operator who never opens the dialog
    sees no change.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.feed_catalog import (
    FEED_CATALOG,
    catalog_source,
    category_for_slug,
)

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_MAX_ARTICLES_PER_SOURCE",
    "NEWS_FEED_SETTINGS_KEY",
    "NewsFeedSettings",
    "NewsFeedSettingsManager",
    "ResolvedFeed",
    "SettingsStore",
    "SourceSelection",
]

# Settings table key under which the News Feed preferences JSON is stored.
NEWS_FEED_SETTINGS_KEY = "news_feed.crawl"

# Default cap on articles kept per source per crawl (0 means "no limit").
DEFAULT_MAX_ARTICLES_PER_SOURCE = 50

# The default category each source pulls when the operator has not customized
# the selection (the outlet's "latest"/front-page feed).
_DEFAULT_CATEGORY_BY_SOURCE: dict[str, str] = {
    "VnExpress": "tin-moi-nhat",
    "Tuổi Trẻ": "tin-moi-nhat",
    "Thanh Niên": "home",
    "Dân Trí": "home",
    "Vietnamnet": "thoi-su",
    "Kênh 14": "home",
    "Znews": "thoi-su",
    "Soha": "nhip-song-moi",
    "Người Đưa Tin": "cong-dong-mang",
    "Tiền Phong": "cong-dong-mang",
    "Người Lao Động": "truy-vet-mang-xa-hoi",
}


class SettingsStore(Protocol):
    """Minimal async settings port (satisfied by ``SettingsManager``)."""

    async def get(self, key: str, default: Any = ...) -> Any:
        """Return a persisted setting value or the default."""
        ...

    async def set(self, key: str, value: Any) -> None:
        """Persist a setting value."""
        ...


@dataclass(frozen=True)
class ResolvedFeed:
    """A concrete feed the crawler should scan, derived from the settings.

    Attributes:
        source_key: The owning outlet identifier (e.g. ``"VnExpress"``).
        source_name: Human-readable outlet name.
        homepage: Outlet homepage URL.
        category_slug: The selected category slug.
        category_label: Human-readable category label.
        rss_url: The RSS feed URL to crawl.
        max_articles: Max articles to keep from this feed (0 = no limit).
        category: Coarse :class:`NewsCategory` value for articles from this feed
            (derived from the category slug; ``"other"`` when unmapped).
    """

    source_key: str
    source_name: str
    homepage: str
    category_slug: str
    category_label: str
    rss_url: str
    max_articles: int
    category: str


@dataclass
class SourceSelection:
    """An operator's selection for one outlet.

    Attributes:
        enabled: Whether the outlet is crawled at all.
        categories: Selected category slugs to pull from this outlet.
    """

    enabled: bool = True
    categories: list[str] = field(default_factory=list)


@dataclass
class NewsFeedSettings:
    """Operator preferences controlling what the crawler pulls.

    Attributes:
        sources: Per-source selection keyed by source identifier.
        max_articles_per_source: Cap on articles kept per source per crawl
            (0 = no limit).
    """

    sources: dict[str, SourceSelection] = field(default_factory=dict)
    max_articles_per_source: int = DEFAULT_MAX_ARTICLES_PER_SOURCE

    @classmethod
    def defaults(cls) -> NewsFeedSettings:
        """Return the default settings: every catalogued site, latest category."""
        sources: dict[str, SourceSelection] = {}
        for source in FEED_CATALOG:
            default_slug = _DEFAULT_CATEGORY_BY_SOURCE.get(
                source.key,
                source.categories[0].slug if source.categories else "",
            )
            categories = [default_slug] if default_slug else []
            sources[source.key] = SourceSelection(enabled=True, categories=categories)
        return cls(sources=sources)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict for persistence."""
        return {
            "max_articles_per_source": self.max_articles_per_source,
            "sources": {
                key: {"enabled": sel.enabled, "categories": list(sel.categories)}
                for key, sel in self.sources.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Any) -> NewsFeedSettings:
        """Rebuild settings from a persisted dict, falling back to defaults.

        Unknown sources/categories are ignored and missing ones are left to the
        caller; malformed input yields the defaults so the crawler always has a
        usable configuration.

        Args:
            data: The persisted mapping (or anything, defensively).

        Returns:
            A :class:`NewsFeedSettings` instance.
        """
        if not isinstance(data, dict):
            return cls.defaults()
        raw_sources = data.get("sources")
        sources: dict[str, SourceSelection] = {}
        if isinstance(raw_sources, dict):
            for key, sel in raw_sources.items():
                if not isinstance(sel, dict):
                    continue
                categories = sel.get("categories")
                sources[str(key)] = SourceSelection(
                    enabled=bool(sel.get("enabled", True)),
                    categories=[str(c) for c in categories]
                    if isinstance(categories, list)
                    else [],
                )
        max_articles = data.get("max_articles_per_source", DEFAULT_MAX_ARTICLES_PER_SOURCE)
        try:
            max_int = max(0, int(max_articles))
        except (TypeError, ValueError):
            max_int = DEFAULT_MAX_ARTICLES_PER_SOURCE
        if not sources:
            return cls(sources=cls.defaults().sources, max_articles_per_source=max_int)
        return cls(sources=sources, max_articles_per_source=max_int)

    def resolve_feeds(self) -> list[ResolvedFeed]:
        """Resolve enabled selections into concrete crawlable feeds.

        Only enabled sources with at least one valid catalogued category produce
        feeds. Unknown source/category keys are skipped so a stale persisted
        selection never crawls a fabricated URL.

        Returns:
            The list of :class:`ResolvedFeed` to crawl.
        """
        feeds: list[ResolvedFeed] = []
        for source_key, selection in self.sources.items():
            if not selection.enabled:
                continue
            source = catalog_source(source_key)
            if source is None:
                continue
            for slug in selection.categories:
                category = source.category(slug)
                if category is None:
                    continue
                feeds.append(
                    ResolvedFeed(
                        source_key=source.key,
                        source_name=source.name,
                        homepage=source.homepage,
                        category_slug=category.slug,
                        category_label=category.label,
                        rss_url=category.rss_url,
                        max_articles=self.max_articles_per_source,
                        category=category_for_slug(category.slug).value,
                    )
                )
        return feeds


class NewsFeedSettingsManager:
    """Load and persist :class:`NewsFeedSettings` via the settings table."""

    def __init__(self, settings_store: SettingsStore) -> None:
        """Initialize with a settings store.

        Args:
            settings_store: Async settings port (the app ``SettingsManager``).
        """
        self._store = settings_store

    async def load(self) -> NewsFeedSettings:
        """Load the persisted settings, or defaults when unset/invalid.

        Returns:
            The current :class:`NewsFeedSettings`.
        """
        raw = await self._store.get(NEWS_FEED_SETTINGS_KEY, None)
        if raw is None:
            return NewsFeedSettings.defaults()
        return NewsFeedSettings.from_dict(raw)

    async def save(self, settings: NewsFeedSettings) -> None:
        """Persist the given settings.

        Args:
            settings: The settings to store.
        """
        await self._store.set(NEWS_FEED_SETTINGS_KEY, settings.to_dict())
