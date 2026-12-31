"""Article metadata extraction: category, tags, and keywords (Requirement 6.1 aligned).

File: app/services/article_metadata.py
Purpose: Derive an article's :class:`~app.core.constants.NewsCategory`, topical
    tags, and SEO keywords from the fetched article HTML and its URL. Vietnamese
    outlets (Tuổi Trẻ, VnExpress, Dân Trí, Thanh Niên, Vietnamnet) expose the
    section in the URL path (e.g. ``/giai-tri/...``) and in ``<meta>`` tags
    (``article:section``, ``article:tag``, ``keywords``, ``news_keywords``); this
    module reads those signals deterministically so no AI call is required.

Design:
    Pure functions over an HTML string + URL — no network, filesystem, or
    database access — so the logic is fully unit-testable. Diacritics are
    stripped before matching so both the accented section label ("Giải trí") and
    the URL slug ("giai-tri") map to the same category.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app_newsflow_legacy.core.constants import NewsCategory

__all__ = [
    "ArticleMetadata",
    "detect_category",
    "extract_article_metadata",
    "extract_keywords",
    "extract_section_label",
    "extract_tags",
]

# Upper bound on stored tags/keywords so a pathological page cannot bloat a row.
_MAX_TAGS = 25
_MAX_KEYWORDS = 25


@dataclass
class ArticleMetadata:
    """Structured topical metadata derived from an article page.

    Attributes:
        category: The mapped :class:`NewsCategory` (``OTHER`` when unknown).
        section: The human-readable source section label (e.g. ``"Giải trí"``),
            preserved verbatim because the coarse :class:`NewsCategory` enum
            cannot represent every outlet section.
        tags: Topical tags (section label first, then ``article:tag`` values).
        keywords: SEO keywords from ``keywords``/``news_keywords`` meta tags.
    """

    category: NewsCategory = NewsCategory.OTHER
    section: str | None = None
    tags: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)


def _strip_diacritics(text: str) -> str:
    """Return ``text`` lowercased with Vietnamese diacritics removed.

    Uses NFD decomposition to drop combining marks and special-cases ``đ``/``Đ``
    (which decomposition does not handle) so accented section labels and ASCII
    URL slugs normalize to the same token stream.

    Args:
        text: The input text (may contain Vietnamese diacritics).

    Returns:
        A lowercased, diacritic-free string.
    """
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return without_marks.replace("đ", "d").replace("Đ", "d").lower()


# Ordered (keywords, category) rules. The most specific/severe categories are
# checked first so an "accident"/"fire" article is not swallowed by a broad
# section like "thời sự". Each keyword is matched against the diacritic-free
# concatenation of the section label and the URL path.
_CATEGORY_RULES: tuple[tuple[tuple[str, ...], NewsCategory], ...] = (
    (("tai nan", "giao thong", "tai-nan"), NewsCategory.ACCIDENT),
    (("hoa hoan", "chay no", "hoa-hoan", "chay-no"), NewsCategory.FIRE),
    (
        ("giai tri", "showbiz", "sao", "phim", "am nhac", "dien anh", "nghe si"),
        NewsCategory.SHOWBIZ,
    ),
    (
        ("the thao", "bong da", "bong ro", "vo thuat", "world cup", "marathon"),
        NewsCategory.SPORTS,
    ),
    (("giao duc", "tuyen sinh", "thi cu", "hoc sinh", "sinh vien"), NewsCategory.EDUCATION),
    (("suc khoe", "y te", "benh vien", "dich benh"), NewsCategory.HEALTH),
    (("du lich", "diem den", "tour"), NewsCategory.TRAVEL),
    (("bat dong san", "nha dat", "can ho"), NewsCategory.REAL_ESTATE),
    (("oto", "o to", "xe may", "oto-xe-may", "o-to-xe-may"), NewsCategory.AUTO),
    (("khoa hoc", "nghien cuu", "vu tru"), NewsCategory.SCIENCE),
    (("van hoa", "nghe thuat", "di san"), NewsCategory.CULTURE),
    (("gioi tre", "gen z"), NewsCategory.YOUTH),
    (("doi song", "gia dinh", "am thuc", "lam dep"), NewsCategory.LIFESTYLE),
    (("the gioi", "quoc te"), NewsCategory.WORLD),
    (("phap luat", "phap-luat", "an ninh", "toa an"), NewsCategory.LAW),
    (
        (
            "kinh doanh",
            "kinh te",
            "tai chinh",
            "chung khoan",
            "doanh nghiep",
        ),
        NewsCategory.BUSINESS,
    ),
    (
        ("cong nghe", "so hoa", "chuyen doi so", "cong-nghe"),
        NewsCategory.TECHNOLOGY,
    ),
    (("y kien", "goc nhin", "binh luan"), NewsCategory.OPINION),
    (
        ("thoi su", "chinh tri", "chinh-tri", "xa hoi", "su kien"),
        NewsCategory.POLITICS,
    ),
)


def _meta_content(soup: BeautifulSoup, *, attr: str, value: str) -> list[str]:
    """Return the ``content`` of every ``<meta>`` whose ``attr`` equals ``value``.

    Args:
        soup: Parsed document.
        attr: The attribute to match on (``"property"`` or ``"name"``).
        value: The expected attribute value (e.g. ``"article:tag"``).

    Returns:
        A list of non-empty, stripped ``content`` strings in document order.
    """
    results: list[str] = []
    for tag in soup.find_all("meta", attrs={attr: value}):
        content = tag.get("content")
        if isinstance(content, str) and content.strip():
            results.append(content.strip())
    return results


# CSS selectors VN outlets use for the article breadcrumb trail. The first link
# is the top-level section (e.g. "Giáo dục"), a reliable section signal for
# outlets that omit the ``article:section`` meta tag (e.g. VnExpress).
_BREADCRUMB_SELECTORS: tuple[str, ...] = (
    "ul.breadcrumb li a",
    "ol.breadcrumb li a",
    ".breadcrumb a",
    ".breadcrumbs a",
    "nav.breadcrumb a",
    ".the-article-category a",
    ".breadcrumb__item a",
)


def _breadcrumb_section(soup: BeautifulSoup) -> str | None:
    """Return the top-level breadcrumb label, if a breadcrumb is present.

    Args:
        soup: Parsed document.

    Returns:
        The first meaningful breadcrumb link text (e.g. ``"Giáo dục"``), or None.
    """
    for selector in _BREADCRUMB_SELECTORS:
        for link in soup.select(selector):
            text = str(link.get_text(strip=True))
            # Skip a leading "Home"/"Trang chủ" crumb to reach the real section.
            if text and _strip_diacritics(text) not in ("home", "trang chu"):
                return text
    return None


def _split_keyword_blob(blob: str) -> list[str]:
    """Split a comma/semicolon-delimited keyword string into clean tokens.

    Args:
        blob: A raw ``keywords`` meta value (e.g. ``"ai, công nghệ; sao"``).

    Returns:
        Stripped, non-empty keyword tokens preserving order.
    """
    parts = blob.replace(";", ",").split(",")
    return [part.strip() for part in parts if part.strip()]


def _dedupe(values: list[str], *, limit: int) -> list[str]:
    """De-duplicate ``values`` case-insensitively, preserving first-seen order.

    Args:
        values: The candidate strings.
        limit: Maximum number of values to keep.

    Returns:
        The de-duplicated list, truncated to ``limit``.
    """
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(value)
        if len(result) >= limit:
            break
    return result


def extract_section_label(html: str, url: str) -> str | None:
    """Return the human-readable source section for an article, if discoverable.

    Resolution order:

    1. The ``article:section`` meta tag (most reliable).
    2. The article breadcrumb's top-level link (e.g. ``"Giáo dục"``) — used for
       outlets like VnExpress that omit the section meta but render a breadcrumb.
    3. The first URL path segment **only when the URL has a section-style path**
       — i.e. there are 2+ segments (e.g. ``/the-gioi/headline-123.htm`` →
       ``"The Gioi"``). Flat URLs such as VnExpress/Tuổi Trẻ
       ``/headline-slug-123.html`` carry the article title (not a section) in
       their single segment, so those are ignored to avoid mislabelling the
       title as a section/tag.

    Args:
        html: The article HTML (raw or cleaned — ``<meta>`` survives cleaning).
        url: The article URL.

    Returns:
        The section label, or None when no section can be inferred.
    """
    if html.strip():
        soup = BeautifulSoup(html, "lxml")
        sections = _meta_content(soup, attr="property", value="article:section")
        if sections:
            return sections[0]
        breadcrumb = _breadcrumb_section(soup)
        if breadcrumb:
            return breadcrumb

    path = urlsplit(url).path.strip("/")
    if not path:
        return None
    segments = [s for s in path.split("/") if s]
    # A flat single-segment path is the article slug (title), not a section.
    if len(segments) < 2:
        return None
    first = segments[0].split(".", 1)[0]
    if not first or first.isdigit():
        return None
    words = [w for w in first.replace("_", "-").split("-") if w and not w.isdigit()]
    # A section slug is short (1-3 words); anything longer is a title slug.
    if not words or len(words) > 3:
        return None
    return " ".join(word.capitalize() for word in words)


def detect_category(html: str, url: str) -> NewsCategory:
    """Map an article to a :class:`NewsCategory` from its section and URL.

    Matches diacritic-free keywords against the concatenation of the section
    label and the URL path. Returns :attr:`NewsCategory.OTHER` when nothing
    matches so the column is always populated.

    Args:
        html: The article HTML.
        url: The article URL.

    Returns:
        The detected :class:`NewsCategory`.
    """
    section = extract_section_label(html, url) or ""
    haystack = _strip_diacritics(f"{section} {urlsplit(url).path}")
    for keywords, category in _CATEGORY_RULES:
        if any(keyword in haystack for keyword in keywords):
            return category
    return NewsCategory.OTHER


def extract_tags(html: str, url: str) -> list[str]:
    """Extract topical tags for an article (section label first).

    Combines the human-readable section label with ``article:tag`` meta values,
    de-duplicated case-insensitively.

    Args:
        html: The article HTML.
        url: The article URL (used to derive the section label).

    Returns:
        An ordered, de-duplicated list of tags (capped at :data:`_MAX_TAGS`).
    """
    candidates: list[str] = []
    section = extract_section_label(html, url)
    if section:
        candidates.append(section)
    if html.strip():
        soup = BeautifulSoup(html, "lxml")
        candidates.extend(_meta_content(soup, attr="property", value="article:tag"))
    return _dedupe(candidates, limit=_MAX_TAGS)


def extract_keywords(html: str) -> list[str]:
    """Extract SEO keywords from ``keywords``/``news_keywords`` meta tags.

    Args:
        html: The article HTML.

    Returns:
        An ordered, de-duplicated list of keywords (capped at
        :data:`_MAX_KEYWORDS`).
    """
    if not html.strip():
        return []
    soup = BeautifulSoup(html, "lxml")
    candidates: list[str] = []
    for value in ("keywords", "news_keywords"):
        for blob in _meta_content(soup, attr="name", value=value):
            candidates.extend(_split_keyword_blob(blob))
    return _dedupe(candidates, limit=_MAX_KEYWORDS)


def extract_article_metadata(html: str, url: str) -> ArticleMetadata:
    """Derive category, section, tags, and keywords for an article page.

    Args:
        html: The article HTML (raw or cleaned).
        url: The article URL.

    Returns:
        A populated :class:`ArticleMetadata`.
    """
    return ArticleMetadata(
        category=detect_category(html, url),
        section=extract_section_label(html, url),
        tags=extract_tags(html, url),
        keywords=extract_keywords(html),
    )
