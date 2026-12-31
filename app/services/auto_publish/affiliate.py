"""Affiliate-link helpers for Auto Publish.

The settings dialog accepts CSV copied/exported from Shopee affiliate reports.
This module keeps parsing and comment formatting outside the UI so the pipeline
can use the same normalized payload at publish time.
"""

from __future__ import annotations

import csv
import io
import random
import re
import unicodedata
from collections.abc import Iterable
from typing import Any

DEFAULT_AFFILIATE_COMMENT_TEMPLATE = (
    "Ủng hộ admin bằng cách bấm vào link hoặc mua hàng qua liên kết này ạ:\n{link}"
)
DEFAULT_AFFILIATE_COMMENT_TEMPLATES = [
    "Mình để link tham khảo {name} ở đây, ai cần có thể xem thêm: {link}",
    "Bạn nào đang tìm {name} có thể xem thông tin và đánh giá tại đây: {link}",
    "Link {name} mình đã tìm sẵn cho mọi người: {link}",
    "Ai quan tâm {name} thì xem chi tiết sản phẩm ở link này nhé: {link}",
    "Mọi người có thể tham khảo giá và đánh giá của {name} tại đây: {link}",
    "Mình ghim link {name} để bạn nào cần thì tiện xem: {link}",
    "Thông tin đầy đủ về {name} có trong link này nha: {link}",
    "Bạn nào muốn xem thêm hình ảnh và nhận xét về {name}: {link}",
    "Đây là link tham khảo {name}, mọi người cân nhắc trước khi mua nhé: {link}",
    "Mình để {name} ở đây cho ai đang cần tìm: {link}",
]
DEFAULT_DONATE_COMMENT_TEMPLATES = [
    "Làm video đều đều hơi đói quá ạ, ai thấy hữu ích thì ủng hộ admin ly cà phê nha: {donate_link}",
    "Nếu video giúp bạn cập nhật tin nhanh hơn, ủng hộ admin chút động lực ở đây nha: {donate_link}",
]
DEFAULT_AFFILIATE_METADATA_TEMPLATE = "Ủng hộ admin qua link Shopee này ạ: {link}"
DEFAULT_DONATE_METADATA_TEMPLATE = "Ủng hộ admin tại đây ạ: {donate_link}"

_URL_RE = re.compile(r"https?://[^\s,\"']+", re.IGNORECASE)


def _norm_header(value: Any) -> str:
    text = str(value or "").strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", text)
    no_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", no_marks).strip()


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _first_url(value: Any) -> str:
    match = _URL_RE.search(str(value or ""))
    return match.group(0).rstrip(".,);]") if match else ""


def _field(row: dict[str, Any], names: Iterable[str]) -> str:
    wanted = {_norm_header(name) for name in names}
    for key, value in row.items():
        if _norm_header(key) in wanted:
            return _clean(value)
    return ""


def _link_fields(row: dict[str, Any]) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    for key, value in row.items():
        header = _norm_header(key)
        if not any(token in header for token in ("link", "url", "lien ket")):
            continue
        url = _first_url(value)
        if url:
            links.append((header, url))
    return links


def _choose_comment_url(row: dict[str, Any]) -> tuple[str, str]:
    """Return ``(comment_url, product_url)`` from a Shopee affiliate row."""
    links = _link_fields(row)
    if not links:
        return "", ""

    product_url = ""
    for header, url in links:
        if (
            "san pham" in header
            or "product" in header
            or "goc" in header
            or "origin" in header
            or "original" in header
        ):
            product_url = url
            break

    for header, url in links:
        if (
            "chuyen doi" in header
            or "converted" in header
            or "conversion" in header
            or "uu dai" in header
            or "short" in header
            or "affiliate" in header
            or "offer" in header
            or "s shopee" in url.lower()
        ):
            return url, product_url

    # Shopee exports usually put "Link ưu đãi" after "Link sản phẩm"; prefer
    # the last URL column when the header is not recognized.
    return links[-1][1], product_url or links[0][1]


