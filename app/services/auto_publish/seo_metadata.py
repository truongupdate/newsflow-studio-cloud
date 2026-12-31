"""Platform-specific metadata normalization for Auto Publish uploads."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

TITLE_LIMITS = {"youtube": 100, "tiktok": 150, "facebook": 120}
HASHTAG_LIMITS = {"youtube": (2, 4), "tiktok": (2, 4), "facebook": (2, 4)}
DESCRIPTION_LIMITS = {"youtube": 5000, "tiktok": 2200, "facebook": 500}
WARNING_EMOJI = {"youtube": "🚨", "tiktok": "🚨", "facebook": "🛑"}
FINAL_CAPTION_LIMIT = 99
YOUTUBE_SHORTS_TAG = "shorts"


@dataclass(frozen=True)
class PlatformMetadata:
    title: str
    description: str
    hashtags: list[str]


def normalize_platform_metadata(
    platform: str,
    *,
    title: str,
    description: str,
    hashtags: list[str] | tuple[str, ...] | None,
    article: dict[str, Any] | None = None,
    script: dict[str, Any] | None = None,
) -> PlatformMetadata:
    """Return upload metadata capped and shaped for one platform.

    The AI path and deterministic fallback both pass through here so limits,
    hashtag dedupe, and short-platform descriptions are enforced consistently.
    """
    key = _platform_key(platform)
    article = article or {}
    script = script or {}
    base_title = _clean(title) or _clean(script.get("title")) or _clean(article.get("title")) or "Tin nóng"
    keyword = _event_keyword(base_title, article=article, script=script)
    clean_title = _clip_at_word(_strip_inline_hashtags(base_title), TITLE_LIMITS.get(key, 100))
    if key == "youtube":
        clean_title = _ensure_youtube_shorts_title(clean_title)

    clean_description = _clean(description)
    if not clean_description:
        clean_description = _fallback_description(key, title=base_title, article=article, script=script)
    clean_description = _strip_inline_hashtags(clean_description)
    clean_description = _strip_question_marks(clean_description)
    clean_description = _clip_at_word(clean_description, DESCRIPTION_LIMITS.get(key, 500))

    clean_tags = _short_news_hashtags(
        key,
        keyword,
        hashtags or [],
        title=base_title,
        article=article,
        script=script,
    )
    if key == "facebook":
        clean_title = _append_title_hashtags(clean_title, clean_tags, limit=TITLE_LIMITS["facebook"])
    return PlatformMetadata(clean_title, clean_description, clean_tags)


def _platform_key(platform: str) -> str:
    text = str(platform or "").strip().lower()
    if text in {"facebook-reels", "fb", "facebook_reels"}:
        return "facebook"
    if text in {"yt", "youtube-shorts"}:
        return "youtube"
    return text or "youtube"


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _clip(value: str, limit: int) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    suffix = "..."
    if limit <= len(suffix):
        return text[:limit]
    return text[: max(1, limit - len(suffix))].rstrip() + suffix

def _clip_at_word(value: str, limit: int) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    snippet = text[:limit].rstrip()
    cut = snippet.rfind(" ")
    if cut >= int(limit * 0.65):
        snippet = snippet[:cut].rstrip()
    return snippet or text[:limit].rstrip()

def _ensure_youtube_shorts_title(value: str) -> str:
    title = _clean(value)
    suffix = f" #{YOUTUBE_SHORTS_TAG}"
    limit = TITLE_LIMITS["youtube"]
    base_limit = max(1, limit - len(suffix))
    base = re.sub(r"(?:^|\s)#shorts\b", " ", title, flags=re.IGNORECASE)
    base = _clip_at_word(base, base_limit)
    if not base:
        return f"#{YOUTUBE_SHORTS_TAG}"
    return f"{base}{suffix}".strip()

def _strip_inline_hashtags(value: str) -> str:
    text = re.sub(r"(?:^|\s)#[\w\-]+", " ", str(value or ""), flags=re.UNICODE)
    return _clean(text)

def _strip_question_marks(value: str) -> str:
    return _clean(str(value or "").replace("?", ""))

def _short_title(key: str, title: str, *, keyword: str, warning: str) -> str:
    hot = _hot_phrase(title, keyword=keyword)
    if key == "facebook":
        text = f"{warning} {hot.upper()}"
    else:
        text = f"{warning} {hot}"
    return _clip(text, TITLE_LIMITS.get(key, 100))

def _short_news_caption(
    key: str,
    description: str,
    *,
    title: str,
    keyword: str,
    warning: str,
    article: dict[str, Any],
    script: dict[str, Any],
) -> str:
    hook_source = (
        title
        or _clean(description)
        or _clean(script.get("hook"))
        or _clean(article.get("summary"))
    )
    hook = _hot_phrase(hook_source, keyword=keyword)
    if key == "facebook":
        hot_label = _event_label(f"{title} {hook_source}", keyword)
        hot = hot_label.upper()
        detail = hook
        if _ascii_fold(detail).lower().startswith(_ascii_fold(hot_label).lower()):
            detail = detail[len(hot_label):].strip(" :,-") or hook
        return _clean(f"{warning} {hot}: {detail}")
    return _clean(f"{warning} {hook}")

def _short_news_hashtags(
    key: str,
    keyword: str,
    user_tags: list[str] | tuple[str, ...],
    *,
    title: str = "",
    article: dict[str, Any] | None = None,
    script: dict[str, Any] | None = None,
) -> list[str]:
    # User/event tags are useful, but the channel style requires grouped news
    # tags first so every upload lands in the same discovery bucket.
    user = _dedupe_hashtags(user_tags)
    if key == "youtube":
        desired = ["tintuc", "thoisu", keyword, YOUTUBE_SHORTS_TAG]
    elif key == "tiktok":
        desired = ["tintuc", "news", keyword]
    else:
        desired = [
            "tintuc",
            "tinnong",
            keyword,
            "thoisu",
        ]
    for tag in user:
        if tag.lower() not in {item.lower() for item in desired}:
            desired.append(tag)
    if key == "facebook":
        desired.extend(_facebook_seo_hashtag_candidates(title, article=article or {}, script=script or {}))
    _, max_tags = HASHTAG_LIMITS.get(key, (2, 4))
    out: list[str] = []
    seen: set[str] = set()
    for tag in desired:
        cleaned = _hashtag_token(tag)
        if not cleaned:
            continue
        lowered = cleaned.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        out.append(cleaned)
        if len(out) >= max_tags:
            break
    return out

def _append_title_hashtags(title: str, tags: list[str], *, limit: int) -> str:
    """Add a few discovery tags to Facebook's video title without burying it."""
    clean = _clean(title)
    selected = [
        tag
        for tag in tags
        if tag
        not in {
            "tintuc",
            "tinnong",
            "thoisu",
            "tinvietnam",
            "xuhuong",
            "tinmoi",
            "docnhanh",
            "capnhat24h",
            "news",
            "reels",
        }
    ][:2]
    if not selected:
        selected = tags[:2]
    suffix = " ".join(f"#{tag}" for tag in selected)
    if not suffix or suffix.lower() in clean.lower():
        return _clip_at_word(clean, limit)
    base_limit = max(20, limit - len(suffix) - 1)
    base = _clip_at_word(clean, base_limit)
    return _clean(f"{base} {suffix}")[:limit].rstrip()

