"""Major-Media Editorial Radar & Fast-Cut Short Video Preset.

Models how top Vietnamese short-form newsrooms (TheAnh28, VTV24, VnExpress Shorts)
discover breaking viral stories and pace vertical 9:16 news clips:
  1. Multi-outlet RSS scan with freshness decay (<2h / <6h / <12h).
  2. Cross-outlet corroboration (2+ newspapers reporting the same event).
  3. Concrete impact / curiosity-gap / numerical / entity scoring.
  4. Strict single-story filter (rejects multi-event roundups & clickbait filler).
  5. Fast-cut editing profile (2.5s visual cuts, +8% voice pace, tight 0.18s pauses,
     high-contrast word highlight subtitles, editorial crimson accent).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import feedparser
import httpx

logger = logging.getLogger(__name__)

# Stable Vietnamese major-media RSS feeds
MAJOR_VN_RSS_FEEDS: dict[str, str] = {
    "VnExpress": "https://vnexpress.net/rss/tin-moi-nhat.rss",
    "Dân Trí": "https://dantri.com.vn/rss/home.rss",
    "Tuổi Trẻ": "https://tuoitre.vn/rss/tin-moi-nhat.rss",
    "Thanh Niên": "https://thanhnien.vn/rss/home.rss",
    "Vietnamnet": "https://vietnamnet.vn/rss/thoi-su.rss",
    "Kênh 14": "https://kenh14.vn/rss/home.rss",
    "Tiền Phong": "https://tienphong.vn/rss/home.rss",
    "Người Lao Động": "https://nld.com.vn/rss/home.rss",
    "Soha": "https://soha.vn/rss/home.rss",
}

# Editing preset modeled after TheAnh28 / VTV24 / VnExpress Shorts
MAJOR_MEDIA_EDITING_PRESET: dict[str, Any] = {
    "preset_name": "Major Media Fast-Cut (VTV24 / TheAnh28)",
    "width": 720,
    "height": 1280,
    "fps": 30,
    "scene_cut_seconds": 2.5,
    "image_per_segment": 2.5,
    "ken_burns": True,
    "image_motion_enabled": True,
    "image_motion_style": "slide",
    "image_fit_mode": "fit_blur",
    "blur_background": True,
    "zoom_intensity": "gentle",
    "transition": "fade",
    "transition_duration": 0.25,
    "voice_speed": 108,
    "sentence_pause": 0.18,
    "subtitle_enabled": True,
    "subtitle_size": 46,
    "subtitle_color": "#FFFFFF",
    "subtitle_highlight_current_word": True,
    "subtitle_highlight_color": "#FFD60A",
    "karaoke_captions": True,
    "progress_bar": True,
    "branded_overlay_enabled": True,
    "branded_overlay_label": "TIN NÓNG 24H",
    "branded_overlay_color": "#C02746",
    "banner_color": "#C02746",
    "branded_overlay_date_badge": True,
    "duck_music": True,
    "bgm_volume": 0.14,
    "target_seconds": 40,
}

# Reject multi-story roundups (strict single-article policy)
_ROUNDUP_PATTERNS: tuple[str, ...] = (
    "điểm tin",
    "tin vắn",
    "tổng hợp tin",
    "bản tin sáng",
    "bản tin tối",
    "bản tin trưa",
    "tin tức 24h",
    "tin nổi bật ngày",
    "tin nóng trong ngày",
    "lịch thi đấu",
    "kết quả xổ số",
    "dự báo thời tiết ngày",
    "tử vi ngày",
    "giá vàng hôm nay",
)

# Penalize dry bureaucratic / administrative / conference articles that perform poorly on Shorts/TikTok
_DRY_BUREAUCRATIC_PATTERNS: tuple[str, ...] = (
    "hướng dẫn gì",
    "công văn",
    "hội nghị",
    "tọa đàm",
    "dự thảo",
    "tham luận",
    "chỉ đạo",
    "đại hội",
    "kỳ họp",
    "tiếp đoàn",
    "lễ kỷ niệm",
    "tổng kết năm",
    "ban chấp hành",
    "nghị quyết",
    "hiệp định",
    "biên bản ghi nhớ",
)

_HIGH_IMPACT_SIGNALS: tuple[str, ...] = (
    "bắt giữ",
    "khởi tố",
    "tạm giam",
    "bị phạt",
    "phạt nguội",
    "lừa đảo",
    "cảnh báo",
    "khẩn cấp",
    "bất ngờ",
    "chấn động",
    "kỷ lục",
    "lần đầu",
    "chính thức",
    "cấm",
    "thu hồi",
    "nguy cơ",
    "sốc",
    "tranh cãi",
    "tỷ đồng",
    "triệu đồng",
    "nghìn tỷ",
    "bão",
    "cháy",
    "tai nạn",
    "giải cứu",
    "trí tuệ nhân tạo",
    "iphone",
    "apple",
    "google",
    "tesla",
    "ô tô",
    "xe máy",
    "ngân hàng",
    "lãi suất",
    "tiền lương",
    "học sinh",
    "bác sĩ",
    "công an",
    "csgt",
)

_NUMBER_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:tỷ|triệu|nghìn|ngàn|%|người|tuổi|năm|ngày|giờ|km|usd|\$|đồng|vụ|xe)\b",
    re.IGNORECASE,
)
_IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WORD_RE = re.compile(r"[a-zA-Z0-9À-ỹ]{3,}", re.UNICODE)
_STOPWORDS = {
    "trong", "ngoài", "những", "được", "không", "người", "thành", "trước",
    "nhiều", "cùng", "theo", "ngày", "tháng", "đang", "khiến", "giữa",
    "tại", "với", "cho", "của", "các", "một", "này", "sau", "về", "đến",
    "từ", "vào", "lại", "phải", "hơn", "nhưng", "cũng", "vừa", "mới",
}


@dataclass
class RankedArticle:
    title: str
    url: str
    source: str
    summary: str
    image_url: str
    published_at: str
    age_hours: float | None
    viral_score: int
    corroborated_by: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_html(raw: str) -> str:
    clean = _HTML_TAG_RE.sub(" ", str(raw or ""))
    return re.sub(r"\s+", " ", clean).strip()


def _extract_image_from_entry(entry: Any) -> str:
    for media in getattr(entry, "media_content", []) or []:
        url = str(media.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            return url
    for thumb in getattr(entry, "media_thumbnail", []) or []:
        url = str(thumb.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            return url
    for enc in getattr(entry, "enclosures", []) or []:
        url = str(enc.get("href") or enc.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            return url
    raw_summary = str(getattr(entry, "summary", "") or getattr(entry, "description", "") or "")
    match = _IMG_SRC_RE.search(raw_summary)
    if match:
        url = match.group(1).strip()
        if url.startswith(("http://", "https://")):
            return url
    return ""


def _parse_published(entry: Any) -> tuple[str, float | None]:
    raw = str(getattr(entry, "published", "") or getattr(entry, "updated", "") or "").strip()
    if not raw:
        return "", None
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600.0)
        return dt.astimezone(timezone.utc).isoformat(), round(age, 2)
    except Exception:
        return raw, None


def _title_tokens(title: str) -> set[str]:
    norm = unicodedata.normalize("NFKC", title).casefold()
    return {tok for tok in _WORD_RE.findall(norm) if tok not in _STOPWORDS}


def _fetch_single_feed(source_name: str, rss_url: str, max_per_feed: int = 12) -> list[dict[str, Any]]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
        )
    }
    try:
        resp = httpx.get(rss_url, headers=headers, timeout=12.0, follow_redirects=True)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
    except Exception as exc:
        logger.debug("Radar feed failed (%s): %s", source_name, exc)
        return []

    items: list[dict[str, Any]] = []
    for entry in (parsed.entries or [])[:max_per_feed]:
        title = _strip_html(getattr(entry, "title", ""))
        link = str(getattr(entry, "link", "") or "").strip()
        if not title or not link or urlparse(link).scheme not in {"http", "https"}:
            continue
        low_title = title.casefold()
        if any(pat in low_title for pat in _ROUNDUP_PATTERNS):
            continue
        summary = _strip_html(getattr(entry, "summary", "") or getattr(entry, "description", ""))
        pub_iso, age_hours = _parse_published(entry)
        if age_hours is not None and age_hours > 48:
            continue
        items.append(
            {
                "title": title,
                "url": link,
                "source": source_name,
                "summary": summary[:320],
                "image_url": _extract_image_from_entry(entry),
                "published_at": pub_iso,
                "age_hours": age_hours,
                "tokens": _title_tokens(title),
            }
        )
    return items


def scan_trending_articles(
    *,
    feeds: dict[str, str] | None = None,
    limit: int = 20,
    max_per_feed: int = 10,
    priority_keywords: list[str] | None = None,
    nearby_keywords: list[str] | None = None,
) -> list[RankedArticle]:
    """Scan major VN news RSS feeds concurrently and rank using Major-Media Viral Radar."""
    active_feeds = feeds or MAJOR_VN_RSS_FEEDS
    raw_items: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(active_feeds)))) as pool:
        futures = {
            pool.submit(_fetch_single_feed, name, url, max_per_feed): name
            for name, url in active_feeds.items()
        }
        for fut in as_completed(futures):
            raw_items.extend(fut.result() or [])

    # Deduplicate by exact URL
    seen_urls: set[str] = set()
    items: list[dict[str, Any]] = []
    for item in raw_items:
        if item["url"] in seen_urls:
            continue
        seen_urls.add(item["url"])
        items.append(item)

    # Cross-outlet corroboration: detect same event covered by 2+ outlets
    ranked: list[RankedArticle] = []
    for idx, item in enumerate(items):
        score = 40
        reasons: list[str] = []
        corroborated: list[str] = []

        age = item["age_hours"]
        if age is not None:
            if age <= 2.0:
                score += 22
                reasons.append(f"Tin nóng {age:.1f}h")
            elif age <= 6.0:
                score += 15
                reasons.append(f"Mới {age:.1f}h")
            elif age <= 12.0:
                score += 8
                reasons.append(f"Trong 12h")
            else:
                score += 3

        toks = item["tokens"]
        if len(toks) >= 4:
            other_sources: set[str] = set()
            for j, other in enumerate(items):
                if j == idx or other["source"] == item["source"]:
                    continue
                overlap = len(toks & other["tokens"])
                union = len(toks | other["tokens"])
                if overlap >= 4 or (union > 0 and overlap / union >= 0.38):
                    other_sources.add(other["source"])
            if other_sources:
                corroborated = sorted(other_sources)
                bonus = min(24, 12 * len(corroborated))
                score += bonus
                reasons.append(f"Đa báo đưa tin (+{len(corroborated)} báo)")

        haystack = f"{item['title']} {item['summary']}".casefold()
        if priority_keywords:
            matched_pri = [kw for kw in priority_keywords if kw.casefold() in haystack]
            if matched_pri:
                score += 45
                reasons.insert(0, f"Ưu tiên khu vực: {matched_pri[0]}")
            elif nearby_keywords:
                matched_near = [kw for kw in nearby_keywords if kw.casefold() in haystack]
                if matched_near:
                    score += 25
                    reasons.insert(0, f"Lân cận: {matched_near[0]}")
        matched_signals = [kw for kw in _HIGH_IMPACT_SIGNALS if kw in haystack]
        if matched_signals:
            sig_bonus = min(18, 6 * len(matched_signals))
            score += sig_bonus
            reasons.append("Tín hiệu viral: " + ", ".join(matched_signals[:3]))

        if _NUMBER_RE.search(item["title"]):
            score += 9
            reasons.append("Có số liệu/mốc cụ thể")
        elif _NUMBER_RE.search(item["summary"]):
            score += 4

        if item["image_url"]:
            score += 7
            reasons.append("Có ảnh gốc")

        if 36 <= len(item["title"]) <= 110:
            score += 4

        if any(pat in haystack for pat in _DRY_BUREAUCRATIC_PATTERNS):
            score = max(10, score - 34)
            reasons.append("Giảm điểm: tin hành chính khô")

        ranked.append(
            RankedArticle(
                title=item["title"],
                url=item["url"],
                source=item["source"],
                summary=item["summary"],
                image_url=item["image_url"],
                published_at=item["published_at"],
                age_hours=age,
                viral_score=min(100, score),
                corroborated_by=corroborated,
                reasons=reasons,
            )
        )

    ranked.sort(
        key=lambda a: (
            a.viral_score,
            len(a.corroborated_by),
            1 if a.image_url else 0,
            -(a.age_hours if a.age_hours is not None else 99.0),
        ),
        reverse=True,
    )

    # Keep only 1 best version per corroborated story cluster so the list stays diverse
    diverse: list[RankedArticle] = []
    chosen_token_sets: list[set[str]] = []
    for art in ranked:
        toks = _title_tokens(art.title)
        if any(len(toks & prev) >= 5 for prev in chosen_token_sets):
            continue
        chosen_token_sets.append(toks)
        diverse.append(art)
        if len(diverse) >= limit:
            break

    return diverse
