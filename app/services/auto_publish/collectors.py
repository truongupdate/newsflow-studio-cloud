"""Content and image collectors.

Three collectors are wired into ``get_collector``:

- :class:`LocalFolderCollector` — pull JPG/PNG/WEBP from a folder on disk.
- :class:`RssCollector` — fetch the RSS feed at the given URL, pick the latest
  article, download its inline images, and stash the article body so the
  pipeline can pass real text to the script generator.
- :class:`ArticleCollector` — same as RssCollector but for a single article URL.

The RSS / article collectors expose ``self.article`` after ``collect()``:
``{title, summary, body, source_url, image_urls}``. The pipeline reads it to
push real article text into the script prompt.

Article extraction is delegated to the shared
:class:`~app_newsflow_legacy.services.extraction_service.ExtractionService` —
the same component the News Feed tab and Studio use — so Auto Publish, News
Feed and Studio crawl articles identically (httpx with 30s timeout, redirects
followed, trafilatura → newspaper3k fallback, JS render fallback for
PhotoStory pages, real image filtering).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def truncate_article_text(value: object, limit: int) -> str:
    """Truncate article text without leaving a partial sentence or word."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    safe_limit = max(1, int(limit or 1))
    if len(text) <= safe_limit:
        return text

    prefix = text[:safe_limit]
    sentence_ends = [
        match.end()
        for match in re.finditer(r"[.!?](?=(?:[\"'”’)]*)\s|$)", prefix)
    ]
    if sentence_ends:
        return prefix[: sentence_ends[-1]].strip()

    word_boundary = prefix.rfind(" ")
    if word_boundary > 0:
        return prefix[:word_boundary].strip()
    return prefix.strip()

try:
    from app_newsflow_legacy.services.extraction_service import ExtractionService
except Exception:  # pragma: no cover - optional dependency fallback
    ExtractionService = None  # type: ignore[assignment]


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v")
_RSS_URL_HINTS = ("rss", ".xml", "feed", "/feeds/")
_MAX_IMAGES = 24
_MAX_VIDEOS = 2
_MAX_VIDEO_BYTES = 80 * 1024 * 1024
_MIN_IMAGE_BYTES = 8 * 1024  # skip tiny tracking pixels / icons
_MIN_VIDEO_BYTES = 128 * 1024
_ARTICLE_HOST_ALIASES = {
    "2022.dantri.dev": "dantri.com.vn",
}


class ContentCollector(Protocol):
    def collect(self, source: str) -> list[Path]:
        ...


# ---------------------------------------------------------------------------
# Local folder
# ---------------------------------------------------------------------------


class LocalFolderCollector:
    def __init__(self, extensions: tuple[str, ...] = _IMAGE_EXTS):
        self.extensions = tuple(e.lower() for e in extensions)
        self.article: dict[str, Any] | None = None

    def collect(self, source: str) -> list[Path]:
        folder = Path(source)
        if not folder.exists() or not folder.is_dir():
            logger.warning(f"Folder does not exist: {source}")
            return []
        images = {
            item
            for item in folder.iterdir()
            if item.is_file() and item.suffix.lower() in self.extensions
        }
        result = sorted(images)
        logger.info(f"Collected {len(result)} images from {source}")
        return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _output_dir(media_dir: str | Path | None = None) -> Path:
    """Return the requested media directory or the legacy shared temp folder."""
    base = (
        Path(media_dir)
        if media_dir is not None
        else Path(tempfile.gettempdir()) / "auto_publish_crawl"
    )
    base.mkdir(parents=True, exist_ok=True)
    return base


def _is_rss(url: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in _RSS_URL_HINTS)


def normalize_article_url(url: str) -> str:
    """Replace known dead article hosts while preserving the URL path/query."""
    candidate = str(url or "").strip()
    if not candidate:
        return ""
    parsed = urlparse(candidate)
    hostname = (parsed.hostname or "").casefold()
    replacement = _ARTICLE_HOST_ALIASES.get(hostname)
    if not replacement:
        return candidate
    return parsed._replace(netloc=replacement).geturl()