def _facebook_seo_hashtag_candidates(
    title: str,
    *,
    article: dict[str, Any],
    script: dict[str, Any],
) -> list[str]:
    """Derive broader and niche Facebook tags from article metadata."""
    source = " ".join(
        _clean(part)
        for part in (
            title,
            article.get("title"),
            article.get("summary"),
            article.get("body"),
            article.get("category"),
            article.get("category_label"),
            article.get("source_category"),
            article.get("source_name"),
            script.get("title"),
            script.get("hook"),
            script.get("caption"),
            script.get("keywords"),
        )
        if part
    )
    folded = _ascii_fold(source).lower()
    tags: list[str] = []

    topic_rules: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("world cup|worldcup|bong da|tran dau|ronaldo|messi|fifa", ("thethao", "bongda", "worldcup2026")),
        ("tphcm|ho chi minh|sai gon|saigon", ("tphcm", "saigon")),
        ("ha noi|hanoi", ("hanoi", "hanoi24h")),
        ("chung khoan|vn-index|vnindex|co phieu|lpbank", ("kinhte", "chungkhoan", "taichinh")),
        ("bat dong san|nha dat|du an", ("batdongsan", "nhadat")),
        ("giao duc|thi tot nghiep|dai hoc|hoc sinh", ("giaoduc", "tuyensinh")),
        ("y te|suc khoe|benh|thuoc|tieu duong|diabetes", ("yte", "suckhoe")),
        ("phap luat|cong an|toa an|ubnd|xu phat|bat giam", ("phapluat", "anninh")),
        ("showbiz|ca si|dien vien|hoa hau|blackpink|lisa", ("giaitri", "showbiz")),
        (r"\bcong nghe\b|\bai\b|\btri tue nhan tao\b|\biphone\b|\btesla\b", ("congnghe", "ai")),
        ("thoi tiet|bao so|mua lon|lu lut|sat lo", ("thoitiet", "canhbao")),
        ("dien|evn|dien luc|mat dien|gia dien", ("dienluc", "doisong")),
        ("metro|duong sat|cao toc|san bay|giao thong", ("giaothong", "hatang")),
    )
    for pattern, candidates in topic_rules:
        if re.search(pattern, folded):
            tags.extend(candidates)

    category = _clean(
        article.get("category_label")
        or article.get("source_category")
        or article.get("category")
    )
    if category:
        tags.append(category)

    title_text = _clean(title or article.get("title") or script.get("title"))
    tokens = _title_keyword_tokens(title_text)
    tags.extend(tokens[:8])
    for first, second in zip(tokens, tokens[1:]):
        phrase = _hashtag_token(f"{first}_{second}")
        if 5 <= len(phrase) <= 28:
            tags.append(phrase)

    return tags

