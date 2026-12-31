"""Deterministic content intelligence and growth-loop helpers.

This module owns the non-network fallback layer for article opportunity scoring,
story clustering, angle recommendation, and lightweight performance feedback.
AI providers may enrich adjacent pipeline steps, but these contracts are pure
and deterministic so the News Feed and Dashboard still work offline.
"""

from __future__ import annotations

import unicodedata

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app_newsflow_legacy.core.constants import FactCheckStatus, NewsCategory
from app_newsflow_legacy.services.viral_scoring_service import ArticleScoreInput, RuleBasedScorer

__all__ = [
    "AngleRecommendation",
    "AngleRecommender",
    "ArticleIntelligenceScore",
    "ContentIntelligenceService",
    "DeterministicStoryClusterer",
    "PerformanceFeedback",
    "PerformanceFeedbackAggregator",
    "PerformanceSignal",
    "RankedArticle",
    "ScoreComponent",
    "StoryCluster",
]

_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_NUMBER_RE = re.compile(r"(?<!\w)\d+(?:[.,]\d+)?%?(?!\w)")
_DEFAULT_TIME_WINDOW = timedelta(hours=48)
_STOPWORDS = {
    "a",
    "an",
    "and",
    "article",
    "as",
    "at",
    "by",
    "content",
    "for",
    "from",
    "in",
    "is",
    "news",
    "of",
    "on",
    "or",
    "the",
    "this",
    "to",
    "video",
    "with",
}
_HIGH_RELIABILITY_SOURCES = (
    # International wire services / broadcasters.
    "reuters",
    "associated press",
    "ap news",
    "bbc",
    "afp",
    "cnn",
    # Mainstream Vietnamese outlets in the feed catalog. These are established
    # licensed newsrooms, so a crawled article from any of them carries the same
    # baseline editorial reliability as VnExpress/Tuoi Tre; omitting them wrongly
    # capped their opportunity score via a conservative 65/100 reliability.
    "vnexpress",
    "tuoi tre",
    "tuoitre",
    "thanh nien",
    "thanhnien",
    "dan tri",
    "dantri",
    "vietnamnet",
    "kenh 14",
    "kenh14",
    "znews",
    "zing",
    "soha",
    "nguoi dua tin",
    "nguoiduatin",
    "tien phong",
    "tienphong",
    "nguoi lao dong",
    "nguoilaodong",
    "nld",
    "vtv",
    "vov",
    "tuoi tre online",
)
_LOW_RELIABILITY_HINTS = ("blog", "facebook", "tiktok", "unknown", "forum")
_URGENT_TERMS = (
    "breaking",
    "urgent",
    "live",
    "crash",
    "fire",
    "explosion",
    "injured",
    "scandal",
)
_VISUAL_TERMS = (
    "fire",
    "crash",
    "flood",
    "storm",
    "camera",
    "video",
    "photo",
    "factory",
    "building",
    "street",
)


@dataclass(frozen=True)
class ScoreComponent:
    """One explainable component of an article opportunity score."""

    key: str
    score: float
    weight: float
    rationale: str


@dataclass(frozen=True)
class ArticleIntelligenceScore:
    """Unified, explainable opportunity score for an article."""

    article_id: int
    total: float
    components: dict[str, ScoreComponent]
    rationale: str

    @property
    def opportunity_score(self) -> float:
        """Alias used by feed/dashboard callers."""
        return self.total


@dataclass(frozen=True)
class RankedArticle:
    """Article paired with its computed intelligence score."""

    article_id: int
    article: Any
    score: ArticleIntelligenceScore


@dataclass(frozen=True)
class StoryCluster:
    """A deterministic grouping of duplicate or same-event articles."""

    id: str
    title: str
    article_ids: tuple[int, ...]
    representative_id: int
    keywords: tuple[str, ...]
    rationale: str
    duplicate_count: int = 0
    heat_score: float = 0.0


