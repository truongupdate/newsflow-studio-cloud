"""Visual selection and generation service (Requirement 10).

File: app/services/visual_service.py
Purpose: Choose visuals for a video following a strict priority pipeline:
    article images → article-embedded video → AI-generated image → AI-generated
    video → local stock backgrounds (fallback). The pipeline always yields at
    least one asset because the stock fallback is guaranteed (Property 7).
    Selected assets are resized/cropped to 1080x1920, stored with origin
    tracking, and a cleanup job removes assets older than 30 days whose video has
    been published (Requirement 10.5).
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import inspect
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import AssetOrigin
from app_newsflow_legacy.core.exceptions import VisualError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.providers.imagegen_provider import (
    DEFAULT_IMAGE_SIZE,
    ImageGenProvider,
    PromptBuilder,
)
from app_newsflow_legacy.services.providers.imagesearch_provider import (
    DDGSImageSearchProvider,
    ImageSearchProvider,
    KeywordBuilder,
    SearchPlan,
)

logger = get_logger(__name__)

__all__ = [
    "TARGET_HEIGHT",
    "TARGET_WIDTH",
    "SelectedVisual",
    "VisualAssetStore",
    "VisualService",
    "compute_crop_box",
]

# Target 9:16 dimensions (Requirement 10.3).
TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920

# Assets older than this whose video is published are eligible for cleanup.
CLEANUP_AGE_DAYS = 30


@dataclass
class SelectedVisual:
    """A chosen visual asset.

    Attributes:
        origin: Where the asset came from (article/ai/stock).
        type: Media kind (``"image"`` or ``"video"``).
        url: Remote source URL, if any.
        local_path: Local filesystem path, if downloaded/generated.
    """

    origin: AssetOrigin
    type: str
    url: str | None = None
    local_path: str | None = None


class VisualAssetStore(Protocol):
    """Persistence port for visual assets (satisfied by ``ArticleAssetRepository``)."""

    async def create(self, **fields: Any) -> Any:
        """Persist an asset row and return it."""
        ...

    async def delete_for_article(self, article_id: int) -> int:
        """Delete all visual assets for an article."""
        ...

    async def list_for_article(self, article_id: int) -> list[Any]:
        """Return the visual asset rows belonging to an article."""
        ...


@dataclass
class ArticleVisuals:
    """Inputs describing an article's available visuals.

    Attributes:
        article_id: The owning article id.
        title: Article title (used to build AI prompts).
        category: Article category value (used to build AI prompts).
        keywords: Salient keywords (used to build AI prompts).
        image_urls: Article image URLs in priority order.
        embedded_video_url: Optional article-embedded video URL.
        content: Article body text, used only for rule-based web search terms.
        language: Detected language code when available.
        source_name: Source/publication name when available.
    """

    article_id: int
    title: str
    category: str
    keywords: list[str]
    image_urls: list[str]
    embedded_video_url: str | None = None
    content: str = ""
    language: str = ""
    source_name: str = ""


def compute_crop_box(
    src_width: int, src_height: int, *, target_ratio: float = TARGET_WIDTH / TARGET_HEIGHT
) -> tuple[int, int, int, int]:
    """Compute a centered crop box matching the target aspect ratio.

    Args:
        src_width: Source image width in pixels.
        src_height: Source image height in pixels.
        target_ratio: Desired width/height ratio (default 9:16).

    Returns:
        A ``(left, top, right, bottom)`` crop box centered on the source.
    """
    src_ratio = src_width / src_height
    if src_ratio > target_ratio:
        # Too wide: crop the sides.
        new_width = round(src_height * target_ratio)
        left = (src_width - new_width) // 2
        return (left, 0, left + new_width, src_height)
    # Too tall: crop top/bottom.
    new_height = round(src_width / target_ratio)
    top = (src_height - new_height) // 2
    return (0, top, src_width, top + new_height)


# Async function downloading bytes for a URL (injectable; optional).
Downloader = Callable[[str], Awaitable[bytes]]


# Minimum overlap score (matched terms) for a web image to be considered
# relevant to the article. Below this, the candidate is discarded.
_MIN_RELEVANCE_SCORE = 1.0

# Max seconds to wait for the AI keyword step before falling back to rule-based
# queries, so a slow/quota-limited model never stalls "Find Images with AI".
_KEYWORD_BUILD_TIMEOUT = 20.0

# DDGS often returns broad stock photos for incidental words in a headline.
# Keep only candidates that are reasonably close to the strongest match.
_DDGS_RELATIVE_RELEVANCE_FLOOR = 0.65

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

# Generic English words that must never qualify an image on their own — they
# appear in many unrelated stock titles and would cause false matches.
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "from", "this", "that", "your", "you",
        "are", "was", "new", "how", "why", "what", "who", "when", "where",
        "old", "day", "man", "men", "woman", "women", "people", "person",
        "view", "photo", "image", "picture", "scene", "summer", "winter",
        "spring", "autumn", "morning", "night", "city", "street", "art",
        "painting", "drawing", "vintage", "antique", "illustration",
        "bài", "bai", "báo", "bao", "tin", "mới", "moi", "người",
        "nguoi", "của", "cua", "các", "cac", "và", "va", "là", "la",
        "cho", "tại", "tai", "trong", "với", "voi", "được",
        "duoc",
        "dang", "đang", "sau", "khi", "này", "nay", "đó", "do", "từ",
        "tu", "theo", "ảnh", "anh", "hình", "hinh", "video", "clip",
        "news", "official", "kenh14", "việt", "viet", "nam", "vietnam",
        "benh", "bệnh", "khien", "khiến", "phu", "phụ", "nu", "nữ",
        "tang", "tăng", "nong", "nồng", "quan",
        "trọng",
        "ton", "tồn", "muc", "mức", "song", "khac", "khác", "nhau",
        "gioi", "giới", "san", "sản", "xuat", "xuất", "quyet", "quyết",
        "dinh", "định", "trung", "tam", "tâm", "dai", "đại", "hoc", "học",
        "hoi", "hội", "chung", "chứng", "buong", "buồng", "da", "đa",
        "nang", "nguy", "nguyen", "nguyên", "nhan", "nhân", "cao",
    }
)

_PLACEHOLDER_URL_MARKERS: tuple[str, ...] = (
    "logo",
    "logo_default",
    "default_logo",
    "placeholder",
    "no-image",
    "no_image",
    "favicon",
    "sprite",
    "avatar_default",
    "icon_default",
)

_VIETNAM_HINT = "Việt Nam"
_LOCATION_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("tp hcm", "tphcm", "ho chi minh", "sai gon", "saigon"), "TP HCM Việt Nam"),
    (("ha noi", "hanoi"), "Hà Nội Việt Nam"),
    (("da nang", "danang"), "Đà Nẵng Việt Nam"),
    (("can tho",), "Cần Thơ Việt Nam"),
    (("hai phong",), "Hải Phòng Việt Nam"),
)
_COUNTRY_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "an do",
            "india",
            "noida",
            "nithari",
            "uttar pradesh",
            "new delhi",
            "delhi",
            "mumbai",
        ),
        "\u1ea4n \u0110\u1ed9",
    ),
    (("trung quoc", "china", "beijing", "shanghai"), "Trung Quoc"),
    (("nhat ban", "japan", "tokyo", "osaka"), "Nhat Ban"),
    (("han quoc", "south korea", "seoul"), "Han Quoc"),
    (("hoa ky", "united states", "usa", "washington dc"), "Hoa Ky"),
)
_COUNTRY_HINT_VALUES: frozenset[str] = frozenset(
    hint for _triggers, hint in _COUNTRY_HINTS
)

_ENTITY_CODE_RE = re.compile(r"\b(?:[A-Z\u0110]-\d+|Sector-\d+)\b", re.IGNORECASE)
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,8}\b")
_ENTITY_STOPWORDS: frozenset[str] = frozenset(
    {
        "anh",
        "ba",
        "bai",
        "ban",
        "bo",
        "cac",
        "canh",
        "chi",
        "chieu",
        "cho",
        "chu",
        "co",
        "cuoc",
        "cua",
        "den",
        "du",
        "duoc",
        "hai",
        "hom",
        "khi",
        "mot",
        "nay",
        "nguoi",
        "nhung",
        "ong",
        "sang",
        "sau",
        "theo",
        "toi",
        "trong",
        "tu",
        "vai",
        "vietnam",
        "vnexpress",
    }
)

def _strip_accents(text: str) -> str:
    """Return a lowercase ASCII-ish form for cross-language matching."""
    normalized = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return stripped.replace("đ", "d")


def _tokenize(text: object) -> set[str]:
    """Lowercase and split text into word tokens, preserving Vietnamese terms."""
    if not text:
        return set()
    raw = str(text).casefold()
    tokens = set(_TOKEN_RE.findall(raw))
    ascii_text = _strip_accents(raw)
    if ascii_text != raw:
        tokens.update(_TOKEN_RE.findall(ascii_text))
    return tokens

def _is_relevance_token(token: str) -> bool:
    """Return whether a token is specific enough to qualify an image."""
    folded = _strip_accents(token)
    if not token or token in _STOPWORDS or folded in _STOPWORDS:
        return False
    if len(token) > 2:
        return True
    return len(token) >= 2 and any(ord(ch) > 127 for ch in token)

def _article_text(visuals: ArticleVisuals) -> str:
    """Join article metadata used for query/relevance planning."""
    parts = [
        visuals.title,
        visuals.category,
        visuals.language,
        visuals.source_name,
        " ".join(visuals.keywords),
        visuals.content,
    ]
    return " ".join(str(part) for part in parts if part)

def _location_hint(visuals: ArticleVisuals) -> str:
    """Return a Vietnam/location suffix for localized image search queries."""
    text = _article_text(visuals)
    raw = text.casefold()
    folded = _strip_accents(text)
    for triggers, hint in _LOCATION_HINTS:
        if "Đà Nẵng" in hint:
            if re.search(r"\b(?:đà\s+nẵng|da\s+nang|danang)\b", raw):
                return hint
            continue
        if any(_contains_phrase(folded, trigger) for trigger in triggers):
            return hint
    if _contains_phrase(folded, "viet nam") or _contains_phrase(folded, "vietnam"):
        return _VIETNAM_HINT
    for triggers, hint in _COUNTRY_HINTS:
        if any(_contains_phrase(folded, trigger) for trigger in triggers):
            return hint
    return ""

def _contains_phrase(text: str, phrase: str) -> bool:
    """Return whether a folded phrase appears on token boundaries."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None

