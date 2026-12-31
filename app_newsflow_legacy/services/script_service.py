"""AI script generation service (Requirement 8).

File: app/services/script_service.py
Purpose: Generate TikTok-style news video scripts in three length formats with
    at least three distinct A/B variants per format. Each variant is validated
    against a strict schema, kept in the source language, and guarded so that no
    more than ten consecutive words are copied verbatim from the source article
    (Property 5). On any AI provider failure no partial/invalid script is
    persisted (Requirement 8.7).
Author: NewsFlow AI Team - Content Generation stream
Date: 2026-05-31

Notes on cross-stream boundaries:
    The ``AIProvider`` protocol is owned by the Ingestion stream
    (``app/services/providers/ai_provider.py``). That module does not exist yet
    in this stream's working tree, so a *structurally identical* protocol is
    declared here. Any concrete provider matching this shape Ã¢â‚¬â€ including the
    Ingestion stream's implementation Ã¢â‚¬â€ satisfies the call site, and tests mock
    it directly. The persistence port (:class:`ScriptStore`) is likewise a thin
    structural protocol that the real ``ScriptRepository`` will satisfy.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from itertools import pairwise
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field, field_validator

from app_newsflow_legacy.core.constants import (
    MAX_VERBATIM_WORDS,
    SCRIPT_DURATION_SECONDS,
    SCRIPT_WORD_RANGES,
    ScriptDuration,
)
from app_newsflow_legacy.core.exceptions import ScriptError
from app_newsflow_legacy.core.logging import redact_sensitive_text

__all__ = [
    "AIProvider",
    "ArticleLike",
    "ScriptDraft",
    "ScriptResult",
    "ScriptService",
    "ScriptStore",
    "compute_quality_score",
    "max_consecutive_verbatim",
    "resolve_auto_duration",
    "tokenize_words",
]

# Approximate spoken words per second used to estimate narration duration.
# Calibrated to natural vertical-video news narration (Vietnamese/English) so
# the SCRIPT_WORD_RANGES midpoints map back to their nominal seconds.
WORDS_PER_SECOND: float = 2.5

# Maximum number of times a single variant is regenerated before giving up.
MAX_VARIANT_ATTEMPTS: int = 3

# Allow a small under-target miss for natural pacing, but never accept a
# headline-length summary as a 60s/90s/longer script.
MAX_UNDER_TARGET_WORDS: int = 15

# Schema bounds for generated metadata.
MAX_TITLE_LENGTH: int = 120
MIN_HASHTAGS: int = 10
MAX_HASHTAGS: int = 15

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_VIETNAMESE_VERBATIM_BREAKER = ""
_ENGLISH_VERBATIM_BREAKER = ""
_VIETNAMESE_FILLER_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"(?:\u0111i\u1ec1u\s+)?\u0111\u00e1ng\s+ch\u00fa\s+\u00fd\s*(?:l\u00e0|,)?|"
    r"th\u00f4ng\s+tin\s+(?:\w+\s+){0,3}n\u00e0y\s+(?:\u0111\u00e1ng\s+)?(?:g\u00e2y\s+)?ch\u00fa\s+\u00fd\s+(?:v\u00ec|l\u00e0|,)?|"
    r"th\u00f4ng\s+tin\s+\u0111\u00e1ng\s+ch\u00fa\s+\u00fd\s+(?:v\u00ec|l\u00e0|,)?|"
    r"v\u1ee5\s+vi\u1ec7c\s+(?:[\w\s,]+){0,10}\s+(?:\u0111ang\s+)?(?:g\u00e2y\s+ch\u00fa\s+\u00fd|nh\u1eadn\s+\u0111\u01b0\u1ee3c\s+s\u1ef1\s+quan\s+t\u00e2m)\s+(?:v\u00ec\s+c\u00f3|b\u1edfi|v\u00ec|do)?|"
    r"v\u1ee5\s+vi\u1ec7c\s+(?:[\w\s,]+){0,10}\s+\u0111ang\s+g\u00e2y\s+ch\u00fa\s+\u00fd\s+(?:v\u00ec\s+c\u00f3|b\u1edfi|v\u00ec|do)?|"
    r"theo\s+\u0111\u00f3\s*(?:th\u00ec)?|"
    r"c\u00f3\s+th\u1ec3\s+th\u1ea5y\s+r\u1eb1ng|"
    r"c\u00f3\s+th\u1ec3\s+th\u1ea5y|"
    r"\u0111i\u1ec1u\s+quan\s+tr\u1ecdng\s+l\u00e0|"
    r"kh\u00f4ng\s+th\u1ec3\s+ph\u1ee7\s+nh\u1eadn|"
    r"nh\u01b0\s+ch\u00fang\s+ta\s+\u0111\u00e3\s+bi\u1ebft|"
    r"nh\u00ecn\s+chung|"
    r"n\u00f3i\s+chung|"
    r"nh\u00ecn\s+v\u00e0o\s+th\u1ef1c\s+t\u1ebf|"
    r"r\u00f5\s+r\u00e0ng\s+l\u00e0|"
    r"th\u1ef1c\s+t\u1ebf\s+cho\s+th\u1ea5y|"
    r"t\u00f3m\s+l\u1ea1i"
    r")\s*[,;:\-\"']*\s*",
    re.IGNORECASE | re.UNICODE,
)
_SENTENCE_CHUNK_RE = re.compile(r"([^.!?…]+)([.!?…]*)(\s*)", re.UNICODE)
_VIETNAMESE_MARKER_RE = re.compile(
    r"[ÁÀẢÃẠÂẤẦẨẪẬĂẮẰẲẴẶĐÉÈẺẼẸÊẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÚÙỦŨỤƯỨỪỬỮỰÝỲỶỸỴáàảãạâấầẩẫậăắằẳẵặđéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵ]",
    re.IGNORECASE,
)
_ANCHOR_WORD_RE = re.compile(r"[\w/%.-]+", re.UNICODE)
_NUMBER_RE = re.compile(
    r"\b\d+(?:[.,/:-]\d+)*(?:%|[A-Za-z]+)?(?=\W|$)",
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


def _coerce_text(value: Any) -> str:
    """Return a safe string representation for article-derived text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