@dataclass(frozen=True)
class AngleRecommendation:
    """One recommended video angle for an article or cluster."""

    name: str
    hook: str
    script_direction: str
    visual_keywords: tuple[str, ...]
    caption_direction: str
    risk_notes: str
    confidence_score: float

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-storable selected-angle metadata."""
        return {
            "name": self.name,
            "hook": self.hook,
            "script_direction": self.script_direction,
            "visual_keywords": list(self.visual_keywords),
            "caption_direction": self.caption_direction,
            "risk_notes": self.risk_notes,
            "confidence_score": self.confidence_score,
        }


@dataclass(frozen=True)
class PerformanceSignal:
    """Aggregated local performance signal for a dimension value."""

    label: str
    value: float
    sample_size: int
    rationale: str


@dataclass(frozen=True)
class PerformanceFeedback:
    """Growth-loop feedback derived from available local publish metadata."""

    best_sources: tuple[PerformanceSignal, ...] = ()
    weak_sources: tuple[PerformanceSignal, ...] = ()
    best_angle_patterns: tuple[PerformanceSignal, ...] = ()
    best_posting_windows: tuple[PerformanceSignal, ...] = ()
    best_topics: tuple[PerformanceSignal, ...] = ()
    weak_topics: tuple[PerformanceSignal, ...] = ()


class ContentIntelligenceService:
    """Compute deterministic article opportunity scores and rankings."""

    def __init__(
        self,
        *,
        now: Callable[[], datetime] | None = None,
        rule_scorer: RuleBasedScorer | None = None,
    ) -> None:
        self._now = now or (lambda: datetime.now(UTC))
        self._rule_scorer = rule_scorer or RuleBasedScorer()

    def score_article(
        self,
        article: Any,
        *,
        peer_articles: Sequence[Any] | None = None,
    ) -> ArticleIntelligenceScore:
        """Return an explainable opportunity score for one article."""
        peers = list(peer_articles or [])
        components = {
            "viral_potential": self._viral_component(article),
            "freshness": self._freshness_component(article),
            "source_reliability": self._source_component(article),
            "fact_check_risk": self._fact_check_component(article),
            "visual_potential": self._visual_component(article),
            "topic_heat": self._topic_heat_component(article, peers),
            "duplicate_penalty": self._duplicate_penalty_component(article, peers),
        }
        positive_keys = [
            "viral_potential",
            "freshness",
            "source_reliability",
            "fact_check_risk",
            "visual_potential",
            "topic_heat",
        ]
        weight_total = sum(components[key].weight for key in positive_keys)
        positive = sum(
            components[key].score * components[key].weight for key in positive_keys
        ) / weight_total
        duplicate_penalty = (
            components["duplicate_penalty"].score
            * components["duplicate_penalty"].weight
        )
        total = _clamp(positive - duplicate_penalty)
        rationale = (
            f"Opportunity {total:.1f}/100 from viral, freshness, source, "
            "fact-check, visual, topic heat, and duplicate penalty."
        )
        return ArticleIntelligenceScore(
            article_id=_article_id(article),
            total=round(total, 1),
            components=components,
            rationale=rationale,
        )

    def rank_articles(
        self,
        articles: Sequence[Any],
        *,
        min_score: float | None = None,
    ) -> list[RankedArticle]:
        """Return articles sorted by opportunity score descending."""
        ranked: list[RankedArticle] = []
        rows = list(articles)
        for article in rows:
            peers = [other for other in rows if other is not article]
            score = self.score_article(article, peer_articles=peers)
            if min_score is not None and score.total < min_score:
                continue
            ranked.append(
                RankedArticle(
                    article_id=_article_id(article),
                    article=article,
                    score=score,
                )
            )
        ranked.sort(key=lambda item: (item.score.total, item.article_id), reverse=True)
        return ranked

    def _viral_component(self, article: Any) -> ScoreComponent:
        stored = _optional_float(_field(article, "viral_score"))
        if stored is not None:
            return ScoreComponent(
                "viral_potential",
                _clamp(stored),
                0.28,
                f"Stored viral score is {_clamp(stored):.1f}/100.",
            )
        # Only pass a category hint when it is a *specific* section. A generic
        # ``other`` hint (common when an outlet exposes no section metadata)
        # would otherwise pin the rule scorer to the low OTHER base score and
        # suppress the article's true viral potential; dropping it lets the
        # scorer detect the real category from the title/summary keywords.
        raw_category = _category_value(article)
        category_hint = raw_category or None
        if raw_category == NewsCategory.OTHER.value:
            category_hint = None
        result = self._rule_scorer.score(
            ArticleScoreInput(
                title=_text(article, "title"),
                summary=_text(article, "summary") or _text(article, "content")[:240],
                category_hint=category_hint,
            )
        )
        return ScoreComponent(
            "viral_potential",
            _clamp(result.score),
            0.28,
            f"Rule-based viral fallback: {result.reason}.",
        )

    def _freshness_component(self, article: Any) -> ScoreComponent:
        published = _datetime_field(article, "publish_date") or _datetime_field(
            article, "created_at"
        )
        if published is None:
            return ScoreComponent(
                "freshness", 40.0, 0.16, "No publish/create timestamp; using neutral freshness."
            )
        age_hours = max(0.0, (_as_utc(self._now()) - _as_utc(published)).total_seconds() / 3600)
        if age_hours <= 6:
            score = 100.0
        elif age_hours <= 24:
            score = 85.0
        elif age_hours <= 72:
            score = 65.0
        elif age_hours <= 168:
            score = 40.0
        else:
            score = 15.0
        return ScoreComponent(
            "freshness",
            score,
            0.16,
            f"Article is about {age_hours:.1f} hours old.",
        )

    @staticmethod
    def _source_component(article: Any) -> ScoreComponent:
        name = _source_name(article)
        # Match the allowlist accent-insensitively so diacritic outlet names
        # (``Tuổi Trẻ``, ``Dân Trí``, ``Người Lao Động``) resolve to the same
        # trusted reliability as their ASCII forms; otherwise they fall through
        # to the conservative 65/100 and suppress the opportunity score.
        lowered = _fold_accents(name.casefold())
        if not lowered:
            return ScoreComponent(
                "source_reliability", 45.0, 0.14, "No source name; reliability is conservative."
            )
        if any(_fold_accents(hint) in lowered for hint in _HIGH_RELIABILITY_SOURCES):
            score = 86.0
            rationale = f"{name} matches the trusted-source allowlist."
        elif any(hint in lowered for hint in _LOW_RELIABILITY_HINTS):
            score = 42.0
            rationale = f"{name} has low-reliability source hints."
        else:
            score = 65.0
            rationale = f"{name} has no special reliability signal."
        return ScoreComponent("source_reliability", score, 0.14, rationale)

    @staticmethod
    def _fact_check_component(article: Any) -> ScoreComponent:
        status = _status_value(_field(article, "fact_check_status"))
        if status == FactCheckStatus.VERIFIED.value:
            score = 92.0
            rationale = "Fact-check status is verified."
        elif status in {FactCheckStatus.NEEDS_REVIEW.value, FactCheckStatus.MANUAL_REVIEW.value}:
            score = 38.0
            rationale = "Fact-check status needs review; production risk is higher."
        elif status == FactCheckStatus.PENDING.value:
            score = 70.0
            rationale = "Fact-check is pending (default for freshly crawled items)."
        else:
            score = 60.0
            rationale = "Unknown fact-check status; using moderate risk score."
        return ScoreComponent("fact_check_risk", score, 0.14, rationale)

    @staticmethod
    def _visual_component(article: Any) -> ScoreComponent:
        count = _image_count(article)
        text = _article_text(article).casefold()
        visual_terms = [term for term in _VISUAL_TERMS if term in text]
        if count >= 3:
            score = 92.0
        elif count >= 1:
            score = 76.0
        elif visual_terms:
            score = 48.0
        else:
            score = 25.0
        rationale = f"{count} usable image(s)"
        if visual_terms:
            rationale += f" and visual terms: {', '.join(visual_terms[:3])}"
        return ScoreComponent("visual_potential", score, 0.14, rationale + ".")

    @staticmethod
    def _topic_heat_component(article: Any, peers: Sequence[Any]) -> ScoreComponent:
        article_terms = _article_terms(article)
        category = _category_value(article)
        matching_category = sum(
            1 for peer in peers if _category_value(peer) == category and category
        )
        overlapping = sum(
            1 for peer in peers if len(article_terms & _article_terms(peer)) >= 2
        )
        heat = min(100.0, 45.0 + matching_category * 12.0 + overlapping * 14.0)
        rationale = (
            f"{matching_category} peer(s) share category and {overlapping} peer(s) "
            "share key terms."
        )
        return ScoreComponent("topic_heat", heat, 0.14, rationale)

    # Only genuine near-identical reposts should be penalized. Two outlets
    # independently covering the same event share many terms (~0.5-0.65 Jaccard)
    # but are distinct, publishable articles; treating that overlap as a
    # "duplicate" wrongly sank otherwise strong articles below threshold. The
    # duplicate gate therefore fires at a high-similarity repost level, while
    # genuine same-event coverage is rewarded by ``topic_heat`` instead.
    _DUPLICATE_SIMILARITY_THRESHOLD: float = 0.72

    @classmethod
    def _duplicate_penalty_component(cls, article: Any, peers: Sequence[Any]) -> ScoreComponent:
        max_similarity = 0.0
        similar_count = 0
        for peer in peers:
            similarity = text_similarity(article, peer)
            max_similarity = max(max_similarity, similarity)
            if similarity >= cls._DUPLICATE_SIMILARITY_THRESHOLD:
                similar_count += 1
        if similar_count:
            # Scale the penalty from the repost threshold up to a full duplicate
            # (1.0), so a borderline repost costs little while an exact copy is
            # penalized hard.
            span = max(1e-6, 1.0 - cls._DUPLICATE_SIMILARITY_THRESHOLD)
            scaled = (max_similarity - cls._DUPLICATE_SIMILARITY_THRESHOLD) / span
            penalty = _clamp(scaled * 80.0 + (similar_count - 1) * 10.0)
            rationale = (
                f"{similar_count} near-duplicate repost(s) found; max similarity "
                f"{max_similarity:.2f}."
            )
        else:
            penalty = 0.0
            rationale = (
                f"No near-duplicate repost detected (max similarity "
                f"{max_similarity:.2f})."
            )
        return ScoreComponent("duplicate_penalty", penalty, 0.18, rationale)


class DeterministicStoryClusterer:
    """Group articles into same-story clusters using local signals only."""

    def __init__(
        self,
        *,
        now: Callable[[], datetime] | None = None,
        time_window: timedelta = _DEFAULT_TIME_WINDOW,
        similarity_threshold: float = 0.42,
    ) -> None:
        self._now = now or (lambda: datetime.now(UTC))
        self._time_window = time_window
        self._similarity_threshold = similarity_threshold
        self._scorer = ContentIntelligenceService(now=self._now)

    def cluster(self, articles: Sequence[Any]) -> list[StoryCluster]:
        """Return deterministic clusters for the supplied articles."""
        groups: list[list[Any]] = []
        for article in articles:
            placed = False
            for group in groups:
                if any(self._same_story(article, existing) for existing in group):
                    group.append(article)
                    placed = True
                    break
            if not placed:
                groups.append([article])
        clusters = [self._build_cluster(group) for group in groups]
        clusters.sort(
            key=lambda cluster: (cluster.heat_score, len(cluster.article_ids)),
            reverse=True,
        )
        return clusters

    def _same_story(self, left: Any, right: Any) -> bool:
        if not _within_time_window(left, right, self._time_window):
            return False
        similarity = text_similarity(left, right)
        if similarity >= self._similarity_threshold:
            return True
        overlap = len(_article_terms(left) & _article_terms(right))
        return overlap >= 3 and bool(_category_value(left) == _category_value(right))

    def _build_cluster(self, articles: list[Any]) -> StoryCluster:
        ranked = self._scorer.rank_articles(articles)
        representative = ranked[0].article if ranked else articles[0]
        ordered_terms = [term for article in articles for term in _ordered_article_terms(article)]
        counts = Counter(ordered_terms)
        positions: dict[str, int] = {}
        for index, term in enumerate(ordered_terms):
            positions.setdefault(term, index)
        keywords = tuple(
            term
            for term, _ in sorted(
                counts.items(), key=lambda item: (-item[1], positions[item[0]], item[0])
            )[:8]
        )
        article_ids = tuple(_article_id(article) for article in articles)
        heat = _clamp(50.0 + (len(articles) - 1) * 15.0 + len(keywords) * 2.0)
        rationale = (
            f"Clustered {len(articles)} article(s) by normalized title, keywords, "
            "category, and time window."
        )
        return StoryCluster(
            id=f"story-{min(article_ids) if article_ids else 0}",
            title=_text(representative, "title") or "Untitled story",
            article_ids=article_ids,
            representative_id=_article_id(representative),
            keywords=keywords,
            rationale=rationale,
            duplicate_count=max(0, len(articles) - 1),
            heat_score=round(heat, 1),
        )


class AngleRecommender:
    """Recommend deterministic short-video angles for articles or clusters."""

    def recommend(
        self,
        article: Any,
        *,
        cluster: StoryCluster | None = None,
        intelligence: ArticleIntelligenceScore | None = None,
        limit: int = 3,
    ) -> list[AngleRecommendation]:
        """Return 2-3 angle recommendations with complete prompt metadata."""
        title = _text(article, "title") or getattr(cluster, "title", "") or "this story"
        terms = _keyword_tuple(article, cluster=cluster)
        risk = _angle_risk_notes(article, intelligence)
        confidence = intelligence.total if intelligence is not None else 65.0
        candidates: list[AngleRecommendation] = []

        if _is_breaking(article, intelligence):
            candidates.append(
                _angle(
                    "breaking news",
                    f"What just happened: {title}",
                    "Open with the newest verified fact, then explain who is "
                    "affected and what is still developing.",
                    terms,
                    "Lead with urgency, one concrete fact, and a neutral call for updates.",
                    risk,
                    confidence + 6,
                )
            )
        if _NUMBER_RE.search(_article_text(article)):
            candidates.append(
                _angle(
                    "numbers-focused",
                    "The key number in this story: "
                    f"{_first_number(_article_text(article))}",
                    "Structure the script around the most important numbers, "
                    "dates, and scale of impact.",
                    terms,
                    "Put the strongest number in the first caption line.",
                    risk,
                    confidence + 3,
                )
            )
        if cluster is not None and cluster.duplicate_count > 0:
            candidates.append(
                _angle(
                    "timeline",
                    f"How this story unfolded: {title}",
                    "Connect the repeated reports into a concise timeline and "
                    "avoid making duplicate videos.",
                    terms,
                    "Frame as a developing timeline with the latest known update.",
                    risk,
                    confidence + 2,
                )
            )
        category = _category_value(article)
        if category in {
            NewsCategory.TECHNOLOGY.value,
            NewsCategory.BUSINESS.value,
            NewsCategory.HEALTH.value,
            NewsCategory.EDUCATION.value,
            NewsCategory.POLITICS.value,
        }:
            candidates.append(
                _angle(
                    "explainer",
                    f"Why this matters: {title}",
                    "Explain context, stakes, and what viewers should watch next "
                    "without adding unsupported claims.",
                    terms,
                    "Use a calm explainer caption with one practical takeaway.",
                    risk,
                    confidence,
                )
            )
        if _has_human_interest(article):
            candidates.append(
                _angle(
                    "human-interest",
                    f"The people affected by this story: {title}",
                    "Center the human consequence while keeping tone factual and non-exploitative.",
                    terms,
                    "Caption should mention the affected people and avoid sensational wording.",
                    risk,
                    confidence - 2,
                )
            )
        if _has_controversy(article):
            candidates.append(
                _angle(
                    "controversy",
                    f"The disputed point in this story: {title}",
                    "Separate confirmed facts from claims and clearly state what "
                    "needs verification.",
                    terms,
                    "Caption should ask a measured question, not assign blame.",
                    risk or "High scrutiny angle; verify claims before publishing.",
                    confidence - 5,
                )
            )

        if len(candidates) < 2:
            candidates.append(
                _angle(
                    "explainer",
                    f"Here is the context behind: {title}",
                    "Summarize the core event, relevant context, and why it matters now.",
                    terms,
                    "Use a concise context-first caption.",
                    risk,
                    confidence,
                )
            )
        if len(candidates) < 2:
            candidates.append(
                _angle(
                    "before-after",
                    f"What changed after this event: {title}",
                    "Contrast what was known before with what changed after the latest report.",
                    terms,
                    "Caption should emphasize the concrete change.",
                    risk,
                    confidence - 1,
                )
            )

        deduped: list[AngleRecommendation] = []
        seen: set[str] = set()
        for candidate in candidates:
            if candidate.name in seen:
                continue
            seen.add(candidate.name)
            deduped.append(candidate)
            if len(deduped) >= limit:
                break
        return deduped


class PerformanceFeedbackAggregator:
    """Aggregate local publish/history metadata into growth-loop signals."""

    def aggregate(self, rows: Iterable[Any]) -> PerformanceFeedback:
        """Return source/topic/angle/window insights with metric fallbacks."""
        buckets: dict[str, dict[str, list[bool]]] = {
            "source": defaultdict(list),
            "topic": defaultdict(list),
            "angle": defaultdict(list),
            "window": defaultdict(list),
        }
        for row in rows:
            success = _fallback_success(row)
            source = _clean_label(_field(row, "source_name") or _field(row, "source") or "Unknown")
            topic = _clean_label(_field(row, "topic") or _field(row, "category") or "Unknown")
            angle = _clean_label(_field(row, "angle_name") or _field(row, "angle") or "unknown")
            window = _posting_window(_field(row, "publish_time") or _field(row, "created_at"))
            buckets["source"][source].append(success)
            buckets["topic"][topic].append(success)
            buckets["angle"][angle].append(success)
            buckets["window"][window].append(success)

        best_sources = _best_signals(buckets["source"], "source")
        weak_sources = _weak_signals(buckets["source"], "source")
        return PerformanceFeedback(
            best_sources=best_sources,
            weak_sources=weak_sources,
            best_angle_patterns=_best_signals(buckets["angle"], "angle"),
            best_posting_windows=_best_signals(buckets["window"], "posting window"),
            best_topics=_best_signals(buckets["topic"], "topic"),
            weak_topics=_weak_signals(buckets["topic"], "topic"),
        )


def text_similarity(left: Any, right: Any) -> float:
    """Return Jaccard similarity over normalized article terms."""
    left_terms = _article_terms(left)
    right_terms = _article_terms(right)
    if not left_terms or not right_terms:
        return 0.0
    return len(left_terms & right_terms) / len(left_terms | right_terms)


def _angle(
    name: str,
    hook: str,
    script_direction: str,
    visual_keywords: Sequence[str],
    caption_direction: str,
    risk_notes: str,
    confidence: float,
) -> AngleRecommendation:
    keywords = tuple(visual_keywords[:8]) or (name,)
    return AngleRecommendation(
        name=name,
        hook=_short_text(hook, 160),
        script_direction=script_direction,
        visual_keywords=keywords,
        caption_direction=caption_direction,
        risk_notes=risk_notes,
        confidence_score=round(_clamp(confidence), 1),
    )


def _article_id(article: Any) -> int:
    return int(_field(article, "id") or 0)


def _field(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _text(article: Any, name: str) -> str:
    value = _field(article, name)
    return " ".join(str(value or "").split())


def _article_text(article: Any) -> str:
    return " ".join(
        part
        for part in (
            _text(article, "title"),
            _text(article, "summary"),
            _text(article, "content"),
        )
        if part
    )


def _article_terms(article: Any) -> set[str]:
    text = _article_text(article)
    raw_keywords = _field(article, "keywords")
    raw_tags = _field(article, "tags")
    if isinstance(raw_keywords, list | tuple | set):
        text += " " + " ".join(str(item) for item in raw_keywords)
    if isinstance(raw_tags, list | tuple | set):
        text += " " + " ".join(str(item) for item in raw_tags)
    return {
        token.casefold()
        for token in _WORD_RE.findall(text)
        if len(token) >= 3 and token.casefold() not in _STOPWORDS
    }


def _ordered_article_terms(article: Any) -> list[str]:
    """Return terms in operator-useful order: keywords, title, then body."""
    ordered: list[str] = []

    def add_tokens(value: Any) -> None:
        for token in _WORD_RE.findall(str(value or "")):
            clean = token.casefold()
            if len(clean) < 3 or clean in _STOPWORDS or clean in ordered:
                continue
            ordered.append(clean)

    raw_keywords = _field(article, "keywords")
    if isinstance(raw_keywords, list | tuple | set):
        for keyword in raw_keywords:
            add_tokens(keyword)
    add_tokens(_text(article, "title"))
    add_tokens(_text(article, "summary"))
    add_tokens(_text(article, "content"))
    return ordered


def _keyword_tuple(article: Any, *, cluster: StoryCluster | None = None) -> tuple[str, ...]:
    terms: list[str] = []
    raw_keywords = _field(article, "keywords")
    if isinstance(raw_keywords, list | tuple | set):
        for value in raw_keywords:
            for token in _WORD_RE.findall(str(value)):
                clean = token.casefold()
                if clean not in terms and clean not in _STOPWORDS:
                    terms.append(clean)
    if cluster is not None:
        for value in cluster.keywords:
            if value not in terms:
                terms.append(value)
    if not terms:
        terms.extend(sorted(_article_terms(article))[:6])
    return tuple(terms[:8])


def _category_value(article: Any) -> str:
    value = _field(article, "category")
    return str(getattr(value, "value", value) or "").strip()


def _status_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip()


def _fold_accents(text: str) -> str:
    """Return ``text`` with Vietnamese/diacritic marks stripped for matching.

    Folds ``?``/``?`` to ``d`` and removes combining marks so allowlist hints
    written in ASCII still match accented source names.
    """
    lowered = text.replace("\u0111", "d").replace("\u0110", "d")
    decomposed = unicodedata.normalize("NFD", lowered)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")

def _source_name(article: Any) -> str:
    source = _field(article, "source")
    return " ".join(str(_field(source, "name", "") or "").split())


def _image_count(article: Any) -> int:
    total = 0
    images = _field(article, "images")
    if isinstance(images, list | tuple):
        total += len([item for item in images if item])
    assets = _field(article, "assets")
    if isinstance(assets, list | tuple):
        total += len([item for item in assets if item])
    return total


def _datetime_field(article: Any, name: str) -> datetime | None:
    value = _field(article, name)
    return value if isinstance(value, datetime) else None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _optional_float(value: Any) -> float | None:
    if isinstance(value, int | float):
        return float(value)
    return None


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def _within_time_window(left: Any, right: Any, window: timedelta) -> bool:
    left_dt = _datetime_field(left, "publish_date") or _datetime_field(left, "created_at")
    right_dt = _datetime_field(right, "publish_date") or _datetime_field(right, "created_at")
    if left_dt is None or right_dt is None:
        return True
    return abs(_as_utc(left_dt) - _as_utc(right_dt)) <= window


def _is_breaking(article: Any, intelligence: ArticleIntelligenceScore | None) -> bool:
    text = _article_text(article).casefold()
    if any(term in text for term in _URGENT_TERMS):
        return True
    return intelligence is not None and intelligence.total >= 75.0


def _has_human_interest(article: Any) -> bool:
    text = _article_text(article).casefold()
    return any(term in text for term in ("victim", "worker", "family", "patient", "student"))


def _has_controversy(article: Any) -> bool:
    text = _article_text(article).casefold()
    return any(term in text for term in ("scandal", "controversy", "dispute", "accused", "claim"))


def _first_number(text: str) -> str:
    match = _NUMBER_RE.search(text)
    return match.group(0) if match else "the key figure"


def _angle_risk_notes(article: Any, intelligence: ArticleIntelligenceScore | None) -> str:
    status = _status_value(_field(article, "fact_check_status"))
    if status == FactCheckStatus.PENDING.value:
        return "Fact-check pending; keep claims source-backed and avoid speculation."
    if status in {FactCheckStatus.NEEDS_REVIEW.value, FactCheckStatus.MANUAL_REVIEW.value}:
        return "Needs review; verify names, numbers, and causality before publishing."
    if intelligence is not None:
        component = intelligence.components.get("duplicate_penalty")
        if component and component.score >= 40:
            return "Similar articles detected; avoid producing duplicate videos."
    return ""


def _short_text(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "..."


def _fallback_success(row: Any) -> bool:
    status = _status_value(_field(row, "status")).casefold()
    if status in {"success", "done", "published", "uploaded"}:
        return True
    if status in {"failed", "cancelled", "blocked"}:
        return False
    post_url = str(_field(row, "post_url") or _field(row, "url") or "").strip()
    return bool(post_url)


def _clean_label(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if text else "Unknown"


def _posting_window(value: Any) -> str:
    if isinstance(value, datetime):
        return f"{value.hour:02d}:00"
    return "Unknown"


def _best_signals(
    bucket: dict[str, list[bool]], dimension: str, *, limit: int = 5
) -> tuple[PerformanceSignal, ...]:
    signals = [_signal(label, samples, dimension) for label, samples in bucket.items()]
    signals.sort(key=lambda item: (item.value, item.sample_size, item.label), reverse=True)
    return tuple(signals[:limit])


def _weak_signals(
    bucket: dict[str, list[bool]], dimension: str, *, limit: int = 5
) -> tuple[PerformanceSignal, ...]:
    signals = [_signal(label, samples, dimension) for label, samples in bucket.items()]
    signals.sort(key=lambda item: (item.value, -item.sample_size, item.label))
    return tuple(signals[:limit])


def _signal(label: str, samples: list[bool], dimension: str) -> PerformanceSignal:
    sample_size = len(samples)
    rate = 0.0 if sample_size == 0 else round((sum(samples) / sample_size) * 100.0, 1)
    return PerformanceSignal(
        label=label,
        value=rate,
        sample_size=sample_size,
        rationale=f"{dimension} success fallback {rate:.1f}% from {sample_size} local sample(s).",
    )
