"""Heuristic auto-scorer for benchmarked script outputs.

File: scripts/benchmark/scoring.py
Purpose: Turn a parsed model response into the five product scores (content
    accuracy, hook quality, voice-over naturalness, virality, ready-to-use)
    plus structural validity. Scoring is deterministic and offline so the
    benchmark needs no extra LLM calls and stays reproducible. Each criterion
    is 0-10; the total is their sum (0-50).
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass

from .schema import MAX_VERBATIM_WORDS, WORD_RANGES

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    """Lowercased unicode word tokens."""
    return [m.group(0).lower() for m in _WORD_RE.finditer(text or "")]

def _fold_text(text: str) -> str:
    """Lowercase and strip accents for language-tolerant cue matching."""
    folded = unicodedata.normalize("NFD", text.lower())
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return stripped.replace("đ", "d")


def max_consecutive_verbatim(source: str, candidate: str) -> int:
    """Longest run of consecutive words shared verbatim (LCS-substring)."""
    src = _tokens(source)
    cand = _tokens(candidate)
    if not src or not cand:
        return 0
    prev = [0] * (len(cand) + 1)
    best = 0
    for s in src:
        cur = [0] * (len(cand) + 1)
        for j, c in enumerate(cand, start=1):
            if s == c:
                run = prev[j - 1] + 1
                cur[j] = run
                best = max(best, run)
        prev = cur
    return best


@dataclass
class Scores:
    """Per-criterion scores (each 0-10) and the derived total (0-50)."""

    content_accuracy: float = 0.0
    hook_quality: float = 0.0
    voiceover_naturalness: float = 0.0
    virality: float = 0.0
    ready_to_use: float = 0.0

    @property
    def total(self) -> float:
        """Sum of the five criteria (0-50)."""
        return round(
            self.content_accuracy
            + self.hook_quality
            + self.voiceover_naturalness
            + self.virality
            + self.ready_to_use,
            2,
        )

    def as_dict(self) -> dict:
        """Serialize including the derived total."""
        data = asdict(self)
        data["total"] = self.total
        return data


def _clamp(value: float, low: float = 0.0, high: float = 10.0) -> float:
    return max(low, min(high, value))


def _keyword_overlap(source: str, candidate: str) -> float:
    """Fraction of salient source content words reflected in the candidate.

    Uses a length-3 floor so it works for languages with short tokens
    (Vietnamese syllables, CJK) as well as English, and weights by frequency so
    the dominant topical words matter most.
    """
    from collections import Counter

    src_counts = Counter(t for t in _tokens(source) if len(t) >= 3)
    if not src_counts:
        return 0.0
    cand = set(_tokens(candidate))
    # Keep the most frequent salient source words as the "must-cover" set.
    top = [w for w, _ in src_counts.most_common(40)]
    hit = sum(1 for w in top if w in cand)
    return hit / len(top)


def score_response(
    *,
    parsed: dict,
    source_title: str,
    source_content: str,
    duration_s: int,
) -> Scores:
    """Score one parsed model response against the source article.

    Args:
        parsed: The model's JSON response as a dict (already schema-coerced).
        source_title: The source article title.
        source_content: The source article body.
        duration_s: Target duration (30/45/60) the script was generated for.

    Returns:
        A populated :class:`Scores`.
    """
    hook = str(parsed.get("hook", ""))
    body = str(parsed.get("body", ""))
    ending = str(parsed.get("ending", ""))
    cta = str(parsed.get("cta", ""))
    voice = str(parsed.get("voice_over", "")) or f"{hook} {body} {ending} {cta}"
    caption = str(parsed.get("caption", ""))
    hashtags = parsed.get("hashtags", []) or []
    scenes = parsed.get("scenes", []) or []
    source = f"{source_title}\n{source_content}"

    scores = Scores()

    # --- Content accuracy: keyword coverage, penalize verbatim copying -------
    overlap = _keyword_overlap(source, f"{hook} {body} {ending}")
    verbatim = max_consecutive_verbatim(source_content, voice)
    acc = overlap * 12.0  # full coverage saturates above 10
    if verbatim > MAX_VERBATIM_WORDS:
        acc -= (verbatim - MAX_VERBATIM_WORDS) * 1.5
    scores.content_accuracy = round(_clamp(acc), 2)

    # --- Hook quality: length sweet spot + curiosity/number/question cues ----
    hook_words = len(_tokens(hook))
    hq = 0.0
    if 4 <= hook_words <= 22:
        hq += 6.0
    elif hook_words:
        hq += 3.0
    if "?" in hook:
        hq += 1.5
    if re.search(r"\d", hook):
        hq += 1.0
    if re.search(r"[!?:]", hook):
        hq += 0.5
    cur_words = (
        "bi mat", "soc", "bat ngo", "su that", "canh bao", "nguy",
        "nguy co", "khan cap", "dang chu y", "vi sao", "chuyen gi",
        "secret", "shock", "warning", "truth", "never", "stop",
    )
    if any(w in _fold_text(hook) for w in cur_words):
        hq += 1.5
    scores.hook_quality = round(_clamp(hq), 2)

    # --- Voice-over naturalness: word-count fit + sentence flow --------------
    low, high = WORD_RANGES[duration_s]
    vo_words = len(_tokens(voice))
    if low <= vo_words <= high:
        fit = 7.0
    else:
        # Linear falloff outside the band.
        delta = (low - vo_words) if vo_words < low else (vo_words - high)
        fit = _clamp(7.0 - delta / 8.0, 0.0, 7.0)
    sentences = [s for s in re.split(r"[.!?…]+", voice) if s.strip()]
    if sentences:
        avg = sum(len(_tokens(s)) for s in sentences) / len(sentences)
        if 6 <= avg <= 20:
            fit += 3.0
        elif avg:
            fit += 1.0
    scores.voiceover_naturalness = round(_clamp(fit), 2)

    # --- Virality: hashtags, caption, emoji, CTA presence --------------------
    vir = 0.0
    n_tags = len([h for h in hashtags if str(h).strip()])
    if 10 <= n_tags <= 15:
        vir += 4.0
    elif n_tags:
        vir += 2.0
    if caption.strip():
        vir += 2.0
    if re.search(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", caption):
        vir += 1.5
    if cta.strip():
        vir += 1.5
    if re.search(r"\d", f"{hook} {caption}"):
        vir += 1.0
    scores.virality = round(_clamp(vir), 2)

    # --- Ready-to-use: structural completeness incl. scene coverage ----------
    rtu = 0.0
    required = [hook, body, ending, cta, voice, caption]
    rtu += sum(1.0 for f in required if f.strip())  # up to 6
    if n_tags >= 10:
        rtu += 1.0
    if scenes:
        rtu += 1.0
        total_scene = sum(_safe_int(s.get("duration")) for s in scenes
                          if isinstance(s, dict))
        if abs(total_scene - duration_s) <= max(5, duration_s * 0.25):
            rtu += 1.0
        if all(isinstance(s, dict) and str(s.get("visual_prompt", "")).strip()
               and str(s.get("voice_over", "")).strip() for s in scenes):
            rtu += 1.0
    if max_consecutive_verbatim(source_content, voice) <= MAX_VERBATIM_WORDS:
        # already mostly covered; no extra bonus, just no penalty
        pass
    scores.ready_to_use = round(_clamp(rtu), 2)

    return scores


def _safe_int(value: object) -> int:
    """Coerce a value to int, defaulting to 0."""
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