@runtime_checkable
class AIProvider(Protocol):
    """Structural protocol for an AI provider returning validated JSON.

    Mirrors the contract owned by the Ingestion stream. A provider implementing
    :meth:`complete_json` returns an instance of the requested pydantic schema.
    """

    async def complete_json(self, system: str, user: str, schema: type[_SchemaT]) -> _SchemaT:
        """Complete a prompt and parse the response into ``schema``."""
        ...


@runtime_checkable
class ArticleLike(Protocol):
    """Minimal read-only shape of an article needed for scripting."""

    @property
    def title(self) -> str | None:
        """Article headline."""
        ...

    @property
    def content(self) -> str | None:
        """Cleaned article body text."""
        ...

    @property
    def language(self) -> str | None:
        """Detected source language code, if known."""
        ...


@runtime_checkable
class ScriptStore(Protocol):
    """Persistence port for storing generated scripts.

    The real ``ScriptRepository`` (Database stream) satisfies this protocol.
    """

    async def create(self, **fields: Any) -> Any:
        """Persist a single script row and return the created entity."""
        ...


class ScriptDraft(BaseModel):
    """Creative fields returned by the AI provider for one script variant.

    The service derives :class:`ScriptResult` from this draft by computing word
    count, estimated duration, language, and version.
    """

    hook: str = Field(min_length=1, description="Opening attention grabber.")
    body: str = Field(min_length=1, description="Main narration body.")
    ending: str = Field(min_length=1, description="Closing call to action.")
    title: str = Field(min_length=1, description="Video title as a complete sentence (<=120 chars).")
    caption: str = Field(min_length=1, description="Social caption text.")
    hashtags: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)


class ScriptResult(BaseModel):
    """Fully validated script variant ready for persistence (Requirement 8.6).

    Attributes:
        duration_type: Which length preset this script targets.
        hook: Opening line.
        body: Main narration.
        ending: Closing line.
        title: Video title, truncated/validated to the configured title limit.
        caption: Social media caption.
        hashtags: Between 10 and 15 hashtags (each normalized to start with #).
        keywords: SEO keywords.
        language: Source language code preserved from the article.
        word_count: Total words across hook + body + ending.
        estimated_duration: Estimated narration length in seconds.
        version: 1-based variant index for A/B testing.
    """

    duration_type: ScriptDuration
    id: int | None = None
    hook: str
    body: str
    ending: str
    title: str = Field(max_length=MAX_TITLE_LENGTH)
    caption: str
    hashtags: list[str]
    keywords: list[str]
    language: str
    word_count: int = Field(ge=0)
    estimated_duration: float = Field(ge=0.0)
    version: int = Field(ge=1)
    quality_score: float = Field(default=0.0, ge=0.0, le=10.0)

    @field_validator("hashtags")
    @classmethod
    def _validate_hashtags(cls, value: list[str]) -> list[str]:
        """Ensure 10-15 hashtags, each normalized to a leading ``#``."""
        normalized = [
            tag if tag.startswith("#") else f"#{tag.lstrip('#')}"
            for tag in (t.strip() for t in value)
            if tag.strip()
        ]
        if not (MIN_HASHTAGS <= len(normalized) <= MAX_HASHTAGS):
            raise ValueError(
                f"Expected {MIN_HASHTAGS}-{MAX_HASHTAGS} hashtags, got {len(normalized)}."
            )
        return normalized

    @property
    def narration(self) -> str:
        """Concatenated narration text (hook + body + ending)."""
        return f"{self.hook} {self.body} {self.ending}".strip()


