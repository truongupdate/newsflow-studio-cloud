"""Deterministic cross-source event comparison for Auto Publish."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

_STOP_WORDS = {
    "a",
    "bao",
    "bi",
    "canh",
    "cac",
    "cho",
    "co",
    "cua",
    "da",
    "dang",
    "duoc",
    "giua",
    "khi",
    "lam",
    "mot",
    "nhieu",
    "nguy",
    "o",
    "qua",
    "sau",
    "tai",
    "theo",
    "trong",
    "tu",
    "va",
    "voi",
}
_EVENT_TOKENS = {
    "bao",
    "bom",
    "chay",
    "dongdat",
    "khoto",
    "lu",
    "mua",
    "satlo",
    "tainan",
    "tuvong",
}
_UPDATE_PATTERNS = (
    re.compile(r"\bphat hien them\b"),
    re.compile(r"\btim thay them\b"),
    re.compile(r"\btang len\b"),
    re.compile(r"\bcuu duoc\b"),
    re.compile(r"\bkhoi to them\b"),
    re.compile(r"\bthem\s+\d+\b"),
)


@dataclass(frozen=True, slots=True)
class EventComparison:
    score: float
    is_duplicate: bool
    material_update: bool
    shared_tokens: tuple[str, ...]


def _fold(value: object) -> str:
    text = unicodedata.normalize("NFD", str(value or "").casefold())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d")
    text = re.sub(r"\blũ\b", "lu", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _article_text(article: dict[str, Any]) -> str:
    return " ".join(
        str(article.get(key) or "")
        for key in ("title", "summary", "body", "content")
    )


def _tokens(article: dict[str, Any]) -> set[str]:
    raw = _fold(_article_text(article)).split()
    tokens = {token for token in raw if len(token) >= 2 and token not in _STOP_WORDS}
    pairs = {f"{raw[index]}{raw[index + 1]}" for index in range(len(raw) - 1)}
    return tokens | (pairs & _EVENT_TOKENS)


def _numbers(article: dict[str, Any]) -> set[str]:
    return set(re.findall(r"\b\d+(?:[.,]\d+)?\b", _fold(_article_text(article))))


def _is_material_update(candidate: dict[str, Any], previous: dict[str, Any]) -> bool:
    candidate_text = _fold(_article_text(candidate))
    if not any(pattern.search(candidate_text) for pattern in _UPDATE_PATTERNS):
        return False
    return bool(_numbers(candidate) - _numbers(previous))


def compare_article_events(
    candidate: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    *,
    duplicate_threshold: float = 0.72,
) -> EventComparison:
    """Compare two article payloads while allowing a factual follow-up update."""
    current = candidate if isinstance(candidate, dict) else {}
    prior = previous if isinstance(previous, dict) else {}
    current_tokens = _tokens(current)
    prior_tokens = _tokens(prior)
    if not current_tokens or not prior_tokens:
        return EventComparison(0.0, False, False, ())

    shared = current_tokens & prior_tokens
    score = len(shared) / max(1, min(len(current_tokens), len(prior_tokens)))
    event_overlap = bool(shared & _EVENT_TOKENS)
    material_update = _is_material_update(current, prior)
    shared_numbers = _numbers(current) & _numbers(prior)
    strong_event_anchor = len(shared) >= 8 and bool(shared_numbers)
    duplicate = (
        not material_update
        and event_overlap
        and len(shared) >= 4
        and (score >= duplicate_threshold or strong_event_anchor)
    )
    return EventComparison(
        score=round(score, 4),
        is_duplicate=duplicate,
        material_update=material_update,
        shared_tokens=tuple(sorted(shared)),
    )