def _title_keyword_tokens(title: str) -> list[str]:
    folded = _ascii_fold(title).lower()
    raw_tokens = re.findall(r"[a-z0-9]+", folded)
    stopwords = {
        "tin", "tuc", "moi", "nhat", "dang", "cap", "nhieu", "trong",
        "voi", "cho", "mot", "cac", "cua", "tai", "sau", "truoc",
        "video", "hom", "nay", "ngay", "nguoi", "duoc", "khong",
        "la", "va", "ve", "den", "khi", "theo", "nam", "nu", "anh",
        "khien", "len", "cau", "kich", "tinh", "world", "cup",
    }
    out: list[str] = []
    seen: set[str] = set()
    for token in raw_tokens:
        cleaned = _hashtag_token(token)
        if len(cleaned) < 3 or cleaned in stopwords or cleaned.isdigit():
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
        if len(out) >= 12:
            break
    return out

def _fit_caption_with_tags(description: str, tags: list[str], *, key: str) -> str:
    suffix = " " + " ".join(f"#{tag}" for tag in tags) if tags else ""
    limit = max(24, FINAL_CAPTION_LIMIT - len(suffix))
    body = description.strip()
    if "?" in body:
        body = body.split("?", 1)[0].strip()
    return _clip(body, min(DESCRIPTION_LIMITS.get(key, 70), limit))

def _hot_phrase(value: str, *, keyword: str) -> str:
    text = _clean(re.sub(r"[#@]\w+", "", value or ""))
    text = re.split(r"(?<=[.!?…])\s+", text, maxsplit=1)[0]
    text = text.strip(" .!?…")
    if not text:
        text = keyword.replace("_", " ") or "Tin nóng"
    return _clip(text, 38)