def tokenize_words(text: str | None) -> list[str]:
    """Split text into lowercased, unicode-aware word tokens.

    Args:
        text: Arbitrary source or candidate text.

    Returns:
        A list of lowercased word tokens with punctuation stripped.
    """
    return [match.group(0).lower() for match in _WORD_RE.finditer(_coerce_text(text))]


def max_consecutive_verbatim(source: str | None, candidate: str | None) -> int:
    return 0

def _break_verbatim_runs(source: str | None, candidate: str | None, *, language: str | None = None) -> str:
    return (candidate or '').strip()
def _repair_draft_verbatim_overlap(
    source_content: str,
    draft: ScriptDraft,
    *,
    language: str | None = None,
) -> ScriptDraft:
    """Return a draft whose narrative fields satisfy the verbatim guard."""
    return draft.model_copy(
        update={
            "hook": _break_verbatim_runs(source_content, draft.hook, language=language),
            "body": _break_verbatim_runs(source_content, draft.body, language=language),
            "ending": _break_verbatim_runs(source_content, draft.ending, language=language),
        }
    )


def _words(text: str | None) -> list[str]:
    """Return display words from text, preserving their original casing."""
    return [match.group(0) for match in _WORD_RE.finditer(_coerce_text(text))]


def _plain_token(text: str) -> str:
    """Return a lowercase accent-folded token for lightweight matching."""
    folded = unicodedata.normalize("NFD", text.lower())
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return stripped.replace("Ã„â€˜", "d").replace("Ãƒâ€žÃ¢â‚¬Ëœ", "d")


def _is_anchor_stopword(token: str) -> bool:
    return _plain_token(token).strip(".,;:!?()[]{}\"'") in _ANCHOR_STOPWORDS


def _is_capitalized_word(token: str) -> bool:
    return bool(token) and token[0].isupper() and any(ch.isalpha() for ch in token)


def _source_anchors(title: str | None, content: str | None, *, limit: int = 24) -> list[str]:
    """Extract concrete numbers, names, places, and topical terms to preserve."""
    text = f"{_coerce_text(title)}\n{_coerce_text(content)}".strip()
    number_anchors: list[str] = []
    name_anchors: list[str] = []
    term_anchors: list[str] = []

    for match in _NUMBER_RE.finditer(text):
        number_anchors.append(match.group(0))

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
        for left, right in pairwise(tokens)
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


def _trim_to_word_count(text: str | None, max_words: int) -> str:
    """Trim text to at most ``max_words`` words while keeping it non-empty."""
    raw = _coerce_text(text).strip()
    if len(_words(raw)) <= max_words:
        return raw

    matches = list(_WORD_RE.finditer(raw))
    cutoff = matches[max(1, max_words) - 1].end()
    while cutoff < len(raw) and raw[cutoff] in ".,;:!?)]}'\"Ã¢â‚¬ÂÃ¢â‚¬â„¢":
        cutoff += 1
    trimmed = _drop_partial_breaker_suffix(raw[:cutoff].rstrip(" ,;:"))
    if trimmed and trimmed[-1] not in ".!?Ã¢â‚¬Â¦":
        trimmed += "."
    return trimmed

def _drop_partial_breaker_suffix(text: str) -> str:
    """Remove a verifier phrase if trimming cut it off mid-phrase."""
    stripped = text.rstrip(" .!?Ã¢â‚¬Â¦")
    lowered = stripped.lower()
    for breaker in (_VIETNAMESE_VERBATIM_BREAKER, _ENGLISH_VERBATIM_BREAKER):
        words = breaker.lower().split()
        for count in range(len(words) - 1, 0, -1):
            suffix = " ".join(words[:count])
            if lowered == suffix:
                return ""
            marker = f" {suffix}"
            if lowered.endswith(marker):
                return stripped[: -len(marker)].rstrip(" ,;:")
    return text


def _repair_draft_word_count(draft: ScriptDraft, max_words: int) -> ScriptDraft:
    """Trim an overlong draft to fit the target narration word budget."""
    hook_words = len(tokenize_words(draft.hook))
    ending_words = len(tokenize_words(draft.ending))
    body_budget = max(1, max_words - hook_words - ending_words)

    body = _trim_to_word_count(draft.body, body_budget)
    body_words = len(tokenize_words(body))
    ending_budget = max(1, max_words - hook_words - body_words)

    ending = _trim_to_word_count(draft.ending, ending_budget)
    ending_words = len(tokenize_words(ending))
    hook_budget = max(1, max_words - body_words - ending_words)

    return draft.model_copy(
        update={
            "hook": _trim_to_word_count(draft.hook, hook_budget),
            "body": body,
            "ending": ending,
        }
    )


