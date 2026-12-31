"""AI-assisted web image enrichment for Auto Publish renders."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from app.core.config import OUTPUT_DIR
from app.providers.ai_base import AiProviderBase, AiRequest

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_TARGET_VISUAL_COUNT = 10
DEFAULT_MAX_WEB_IMAGES = 8
_USER_AGENT = "Mozilla/5.0 NewsFlowAI AutoPublish"
_MIN_IMAGE_BYTES = 1024
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_STOPWORDS = {
    "anh",
    "bao",
    "bai",
    "bang",
    "bi",
    "cac",
    "cho",
    "co",
    "cua",
    "cung",
    "de",
    "den",
    "dieu",
    "doi",
    "duyet",
    "duoc",
    "dung",
    "dau",
    "gi",
    "gioi",
    "ha",
    "hang",
    "hay",
    "hoan",
    "khi",
    "khoi",
    "khong",
    "la",
    "lam",
    "len",
    "mot",
    "moi",
    "nam",
    "ngay",
    "nhat",
    "noi",
    "nguoi",
    "nhung",
    "phat",
    "phe",
    "ra",
    "sau",
    "se",
    "thi",
    "the",
    "tien",
    "tin",
    "tuc",
    "tu",
    "vao",
    "ve",
    "viet",
    "trong",
    "voi",
    "xay",
}
_VISUAL_NOISE_TERMS = {
    "article",
    "daily",
    "example",
    "file",
    "generic",
    "https",
    "image",
    "img",
    "jpg",
    "jpeg",
    "latest",
    "life",
    "news",
    "photo",
    "picture",
    "stock",
    "thumbnail",
    "video",
    "vietnam",
    "web",
    "wiki",
    "wikimedia",
}
_WEAK_MATCH_TERMS = {
    "cong",
    "hon",
    "khoi",
    "trieu",
    "tuyen",
    "ty",
}
_RAIL_TERMS = {"metro", "rail", "railway", "station", "subway", "train", "urbanrail"}
_DUPLICATE_WEAK_TERMS = _RAIL_TERMS | {
    "construction",
    "hanoi",
    "hochiminh",
    "hcmc",
    "project",
    "projects",
    "saigon",
    "urban",
    "vietnam",
}
_RELATED_TERMS: dict[str, set[str]] = {
    "bong": {"football", "soccer", "club"},
    "duong": {"road", "street"},
    "ga": {"station"},
    "giao": set(),
    "hanoi": {"hanoi"},
    "pho": {"road", "street"},
    "te": {"economy", "market", "business"},
    "the": {"sport", "sports"},
    "thong": set(),
    "tphcm": {"hochiminh", "saigon", "hcmc"},
    "metro": {"rail", "railway", "train", "subway", "urbanrail"},
    "sat": {"rail", "railway", "train"},
    "tac": {"jam", "traffic", "congestion"},
    "tau": {"train", "rail", "railway", "metro"},
    "un": {"jam", "congestion", "traffic"},
    "xe": {"vehicle", "car", "traffic"},
    "yte": {"health", "hospital", "medical"},
}


@dataclass(frozen=True)
class WebImageCandidate:
    """A remote image candidate returned by a web image provider."""

    url: str
    title: str = ""
    source: str = ""


SearchImages = Callable[[str, int], list[WebImageCandidate | str]]
DownloadImage = Callable[[str], Path | None]


class WebVisualEnricher:
    """Find and download extra relevant images before video rendering."""

    def __init__(
        self,
        *,
        ai_provider: AiProviderBase | None = None,
        search_images: SearchImages | None = None,
        download_image: DownloadImage | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self._ai_provider = ai_provider
        self._search_images = search_images or self._search_web_images
        self._download_image = download_image or self._download_image_to_cache
        self._cache_dir = cache_dir or Path(OUTPUT_DIR) / "media_cache" / "auto_publish_web_visuals"

    def enrich(
        self,
        *,
        article: dict[str, Any],
        current_count: int,
        settings: dict[str, Any],
    ) -> list[Path]:
        """Return downloaded web images needed to reach the visual target."""
        if not _enabled(settings):
            return []
        needed = _target_visual_count(settings) - max(0, int(current_count))
        if needed <= 0:
            return []
        needed = min(needed, _max_web_images(settings))
        if needed <= 0:
            return []

        queries = self._build_queries(article)
        downloaded: list[Path] = []
        seen_urls: set[str] = set()
        accepted_signatures: list[set[str]] = []
        subject_terms = _subject_terms(article)
        headline_terms = _headline_terms(article)
        for query in queries:
            query_terms = _expanded_terms(query)
            try:
                candidates = self._search_images(query, max(needed * 3, 6))
            except Exception as exc:
                logger.warning("Auto Publish web image search failed for %r: %s", query, exc)
                continue
            for candidate in candidates:
                url = candidate.url if isinstance(candidate, WebImageCandidate) else str(candidate)
                url = url.strip()
                if not url or url in seen_urls:
                    continue
                if not _candidate_matches(
                    candidate,
                    url,
                    subject_terms,
                    query_terms,
                    headline_terms,
                ):
                    logger.info("Skipping unrelated web visual candidate: %s", url[:80])
                    continue
                signature = _duplicate_signature(candidate, url)
                if signature and any(len(signature & prior) >= 2 for prior in accepted_signatures):
                    logger.info("Skipping near-duplicate web visual candidate: %s", url[:80])
                    continue
                seen_urls.add(url)
                path = self._download_image(url)
                if path is None:
                    continue
                downloaded.append(path)
                if signature:
                    accepted_signatures.append(signature)
                if len(downloaded) >= needed:
                    logger.info("Auto Publish web visual enrichment added %d image(s)", len(downloaded))
                    return downloaded

        if downloaded:
            logger.info("Auto Publish web visual enrichment added %d image(s)", len(downloaded))
        return downloaded

    def _build_queries(self, article: dict[str, Any]) -> list[str]:
        ai_queries = self._ai_queries(article)
        fallback_queries = _fallback_queries(article)
        return _dedupe_texts([*ai_queries, *fallback_queries])[:4]

    def _ai_queries(self, article: dict[str, Any]) -> list[str]:
        if self._ai_provider is None:
            return []
        title = str(article.get("title") or "").strip()
        category = str(article.get("category") or article.get("source_category") or "").strip()
        content = _article_excerpt(article)
        prompt = (
            "Return ONLY JSON for web image search.\n"
            'Schema: {"queries":["short concrete image search query", "..."]}\n'
            "Create 2-4 search queries that match the article title and content. "
            "Prefer real-world, photographable subjects. Keep location words like "
            "Hà Nội, TPHCM, Việt Nam when relevant. Avoid generic words like news, "
            "article, concept, idea, logo, watermark.\n\n"
            f"Title: {title}\nCategory: {category}\nContent: {content}"
        )
        try:
            response = self._ai_provider.generate(
                AiRequest(
                    prompt=prompt,
                    system="You create concise web image search queries for news videos.",
                    temperature=0.2,
                    max_tokens=500,
                )
            )
        except Exception as exc:
            logger.warning("Auto Publish AI visual query build failed: %s", exc)
            return []
        return _extract_queries(response.text)

    def _search_web_images(self, query: str, limit: int) -> list[WebImageCandidate]:
        candidates: list[WebImageCandidate] = []
        for provider_name, search in (
            ("DDGS", _search_ddgs),
            ("Openverse", _search_openverse),
            ("Wikimedia", _search_wikimedia),
        ):
            if len(candidates) >= limit:
                break
            try:
                candidates.extend(search(query, limit - len(candidates)))
            except Exception as exc:
                logger.warning("%s image search failed for %r: %s", provider_name, query, exc)
        return _dedupe_candidates(candidates)[:limit]

    def _download_image_to_cache(self, url: str) -> Path | None:
        try:
            import requests
        except ImportError:
            logger.error("requests not installed - cannot download web images")
            return None

        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"}:
            return None
        suffix = Path(parsed.path).suffix.lower()
        if suffix and suffix not in IMAGE_EXTENSIONS:
            suffix = ".jpg"
        if not suffix:
            suffix = ".jpg"

        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._cache_dir / f"web_{digest}{suffix}"
        if target.exists() and target.stat().st_size >= _MIN_IMAGE_BYTES:
            return target

        try:
            response = requests.get(
                url,
                headers={"User-Agent": _USER_AGENT},
                timeout=20,
                stream=True,
            )
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if content_type and "image" not in content_type:
                return None
            data = response.content
        except Exception as exc:
            logger.warning("Failed to download web image %s: %s", url[:80], exc)
            return None
        if len(data) < _MIN_IMAGE_BYTES or len(data) > _MAX_IMAGE_BYTES:
            return None
        target.write_bytes(data)
        return target


def _enabled(settings: dict[str, Any]) -> bool:
    if any(bool(settings.get(key)) for key in ("web_visual_search", "auto_add_web_images")):
        return True
    if "use_stock_images" in settings:
        return bool(settings.get("use_stock_images"))
    return True


def _target_visual_count(settings: dict[str, Any]) -> int:
    for key in ("target_visual_count", "min_visual_count", "target_visuals"):
        raw = settings.get(key)
        if raw is None:
            continue
        try:
            return max(1, int(float(raw)))
        except (TypeError, ValueError):
            continue
    return DEFAULT_TARGET_VISUAL_COUNT


def _max_web_images(settings: dict[str, Any]) -> int:
    raw = settings.get("max_web_images")
    if raw is None:
        return DEFAULT_MAX_WEB_IMAGES
    try:
        return max(0, int(float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WEB_IMAGES


def _article_excerpt(article: dict[str, Any], limit: int = 1200) -> str:
    parts: list[str] = []
    for key in ("summary", "description", "body", "content"):
        raw = article.get(key)
        if isinstance(raw, str) and raw.strip():
            parts.append(raw.strip())
    text = " ".join(" ".join(parts).split())
    return text[:limit].rsplit(" ", 1)[0] if len(text) > limit else text


def _extract_queries(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    candidates = [raw]
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        candidates.insert(0, match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        queries = data.get("queries") if isinstance(data, dict) else data
        if isinstance(queries, list):
            return _dedupe_texts(str(item) for item in queries if str(item).strip())
    lines = re.split(r"[\n;]+", raw)
    return _dedupe_texts(line.strip(" -0123456789.") for line in lines if line.strip())[:4]


def _fallback_queries(article: dict[str, Any]) -> list[str]:
    values: list[str] = []
    values.extend(_semantic_fallback_queries(article))
    for key in ("title", "category", "source_category"):
        raw = article.get(key)
        if isinstance(raw, str) and raw.strip():
            values.append(_compact_query(raw))
    keywords = article.get("keywords") or article.get("tags")
    if isinstance(keywords, list):
        values.append(_compact_query(" ".join(str(item) for item in keywords[:5])))
    elif isinstance(keywords, str):
        values.append(_compact_query(keywords))
    return _dedupe_texts(values)

def _semantic_fallback_queries(article: dict[str, Any]) -> list[str]:
    terms = _subject_terms(article) | _headline_terms(article)
    queries: list[str] = []
    if "hanoi" in terms and terms & _RAIL_TERMS:
        queries.extend(
            [
                "Hanoi metro railway construction",
                "Hanoi urban railway station",
                "Hanoi metro train station",
            ]
        )
    elif terms & _RAIL_TERMS:
        queries.extend(["metro railway construction", "urban railway station"])
    if "hanoi" in terms and terms & {"traffic", "jam", "congestion", "road", "street"}:
        queries.append("Hanoi traffic road urban transport")
    if "tphcm" in terms and terms & {"traffic", "jam", "congestion", "road", "street"}:
        queries.append("Ho Chi Minh City traffic road")
    if terms & {"diabetes", "insulin", "glucose", "teplizumab"}:
        if "teplizumab" in terms:
            queries.append("teplizumab type 1 diabetes drug")
        queries.extend(
            [
                "type 1 diabetes insulin injection",
                "blood glucose diabetes test",
            ]
        )
    return queries


def _compact_query(value: str, max_words: int = 8) -> str:
    words: list[str] = []
    seen: set[str] = set()
    for raw in _WORD_RE.findall(_fold(value)):
        if len(raw) < 2 or raw in _STOPWORDS or raw in seen:
            continue
        seen.add(raw)
        words.append(raw)
        if len(words) >= max_words:
            break
    return " ".join(words)


def _candidate_matches(
    candidate: WebImageCandidate | str,
    url: str,
    subject_terms: set[str],
    query_terms: set[str],
    headline_terms: set[str] | None = None,
) -> bool:
    if not subject_terms and not query_terms:
        return True
    title = candidate.title if isinstance(candidate, WebImageCandidate) else ""
    source = candidate.source if isinstance(candidate, WebImageCandidate) else ""
    candidate_terms = _content_terms(" ".join((url, title, source)))
    if not candidate_terms:
        return False
    subject_core = _drop_visual_noise(subject_terms)
    query_core = _drop_visual_noise(query_terms)
    headline_core = _drop_visual_noise(headline_terms or set()) or subject_core
    required_group = _required_anchor_group(headline_core | query_core)
    if required_group and not (candidate_terms & required_group):
        return False
    headline_overlap = candidate_terms & headline_core
    query_overlap = candidate_terms & query_core
    subject_overlap = candidate_terms & subject_core
    if headline_core:
        if len(headline_overlap) >= 2:
            return True
        if headline_overlap and len(query_overlap) >= 2:
            return True
        return len(subject_overlap) >= 3 and bool(headline_overlap or query_overlap)
    return len(query_overlap or subject_overlap) >= 2

def _required_anchor_group(terms: set[str]) -> set[str]:
    if terms & _RAIL_TERMS:
        return _RAIL_TERMS
    return set()

def _headline_terms(article: dict[str, Any]) -> set[str]:
    parts: list[str] = []
    for key in ("title", "category", "source_category"):
        raw = article.get(key)
        if isinstance(raw, str):
            parts.append(raw)
    keywords = article.get("keywords") or article.get("tags")
    if isinstance(keywords, list):
        parts.extend(str(item) for item in keywords[:5])
    elif isinstance(keywords, str):
        parts.append(keywords)
    return _expanded_terms(" ".join(parts))


def _subject_terms(article: dict[str, Any]) -> set[str]:
    parts: list[str] = []
    for key in (
        "title",
        "category",
        "source_category",
        "summary",
        "description",
        "body",
        "content",
    ):
        raw = article.get(key)
        if isinstance(raw, str):
            parts.append(raw)
    keywords = article.get("keywords") or article.get("tags")
    if isinstance(keywords, list):
        parts.extend(str(item) for item in keywords)
    elif isinstance(keywords, str):
        parts.append(keywords)
    return _expanded_terms(" ".join(parts))


def _expanded_terms(value: str) -> set[str]:
    folded = _fold(value)
    terms = {
        token
        for token in _WORD_RE.findall(folded)
        if len(token) >= 2 and token not in _STOPWORDS
    }
    compact = re.sub(r"[^a-z0-9]+", "", folded)
    if "ha noi" in folded or "hanoi" in compact:
        terms.add("hanoi")
    if "tp hcm" in folded or "tphcm" in compact or "ho chi minh" in folded:
        terms.update({"tphcm", "hochiminh", "saigon", "hcmc"})
    for term in list(terms):
        terms.update(_RELATED_TERMS.get(term, set()))
    if "giao thong" in folded:
        terms.update({"traffic", "transport", "road"})
    if "duong sat" in folded or "duong sat do thi" in folded:
        terms.update(_RAIL_TERMS)
    if "tieu duong" in folded or "diabetes" in folded:
        terms.update({"diabetes", "insulin", "glucose", "medical"})
        if "type 1" in folded or "type1" in folded:
            terms.update({"type1", "pancreas"})
        terms.discard("road")
        terms.discard("street")
    if "teplizumab" in folded or "tzield" in folded:
        terms.update({"teplizumab", "tzield", "diabetes", "medicine", "medical"})
    if {"un", "tac"} & terms:
        terms.update({"traffic", "jam", "congestion"})
    return terms

def _content_terms(value: str) -> set[str]:
    return _drop_visual_noise(_expanded_terms(value))

def _duplicate_signature(candidate: WebImageCandidate | str, url: str) -> set[str]:
    title = candidate.title if isinstance(candidate, WebImageCandidate) else ""
    source = candidate.source if isinstance(candidate, WebImageCandidate) else ""
    terms = _content_terms(" ".join((url, title, source)))
    return {term for term in terms if term not in _DUPLICATE_WEAK_TERMS}

def _drop_visual_noise(terms: set[str]) -> set[str]:
    return {
        term
        for term in terms
        if term not in _VISUAL_NOISE_TERMS and term not in _WEAK_MATCH_TERMS
    }


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.casefold().replace("đ", "d")


def _make_ddgs_provider() -> Any:
    from app_newsflow_legacy.services.providers.imagesearch_provider import (
        DDGSImageSearchProvider,
    )

    return DDGSImageSearchProvider()

def _search_ddgs(query: str, limit: int) -> list[WebImageCandidate]:
    """Search real web images with DDGS before falling back to stock APIs."""
    if not str(query or "").strip():
        return []
    try:
        provider = _make_ddgs_provider()
        rows = _run_async_sync(provider.search(query, limit=max(1, int(limit))))
    except Exception as exc:
        logger.warning("DDGS image search failed for %r: %s", query, exc)
        return []

    candidates: list[WebImageCandidate] = []
    for row in rows:
        url = str(getattr(row, "url", "") or "").strip()
        if not url:
            continue
        title = str(getattr(row, "title", "") or "")
        tags = getattr(row, "tags", None)
        if not title and isinstance(tags, list):
            title = " ".join(str(tag) for tag in tags)
        source = str(getattr(row, "source", "") or "ddgs")
        candidates.append(WebImageCandidate(url=url, title=title, source=source))
    return candidates

def _run_async_sync(awaitable: Any) -> Any:
    """Run an async provider from Auto Publish's synchronous render path."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)

    result: dict[str, Any] = {}

    def runner() -> None:
        try:
            result["value"] = asyncio.run(awaitable)
        except BaseException as exc:  # pragma: no cover - re-raised below.
            result["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result.get("value")

def _search_openverse(query: str, limit: int) -> list[WebImageCandidate]:
    try:
        import requests
    except ImportError:
        return []
    try:
        response = requests.get(
            "https://api.openverse.org/v1/images/",
            params={"q": query, "page_size": max(1, min(int(limit), 20))},
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        logger.warning("Openverse image search failed for %r: %s", query, exc)
        return []
    rows = payload.get("results", []) if isinstance(payload, dict) else []
    candidates: list[WebImageCandidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get("url") or row.get("thumbnail")
        if isinstance(url, str) and url.strip():
            candidates.append(
                WebImageCandidate(
                    url=url.strip(),
                    title=str(row.get("title") or ""),
                    source="openverse",
                )
            )
    return candidates


def _search_wikimedia(query: str, limit: int) -> list[WebImageCandidate]:
    try:
        import requests
    except ImportError:
        return []
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": str(max(1, min(int(limit), 20))),
        "prop": "imageinfo",
        "iiprop": "url|mime",
        "iiurlwidth": "1200",
    }
    try:
        response = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params=params,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        logger.warning("Wikimedia image search failed for %r: %s", query, exc)
        return []
    pages = payload.get("query", {}).get("pages", {}) if isinstance(payload, dict) else {}
    candidates: list[WebImageCandidate] = []
    for row in pages.values() if isinstance(pages, dict) else []:
        if not isinstance(row, dict):
            continue
        infos = row.get("imageinfo")
        if not isinstance(infos, list) or not infos:
            continue
        info = infos[0]
        if not isinstance(info, dict):
            continue
        mime = info.get("mime")
        if isinstance(mime, str) and not mime.startswith("image/"):
            continue
        url = info.get("thumburl") or info.get("url")
        if isinstance(url, str) and url.strip():
            candidates.append(
                WebImageCandidate(
                    url=url.strip(),
                    title=str(row.get("title") or ""),
                    source="wikimedia",
                )
            )
    return candidates


def _dedupe_texts(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = " ".join(str(value or "").split())
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _dedupe_candidates(candidates: list[WebImageCandidate]) -> list[WebImageCandidate]:
    out: list[WebImageCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.url.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(candidate)
    return out
