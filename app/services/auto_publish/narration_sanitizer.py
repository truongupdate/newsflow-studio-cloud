"""Helpers to keep AI planning/storyboard text out of spoken narration."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_SCENE_LINE_RE = re.compile(r"^\s*scene\s*\d{1,3}\b\s*[:：.\-]?", re.IGNORECASE)
_STORYBOARD_LABELS = (
    r"duration",
    r"visual",
    r"character",
    r"action",
    r"camera",
    r"lighting",
    r"mood",
    r"style",
    r"voice[\s\-]*over",
    r"subtitle",
    r"negative\s+prompt",
    r"shot",
    r"transition",
    r"composition",
    r"movement",
    r"audio",
    r"sound",
    r"background",
)
_STORYBOARD_LABEL_ALT = "|".join(_STORYBOARD_LABELS)
_STORYBOARD_LABEL_RE = re.compile(
    rf"^\s*(?:{_STORYBOARD_LABEL_ALT})\s*[:：\-]",
    re.IGNORECASE,
)
_INLINE_SCENE_RE = re.compile(r"\bscene\s*\d{1,3}\s*[:：.\-]?\s*", re.IGNORECASE)
_INLINE_STORYBOARD_FIELD_RE = re.compile(
    rf"\b(?:{_STORYBOARD_LABEL_ALT})\s*[:：\-]\s*"
    r"[^.!?\n]*(?:[.!?]|(?=\s+\b(?:"
    + _STORYBOARD_LABEL_ALT
    + r")\s*[:：\-])|$)",
    re.IGNORECASE,
)
_CONTENT_LABEL_RE = re.compile(
    r"^\s*(?:script|narration|voice\s*script|body|lời\s*đọc|noi\s*dung|nội\s*dung)\s*[:：\-]\s*",
    re.IGNORECASE,
)
_SECTION_PREFIX_RE = re.compile(r"^\s*(?:title|hook|script)\s*[:：\-]\s*", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_ARTICLE_SEGMENT_SPLIT_RE = re.compile(r"\s*(?:\|\s*|\n+)\s*")
_RELATED_OR_AD_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?(?:"
    r"đọc\s+thêm|xem\s+thêm|tin\s+liên\s+quan|bài\s+liên\s+quan|"
    r"có\s+thể\s+bạn\s+quan\s+tâm|cùng\s+chuyên\s+mục|đừng\s+bỏ\s+lỡ|"
    r"theo\s+dõi|quảng\s+cáo|liên\s+hệ|nguồn\s*:|ảnh\s*:|video\s*:|"
    r"clip\s*:|subscribe|like\s+share"
    r")\b",
    re.IGNORECASE,
)
_PHOTO_CREDIT_RE = re.compile(
    r"^\s*(?:ảnh|nguồn\s+ảnh|photo|hình)\s*:\s*",
    re.IGNORECASE,
)
_VIEW_CLIP_PREFIX_RE = re.compile(
    r"^\s*(?:xem\s+clip|xem\s+video|clip|video)\s*:\s*",
    re.IGNORECASE,
)
_ISOLATED_LETTER_RE = re.compile(r"^[A-Za-zÀ-ỹĐđ]\.?$", re.UNICODE)
_DANGLING_LOCATION_TIME_RE = re.compile(
    r"^Tại\s+[^,]{2,100},\s*từ\s+.+(?:\d{1,2}[./-]\d{1,2})[.!?]?$",
    re.IGNORECASE,
)
_DANGLING_REASON_ORGANIZATION_RE = re.compile(
    r"^Vì\b.+,\s*(?:Bộ|Sở|Ban|Ủy\s+ban|UBND|Công\s+an)\b[^.!?]{0,100}[.!?]?$",
    re.IGNORECASE,
)
_BULLET_PREFIX_RE = re.compile(r"^\s*[-•*]\s+")
_INLINE_BULLET_UNTIL_NEXT_RE = re.compile(
    r"\s[•*]\s+.*?(?=\s[•*]\s+)",
    re.UNICODE,
)
_INLINE_RELATED_BULLET_RE = re.compile(
    r"\s[•*]\s+.{8,240}?[.!?](?=\s+(?:[•*]\s+|[A-ZÀ-ỸĐ])|$)",
    re.UNICODE,
)
_TIME_RANGE_WITHOUT_UNIT_RE = re.compile(
    r"\b(\d{1,2})\s*(?:đến|tới|toi|-)\s*(\d{1,2})([.!?])$",
    re.IGNORECASE,
)
_INCOMPLETE_MORE_THAN_NUMBER_RE = re.compile(
    r"\b(?:da|co)\s+(?:hon)\s+\d+(?:[.,]\d+)?[.!?]?$",
    re.IGNORECASE,
)
_INCOMPLETE_TRAILING_CLAUSE_RE = re.compile(
    r"\bcho\s+biet\b.+\btung\s+(?:phat\s+hanh|cong\s+bo)[.!?]?$",
    re.IGNORECASE,
)
_LIVEBLOG_MINUTE_RE = re.compile(r"^\d{1,3}'(?:\+\d{1,2})?$")
_LIVEBLOG_EVENT_KEYS = {
    "lan xa cuu thua",
    "thay nguoi",
    "bong dap xa",
    "phat goc",
    "the vang",
    "het gio",
    "hiep mot",
    "hiep hai",
    "khong vao",
    "nguy hiem",
    "sut xa",
    "bo lo",
    "var",
}
_WEAK_SENTENCE_ENDINGS = {
    "va",
    "voi",
    "tu",
    "trong",
    "khi",
    "la",
    "cua",
    "de",
    "do",
    "vi",
    "tai",
    "ve",
    "nhu",
    "rang",
    "con",
    "o",
    "vao",
    "cho",
}
_NUMBER_TOKENS = {
    "mot",
    "hai",
    "ba",
    "bon",
    "nam",
    "sau",
    "bay",
    "tam",
    "chin",
    "muoi",
}


def looks_like_visual_storyboard_text(value: Any) -> bool:
    """Return True for AI-video planning blocks, not normal news narration."""
    lines = _non_empty_lines(value)
    if not lines:
        return False
    scene_lines = sum(1 for line in lines if _SCENE_LINE_RE.match(line))
    label_lines = sum(1 for line in lines if _STORYBOARD_LABEL_RE.match(line))
    if scene_lines and label_lines:
        return True
    if scene_lines and len(lines) <= 2:
        return True
    if label_lines >= 2 and label_lines >= max(2, len(lines) // 2):
        return True
    text = str(value or "")
    return bool(
        re.search(r"\bScene\s*\d{1,3}\s*:", text, re.IGNORECASE)
        and re.search(r"\b(?:Duration|Visual|Camera|Subtitle)\s*:", text, re.IGNORECASE)
    )


def sanitize_narration_text(value: Any, *, fallback: str = "") -> str:
    """Remove storyboard/debug lines while preserving real narration text."""
    raw = _strip_inline_storyboard_fields(
        str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    )
    if not raw.strip():
        return _clean_plain(fallback)

    kept: list[str] = []
    for raw_line in raw.splitlines():
        line = _clean_plain(raw_line)
        if not line:
            continue
        unwrapped = _CONTENT_LABEL_RE.sub("", line).strip()
        if unwrapped != line:
            nested = sanitize_narration_text(unwrapped)
            if nested:
                kept.append(nested)
            continue
        if _is_storyboard_noise_line(line):
            continue
        kept.append(_SECTION_PREFIX_RE.sub("", line).strip())

    cleaned = _clean_plain(" ".join(part for part in kept if part))
    if cleaned and not looks_like_visual_storyboard_text(cleaned):
        return cleaned
    return _clean_plain(fallback)


def sanitize_subtitle_cue_text(value: Any) -> str:
    """Clean one subtitle cue; return empty when the cue is pure storyboard."""
    return sanitize_narration_text(value)


def sanitize_script_payload(
    payload: dict[str, Any] | None,
    *,
    fallback_title: str = "",
    fallback_body: str = "",
) -> dict[str, Any]:
    """Clean title/hook/script and synthesize a safe Vietnamese fallback if needed."""
    source = dict(payload or {})
    title = _clean_plain(source.get("title") or fallback_title)
    if looks_like_visual_storyboard_text(title):
        title = _clean_plain(fallback_title)
    title = _SECTION_PREFIX_RE.sub("", title).strip() or "Tin mới hôm nay"

    hook = sanitize_narration_text(source.get("hook") or "")
    raw_script = source.get("script") or source.get("narration") or ""
    script = sanitize_narration_text(raw_script)
    if not script or looks_like_visual_storyboard_text(raw_script):
        script = build_fallback_news_script(title, fallback_body or hook)
    script = clean_spoken_script(script, title=title, hook=hook)

    cleaned = {
        "title": title,
        "hook": hook,
        "script": script,
    }
    for key in ("caption", "hashtags", "keywords", "source", "spoken_headline"):
        if key in source and source[key] not in (None, ""):
            cleaned[key] = _clean_plain(source[key])
    if source.get("hook_transition_seconds") not in (None, ""):
        try:
            cleaned["hook_transition_seconds"] = float(source["hook_transition_seconds"])
        except (TypeError, ValueError):
            pass
    return cleaned


def sanitize_article_text_for_script(
    *,
    title: str = "",
    summary: str = "",
    body: str = "",
    content: str = "",
    description: str = "",
) -> str:
    """Return article-only text for script generation."""
    title_text = _clean_plain(title)
    raw_parts = [
        str(part or "")
        for part in (body, content, description, summary)
        if str(part or "").strip()
    ]
    if not raw_parts:
        return ""

    kept: list[str] = []
    seen: set[str] = set()
    skip_live_segments = 0
    raw_segments = _ARTICLE_SEGMENT_SPLIT_RE.split("\n".join(raw_parts))
    for index, raw_segment in enumerate(raw_segments):
        segment = _clean_plain(raw_segment)
        if not segment:
            continue
        if _is_liveblog_minute_marker(segment):
            skip_live_segments = max(skip_live_segments, 2)
            continue
        if _is_liveblog_event_label(segment):
            skip_live_segments = max(skip_live_segments, 1)
            continue
        if skip_live_segments:
            skip_live_segments -= 1
            continue
        if _is_related_or_ad_segment(segment):
            continue
        next_segment = _clean_plain(raw_segments[index + 1]) if index + 1 < len(raw_segments) else ""
        if (
            len(_speech_tokens(segment)) <= 4
            and _same_speech_text(next_segment, title_text)
            and not re.search(r"\d", segment)
        ):
            continue
        segment = _strip_leading_title_text(segment, title_text)
        segment = segment.strip(" -:;,.")
        if not segment or _same_speech_text(segment, title_text):
            continue
        if _is_incomplete_sentence(segment):
            continue
        duplicate_index = next(
            (
                previous_index
                for previous_index, previous in enumerate(kept)
                if _is_near_duplicate_segment(segment, previous)
            ),
            None,
        )
        if duplicate_index is not None:
            if len(_speech_tokens(segment)) > len(_speech_tokens(kept[duplicate_index])):
                kept[duplicate_index] = _ensure_sentence_end(segment)
            continue
        key = _speech_key(segment)
        if key in seen:
            continue
        seen.add(key)
        kept.append(_ensure_sentence_end(segment))

    cleaned = _clean_plain(" ".join(kept))
    return clean_spoken_script(cleaned, title=title_text)


def clean_spoken_script(text: Any, *, title: str = "", hook: str = "") -> str:
    """Clean narration after AI generation, before TTS/subtitle timing."""
    cleaned = sanitize_narration_text(text)
    if not cleaned:
        return ""
    cleaned = _strip_leading_dateline(cleaned)
    cleaned = _strip_inline_related_bullets(cleaned)
    cleaned = _strip_display_only_sentences(cleaned)
    cleaned = _dedupe_title_repetition(cleaned, title)
    cleaned = _collapse_duplicate_opening(cleaned, hook)
    cleaned = _dedupe_near_duplicate_sentences(
        cleaned,
        protected_opening=(title, hook),
    )
    cleaned = _drop_or_repair_dangling_sentences(cleaned)
    return _clean_plain(cleaned)


def build_fallback_news_script(title: str, body: str) -> str:
    """Build a short Vietnamese narration when the provider returned planning text."""
    title = _clean_plain(title) or "Tin mới hôm nay"
    body = sanitize_article_text_for_script(title=title, body=body)
    sentences = [
        sentence.strip()
        for sentence in _SENTENCE_SPLIT_RE.split(body)
        if sentence.strip()
    ][:6]
    parts = [title]
    parts.extend(sentence for sentence in sentences if sentence.casefold() != title.casefold())
    if len(parts) == 1:
        parts.append("Các chi tiết chính của bản tin đang được cập nhật từ nguồn bài viết.")
    script = " ".join(_ensure_sentence_end(part) for part in parts if part)
    if "?" not in script[-160:]:
        script = f"{script} Theo bạn, điểm đáng chú ý nhất trong câu chuyện này là gì?"
    return script


def _is_storyboard_noise_line(line: str) -> bool:
    return bool(_SCENE_LINE_RE.match(line) or _STORYBOARD_LABEL_RE.match(line))


def _strip_inline_storyboard_fields(text: str) -> str:
    cleaned = _INLINE_SCENE_RE.sub("", str(text or ""))
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = _INLINE_STORYBOARD_FIELD_RE.sub("", cleaned)
    return cleaned


def _non_empty_lines(value: Any) -> list[str]:
    return [_clean_plain(line) for line in str(value or "").splitlines() if _clean_plain(line)]


def _clean_plain(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"\.{2,}", ".", text)
    return re.sub(r"([!?])\.", r"\1", text)


def _strip_leading_dateline(text: str) -> str:
    """Drop a short location label accidentally joined to the first sentence."""
    marker_start = min(
        (
            index
            for opener in ("Xe", "Một", "Lúc", "Tại", "Cơ quan", "Lực lượng", "Theo")
            for index in [text.find(opener, 1, 41)]
            if index > 0 and (text[index - 1].isspace() or text[index - 1].islower())
        ),
        default=-1,
    )
    if marker_start < 0:
        return text
    prefix = text[:marker_start].strip()
    words = re.findall(r"[^\W\d_]+", prefix, flags=re.UNICODE)
    if not 1 <= len(words) <= 3 or not all(word[:1].isupper() for word in words):
        return text
    return text[marker_start:].lstrip()


def _strip_display_only_sentences(text: str) -> str:
    kept: list[str] = []
    for sentence in _split_sentences_preserving_end(text):
        current = _clean_plain(sentence)
        if _PHOTO_CREDIT_RE.match(current):
            continue
        current = _VIEW_CLIP_PREFIX_RE.sub("", current).strip()
        if current:
            kept.append(_ensure_sentence_end(current))
    return _clean_plain(" ".join(kept))


def _dedupe_near_duplicate_sentences(
    text: str,
    *,
    protected_opening: tuple[str, ...] = (),
) -> str:
    kept: list[str] = []
    protected_keys = {
        _speech_key(value)
        for value in protected_opening
        if _speech_key(value)
    }
    for sentence in _split_sentences_preserving_end(text):
        sentence_key = _speech_key(sentence)
        duplicate_index = next(
            (
                previous_index
                for previous_index, previous in enumerate(kept)
                if _is_near_duplicate_segment(sentence, previous)
            ),
            None,
        )
        if duplicate_index is not None:
            if sentence_key in protected_keys and not any(
                _speech_key(previous) == sentence_key
                for previous in kept
            ):
                kept.append(sentence)
                continue
            if len(_speech_tokens(sentence)) > len(_speech_tokens(kept[duplicate_index])):
                kept[duplicate_index] = sentence
            continue
        kept.append(sentence)
    return _clean_plain(" ".join(kept))


def _ensure_sentence_end(value: str) -> str:
    text = _clean_plain(value).strip(" ,;:")
    if not text:
        return ""
    return text if text[-1] in ".!?" else f"{text}."


def _is_related_or_ad_segment(segment: str) -> bool:
    text = _clean_plain(segment)
    if not text:
        return True
    if not re.search(r"[\wÀ-ỹ]", text, flags=re.UNICODE):
        return True
    if _RELATED_OR_AD_RE.match(text):
        return True
    if _BULLET_PREFIX_RE.match(text) and len(text) <= 220:
        return True
    return False

def _is_liveblog_minute_marker(segment: str) -> bool:
    text = _clean_plain(segment).strip(" -|")
    if _LIVEBLOG_MINUTE_RE.fullmatch(text):
        return True
    return bool(re.fullmatch(r"\d{1,3}\+\d{1,2}", text))

def _is_liveblog_event_label(segment: str) -> bool:
    key = _speech_key(segment)
    if key in _LIVEBLOG_EVENT_KEYS:
        return True
    tokens = key.split()
    return 1 <= len(tokens) <= 5 and any(
        event_key.startswith(key) or key.startswith(event_key)
        for event_key in _LIVEBLOG_EVENT_KEYS
    )

def _is_incomplete_sentence(sentence: str) -> bool:
    text = _clean_plain(sentence).strip()
    if not text:
        return True
    if _ISOLATED_LETTER_RE.fullmatch(text):
        return True
    if _DANGLING_LOCATION_TIME_RE.match(text):
        return True
    if _DANGLING_REASON_ORGANIZATION_RE.match(text):
        return True
    key = _speech_key(text)
    if re.search(r"\b(?:da|co)\s+hon\s+\d+(?:[.,]\d+)?$", key):
        return True
    if re.search(r"\bcho\s+biet\b.+\btung\s+(?:phat\s+hanh|cong\s+bo)$", key):
        return True
    if _INCOMPLETE_MORE_THAN_NUMBER_RE.search(text):
        return True
    return bool(_INCOMPLETE_TRAILING_CLAUSE_RE.search(text))

def _is_near_duplicate_segment(candidate: str, existing: str) -> bool:
    candidate_tokens = _speech_tokens(candidate)
    existing_tokens = _speech_tokens(existing)
    if len(candidate_tokens) < 5 or len(existing_tokens) < 5:
        return False
    candidate_set = set(candidate_tokens)
    existing_set = set(existing_tokens)
    overlap = len(candidate_set & existing_set)
    shorter = max(1, min(len(candidate_set), len(existing_set)))
    if overlap / shorter >= 0.72:
        return True
    candidate_fact = _event_fact_signature(candidate_tokens)
    existing_fact = _event_fact_signature(existing_tokens)
    return bool(candidate_fact and candidate_fact == existing_fact)


def _event_fact_signature(tokens: list[str]) -> tuple[str, str] | None:
    casualty = _casualty_fact_signature(tokens)
    if casualty:
        return casualty
    available_players = _available_player_fact_signature(tokens)
    if available_players:
        return available_players
    token_set = set(tokens)
    investigates_cause = (
        {"dieu", "tra"}.issubset(token_set)
        or {"lam", "ro"}.issubset(token_set)
    )
    if investigates_cause and {"nguyen", "nhan"}.issubset(token_set) and {
        "tai",
        "nan",
    }.issubset(token_set):
        return "investigation", "accident"
    return None


def _available_player_fact_signature(tokens: list[str]) -> tuple[str, str] | None:
    """Identify repeated team-availability facts with the same player count."""
    token_set = set(tokens)
    if not {"chi", "con", "cau", "thu"}.issubset(token_set):
        return None
    for index in range(len(tokens) - 1):
        if tokens[index : index + 2] != ["cau", "thu"]:
            continue
        for token in reversed(tokens[max(0, index - 5) : index]):
            if token.isdigit():
                return "available_players", token
    return None


def _casualty_fact_signature(tokens: list[str]) -> tuple[str, str] | None:
    """Identify repeated death facts even when one sentence adds more detail."""
    death_index = next(
        (
            index
            for index, token in enumerate(tokens)
            if token == "chet"
            or (token == "vong" and index > 0 and tokens[index - 1] == "tu")
            or (token == "mang" and index > 0 and tokens[index - 1] == "thiet")
        ),
        None,
    )
    if death_index is None:
        return None
    for token in reversed(tokens[max(0, death_index - 5) : death_index]):
        if token.isdigit() or token in _NUMBER_TOKENS:
            return "death", token
    return None


def _strip_inline_related_bullets(text: str) -> str:
    previous = None
    cleaned = str(text or "")
    while previous != cleaned:
        previous = cleaned
        cleaned = _INLINE_BULLET_UNTIL_NEXT_RE.sub(" ", cleaned)
        cleaned = _INLINE_RELATED_BULLET_RE.sub(" ", cleaned)
    return _clean_plain(cleaned)


def _dedupe_title_repetition(text: str, title: str) -> str:
    title = _clean_plain(title)
    if not title:
        return _clean_plain(text)
    parts: list[str] = []
    title_seen = False
    for sentence in _split_sentences_preserving_end(text):
        current = _clean_plain(sentence)
        if not current:
            continue
        starts_with_title = _starts_with_same_speech(current, title)
        if starts_with_title:
            if title_seen:
                current = _strip_leading_title_text(current, title).strip(" ,;:-")
                if not current:
                    continue
                current = _ensure_sentence_end(current)
            else:
                title_seen = True
        parts.append(current)
    return _clean_plain(" ".join(parts))


def _collapse_duplicate_opening(text: str, hook: str) -> str:
    hook = _clean_plain(hook)
    if not hook:
        return _clean_plain(text)
    cleaned: list[str] = []
    seen: set[str] = set()
    hook_key = _speech_key(hook)
    for sentence in _split_sentences_preserving_end(text):
        key = _speech_key(sentence)
        if key and key == hook_key and key in seen:
            continue
        if key:
            seen.add(key)
        cleaned.append(sentence)
    return _clean_plain(" ".join(cleaned))


def _drop_or_repair_dangling_sentences(text: str) -> str:
    fixed: list[str] = []
    for sentence in _split_sentences_preserving_end(text):
        repaired = _repair_dangling_sentence(sentence)
        if repaired:
            fixed.append(repaired)
    return _clean_plain(" ".join(fixed))


def _repair_dangling_sentence(sentence: str) -> str:
    text = _clean_plain(sentence).strip()
    if not text:
        return ""
    text = _repair_missing_time_unit(text)
    if _is_incomplete_sentence(text):
        return ""
    if text.endswith("?"):
        return text
    tokens = _speech_tokens(text)
    if not tokens or tokens[-1] not in _WEAK_SENTENCE_ENDINGS:
        return _ensure_sentence_end(text)
    for separator in (",", ";", " - ", " – ", " — "):
        if separator not in text:
            continue
        candidate = text.rsplit(separator, 1)[0].strip(" ,;:-–—")
        candidate_tokens = _speech_tokens(candidate)
        if len(candidate_tokens) >= 5 and candidate_tokens[-1] not in _WEAK_SENTENCE_ENDINGS:
            return _ensure_sentence_end(candidate)
    return ""


def _repair_missing_time_unit(text: str) -> str:
    match = _TIME_RANGE_WITHOUT_UNIT_RE.search(text)
    if not match:
        return text
    folded = _speech_key(text)
    if not any(word in folded.split() for word in ("buoi", "sang", "trua", "chieu", "xe", "toi", "dem")):
        return text
    start, end, punct = match.groups()
    return f"{text[:match.start()]}{start} đến {end} giờ{punct}"


def _strip_leading_title_text(text: str, title: str) -> str:
    title_tokens = _speech_tokens(title)
    if not title_tokens:
        return text
    matches = list(re.finditer(r"\w+", text, flags=re.UNICODE))
    if len(matches) < len(title_tokens):
        return text
    prefix: list[str] = []
    for match in matches[: len(title_tokens)]:
        tokens = _speech_tokens(match.group(0))
        if not tokens:
            return text
        prefix.append(tokens[0])
    if prefix != title_tokens:
        return text
    cut_at = matches[len(title_tokens) - 1].end()
    while cut_at < len(text) and text[cut_at] in " \t\r\n.,:;!?-–—\"'()[]":
        cut_at += 1
    return text[cut_at:].strip()


def _starts_with_same_speech(text: str, prefix: str) -> bool:
    prefix_tokens = _speech_tokens(prefix)
    if not prefix_tokens:
        return False
    return _speech_tokens(text)[: len(prefix_tokens)] == prefix_tokens


def _same_speech_text(left: str, right: str) -> bool:
    left_key = _speech_key(left)
    right_key = _speech_key(right)
    return bool(left_key and right_key and left_key == right_key)


def _speech_key(text: str) -> str:
    return " ".join(_speech_tokens(text))


def _speech_tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFD", str(text or "").casefold())
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    stripped = stripped.replace("đ", "d")
    return re.findall(r"\w+", stripped, flags=re.UNICODE)


def _split_sentences_preserving_end(text: str) -> list[str]:
    protected = _protect_known_abbreviations(_clean_plain(text))
    parts = re.split(r"(?<=[.!?])\s+", protected)
    return [
        _ensure_sentence_end(_restore_known_abbreviations(part.strip()))
        for part in parts
        if part.strip()
    ]


def _protect_known_abbreviations(text: str) -> str:
    protected = text
    replacements = {
        "TP.HCM": "TP<DOT>HCM",
        "Tp.HCM": "Tp<DOT>HCM",
        "tp.HCM": "tp<DOT>HCM",
        "TP.HN": "TP<DOT>HN",
        "Tp.HN": "Tp<DOT>HN",
        "tp.HN": "tp<DOT>HN",
    }
    for source, target in replacements.items():
        protected = protected.replace(source, target)
    return protected


def _restore_known_abbreviations(text: str) -> str:
    return text.replace("<DOT>", ".")