def normalize_article_title_key(value: object) -> str:
    """Return a stable title key for article de-duplication."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip().casefold()
    return text

def _safe_filename(url: str, suffix: str) -> str:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    return f"img_{digest}{suffix or '.jpg'}"


def _safe_video_filename(url: str, suffix: str) -> str:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    return f"clip_{digest}{suffix or '.mp4'}"


def _download_images(
    image_urls: list[str],
    referer: str | None = None,
    media_dir: str | Path | None = None,
) -> list[Path]:
    """Download images to disk; skip dupes and tiny files."""
    try:
        import requests
    except ImportError:
        logger.error("requests not installed — cannot download images")
        return []

    out_dir = _output_dir(media_dir)
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer

    saved: list[Path] = []
    seen: set[str] = set()
    for raw_url in image_urls:
        if len(saved) >= _MAX_IMAGES:
            break
        url = (raw_url or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)

        # Inline placeholders / non-HTTP URLs requests can't fetch — skip
        # silently so they don't spam the log with "No connection adapters".
        if url.lower().startswith(("data:", "javascript:", "blob:")):
            continue
        if urlparse(url).scheme.lower() not in ("http", "https"):
            continue

        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix and suffix not in _IMAGE_EXTS:
            continue
        target = out_dir / _safe_filename(url, suffix or ".jpg")
        if target.exists() and target.stat().st_size >= _MIN_IMAGE_BYTES:
            saved.append(target)
            continue

        try:
            resp = requests.get(url, headers=headers, timeout=30, stream=True)
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "")
            if "image" not in content_type and not suffix:
                continue
            target.write_bytes(resp.content)
            if target.stat().st_size < _MIN_IMAGE_BYTES:
                target.unlink(missing_ok=True)
                continue
            saved.append(target)
        except Exception as exc:
            logger.warning("Failed to download %s: %s", url, exc)

    logger.info("Downloaded %d images", len(saved))
    return saved


def _download_videos(
    video_urls: list[str],
    referer: str | None = None,
    media_dir: str | Path | None = None,
) -> list[Path]:
    """Download a small number of direct article clips for use as b-roll."""
    try:
        import requests
    except ImportError:
        logger.error("requests not installed — cannot download article videos")
        return []

    out_dir = _output_dir(media_dir)
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer

    saved: list[Path] = []
    seen: set[str] = set()
    for raw_url in video_urls:
        if len(saved) >= _MAX_VIDEOS:
            break
        url = (raw_url or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        if url.lower().startswith(("data:", "javascript:", "blob:")):
            continue
        if urlparse(url).scheme.lower() not in ("http", "https"):
            continue

        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix not in _VIDEO_EXTS:
            continue
        target = out_dir / _safe_video_filename(url, suffix)
        if target.exists() and target.stat().st_size >= _MIN_VIDEO_BYTES:
            saved.append(target)
            continue

        try:
            with requests.get(url, headers=headers, timeout=30, stream=True) as resp:
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "").lower()
                if content_type and "video" not in content_type and suffix not in _VIDEO_EXTS:
                    continue
                total = 0
                with target.open("wb") as handle:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > _MAX_VIDEO_BYTES:
                            raise ValueError("video clip too large")
                        handle.write(chunk)
            if target.stat().st_size < _MIN_VIDEO_BYTES:
                target.unlink(missing_ok=True)
                continue
            saved.append(target)
        except Exception as exc:
            target.unlink(missing_ok=True)
            logger.warning("Failed to download video %s: %s", url, exc)

    logger.info("Downloaded %d article videos", len(saved))
    return saved


def _article_metadata(
    payload: dict[str, Any],
    images: list[Path],
    videos: list[Path],
) -> dict[str, Any]:
    metadata = dict(payload)
    metadata["image_urls"] = list(payload.get("image_urls") or [])
    metadata["video_urls"] = list(payload.get("video_urls") or [])
    metadata["images"] = [str(path) for path in images]
    metadata["videos"] = [str(path) for path in videos]
    return metadata


def article_matches_filters(payload: dict[str, Any], filters: dict[str, Any] | None) -> bool:
    """Apply configured article-content filters before downloading media."""
    cfg = filters if isinstance(filters, dict) else {}
    title = str(payload.get("title") or "").strip()
    summary = str(payload.get("summary") or payload.get("body") or "").strip()
    haystack = f"{title} {summary}".casefold()
    def terms(key: str) -> list[str]:
        return [part.strip().casefold() for part in str(cfg.get(key) or "").split(",") if part.strip()]
    required_terms = terms("must_keywords")
    if required_terms and not any(term in haystack for term in required_terms):
        return False
    if any(term in haystack for term in terms("avoid_keywords")):
        return False
    wanted_language = str(cfg.get("language") or "").strip().casefold()
    if wanted_language and str(payload.get("language") or "").casefold() != wanted_language:
        return False
    if bool(cfg.get("require_image")) and not payload.get("image_urls"):
        return False
    try:
        raw_hours = cfg.get("recency_hours")
        hours = max(0, int(raw_hours)) if raw_hours is not None else 48
    except (TypeError, ValueError):
        hours = 48
    if hours and payload.get("publish_date"):
        try:
            raw_date = str(payload["publish_date"])
            try:
                published = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            except ValueError:
                published = parsedate_to_datetime(raw_date)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - published.astimezone(timezone.utc)).total_seconds() > hours * 3600:
                return False
        except (TypeError, ValueError, OverflowError):
            pass
    return True


def _run_async(coro):
    """Run a coroutine from this synchronous collector code."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result.get("value")


