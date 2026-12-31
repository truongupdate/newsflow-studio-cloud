"""AI-assisted and rule-based voice emotion planning."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field, field_validator

from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text
from app_newsflow_legacy.services.voice_catalog import ALLOWED_VOICE_IDS, DEFAULT_VOICE_ID, safe_voice_id

logger = get_logger(__name__)

__all__ = [
    "VOICE_EMOTION_PROFILES",
    "VoiceEmotionInput",
    "VoiceEmotionPlan",
    "VoiceEmotionSegment",
    "VoiceEmotionPlanner",
]

VOICE_EMOTION_PROFILES: tuple[str, ...] = (
    "auto",
    "urgent",
    "warm",
    "serious",
    "dramatic",
    "calm_explainer",
)
_OUTPUT_PROFILES = tuple(profile for profile in VOICE_EMOTION_PROFILES if profile != "auto")
_PROFILE_SET = set(VOICE_EMOTION_PROFILES)

_PROFILE_VOICES: dict[str, str] = {
    "urgent": "tranthanh3870",
    "warm": "banmai",
    "serious": "deepman3909",
    "dramatic": "chieuthanh",
    "calm_explainer": "vi_VN-vais1000-medium",
    "neutral": DEFAULT_VOICE_ID,
}
_MAX_TTS_PHRASE_WORDS = 14
_MIN_TTS_PHRASE_WORDS = 8
_TTS_WEAK_ENDINGS = {
    "a",
    "anh",
    "ban",
    "bay",
    "cho",
    "co",
    "cua",
    "dang",
    "de",
    "den",
    "do",
    "du",
    "duoc",
    "gan",
    "la",
    "long",
    "mot",
    "san",
    "se",
    "thanh",
    "theo",
    "tinh",
    "toi",
    "tram",
    "tu",
    "tuyen",
    "vao",
    "ve",
    "voi",
}

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)


@runtime_checkable
class VoiceEmotionAI(Protocol):
    """Minimal AI provider contract used by the voice emotion planner."""

    async def complete_json(self, system: str, user: str, schema: type[_SchemaT]) -> _SchemaT:
        """Complete a prompt and parse the response into ``schema``."""
        ...


class _VoiceEmotionSegmentDraft(BaseModel):
    """Per-segment emotion returned by the AI voice emotion planner."""

    index: int = Field(default=0, ge=0)
    profile: str = Field(default="calm_explainer")
    rationale: str = Field(default="", max_length=160)

    @field_validator("profile")
    @classmethod
    def _clean_profile(cls, value: str) -> str:
        profile = str(value or "").strip()
        return profile if profile in _OUTPUT_PROFILES else "calm_explainer"

class _VoiceEmotionDraft(BaseModel):
    """Schema returned by the AI voice emotion planner."""

    profile: str = Field(default="calm_explainer")
    voice_id: str = Field(default=DEFAULT_VOICE_ID)
    rationale: str = Field(default="", max_length=240)
    segments: list[_VoiceEmotionSegmentDraft] = Field(default_factory=list)

    @field_validator("profile")
    @classmethod
    def _clean_profile(cls, value: str) -> str:
        profile = str(value or "").strip()
        return profile if profile in _OUTPUT_PROFILES else "calm_explainer"


@dataclass(frozen=True)
class VoiceEmotionInput:
    """Input used to choose a voice emotion profile for a narration."""

    title: str
    category: str
    narration: str
    tts_text: str
    requested_voice_id: str
    profile: str = "auto"
    enabled: bool = True


@dataclass(frozen=True)
class VoiceEmotionSegment:
    """Emotion profile for one clean TTS segment."""

    index: int
    text: str
    profile: str
    rationale: str = ""

@dataclass(frozen=True)
class VoiceEmotionPlan:
    """Final voice emotion decision used by voice synthesis."""

    profile: str
    voice_id: str
    tts_text: str
    segments: tuple[VoiceEmotionSegment, ...] = ()
    rationale: str = ""
    fallback_reason: str | None = None


class VoiceEmotionPlanner:
    """Choose emotion, model id, and speech pacing for TTS.

    AI is used when available, but the planner always has a deterministic
    fallback. The planner never rewrites the spoken text; AI may only choose a
    profile and a safe voice id. This keeps filler sounds and unsuitable
    emotional interjections out of narration.
    """

    def __init__(self, ai_provider: VoiceEmotionAI | None = None) -> None:
        self._ai = ai_provider

    async def plan(self, inputs: VoiceEmotionInput) -> VoiceEmotionPlan:
        """Return an expressive voice plan for the given narration."""
        requested_voice = safe_voice_id(inputs.requested_voice_id)
        base_text = _clean_text(inputs.tts_text or inputs.narration)
        base_segments = _segment_tts_text(base_text)
        if not inputs.enabled:
            return VoiceEmotionPlan(
                profile="neutral",
                voice_id=requested_voice,
                tts_text=base_text,
                segments=_segments_with_profile(base_segments, "neutral"),
                rationale="AI voice emotion disabled.",
            )

        forced_profile = _normalize_requested_profile(inputs.profile)
        if self._ai is not None:
            try:
                draft = await self._ai.complete_json(
                    self._system_prompt(forced_profile),
                    self._user_prompt(inputs, base_text),
                    _VoiceEmotionDraft,
                )
                return self._plan_from_draft(
                    draft, inputs, base_text, base_segments, forced_profile
                )
            except Exception as exc:
                logger.warning(
                    "AI voice emotion planning failed, using fallback: %s",
                    redact_sensitive_text(exc),
                )

        return self._fallback_plan(
            inputs, base_text, base_segments, forced_profile, reason="ai_unavailable"
        )

    def _plan_from_draft(
        self,
        draft: _VoiceEmotionDraft,
        inputs: VoiceEmotionInput,
        base_text: str,
        base_segments: tuple[str, ...],
        forced_profile: str | None,
    ) -> VoiceEmotionPlan:
        profile = forced_profile or draft.profile
        if profile not in _OUTPUT_PROFILES:
            profile = _classify_profile(inputs)
        segments = self._segments_from_draft(draft, inputs, base_segments, forced_profile)
        return VoiceEmotionPlan(
            profile=profile,
            voice_id=safe_voice_id(draft.voice_id, fallback=_voice_for_profile(profile)),
            tts_text=base_text,
            segments=segments,
            rationale=draft.rationale.strip(),
        )

    def _fallback_plan(
        self,
        inputs: VoiceEmotionInput,
        base_text: str,
        base_segments: tuple[str, ...],
        forced_profile: str | None,
        *,
        reason: str,
    ) -> VoiceEmotionPlan:
        profile = forced_profile or _classify_profile(inputs)
        return VoiceEmotionPlan(
            profile=profile,
            voice_id=_voice_for_profile(profile),
            tts_text=base_text,
            segments=_fallback_segments(inputs, base_segments, forced_profile),
            rationale="Rule-based voice emotion fallback.",
            fallback_reason=reason,
        )

    def _segments_from_draft(
        self,
        draft: _VoiceEmotionDraft,
        inputs: VoiceEmotionInput,
        base_segments: tuple[str, ...],
        forced_profile: str | None,
    ) -> tuple[VoiceEmotionSegment, ...]:
        by_index: dict[int, _VoiceEmotionSegmentDraft] = {
            int(segment.index): segment
            for segment in draft.segments
            if 0 <= int(segment.index) < len(base_segments)
        }
        rendered: list[VoiceEmotionSegment] = []
        for index, text in enumerate(base_segments):
            if forced_profile is not None:
                profile = forced_profile
                rationale = "Requested profile."
            elif index in by_index:
                profile = by_index[index].profile
                rationale = by_index[index].rationale.strip()
            else:
                segment_inputs = VoiceEmotionInput(
                    title=inputs.title,
                    category=inputs.category,
                    narration=text,
                    tts_text=text,
                    requested_voice_id=inputs.requested_voice_id,
                    profile="auto",
                    enabled=True,
                )
                profile = _classify_profile(segment_inputs)
                rationale = "Rule-based segment fallback."
            rendered.append(
                VoiceEmotionSegment(
                    index=index,
                    text=text,
                    profile=profile if profile in _OUTPUT_PROFILES else "calm_explainer",
                    rationale=rationale,
                )
            )
        return tuple(rendered)

    @staticmethod
    def _system_prompt(forced_profile: str | None) -> str:
        profile_instruction = (
            f"Use the requested profile '{forced_profile}'. "
            if forced_profile is not None
            else "Choose the best profile from the story content and category. "
        )
        return (
            "You choose voice emotion for short Vietnamese news narration. "
            f"{profile_instruction}"
            "Allowed profiles: urgent, warm, serious, dramatic, calm_explainer. "
            "Allowed voice_id values only: " + ", ".join(ALLOWED_VOICE_IDS) + ". "
            "Also return a segments array assigning one profile per input segment index. "
            "Do not rewrite the narration. Do not add filler sounds, laughs, sighs, "
            "breaths, interjections, facts, names, dates, numbers, opinions, or calls "
            "to action. Return JSON only."
        )

    @staticmethod
    def _user_prompt(inputs: VoiceEmotionInput, base_text: str) -> str:
        return (
            f"TITLE: {inputs.title.strip()}\n"
            f"CATEGORY: {inputs.category.strip()}\n"
            f"REQUESTED_VOICE: {inputs.requested_voice_id.strip()}\n"
            f"NARRATION_FOR_TTS:\n{base_text}\n\n"
            "SEGMENTS:\n"
            + "\n".join(
                f"{index}: {segment}"
                for index, segment in enumerate(_segment_tts_text(base_text))
            )
        )


def _normalize_requested_profile(profile: str) -> str | None:
    value = str(profile or "auto").strip()
    if not value or value == "auto":
        return None
    return value if value in _PROFILE_SET and value != "auto" else None


def _classify_profile(inputs: VoiceEmotionInput) -> str:
    text = f"{inputs.title} {inputs.category} {inputs.narration}".lower()
    normalized = _strip_accents(text)
    urgent_terms = (
        "kh\u1ea9n",
        "n\u00f3ng",
        "tai n\u1ea1n",
        "ch\u00e1y",
        "c\u1ee9u",
        "b\u00e3o",
        "l\u0169",
        "c\u1ea3nh b\u00e1o",
    )
    urgent_ascii_terms = (
        "khan",
        "tin nong",
        "tai nan",
        "chay",
        "cap cuu",
        "cuu ho",
        "canh bao",
        "bao so",
        "lu lut",
        "lu quet",
    )
    dramatic_terms = (
        "s\u1ed1c",
        "b\u1ea5t ng\u1edd",
        "l\u1ed9",
        "g\u00e2y s\u1ed1t",
        "tranh c\u00e3i",
        "k\u1ecbch t\u00ednh",
    )
    dramatic_ascii_terms = (
        "soc",
        "bat ngo",
        "lo dien",
        "lo clip",
        "gay sot",
        "tranh cai",
        "kich tinh",
    )
    serious_terms = (
        "ch\u00ednh tr\u1ecb",
        "ph\u00e1p lu\u1eadt",
        "t\u00f2a",
        "y t\u1ebf",
        "kinh t\u1ebf",
        "qu\u1ed1c h\u1ed9i",
    )
    serious_ascii_terms = (
        "chinh tri",
        "phap luat",
        "toa",
        "y te",
        "kinh te",
        "quoc hoi",
    )
    warm_terms = (
        "\u0111\u1eddi s\u1ed1ng",
        "gi\u00e1o d\u1ee5c",
        "gia \u0111\u00ecnh",
        "tr\u1ebb em",
        "c\u1ed9ng \u0111\u1ed3ng",
        "nh\u00e2n \u00e1i",
    )
    warm_ascii_terms = (
        "doi song",
        "giao duc",
        "gia dinh",
        "tre em",
        "cong dong",
        "nhan ai",
    )
    if _contains_any(text, normalized, urgent_terms, urgent_ascii_terms):
        return "urgent"
    if _contains_any(text, normalized, dramatic_terms, dramatic_ascii_terms):
        return "dramatic"
    if _contains_any(text, normalized, serious_terms, serious_ascii_terms):
        return "serious"
    if _contains_any(text, normalized, warm_terms, warm_ascii_terms):
        return "warm"
    return "calm_explainer"


def _contains_any(
    text: str,
    normalized: str,
    terms: tuple[str, ...],
    normalized_terms: tuple[str, ...],
) -> bool:
    return any(_contains_term(text, term) for term in terms) or any(
        _contains_term(normalized, term) for term in normalized_terms
    )


def _contains_term(text: str, term: str) -> bool:
    if " " in term:
        return term in text
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text) is not None


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    ascii_text = "".join(
        char for char in decomposed if unicodedata.category(char) != "Mn"
    )
    return ascii_text.replace("\u0111", "d").replace("\u0110", "d")


def _voice_for_profile(profile: str) -> str:
    return safe_voice_id(_PROFILE_VOICES.get(profile, DEFAULT_VOICE_ID))


def _clean_text(text: str) -> str:
    return re.sub(r"[ \t]+", " ", str(text or "")).strip()


def _segment_tts_text(text: str, *, max_chars: int = 260) -> tuple[str, ...]:
    clean = _clean_text(text)
    if not clean:
        return ()
    paragraphs = [part.strip() for part in re.split(r"\n{2,}", clean) if part.strip()]
    source_parts = paragraphs or [clean]
    segments: list[str] = []
    for part in source_parts:
        sentences = [
            sentence.strip()
            for sentence in re.split(r"(?<=[.!?])\s+", part)
            if sentence.strip()
        ] or [part]
        current = ""
        for sentence in sentences:
            candidate = f"{current} {sentence}".strip() if current else sentence
            if current and len(candidate) > max_chars:
                segments.append(current)
                current = sentence
            else:
                current = candidate
        if current:
            segments.append(current)
    return tuple(segments) or (clean,)


def _segments_with_profile(
    segments: tuple[str, ...],
    profile: str,
) -> tuple[VoiceEmotionSegment, ...]:
    safe_profile = profile if profile in _OUTPUT_PROFILES or profile == "neutral" else "calm_explainer"
    return tuple(
        VoiceEmotionSegment(index=index, text=text, profile=safe_profile)
        for index, text in enumerate(segments)
    )


def _fallback_segments(
    inputs: VoiceEmotionInput,
    segments: tuple[str, ...],
    forced_profile: str | None,
) -> tuple[VoiceEmotionSegment, ...]:
    if forced_profile is not None:
        return _segments_with_profile(segments, forced_profile)
    rendered: list[VoiceEmotionSegment] = []
    for index, text in enumerate(segments):
        segment_inputs = VoiceEmotionInput(
            title=inputs.title,
            category=inputs.category,
            narration=text,
            tts_text=text,
            requested_voice_id=inputs.requested_voice_id,
            profile="auto",
            enabled=True,
        )
        rendered.append(
            VoiceEmotionSegment(
                index=index,
                text=text,
                profile=_classify_profile(segment_inputs),
                rationale="Rule-based segment fallback.",
            )
        )
    return tuple(rendered)


def _expressive_text(text: str, profile: str) -> str:
    clean = _clean_text(text)
    if not clean:
        return clean
    sentences = _split_sentences(clean)
    if not sentences:
        return clean
    if profile == "urgent":
        return _join_with_pauses(sentences, opener_suffix="!", pause="\n")
    if profile == "dramatic":
        return _join_with_pauses(sentences, opener_suffix="...", pause="\n")
    if profile == "serious":
        return _join_with_pauses(sentences, opener_suffix=".", pause="\n")
    if profile == "warm":
        return _join_with_pauses(sentences, opener_suffix=",", pause="\n")
    return _join_with_pauses(sentences, opener_suffix=".", pause="\n")


def _split_sentences(text: str) -> list[str]:
    chunks = re.split(r"(?<=[.!?])\s+|\n+", text)
    sentences: list[str] = []
    for chunk in chunks:
        clean = chunk.strip(" .!?\n\t")
        if not clean:
            continue
        sentences.extend(_split_long_tts_phrase(clean))
    return sentences

def _split_long_tts_phrase(text: str) -> list[str]:
    """Split long punctuation-free TTS text into natural breath groups."""
    words = text.split()
    if len(words) <= _MAX_TTS_PHRASE_WORDS:
        return [text]
    phrases: list[str] = []
    index = 0
    while index < len(words):
        end = _natural_tts_split_end(words, index)
        phrases.append(" ".join(words[index:end]))
        index = end
    return phrases

def _natural_tts_split_end(words: list[str], start: int) -> int:
    """Return a breath-group end that avoids dangling connector words."""
    max_end = min(len(words), start + _MAX_TTS_PHRASE_WORDS)
    if max_end >= len(words):
        return len(words)
    min_end = min(max_end, start + _MIN_TTS_PHRASE_WORDS)
    for end in range(max_end, min_end - 1, -1):
        if not _tts_word_is_weak_ending(words[end - 1]):
            return end
    return max_end

def _tts_word_is_weak_ending(word: str) -> bool:
    clean = _strip_accents(word).lower().strip(".,;:!?()[]\"'")
    if not clean:
        return True
    return clean in _TTS_WEAK_ENDINGS


def _join_with_pauses(sentences: list[str], *, opener_suffix: str, pause: str) -> str:
    rendered: list[str] = []
    for index, sentence in enumerate(sentences):
        suffix = opener_suffix if index == 0 else _terminal_for(sentence)
        rendered.append(f"{sentence}{suffix}")
    return pause.join(rendered)


def _terminal_for(sentence: str) -> str:
    return "?" if sentence.strip().endswith("?") else "."