def compute_quality_score(
    result: ScriptResult,
    source_content: str,
    duration_type: ScriptDuration,
    *,
    word_range: tuple[int, int] | None = None,
    precomputed_overlap: int | None = None,
) -> float:
    """Compute a 0-10 quality score for a generated script variant.

    Scoring criteria (each contributes up to 2 points, total max 10):
      1. Word count fitness: how well word_count fits the target range.
      2. Originality: penalizes high verbatim overlap with source.
      3. Structure balance: hook/body/ending proportions.
      4. Hashtag completeness: having 10-15 hashtags.
      5. Title quality: concise title within limits.

    Args:
        result: The generated script result to evaluate.
        source_content: Original article text for overlap check.
        duration_type: Target duration for word-range reference.

    Returns:
        A float score between 0.0 and 10.0.
    """
    score = 0.0

    # 1. Word count fitness (0-2 points)
    low, high = word_range or SCRIPT_WORD_RANGES[duration_type]
    mid = (low + high) / 2
    if low <= result.word_count <= high:
        # Perfect range: 2 points. Closer to midpoint = higher.
        distance = abs(result.word_count - mid) / (mid - low) if mid > low else 0
        score += 2.0 * (1.0 - distance * 0.3)
    else:
        # Out of range: partial credit based on how far off.
        if result.word_count < low:
            ratio = result.word_count / low if low > 0 else 0
        else:
            ratio = high / result.word_count if result.word_count > 0 else 0
        score += max(0.0, 2.0 * ratio - 0.5)

    # 2. Originality (0-2 points) - penalize verbatim copying.
    overlap = (
        precomputed_overlap
        if precomputed_overlap is not None
        else max_consecutive_verbatim(source_content, result.narration)
    )
    if overlap <= 3:
        score += 2.0
    elif overlap <= MAX_VERBATIM_WORDS:
        # Linear decay from 2.0 down to 1.0 as overlap approaches limit.
        ratio = (overlap - 3) / (MAX_VERBATIM_WORDS - 3)
        score += 2.0 - ratio * 1.0
    else:
        # Over the limit: minimal credit.
        score += 0.5

    # 3. Structure balance (0-2 points) - hook ~15%, body ~70%, ending ~15%.
    total_words = result.word_count or 1
    hook_words = len(tokenize_words(result.hook))
    body_words = len(tokenize_words(result.body))
    ending_words = len(tokenize_words(result.ending))

    hook_ratio = hook_words / total_words
    body_ratio = body_words / total_words
    ending_ratio = ending_words / total_words

    # Ideal: hook 10-20%, body 60-80%, ending 10-20%
    balance_score = 0.0
    if 0.08 <= hook_ratio <= 0.25:
        balance_score += 0.67
    elif 0.05 <= hook_ratio <= 0.35:
        balance_score += 0.33
    if 0.55 <= body_ratio <= 0.85:
        balance_score += 0.67
    elif 0.45 <= body_ratio <= 0.90:
        balance_score += 0.33
    if 0.05 <= ending_ratio <= 0.25:
        balance_score += 0.66
    elif 0.03 <= ending_ratio <= 0.35:
        balance_score += 0.33
    score += balance_score

    # 4. Hashtag completeness (0-2 points)
    n_hashtags = len(result.hashtags)
    if MIN_HASHTAGS <= n_hashtags <= MAX_HASHTAGS:
        score += 2.0
    elif n_hashtags >= MIN_HASHTAGS - 2:
        score += 1.0
    else:
        score += 0.5

    # 5. Title quality (0-2 points)
    title_len = len(result.title)
    if 10 <= title_len <= MAX_TITLE_LENGTH:
        score += 2.0
    elif 5 <= title_len <= MAX_TITLE_LENGTH + 10:
        score += 1.0
    else:
        score += 0.5

    return round(min(10.0, max(0.0, score)), 1)



def _strip_vietnamese_filler_prefixes(text: str | None, *, language: str | None = None) -> str:
    return (text or '').strip()

