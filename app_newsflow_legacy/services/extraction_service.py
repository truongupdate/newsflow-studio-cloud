"""Article extraction engine (Requirement 5).

File: app/services/extraction_service.py
Purpose: Turn a raw article URL into clean, structured content. The pipeline
    fetches HTML (30s timeout), cleans boilerplate, extracts fields (title,
    author, date, content, images), detects language, and scores quality. When
    quality falls below the configurable threshold a fallback strategy is tried,
    up to three attempts. Extracted images are persisted as article assets. No
    article shorter than 300 content characters or 10 title characters is ever
    reported as successfully extracted (Property 3, Requirement 5.8).
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urljoin

import httpx
import trafilatura
from bs4 import BeautifulSoup
from newspaper import Article as NewspaperArticle
from newspaper import Config as NewspaperConfig

from app_newsflow_legacy.core.constants import (
    DEFAULT_QUALITY_THRESHOLD,
    MAX_EXTRACTION_RETRIES,
    MIN_CONTENT_LENGTH,
    MIN_TITLE_LENGTH,
    AssetOrigin,
)
from app_newsflow_legacy.core.exceptions import ExtractionError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.image_filter import (
    JUNK_IMAGE_TOKENS as _JUNK_IMAGE_TOKENS,
)
from app_newsflow_legacy.services.image_filter import (
    is_content_image as _shared_is_content_image,
)
from app_newsflow_legacy.services.image_filter import (
    is_editorial_gif as _shared_is_editorial_gif,
)

logger = get_logger(__name__)

__all__ = [
    "ArticleExtractResult",
    "AssetStore",
    "ExtractionService",
    "Extractor",
    "ImageMetadata",
    "NewspaperExtractor",
    "TrafilaturaExtractor",
    "clean_html",
    "compute_quality_score",
    "create_html_fetcher",
    "create_playwright_fetcher",
    "detect_language",
    "extract_content_blocks",
    "extract_image_metadata",
    "extract_images",
    "extract_videos",
    "is_content_image",
]

# HTTP timeout for fetching article HTML (Requirement 5.1).
FETCH_TIMEOUT_SECONDS = 30.0

# A realistic User-Agent avoids outlets rejecting default client identifiers.
_HTML_USER_AGENT = "NewsFlowAI/1.0 (+https://newsflow.ai)"

# Async function fetching raw HTML for a URL; injectable for tests.
HtmlFetcher = Callable[[str], Awaitable[str]]

# Attributes that carry an image URL. Vietnamese outlets (VnExpress, Tuổi Trẻ,
# Dân Trí, Thanh Niên, Vietnamnet) lazy-load most photos, leaving ``src`` as a
# tiny placeholder and the real URL in one of these attributes (Requirement 5.3).
# Order matters: high-res lazy-load attributes are checked FIRST so the variant
# dedup keeps the full-size image and discards the placeholder.
_IMG_URL_ATTRS: tuple[str, ...] = (
    "data-srcset",
    "srcset",
    "data-src",
    "data-original",
    "data-lazy-src",
    "src",
)

# Substrings flagging non-content site chrome and the non-photo extensions are
# defined once in :mod:`app.services.image_filter` and reused here so the
# extraction engine and the read/projection layer share a single rule.

# HTML structural tags whose content is never part of the article body and is
# stripped wholesale during cleaning (Requirement 5.2).
_BOILERPLATE_TAGS: tuple[str, ...] = (
    "script",
    "style",
    "nav",
    "footer",
    "aside",
    "noscript",
    "iframe",
    "form",
    "header",
)

# Class/id tokens that flag advertising, navigation, or social chrome to remove.
_NOISE_TOKEN_RE = re.compile(
    r"(?:^|[\s_-])(?:ad|ads|advert|advertisement|sponsor|promo|banner|"
    r"social|share|comment|comments|related|sidebar|menu|nav|footer|cookie)"
    r"(?:$|[\s_-])",
    re.IGNORECASE,
)


@dataclass
class ArticleExtractResult:
    """Structured output of a successful extraction.

    Attributes:
        title: Cleaned headline.
        author: Author name, if detected.
        publish_date: Publication timestamp, if detected.
        content: Cleaned main body text.
        content_blocks: Ordered list of content blocks preserving image positions
            within the article body. Each block is a dict with ``"type"`` (either
            ``"text"`` or ``"image"``) and ``"value"`` (the paragraph text or
            image URL). When empty, the UI falls back to rendering all images
            above the body text (legacy behavior).
        lead_image: URL of the primary image, if any.
    images: All discovered image URLs.
        videos: All discovered direct or embeddable video URLs.
        language: Detected ISO language code.
        quality_score: Computed quality score in ``[0, 1]``.
        strategy: Name of the extractor that produced this result.
        raw_html: The original fetched HTML the result was extracted from, kept
            so downstream metadata extraction (category/tags/keywords) can read
            the page's ``<meta>`` tags. Empty until set by the service.
    """

    title: str
    content: str
    author: str | None = None
    publish_date: datetime | None = None
    content_blocks: list[dict[str, str]] = field(default_factory=list)
    lead_image: str | None = None
    images: list[str] = field(default_factory=list)
    videos: list[str] = field(default_factory=list)
    language: str = "en"
    quality_score: float = 0.0
    strategy: str = "primary"
    raw_html: str = ""


class Extractor(Protocol):
    """A single extraction strategy (primary = trafilatura, fallback = newspaper)."""

    name: str

    def extract(self, html: str, url: str) -> ArticleExtractResult:
        """Extract a structured result from raw HTML.

        Raises:
            ExtractionError: If the strategy cannot produce a result.
        """
        ...


class AssetStore(Protocol):
    """Persistence port for article assets (satisfied by ``ArticleAssetRepository``)."""

    async def create(self, **fields: Any) -> Any:
        """Persist an article asset row and return it."""
        ...


def detect_language(text: str, *, default: str = "en") -> str:
    """Detect the ISO language code of a block of text.

    Uses ``langdetect`` when available, falling back to a default on failure or
    when the library is missing so extraction never crashes on language alone.

    Args:
        text: The text to analyze.
        default: Language code returned when detection is unavailable/fails.

    Returns:
        A short ISO language code (e.g. ``"en"``, ``"vi"``).
    """
    sample = text.strip()
    if not sample:
        return default
    try:
        from langdetect import detect

        return str(detect(sample))
    except Exception:  # pragma: no cover - detection is best-effort
        return default


def compute_quality_score(
    *,
    content: str,
    image_count: int,
    has_author: bool,
    has_date: bool,
) -> float:
    """Compute a 0..1 extraction quality score (Requirement 5.5).

    The score weights content length most heavily, then image presence, then
    author and date metadata. It is intentionally simple and deterministic so
    the quality gate is testable.

    Args:
        content: The extracted body text.
        image_count: Number of images found.
        has_author: Whether an author was detected.
        has_date: Whether a publish date was detected.

    Returns:
        A quality score in ``[0.0, 1.0]``.
    """
    # Content length contributes up to 0.5 (full at >= 1500 chars).
    length_score = min(len(content) / 1500.0, 1.0) * 0.5
    image_score = min(image_count / 3.0, 1.0) * 0.2
    author_score = 0.15 if has_author else 0.0
    date_score = 0.15 if has_date else 0.0
    return round(length_score + image_score + author_score + date_score, 4)


def _srcset_urls(value: str) -> list[str]:
    """Parse a ``srcset`` attribute into its candidate URLs, order preserved.

    A ``srcset`` is a comma-separated list of ``URL [descriptor]`` pairs (e.g.
    ``"small.jpg 480w, large.jpg 1200w"``). The descriptor is dropped and each
    URL returned.

    Args:
        value: The raw ``srcset`` attribute value.

    Returns:
        The candidate image URLs in document order.
    """
    urls: list[str] = []
    for candidate in value.split(","):
        token = candidate.strip().split(" ", 1)[0].strip()
        if token:
            urls.append(token)
    return urls


def _normalize_image_url(url: str, base_url: str | None) -> str | None:
    """Clean and (optionally) absolutize a single image URL.

    Args:
        url: The raw URL read from an ``<img>`` attribute.
        base_url: The page URL used to resolve protocol-relative or root/relative
            references. When None, relative URLs are returned unchanged.

    Returns:
        The normalized URL, or None when it is empty or a ``data:`` URI.
    """
    candidate = url.strip()
    if not candidate or candidate.startswith("data:"):
        return None
    if base_url:
        if candidate.startswith("//"):
            scheme = base_url.split(":", 1)[0] or "https"
            return f"{scheme}:{candidate}"
        if candidate.startswith("/") or not candidate.startswith(("http://", "https://")):
            return urljoin(base_url, candidate)
    return candidate


def is_content_image(url: str) -> bool:
    """Return whether a URL looks like a real article photo, not site chrome.

    Thin re-export of :func:`app.services.image_filter.is_content_image` so the
    extraction module keeps a stable public name while the rule lives in one
    shared, dependency-free place (also used by the read/projection layer).

    Args:
        url: An image URL (absolute or relative).

    Returns:
        True when the URL appears to be an article photo.
    """
    return _shared_is_content_image(url)


def _is_content_image(url: str) -> bool:
    """Backwards-compatible alias for :func:`is_content_image`."""
    return _shared_is_content_image(url)


def _resize_variant_key(url: str) -> str:
    """Return a key collapsing resized variants of the same image.

    VN CDNs serve the same photo at multiple sizes that differ only by a
    ``/thumb_w/<n>/`` or ``/zoom/<w>_<h>/`` path segment (e.g.
    ``.../thumb_w/640/2026/6/1/photo.jpg`` and ``.../2026/6/1/photo.jpg``). This
    strips those segments so the de-dup keeps just one copy per photo.

    Args:
        url: A normalized image URL.

    Returns:
        A canonical key for the underlying image.
    """
    key = url.split("?", 1)[0]
    # Dan Tri's image CDN prefixes resized variants with a per-transform token
    # such as ``/abcDEF=/thumb_w/1020/...``. The token changes between sizes,
    # so strip it before comparing the underlying photo path.
    key = re.sub(
        r"^(https?://cdnphoto\.dantri\.com\.vn)/[^/]+=/?",
        r"\1/",
        key,
        flags=re.IGNORECASE,
    )
    key = re.sub(r"/thumb_w/\d+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/thumb/\d+x\d+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/zoom/[^/]+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/crop/[^/]+/", "/", key, flags=re.IGNORECASE)
    key = re.sub(r"/w\d+/", "/", key, flags=re.IGNORECASE)
    return key


# Lazy-load attributes that carry the real image URL while ``src`` holds a tiny
# ``data:`` placeholder. Outlets such as Znews/Soha/Tuoi Tre defer loading this
# way, so trafilatura (which only reads ``src``) would otherwise emit empty
# ``<graphic>`` elements and drop every inline article photo.
_LAZY_IMG_ATTRS: tuple[str, ...] = (
    "data-src",
    "data-original",
    "data-lazy-src",
)


def _promote_lazy_images(html: str) -> str:
    """Rewrite lazy-loaded ``<img>`` tags so ``src`` holds the real photo URL.

    Many Vietnamese outlets (e.g. Znews) ship article photos as
    ``<img src="data:image/gif;..." data-src="https://.../photo.jpg">`` and swap
    in the real URL client-side. trafilatura and newspaper3k only read ``src``,
    so without this rewrite the main extractor sees a ``data:`` placeholder and
    produces ``<graphic>`` nodes with no ``src`` -- meaning inline images vanish
    from the extracted content blocks. This copies the first usable lazy-load URL
    (``data-src``/``data-original``/``data-lazy-src`` or the first ``srcset``
    candidate) into ``src`` so the downstream extractors capture real images.

    Args:
        html: Raw HTML markup.

    Returns:
        HTML markup with lazy-loaded image URLs promoted into ``src``. Returns
        the input unchanged when it is empty or already eager-loaded.
    """
    if not html.strip():
        return html
    soup = BeautifulSoup(html, "lxml")
    changed = False
    # Some outlets (e.g. Znews) wrap each article photo in a
    # ``<table class="picture">`` figure with the image in one row and the
    # caption in another. trafilatura drops ``<img>`` ``src`` attributes inside
    # ``<table>`` elements, so the photo is lost from the extracted blocks.
    # Rewrite such figure tables into a semantic ``<figure>`` (image first, then
    # caption) which trafilatura preserves as a ``<graphic>`` node.
    for table in soup.find_all("table"):
        images = table.find_all("img")
        if not images:
            continue
        figure = soup.new_tag("figure")
        for image in images:
            figure.append(image.extract())
        for caption in table.find_all(("p", "figcaption")):
            figure.append(caption.extract())
        table.replace_with(figure)
        changed = True
    for tag in soup.find_all("img"):
        src = tag.get("src")
        if isinstance(src, str) and src.strip() and not src.strip().startswith("data:"):
            continue
        replacement: str | None = None
        for attr in _LAZY_IMG_ATTRS:
            value = tag.get(attr)
            if isinstance(value, str) and value.strip() and not value.strip().startswith("data:"):
                replacement = value.strip()
                break
        if replacement is None:
            for attr in ("data-srcset", "srcset"):
                value = tag.get(attr)
                if isinstance(value, str) and value.strip():
                    candidates = _srcset_urls(value)
                    if candidates:
                        replacement = candidates[0]
                        break
        if replacement:
            tag["src"] = replacement
            changed = True
    return str(soup) if changed else html


_ARTICLE_BODY_SELECTORS: tuple[tuple[str, dict[str, str]], ...] = (
    ("", {"itemprop": "articleBody"}),
    ("", {"data-role": "content"}),
    ("div", {"class": "detail-content"}),
    ("div", {"class": "afcbc-body"}),
    ("div", {"class": "article-content"}),
    ("div", {"class": "article__body"}),
    ("div", {"class": "article-body"}),
    ("div", {"class": "entry-content"}),
    ("div", {"class": "the-article-body"}),
    ("div", {"class": "fck_detail"}),
    ("div", {"class": "knc-content"}),
    ("div", {"class": "detail__content"}),
    ("div", {"class": "content-detail"}),
    ("div", {"class": "singular-content"}),
    ("div", {"id": "main-detail-body"}),
    ("article", {}),
)


def _article_body_node(soup: BeautifulSoup) -> Any:
    """Return the article body container element, or None when not found.

    VN outlets (Soha, Thanh Nien, Nguoi Dua Tin, Tien Phong, ...) wrap the
    article body in a container marked by ``itemprop="articleBody"`` or a
    known content class. Locating it lets image/video extraction ignore
    unrelated page chrome such as related-article thumbnails and promo
    banners.
    """
    for name, attrs in _ARTICLE_BODY_SELECTORS:
        node = soup.find(name or True, attrs=attrs) if attrs else soup.find(name or True)
        if node is not None:
            return node
    return None


_EDITORIAL_GIF_FIGURE_RE = re.compile(r"gif", re.IGNORECASE)


def _is_editorial_gif(url: str) -> bool:
    """Return whether a ``.gif`` URL is an editorial clip rather than chrome.

    VN outlets (Soha/Kenh14/VCCorp) embed short CCTV/clip footage in the article
    body as an animated ``.gif`` inside a ``<figure class="GifPhoto">``. These are
    genuine article media, but the shared image filter rejects every ``.gif`` as
    decoration (spacers, tracking pixels, ``1x1.gif``). Delegates to the shared,
    dependency-free :func:`app_newsflow_legacy.services.image_filter.is_editorial_gif`
    so the extraction engine and the read/projection layer apply the identical rule.
    """
    return _shared_is_editorial_gif(url)


_STRUCTURAL_NOISE_TAGS: frozenset[str] = frozenset(
    {"nav", "aside", "footer", "header"}
)


def _looks_like_media_ref(value: str) -> bool:
    """Return whether an attribute value looks like an image URL/path.

    Filters out boolean/flag values (``"1"``, ``"true"``, ``"0"``) that some
    outlets store in media attributes such as ``data-thumb``; resolving those
    against the page URL would otherwise yield junk links (e.g. ``<base>/1``).
    """
    candidate = str(value or "").strip()
    if not candidate or candidate.lower() in {"0", "1", "true", "false", "none", "null"}:
        return False
    return ("/" in candidate) or ("." in candidate)


def _is_within_noise_container(tag: Any) -> bool:
    """Return whether ``tag`` sits inside an ads/related/social noise container.

    The article-body container can still wrap related-article carousels, promo
    boxes, and social widgets. Skipping images whose ancestor is flagged as noise
    keeps those out of the extracted media set even when body-scoping alone is not
    enough.

    Page-root elements (``html``/``body``) are never treated as noise: their
    class tokens (e.g. Dan Tri's ``<body class="emagazine ads-disable">``) can
    coincidentally contain noise substrings, which must not suppress every image
    on the page.
    """
    parent = getattr(tag, "parent", None)
    while parent is not None and getattr(parent, "name", None) not in (
        None,
        "[document]",
        "body",
        "html",
    ):
        # Structural chrome (site nav/sidebar/footer/header) never holds article
        # media. Excluding it matters most on the whole-page fallback, when no
        # article-body container was found and the scan would otherwise pull in
        # related-article carousels and menu thumbnails.
        if getattr(parent, "name", None) in _STRUCTURAL_NOISE_TAGS:
            return True
        if _is_noisy(parent):
            return True
        parent = getattr(parent, "parent", None)
    return False


def extract_images(html: str, base_url: str | None = None) -> list[str]:
    """Extract real article photo URLs from HTML, including lazy-loaded ones.

    Scans every ``<img>`` tag for a URL in any of :data:`_IMG_URL_ATTRS`
    (``src`` plus the common lazy-load attributes ``data-src``,
    ``data-original``, ``data-lazy-src``, and ``srcset``/``data-srcset``), so
    galleries and photo stories that defer loading are captured rather than just
    the single eager lead image. ``data:`` placeholder URIs are ignored and,
    when ``base_url`` is given, relative/protocol-relative URLs are absolutized.

    Non-content site chrome (social/share icons, logos, avatars, badges,
    tracking pixels, ``.svg``/``.gif`` assets) is filtered out, and resized
    variants of the same photo (CDN ``thumb_w``/``zoom`` paths) collapse to a
    single entry.

    Args:
        html: Raw or cleaned HTML text.
        base_url: Optional page URL used to resolve relative image URLs.

    Returns:
        A de-duplicated, order-preserving list of article photo URLs.
    """
    if not html.strip():
        return []
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    seen_variants: set[str] = set()
    result: list[str] = []

    def _add(raw: object, *, allow_gif: bool = False) -> None:
        if not isinstance(raw, str):
            return
        normalized = _normalize_image_url(raw, base_url)
        if normalized is None or normalized in seen:
            return
        if not _is_content_image(normalized):
            if not (allow_gif and _is_editorial_gif(normalized)):
                return
        variant = _resize_variant_key(normalized)
        if variant in seen_variants:
            return
        seen.add(normalized)
        seen_variants.add(variant)
        result.append(normalized)

    # Scope the scan to the article body container when present. Scanning the
    # whole page pulls in related-article thumbnails, promo banners, and
    # captcha/tracking pixels that VN outlets render outside the body. The body
    # container holds only the genuine article photos.
    scope = _article_body_node(soup) or soup

    for tag in scope.find_all("img"):
        if _is_within_noise_container(tag):
            continue
        # Editorial animated GIF clips (Soha/Kenh14 "GifPhoto" figures) are real
        # article media; allow them through the .gif filter for these <img> tags.
        figure = tag.find_parent("figure")
        figure_classes = " ".join(figure.get("class") or []) if figure is not None else ""
        allow_gif = bool(_EDITORIAL_GIF_FIGURE_RE.search(figure_classes))
        for attr in _IMG_URL_ATTRS:
            value = tag.get(attr)
            if not isinstance(value, str) or not value.strip():
                continue
            if attr in ("srcset", "data-srcset"):
                for candidate in _srcset_urls(value):
                    _add(candidate, allow_gif=allow_gif)
            else:
                _add(value, allow_gif=allow_gif)

    # Also scan <source> tags inside <picture> elements. VnExpress (and other VN
    # outlets) wrap article photos in <picture><source data-srcset="..."><img ...>
    # </picture> where the <source> holds the full-resolution URL and the <img>
    # src is a tiny placeholder. Without this, only the placeholder is captured.
    for tag in scope.find_all("source"):
        for attr in ("data-srcset", "srcset"):
            value = tag.get(attr)
            if not isinstance(value, str) or not value.strip():
                continue
            for candidate in _srcset_urls(value):
                _add(candidate)

    # Video-only articles (e.g. Soha clips) carry no body <img>; their
    # representative photo is the player poster in ``data-thumb``. Include it so
    # such articles still surface a thumbnail. Some outlets (VnExpress) also use
    # ``data-thumb`` as a boolean flag (``data-thumb="1"``); only treat values
    # that actually look like an image reference (have a path or extension) as a
    # URL so the flag is not resolved into a junk ``<base>/1`` link.
    for tag in scope.find_all(attrs={"data-thumb": True}):
        thumb = tag.get("data-thumb")
        if isinstance(thumb, str) and _looks_like_media_ref(thumb):
            _add(thumb)

    return result


_VIDEO_URL_ATTRS: tuple[str, ...] = (
    "src",
    "data-src",
    "data-video",
    "data-video-src",
    "data-hls",
    "data-trailer",
)
_DIRECT_VIDEO_EXTENSIONS: frozenset[str] = frozenset({"m3u8", "mp4", "webm", "mov"})
_SOURCE_URL_RE = re.compile(r"httpsẽ[^\s\"'<>]+", re.IGNORECASE)


def _normalize_video_url(url: str, base_url: str | None) -> str | None:
    candidate = html_lib.unescape(str(url or "")).replace("\\/", "/")
    candidate = candidate.replace("\\u002F", "/").replace("\\u002f", "/")
    candidate = candidate.strip(" '\"\t\r\n")
    if not candidate or candidate.startswith(("data:", "blob:", "javascript:")):
        return None
    if candidate.startswith("//"):
        scheme = base_url.split(":", 1)[0] if base_url and ":" in base_url else "https"
        return f"{scheme}:{candidate}"
    if candidate.startswith(("http://", "https://")):
        return candidate
    if re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}/", candidate):
        return f"https://{candidate}"
    if base_url:
        return urljoin(base_url, candidate)
    return candidate


# Animated GIFs that outlets transcode to a muted, autoplaying clip for
# decoration are served as ``*.gif.mp4`` / ``*.gif.webm`` (often with names like
# ``ezgif``/``video-to-gif-converter`` under a ``thumb-gif`` element). These are
# not editorial videos, so they must not be captured as article videos (and the
# image filter already rejects ``.gif``), keeping the media set exact.
_DECORATIVE_GIF_CLIP_RE = re.compile(r"\.gif\.(?:mp4|webm|mov|m3u8)$")

def _is_decorative_gif_clip(url: str) -> bool:
    path = url.split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
    return _DECORATIVE_GIF_CLIP_RE.search(path) is not None

def _direct_video_extension(url: str) -> str | None:
    if _is_decorative_gif_clip(url):
        return None
    path = url.split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
    _, sep, ext = path.rpartition(".")
    if not sep:
        return None
    return ext if ext in _DIRECT_VIDEO_EXTENSIONS else None


def _is_direct_video_url(url: str) -> bool:
    return _direct_video_extension(url) is not None


def _is_video_embed_url(url: str) -> bool:
    if _is_decorative_gif_clip(url):
        return False
    lowered = url.lower()
    return _is_direct_video_url(url) or any(
        token in lowered
        for token in (
            "youtube.com/embed",
            "youtu.be/",
            "vimeo.com/",
            "/embed/",
            "player",
            "video",
        )
    )


def _json_values(value: Any, keys: set[str]) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        raw_type = value.get("@type") or value.get("type")
        if isinstance(raw_type, list):
            type_tokens = {str(item).lower() for item in raw_type}
        else:
            type_tokens = {str(raw_type).lower()} if raw_type else set()
        is_video_object = "videoobject" in type_tokens or "video" in type_tokens
        for key, child in value.items():
            if is_video_object and key in keys:
                if isinstance(child, str):
                    found.append(child)
                elif isinstance(child, list):
                    found.extend(str(item) for item in child if isinstance(item, str))
            found.extend(_json_values(child, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_json_values(item, keys))
    return found


def _current_video_id(soup: BeautifulSoup) -> str | None:
    tag = soup.find(id="hdVideoId") or soup.find(attrs={"name": "hdVideoId"})
    value = tag.get("value") if tag is not None else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def extract_videos(html: str, base_url: str | None = None) -> list[str]:
    """Extract direct video or video-embed URLs from article HTML."""
    if not html.strip():
        return []
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    videos: list[str] = []
    current_video_id = _current_video_id(soup)

    def _add(raw: object, *, embed: bool = False) -> None:
        if not isinstance(raw, str):
            return
        normalized = _normalize_video_url(raw, base_url)
        if not normalized or normalized in seen:
            return
        if embed:
            if not _is_video_embed_url(normalized):
                return
        elif not _is_direct_video_url(normalized):
            return
        seen.add(normalized)
        videos.append(normalized)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text(" ", strip=True)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for candidate in _json_values(payload, {"contentUrl", "embedUrl"}):
            _add(candidate, embed=True)

    for tag in soup.find_all(("video", "source")):
        for attr in _VIDEO_URL_ATTRS:
            _add(tag.get(attr))

    for tag in soup.find_all(True):
        for attr in ("data-video", "data-video-src", "data-hls", "data-trailer"):
            if attr == "data-trailer" and current_video_id:
                is_current = str(tag.get("data-vid") or "").strip() == current_video_id
                if not is_current:
                    continue
                _add(tag.get(attr))
                continue
            _add(tag.get(attr))
        # Soha/VCCorp embed the clip as <div type="VideoStream"
        # data-vid="sohacdn.com/.../clip.mp4">. The data-vid here holds the
        # direct media URL (no scheme), unlike Kenh14 where it is a numeric id;
        # the numeric form is dropped by the direct-video check below.
        _add(tag.get("data-vid"))

    for tag in soup.find_all("iframe"):
        _add(tag.get("src"), embed=True)

    for match in _SOURCE_URL_RE.finditer(html):
        _add(match.group(0))

    # Soha/Kenh14/VCCorp embed short CCTV/clip footage in the article body as an
    # animated ``.gif`` inside a ``<figure class="GifPhoto">`` (caption usually
    # "định: Cơt tự clip"). There is no ``<video>``/mp4 element on the page, so the
    # clip the reader perceives as the article's video would otherwise be lost.
    # Capture the GifPhoto clip URL as a video so it is surfaced as article video
    # media; the still-image path also keeps it (see :func:`extract_images`).
    gif_scope = _article_body_node(soup) or soup
    for figure in gif_scope.find_all("figure"):
        figure_classes = " ".join(figure.get("class") or [])
        if not _EDITORIAL_GIF_FIGURE_RE.search(figure_classes):
            continue
        if _is_within_noise_container(figure):
            continue
        for tag in figure.find_all("img"):
            for attr in ("src", "data-original", "data-src"):
                raw = tag.get(attr)
                normalized = _normalize_video_url(raw, base_url) if isinstance(raw, str) else None
                if not normalized or normalized in seen:
                    continue
                if not _shared_is_editorial_gif(normalized):
                    continue
                seen.add(normalized)
                videos.append(normalized)

    return videos


def extract_content_blocks(
    html: str, url: str | None = None
) -> list[dict[str, str]]:
    """Extract ordered content blocks (text paragraphs + images) from HTML.

    Uses trafilatura's XML output (which interleaves ``<graphic>`` elements with
    ``<p>`` paragraphs in document order) to produce a structured list of blocks
    that preserves the original image positions within the article body.

    Each block is a dict:
      - ``{"type": "text", "value": "<paragraph text>"}``
      - ``{"type": "image", "url": "<full-res image URL>"}``

    When trafilatura cannot produce XML output, returns an empty list (the UI
    falls back to legacy rendering: all images above the body).

    Args:
        html: Raw HTML markup.
        url: The source URL, used by trafilatura for metadata heuristics and to
            resolve relative image URLs.

    Returns:
        An ordered list of content blocks preserving image positions.
    """
    try:
        xml_output = trafilatura.extract(
            _promote_lazy_images(html),
            url=url or None,
            output_format="xml",
            include_images=True,
            favor_recall=True,
        )
    except Exception:
        logger.debug("trafilatura extraction failed for url=%s", url, exc_info=True)
        return []

    if not xml_output:
        return []

    blocks: list[dict[str, str]] = []
    seen_text: set[str] = set()

    try:
        from xml.etree import ElementTree as ET

        root = ET.fromstring(xml_output)
    except Exception:
        logger.debug("Failed to parse extracted XML output.", exc_info=True)
        return []

    # Walk <main> (or the root if no <main>) in document order. Some outlets
    # (e.g. Znews) wrap the lead image in a <table><cell> figure, so a flat scan
    # of direct children would miss those images. Recurse into structural
    # wrappers (table/row/cell/figure) to capture nested <graphic> nodes while
    # still emitting blocks in their original reading order.
    main = root.find("main")
    container = main if main is not None else root

    _STRUCTURAL_TAGS = ("table", "row", "cell", "figure")

    def _walk(node: Any) -> None:
        for element in node:
            tag = element.tag
            if tag == "graphic":
                img_url = (element.get("src") or "").strip()
                if img_url:
                    normalized = _normalize_image_url(img_url, url)
                    if normalized and _is_content_image(normalized):
                        blocks.append({"type": "image", "url": normalized})
            elif tag in ("p", "head", "hi", "item", "quote"):
                full_text = "".join(element.itertext()).strip()
                if full_text and full_text not in seen_text:
                    seen_text.add(full_text)
                    blocks.append({"type": "text", "value": full_text})
            elif tag == "list":
                for item in element:
                    item_text = "".join(item.itertext()).strip()
                    if item_text and item_text not in seen_text:
                        seen_text.add(item_text)
                        blocks.append({"type": "text", "value": item_text})
            elif tag in _STRUCTURAL_TAGS:
                _walk(element)

    _walk(container)

    return blocks


@dataclass
class ImageMetadata:
    """Best-effort metadata for an image discovered in article HTML.

    Pixel dimensions are read from the ``<img>`` tag attributes when the markup
    provides them; byte size requires downloading the image and is therefore
    populated later by the Visual stage rather than during extraction.

    Attributes:
        width: Pixel width parsed from the ``<img>`` tag, if present.
        height: Pixel height parsed from the ``<img>`` tag, if present.
        image_format: Lower-cased image format inferred from the URL extension
            (e.g. ``"jpg"``, ``"png"``), if recognizable.
    """

    width: int | None = None
    height: int | None = None
    image_format: str | None = None


_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "avif"}
)


def _infer_image_format(url: str) -> str | None:
    """Infer an image format token from a URL's file extension.

    Args:
        url: The image URL.

    Returns:
        A lower-cased format token (``"jpeg"`` normalized to ``"jpg"``) or None
        when the extension is missing or unrecognized.
    """
    path = url.split("?", 1)[0].split("#", 1)[0]
    _, _, ext = path.rpartition(".")
    token = ext.strip().lower()
    if token not in _IMAGE_EXTENSIONS:
        return None
    return "jpg" if token == "jpeg" else token


def _coerce_dimension(value: Any) -> int | None:
    """Coerce an HTML width/height attribute to a positive int, if possible.

    Args:
        value: The raw attribute value (e.g. ``"640"``).

    Returns:
        The parsed positive integer, or None when absent/non-numeric (e.g.
        percentage widths like ``"100%"``).
    """
    if not isinstance(value, str):
        return None
    token = value.strip().removesuffix("px").strip()
    if not token.isdigit():
        return None
    parsed = int(token)
    return parsed if parsed > 0 else None


def extract_image_metadata(html: str) -> dict[str, ImageMetadata]:
    """Map image URLs to best-effort metadata parsed from the HTML (Req 5.7).

    Reads pixel dimensions from ``<img>`` ``width``/``height`` attributes when
    present and infers the image format from the URL extension. No network or
    filesystem access is performed, so the result is limited to what the markup
    itself declares.

    Args:
        html: Raw or cleaned HTML markup.

    Returns:
        A mapping of image URL to :class:`ImageMetadata`. URLs without a
        recognizable ``src`` (or using ``data:`` URIs) are omitted.
    """
    if not html.strip():
        return {}
    soup = BeautifulSoup(html, "lxml")
    metadata: dict[str, ImageMetadata] = {}
    for tag in soup.find_all("img"):
        src = tag.get("src")
        if not isinstance(src, str):
            continue
        url = src.strip()
        if not url or url.startswith("data:") or url in metadata:
            continue
        metadata[url] = ImageMetadata(
            width=_coerce_dimension(tag.get("width")),
            height=_coerce_dimension(tag.get("height")),
            image_format=_infer_image_format(url),
        )
    return metadata


def _is_noisy(element: Any) -> bool:
    """Return whether a tag's ``class``/``id`` marks it as ads/nav/social noise.

    Args:
        element: A BeautifulSoup tag.

    Returns:
        True if any class or id token matches the noise pattern. Returns False
        for elements that have already been detached (``attrs is None``), which
        happens when a noisy ancestor was decomposed earlier in the same pass.
    """
    attrs = getattr(element, "attrs", None)
    if not attrs:
        return False
    tokens: list[str] = []
    class_attr = attrs.get("class")
    if class_attr:
        tokens.extend(class_attr if isinstance(class_attr, list) else [class_attr])
    id_attr = attrs.get("id")
    if isinstance(id_attr, str):
        tokens.append(id_attr)
    return any(_NOISE_TOKEN_RE.search(token) for token in tokens)


def clean_html(html: str) -> str:
    """Remove ads, scripts, navigation, and footer content from HTML (Req 5.2).

    Structural boilerplate tags (``script``, ``style``, ``nav``, ``footer``,
    ``aside``, ...) are dropped entirely, then any remaining element whose
    ``class`` or ``id`` flags it as advertising, navigation, or social chrome is
    removed. The cleaned markup is returned so a downstream extractor sees only
    the meaningful content.

    Args:
        html: Raw HTML text.

    Returns:
        Cleaned HTML markup with boilerplate stripped. Returns an empty string
        when ``html`` is empty.
    """
    if not html.strip():
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(_BOILERPLATE_TAGS):
        tag.decompose()
    # Decomposing a noisy parent detaches its descendants, leaving them in the
    # pre-collected list with ``attrs is None``. Guard against that (``_is_noisy``
    # returns False for detached nodes) and skip any node already removed from the
    # tree so a single pass never crashes on a stale reference.
    for element in soup.find_all(True):
        if getattr(element, "decomposed", False):
            continue
        if _is_noisy(element):
            element.decompose()
    return str(soup)


def create_html_fetcher(
    client: httpx.AsyncClient | None = None,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> HtmlFetcher:
    """Build an :data:`HtmlFetcher` that retrieves article HTML over HTTP.

    This is the production fetcher used by :class:`ExtractionService`. Network
    access is isolated behind the injectable :data:`HtmlFetcher` port so unit
    tests can supply an in-memory fetcher instead of hitting the network.

    Args:
        client: An optional shared :class:`httpx.AsyncClient`. When omitted a
            short-lived client is created per request and closed afterwards.
        timeout: Per-request timeout in seconds (default 30s, Requirement 5.1).

    Returns:
        An async callable returning the decoded HTML text for a URL.

    Raises:
        ExtractionError: If the request fails or returns a non-2xx status.
    """
    headers = {"User-Agent": _HTML_USER_AGENT}

    async def fetch(url: str) -> str:
        own_client = client is None
        active = client or httpx.AsyncClient(
            timeout=timeout, headers=headers, follow_redirects=True
        )
        try:
            response = await active.get(url, headers=headers)
            response.raise_for_status()
            return response.text
        except httpx.HTTPError as exc:
            raise ExtractionError(f"HTTP request for article '{url}' failed: {exc}") from exc
        finally:
            if own_client:
                await active.aclose()

    return fetch


def create_playwright_fetcher(
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
    wait_until: str = "domcontentloaded",
    settle_ms: int = 2500,
) -> HtmlFetcher:
    """Build an :data:`HtmlFetcher` that renders a page with a headless browser.

    Some outlets ship article bodies and photo galleries only after client-side
    JavaScript runs (e.g. Dan Tri ``dt360``/PhotoStory/e-magazine pages), so the
    static HTTP fetcher sees an empty shell. This fetcher drives a headless
    Chromium via Playwright to return the fully rendered DOM. It is intentionally
    used only as a fallback (slower and heavier than HTTP), wired into
    :class:`ExtractionService` as ``js_fetcher``.

    Args:
        timeout: Per-navigation timeout in seconds.
        wait_until: Playwright load state to wait for before reading content.

    Returns:
        An async callable returning the rendered HTML text for a URL.

    Raises:
        ExtractionError: If Playwright is unavailable or rendering fails.
    """

    async def fetch(url: str) -> str:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ExtractionError(
                "Playwright is not installed; cannot render JavaScript page "
                f"for '{url}'."
            ) from exc
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    page = await browser.new_page(user_agent=_HTML_USER_AGENT)
                    # Ad/tracker-heavy outlets (e.g. Tien Phong) keep network
                    # connections open indefinitely, so ``networkidle`` never
                    # settles and times out. Wait for the DOM to be ready, then
                    # give client scripts a brief, bounded window to inject the
                    # article body/gallery before reading the rendered HTML.
                    await page.goto(
                        url, wait_until=wait_until, timeout=int(timeout * 1000)
                    )
                    if settle_ms > 0:
                        await page.wait_for_timeout(settle_ms)
                    return await page.content()
                finally:
                    await browser.close()
        except ExtractionError:
            raise
        except Exception as exc:  # Playwright raises a variety of errors
            raise ExtractionError(
                f"Playwright render for article '{url}' failed: {exc}"
            ) from exc

    return fetch

def _parse_trafilatura_date(value: str | None) -> datetime | None:
    """Parse a trafilatura date string (``YYYY-MM-DD``) into a datetime.

    Args:
        value: The date string from trafilatura metadata, if any.

    Returns:
        A parsed :class:`datetime`, or None when absent/unparseable.
    """
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


class TrafilaturaExtractor:
    """Primary extraction strategy backed by ``trafilatura`` (Requirement 5.3).

    Extracts the title, author, publish date, main content, and images from the
    article HTML. Implements the :class:`Extractor` protocol.
    """

    name = "trafilatura"

    def extract(self, html: str, url: str) -> ArticleExtractResult:
        """Extract a structured result from raw HTML via trafilatura.

        Args:
            html: Raw (or cleaned) HTML markup.
            url: The source URL, used by trafilatura for metadata heuristics.

        Returns:
            An :class:`ArticleExtractResult` with fields populated from the
            document. Derived fields (images backfill, language, quality score)
            are finalized by :class:`ExtractionService`.

        Raises:
            ExtractionError: If trafilatura cannot extract a document or body.
        """
        try:
            document = trafilatura.bare_extraction(
                html,
                url=url or None,
                with_metadata=True,
                favor_recall=True,
            )
        except Exception as exc:  # trafilatura raises a variety of errors
            raise ExtractionError(f"trafilatura extraction failed: {exc}") from exc

        if document is None:
            raise ExtractionError("trafilatura returned no document")

        content = (getattr(document, "text", None) or "").strip()
        title = (getattr(document, "title", None) or "").strip()
        if not content:
            raise ExtractionError("trafilatura extracted empty content")

        author = (getattr(document, "author", None) or "").strip() or None
        lead_image = (getattr(document, "image", None) or "").strip() or None
        # The og:image lead is often a site default/logo (e.g. Soha serves
        # ``/icons/soha-1200x630.jpg``); drop it when it is not a real photo so
        # it neither becomes the lead nor pollutes the image list.
        if lead_image and not _is_content_image(lead_image):
            lead_image = None
        language = (getattr(document, "language", None) or "").strip() or None
        publish_date = _parse_trafilatura_date(getattr(document, "date", None))

        images = extract_images(html, base_url=url or None)
        if lead_image and lead_image not in images:
            images.insert(0, lead_image)

        # Extract content blocks with image positions for View Full rendering.
        content_blocks = extract_content_blocks(html, url=url or None)

        return ArticleExtractResult(
            title=title,
            content=content,
            author=author,
            publish_date=publish_date,
            content_blocks=content_blocks,
            lead_image=lead_image,
            images=images,
            videos=extract_videos(html, base_url=url or None),
            language=language or "en",
            strategy=self.name,
        )


def _build_newspaper_config(timeout: float = FETCH_TIMEOUT_SECONDS) -> NewspaperConfig:
    """Build a :class:`newspaper.Config` tuned for offline, in-memory parsing.

    Image fetching and article memoization are disabled so parsing a supplied
    HTML string never touches the network or filesystem cache, keeping the
    fallback fast and unit-testable.

    Args:
        timeout: Request timeout in seconds, mirrored onto the config for the
            rare cases where newspaper performs its own I/O.

    Returns:
        A configured :class:`newspaper.Config`.
    """
    config = NewspaperConfig()
    config.fetch_images = False
    config.memoize_articles = False
    config.request_timeout = int(timeout)
    config.browser_user_agent = _HTML_USER_AGENT
    return config


class NewspaperExtractor:
    """Fallback extraction strategy backed by ``newspaper3k`` (Requirement 5.6).

    Used by :class:`ExtractionService` when the primary (trafilatura) result
    scores below the quality threshold. newspaper3k applies a different content
    heuristic, so it can recover articles the primary extractor mishandles.
    Implements the :class:`Extractor` protocol and parses the supplied HTML
    in-memory without performing network requests.
    """

    name = "newspaper3k"

    def __init__(self, *, config: NewspaperConfig | None = None) -> None:
        """Initialize the extractor.

        Args:
            config: Optional preconfigured :class:`newspaper.Config`. When
                omitted a network-free configuration is built via
                :func:`_build_newspaper_config`.
        """
        self._config = config or _build_newspaper_config()

    def extract(self, html: str, url: str) -> ArticleExtractResult:
        """Extract a structured result from raw HTML via newspaper3k.

        Args:
            html: Raw (or cleaned) HTML markup.
            url: The source URL, used by newspaper for metadata heuristics.

        Returns:
            An :class:`ArticleExtractResult` populated from the parsed document.
            Derived fields (image backfill, language, quality score) are
            finalized by :class:`ExtractionService`.

        Raises:
            ExtractionError: If newspaper cannot parse a non-empty body.
        """
        article = NewspaperArticle(url=url or "", config=self._config)
        try:
            article.set_html(html)
            article.parse()
        except Exception as exc:  # newspaper raises ArticleException + lxml errors
            raise ExtractionError(f"newspaper3k extraction failed: {exc}") from exc

        content = (article.text or "").strip()
        title = (article.title or "").strip()
        if not content:
            raise ExtractionError("newspaper3k extracted empty content")

        authors = [a.strip() for a in article.authors if a and a.strip()]
        author = ", ".join(authors) or None
        lead_image = (article.top_image or "").strip() or None
        language = (article.meta_lang or "").strip() or None
        publish_date = article.publish_date if isinstance(article.publish_date, datetime) else None

        if lead_image and not _is_content_image(lead_image):
            lead_image = None
        images = extract_images(html, base_url=url or None)
        for candidate in article.images:
            cleaned = candidate.strip()
            if (
                cleaned
                and not cleaned.startswith("data:")
                and _is_content_image(cleaned)
                and cleaned not in images
            ):
                images.append(cleaned)
        if lead_image and lead_image not in images:
            images.insert(0, lead_image)

        return ArticleExtractResult(
            title=title,
            content=content,
            author=author,
            publish_date=publish_date,
            lead_image=lead_image,
            images=images,
            videos=extract_videos(html, base_url=url or None),
            language=language or "en",
            strategy=self.name,
        )


class ExtractionService:
    """Extract, score, and persist article content with fallback (Req 5)."""

    def __init__(
        self,
        *,
        fetcher: HtmlFetcher | None = None,
        js_fetcher: HtmlFetcher | None = None,
        primary: Extractor | None = None,
        fallback: Extractor | None = None,
        asset_store: AssetStore | None = None,
        quality_threshold: float = DEFAULT_QUALITY_THRESHOLD,
        max_attempts: int = MAX_EXTRACTION_RETRIES,
        clean: bool = False,
    ) -> None:
        """Initialize the extraction service.

        Args:
            fetcher: Async callable returning raw HTML for a URL. Defaults to an
                ``httpx``-backed fetcher with a 30-second timeout (Req 5.1);
                tests inject an in-memory fetcher to stay off the network.
            primary: Primary extraction strategy. Defaults to
                :class:`TrafilaturaExtractor` (Requirement 5.3).
            fallback: Fallback strategy tried when the primary result scores
                below the quality threshold. Defaults to
                :class:`NewspaperExtractor` (newspaper3k, Requirement 5.6).
            asset_store: Optional port to persist extracted images as assets.
            quality_threshold: Minimum acceptable quality score (default 0.6).
            max_attempts: Maximum extraction attempts across strategies.
            clean: Whether to pre-strip boilerplate with :func:`clean_html`
                before extraction. Defaults to ``False`` because trafilatura and
                newspaper3k perform their own, far more accurate boilerplate
                removal (Requirement 5.2); an extra blunt pre-clean was found to
                strip real article bodies on some outlets (e.g. VnExpress wraps
                content in classes matching the noise filter), so it is opt-in.
                fetched HTML before extraction (Requirement 5.2). Defaults to on.
        """
        self._fetch_html = fetcher or create_html_fetcher()
        self._js_fetch_html = js_fetcher
        self._primary = primary or TrafilaturaExtractor()
        self._fallback = fallback or NewspaperExtractor()
        self._assets = asset_store
        self._threshold = quality_threshold
        self._max_attempts = max_attempts
        self._clean = clean

    async def extract(self, url: str, *, article_id: int | None = None) -> ArticleExtractResult:
        """Extract structured content for a URL, retrying with fallback.

        The primary strategy is tried first; if its quality score is below the
        threshold and a fallback exists, the fallback is tried. The best-scoring
        result that also satisfies the minimum thresholds is returned.

        Args:
            url: The article URL to extract.
            article_id: Optional article id; when provided with an asset store,
                extracted images are persisted as assets.

        Returns:
            The best :class:`ArticleExtractResult` meeting the quality gate.

        Raises:
            ExtractionError: If fetching fails or no strategy yields a result
                meeting the minimum content/title thresholds.
        """
        raw_html = await self._fetch(url)
        html = clean_html(raw_html) if self._clean else raw_html
        best = self._best_from_html(html, url)

        # JavaScript-rendered pages (e.g. Dan Tri dt360/PhotoStory/e-magazine)
        # return an empty shell over HTTP, so the static strategies yield nothing
        # usable. When a JS fetcher is configured, render the page in a headless
        # browser and retry; the richer DOM recovers the body text and gallery
        # images. This fallback is skipped on the fast path to avoid its cost.
        if best is None and self._js_fetch_html is not None:
            try:
                rendered_raw = await self._js_fetch_html(url)
            except ExtractionError as exc:
                logger.warning("JS render fetch failed for %s: %s", url, exc)
                rendered_raw = ""
            if rendered_raw:
                html = clean_html(rendered_raw) if self._clean else rendered_raw
                best = self._best_from_html(html, url)

        if best is None:
            raise ExtractionError(
                f"Extraction failed to meet minimum thresholds for {url}"
            )

        if article_id is not None and self._assets is not None:
            await self._persist_assets(article_id, best, html)
        return best

    def _best_from_html(self, html: str, url: str) -> ArticleExtractResult | None:
        """Run the ordered strategies on ``html`` and return the best result.

        Args:
            html: The (optionally cleaned) HTML to extract from.
            url: The source URL, used for strategy heuristics and logging.

        Returns:
            The best result meeting the minimum thresholds, or None when no
            strategy produced a usable result.
        """
        strategies = self._ordered_strategies()
        best: ArticleExtractResult | None = None
        attempts = 0
        for strategy in strategies:
            if attempts >= self._max_attempts:
                break
            attempts += 1
            try:
                result = strategy.extract(html, url)
            except ExtractionError as exc:
                logger.warning("Strategy %s failed for %s: %s", strategy.name, url, exc)
                continue

            result = self._finalize(result, html, strategy.name, url)
            if not self._meets_minimums(result):
                logger.debug("Strategy %s below minimum thresholds for %s", strategy.name, url)
                continue
            if best is None or result.quality_score > best.quality_score:
                best = result
            if result.quality_score >= self._threshold:
                break
        return best

    async def _fetch(self, url: str) -> str:
        """Fetch raw HTML, wrapping transport failures.

        Args:
            url: The article URL.

        Returns:
            The raw HTML text.

        Raises:
            ExtractionError: If the fetch fails.
        """
        try:
            return await self._fetch_html(url)
        except Exception as exc:
            raise ExtractionError(f"Failed to fetch HTML for {url}: {exc}") from exc

    def _ordered_strategies(self) -> list[Extractor]:
        """Return strategies in priority order (primary first)."""
        return [self._primary] if self._fallback is None else [self._primary, self._fallback]

    def _finalize(
        self, result: ArticleExtractResult, html: str, strategy_name: str, url: str = ""
    ) -> ArticleExtractResult:
        """Fill derived fields (images, language, quality score) on a result.

        Args:
            result: The raw strategy output.
            html: The source HTML (used to backfill images if none found).
            strategy_name: Name of the producing strategy.
            url: The source URL, used to absolutize backfilled relative images.

        Returns:
            The same result with derived fields populated.
        """
        if not result.images:
            result.images = extract_images(html, base_url=url or None)
        extracted_videos = extract_videos(html, base_url=url or None)
        if extracted_videos:
            seen_videos = set(result.videos)
            result.videos.extend(
                video for video in extracted_videos if video not in seen_videos
            )
        if result.lead_image is None and result.images:
            result.lead_image = result.images[0]
        if not result.language or result.language == "en":
            result.language = detect_language(result.content, default=result.language or "en")
        result.quality_score = compute_quality_score(
            content=result.content,
            image_count=len(result.images),
            has_author=bool(result.author),
            has_date=result.publish_date is not None,
        )
        result.strategy = strategy_name
        result.raw_html = html
        return result

    @staticmethod
    def _meets_minimums(result: ArticleExtractResult) -> bool:
        """Return whether a result satisfies the hard minimums (Req 5.8)."""
        return (
            len(result.content) >= MIN_CONTENT_LENGTH
            and len(result.title) >= MIN_TITLE_LENGTH
        )

    async def _persist_assets(
        self, article_id: int, result: ArticleExtractResult, html: str
    ) -> None:
        """Persist each extracted media URL as an article asset (Requirement 5.7).

        Every image becomes an ``article_assets`` row tagged with
        ``type="image"`` and ``origin=AssetOrigin.ARTICLE``. Pixel dimensions
        are populated from the source markup when the ``<img>`` tag declares
        them; byte size requires a download and is left to the Visual stage
        (persisted as ``None`` here). The lead image is persisted first so it is
        easy to identify downstream. Extracted video URLs are persisted after
        images as ``type="video"`` assets.

        The ``ArticleAsset`` schema stores ``width``/``height``/``size_bytes``
        but has no dedicated format column, so the inferred image format is not
        written here (it remains available via :func:`extract_image_metadata`).

        Args:
            article_id: The owning article id.
            result: The extraction result whose images are persisted.
            html: The HTML the result was extracted from, used to read per-image
                ``width``/``height`` metadata.
        """
        if self._assets is None:  # pragma: no cover - guarded by caller
            return
        metadata = extract_image_metadata(html)
        for image_url in self._ordered_image_urls(result):
            meta = metadata.get(image_url, ImageMetadata())
            await self._assets.create(
                article_id=article_id,
                type="image",
                origin=AssetOrigin.ARTICLE,
                url=image_url,
                width=meta.width,
                height=meta.height,
                size_bytes=None,
            )
        for video_url in self._ordered_video_urls(result):
            await self._assets.create(
                article_id=article_id,
                type="video",
                origin=AssetOrigin.ARTICLE,
                url=video_url,
                width=None,
                height=None,
                size_bytes=None,
            )

    @staticmethod
    def _ordered_image_urls(result: ArticleExtractResult) -> list[str]:
        """Return image URLs with the lead image first and duplicates removed.

        Args:
            result: The extraction result.

        Returns:
            A de-duplicated, order-preserving list of image URLs.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        candidates = (
            [result.lead_image, *result.images] if result.lead_image else list(result.images)
        )
        for url in candidates:
            if url and url not in seen:
                seen.add(url)
                ordered.append(url)
        return ordered

    @staticmethod
    def _ordered_video_urls(result: ArticleExtractResult) -> list[str]:
        """Return de-duplicated video URLs in extraction order."""
        ordered: list[str] = []
        seen: set[str] = set()
        for url in result.videos:
            if url and url not in seen:
                seen.add(url)
                ordered.append(url)
        return ordered