_GENERIC_ARTICLE_PHRASES: tuple[str, ...] = (
    "tin nóng trong ngày",
    "chờ cung cấp thông tin",
    "đang cập nhật thông tin",
    "vui lòng cung cấp nội dung",
)

_NOISE_DOM_SELECTORS: tuple[str, ...] = (
    "script",
    "style",
    "noscript",
    "aside",
    "nav",
    "footer",
    "header",
    ".sidebar",
    ".related-news",
    ".most-read",
    ".doc-nhieu",
    ".tin-lien-quan",
    ".box-related",
    ".comment",
    ".comments",
    ".breadcrumb",
    ".tags",
    ".social-share",
)

_MAIN_BODY_SELECTORS: tuple[str, ...] = (
    '[itemprop="articleBody"]',
    "article .detail-content",
    "article .article-body",
    "article .fck_detail",
    ".detail-content",
    ".article-body",
    ".article__body",
    ".fck_detail",
    ".singular-content",
    ".content-detail",
    ".detail__content",
    ".entry-content",
    ".post-content",
    "#content-detail",
    ".news-content",
    ".main-content-body",
    "article",
)


def _significant_title_tokens(text: str) -> set[str]:
    norm = unicodedata.normalize("NFC", str(text or "")).casefold()
    words = re.findall(r"[0-9a-zA-ZÀ-ỹ]{3,}", norm)
    stop = {
        "của", "cho", "với", "tại", "trong", "ngoài", "trên", "dưới", "theo",
        "những", "các", "được", "này", "khi", "đến", "vào", "làm", "sau", "trước",
        "bằng", "nhiều", "mới", "nhất", "hơn", "ngày", "năm", "tháng", "việt", "nam",
    }
    return {w for w in words if w not in stop}


def _clean_outlet_title(raw_title: str) -> str:
    t = re.sub(r"\s+", " ", str(raw_title or "")).strip()
    # Strip trailing " - VnExpress", " | VietnamPlus", etc.
    t = re.sub(r"\s+[-|–—]\s+(?:VietnamPlus|Bnews|Báo Mới|Tiền Phong|VnExpress|Dân Trí|Tuổi Trẻ|Thanh Niên|Vietnamnet|Soha|Kênh 14).*$", "", t, flags=re.IGNORECASE).strip()
    return t


