"""Short-form hook/title post-processing for Auto Publish news videos."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.services.auto_publish.narration_sanitizer import (
    clean_spoken_script,
    sanitize_article_text_for_script,
)

_SENTENCE_END = ".!?"
_NUMBER_RE = re.compile(
    r"(?<!\w)(?:\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)(?:\s*(?:%|tỷ|triệu|nghìn|usd|vnd|km|ha|ca|người|trận|tuyến|năm))?",
    re.IGNORECASE,
)
_NOISY_PREFIX_RE = re.compile(
    r"^(?:title|hook|script)\s*[:\-]\s*",
    re.IGNORECASE,
)
_CLICKBAIT_FRAGMENTS = (
    "không thể tin",
    "sự thật gây sốc",
    "bí mật",
    "đừng bỏ lỡ",
    "bạn có biết",
)
_REPEATED_WORD_EXCEPTIONS = {"tu", "từ", "dan", "dần", "lan", "lần", "mai", "mãi"}
_GENERIC_FILLER_PATTERNS = (
    re.compile(r"\bthông tin này\b", re.IGNORECASE),
    re.compile(r"\btin này\b\s+(?:đang\s+)?(?:được\s+)?(?:chú ý|quan tâm)", re.IGNORECASE),
)
DEFAULT_MIN_NARRATION_WORDS = 165
DEFAULT_MAX_NARRATION_WORDS = 195
DEFAULT_MIN_NARRATION_SENTENCES = 8
DEFAULT_MAX_NARRATION_SENTENCES = 11


@dataclass(frozen=True)
class ShortHookResult:
    """Generated hook metadata for Shorts/Reels style openings."""

    title: str
    hook: str
    script: str
    transition_seconds: float


def strengthen_short_hook(
    article: dict[str, Any] | None,
    script: dict[str, Any] | None,
    *,
    min_words: int = 165,
    max_words: int = 195,
) -> ShortHookResult:
    """Pass-through implementation to completely bypass all hardcoded post-processing."""
    script_data = script if isinstance(script, dict) else {}
    article_data = article if isinstance(article, dict) else {}
    
    raw_title = str(script_data.get("title") or article_data.get("title") or "")
    raw_hook = str(script_data.get("hook") or "")
    
    # script or narration field
    raw_script = str(script_data.get("script") or script_data.get("narration") or "")
    if not raw_script:
        body = str(script_data.get("body") or "")
        ending = str(script_data.get("ending") or "")
        raw_script = f"{raw_hook} {body} {ending}".strip()

    # If raw_script is still empty, just use the article title and content.
    if not raw_script:
        content = article_data.get('content', '')
        words = content.split()
        if len(words) > 180:
            content = " ".join(words[:180]) + "..."
        raw_script = f"{raw_title} {content}".strip()

    return ShortHookResult(
        title=raw_title,
        hook=raw_hook,
        script=raw_script,
        transition_seconds=2.5,
    )



def _build_hook(title: str, summary: str) -> str:
    return ""


def _safe_hook(raw_hook: str, *, article_title: str, summary: str) -> str:
    return raw_hook or ""


def _remove_rejected_hook_sentence(text: str, rejected_hook: str) -> str:
    rejected_key = " ".join(_speech_tokens(rejected_hook))
    if not rejected_key:
        return _clean_multiline(text)
    return " ".join(
        sentence
        for sentence in _split_sentences(text)
        if " ".join(_speech_tokens(sentence)) != rejected_key
    ).strip()


def _short_title(raw_title: str) -> str:
    title = _clean(raw_title)
    title = _NOISY_PREFIX_RE.sub("", title)
    title = re.sub(r"\s*[-|]\s*(VnExpress|Tuổi Trẻ|Thanh Niên|Dân Trí).*$", "", title, flags=re.IGNORECASE)
    title = title.strip(" -:;,.")
    words = title.split()
    if len(words) > 12:
        title = " ".join(words[:12]).rstrip(" ,;:")
    if not title:
        title = "Tin nóng hôm nay"
    if len(title) > 90:
        title = title[:89].rstrip() + "…"
    return title


def _ensure_script_starts_with_title_then_hook(script: str, title: str, hook: str) -> str:
    script = _clean_multiline(script)
    title = _clean_title(title)
    hook = _sentence_end(_clean(hook))
    opener = _sentence_end_title(title)
    if hook and not _starts_with_same_speech(hook, title):
        opener = f"{opener} {hook}".strip()
    if not script:
        return opener
    if title and _starts_with_same_speech(script, title):
        if hook and not _starts_with_same_speech(hook, title) and hook not in script:
            body = _strip_leading_title(script, title)
            if len(_speech_tokens(body)) < 5:
                body = ""
            return f"{opener} {body}".strip() if body else opener
        return script
    return f"{opener} {script}".strip()


def _strip_leading_title(script: str, title: str) -> str:
    title_tokens = _speech_tokens(title)
    if not title_tokens:
        return script
    matches = list(re.finditer(r"\w+", script, flags=re.UNICODE))
    if len(matches) < len(title_tokens):
        return script
    prefix: list[str] = []
    for match in matches[: len(title_tokens)]:
        token = _speech_tokens(match.group(0))
        if token:
            prefix.append(token[0])
    if prefix != title_tokens:
        return script
    cut_at = matches[len(title_tokens) - 1].end()
    while cut_at < len(script) and script[cut_at] in " \t\r\n.,:;!?-":
        cut_at += 1
    return script[cut_at:].strip()


def _ensure_enough_context(
    narration: str,
    *,
    context: str,
    min_words: int = DEFAULT_MIN_NARRATION_WORDS,
    max_words: int = DEFAULT_MAX_NARRATION_WORDS,
    min_sentences: int = DEFAULT_MIN_NARRATION_SENTENCES,
    max_sentences: int = DEFAULT_MAX_NARRATION_SENTENCES,
) -> str:
    """Append missing article context when AI returns an overly short script."""
    narration = _clean_multiline(narration)
    if (
        len(_speech_tokens(narration)) >= min_words
        and _sentence_count(narration) >= min_sentences
    ) or not context:
        return narration

    parts = [narration] if narration else []
    seen = {" ".join(_speech_tokens(sentence)) for sentence in _split_sentences(narration)}
    for sentence in _split_sentences(context):
        sentence = _polish_narration_sentence(sentence)
        folded = " ".join(_speech_tokens(sentence))
        if not folded or folded in seen or _is_near_duplicate_sentence(sentence, seen):
            continue
        candidate = " ".join([*parts, sentence]).strip()
        if len(_speech_tokens(candidate)) > max_words or _sentence_count(candidate) > max_sentences:
            continue
        parts.append(sentence)
        seen.add(folded)
        if (
            len(_speech_tokens(candidate)) >= max_words
            or _sentence_count(candidate) >= max_sentences
        ):
            break
    return _dedupe_narration_repetition(" ".join(parts).strip() or narration)

def _compact_narration(
    narration: str,
    *,
    title: str,
    hook: str,
    required_context: str = "",
    closing_question: str = "",
    min_words: int = DEFAULT_MIN_NARRATION_WORDS,
    max_words: int = DEFAULT_MAX_NARRATION_WORDS,
    min_sentences: int = DEFAULT_MIN_NARRATION_SENTENCES,
    max_sentences: int = DEFAULT_MAX_NARRATION_SENTENCES,
) -> str:
    """Keep narration tight while preserving the source title and key facts."""
    closing_sentence = _closing_question_for_script(closing_question, narration)
    with_closing = _append_closing_question(narration, closing_sentence, max_words=max_words)
    narration = with_closing

    title_sentence = _sentence_end_title(title)
    hook_sentence = _sentence_end(hook)
    body = narration
    for prefix in (title_sentence, hook_sentence):
        if prefix and body.startswith(prefix):
            body = body[len(prefix):].strip()
    sentences = _split_sentences(body)

    selected: list[tuple[int, str]] = []
    seen: set[str] = {
        folded
        for folded in (
            " ".join(_speech_tokens(title_sentence)),
            " ".join(_speech_tokens(hook_sentence)),
        )
        if folded
    }

    def current_script(extra: str | None = None) -> str:
        selected_parts = [sentence for _, sentence in sorted(selected)]
        parts = [title_sentence, hook_sentence, *selected_parts]
        if extra:
            parts.append(extra)
        if closing_sentence:
            parts.append(closing_sentence)
        return " ".join(part for part in parts if part).strip()

    for required_index, required_sentence in enumerate(
        _essential_context_sentences(required_context)
    ):
        sentence = _polish_narration_sentence(required_sentence)
        folded = " ".join(_speech_tokens(sentence))
        if (
            not folded
            or folded in seen
            or _is_near_duplicate_sentence(sentence, seen)
        ):
            continue
        candidate = current_script(sentence)
        if (
            len(_speech_tokens(candidate)) > max_words
            or _sentence_count(candidate) > max_sentences
        ):
            continue
        seen.add(folded)
        selected.append((-100 + required_index, sentence))

    def try_add(index: int, *, force: bool = False) -> bool:
        if index < 0 or index >= len(sentences):
            return False
        sentence = _polish_narration_sentence(sentences[index])
        folded = " ".join(_speech_tokens(sentence))
        if (
            not folded
            or folded in seen
            or _is_low_value_sentence(sentence)
            or _is_near_duplicate_sentence(sentence, seen)
        ):
            return False
        candidate = current_script(sentence)
        if (
            (
                len(_speech_tokens(candidate)) > max_words
                or _sentence_count(candidate) > max_sentences
            )
            and not force
        ):
            return False
        seen.add(folded)
        selected.append((index, sentence))
        return True

    if sentences:
        try_add(0)

    ranked_indices = sorted(
        range(len(sentences)),
        key=lambda idx: (
            _sentence_priority(sentences[idx]),
            len(_speech_tokens(sentences[idx])),
        ),
        reverse=True,
    )

    for index in ranked_indices:
        if _sentence_priority(sentences[index]) >= 3:
            try_add(index)

    for index in range(len(sentences)):
        if (
            len(_speech_tokens(current_script())) >= min_words
            and _sentence_count(current_script()) >= min_sentences
        ):
            break
        try_add(index)

    for index in ranked_indices:
        if (
            len(_speech_tokens(current_script())) >= max_words
            or _sentence_count(current_script()) >= max_sentences
        ):
            break
        if _sentence_priority(sentences[index]) >= 2:
            try_add(index)

    if not selected and sentences:
        try_add(0, force=True)

    compact_parts: list[str] = []
    for part in (
        title_sentence,
        hook_sentence,
        *(sentence for _, sentence in sorted(selected)),
        closing_sentence,
    ):
        if not part:
            continue
        candidate = " ".join([*compact_parts, part]).strip()
        if compact_parts and (
            len(_speech_tokens(candidate)) > max_words
            or _sentence_count(candidate) > max_sentences
        ):
            continue
        compact_parts.append(part)
    if closing_sentence and closing_sentence not in compact_parts:
        while len(compact_parts) > 2:
            candidate = " ".join([*compact_parts, closing_sentence]).strip()
            if (
                len(_speech_tokens(candidate)) <= max_words
                and _sentence_count(candidate) <= max_sentences
            ):
                compact_parts.append(closing_sentence)
                break
            compact_parts.pop()
        if closing_sentence not in compact_parts:
            compact_parts.append(closing_sentence)
    return _dedupe_narration_repetition(" ".join(compact_parts).strip() or narration)


def _essential_context_sentences(context: str, *, limit: int = 3) -> list[str]:
    """Pick the key summary facts that should survive script compaction."""
    ranked: list[tuple[int, int, str]] = []
    for index, raw_sentence in enumerate(_split_sentences(context)):
        sentence = _polish_narration_sentence(raw_sentence)
        if not sentence or _is_low_value_sentence(sentence):
            continue
        score = _sentence_priority(sentence)
        if index <= 2:
            score += 2
        ranked.append((score, -index, sentence))

    if not ranked:
        return []

    selected = sorted(ranked, reverse=True)[:limit]
    return [
        sentence
        for _score, _neg_index, sentence in sorted(
            selected,
            key=lambda item: item[1],
            reverse=True,
        )
    ]

def _dedupe_narration_repetition(text: str) -> str:
    """Remove accidental repeated words, short phrases, and duplicate sentences."""
    cleaned = _collapse_adjacent_repeated_phrases(_clean_multiline(text))
    sentences = _split_sentences(cleaned)
    if not sentences:
        return cleaned
    parts: list[str] = []
    seen: set[str] = set()
    for sentence in sentences:
        sentence = _polish_narration_sentence(sentence)
        folded = " ".join(_speech_tokens(sentence))
        if (
            not folded
            or folded in seen
            or _is_low_value_sentence(sentence)
            or _is_near_duplicate_sentence(sentence, seen)
        ):
            continue
        seen.add(folded)
        parts.append(sentence)
    return " ".join(parts).strip()

def _polish_narration_sentence(sentence: str) -> str:
    raw = _clean(sentence)
    lowered = raw.casefold()
    if lowered.startswith("thông tin này") and len(_speech_tokens(raw)) <= 20 and not any(
        term in lowered for term in ("vì", "ảnh hưởng", "nguy cơ", "khiến", "do", "theo")
    ):
        return ""
    sentence = _collapse_adjacent_repeated_phrases(sentence)
    sentence = re.sub(r"\bthông tin này\b\s*(?:với\s+cùng\s*)?", "", sentence, flags=re.IGNORECASE)
    sentence = re.sub(r"\s+([,.;:!?])", r"\1", sentence)
    sentence = re.sub(r"\s{2,}", " ", sentence).strip(" ,;:")
    return _sentence_end(sentence) if sentence else ""

def _is_low_value_sentence(sentence: str) -> bool:
    lowered = _clean(sentence).casefold()
    if not lowered:
        return True
    if lowered.startswith(("đó là lý do", "đây là lý do")) and not _NUMBER_RE.search(sentence):
        return True
    if any(pattern.search(lowered) for pattern in _GENERIC_FILLER_PATTERNS):
        tokens = _speech_tokens(lowered)
        has_fact_marker = bool(_NUMBER_RE.search(sentence)) or any(
            term in lowered
            for term in (
                "công an",
                "ủy ban",
                "theo",
                "cho biết",
                "nam phi",
                "bờ biển",
                "morocco",
                "cape verde",
                "hà nội",
                "tp",
            )
        )
        return len(tokens) <= 18 or not has_fact_marker
    return False

def _is_near_duplicate_sentence(sentence: str, seen: set[str]) -> bool:
    if _is_generated_hook_sentence(sentence):
        return False
    if _sentence_priority(sentence) >= 6:
        return False
    tokens = _speech_tokens(sentence)
    if len(tokens) < 5:
        return False
    token_set = set(tokens)
    if not token_set:
        return False
    for existing in seen:
        existing_tokens = existing.split()
        if len(existing_tokens) < 5:
            continue
        existing_set = set(existing_tokens)
        if {"châu", "phi", "world", "cup"}.issubset(token_set) and {
            "châu",
            "phi",
            "world",
            "cup",
        }.issubset(existing_set):
            return True
        overlap = len(token_set & existing_set)
        shorter = max(1, min(len(token_set), len(existing_set)))
        if overlap / shorter >= 0.72:
            return True
    return False

def _is_generated_hook_sentence(sentence: str) -> bool:
    lowered = _clean(sentence).casefold()
    return lowered.startswith(
        (
            "tin mới về ",
            "tin thể thao này ",
            "tin sức khỏe này ",
            "vụ việc về ",
            "tin này có thể ",
        )
    )

def _collapse_adjacent_repeated_phrases(text: str) -> str:
    cleaned = _clean_multiline(text)
    if not cleaned:
        return ""
    phrase = r"([^\W_]+(?:\s+[^\W_]+){0,3})"
    multi_word_phrase = r"([^\W_]+(?:\s+[^\W_]+){1,3})"
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = re.sub(
            rf"(?<!\w)\b{phrase}\b\s*[,;:]\s*\b\1\b(?!\w)",
            r"\1",
            cleaned,
            flags=re.IGNORECASE | re.UNICODE,
        )
        cleaned = re.sub(
            rf"(?<!\w)\b{multi_word_phrase}\b\s+\b\1\b(?!\w)",
            r"\1",
            cleaned,
            flags=re.IGNORECASE | re.UNICODE,
        )
        cleaned = re.sub(
            r"(?<!\w)\b(\d+(?:\s+\d+){0,2})\b\s+\b\1\b(?!\w)",
            r"\1",
            cleaned,
            flags=re.IGNORECASE | re.UNICODE,
        )
        cleaned = re.sub(
            r"(?<!\w)\b([^\W_]+)\b\s+\b\1\b(?!\w)",
            _collapse_repeated_word_match,
            cleaned,
            flags=re.IGNORECASE | re.UNICODE,
        )
    return re.sub(r"\s{2,}", " ", cleaned).strip()

def _collapse_repeated_word_match(match: re.Match[str]) -> str:
    word = match.group(1)
    if word.casefold() in _REPEATED_WORD_EXCEPTIONS:
        return match.group(0)
    return word

def _build_closing_question(title: str, context: str) -> str:
    return ""


def _is_sports_topic(text: str) -> bool:
    lowered = str(text or "").casefold()
    strong_phrases = (
        "world cup",
        "bóng đá",
        "knock-out",
        "đội tuyển",
        "cầu thủ",
        "tỷ số",
        "vòng bảng",
        "bán kết",
        "chung kết",
    )
    if any(phrase in lowered for phrase in strong_phrases):
        return True
    tokens = set(_speech_tokens(lowered))
    return "trận" in tokens and bool(tokens & {"đấu", "bóng", "đội", "hiệp", "sân"})


def _is_economy_topic(text: str) -> bool:
    lowered = str(text or "").casefold()
    phrases = (
        "giá vàng",
        "giá xăng",
        "giá dầu",
        "giá điện",
        "tỷ giá",
        "lãi suất",
        "tiền lương",
        "thu nhập",
        "thị trường",
        "doanh nghiệp",
        "kinh doanh",
        "phân phối xăng dầu",
    )
    return any(phrase in lowered for phrase in phrases)


def _is_health_topic(text: str) -> bool:
    lowered = str(text or "").casefold()
    phrases = (
        "sức khỏe",
        "bệnh nhân",
        "dịch bệnh",
        "thuốc điều trị",
        "tiểu đường",
        "ung thư",
        "bác sĩ",
        "y tế",
        "vaccine",
        "vắc xin",
    )
    return any(phrase in lowered for phrase in phrases)

def _closing_question_for_script(question: str, narration: str) -> str:
    if not question or _has_closing_question(narration):
        return ""
    question = _clean(question)
    if not question:
        return ""
    return question if question.endswith("?") else f"{question}?"

def _append_closing_question(text: str, question: str, *, max_words: int) -> str:
    if not question:
        return text
    candidate = f"{_clean_multiline(text)} {question}".strip()
    if len(_speech_tokens(candidate)) <= max_words:
        return candidate
    return text


def _ensure_closing_question_last(text: str, question: str) -> str:
    closing = _clean(question)
    if not closing:
        return _clean_multiline(text)
    closing = closing if closing.endswith("?") else f"{closing}?"
    closing_key = " ".join(_speech_tokens(closing))
    kept = [
        sentence
        for sentence in _split_sentences(text)
        if not sentence.rstrip().endswith("?")
        and " ".join(_speech_tokens(sentence)) != closing_key
    ]
    return _clean_multiline(" ".join([*kept, closing]))

def _has_closing_question(text: str) -> bool:
    return "?" in _clean_multiline(text)[-180:]

def _split_sentences(text: str) -> list[str]:
    protected = _protect_sentence_abbreviations(_clean_multiline(text))
    parts = re.split(r"(?<=[.!?])\s+", protected)
    return [
        _sentence_end(_restore_sentence_abbreviations(part.strip()))
        for part in parts
        if part.strip()
    ]

def _protect_sentence_abbreviations(text: str) -> str:
    protected = str(text or "")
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

def _restore_sentence_abbreviations(text: str) -> str:
    return str(text or "").replace("<DOT>", ".")

def _sentence_count(text: str) -> int:
    return len(_split_sentences(text))


def _sentence_priority(sentence: str) -> int:
    lowered = sentence.casefold()
    score = 0
    if _NUMBER_RE.search(sentence):
        score += 4
    if any(term in lowered for term in ("vì", "do", "khiến", "ảnh hưởng", "nguy cơ", "cảnh báo", "đáng chú ý")):
        score += 3
    if any(
        term in lowered
        for term in (
            "ban tổ chức",
            "người dân",
            "người lao động",
            "công nhân",
            "người hâm mộ",
            "giá thuê",
            "thu nhập thấp",
            "tiếp cận",
            "thể lực",
            "phạt nguội",
        )
    ):
        score += 3
    if any(term in lowered for term in ("theo", "nguồn", "cho biết", "cơ quan", "chuyên gia", "ban tổ chức")):
        score += 2
    if len(_speech_tokens(sentence)) <= 22:
        score += 1
    return score


def _estimate_hook_seconds(hook: str) -> float:
    words = len(_speech_tokens(hook))
    # Natural Vietnamese news TTS is around 2.6 words/s. Clamp to a short-form
    # opener so the first visual switches promptly after the hook.
    return round(max(2.2, min(4.8, words / 2.6 + 0.35)), 2)


def _first_strong_number(text: str) -> str:
    for match in _NUMBER_RE.finditer(text or ""):
        number = match.group(0).strip()
        if not _is_date_or_time_number(text, match) and _is_strong_number(number):
            return number
    return ""


def _is_date_or_time_number(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - 1) : match.start()]
    after = text[match.end() : match.end() + 1]
    return before in "/-hH:" or after in "/-hH:"


def _is_strong_number(number: str) -> bool:
    lowered = number.casefold()
    if any(unit in lowered for unit in ("%", "tỷ", "triệu", "nghìn", "usd", "vnd", "km", "ha", "ca", "người", "trận", "tuyến", "năm")):
        return True
    digits = re.sub(r"\D", "", lowered)
    if len(digits) == 4 and 1900 <= int(digits) <= 2099:
        return False
    return len(digits) >= 2


def _compact_subject(text: str) -> str:
    cleaned = _clean(text)
    cleaned = re.sub(r"\b(?:vì sao|ra sao|như thế nào)\b", "", cleaned, flags=re.IGNORECASE)
    words = cleaned.strip(" -:;,.").split()
    if not words:
        return "sự việc này"
    subject = " ".join(words[:8]).strip(" -:;,.")
    return subject[:80] or "sự việc này"


def _topic_subject(text: str) -> str:
    cleaned = _clean(text)
    lowered = cleaned.casefold()
    if "tiểu đường" in lowered:
        return "tiểu đường type 1" if "type 1" in lowered else "tiểu đường"
    if "world cup" in lowered:
        year = re.search(r"world cup\s+\d{4}", lowered)
        return year.group(0).upper() if year else "World Cup"
    if "metro" in lowered:
        return "các tuyến metro"
    if "giá vàng" in lowered:
        return "giá vàng"
    if "lãi suất" in lowered:
        return "lãi suất"
    if _mentions_ai_topic(cleaned):
        return "AI"
    return ""


def _mentions_ai_topic(text: str) -> bool:
    cleaned = _clean(text)
    return "trí tuệ nhân tạo" in cleaned.casefold() or bool(
        re.search(r"(?<!\w)A\.?I\.?(?!\w)", cleaned)
    )


def _limit_words(text: str, limit: int) -> str:
    words = _clean(text).split()
    if len(words) <= limit:
        return " ".join(words)
    return " ".join(words[:limit]).rstrip(" ,;:")


def _sentence_end(value: str) -> str:
    text = _clean(value)
    if not text:
        return ""
    if text[-1] in _SENTENCE_END:
        return text
    return f"{text}."


def _sentence_end_title(value: str) -> str:
    text = _clean_title(value)
    if not text:
        return ""
    if text[-1] in _SENTENCE_END:
        return text
    return f"{text}."


def _clean(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return _NOISY_PREFIX_RE.sub("", text).strip()


def _clean_title(value: Any) -> str:
    """Keep the source headline text intact for spoken opening titles."""
    return _NOISY_PREFIX_RE.sub("", str(value or "").strip()).strip()


def _clean_multiline(value: Any) -> str:
    lines = [_clean(line) for line in str(value or "").splitlines()]
    return " ".join(line for line in lines if line).strip()


def _starts_with_same_speech(text: str, prefix: str) -> bool:
    prefix_tokens = _speech_tokens(prefix)
    if not prefix_tokens:
        return False
    text_tokens = _speech_tokens(text)
    return text_tokens[: len(prefix_tokens)] == prefix_tokens


def _speech_tokens(value: str) -> list[str]:
    normalized = "".join(ch.casefold() if ch.isalnum() else " " for ch in str(value or ""))
    return [token for token in normalized.split() if token]