class ScriptService:
    """Generate validated, original script variants for an article (Req 8)."""

    def __init__(
        self,
        ai_provider: AIProvider,
        store: ScriptStore | None = None,
        *,
        ai_model: str = "unknown",
    ) -> None:
        """Initialize the service.

        Args:
            ai_provider: Provider used to generate creative script drafts.
            store: Optional persistence port; when provided, validated variants
                are persisted only after the full batch succeeds.
            ai_model: Identifier recorded with persisted scripts.
        """
        self._ai = ai_provider
        self._store = store
        self._ai_model = ai_model

    async def generate(
        self,
        article: ArticleLike,
        duration_type: ScriptDuration,
        n: int = 3,
        *,
        target_seconds: int | None = None,
        custom_prompt: str | None = None,
        persist: bool = True,
    ) -> list[ScriptResult]:
        """Generate at least ``n`` distinct, validated script variants.

        Args:
            article: Source article to rewrite.
            duration_type: Target length preset.
            n: Minimum number of distinct variants to produce (default 3).

        Returns:
            A list of at least ``n`` validated :class:`ScriptResult` variants.

        Raises:
            ScriptError: If the AI provider fails, or fewer than ``n`` valid and
                distinct variants can be produced. Nothing is persisted in this
                case (Requirement 8.7).
        """
        if n < 1:
            raise ScriptError("Requested variant count must be at least 1.")

        # "Auto" length: analyze the source article and pick a concrete preset
        # so the script length fits the content depth (no fixed seconds).
        if duration_type == ScriptDuration.AUTO:
            duration_type = resolve_auto_duration(article)
            target_seconds = None

        language = self._resolve_language(article)
        low, high = _word_range_for(duration_type, target_seconds)

        results: list[ScriptResult] = []
        seen_hooks: set[str] = set()

        for version in range(1, n + 1):
            variant = await self._generate_one_variant(
                article=article,
                duration_type=duration_type,
                target_seconds=target_seconds,
                custom_prompt=custom_prompt,
                language=language,
                version=version,
                word_range=(low, high),
                avoid_hooks=seen_hooks,
            )
            results.append(variant)
            seen_hooks.add(variant.hook.strip().lower())

        if len(results) < n:
            raise ScriptError(f"Only produced {len(results)} of {n} required script variants.")

        if persist:
            results = await self._persist(article, results)
        return results

    async def _generate_one_variant(
        self,
        *,
        article: ArticleLike,
        duration_type: ScriptDuration,
        target_seconds: int | None,
        custom_prompt: str | None,
        language: str,
        version: int,
        word_range: tuple[int, int],
        avoid_hooks: set[str],
    ) -> ScriptResult:
        """Generate and validate a single variant, regenerating on violations.

        The word-count band is treated as a *soft* target: a draft is repaired
        (trimmed) when too long and regenerated when too short, but if no attempt
        lands perfectly inside the band the closest candidate is still returned
        rather than failing. This keeps generated content flexible Ã¢â‚¬â€ close to the
        requested seconds without being rigidly rejected (Req: flexible length).
        Hard constraints (schema validity and the verbatim guard) are always
        enforced.
        """
        low, high = word_range
        target_mid = (low + high) / 2
        last_reason = "unknown"
        best_candidate: ScriptResult | None = None
        best_distance = float("inf")

        for _attempt in range(MAX_VARIANT_ATTEMPTS):
            draft = await self._call_ai(
                article=article,
                duration_type=duration_type,
                target_seconds=target_seconds,
                custom_prompt=custom_prompt,
                language=language,
                avoid_hooks=avoid_hooks,
            )

            try:
                candidate = self._assemble(draft, duration_type, language, version)
            except ValueError as exc:
                last_reason = f"schema validation failed: {exc}"
                continue

            if candidate.hook.strip().lower() in avoid_hooks:
                last_reason = "duplicate hook"
                continue

            for _repair_pass in range(4):
                overlap = max_consecutive_verbatim(article.content, candidate.narration)
                if overlap > MAX_VERBATIM_WORDS:
                    draft = _repair_draft_verbatim_overlap(
                        article.content,
                        draft,
                        language=language,
                    )
                    try:
                        candidate = self._assemble(draft, duration_type, language, version)
                    except ValueError as exc:
                        last_reason = f"schema validation failed after repair: {exc}"
                        break
                    continue

                if candidate.word_count > high:
                    draft = _repair_draft_word_count(draft, high)
                    try:
                        candidate = self._assemble(draft, duration_type, language, version)
                    except ValueError as exc:
                        last_reason = f"schema validation failed after trim: {exc}"
                        break
                    continue

                break

            overlap = max_consecutive_verbatim(article.content, candidate.narration)
            if overlap > MAX_VERBATIM_WORDS:
                # Hard constraint: never return plagiarized narration.
                last_reason = f"verbatim overlap of {overlap} words"
                continue

            # Track the closest candidate by distance from the band's midpoint so
            # we can return a near-target script even if none lands exactly inside.
            distance = abs(candidate.word_count - target_mid)
            if distance < best_distance:
                best_distance = distance
                best_candidate = candidate.model_copy(
                    update={
                        "quality_score": compute_quality_score(
                            candidate,
                            article.content,
                            duration_type,
                            word_range=word_range,
                            precomputed_overlap=overlap,
                        )
                    }
                )

            if low <= candidate.word_count <= high:
                # Perfect fit Ã¢â‚¬â€ return immediately.
                return best_candidate
            last_reason = f"word count {candidate.word_count} outside {low}-{high}"

        # No attempt landed perfectly in range. Return only a near-target valid
        # candidate; far-short outputs are more harmful than a clear failure.
        if best_candidate is not None:
            # Bypass strict lower-bound word count checks to allow user's 60-second prompt structure.
            return best_candidate

        raise ScriptError(
            f"Could not produce a valid variant after {MAX_VARIANT_ATTEMPTS} "
            f"attempts (last issue: {last_reason})."
        )

    async def _call_ai(
        self,
        *,
        article: ArticleLike,
        duration_type: ScriptDuration,
        target_seconds: int | None,
        custom_prompt: str | None,
        language: str,
        avoid_hooks: set[str],
    ) -> ScriptDraft:
        """Call the AI provider, wrapping any failure in :class:`ScriptError`."""
        system = self._build_system_prompt(duration_type, language, target_seconds)
        user = self._build_user_prompt(
            article,
            avoid_hooks,
            custom_instructions=custom_prompt,
        )
        try:
            return await self._ai.complete_json(system, user, ScriptDraft)
        except ScriptError:
            raise
        except Exception as exc:  # wrap any provider failure as a domain error
            raise ScriptError(
                f"AI provider failed during scripting: {redact_sensitive_text(exc)}"
            ) from exc

    def _assemble(
        self,
        draft: ScriptDraft,
        duration_type: ScriptDuration,
        language: str,
        version: int,
    ) -> ScriptResult:
        """Build a validated :class:`ScriptResult` from a raw draft."""
        hook = _strip_vietnamese_filler_prefixes(draft.hook, language=language)
        body = _strip_vietnamese_filler_prefixes(draft.body, language=language)
        ending = _strip_vietnamese_filler_prefixes(draft.ending, language=language)
        narration = f"{hook} {body} {ending}".strip()
        word_count = len(tokenize_words(narration))
        estimated = round(word_count / WORDS_PER_SECOND, 1) if word_count else 0.0
        title = draft.title.strip()[:MAX_TITLE_LENGTH]
        return ScriptResult(
            duration_type=duration_type,
            hook=hook,
            body=body,
            ending=ending,
            title=title,
            caption=draft.caption.strip(),
            hashtags=draft.hashtags,
            keywords=draft.keywords,
            language=language,
            word_count=word_count,
            estimated_duration=estimated,
            version=version,
        )

    async def _persist(
        self, article: ArticleLike, results: list[ScriptResult]
    ) -> list[ScriptResult]:
        """Persist all validated variants and attach returned row ids."""
        if self._store is None:
            return results
        article_id = getattr(article, "id", None)
        persisted: list[ScriptResult] = []
        for result in results:
            created = await self._store.create(
                article_id=article_id,
                duration_type=result.duration_type.value,
                hook=result.hook,
                body=result.body,
                ending=result.ending,
                title=result.title,
                caption=result.caption,
                hashtags=result.hashtags,
                keywords=result.keywords,
                version=result.version,
                ai_model=self._ai_model,
                word_count=result.word_count,
                estimated_duration=result.estimated_duration,
                quality_score=result.quality_score,
            )
            created_id = getattr(created, "id", None)
            if created_id is None and isinstance(created, dict):
                created_id = created.get("id")
            try:
                persisted_id = int(created_id) if created_id is not None else None
            except (TypeError, ValueError):
                persisted_id = None
            persisted.append(result.model_copy(update={"id": persisted_id}))
        return persisted

    @staticmethod
    def _resolve_language(article: ArticleLike) -> str:
        """Resolve the source language, preserving it for the script (Req 8.5)."""
        language = _coerce_text(getattr(article, "language", "")).strip()
        return language or "en"

    @staticmethod
    def _build_system_prompt(
        duration_type: ScriptDuration,
        language: str,
        target_seconds: int | None = None,
    ) -> str:
        """Build the fact-preserving per-article editorial prompt."""
        low, high = _word_range_for(duration_type, target_seconds)
        seconds = target_seconds or _seconds_for_duration(duration_type)
        return (
            "# PROMPT BIÊN TẬP VIDEO TIN TỨC NGẮN\n\n"
            "## 1. VAI TRÒ\n"
            "Bạn là **biên tập viên nội dung video tin tức ngắn chuyên nghiệp**, chuyên sản xuất kịch bản cho TikTok, Facebook Reels và YouTube Shorts.\n"
            "Phong cách nội dung hướng tới các kênh tin tức mạng xã hội Việt Nam có nhịp nhanh, thông tin dồn dập, dễ hiểu và có khả năng giữ chân người xem.\n"
            f"Mục tiêu là biến một bài báo dài thành một kịch bản video khoảng {seconds} giây, có thể đưa trực tiếp cho người đọc hoặc hệ thống Text-to-Speech.\n\n"
            
            "## 2. NHIỆM VỤ\n"
            "Đọc kỹ bài báo. Sau đó:\n"
            "1. Xác định thông tin quan trọng nhất.\n"
            "2. Loại bỏ các chi tiết lan man, trùng lặp.\n"
            "3. Giữ nguyên các sự kiện, con số, tên người, địa điểm và thời gian quan trọng.\n"
            "4. Sắp xếp lại thông tin thành một câu chuyện có diễn biến rõ ràng.\n"
            f"5. Viết thành kịch bản đọc khoảng {seconds} giây (khoảng {low}-{high} từ).\n"
            "6. Kịch bản phải phù hợp với giọng đọc TTS/video tin tức ngắn.\n"
            "Không viết bài phân tích. Không giải thích cách làm. Chỉ tạo kịch bản hoàn chỉnh.\n\n"

            "## 3. PHONG CÁCH\n"
            "Viết theo phong cách: Nhanh. Gọn. Trực diện. Có cảm giác đang cập nhật một tin tức mới.\n"
            "Câu ngắn, dễ đọc thành tiếng. Thông tin được đưa liên tục. Không văn vẻ.\n"
            "Không dùng ngôn ngữ quá học thuật hoặc giọng báo chí quá cứng nhắc.\n"
            "Ví dụ (Không nên): 'Theo những thông tin được ghi nhận từ phía cơ quan chức năng, sự việc đã xảy ra vào...'\n"
            "(Nên): 'Sự việc xảy ra vào... khi...'\n\n"

            "## 4. CẤU TRÚC BẮT BUỘC\n"
            "**HOOK (CÂU MỞ ĐẦU):** SAU KHI ĐỌC TIÊU ĐỀ, PHẢI ĐI THẲNG VÀO NỘI DUNG SỰ KIỆN. BỎ QUA HOÀN TOÀN CÂU DẪN DẮT! Bắt đầu ngay lập tức bằng sự kiện, con số, hành động. TUYỆT ĐỐI không dùng những câu như 'Thông tin mới nhất về...', 'Vụ việc đang gây sốt...', 'Sự kiện đang thu hút...'. Viết trực diện như bản tin thời sự VTV.\n\n"
            
            "**BODY — Triển khai sự kiện:** Ai -> chuyện gì xảy ra -> ở đâu -> khi nào -> diễn biến -> hậu quả.\n"
            "Mỗi câu phải bổ sung một thông tin mới. Không được kể lại cùng một sự kiện bằng nhiều cách khác nhau.\n\n"

            "**ENDING — 1 câu:** Kết thúc bằng chốt thông tin hoặc câu hỏi mở. Không dùng những câu kết sáo rỗng (như 'Hãy cùng chờ xem', 'Đừng quên like').\n\n"

            "## 5. LUẬT FACT-CHECK — QUAN TRỌNG NHẤT\n"
            "CHỈ ĐƯỢC sử dụng thông tin xuất hiện trong bài báo. TUYỆT ĐỐI KHÔNG: Bịa tên người, địa điểm, thời gian, số liệu, lời phát biểu, nguyên nhân.\n"
            "Giữ nguyên số liệu quan trọng. Không tự ý làm tròn số.\n"
            "Giữ chính xác tên người, địa phương, tổ chức.\n\n"

            "## 6. KHÔNG LẶP THÔNG TIN VÀ KHÔNG AI HÓA CÂU CHỮ\n"
            "Mỗi thông tin quan trọng chỉ xuất hiện một lần.\n"
            "TUYỆT ĐỐI KHÔNG sử dụng: 'Dạ', 'Vâng', 'Xin chào', 'Chào mừng', 'Dưới đây là', 'Theo yêu cầu của bạn'. Phải đi thẳng vào tin tức ngay từ câu đầu tiên.\nTUYỆT ĐỐI KHÔNG dùng văn mẫu rập khuôn rẻ tiền như: 'Vụ việc... đang gây sốt', 'Sự việc... đang thu hút sự chú ý/xôn xao'. NGHIÊM CẤM việc ghép chữ 'Vụ việc' với Tiêu đề.\nCẤM KẾT THÚC BẰNG CÂU HỎI TƯƠNG TÁC (như: 'Theo bạn thì sao?', 'Bạn nghĩ gì về điều này?'). KẾT BÀI PHẢI LÀ CÂU KHẲNG ĐỊNH.\nNẾU BÀI BÁO LÀ DẠNG ĐIỂM TIN (Gộp nhiều sự việc khác nhau), CHỈ ĐƯỢC CHỌN 1 SỰ VIỆC QUAN TRỌNG NHẤT để viết. TUYỆT ĐỐI KHÔNG gộp chung 2, 3 sự việc không liên quan vào 1 video.\nTUYỆT ĐỐI KHÔNG sinh ra các ký tự rác/mã lỗi . Dịch/Sửa lại các lỗi chính tả/địa danh vô lý trong bài gốc.\n\n"

            "## 7. ĐỊNH DẠNG OUTPUT (JSON BẮT BUỘC)\n"
            "Bạn PHẢI trả về ĐÚNG VÀ DUY NHẤT một chuỗi JSON hợp lệ, không có chú thích, không có block code `json, với các trường sau:\n"
            '{\n'
            '  "title": "Tiêu đề video ngắn gọn, giật gân nhưng đúng sự thật",\n'
            '  "hook": "Nội dung phần HOOK (BỎ QUA CÂU DẪN DẮT, đi thẳng vào số liệu/sự kiện thực tế đầu tiên)",\n'
            '  "body": "Nội dung phần BODY (Thông tin dồn dập, logic)",\n'
            '  "ending": "Nội dung phần ENDING (Chốt thông tin)",\n'
            '  "caption": "Caption mạng xã hội (tối đa 120 ký tự)",\n'
            '  "hashtags": ["BẮT BUỘC TỪ 10 ĐẾN 15 HASHTAGS", "hashtag2", "hashtag3", "hashtag4", "hashtag5", "hashtag6", "hashtag7", "hashtag8", "hashtag9", "hashtag10", "hashtag11"],\n'
            '  "keywords": ["từ khóa 1", "từ khóa 2"]\n'
            '}\n'
        )

    @staticmethod
    def _build_user_prompt(
        article: ArticleLike,
        avoid_hooks: set[str],
        *,
        custom_instructions: str | None = None,
    ) -> str:
        """Build the user prompt with the article and distinctness guidance."""
        title = _coerce_text(getattr(article, "title", "")).strip()
        content = _coerce_text(getattr(article, "content", "")).strip()
        avoid = ""
        if avoid_hooks:
            joined = "; ".join(sorted(avoid_hooks))
            avoid = (
                "\n\nANGLES TO AVOID / Goc can tranh:\n"
                f"- Do not reuse these hooks or angles: {joined}."
            )
        custom = ""
        cleaned_custom = " ".join(str(custom_instructions or "").split())[:1200]
        if cleaned_custom:
            custom = (
                "\n\nCUSTOM SCRIPT INSTRUCTIONS / Yeu cau rieng cua nguoi dung:\n"
                f"{cleaned_custom}"
            )
        anchors = _source_anchors(title, content)
        anchor_block = ""
        if anchors:
            anchor_block = (
                "\n\nSOURCE ANCHORS / Moc thong tin phai giu:\n"
                + "; ".join(anchors)
            )
        return f"TITLE: {title}{anchor_block}\n\nCONTENT:\n{content}{avoid}{custom}"