def _iter_jsonld_objects(data: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                out.extend(_iter_jsonld_objects(item))
        else:
            out.append(data)
    elif isinstance(data, list):
        for item in data:
            out.extend(_iter_jsonld_objects(item))
    return out


def _extract_metadata_and_dom(html: str, page_url: str) -> dict[str, Any]:
    """Extract og:*, JSON-LD NewsArticle, h1, and main article container strictly (excluding sidebar/footer)."""
    import json
    from urllib.parse import urljoin
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")

    def _meta(attr: str, val: str) -> str:
        tag = soup.find("meta", attrs={attr: val})
        return re.sub(r"\s+", " ", str((tag or {}).get("content") or "")).strip()

    og_title = _clean_outlet_title(_meta("property", "og:title") or _meta("name", "twitter:title"))
    if og_title.startswith("http"):
        og_title = ""
    og_desc = _meta("property", "og:description") or _meta("name", "description")
    og_image = _meta("property", "og:image") or _meta("name", "twitter:image")
    if og_image:
        og_image = urljoin(page_url, og_image)

    h1_el = soup.find("h1")
    h1_title = _clean_outlet_title(h1_el.get_text(" ", strip=True) if h1_el else "")

    ld_title = ""
    ld_desc = ""
    ld_body = ""
    ld_images: list[str] = []
    ld_date = ""
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        try:
            raw_json = (script.string or script.get_text() or "").strip()
            if not raw_json:
                continue
            parsed = json.loads(raw_json)
        except Exception:
            continue
        for obj in _iter_jsonld_objects(parsed):
            otype = str(obj.get("@type") or "").casefold()
            if any(k in otype for k in ("newsarticle", "article", "reportage")):
                ld_title = ld_title or _clean_outlet_title(str(obj.get("headline") or obj.get("name") or ""))
                ld_desc = ld_desc or re.sub(r"\s+", " ", str(obj.get("description") or "")).strip()
                ld_body = ld_body or re.sub(r"\s+", " ", str(obj.get("articleBody") or "")).strip()
                ld_date = ld_date or str(obj.get("datePublished") or "").strip()
                img_val = obj.get("image")
                if isinstance(img_val, str) and img_val:
                    ld_images.append(urljoin(page_url, img_val))
                elif isinstance(img_val, dict) and img_val.get("url"):
                    ld_images.append(urljoin(page_url, str(img_val["url"])))
                elif isinstance(img_val, list):
                    for iv in img_val:
                        if isinstance(iv, str) and iv:
                            ld_images.append(urljoin(page_url, iv))
                        elif isinstance(iv, dict) and iv.get("url"):
                            ld_images.append(urljoin(page_url, str(iv["url"])))

    # BaoMoi __NEXT_DATA__ originalUrl fallback if body is missing on aggregator page
    baomoi_original_url = ""
    nd = soup.find("script", id="__NEXT_DATA__")
    if nd and (nd.string or nd.get_text()):
        try:
            nd_json = json.loads(nd.string or nd.get_text())
            content_obj = (
                nd_json.get("props", {}).get("pageProps", {}).get("resp", {}).get("data", {}).get("content", {})
            )
            if isinstance(content_obj, dict):
                baomoi_original_url = str(content_obj.get("originalUrl") or "").strip()
                if not ld_title and content_obj.get("title"):
                    ld_title = _clean_outlet_title(str(content_obj.get("title")))
        except Exception:
            pass

    # Strip sidebars, related boxes, nav, footer before scanning main body selectors
    body_soup = BeautifulSoup(html or "", "html.parser")
    for sel in _NOISE_DOM_SELECTORS:
        for node in body_soup.select(sel):
            node.decompose()

    dom_body = ""
    dom_selector_used = ""
    dom_images: list[str] = []
    for sel in _MAIN_BODY_SELECTORS:
        container = body_soup.select_one(sel)
        if not container:
            continue
        paras = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            for p in container.find_all(["p", "h2", "h3"])
        ]
        paras = [p for p in paras if len(p) >= 20]
        candidate_text = " ".join(paras).strip() if paras else re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
        if len(candidate_text) > len(dom_body):
            dom_body = candidate_text
            dom_selector_used = sel
            dom_images = []
            for img in container.find_all("img"):
                src = str(img.get("data-src") or img.get("data-original") or img.get("src") or "").strip()
                if src and not src.startswith("data:") and "logo" not in src.casefold() and "icon" not in src.casefold():
                    dom_images.append(urljoin(page_url, src))
        if len(dom_body) >= 350:
            break

    # Deduplicate image URLs while keeping order (main article images + og:image + JSON-LD image)
    merged_imgs: list[str] = []
    for img_u in ([*dom_images, *ld_images, og_image] if og_image else [*dom_images, *ld_images]):
        u_clean = str(img_u or "").strip()
        if u_clean.startswith(("http://", "https://")) and u_clean not in merged_imgs:
            merged_imgs.append(u_clean)

    return {
        "og_title": og_title,
        "h1_title": h1_title,
        "ld_title": ld_title,
        "og_desc": og_desc or ld_desc,
        "ld_body": ld_body,
        "dom_body": dom_body,
        "dom_selector": dom_selector_used,
        "image_urls": merged_imgs,
        "publish_date": ld_date or None,
        "baomoi_original_url": baomoi_original_url,
    }


