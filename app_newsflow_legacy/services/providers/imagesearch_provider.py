"""Web image search provider (AI-assisted matching, Requirement 10).

File: app/services/providers/imagesearch_provider.py
Purpose: Find *real* images on the web that match an article, rather than
    generating one. An AI-backed :class:`KeywordBuilder` turns the article's
    (possibly non-English) title/category/keywords into concise English search
    phrases, and an :class:`ImageSearchProvider` queries a web image-search API
    for matching photos. The default :class:`OpenverseImageSearchProvider` is
    keyless (Creative Commons), so the feature works without extra configuration.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-02
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

from app_newsflow_legacy.core.exceptions import VisualError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "DDGSImageSearchProvider",
    "ImageResult",
    "ImageSearchProvider",
    "ImageSearchQuery",
    "KeywordBuilder",
    "OpenverseImageSearchProvider",
    "SearchPlan",
    "WikimediaImageSearchProvider",
]

# Default number of candidate images to request per search.
DEFAULT_SEARCH_LIMIT = 8

_FALLBACK_WORD_RE = re.compile(r'[^\W_]+', re.UNICODE)
_FALLBACK_STOPWORDS: frozenset[str] = frozenset(
    {
        'the', 'and', 'for', 'with', 'from', 'this', 'that', 'about',
        'news', 'article', 'update', 'brief', 'legal', 'reported', 'said',
        'nguoi', 'ngay', 'tin', 'bai', 'bao', 'cua', 'cac', 'cho', 'voi',
        'trong', 'sau', 'khi', 'duoc', 'tai', 'theo', 've', 'mot', 'nhung',
    }
)


@dataclass
class ImageResult:
    """A single matching image found on the web.

    Attributes:
        url: Direct URL to the full-resolution image.
        thumbnail: Optional thumbnail URL.
        title: Optional human-readable title/description.
        tags: Descriptive tags reported by the source (used for relevance).
        width: Pixel width, if reported.
        height: Pixel height, if reported.
        source: Optional provider/source label (e.g. ``"openverse"``).
    """

    url: str
    thumbnail: str | None = None
    title: str | None = None
    tags: list[str] = field(default_factory=list)
    width: int | None = None
    height: int | None = None
    source: str | None = None


class ImageSearchQuery(BaseModel):
    """AI-produced search phrases and relevance terms for image matching.

    Attributes:
        queries: Short English search phrases, most specific first.
        relevance_terms: English single-words describing the subject, used to
            score whether a candidate image actually matches the article.
    """

    queries: list[str] = Field(default_factory=list)
    relevance_terms: list[str] = Field(default_factory=list)


@runtime_checkable
class ImageSearchProvider(Protocol):
    """Protocol for web image-search backends."""

    name: str

    async def search(self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT) -> list[ImageResult]:
        """Return matching images for ``query`` (newest/most-relevant first)."""
        ...


class DDGSImageSearchProvider:
    """DuckDuckGo image search backed by the ``ddgs`` package.

    This provider returns real web image URLs and does not use AI. ``ddgs`` is a
    synchronous client, so calls run in a worker thread to keep Qt/background
    async workers responsive. A factory is injectable so tests can exercise the
    parser without touching the network.

    Optimizations:
        * Region/safesearch are configurable (defaults bias toward Vietnamese
          results, ``vn-vi``) so local news stories surface local imagery.
        * Over-fetches candidates then filters out tiny/icon images, broken or
          obvious-junk hosts, and duplicates before returning ``limit`` results.
    """

    name = "ddgs"

    # Hosts that almost never carry editorial/news photos (icons, sprites, ads).
    _JUNK_HOST_HINTS: tuple[str, ...] = (
        "gravatar.com",
        "googleusercontent.com/a/",
        "fbcdn.net/rsrc",
        "/favicon",
        "sprite",
        "logo",
    )
    # Minimum useful pixel dimension; smaller results are icons/thumbnails.
    _MIN_DIMENSION = 200

    def __init__(
        self,
        *,
        ddgs_factory: Callable[[], Any] | None = None,
        region: str = "vn-vi",
        safesearch: str = "moderate",
    ) -> None:
        """Initialize the provider.

        Args:
            ddgs_factory: Optional factory returning a ``DDGS``-compatible
                context manager. When omitted, imports ``ddgs.DDGS`` lazily.
            region: DDGS region code biasing results (e.g. ``"vn-vi"`` for
                Vietnam, ``"us-en"`` for global English).
            safesearch: DDGS safesearch level (``"on"``/``"moderate"``/``"off"``).
        """
        self._ddgs_factory = ddgs_factory or self._default_factory
        self._region = region
        self._safesearch = safesearch

    @staticmethod
    def _default_factory() -> Any:
        from ddgs import DDGS

        return DDGS()

    async def search(
        self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT
    ) -> list[ImageResult]:
        """Search DuckDuckGo images for ``query``.

        Args:
            query: Search phrase.
            limit: Maximum number of results to return (post-filtering).

        Returns:
            Parsed, filtered, de-duplicated direct image results, possibly empty.

        Raises:
            VisualError: If DDGS fails at runtime.
        """
        clean_query = " ".join(query.split())
        if not clean_query:
            return []
        limit = max(1, int(limit))
        # Over-fetch so quality filtering still leaves enough results.
        fetch = min(max(limit * 3, 12), 60)
        try:
            rows = await asyncio.to_thread(self._search_sync, clean_query, fetch)
        except Exception as exc:
            raise VisualError(f"Image search failed: {exc}") from exc
        parsed = self._parse(rows)
        filtered = self._filter(parsed)
        return filtered[:limit]

    def _search_sync(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Run the blocking DDGS search call with region/safesearch tuning."""
        session = self._ddgs_factory()
        kwargs: dict[str, Any] = {
            "max_results": limit,
            "region": self._region,
            "safesearch": self._safesearch,
        }

        def _call(client: Any) -> list[dict[str, Any]]:
            # Older/newer ddgs builds accept different kwargs; degrade safely.
            try:
                return list(client.images(query, **kwargs))
            except TypeError:
                return list(client.images(query, max_results=limit))

        if hasattr(session, "__enter__") and hasattr(session, "__exit__"):
            with session as ddgs:
                return _call(ddgs)
        return _call(session)

    @classmethod
    def _filter(cls, results: list[ImageResult]) -> list[ImageResult]:
        """Drop icons/junk hosts and de-duplicate by URL, preserving order."""
        seen: set[str] = set()
        kept: list[ImageResult] = []
        for result in results:
            url = (result.url or "").strip()
            if not url or url in seen:
                continue
            lowered = url.lower()
            if not lowered.startswith(("http://", "https://")):
                continue
            if any(hint in lowered for hint in cls._JUNK_HOST_HINTS):
                continue
            # Skip clearly tiny images when dimensions are reported.
            if (
                result.width
                and result.height
                and (
                    result.width < cls._MIN_DIMENSION
                    or result.height < cls._MIN_DIMENSION
                )
            ):
                continue
            seen.add(url)
            kept.append(result)
        return kept

    @staticmethod
    def _parse(payload: Any) -> list[ImageResult]:
        """Map DDGS image rows to :class:`ImageResult` objects."""
        results: list[ImageResult] = []
        rows = payload if isinstance(payload, list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get("image")
            if not isinstance(url, str) or not url.strip():
                continue
            title = row.get("title") if isinstance(row.get("title"), str) else None
            source = row.get("source") if isinstance(row.get("source"), str) else None
            tags: list[str] = []
            for value in (title, source):
                if value:
                    tags.extend(value.split())
            results.append(
                ImageResult(
                    url=url.strip(),
                    thumbnail=(
                        row.get("thumbnail")
                        if isinstance(row.get("thumbnail"), str)
                        else None
                    ),
                    title=title,
                    tags=tags,
                    width=row.get("width") if isinstance(row.get("width"), int) else None,
                    height=row.get("height") if isinstance(row.get("height"), int) else None,
                    source="ddgs",
                )
            )
        return results

class _AICompleter(Protocol):
    """Minimal AI port used to derive search phrases (satisfied by the registry)."""

    async def complete_json(self, system: str, user: str, schema: type[Any]) -> Any:
        """Return a validated schema instance for the given prompts."""
        ...


@dataclass
class SearchPlan:
    """An AI-derived plan for finding and validating matching images.

    Attributes:
        queries: Ordered English search phrases (most specific first).
        relevance_terms: Lowercased English terms used to score candidates.
    """

    queries: list[str]
    relevance_terms: list[str]


class KeywordBuilder:
    """Turn article metadata into image-search phrases and relevance terms.

    Uses an AI completer when available (good for translating non-English
    articles into effective English search terms), and falls back to a simple
    rule-based plan built from the title and keywords otherwise.
    """

    _SYSTEM = (
        "You help find real stock photos that visually match a news article for "
        "a short video. Read the article title, category, keywords, and body excerpt (which "
        "may be in Vietnamese) and identify the CONCRETE main subject of the "
        "story. Return JSON with two fields:\n"
        '  "queries": 2-4 SHORT English image-search phrases (2-5 words each) '
        "naming concrete, photographable things central to the story (e.g. "
        '"kidney stone", "hospital patient", "drinking water"), most specific '
        "first. Do NOT use vague/abstract words (news, info, concept, idea, "
        "lifestyle) or generic filler (summer, morning, people).\n"
        '  "relevance_terms": 5-10 lowercase English single nouns naming the '
        "key subjects/objects/setting of the story (used to verify a photo "
        "actually matches). Be specific to the topic.\n"
        "Avoid logos, watermarks, brand names, private individuals, direct violence, "
        "and vague words like news, concept, idea, people, or lifestyle. "
        "Focus on the true article subject and visual setting, not incidental "
        "details mentioned in passing. Prefer queries that match both headline and body."
    )

    def __init__(self, completer: _AICompleter | None = None) -> None:
        """Initialize with an optional AI completer.

        Args:
            completer: AI port (e.g. the provider registry). When ``None``, only
                the rule-based fallback is used.
        """
        self._completer = completer

    async def build(
        self,
        *,
        title: str,
        category: str = "",
        keywords: list[str] | None = None,
        content: str = "",
        language: str = "",
        source_name: str = "",
    ) -> SearchPlan:
        """Build search phrases and relevance terms for an article.

        Args:
            title: The article title.
            category: The article category value.
            keywords: Salient article keywords.

        Returns:
            A :class:`SearchPlan` with a non-empty ``queries`` list.
        """
        keyword_list = [k for k in (keywords or []) if k]
        if self._completer is not None:
            try:
                excerpt = self._excerpt(content)
                user = (
                    f"Title: {title}\nCategory: {category}\n"
                    f"Language: {language}\nSource: {source_name}\n"
                    f"Keywords: {', '.join(keyword_list)}\n"
                    f"Article excerpt: {excerpt}"
                )
                result = await self._completer.complete_json(
                    self._SYSTEM, user, ImageSearchQuery
                )
                phrases = [
                    self._compact_query(q.split())
                    for q in getattr(result, "queries", [])
                    if str(q).strip()
                ]
                phrases = [q for q in phrases if q]
                terms = [
                    t.strip().lower()
                    for t in getattr(result, "relevance_terms", [])
                    if t.strip()
                ]
                if phrases:
                    return SearchPlan(queries=phrases[:4], relevance_terms=terms[:10])
            except Exception as exc:  # AI is best-effort; fall back on any error.
                logger.warning("AI keyword build failed, using fallback: %s", exc)
        fallback = self._fallback(title, category, keyword_list, content)
        return SearchPlan(queries=[fallback], relevance_terms=[])

    @staticmethod
    def _excerpt(content: str, *, limit: int = 1200) -> str:
        compact = ' '.join(str(content or '').split())
        if len(compact) <= limit:
            return compact
        return compact[:limit].rsplit(' ', 1)[0].strip() or compact[:limit]

    @staticmethod
    def _fallback_terms(content: str, *, limit: int = 6) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()
        for raw in _FALLBACK_WORD_RE.findall(str(content or '').casefold()):
            if len(raw) < 3 or raw in _FALLBACK_STOPWORDS or raw in seen:
                continue
            seen.add(raw)
            terms.append(raw)
            if len(terms) >= limit:
                break
        return terms

    @staticmethod
    def _fallback(
        title: str, category: str, keywords: list[str], content: str = ''
    ) -> str:
        """Build a rule-based query from keywords/title (always non-empty)."""
        terms: list[str] = []
        if keywords:
            terms.extend(keywords[:5])
            terms.extend(KeywordBuilder._fallback_terms(content, limit=3))
            return KeywordBuilder._compact_query(terms) or 'news background'
        if title.strip():
            terms.extend(KeywordBuilder._fallback_terms(title, limit=5))
            terms.extend(KeywordBuilder._fallback_terms(content, limit=4))
            return KeywordBuilder._compact_query(terms) or 'news background'
        if content.strip():
            terms = KeywordBuilder._fallback_terms(content, limit=6)
            if terms:
                return KeywordBuilder._compact_query(terms) or 'news background'
        return KeywordBuilder._compact_query([category]) or 'news background'

    @staticmethod
    def _compact_query(values: list[str], *, max_words: int = 5) -> str:
        """Normalize any AI/fallback query into a concise word query."""
        words: list[str] = []
        seen: set[str] = set()
        for value in values:
            for raw in _FALLBACK_WORD_RE.findall(str(value).casefold()):
                if len(raw) < 3 or raw in _FALLBACK_STOPWORDS or raw in seen:
                    continue
                seen.add(raw)
                words.append(raw)
                if len(words) >= max_words:
                    return ' '.join(words)
        return ' '.join(words)


class OpenverseImageSearchProvider:
    """Keyless web image search backed by the Openverse API (Creative Commons).

    Openverse aggregates openly-licensed images and requires no API key for
    anonymous use, so AI-matched image search works out of the box. An injected
    :class:`httpx.AsyncClient` keeps the provider unit-testable.
    """

    name = "openverse"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.openverse.org/v1/images/",
    ) -> None:
        """Initialize the provider.

        Args:
            client: Optional shared async HTTP client (injected in tests).
            endpoint: Image search endpoint URL.
        """
        self._client = client
        self._endpoint = endpoint

    async def search(
        self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT
    ) -> list[ImageResult]:
        """Search Openverse for images matching ``query``.

        Args:
            query: The search phrase.
            limit: Maximum number of results to request.

        Returns:
            A list of :class:`ImageResult` (possibly empty when nothing matches).

        Raises:
            VisualError: If the search request fails.
        """
        if not query.strip():
            return []
        client = self._client or httpx.AsyncClient(timeout=15.0)
        own_client = self._client is None
        try:
            response = await client.get(
                self._endpoint,
                params={"q": query, "page_size": max(1, int(limit))},
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise VisualError(f"Image search failed: {exc}") from exc
        except ValueError as exc:  # malformed JSON
            raise VisualError(f"Image search returned invalid JSON: {exc}") from exc
        finally:
            if own_client:
                await client.aclose()
        return self._parse(payload)

    @staticmethod
    def _parse(payload: Any) -> list[ImageResult]:
        """Map an Openverse response payload to :class:`ImageResult` rows."""
        results: list[ImageResult] = []
        rows = payload.get("results", []) if isinstance(payload, dict) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get("url") or row.get("foreign_landing_url")
            if not isinstance(url, str) or not url:
                continue
            tags: list[str] = []
            raw_tags = row.get("tags")
            if isinstance(raw_tags, list):
                for tag in raw_tags:
                    if isinstance(tag, dict) and isinstance(tag.get("name"), str):
                        tags.append(tag["name"])
                    elif isinstance(tag, str):
                        tags.append(tag)
            results.append(
                ImageResult(
                    url=url,
                    thumbnail=(
                        row.get("thumbnail")
                        if isinstance(row.get("thumbnail"), str)
                        else None
                    ),
                    title=row.get("title") if isinstance(row.get("title"), str) else None,
                    tags=tags,
                    width=row.get("width") if isinstance(row.get("width"), int) else None,
                    height=row.get("height") if isinstance(row.get("height"), int) else None,
                    source="openverse",
                )
            )
        return results


class WikimediaImageSearchProvider:
    """Keyless web image search backed by the Wikimedia Commons API.

    Wikimedia Commons hosts tens of millions of freely-licensed media files and
    its MediaWiki API requires no API key for anonymous read access, so
    AI-matched image search works out of the box and reliably (unlike some
    services that have since started requiring authentication). The file's title
    is used as the relevance signal. An injected :class:`httpx.AsyncClient`
    keeps the provider unit-testable.
    """

    name = "wikimedia"

    # A descriptive User-Agent is requested by the Wikimedia API etiquette.
    _USER_AGENT = "NewsFlowAI/1.0 (image search; contact: app@newsflow.local)"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://commons.wikimedia.org/w/api.php",
    ) -> None:
        """Initialize the provider.

        Args:
            client: Optional shared async HTTP client (injected in tests).
            endpoint: MediaWiki API endpoint URL.
        """
        self._client = client
        self._endpoint = endpoint

    async def search(
        self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT
    ) -> list[ImageResult]:
        """Search Wikimedia Commons for images matching ``query``.

        Uses ``generator=search`` in the ``File`` namespace and pulls
        ``imageinfo`` (URL + dimensions) for each match in a single request.

        Args:
            query: The search phrase.
            limit: Maximum number of results to request.

        Returns:
            A list of :class:`ImageResult` (possibly empty when nothing matches).

        Raises:
            VisualError: If the search request fails.
        """
        if not query.strip():
            return []
        client = self._client or httpx.AsyncClient(timeout=15.0)
        own_client = self._client is None
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": "6",  # File namespace
            "gsrlimit": str(max(1, int(limit))),
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": "1200",
        }
        try:
            response = await client.get(
                self._endpoint,
                params=params,
                headers={"Accept": "application/json", "User-Agent": self._USER_AGENT},
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise VisualError(f"Image search failed: {exc}") from exc
        except ValueError as exc:  # malformed JSON
            raise VisualError(f"Image search returned invalid JSON: {exc}") from exc
        finally:
            if own_client:
                await client.aclose()
        return self._parse(payload)

    @staticmethod
    def _parse(payload: Any) -> list[ImageResult]:
        """Map a MediaWiki query response to :class:`ImageResult` rows."""
        results: list[ImageResult] = []
        if not isinstance(payload, dict):
            return results
        pages = payload.get("query", {}).get("pages", {})
        rows = pages.values() if isinstance(pages, dict) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            info_list = row.get("imageinfo")
            if not isinstance(info_list, list) or not info_list:
                continue
            info = info_list[0]
            if not isinstance(info, dict):
                continue
            # Skip non-image media (e.g. audio/video/PDF) when MIME is known.
            mime = info.get("mime")
            if isinstance(mime, str) and not mime.startswith("image/"):
                continue
            url = info.get("url")
            if not isinstance(url, str) or not url:
                continue
            # The page title ("File:Some descriptive name.jpg") is the relevance
            # signal; strip the namespace + extension into readable words.
            raw_title = str(row.get("title", ""))
            title = _clean_commons_title(raw_title)
            thumb_url = info.get("thumburl")
            width = info.get("thumbwidth")
            if not isinstance(width, int):
                width = info.get("width")
            height = info.get("thumbheight")
            if not isinstance(height, int):
                height = info.get("height")
            results.append(
                ImageResult(
                    url=thumb_url if isinstance(thumb_url, str) else url,
                    thumbnail=thumb_url if isinstance(thumb_url, str) else None,
                    title=title,
                    tags=title.split() if title else [],
                    width=width if isinstance(width, int) else None,
                    height=height if isinstance(height, int) else None,
                    source="wikimedia",
                )
            )
        return results


def _clean_commons_title(raw_title: str) -> str:
    """Turn a Commons ``File:Name.ext`` title into readable search words.

    Args:
        raw_title: The raw page title (e.g. ``"File:Hospital ward 2019.jpg"``).

    Returns:
        A cleaned, space-separated string (e.g. ``"Hospital ward 2019"``).
    """
    text = raw_title
    if ":" in text:
        text = text.split(":", 1)[1]
    # Drop a trailing file extension.
    if "." in text:
        text = text.rsplit(".", 1)[0]
    text = text.replace("_", " ").replace("-", " ")
    return " ".join(text.split())