def _trim_query(query: str, *, limit: int = 120) -> str:
    """Collapse whitespace and cap overly long search queries."""
    compact = " ".join(query.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit].rsplit(" ", 1)[0].strip() or compact[:limit].strip()

def _append_location_hint(query: str, hint: str) -> str:
    """Append only the missing pieces of a location hint to a query."""
    query = _trim_query(query)
    if not query or not hint:
        return query
    if hint in _COUNTRY_HINT_VALUES:
        folded_query = _strip_accents(query)
        folded_hint = _strip_accents(hint)
        if folded_hint in folded_query:
            return query
        return _trim_query(f"{query} {hint}")
    query_tokens = set(_TOKEN_RE.findall(_strip_accents(query)))
    missing = [
        part for part in hint.split() if _strip_accents(part) not in query_tokens
    ]
    if not missing:
        return query
    return _trim_query(f"{query} {' '.join(missing)}")

def _source_hint(source_name: str) -> str:
    clean = ' '.join(str(source_name or '').split())
    if not clean:
        return ''
    folded = _strip_accents(clean)
    if folded in {'unknown', 'source', 'rss'}:
        return ''
    return clean[:40]

def _append_source_hint(query: str, source_name: str) -> str:
    hint = _source_hint(source_name)
    if not query or not hint:
        return query
    folded_query = _strip_accents(query)
    folded_hint = _strip_accents(hint)
    if folded_hint in folded_query:
        return _trim_query(query)
    return _trim_query(f'{query} {hint}')