def validate_extracted_article(payload: dict[str, Any], *, page_url: str) -> None:
    """Cross-check extracted title against og:title/h1 and body against title keywords."""
    title = str(payload.get("title") or "").strip()
    body = str(payload.get("body") or "").strip()
    summary = str(payload.get("summary") or "").strip()
    combined_lower = f"{title} {summary} {body}".casefold()

    if not title or len(title) < 10:
        raise ValueError(f"Không trích xuất được tiêu đề bài báo từ URL: {page_url}")
    if any(m in page_url.casefold() for m in ("/tim-kiem/", "/tag/", "/search")):
        raise ValueError(f"URL là trang tìm kiếm/thẻ tag chứ không phải bài báo chi tiết: {page_url}")
    for phrase in (*_GENERIC_ARTICLE_PHRASES, "từ tìm kiếm:", "kết quả tìm kiếm"):
        if phrase in title.casefold() or phrase in combined_lower:
            raise ValueError(f"Nội dung trích xuất bị generic ('{phrase}') cho URL: {page_url}")

    if len(body) < 180:
        raise ValueError(f"Nội dung bài báo quá ngắn ({len(body)} ký tự) cho URL: {page_url}")

    title_tokens = _significant_title_tokens(title)
    anchor_title = str(payload.get("og_title") or payload.get("h1_title") or payload.get("ld_title") or "").strip()
    if anchor_title:
        anchor_tokens = _significant_title_tokens(anchor_title)
        if title_tokens and anchor_tokens:
            overlap = len(title_tokens & anchor_tokens)
            if overlap == 0:
                raise ValueError(
                    f"Tiêu đề trích xuất ('{title[:60]}') không khớp og:title/h1 ('{anchor_title[:60]}')"
                )

    if len(title_tokens) >= 2:
        body_tokens = _significant_title_tokens(f"{summary} {body}")
        matched = title_tokens & body_tokens
        min_needed = 1 if len(title_tokens) <= 3 else 2
        if len(matched) < min_needed:
            raise ValueError(
                f"Nội dung bài viết không chứa từ khóa của tiêu đề '{title[:60]}' (nghi lấy nhầm sidebar/bài khác)"
            )


