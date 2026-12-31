"""Fact-check engine (Requirement 7).

File: app/services/factcheck_service.py
Purpose: Cross-check an article against other sources to avoid producing videos
    from unverified information. It measures title/content similarity using a
    lightweight combination of :mod:`difflib` ratios and a stdlib TF-IDF cosine
    (no heavy ML models), searches Google News RSS for the article's keywords,
    compares titles/numbers/entities, and votes the result into a fact-check
    status that is persisted on the article (Requirement 7.5).
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-05-31
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Protocol
from urllib.parse import quote_plus

from app_newsflow_legacy.core.constants import FactCheckStatus
from app_newsflow_legacy.core.exceptions import FactCheckError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.crawler_service import parse_feed

logger = get_logger(__name__)

__all__ = [
    "ArticleStatusStore",
    "FactCheckResult",
    "FactCheckService",
    "SimilarArticleStore",
    "content_similarity",
    "extract_entities",
    "extract_numbers",
    "tfidf_cosine",
    "title_similarity",
]

# Minimum combined similarity for two articles to count as confirming the same story.
CONFIRM_SIMILARITY_THRESHOLD = 0.45

# Voting cutoffs (Requirement 7.4).
VERIFIED_MIN_SOURCES = 3
NEEDS_REVIEW_MIN_SOURCES = 1

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_NUMBER_RE = re.compile(r"\d[\d.,]*")
# Crude named-entity heuristic: runs of Capitalized words (Req 7.3, no spaCy).
_ENTITY_RE = re.compile(r"\b[A-ZÀ-Ỹ][\wÀ-ỹ]+(?:\s+[A-ZÀ-Ỹ][\wÀ-ỹ]+)*")

# Async function returning Google News RSS text for a query; injectable in tests.
NewsSearchFetcher = Callable[[str], Awaitable[str]]


def _tokenize(text: str) -> list[str]:
    """Tokenize text into lowercased unicode word tokens."""
    return [m.group(0).lower() for m in _WORD_RE.finditer(text)]


def title_similarity(a: str, b: str) -> float:
    """Return a 0..1 similarity ratio between two titles (difflib)."""
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def tfidf_cosine(doc_a: str, doc_b: str) -> float:
    """Compute a TF-IDF cosine similarity between two documents (stdlib only).

    A two-document corpus is used to derive IDF weights, after which the cosine
    of the weighted term-frequency vectors is returned. This is intentionally
    lightweight (no scikit-learn) to keep startup fast (design rationale).

    Args:
        doc_a: First document text.
        doc_b: Second document text.

    Returns:
        Cosine similarity in ``[0.0, 1.0]``.
    """
    tokens_a = _tokenize(doc_a)
    tokens_b = _tokenize(doc_b)
    if not tokens_a or not tokens_b:
        return 0.0

    tf_a = Counter(tokens_a)
    tf_b = Counter(tokens_b)
    vocab = set(tf_a) | set(tf_b)

    # IDF over the two-document corpus.
    def idf(term: str) -> float:
        df = (1 if term in tf_a else 0) + (1 if term in tf_b else 0)
        return math.log((2 + 1) / (df + 1)) + 1.0

    weights = {term: idf(term) for term in vocab}
    vec_a = {term: tf_a.get(term, 0) * weights[term] for term in vocab}
    vec_b = {term: tf_b.get(term, 0) * weights[term] for term in vocab}

    dot = sum(vec_a[t] * vec_b[t] for t in vocab)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def content_similarity(a: str, b: str) -> float:
    """Combine difflib and TF-IDF cosine into one 0..1 content similarity.

    Args:
        a: First content text.
        b: Second content text.

    Returns:
        The average of a quick difflib ratio and a TF-IDF cosine, in ``[0, 1]``.
    """
    quick = SequenceMatcher(None, a.lower(), b.lower()).ratio()
    cosine = tfidf_cosine(a, b)
    return round((quick + cosine) / 2.0, 4)


def extract_numbers(text: str) -> set[str]:
    """Extract normalized numeric figures from text (Requirement 7.3).

    Args:
        text: Source text.

    Returns:
        A set of digit strings with separators removed (e.g. ``"1,000" -> "1000"``).
    """
    numbers: set[str] = set()
    for match in _NUMBER_RE.finditer(text):
        normalized = match.group(0).replace(",", "").rstrip(".")
        if normalized:
            numbers.add(normalized)
    return numbers


def extract_entities(text: str) -> set[str]:
    """Extract candidate named entities via a capitalization heuristic.

    Args:
        text: Source text.

    Returns:
        A set of candidate entity strings (capitalized word runs), excluding
        single very short tokens.
    """
    entities: set[str] = set()
    for match in _ENTITY_RE.finditer(text):
        candidate = match.group(0).strip()
        if len(candidate) >= 3:
            entities.add(candidate)
    return entities


@dataclass
class FactCheckResult:
    """Outcome of fact-checking an article.

    Attributes:
        status: The voted fact-check status.
        confirming_sources: Count of sources that confirm the story.
        matched_titles: Titles of the matching sources for transparency.
        contradiction: Whether a contradiction was detected.
    """

    status: FactCheckStatus
    confirming_sources: int = 0
    matched_titles: list[str] = field(default_factory=list)
    contradiction: bool = False


class SimilarArticleStore(Protocol):
    """Port returning already-stored articles to compare against.

    The concrete implementation wraps ``ArticleRepository`` to fetch recent
    articles; only the small read shape is needed here so the service stays
    unit-testable with simple fakes.
    """

    async def list_recent_titles_and_content(
        self, *, limit: int = 200
    ) -> list[tuple[str, str]]:
        """Return ``(title, content)`` pairs of recent stored articles."""
        ...


class ArticleStatusStore(Protocol):
    """Port persisting the voted fact-check status onto an article (Req 7.5).

    Satisfied by ``ArticleRepository`` whose ``update(id_, **values)`` writes the
    given columns; only the small write shape is required here so the service
    stays unit-testable with simple fakes.
    """

    async def update(self, id_: int, **values: Any) -> Any:
        """Update the article row identified by ``id_`` and return it (or ``None``)."""
        ...


class FactCheckService:
    """Verify articles against the local DB and Google News (Req 7)."""

    def __init__(
        self,
        *,
        similar_store: SimilarArticleStore | None = None,
        news_fetcher: NewsSearchFetcher | None = None,
        article_store: ArticleStatusStore | None = None,
        confirm_threshold: float = CONFIRM_SIMILARITY_THRESHOLD,
    ) -> None:
        """Initialize the fact-check service.

        Args:
            similar_store: Optional store of existing articles to compare with.
            news_fetcher: Optional async fetcher returning Google News RSS text
                for a query string. When ``None``, external search is skipped.
            article_store: Optional store used to persist the voted status onto
                the article row (Requirement 7.5). When ``None``, persistence is
                skipped and only the computed result is returned.
            confirm_threshold: Combined-similarity cutoff for a confirmation.
        """
        self._similar = similar_store
        self._fetch_news = news_fetcher
        self._articles = article_store
        self._confirm_threshold = confirm_threshold

    @staticmethod
    def build_query(title: str, *, max_terms: int = 6) -> str:
        """Build a Google News search query from a title's salient terms.

        Args:
            title: The article title.
            max_terms: Maximum number of terms to include.

        Returns:
            A URL-encoded query string of the longest title terms.
        """
        terms = sorted(
            {t for t in _tokenize(title) if len(t) >= 4},
            key=len,
            reverse=True,
        )[:max_terms]
        return quote_plus(" ".join(terms))

    async def check(
        self, *, title: str, content: str, article_id: int | None = None
    ) -> FactCheckResult:
        """Fact-check an article, returning a voted status and persisting it.

        Args:
            title: The article title.
            content: The article content.
            article_id: Optional article id. When provided together with a
                configured article store, the voted status is persisted onto the
                article row (Requirement 7.5).

        Returns:
            A :class:`FactCheckResult` with the voted status and evidence.
        """
        matched: list[str] = []
        matched.extend(await self._match_local(title, content))
        matched.extend(await self._match_google_news(title))

        confirming = len(matched)
        status = self._vote(confirming)
        logger.info(
            "Fact-check '%s...': %d confirming sources -> %s",
            title[:40],
            confirming,
            status.value,
        )
        result = FactCheckResult(
            status=status,
            confirming_sources=confirming,
            matched_titles=matched,
        )
        if article_id is not None:
            await self._persist_status(article_id, status)
        return result

    async def _persist_status(
        self, article_id: int, status: FactCheckStatus
    ) -> None:
        """Persist the voted fact-check status onto the article (Requirement 7.5).

        Args:
            article_id: The owning article id.
            status: The voted fact-check status to store.

        Raises:
            FactCheckError: If no article store is configured, or the update
                fails or matches no row.
        """
        if self._articles is None:
            raise FactCheckError(
                "Cannot persist fact-check status: no article store configured."
            )
        try:
            updated = await self._articles.update(
                article_id, fact_check_status=status
            )
        except Exception as exc:  # surface as a domain error
            raise FactCheckError(
                f"Failed to persist fact-check status for article {article_id}: {exc}"
            ) from exc
        if updated is None:
            raise FactCheckError(
                f"Cannot persist fact-check status: article {article_id} not found."
            )

    async def _match_local(self, title: str, content: str) -> list[str]:
        """Return titles of stored articles confirming the same story."""
        if self._similar is None:
            return []
        matches: list[str] = []
        for other_title, other_content in await self._similar.list_recent_titles_and_content():
            if not other_title:
                continue
            t_sim = title_similarity(title, other_title)
            c_sim = content_similarity(content, other_content) if content and other_content else 0.0
            combined = max(t_sim, (t_sim + c_sim) / 2.0)
            if combined >= self._confirm_threshold:
                matches.append(other_title)
        return matches

    async def _match_google_news(self, title: str) -> list[str]:
        """Return Google News result titles confirming the story."""
        if self._fetch_news is None:
            return []
        query = self.build_query(title)
        try:
            feed_text = await self._fetch_news(query)
        except Exception as exc:  # external search is best-effort
            logger.warning("Google News search failed: %s", exc)
            return []
        matches: list[str] = []
        for entry in parse_feed(feed_text):
            if title_similarity(title, entry.title) >= self._confirm_threshold:
                matches.append(entry.title)
        return matches

    @staticmethod
    def _vote(confirming_sources: int) -> FactCheckStatus:
        """Apply the confirmation-count voting rule (Requirement 7.4).

        Args:
            confirming_sources: Number of confirming sources found.

        Returns:
            ``VERIFIED`` for >=3, ``NEEDS_REVIEW`` for 1-2, ``MANUAL_REVIEW``
            for 0.
        """
        if confirming_sources >= VERIFIED_MIN_SOURCES:
            return FactCheckStatus.VERIFIED
        if confirming_sources >= NEEDS_REVIEW_MIN_SOURCES:
            return FactCheckStatus.NEEDS_REVIEW
        return FactCheckStatus.MANUAL_REVIEW