def _salient_terms(text: str, *, limit: int = 8) -> list[str]:
    """Extract stable, non-generic terms in original language order."""
    terms: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_RE.findall(str(text).casefold()):
        normalized = _strip_accents(raw)
        if normalized in seen or not _is_relevance_token(raw):
            continue
        seen.add(normalized)
        terms.append(raw)
        if len(terms) >= limit:
            break
    return terms

def _append_unique_term(terms: list[str], seen: set[str], value: str) -> None:
    """Append a short term once, using accent-insensitive comparison."""
    clean = value.strip(" \t\r\n.,;:()[]{}\"'")
    if not clean:
        return
    normalized = _strip_accents(clean)
    if normalized in seen or normalized in _ENTITY_STOPWORDS:
        return
    seen.add(normalized)
    terms.append(clean)

def _entity_terms(text: str, *, limit: int = 8) -> list[str]:
    """Extract proper nouns/case codes that make a DDGS query article-specific."""
    terms: list[str] = []
    seen: set[str] = set()
    raw_text = str(text or "")
    for match in _ENTITY_CODE_RE.finditer(raw_text):
        _append_unique_term(terms, seen, match.group(0))
        if len(terms) >= limit:
            return terms
    for match in _ACRONYM_RE.finditer(raw_text):
        _append_unique_term(terms, seen, match.group(0))
        if len(terms) >= limit:
            return terms
    for match in _TOKEN_RE.finditer(raw_text):
        token = match.group(0)
        folded = _strip_accents(token)
        if len(folded) < 3 or folded in _ENTITY_STOPWORDS:
            continue
        if token[:1].isupper():
            _append_unique_term(terms, seen, token)
            if len(terms) >= limit:
                break
    return terms

def _unique_preserve_order(values: list[str]) -> list[str]:
    """Deduplicate strings by accent-insensitive form while preserving order."""
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        clean = _trim_query(value)
        key = _strip_accents(clean)
        if not clean or key in seen:
            continue
        seen.add(key)
        output.append(clean)
    return output

def _manual_search_plan(visuals: ArticleVisuals) -> SearchPlan:
    """Build strict non-AI web image queries from article metadata."""
    hint = _location_hint(visuals)
    queries: list[str] = []
    entity_terms = _entity_terms(f"{visuals.title} {visuals.content}", limit=12)
    location_entity_terms = _location_entity_terms(entity_terms)
    proper_entity_terms = [term for term in entity_terms if "-" not in term]
    keyword_terms = _salient_terms(" ".join(visuals.keywords), limit=5)
    title_terms = _salient_terms(visuals.title, limit=5)
    content_terms = _salient_terms(visuals.content, limit=6)

    # Lead with an exact-article query anchored on the publishing source ONLY
    # when the story has no proper-noun entities and no location grounding of
    # its own. Such generic local stories benefit from the outlet as an anchor;
    # stories that already carry strong anchors (named entities, a location
    # hint) must not be polluted with the source brand. Built as a raw phrase
    # (not via _query_from_terms) so multi-word keyword phrases stay intact.
    source_name = visuals.source_name.strip()
    keyword_phrases = [kw.strip() for kw in visuals.keywords if kw.strip()]
    if source_name and keyword_phrases and not entity_terms and not hint:
        exact_query = _trim_query(" ".join([source_name, *keyword_phrases[:3]]))
        if exact_query:
            queries.append(exact_query)

    if location_entity_terms and keyword_terms:
        queries.append(_query_from_terms(location_entity_terms[:3] + keyword_terms[:2]))
    if proper_entity_terms and keyword_terms:
        queries.append(_query_from_terms(proper_entity_terms[:3] + keyword_terms[:2]))
    elif entity_terms and keyword_terms:
        queries.append(_query_from_terms(entity_terms[:2] + keyword_terms[:3]))
    if keyword_terms:
        queries.append(_query_from_terms(keyword_terms))
    if title_terms:
        queries.append(_query_from_terms(title_terms + keyword_terms[:2]))
    if content_terms:
        queries.append(_query_from_terms(content_terms))
    if visuals.category.strip():
        category_terms = _salient_terms(visuals.category, limit=2)
        queries.append(_query_from_terms(keyword_terms[:3] + category_terms))
    if not queries:
        fallback = _query_from_terms(_salient_terms(visuals.category, limit=5))
        queries.append(fallback or "news photo")

    queries = [_append_location_hint(query, hint) for query in queries if query]

    relevance_terms: set[str] = set()
    for source in (
        visuals.title,
        visuals.category,
        " ".join(visuals.keywords),
        " ".join(entity_terms),
        " ".join(content_terms),
    ):
        relevance_terms.update(_tokenize(source))
    return SearchPlan(
        queries=_unique_preserve_order(queries)[:4],
        relevance_terms=sorted(w for w in relevance_terms if _is_relevance_token(w)),
    )