def _extract_article_payload(
    page_url_or_html: str,
    source_url: str | None = None,
    *,
    strict_direct: bool = False,
) -> dict[str, Any]:
    """Pull title, summary, body, and image URLs out of an article page.

    When ``strict_direct=True`` (pasted article_url), prioritizes page metadata
    (og:title, og:description, og:image, JSON-LD NewsArticle, h1) and main
    article DOM containers, cross-checks title/body alignment against sidebar
    contamination, and logs extraction provenance.
    """
    page_url = source_url or page_url_or_html
    meta: dict[str, Any] = {}
    extract_sources: list[str] = []

    if page_url.startswith(("http://", "https://")):
        try:
            import httpx

            resp = httpx.get(
                page_url,
                headers={"User-Agent": _USER_AGENT, "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8"},
                timeout=22.0,
                follow_redirects=True,
            )
            if resp.status_code < 400 and resp.text:
                meta = _extract_metadata_and_dom(resp.text, str(resp.url))
                # If BaoMoi aggregator has no body on page, follow originalUrl for body & images
                if (
                    strict_direct
                    and meta.get("baomoi_original_url")
                    and len(meta.get("dom_body") or "") < 200
                    and len(meta.get("ld_body") or "") < 200
                ):
                    orig_u = str(meta["baomoi_original_url"])
                    try:
                        r_orig = httpx.get(
                            orig_u,
                            headers={"User-Agent": _USER_AGENT, "Accept-Language": "vi-VN,vi;q=0.9"},
                            timeout=20.0,
                            follow_redirects=True,
                        )
                        if r_orig.status_code < 400 and r_orig.text:
                            orig_meta = _extract_metadata_and_dom(r_orig.text, str(r_orig.url))
                            if len(orig_meta.get("dom_body") or "") > len(meta.get("dom_body") or ""):
                                meta["dom_body"] = orig_meta["dom_body"]
                                meta["dom_selector"] = f"baomoi->original({orig_meta.get('dom_selector')})"
                            if orig_meta.get("ld_body") and not meta.get("ld_body"):
                                meta["ld_body"] = orig_meta["ld_body"]
                            if orig_meta.get("image_urls"):
                                meta["image_urls"] = orig_meta["image_urls"]
                            page_url = str(r_orig.url)
                    except Exception as exc_orig:
                        logger.debug("BaoMoi originalUrl fetch failed (%s): %s", orig_u, exc_orig)
        except Exception as exc:
            logger.debug("Direct metadata/DOM fetch failed for %s: %s", page_url, exc)

    svc_title = ""
    svc_body = ""
    svc_imgs: list[str] = []
    svc_videos: list[str] = []
    svc_pub_date: str | None = None
    svc_lang = ""
    if ExtractionService is not None:
        try:
            service = ExtractionService()
            result = _run_async(service.extract(page_url))
            svc_title = _clean_outlet_title(str(getattr(result, "title", "") or ""))
            svc_body = str(getattr(result, "content", "") or "").strip()
            svc_imgs = [str(url) for url in (getattr(result, "images", None) or []) if url]
            svc_videos = [str(url) for url in (getattr(result, "videos", None) or []) if url]
            svc_pub_date = getattr(result, "publish_date", None).isoformat() if getattr(result, "publish_date", None) else None
            svc_lang = str(getattr(result, "language", "") or "")
        except Exception as exc:
            logger.warning("Article extraction failed for %s: %s", page_url, exc)
            if not meta:
                return {}

    # Choose authoritative title (prefer JSON-LD headline / og:title / h1 over generic site title)
    anchor_candidates = [
        ("jsonld", meta.get("ld_title") or ""),
        ("og", meta.get("og_title") or ""),
        ("h1", meta.get("h1_title") or ""),
    ]
    title = ""
    for src_name, cand in anchor_candidates:
        if cand and not any(g in cand.casefold() for g in _GENERIC_ARTICLE_PHRASES):
            title = cand
            extract_sources.append(f"title:{src_name}")
            break
    if not title:
        title = svc_title
        if title:
            extract_sources.append("title:trafilatura")

    # Choose body that actually aligns with the title (reject sidebar/unrelated trafilatura text)
    title_tokens = _significant_title_tokens(title)
    body_candidates: list[tuple[str, str]] = []
    if meta.get("ld_body"):
        body_candidates.append(("jsonld", str(meta["ld_body"])))
    if meta.get("dom_body"):
        body_candidates.append((f"dom({meta.get('dom_selector') or 'article'})", str(meta["dom_body"])))
    if svc_body:
        body_candidates.append(("trafilatura", svc_body))

    chosen_body = ""
    chosen_body_src = "none"
    for b_src, b_text in body_candidates:
        if len(b_text) < 120:
            continue
        if len(title_tokens) >= 2:
            btoks = _significant_title_tokens(b_text)
            if len(title_tokens & btoks) == 0:
                logger.info("[ExtractDirect] Rejected mismatched body from %s for url=%s", b_src, page_url)
                continue
        if len(b_text) > len(chosen_body):
            chosen_body = b_text
            chosen_body_src = b_src
    if not chosen_body and meta.get("og_desc") and len(str(meta["og_desc"])) >= 140:
        chosen_body = str(meta["og_desc"])
        chosen_body_src = "og:description"
    extract_sources.append(f"body:{chosen_body_src}")

    # Merge image URLs: prefer article DOM images + og:image/JSON-LD, deduplicated
    image_urls: list[str] = []
    for u in [*(meta.get("image_urls") or []), *svc_imgs]:
        u_str = str(u or "").strip()
        if u_str.startswith(("http://", "https://")) and u_str not in image_urls:
            image_urls.append(u_str)

    summary_text = str(meta.get("og_desc") or "").strip()
    if len(summary_text) < 40:
        summary_text = truncate_article_text(chosen_body, 500)

    payload = {
        "title": title,
        "summary": truncate_article_text(summary_text, 500),
        "body": truncate_article_text(chosen_body, 4000),
        "source_url": page_url,
        "image_urls": image_urls,
        "video_urls": svc_videos,
        "publish_date": svc_pub_date or meta.get("publish_date"),
        "language": svc_lang,
        "og_title": meta.get("og_title") or "",
        "h1_title": meta.get("h1_title") or "",
        "ld_title": meta.get("ld_title") or "",
        "extract_source": "+".join(extract_sources),
    }
    logger.info(
        "[ExtractDirect] url=%s | title=%s | body_len=%d | images=%d | source=%s",
        page_url,
        title[:80],
        len(payload["body"]),
        len(image_urls),
        payload["extract_source"],
    )
    return payload