def _row_to_item(row: dict[str, Any]) -> dict[str, Any] | None:
    url, product_url = _choose_comment_url(row)
    if not url:
        return None
    if "shopee." not in url.lower():
        return None

    item = {
        "enabled": True,
        "product_id": _field(row, ("Mã sản phẩm", "ma san pham", "product id", "id")),
        "name": _field(row, ("Tên sản phẩm", "ten san pham", "product name", "name")),
        "price": _field(row, ("Giá", "gia", "price")),
        "revenue": _field(row, ("Doanh thu", "doanh thu", "revenue")),
        "shop": _field(row, ("Tên cửa hàng", "ten cua hang", "shop", "shop name")),
        "commission_rate": _field(row, ("Tỉ lệ hoa hồng", "Ti le hoa hong", "commission rate")),
        "commission": _field(row, ("Hoa hồng", "hoa hong", "commission")),
        "product_url": product_url,
        "url": url,
    }
    return {key: value for key, value in item.items() if value not in ("", None)}


def _raw_link_rows(raw: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in str(raw or "").splitlines():
        url = _first_url(line)
        if url and "shopee." in url.lower():
            rows.append({"Link ưu đãi": url, "Tên sản phẩm": line.replace(url, "").strip(" ,-")})
    return rows


def parse_shopee_affiliate_text(text: str) -> list[dict[str, Any]]:
    """Parse Shopee affiliate CSV/text into normalized link rows.

    The parser accepts normal CSV with quoted commas and falls back to scanning
    raw lines for URLs when the pasted text has no header.
    """
    raw = str(text or "").strip("\ufeff\r\n ")
    if not raw:
        return []

    rows: list[dict[str, Any]] = []
    try:
        reader = csv.DictReader(io.StringIO(raw))
        if reader.fieldnames:
            rows = [dict(row) for row in reader if any(str(v or "").strip() for v in row.values())]
    except csv.Error:
        rows = []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def append_rows(candidate_rows: list[dict[str, Any]]) -> None:
        for row in candidate_rows:
            item = _row_to_item(row)
            if not item:
                continue
            key = str(item["url"]).lower()
            if key in seen:
                continue
            seen.add(key)
            items.append(item)

    append_rows(rows)
    if not items:
        append_rows(_raw_link_rows(raw))
    return items


def enabled_affiliate_items(config: dict[str, Any] | None) -> list[dict[str, Any]]:
    cfg = dict(config or {})
    raw_items = cfg.get("items") or cfg.get("links") or []
    items: list[dict[str, Any]] = []
    if isinstance(raw_items, str):
        raw_items = parse_shopee_affiliate_text(raw_items)
    if not isinstance(raw_items, list):
        return []
    seen: set[str] = set()
    for raw in raw_items:
        item = dict(raw) if isinstance(raw, dict) else {"url": str(raw or "").strip()}
        url = _first_url(item.get("url") or item.get("link"))
        if not url or "shopee." not in url.lower():
            continue
        if item.get("enabled", True) is False:
            continue
        key = url.lower()
        if key in seen:
            continue
        seen.add(key)
        item["url"] = url
        item.setdefault("enabled", True)
        items.append(item)
    return items


def select_affiliate_comment_items(
    config: dict[str, Any] | None,
    *,
    sampler: Any | None = None,
) -> list[dict[str, Any]]:
    """Select unique enabled product rows for one published post."""
    cfg = dict(config or {})
    items = enabled_affiliate_items(cfg)
    if not items:
        return []
    try:
        requested_count = int(cfg.get("comment_count", 1))
    except (TypeError, ValueError):
        requested_count = 1
    count = min(max(requested_count, 1), 20, len(items))
    sample = sampler or random.sample
    return list(sample(items, count))


def build_affiliate_comment(item: dict[str, Any], template: str | None = None) -> str:
    """Build the comment text for one affiliate item."""
    link = _first_url(item.get("url") or item.get("link"))
    if not link:
        return ""
    product_name = _clean(item.get("name")) or "sản phẩm này"
    text = str(
        item.get("comment_template")
        or item.get("comment")
        or template
        or DEFAULT_AFFILIATE_COMMENT_TEMPLATE
    )
    if "{link}" not in text:
        text = f"{text.rstrip()}\n{{link}}"
    try:
        comment = text.format(link=link, name=product_name)
    except Exception:
        comment = DEFAULT_AFFILIATE_COMMENT_TEMPLATE.format(link=link, name=product_name)
    first_link = comment.find(link)
    if first_link >= 0:
        tail_start = first_link + len(link)
        comment = comment[:tail_start] + comment[tail_start:].replace(link, "")
    return _clean(comment)


def _platform_key(value: str) -> str:
    text = str(value or "").strip().lower()
    if text in {"facebook-reels", "facebook_reels", "fb"}:
        return "facebook"
    if text in {"yt", "youtube-shorts"}:
        return "youtube"
    return text or "youtube"


def promo_placement_enabled(
    config: dict[str, Any] | None,
    platform: str,
    field: str,
    *,
    default: bool = False,
) -> bool:
    """Return whether a promo type is enabled for a platform metadata field."""
    cfg = dict(config or {})
    placements = cfg.get("placements")
    if not isinstance(placements, dict):
        return bool(default)
    platform_cfg = placements.get(_platform_key(platform))
    if not isinstance(platform_cfg, dict):
        return bool(default)
    if field not in platform_cfg:
        return bool(default)
    return bool(platform_cfg.get(field))


def build_affiliate_metadata_text(
    item: dict[str, Any],
    template: str | None = None,
) -> str:
    """Build the short Shopee text used in title/description metadata."""
    link = _first_url(item.get("url") or item.get("link"))
    if not link:
        return ""
    product_name = _clean(item.get("name"))
    text = str(template or DEFAULT_AFFILIATE_METADATA_TEMPLATE)
    if "{link}" not in text:
        text = f"{text.rstrip()} {{link}}"
    try:
        value = text.format(link=link, name=product_name)
    except Exception:
        value = DEFAULT_AFFILIATE_METADATA_TEMPLATE.format(link=link, name=product_name)
    return value.strip()


def donate_templates_from_text(text: str) -> list[str]:
    """Split the UI's one-template-per-line text into clean templates."""
    templates: list[str] = []
    seen: set[str] = set()
    for line in str(text or "").splitlines():
        value = line.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        templates.append(value)
    return templates


def donate_templates(config: dict[str, Any] | None) -> list[str]:
    cfg = dict(config or {})
    raw = cfg.get("templates")
    if isinstance(raw, list):
        templates = [str(item or "").strip() for item in raw if str(item or "").strip()]
    else:
        templates = donate_templates_from_text(str(cfg.get("templates_text") or cfg.get("template") or ""))
    return templates or list(DEFAULT_DONATE_COMMENT_TEMPLATES)


def build_donate_comment(
    config: dict[str, Any] | None,
    *,
    chooser: Any | None = None,
) -> str:
    """Build a donation/support comment from user settings."""
    import random

    cfg = dict(config or {})
    link = _clean(cfg.get("donate_link") or cfg.get("link"))
    choices = donate_templates(cfg)
    pick = chooser or random.choice
    template = str(pick(choices) if choices else DEFAULT_DONATE_COMMENT_TEMPLATES[0])
    if link and "{donate_link}" not in template and "{link}" not in template:
        template = f"{template.rstrip()}\n{link}"
    try:
        comment = template.format(donate_link=link, link=link)
    except Exception:
        fallback = DEFAULT_DONATE_COMMENT_TEMPLATES[0]
        comment = fallback.format(donate_link=link, link=link)
    return comment.strip()


def build_donate_metadata_text(config: dict[str, Any] | None) -> str:
    """Build the short donation/support text used in title/description metadata."""
    cfg = dict(config or {})
    link = _clean(cfg.get("donate_link") or cfg.get("link"))
    template = str(cfg.get("metadata_template") or DEFAULT_DONATE_METADATA_TEMPLATE)
    if link and "{donate_link}" not in template and "{link}" not in template:
        template = f"{template.rstrip()} {{donate_link}}"
    try:
        value = template.format(donate_link=link, link=link)
    except Exception:
        value = DEFAULT_DONATE_METADATA_TEMPLATE.format(donate_link=link, link=link)
    return value.strip()