def _query_from_terms(terms: list[str], *, max_words: int = 5) -> str:
    """Build a compact image-search query from concrete terms."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for term in terms:
        for token in _TOKEN_RE.findall(str(term)):
            folded = _strip_accents(token)
            if folded in seen or not _is_relevance_token(token):
                continue
            seen.add(folded)
            cleaned.append(token)
            if len(cleaned) >= max_words:
                return " ".join(cleaned)
    return " ".join(cleaned)


def _location_entity_terms(terms: list[str]) -> list[str]:
    """Keep extracted entities that are known location/case anchors."""
    triggers = {
        trigger
        for group in (_LOCATION_HINTS, _COUNTRY_HINTS)
        for trigger_tuple, _hint in group
        for trigger in trigger_tuple
    }
    selected: list[str] = []
    for term in terms:
        folded = _strip_accents(term)
        if folded in triggers:
            selected.append(term)
    return selected


def _is_placeholder_visual_url(url: str) -> bool:
    """Return whether a URL points to a publisher logo/default placeholder."""
    folded = _strip_accents(str(url or "").casefold())
    if not folded:
        return True
    path = folded.split("?", 1)[0]
    filename = path.rsplit("/", 1)[-1]
    if any(marker in filename for marker in _PLACEHOLDER_URL_MARKERS):
        return True
    return "/logo" in path or "/logos" in path or "/favicon" in path


def _article_image_urls(urls: list[str]) -> list[str]:
    """Return article image URLs with publisher placeholders removed."""
    return [url for url in urls if url and not _is_placeholder_visual_url(url)]


def _dedupe_key(url: str) -> str:
    """Return a key identifying the underlying image, ignoring thumb variants.

    Image hosts (notably Wikimedia) serve the same source file through many
    thumbnail URLs that differ only by size or hash-bucket path, e.g.::

        .../commons/thumb/7/70/Kidney_stone.jpg/440px-Kidney_stone.jpg
        .../commons/thumb/5/5b/Kidney_stone.jpg/640px-Kidney_stone.jpg

    Collapsing to the base file name (lowercased, without a ``NNNpx-`` prefix)
    lets the caller treat those as one image so the list isn't full of repeats.

    Args:
        url: The image URL.

    Returns:
        A normalized key for duplicate detection.
    """
    if not url:
        return ""
    # Drop any query string, then take the last path segment.
    path = url.split("?", 1)[0].rstrip("/")
    segment = path.rsplit("/", 1)[-1].lower()
    # Strip a Wikimedia-style "640px-" thumbnail size prefix.
    match = re.match(r"^\d+px-(.+)$", segment)
    if match:
        segment = match.group(1)
    return segment or path.lower()


def _relevance_score(
    result: Any, subject_terms: set[str], phrase_words: set[str]
) -> float:
    """Score how well a candidate image matches the article's subject.

    Relevance is driven by the article's *subject* vocabulary (AI relevance
    terms + the article's own keywords + category) — NOT by generic words from
    the raw search phrase. This prevents false matches like an antique painting
    titled "A Summer Shower" scoring for a weather query just because it shares
    the word "shower". Tag matches weigh more than title matches since tags are
    cleaner. A score of zero means the image is unrelated and is dropped.

    Args:
        result: The candidate :class:`ImageResult` (uses its ``title``/``tags``).
        subject_terms: The article's subject vocabulary (the strong signal).
        phrase_words: Words from the query that found this candidate (a weak,
            secondary signal — only used to break ties, never to qualify alone).

    Returns:
        A non-negative relevance score (0 == unrelated to the subject).
    """
    if not subject_terms:
        # No subject vocabulary to match against (e.g. rule-based fallback with
        # no keywords): accept on a query-word match so search still returns
        # something rather than nothing.
        title_tokens = _tokenize(getattr(result, "title", None))
        tag_tokens = _tag_tokens(result)
        return float(len((phrase_words) & (title_tokens | tag_tokens)))

    title_tokens = _tokenize(getattr(result, "title", None))
    tag_tokens = _tag_tokens(result)
    subject_title = len(subject_terms & title_tokens)
    subject_tag = len(subject_terms & tag_tokens)
    subject_overlap = subject_title + subject_tag
    if subject_overlap == 0:
        # Must share at least one real subject term with the article.
        return 0.0
    # Weight tag matches higher; add a small tie-breaker for query-word overlap.
    phrase_bonus = 0.25 * len(phrase_words & (title_tokens | tag_tokens))
    return float(subject_title) + 1.5 * float(subject_tag) + phrase_bonus


def _tag_tokens(result: Any) -> set[str]:
    """Return the union of word tokens across a candidate's tags."""
    tokens: set[str] = set()
    for tag in getattr(result, "tags", None) or []:
        tokens |= _tokenize(tag)
    return tokens