# ---------------------------------------------------------------------------
# RSS / article collectors
# ---------------------------------------------------------------------------


class RssCollector:
    """Fetch RSS feed → pick an entry (by offset) → extract images + body.

    ``entry_offset`` lets Auto Publish run one job per target platform with each
    job picking a different article from the same feed (so YouTube / Facebook /
    TikTok don't all post the same story). Offset 0 = newest entry, 1 = next,
    etc. If the feed has fewer entries than the requested offset, we fall back
    to walking from the end backwards so the job still produces something.

    ``skip_urls`` is an optional set of article URLs already crawled by other
    jobs in the same batch — even if entry_offset accidentally collides with a
    used entry, the collector walks past it to the next unused article. This is
    what guarantees each parallel job produces a *different* render instead of
    the same story rebuilt N times.
    """

    def __init__(
        self,
        max_entries: int = 12,
        entry_offset: int = 0,
        skip_urls: set[str] | None = None,
        skip_titles: set[str] | None = None,
        media_dir: str | Path | None = None,
        filters: dict[str, Any] | None = None,
    ):
        self.max_entries = max(0, int(max_entries))
        self.entry_offset = max(0, int(entry_offset))
        self.skip_urls = {
            normalize_article_url(url)
            for url in (skip_urls or set())
            if url
        }
        self.skip_titles = {
            key
            for key in (normalize_article_title_key(title) for title in (skip_titles or set()))
            if key
        }
        self.media_dir = Path(media_dir) if media_dir is not None else None
        self.filters = filters or {}
        self.article: dict[str, Any] | None = None

    def collect(self, source: str) -> list[Path]:
        try:
            import feedparser
        except ImportError:
            logger.error("feedparser not installed")
            return []

        try:
            feed = feedparser.parse(
                source,
                request_headers={"User-Agent": _USER_AGENT},
            )
        except Exception:
            logger.exception("RSS parse failed for %s", source)
            return []

        entries = list(getattr(feed, "entries", []))
        sort_mode = str(self.filters.get("sort") or "newest").strip().casefold()
        if sort_mode in {"newest", "oldest"}:
            def published_timestamp(entry: Any) -> float:
                value = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
                try:
                    return float(__import__("calendar").timegm(value)) if value else 0.0
                except (TypeError, ValueError, OverflowError):
                    return 0.0
            entries.sort(key=published_timestamp, reverse=sort_mode == "newest")
        elif sort_mode == "random":
            import random
            random.shuffle(entries)
        if self.max_entries:
            entries = entries[: self.max_entries]
        if not entries:
            logger.warning("RSS %s: no entries", source)
            return []

        if self.entry_offset >= len(entries):
            logger.info(
                "RSS %s: entry_offset=%d >= entries=%d, rotating with modulo",
                source, self.entry_offset, len(entries),
            )
        start_index = self.entry_offset % len(entries)
        if start_index:
            ordered = entries[start_index:] + entries[:start_index]
        else:
            ordered = entries

        for entry in ordered:
            raw_link = getattr(entry, "link", "") or ""
            link = normalize_article_url(raw_link)
            if not link:
                continue
            if link in self.skip_urls or raw_link in self.skip_urls:
                logger.info("RSS %s: skipping already-crawled %s", source, link[:80])
                continue
            entry_title_key = normalize_article_title_key(getattr(entry, "title", ""))
            if entry_title_key and entry_title_key in self.skip_titles:
                logger.info(
                    "RSS %s: skipping already-crawled title %s",
                    source,
                    str(getattr(entry, "title", ""))[:80],
                )
                continue

            payload = _extract_article_payload(link)
            if not payload:
                continue
            if not payload.get("title"):
                payload["title"] = getattr(entry, "title", "") or ""
            if not payload.get("summary"):
                payload["summary"] = truncate_article_text(
                    getattr(entry, "summary", "") or "",
                    500,
                )
            entry_date = getattr(entry, "published", None) or getattr(entry, "updated", None)
            if not payload.get("publish_date") and entry_date:
                payload["publish_date"] = str(entry_date)
            if not payload.get("language"):
                payload["language"] = str(getattr(entry, "language", "") or "")
            if not article_matches_filters(payload, self.filters):
                continue
            payload_title_key = normalize_article_title_key(payload.get("title"))
            if payload_title_key and payload_title_key in self.skip_titles:
                logger.info(
                    "RSS %s: skipping extracted duplicate title %s",
                    source,
                    str(payload.get("title") or "")[:80],
                )
                continue

            images = _download_images(
                payload.get("image_urls") or [],
                referer=link,
                media_dir=self.media_dir,
            )
            if not images:
                continue

            videos = _download_videos(
                payload.get("video_urls") or [],
                referer=link,
                media_dir=self.media_dir,
            )
            self.article = _article_metadata(payload, images, videos)
            logger.info(
                "RSS %s -> picked %s (%d images, %d videos)",
                source,
                payload["title"][:60],
                len(images),
                len(videos),
            )
            return images

        logger.warning("RSS %s: no entry yielded usable images", source)
        return []


