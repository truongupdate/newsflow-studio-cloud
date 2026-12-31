"""Viral scoring service (Requirement 6).

File: app/services/viral_scoring_service.py
Purpose: Score an article's viral potential (0-100) and classify it into a news
    category. Scoring prefers an AI provider returning a structured JSON result;
    on any provider failure it falls back to a deterministic rule-based scorer
    keyed on category base scores and keyword/urgency adjustments. Every scored
    article is partitioned into exactly one of ``approved_for_render`` or
    ``low_viral_score`` purely by ``score >= threshold`` (Property 4).
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel, Field

from app_newsflow_legacy.core.constants import (
    CATEGORY_BASE_SCORES,
    DEFAULT_VIRAL_THRESHOLD,
    ArticleStatus,
    NewsCategory,
)
from app_newsflow_legacy.core.exceptions import AIProviderError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "AIProviderLike",
    "ArticleScoreInput",
    "RuleBasedScorer",
    "ViralResult",
    "ViralScoringService",
]

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)

# Keyword hints mapped to the category they most strongly imply. Lowercased.
_CATEGORY_KEYWORDS: dict[NewsCategory, tuple[str, ...]] = {
    NewsCategory.ACCIDENT: ("accident", "crash", "tai nạn", "collision", "victim", "tử vong", "thương vong", "lật xe"),
    NewsCategory.FIRE: ("fire", "blaze", "cháy", "explosion", "burn", "hỏa hoạn", "nổ", "thiêu rụi"),
    NewsCategory.SHOWBIZ: ("actor", "singer", "celebrity", "ca sĩ", "diễn viên", "showbiz", "sao", "nghệ sĩ", "hoa hậu", "idol"),
    NewsCategory.DRAMA: ("scandal", "drama", "feud", "làm ầm", "tranh cãi", "ồn ào", "phốt", "bóc phốt"),
    NewsCategory.TECHNOLOGY: ("ai", "tech", "iphone", "software", "công nghệ", "robot", "smartphone", "ứng dụng", "chip", "samsung", "google"),
    NewsCategory.SPORTS: ("match", "goal", "tournament", "bóng đá", "world cup", "olympic", "thể thao", "cầu thủ", "hlv", "vô địch", "tuyển"),
    NewsCategory.BUSINESS: ("market", "stocks", "revenue", "kinh doanh", "doanh nghiệp", "chứng khoán", "giá vàng", "tỷ giá", "lợi nhuận", "doanh thu"),
    NewsCategory.POLITICS: ("election", "minister", "policy", "chính phủ", "quốc hội", "thủ tướng", "bộ trưởng", "chủ tịch", "nghị quyết", "chính sách"),
    NewsCategory.WORLD: ("world", "global", "quốc tế", "thế giới", "trump", "putin", "ukraine", "mỹ", "trung quốc", "nga"),
    NewsCategory.LAW: ("law", "court", "luật", "tòa án", "khởi tố", "bắt giữ", "phạm tội", "vi phạm", "công an"),
    NewsCategory.EDUCATION: ("education", "school", "giáo dục", "học sinh", "sinh viên", "tuyển sinh", "đại học", "điểm thi"),
    NewsCategory.HEALTH: ("health", "hospital", "sức khỏe", "bệnh", "bác sĩ", "bệnh viện", "vaccine", "ung thư", "điều trị"),
    NewsCategory.LIFESTYLE: ("lifestyle", "đời sống", "gia đình", "tình yêu", "thói quen", "phong cách"),
    NewsCategory.TRAVEL: ("travel", "tourism", "du lịch", "điểm đến", "nghỉ dưỡng", "khám phá"),
    NewsCategory.SCIENCE: ("science", "research", "khoa học", "nghiên cứu", "vũ trụ", "phát hiện", "nasa"),
    NewsCategory.CULTURE: ("culture", "văn hóa", "lễ hội", "di sản", "truyền thống", "nghệ thuật"),
    NewsCategory.AUTO: ("car", "motorbike", "ô tô", "xe máy", "xe hơi", "vinfast", "mô tô"),
    NewsCategory.REAL_ESTATE: ("real estate", "bất động sản", "nhà đất", "căn hộ", "chung cư", "giá nhà"),
    NewsCategory.YOUTH: ("gen z", "giới trẻ", "trend", "viral", "mạng xã hội", "tiktok", "hot trend"),
}

# Words that signal urgency and nudge the score upward.
_URGENCY_KEYWORDS: tuple[str, ...] = (
    "breaking",
    "urgent",
    "khẩn",
    "nóng",
    "vừa xảy ra",
    "just now",
    "live",
    "trực tiếp",
    "mới nhất",
    "khẩn cấp",
    "gây sốc",
    "chấn động",
    "bất ngờ",
)


class ViralResult(BaseModel):
    """Structured viral-scoring result (AI or rule-based).

    Attributes:
        score: Viral potential in ``[0, 100]``.
        category: Detected news category value.
        reason: Short human-readable rationale.
        urgency: Urgency level in ``[0, 10]``.
        keywords: Salient keywords extracted from the article.
    """

    score: float = Field(ge=0.0, le=100.0)
    category: NewsCategory
    reason: str = ""
    urgency: int = Field(default=0, ge=0, le=10)
    keywords: list[str] = Field(default_factory=list)


class ArticleScoreInput(BaseModel):
    """Inputs sent to the scorer.

    Attributes:
        title: Article headline.
        summary: Short summary or lead paragraph.
        category_hint: Optional pre-detected category value.
    """

    title: str
    summary: str = ""
    category_hint: str | None = None


class AIProviderLike(Protocol):
    """Structural protocol matching ``app.services.providers.ai_provider.AIProvider``."""

    async def complete_json(
        self, system: str, user: str, schema: type[_SchemaT]
    ) -> _SchemaT:
        """Return a schema-validated JSON completion."""
        ...


def detect_category(text: str) -> NewsCategory:
    """Classify text into a :class:`NewsCategory` via keyword matching.

    Args:
        text: Combined title + summary text.

    Returns:
        The best-matching category, or :data:`NewsCategory.OTHER` if none match.
    """
    lowered = text.lower()
    best: NewsCategory = NewsCategory.OTHER
    best_hits = 0
    for category, keywords in _CATEGORY_KEYWORDS.items():
        hits = sum(1 for kw in keywords if kw in lowered)
        if hits > best_hits:
            best_hits = hits
            best = category
    return best


def _count_urgency(text: str) -> int:
    """Return a 0..10 urgency score from urgency keyword hits."""
    lowered = text.lower()
    hits = sum(1 for kw in _URGENCY_KEYWORDS if kw in lowered)
    return min(hits * 3, 10)


class RuleBasedScorer:
    """Deterministic fallback scorer based on category and keywords (Req 6.3)."""

    def __init__(self, base_scores: dict[NewsCategory, int] | None = None) -> None:
        """Initialize the scorer.

        Args:
            base_scores: Optional override of per-category base scores; defaults
                to :data:`app.core.constants.CATEGORY_BASE_SCORES`.
        """
        self._base = base_scores or dict(CATEGORY_BASE_SCORES)

    def score(self, payload: ArticleScoreInput) -> ViralResult:
        """Score an article without any external service.

        Args:
            payload: The article scoring inputs.

        Returns:
            A :class:`ViralResult` derived from category base score plus an
            urgency bonus, clamped to ``[0, 100]``.
        """
        text = f"{payload.title} {payload.summary}".strip()
        category = (
            _coerce_category(payload.category_hint)
            if payload.category_hint
            else detect_category(text)
        )
        urgency = _count_urgency(text)
        base = self._base.get(category, CATEGORY_BASE_SCORES[NewsCategory.OTHER])
        score = float(min(base + urgency, 100))
        return ViralResult(
            score=score,
            category=category,
            reason=f"Rule-based: base {base} for {category.value} + urgency {urgency}",
            urgency=urgency,
            keywords=_salient_keywords(text),
        )


def _coerce_category(value: str) -> NewsCategory:
    """Coerce a raw category hint to a :class:`NewsCategory`, defaulting to OTHER."""
    try:
        return NewsCategory(value)
    except ValueError:
        return NewsCategory.OTHER


def _salient_keywords(text: str, *, limit: int = 8) -> list[str]:
    """Return up to ``limit`` distinct longer words as crude keywords."""
    seen: set[str] = set()
    words: list[str] = []
    for token in text.lower().split():
        cleaned = "".join(ch for ch in token if ch.isalnum())
        if len(cleaned) >= 5 and cleaned not in seen:
            seen.add(cleaned)
            words.append(cleaned)
        if len(words) >= limit:
            break
    return words


class ViralScoringService:
    """Score articles via AI with a deterministic rule-based fallback (Req 6)."""

    def __init__(
        self,
        *,
        ai_provider: AIProviderLike | None = None,
        rule_scorer: RuleBasedScorer | None = None,
        threshold: int = DEFAULT_VIRAL_THRESHOLD,
    ) -> None:
        """Initialize the scoring service.

        Args:
            ai_provider: Optional AI provider; when ``None`` only the rule-based
                scorer is used.
            rule_scorer: Fallback scorer; constructed with defaults if omitted.
            threshold: Viral score at or above which an article is approved.
        """
        self._ai = ai_provider
        self._rules = rule_scorer or RuleBasedScorer()
        self._threshold = threshold

    @property
    def threshold(self) -> int:
        """Return the current viral approval threshold."""
        return self._threshold

    def set_threshold(self, value: int) -> None:
        """Update the viral approval threshold (Requirement 6.5).

        Args:
            value: New threshold in ``[0, 100]``.

        Raises:
            ValueError: If the value is out of range.
        """
        if not 0 <= value <= 100:
            raise ValueError("threshold must be between 0 and 100")
        self._threshold = value

    async def score(self, payload: ArticleScoreInput) -> ViralResult:
        """Score an article, preferring AI and falling back to rules.

        Args:
            payload: The article scoring inputs.

        Returns:
            A :class:`ViralResult`. Never raises on provider failure; falls back
            to rule-based scoring instead (Requirement 6.3).
        """
        if self._ai is not None:
            try:
                return await self._score_with_ai(payload)
            except AIProviderError as exc:
                logger.warning("AI scoring failed, using rule-based fallback: %s", exc)
            except Exception as exc:  # defensive: never fail scoring on AI issues
                logger.warning("Unexpected AI scoring error, using fallback: %s", exc)
        return self._rules.score(payload)

    async def _score_with_ai(self, payload: ArticleScoreInput) -> ViralResult:
        """Score using the AI provider.

        Args:
            payload: The article scoring inputs.

        Returns:
            The provider's :class:`ViralResult`.

        Raises:
            AIProviderError: If the provider call fails or returns invalid data.
        """
        assert self._ai is not None
        system = (
            "You are a viral news analyst. Score the article's short-form video "
            "potential from 0 to 100, classify its category, rate urgency 0-10, "
            "and list salient keywords. Respond as JSON matching the schema."
        )
        hint = f"\nCategory hint: {payload.category_hint}" if payload.category_hint else ""
        user = f"TITLE: {payload.title}\nSUMMARY: {payload.summary}{hint}"
        return await self._ai.complete_json(system, user, ViralResult)

    def resolve_status(self, result: ViralResult) -> ArticleStatus:
        """Partition a scored article into exactly one status (Property 4).

        Args:
            result: The viral scoring result.

        Returns:
            ``APPROVED_FOR_RENDER`` when ``score >= threshold`` else
            ``LOW_VIRAL_SCORE``.
        """
        if result.score >= self._threshold:
            return ArticleStatus.APPROVED_FOR_RENDER
        return ArticleStatus.LOW_VIRAL_SCORE