def _event_keyword(title: str, *, article: dict[str, Any], script: dict[str, Any]) -> str:
    source = " ".join(
        _clean(part)
        for part in (
            title,
            article.get("title"),
            article.get("summary"),
            script.get("title"),
            script.get("hook"),
        )
        if part
    )
    folded_source = _ascii_fold(source).lower()
    storm = re.search(r"\bbao\s+so\s+(\d{1,2})\b", folded_source)
    if storm:
        return f"bao_so_{storm.group(1)}"

    topic_phrases = (
        (r"\bdien\s+hat\s+nhan\b", "dienhatnhan"),
        (r"\bnha\s+may\s+dien\s+hat\s+nhan\b", "dienhatnhan"),
    )
    for pattern, tag in topic_phrases:
        if re.search(pattern, folded_source):
            return tag

    tokens = re.findall(r"[\w]+", folded_source, flags=re.UNICODE)
    stopwords = {
        "tin", "tuc", "moi", "nhat", "dang", "cap", "nhieu", "trong",
        "voi", "cho", "mot", "cac", "cua", "tai", "sau", "truoc",
        "breaking", "city", "update", "with", "public", "video",
        "khien", "len", "cau", "kich", "tinh",
    }
    picked: list[str] = []
    for token in tokens:
        token = _hashtag_token(token)
        if len(token) < 3 or len(token) > 24 or token.isdigit() or token in stopwords:
            continue
        picked.append(token)
        if len(picked) >= 2:
            break
    return "_".join(picked) if picked else "thoisu"

def _keyword_label(keyword: str) -> str:
    text = " ".join(part for part in str(keyword or "").split("_") if part)
    return text or "Tin nóng"

def _event_label(source: str, keyword: str) -> str:
    storm = re.fullmatch(r"bao_so_(\d{1,2})", str(keyword or ""))
    if storm:
        number = storm.group(1)
        match = re.search(rf"\bbão\s+số\s+{re.escape(number)}\b", source, flags=re.IGNORECASE)
        if match:
            return _clean(match.group(0))
        return f"Bão số {number}"
    return _keyword_label(keyword)

def _ascii_fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.replace("đ", "d").replace("Đ", "D")

def _hashtag_token(value: str) -> str:
    folded = _ascii_fold(str(value or "").strip().lstrip("#"))
    token = re.sub(r"[^0-9A-Za-z_]+", "_", folded).strip("_").lower()
    return re.sub(r"_+", "_", token)


def _shape_description(key: str, description: str, *, article: dict[str, Any], script: dict[str, Any]) -> str:
    text = _clean(description)
    if key == "youtube":
        cta = "Subscribe for more updates and comment with your take."
        if cta.lower() not in text.lower():
            text = f"{text}\n\n{cta}".strip()
        return text
    if key == "facebook":
        if "?" not in text:
            hook = _clean(script.get("hook")) or _clean(article.get("title"))
            if hook:
                text = f"{text}\n\nWhat do you think about this?".strip()
        return text
    return text


def _fallback_description(key: str, *, title: str, article: dict[str, Any], script: dict[str, Any]) -> str:
    hook = _clean(script.get("hook"))
    summary = _clean(script.get("caption")) or _clean(article.get("summary")) or _clean(article.get("body"))
    if key == "youtube":
        lines = [part for part in (hook, summary or title) if part]
        return "\n\n".join(lines)
    if key == "facebook":
        return hook or summary or title
    return hook or summary or title


def _dedupe_hashtags(values: list[str] | tuple[str, ...]) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for raw in values:
        tag = re.sub(r"[^\w\-]+", "", str(raw or "").strip().lstrip("#"), flags=re.UNICODE)
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
    return tags


def _fallback_hashtags(title: str) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[\w]+", title.lower(), flags=re.UNICODE):
        if len(token) < 3 or token.isdigit() or token in seen:
            continue
        seen.add(token)
        tags.append(token)
        if len(tags) >= 3:
            break
    for generic in ("news", "update", "shorts", "tintuc"):
        if generic not in seen:
            tags.append(generic)
            seen.add(generic)
    return tags