class ArticleCollector:
    """Fetch a single article URL → extract images + body."""

    def __init__(self, media_dir: str | Path | None = None, filters: dict[str, Any] | None = None) -> None:
        self.media_dir = Path(media_dir) if media_dir is not None else None
        self.filters = filters or {}
        self.article: dict[str, Any] | None = None

    def collect(self, source: str, *, strict_direct: bool = False) -> list[Path]:
        source = normalize_article_url(source)
        payload = _extract_article_payload(source, strict_direct=strict_direct)
        if not payload:
            if strict_direct:
                raise ValueError(f"Không thể tải hoặc trích xuất nội dung từ URL: {source}")
            return []
        if strict_direct:
            validate_extracted_article(payload, page_url=source)
        elif not article_matches_filters(payload, self.filters):
            return []
        images = _download_images(
            payload.get("image_urls") or [],
            referer=source,
            media_dir=self.media_dir,
        )
        videos = _download_videos(
            payload.get("video_urls") or [],
            referer=source,
            media_dir=self.media_dir,
        ) if (images or strict_direct) else []
        if images or strict_direct:
            self.article = _article_metadata(payload, images, videos)
            self.article["extract_source"] = payload.get("extract_source", "")
        return images


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_collector(
    source: str,
    *,
    entry_offset: int = 0,
    skip_urls: set[str] | None = None,
    skip_titles: set[str] | None = None,
    media_dir: str | Path | None = None,
    filters: dict[str, Any] | None = None,
    max_entries: int = 12,
) -> ContentCollector:
    """Return the right collector for ``source``.

    ``entry_offset`` and ``skip_urls`` only matter for RSS feeds — together
    they let parallel Auto Publish jobs pick *different* articles from the
    same feed: ``entry_offset`` rotates the starting point and ``skip_urls``
    walks past articles other jobs already picked. YouTube / Facebook / TikTok
    don't all post the latest article anymore.
    """
    parsed = urlparse(source)
    if parsed.scheme in ("http", "https"):
        if _is_rss(source):
            return RssCollector(
                entry_offset=entry_offset,
                skip_urls=skip_urls,
                skip_titles=skip_titles,
                media_dir=media_dir,
                filters=filters,
                max_entries=max_entries,
            )
        return ArticleCollector(media_dir=media_dir, filters=filters)
    return LocalFolderCollector()
