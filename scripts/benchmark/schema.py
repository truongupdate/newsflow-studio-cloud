"""Output schema + prompt builder for the model benchmark.

File: scripts/benchmark/schema.py
Purpose: Define the strict JSON contract every benchmarked model must return
    for a short-form video script, and build the system/user prompts that
    request it. The schema covers the full deliverable set the product needs:
    hook, body, ending, CTA, complete voice-over, social caption, hashtags, and
    a per-scene breakdown (duration + visual prompt + voice-over line).
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

# Word-count targets per duration (min, max). 45s interpolates the existing
# 30s/60s presets from app.core.constants.SCRIPT_WORD_RANGES.
WORD_RANGES: dict[int, tuple[int, int]] = {
    30: (80, 100),
    45: (120, 150),
    60: (160, 200),
}

# Maximum consecutive verbatim words allowed from the source (Property 5).
MAX_VERBATIM_WORDS = 10

_ANCHOR_WORD_RE = re.compile(r"[\wÀ-ỹĐđ/%.-]+", re.UNICODE)
_NUMBER_RE = re.compile(
    r"\b\d+(?:[.,/:-]\d+)*(?:%|[A-Za-zÀ-ỹĐđ]+)?(?=\W|$)",
    re.UNICODE,
)
_ANCHOR_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "today",
    "news", "article", "video", "people", "content", "update",
    "ngay", "hom", "nay", "cho", "biet", "duoc", "sau", "trong",
    "cua", "voi", "mot", "cac", "nhung", "nguoi", "thong", "tin",
    "bai", "bao", "hinh", "anh", "dang", "theo", "doi", "tai",
    "giai", "thich", "la", "va", "diem", "can", "moc",
}


@dataclass(frozen=True)
class BenchmarkArticle:
    """A source article used as the standard benchmark input.

    Attributes:
        title: Article headline.
        content: Cleaned body text.
        language: Source language code (scripts are kept in this language).
    """

    title: str
    content: str
    language: str


# The exact JSON shape each model must emit. Kept in the prompt verbatim.
JSON_TEMPLATE = """{
  "title": "<video title, <= 60 chars>",
  "hook": "<1-2 sentence opening that sparks curiosity>",
  "body": "<main narration: summarize, keep key facts, drop filler>",
  "ending": "<1 concluding sentence>",
  "cta": "<1 call-to-action sentence>",
  "voice_over": "<the COMPLETE spoken narration = hook + body + ending + cta>",
  "caption": "<social caption for TikTok/Facebook/Reels with emojis>",
  "hashtags": ["#tag1", "#tag2", "... 10 to 15 total"],
  "scenes": [
    {
      "duration": <int seconds>,
      "visual_prompt": "<concrete visual / b-roll description for this scene>",
      "voice_over": "<the exact voice-over line spoken during this scene>"
    }
  ]
}"""

def _plain_token(text: str) -> str:
    folded = unicodedata.normalize("NFD", text.lower())
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return stripped.replace("đ", "d")

def _is_anchor_stopword(token: str) -> bool:
    return _plain_token(token).strip(".,;:!?()[]{}\"'") in _ANCHOR_STOPWORDS

def _is_capitalized_word(token: str) -> bool:
    return bool(token) and token[0].isupper() and any(ch.isalpha() for ch in token)

def _source_anchors(title: str, content: str, *, limit: int = 24) -> list[str]:
    """Extract concrete numbers, names, places, and topical terms to preserve."""
    text = f"{title}\n{content}".strip()
    number_anchors: list[str] = []
    name_anchors: list[str] = []
    term_anchors: list[str] = []

    number_anchors.extend(match.group(0) for match in _NUMBER_RE.finditer(text))

    tokens = [
        token.strip(" ,.;:!?()[]{}\"'")
        for token in _ANCHOR_WORD_RE.findall(text)
    ]
    tokens = [token for token in tokens if token]
    covered_until = 0
    for index, token in enumerate(tokens):
        if index < covered_until:
            continue
        if not _is_capitalized_word(token) or _is_anchor_stopword(token):
            continue
        phrase = [token]
        cursor = index + 1
        while cursor < len(tokens) and len(phrase) < 7:
            nxt = tokens[cursor]
            if _is_anchor_stopword(nxt):
                break
            if _NUMBER_RE.fullmatch(nxt) or any(ch.isalpha() for ch in nxt):
                phrase.append(nxt)
                cursor += 1
                continue
            break
        if len(phrase) >= 2:
            name_anchors.append(" ".join(phrase))
            covered_until = cursor

    topical_tokens = [
        token
        for token in tokens
        if len(token) >= 3
        and not _NUMBER_RE.fullmatch(token)
        and not _is_anchor_stopword(token)
    ]
    topical_bigrams = Counter(
        f"{left} {right}"
        for left, right in zip(tokens, tokens[1:], strict=False)
        if len(left) >= 3
        and len(right) >= 3
        and not _NUMBER_RE.fullmatch(left)
        and not _NUMBER_RE.fullmatch(right)
        and not _is_anchor_stopword(left)
        and not _is_anchor_stopword(right)
        and _plain_token(left) != _plain_token(right)
    )
    term_anchors.extend(term for term, _count in topical_bigrams.most_common(16))

    salient = Counter(
        token for token in topical_tokens if len(token) >= 4
    )
    term_anchors.extend(token for token, _count in salient.most_common(10))

    clean: list[str] = []
    seen: set[str] = set()
    anchors = [
        *number_anchors[:5],
        *name_anchors[:6],
        *term_anchors[:16],
        *number_anchors[5:],
    ]
    for anchor in anchors:
        value = " ".join(anchor.strip(" ,.;:!?()[]{}\"'").split())
        key = _plain_token(value)
        if not value or key in seen:
            continue
        clean.append(value)
        seen.add(key)
        if len(clean) >= limit:
            break
    return clean


def build_system_prompt(duration_s: int, language: str) -> str:
    """Build the system prompt for a given target duration and language.

    Args:
        duration_s: Target video length in seconds (30, 45, or 60).
        language: Language code the script must stay in.

    Returns:
        The system prompt string.
    """
    low, high = WORD_RANGES[duration_s]
    return (
        "You are an expert short-form news scriptwriter for vertical video "
        "(TikTok / Reels / Shorts). "
        "Optimize for an average score above 8.5/10 across content accuracy, "
        "hook quality, voice-over naturalness, virality, and ready-to-use. "
        f"Write everything in language code '{language}' and never switch "
        "languages. "
        f"The video target length is {duration_s} seconds, so the complete "
        f"voice_over must be {low}-{high} words. "
        f"HARD VOICE-OVER WORD LIMIT: voice_over must be {low}-{high} words; "
        f"do not exceed {high} words and do not go below {low} words. "
        "Count voice_over words silently; if the draft is outside the band, "
        "rewrite shorter before outputting JSON. "
        "Use the source anchors from the user message: preserve at least 5 "
        "concrete anchors across hook/body/ending when available, including a "
        "number, name, location, date, organization, health term, object, or "
        "direct consequence from the article. "
        "Make the hook 4-18 words, include one true source anchor when possible, "
        "and prefer a question mark, warning, or consequence over a generic "
        "summary. Keep spoken sentences tight; the average sentence should be "
        "6-20 words. "
        "Rewrite in an original, punchy, viral style; never copy more than "
        f"{MAX_VERBATIM_WORDS} consecutive words from the source article. "
        "The scenes array must cover the whole video: the sum of scene "
        f"durations should be about {duration_s} seconds, and concatenating "
        "every scene's voice_over must reproduce the full voice_over field. "
        "Provide 10-15 hashtags. "
        "You MUST respond with a single valid JSON object and nothing else, "
        "matching this EXACT schema (all fields required):\n"
        f"{JSON_TEMPLATE}\n"
        "Do not add, rename, or nest keys. Do not wrap the JSON in prose."
    )


def build_user_prompt(article: BenchmarkArticle) -> str:
    """Build the user prompt carrying the source article.

    Args:
        article: The benchmark source article.

    Returns:
        The user prompt string.
    """
    anchors = _source_anchors(article.title, article.content)
    anchor_block = ""
    if anchors:
        anchor_block = (
            "\n\nSOURCE ANCHORS / Moc thong tin phai giu:\n"
            + "; ".join(anchors)
        )
    return f"TITLE: {article.title}{anchor_block}\n\nCONTENT:\n{article.content}"