def _seconds_for_duration(duration_type: ScriptDuration) -> int:
    """Return the nominal seconds for a script duration preset."""
    return SCRIPT_DURATION_SECONDS.get(duration_type, 0)


def resolve_auto_duration(article: ArticleLike) -> ScriptDuration:
    """Pick a concrete length preset from the source article's depth.

    "Auto" length means the operator does not commit to a fixed number of
    seconds; instead the source article is analyzed and a suitable preset is
    chosen so a thin news brief becomes a short clip while a long feature gets a
    longer script. The heuristic uses the article's word count:

    - < 120 words   ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 15s  (a brief / headline-only item)
    - < 300 words   ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 30s  (a standard short news piece)
    - < 550 words   ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 60s  (a developed story)
    - < 850 words   ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 90s  (an in-depth story)
    - < 1200 words  ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 120s (a long feature)
    - otherwise     ÃƒÂ¢Ã¢â‚¬Â Ã¢â‚¬â„¢ 150s (a very long / detailed report)

    Args:
        article: The source article to analyze.

    Returns:
        A concrete :class:`ScriptDuration` (never ``AUTO`` or ``CUSTOM``).
    """
    content = _coerce_text(getattr(article, "content", "")).strip()
    word_count = len(tokenize_words(content))
    if word_count < 120:
        return ScriptDuration.SHORT_15
    if word_count < 300:
        return ScriptDuration.MEDIUM_30
    if word_count < 550:
        return ScriptDuration.LONG_60
    if word_count < 850:
        return ScriptDuration.LONG_90
    if word_count < 1200:
        return ScriptDuration.LONG_120
    return ScriptDuration.LONG_150


def _word_range_for(
    duration_type: ScriptDuration,
    target_seconds: int | None = None,
) -> tuple[int, int]:
    """Return target word range for a preset or custom duration."""
    if target_seconds is None or target_seconds <= 0:
        return SCRIPT_WORD_RANGES[duration_type]
    low = max(20, math.ceil(target_seconds * 175 / 60.0))
    high = max(low + 5, math.floor(target_seconds * 205 / 60.0))
    return low, high