class VisualService:
    """Select visuals via the priority pipeline and manage assets (Req 10)."""

    def __init__(
        self,
        *,
        stock_dir: Path,
        store: VisualAssetStore | None = None,
        image_provider: ImageGenProvider | None = None,
        prompt_builder: PromptBuilder | None = None,
        image_search: ImageSearchProvider | None = None,
        ddgs_image_search: ImageSearchProvider | None = None,
        keyword_builder: KeywordBuilder | None = None,
    ) -> None:
        """Initialize the visual service.

        Args:
            stock_dir: Directory of local stock background images (fallback).
            store: Optional asset persistence port.
            image_provider: Optional AI image generator.
            prompt_builder: Prompt builder; a default is created if omitted.
            image_search: Optional web image-search backend used to find real,
                matching photos (AI-assisted matching).
            ddgs_image_search: Optional direct DDGS backend for the non-AI DDGS
                action. When omitted, one is created lazily.
            keyword_builder: Builds image-search phrases from article metadata;
                a default is created if omitted.
        """
        self._stock_dir = stock_dir
        self._store = store
        self._image_provider = image_provider
        self._prompts = prompt_builder or PromptBuilder()
        self._image_search = image_search
        self._ddgs_image_search = ddgs_image_search
        self._keywords = keyword_builder or KeywordBuilder()

    async def select(self, visuals: ArticleVisuals) -> list[SelectedVisual]:
        """Select visuals following the priority fallthrough chain (Req 10.1).

        The chain is: article images → embedded video → AI image → stock
        fallback. The result is always non-empty because stock backgrounds are
        guaranteed (Property 7).

        Args:
            visuals: The article's available visual inputs.

        Returns:
            A non-empty list of :class:`SelectedVisual` objects.

        Raises:
            VisualError: Only if even the stock fallback is unavailable.
        """
        selected = await self._select_chain(visuals)
        if not selected:
            stock = self._stock_fallback()
            if stock is None:
                raise VisualError(
                    "Visual pipeline produced no asset and no stock fallback exists."
                )
            selected = [stock]

        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    async def select_article(self, visuals: ArticleVisuals) -> list[SelectedVisual]:
        """Select only visuals already present in the source article.

        This backs the Content Studio "article images" action. It deliberately
        avoids AI image generation and web/DDGS search so users can choose the
        original images scraped from the article as a separate source.
        """
        selected: list[SelectedVisual] = []
        article_images = _article_image_urls(visuals.image_urls)
        if article_images:
            selected = [
                SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url)
                for url in article_images
            ]
        elif visuals.embedded_video_url:
            selected = [
                SelectedVisual(
                    origin=AssetOrigin.ARTICLE,
                    type="video",
                    url=visuals.embedded_video_url,
                )
            ]
        if not selected:
            stock = self._stock_fallback()
            if stock is None:
                raise VisualError(
                    "No article visuals found and no stock fallback exists."
                )
            selected = [stock]
        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    async def _select_chain(self, visuals: ArticleVisuals) -> list[SelectedVisual]:
        """Walk the priority chain, returning the first non-empty tier."""
        # 1. Article images.
        article_images = _article_image_urls(visuals.image_urls)
        if article_images:
            return [
                SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url)
                for url in article_images
            ]
        # 2. Article-embedded video.
        if visuals.embedded_video_url:
            return [
                SelectedVisual(
                    origin=AssetOrigin.ARTICLE,
                    type="video",
                    url=visuals.embedded_video_url,
                )
            ]
        # 3. AI-generated image.
        ai_visual = await self._try_ai_image(visuals)
        if ai_visual is not None:
            return [ai_visual]
        # 4/5. Fall through to stock fallback (handled by caller).
        return []

    async def _try_ai_image(self, visuals: ArticleVisuals) -> SelectedVisual | None:
        """Attempt AI image generation, returning None on absence/failure."""
        if self._image_provider is None:
            return None
        prompt = self._prompts.build(
            title=visuals.title,
            category=visuals.category,
            keywords=visuals.keywords,
            content=visuals.content,
        )
        try:
            data = await self._image_provider.generate(prompt, DEFAULT_IMAGE_SIZE)
        except VisualError as exc:
            logger.warning("AI image generation failed, falling through: %s", exc)
            return None
        out_dir = self._stock_dir.parent / "ai"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"ai_{visuals.article_id}.png"
        out_path.write_bytes(data)
        return SelectedVisual(
            origin=AssetOrigin.AI, type="image", local_path=str(out_path)
        )

    async def select_web(self, visuals: ArticleVisuals) -> list[SelectedVisual]:
        """Select only real-world visuals matching the article (Req 10.1).

        Unlike :meth:`select`, this never generates an AI image. It uses the
        article's own images, then any embedded video, and finally the local
        stock fallback so the result is still guaranteed non-empty. Use this for
        the "fetch matching images from the web" action.

        Args:
            visuals: The article's available visual inputs.

        Returns:
            A non-empty list of :class:`SelectedVisual` objects (origin
            ``ARTICLE`` or ``STOCK``).

        Raises:
            VisualError: Only if even the stock fallback is unavailable.
        """
        selected: list[SelectedVisual] = []
        if self._image_search is not None:
            plan = _manual_search_plan(visuals)
            selected = await self._find_web_matches(visuals, plan, limit=8)
            if not selected:
                logger.info(
                    "Non-AI web image search found no relevant matches for "
                    "article %d (queries=%s); using fallback visuals.",
                    visuals.article_id,
                    plan.queries,
                )
        article_images = _article_image_urls(visuals.image_urls)
        if not selected and article_images:
            selected = [
                SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url)
                for url in article_images
            ]
        elif not selected and visuals.embedded_video_url:
            selected = [
                SelectedVisual(
                    origin=AssetOrigin.ARTICLE,
                    type="video",
                    url=visuals.embedded_video_url,
                )
            ]
        if not selected:
            stock = self._stock_fallback()
            if stock is None:
                raise VisualError(
                    "No web/article visuals found and no stock fallback exists."
                )
            selected = [stock]
        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    async def search_ddgs(
        self, visuals: ArticleVisuals, *, limit: int = 8
    ) -> list[SelectedVisual]:
        """Find matching real images with direct DDGS image search.

        This is the explicit ``from ddgs import DDGS`` path: it uses the manual
        article query plan and does not call the AI keyword builder or the
        generic AI-assisted image-search backend.
        """
        provider = self._ddgs_image_search or DDGSImageSearchProvider()
        plan = _manual_search_plan(visuals)
        selected = await self._find_web_matches_with_provider(
            visuals,
            plan,
            provider=provider,
            limit=limit,
            relative_floor=_DDGS_RELATIVE_RELEVANCE_FLOOR,
        )
        if not selected:
            article_images = _article_image_urls(visuals.image_urls)
            if article_images:
                selected = [
                    SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url)
                    for url in article_images
                ]
            else:
                stock = self._stock_fallback()
                if stock is None:
                    return []
                selected = [stock]
        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    async def _find_web_matches(
        self, visuals: ArticleVisuals, plan: SearchPlan, *, limit: int
    ) -> list[SelectedVisual]:
        """Search the configured backend and keep only relevant web images."""
        if self._image_search is None or not plan.queries:
            return []
        return await self._find_web_matches_with_provider(
            visuals, plan, provider=self._image_search, limit=limit
        )

    async def _find_web_matches_with_provider(
        self,
        visuals: ArticleVisuals,
        plan: SearchPlan,
        *,
        provider: ImageSearchProvider,
        limit: int,
        relative_floor: float = 0.0,
    ) -> list[SelectedVisual]:
        """Search one image backend and keep only relevant web images."""
        if not plan.queries:
            return []
        relevance_terms = self._relevance_vocabulary(plan, visuals)
        candidates: list[tuple[float, Any]] = []
        seen_urls: set[str] = set()
        seen_keys: set[str] = set()
        for phrase in plan.queries:
            try:
                results = await provider.search(phrase, limit=max(limit * 3, 12))
            except VisualError as exc:
                logger.warning("Web image search failed for %r: %s", phrase, exc)
                continue
            phrase_words = {w for w in _tokenize(phrase) if _is_relevance_token(w)}
            kept = 0
            filtered_duplicate = 0
            filtered_irrelevant = 0
            for result in results:
                if result.url in seen_urls:
                    filtered_duplicate += 1
                    continue
                dedupe_key = _dedupe_key(result.url)
                if dedupe_key in seen_keys:
                    filtered_duplicate += 1
                    continue
                seen_urls.add(result.url)
                seen_keys.add(dedupe_key)
                score = _relevance_score(result, relevance_terms, phrase_words)
                if score >= _MIN_RELEVANCE_SCORE:
                    candidates.append((score, result))
                    kept += 1
                else:
                    filtered_irrelevant += 1
            logger.info(
                "Image search %s query=%r returned=%d kept=%d "
                "filtered_duplicate=%d filtered_irrelevant=%d",
                getattr(provider, "name", provider.__class__.__name__),
                phrase,
                len(results),
                kept,
                filtered_duplicate,
                filtered_irrelevant,
            )

        candidates.sort(key=lambda item: item[0], reverse=True)
        if candidates and relative_floor > 0:
            best_score = candidates[0][0]
            floor = max(_MIN_RELEVANCE_SCORE, best_score * relative_floor)
            candidates = [item for item in candidates if item[0] >= floor]
        return [
            SelectedVisual(origin=AssetOrigin.WEB, type="image", url=result.url)
            for _score, result in candidates[:limit]
        ]

    @staticmethod
    def _native_search_plan(visuals: ArticleVisuals) -> SearchPlan:
        """Build search queries in the article's own language (no translation).

        DDGS returns markedly more locally-relevant photos for native-language
        queries (e.g. Vietnamese ``"mỹ phẩm sản xuất"`` surfaces real Vietnamese
        factory images), so this plan uses the article's own keywords/title plus
        a Vietnam/location hint. Used as a final attempt when the AI/English
        plans return nothing relevant.
        """
        hint = _location_hint(visuals)
        queries: list[str] = []
        keyword_text = " ".join(visuals.keywords).strip()
        if keyword_text:
            queries.append(_append_location_hint(keyword_text, hint) if hint else keyword_text)
        title = _trim_query(visuals.title)
        if title:
            queries.append(_append_location_hint(title, hint) if hint else title)
        if visuals.keywords:
            # Pair the top keywords with the category for a tighter query.
            top = " ".join(visuals.keywords[:3]).strip()
            cat = visuals.category.strip()
            if top and cat:
                combo = f"{top} {cat}"
                queries.append(_append_location_hint(combo, hint) if hint else combo)
        relevance_terms: set[str] = set()
        for source in (visuals.title, " ".join(visuals.keywords), visuals.category):
            relevance_terms.update(_tokenize(source))
        return SearchPlan(
            queries=_unique_preserve_order([q for q in queries if q])[:4],
            relevance_terms=sorted(relevance_terms),
        )

    @staticmethod
    def _localized_search_plan(
        plan: Any, visuals: ArticleVisuals, *, include_manual: bool = True
    ) -> SearchPlan:
        """Add Vietnam/location context to AI-generated search plans."""
        hint = _location_hint(visuals)
        raw_queries = [str(q).strip() for q in getattr(plan, "queries", []) if str(q).strip()]
        queries = [
            _append_location_hint(query, hint) if hint else _trim_query(query)
            for query in raw_queries
        ]
        relevance_terms = [
            str(term).strip().casefold()
            for term in getattr(plan, "relevance_terms", []) or []
            if str(term).strip()
        ]
        if include_manual and (
            hint or visuals.content.strip() or visuals.source_name.strip()
        ):
            manual = _manual_search_plan(visuals)
            queries.extend(manual.queries[:2])
            relevance_terms.extend(manual.relevance_terms)
        return SearchPlan(
            queries=_unique_preserve_order(queries)[:4],
            relevance_terms=_unique_preserve_order(relevance_terms)[:24],
        )

    async def _build_keyword_plan(self, visuals: ArticleVisuals) -> SearchPlan:
        kwargs: dict[str, Any] = {
            'title': visuals.title,
            'category': visuals.category,
            'keywords': visuals.keywords,
        }
        try:
            parameters = inspect.signature(self._keywords.build).parameters
        except (TypeError, ValueError):
            parameters = {}
            accepts_extra = True
        else:
            accepts_extra = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in parameters.values()
            )
        for name, value in (
            ('content', visuals.content),
            ('language', visuals.language),
            ('source_name', visuals.source_name),
        ):
            if accepts_extra or name in parameters:
                kwargs[name] = value
        # Cap the AI keyword step so a slow/quota-limited model can't stall the
        # whole "Find Images with AI" action — fall back to the rule-based plan.
        try:
            return await asyncio.wait_for(
                self._keywords.build(**kwargs), timeout=_KEYWORD_BUILD_TIMEOUT
            )
        except TimeoutError:
            logger.warning(
                "AI keyword build timed out after %.0fs; using rule-based queries.",
                _KEYWORD_BUILD_TIMEOUT,
            )
            return _manual_search_plan(visuals)
        except Exception as exc:  # best-effort: never block image search on AI
            logger.warning("AI keyword build failed (%s); using rule-based queries.", exc)
            return _manual_search_plan(visuals)

    async def search_web_ai(
        self, visuals: ArticleVisuals, *, limit: int = 8
    ) -> list[SelectedVisual]:
        """Find real, matching images on the web using AI-derived search terms.

        Unlike :meth:`generate_ai`, this does NOT create a new image. It asks the
        keyword builder (AI-backed when available) to translate the article into
        concise English search phrases, then queries the web image-search
        provider for real photos that match. Falls back to local stock only if
        no search backend is configured or nothing is found, so the result is
        still guaranteed non-empty.

        Args:
            visuals: The article's available visual inputs (title/category/
                keywords drive the search phrases).
            limit: Maximum number of matching images to return.

        Returns:
            A non-empty list of :class:`SelectedVisual` (origin ``WEB``), or a
            stock fallback.

        Raises:
            VisualError: If web search is unavailable and no stock fallback
                exists.
        """
        found: list[SelectedVisual] = []
        if self._image_search is not None:
            raw_plan = await self._build_keyword_plan(visuals)
            plan = self._localized_search_plan(
                raw_plan, visuals, include_manual=False
            )
            found = await self._find_web_matches(visuals, plan, limit=limit)
            if not found:
                # Combine the AI plan with rule-based native-language queries
                # (DDGS returns far better Vietnam-relevant photos for native
                # Vietnamese queries than for English translations).
                manual_plan = self._localized_search_plan(raw_plan, visuals)
                if manual_plan.queries != plan.queries:
                    plan = manual_plan
                    found = await self._find_web_matches(visuals, plan, limit=limit)
            if not found:
                # Last attempt: native keyword queries straight from the article
                # (no English translation) which match local imagery best.
                native_plan = self._native_search_plan(visuals)
                if native_plan.queries and native_plan.queries != plan.queries:
                    found = await self._find_web_matches(
                        visuals, native_plan, limit=limit
                    )
            if not found:
                logger.info(
                    "Web image search found no relevant matches for article %d "
                    "(queries=%s); using stock fallback.",
                    visuals.article_id,
                    plan.queries,
                )

        selected = found
        if not selected:
            # Graceful degradation (never crash the action):
            # 1. Prefer the article's own images — they are inherently the most
            #    relevant to the story.
            # 2. Otherwise fall back to a local stock background.
            article_images = _article_image_urls(visuals.image_urls)
            if article_images:
                logger.info(
                    "Web image search returned nothing for article %d; "
                    "falling back to the article's own images.",
                    visuals.article_id,
                )
                selected = [
                    SelectedVisual(origin=AssetOrigin.ARTICLE, type="image", url=url)
                    for url in article_images
                ]
            else:
                stock = self._stock_fallback()
                if stock is None:
                    # Last resort: return an empty list rather than raising so
                    # the UI can show a friendly "no images found" message.
                    logger.warning(
                        "Web image search found nothing for article %d and no "
                        "article images or stock fallback exist.",
                        visuals.article_id,
                    )
                    return []
                selected = [stock]
        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    @staticmethod
    def _relevance_vocabulary(
        plan: Any, visuals: ArticleVisuals
    ) -> set[str]:
        """Build the article's *subject* vocabulary for relevance filtering.

        This is the strong signal a candidate image must overlap with: the
        AI-provided relevance terms plus the article's own keywords and
        category. The raw search *phrases* are deliberately excluded — they tend
        to contain generic words (e.g. "summer", "shower") that cause unrelated
        images to slip through. Common English stopwords are dropped so a match
        on words like "the" or "and" never qualifies an image.

        Args:
            plan: The :class:`SearchPlan` from the keyword builder.
            visuals: The article's visual inputs (keywords/category).

        Returns:
            A set of lowercased subject terms longer than two characters.
        """
        vocab: set[str] = set()
        for term in getattr(plan, "relevance_terms", []) or []:
            vocab.update(_tokenize(term))
        vocab.update(_tokenize(visuals.title))
        for keyword in visuals.keywords:
            vocab.update(_tokenize(keyword))
        vocab.update(_tokenize(visuals.category))
        vocab.update(_tokenize(" ".join(_entity_terms(visuals.content, limit=8))))
        vocab.update(_tokenize(" ".join(_salient_terms(visuals.content, limit=8))))
        return {w for w in vocab if _is_relevance_token(w)}

    async def generate_ai(self, visuals: ArticleVisuals) -> list[SelectedVisual]:
        """Generate an AI image for the article (Req 10.1, AI tier only).

        Forces the AI image tier regardless of whether the article has its own
        images. Falls back to local stock only if no AI provider is configured
        or generation fails, so the result is still guaranteed non-empty.

        Args:
            visuals: The article's available visual inputs (title/category/
                keywords drive the prompt).

        Returns:
            A non-empty list with the AI-generated visual, or a stock fallback.

        Raises:
            VisualError: If AI generation is unavailable and no stock fallback
                exists.
        """
        ai_visual = await self._try_ai_image(visuals)
        selected = [ai_visual] if ai_visual is not None else []
        if not selected:
            stock = self._stock_fallback()
            if stock is None:
                raise VisualError(
                    "AI image generation is unavailable and no stock fallback exists."
                )
            selected = [stock]
        if self._store is not None:
            await self._persist(visuals.article_id, selected)
        return selected

    async def persist_selection(
        self,
        article_id: int,
        visuals: list[SelectedVisual],
        *,
        replace: bool = True,
    ) -> None:
        """Persist an explicit visual selection for a draft render.

        This is used by Content Studio when the operator has already fetched or
        AI-matched images in the UI and then creates a draft. Persisting the
        exact selection here guarantees Video Studio's pipeline can resolve the
        same assets even if the previous fetch happened in another worker or an
        older selection existed for the article.

        Args:
            article_id: The owning article id.
            visuals: The selected visual assets to save.
            replace: Whether to replace older assets for the article.
        """
        if self._store is None or article_id <= 0 or not visuals:
            return
        await self._persist(article_id, visuals, replace=replace)

    async def clear_selection(self, article_id: int) -> int:
        """Delete every persisted visual asset for an article.

        Args:
            article_id: The article whose visual assets should be removed.

        Returns:
            Number of deleted rows reported by the store, or 0 when unavailable.
        """
        if self._store is None or article_id <= 0:
            return 0
        deleter = getattr(self._store, "delete_for_article", None)
        if deleter is None:
            return 0
        return int(await deleter(article_id) or 0)

    def _stock_fallback(self) -> SelectedVisual | None:
        """Return a guaranteed local stock background, if any exist."""
        if not self._stock_dir.is_dir():
            return None
        for pattern in ("*.jpg", "*.jpeg", "*.png"):
            for path in sorted(self._stock_dir.glob(pattern)):
                return SelectedVisual(
                    origin=AssetOrigin.STOCK, type="image", local_path=str(path)
                )
        return None

    async def _persist(
        self,
        article_id: int,
        visuals: list[SelectedVisual],
        *,
        replace: bool = False,
    ) -> None:
        """Persist selected visuals as article assets with origin tracking.

        Args:
            article_id: The owning article id.
            visuals: The visuals to persist.
            replace: When True, delete the article's existing assets first so the
                persisted set exactly matches this selection (used by the manual
                "fetch web" / "find with AI" actions so stale images don't
                accumulate and leak into the rendered video).
        """
        if self._store is None:  # pragma: no cover - guarded by caller
            return
        if replace and article_id > 0:
            # Replacing the *image* selection must not wipe scraped article
            # video clips: those are editorial footage crawled once and have no
            # other source to be re-fetched from. Preserve any existing video
            # assets across the delete so they still reach the render pipeline.
            preserved_videos = await self._existing_video_assets(article_id)
            deleter = getattr(self._store, "delete_for_article", None)
            if deleter is not None:
                try:
                    await deleter(article_id)
                except Exception as exc:  # best-effort; don't block re-selection
                    logger.warning(
                        "Could not clear existing assets for article %d: %s",
                        article_id,
                        exc,
                    )
            selected_video_keys = {
                key
                for visual in visuals
                if visual.type == "video"
                and (key := (visual.url or visual.local_path))
            }
            for video in preserved_videos:
                key = video.get("url") or video.get("local_path")
                if key and key in selected_video_keys:
                    continue
                await self._store.create(article_id=article_id, **video)
        for visual in visuals:
            await self._store.create(
                article_id=article_id,
                type=visual.type,
                origin=visual.origin,
                url=visual.url,
                local_path=visual.local_path,
            )

    async def _existing_video_assets(self, article_id: int) -> list[dict[str, Any]]:
        """Return persisted ``type="video"`` assets as re-createable field dicts."""
        lister = getattr(self._store, "list_for_article", None)
        if lister is None:
            return []
        try:
            rows = await lister(article_id)
        except Exception as exc:  # best-effort; never block re-selection
            logger.warning(
                "Could not list existing assets for article %d: %s", article_id, exc
            )
            return []
        videos: list[dict[str, Any]] = []
        for row in rows or []:
            media_type = getattr(row, "type", "image")
            media_type = str(getattr(media_type, "value", media_type) or "").lower()
            if media_type != "video":
                continue
            videos.append(
                {
                    "type": "video",
                    "origin": getattr(row, "origin", AssetOrigin.ARTICLE),
                    "url": getattr(row, "url", None),
                    "local_path": getattr(row, "local_path", None),
                }
            )
        return videos

    async def cleanup_old_assets(
        self,
        assets: list[Any],
        *,
        delete: Callable[[int], Awaitable[bool]],
        now: datetime | None = None,
    ) -> int:
        """Remove assets older than 30 days whose video is published (Req 10.5).

        Args:
            assets: Candidate asset rows, each exposing ``id``, ``created_at``,
                and a truthy ``video_published`` marker.
            delete: Async callback deleting an asset by id, returning success.
            now: Optional current time (injected in tests).

        Returns:
            The number of assets deleted.
        """
        current = now or datetime.now(UTC)
        cutoff = current - timedelta(days=CLEANUP_AGE_DAYS)
        removed = 0
        for asset in assets:
            created = getattr(asset, "created_at", None)
            published = bool(getattr(asset, "video_published", False))
            if created is not None and created < cutoff and published and await delete(
                int(asset.id)
            ):
                removed += 1
        logger.info("Cleaned up %d expired assets", removed)
        return removed
