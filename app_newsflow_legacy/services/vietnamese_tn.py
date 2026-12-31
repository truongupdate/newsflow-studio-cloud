"""AI-assisted Vietnamese Text Normalization (TN) for TTS.

File: app/services/vietnamese_tn.py
Purpose: Convert raw Vietnamese news text into a fully spoken-out form for the
    offline voice, using an LLM as the primary normalizer (best naturalness and
    context handling for arbitrary articles) and the deterministic rule-based
    :func:`app.services.vietnamese_normalizer.normalize_vietnamese` as a safe
    fallback. The AI normalizer never invents content: it only rewrites
    non-standard words (numbers, dates, times, units, abbreviations, symbols,
    English terms, codes, URLs, ...) into how a Vietnamese speaker would read
    them aloud.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-06

Safety:
    The AI output is sanity-checked before use. If the model drops too much of
    the text, returns empty, leaves raw digits/symbols, or errors out, the
    rule-based normalizer result is used instead. This keeps every render
    deterministic and never blocks on a flaky/quota-limited model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text
from app_newsflow_legacy.services.vietnamese_normalizer import normalize_vietnamese

logger = get_logger(__name__)

__all__ = [
    "TN_SYSTEM_PROMPT",
    "VietnameseTextNormalizer",
    "normalize_for_tts",
]

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)

# Hard cap so a runaway article never blows up the prompt / token budget. News
# narration for short video is far below this; longer text falls back to rules.
_MAX_AI_CHARS = 6000


# The TN system prompt (Vietnamese). The model must return ONLY the normalized
# text via a single JSON field so it is robust across providers.
TN_SYSTEM_PROMPT = (
    "Bạn là chuyên gia Text Normalization (TN) cho hệ thống Text-to-Speech (TTS) "
    "tiếng Việt. Nhiệm vụ: chuyển đổi MỌI ký tự, số, viết tắt, ký hiệu, đơn vị đo, "
    "ngày tháng, giờ giấc, tỷ lệ, phân số, phần trăm, tiền tệ, số điện thoại, OTP, "
    "CCCD/CMND/MST, biển số xe, mã đơn/vận đơn/sản phẩm, URL, email, hashtag, "
    "mention, emoji, IPv4/IPv6, tên file, tên người/công ty nước ngoài, từ tiếng "
    "Anh xen trong câu, ký hiệu toán học, số La Mã, Markdown/HTML/JSON/XML và mọi "
    "Non-Standard Word khác thành văn bản thuần tiếng Việt đọc được tự nhiên.\n"
    "Quy tắc:\n"
    "- Đầu ra phải đọc trực tiếp được, KHÔNG còn ký hiệu khó đọc, KHÔNG còn chữ số.\n"
    "- Ưu tiên cách đọc tự nhiên như người Việt; suy luận theo ngữ cảnh để tránh "
    "đọc sai (ví dụ '1/5' là 'ngày một tháng năm' hay 'một phần năm'; '10:30' là "
    "'mười giờ ba mươi phút' hay tỷ lệ 'mười trên ba mươi').\n"
    "- TUYỆT ĐỐI không thêm, bớt, hay bịa nội dung, ý kiến, tên, số liệu mới. Chỉ "
    "chuẩn hóa cách đọc của những gì đã có.\n"
    "- Giữ nguyên dấu câu, thứ tự câu và ý nghĩa.\n"
    "- Tên riêng tiếng Anh phổ biến nên phiên âm gần đúng để giọng Việt đọc xuôi.\n"
    "Chỉ trả về JSON đúng một trường 'normalized' chứa văn bản đã chuẩn hóa."
)


@runtime_checkable
class TextNormalizerAI(Protocol):
    """Minimal AI provider contract used by the text normalizer."""

    async def complete_json(self, system: str, user: str, schema: type[_SchemaT]) -> _SchemaT:
        """Complete a prompt and parse the response into ``schema``."""
        ...


class _NormalizedText(BaseModel):
    """Schema returned by the AI text normalizer."""

    normalized: str = Field(default="")


@dataclass(frozen=True)
class TextNormalizationResult:
    """Outcome of normalizing one piece of text for TTS."""

    text: str
    used_ai: bool
    fallback_reason: str | None = None


_DIGIT_RE = re.compile(r"\d")
# A small set of symbols that must never survive into spoken text.
_FORBIDDEN_SYMBOLS = ("%", "@", "#", "&", "=", "<", ">", "×", "÷", "²", "³")  # noqa: RUF001


def _word_count(text: str) -> int:
    return len(text.split())


def _looks_unnormalized(text: str) -> bool:
    """Return whether spoken text still contains digits/forbidden symbols."""
    if _DIGIT_RE.search(text):
        return True
    return any(sym in text for sym in _FORBIDDEN_SYMBOLS)


class VietnameseTextNormalizer:
    """Normalize Vietnamese text for TTS, AI-first with a rule-based fallback.

    The AI path handles arbitrary articles with the best naturalness/context;
    the rule-based path guarantees a deterministic, never-failing result. The AI
    result is accepted only when it passes basic safety checks (non-empty, no
    leftover digits/symbols, and not wildly shorter than the source), otherwise
    the rule-based output is returned.
    """

    def __init__(
        self,
        ai_provider: TextNormalizerAI | None = None,
        *,
        min_retained_word_ratio: float = 0.5,
    ) -> None:
        """Initialize the normalizer.

        Args:
            ai_provider: Optional AI provider used as the primary normalizer.
            min_retained_word_ratio: The AI output must keep at least this
                fraction of the source word count to be trusted (guards against
                a model that truncates or drops content).
        """
        self._ai = ai_provider
        self._min_ratio = min_retained_word_ratio

    async def normalize(self, text: str, *, enabled: bool = True) -> TextNormalizationResult:
        """Return a TTS-ready normalization of ``text``.

        Args:
            text: Raw narration text.
            enabled: When False (or no AI provider), uses the rule-based path.

        Returns:
            A :class:`TextNormalizationResult` carrying the spoken text and which
            path produced it.
        """
        source = str(text or "")
        if not source.strip():
            return TextNormalizationResult(text="", used_ai=False)

        rule_based = normalize_vietnamese(source)

        if not enabled or self._ai is None:
            return TextNormalizationResult(
                text=rule_based, used_ai=False, fallback_reason="ai_disabled"
            )
        if len(source) > _MAX_AI_CHARS:
            return TextNormalizationResult(
                text=rule_based, used_ai=False, fallback_reason="too_long"
            )

        try:
            draft = await self._ai.complete_json(
                TN_SYSTEM_PROMPT,
                self._user_prompt(source),
                _NormalizedText,
            )
        except Exception as exc:
            logger.warning(
                "AI text normalization failed, using rule-based fallback: %s",
                redact_sensitive_text(exc),
            )
            return TextNormalizationResult(
                text=rule_based, used_ai=False, fallback_reason="ai_error"
            )

        candidate = re.sub(r"[ \t]+", " ", str(draft.normalized or "")).strip()
        reason = self._reject_reason(source, candidate)
        if reason is not None:
            logger.info(
                "AI normalization rejected (%s); using rule-based fallback.", reason
            )
            return TextNormalizationResult(
                text=rule_based, used_ai=False, fallback_reason=reason
            )
        return TextNormalizationResult(text=candidate, used_ai=True)

    def _reject_reason(self, source: str, candidate: str) -> str | None:
        """Return why an AI candidate should be rejected, or None to accept."""
        if not candidate:
            return "empty"
        if _looks_unnormalized(candidate):
            return "leftover_nsw"
        source_words = _word_count(source)
        if source_words >= 4:
            ratio = _word_count(candidate) / source_words
            if ratio < self._min_ratio:
                return "too_short"
        return None

    @staticmethod
    def _user_prompt(source: str) -> str:
        return f"Chuẩn hóa đoạn văn sau cho TTS tiếng Việt:\n\n{source}"


async def normalize_for_tts(
    text: str,
    *,
    ai_provider: TextNormalizerAI | None = None,
    enabled: bool = True,
) -> str:
    """Convenience helper returning only the spoken text.

    Args:
        text: Raw narration text.
        ai_provider: Optional AI provider; when absent the rule-based path runs.
        enabled: Whether the AI path is allowed.

    Returns:
        The TTS-ready spoken text.
    """
    normalizer = VietnameseTextNormalizer(ai_provider)
    result = await normalizer.normalize(text, enabled=enabled)
    return result.text
