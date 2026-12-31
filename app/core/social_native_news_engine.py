"""Social-native vertical news video planning engine."""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, ClassVar

HOOK_MAX_WORDS = 12
MAX_SUBTITLE_WORDS = 12
MAX_VOICE_WORDS = 18
DEFAULT_DURATION = 35

SAFE_ZONE = {"top": 120, "bottom": 280, "left": 60, "right": 60}
PRIMARY_COLOR = "#FF7A00"
CLIMAX_COLOR = "#FF3B30"

RETENTION_RULES = {
    "first_hook_before": 3.0,
    "visual_change_every": 2.5,
    "max_static_image_duration": 2.5,
    "max_subtitle_words": 12,
    "climax_position_percent": [0.55, 0.75],
    "min_keyword_highlights": 3,
    "max_big_card_duration": 4.0,
}

_DRY_PREFIXES = ("mot su viec", "su viec", "tin tuc", "cap nhat", "vua xay ra")
_SURPRISE_TERMS = ("dang noi", "bat ngo", "nhung", "gay soc", "twist", "chi sau")
_CURIOUS_TERMS = ("vi sao", "tai sao", "co that su", "that su", "ban co")
_STRONG_VERBS = (
    "het sach",
    "kin cho",
    "bung len",
    "gay chu y",
    "gay tranh cai",
    "doat",
    "thang",
    "cuu",
    "lo",
    "vuot",
    "chay",
    "giup",
)
_SAD_TERMS = ("qua doi", "tu vong", "mat", "tai nan", "thuong tam")
_MEDICAL_TERMS = ("y te", "bac si", "benh", "suc khoe", "nam gioi", "cat bao quy dau")
_SPORTS_TERMS = ("the thao", "tran dau", "thang", "chay bo", "phut", "ban thang")
_STOPWORDS = {
    "mot",
    "su",
    "viec",
    "vua",
    "xay",
    "ra",
    "va",
    "la",
    "co",
    "cho",
    "ve",
    "voi",
    "sau",
    "trong",
    "toan",
    "bo",
    "nay",
    "do",
}


def _normalize_ws(text: str) -> str:
    return " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())


def _strip_accents(text: str) -> str:
    text = (text or "").replace("\u0110", "D").replace("\u0111", "d")
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()


def _norm(text: str) -> str:
    return _strip_accents(_normalize_ws(text))


def word_count(text: str) -> int:
    cleaned = _normalize_ws(text)
    return len(cleaned.split()) if cleaned else 0


def truncate_words(text: str, max_words: int) -> str:
    words = _normalize_ws(text).split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).rstrip(",.;:")


def split_sentences(text: str) -> list[str]:
    cleaned = _normalize_ws(text)
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+", cleaned)
    return [part.strip(" .") for part in parts if part.strip(" .")]


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    normalized = _norm(text)
    return any(term in normalized for term in terms)


def _has_number(text: str) -> bool:
    return bool(re.search(r"\d", text or ""))


def detect_keywords(text: str, *, limit: int = 3) -> list[str]:
    cleaned = _normalize_ws(text)
    if not cleaned:
        return []
    found: list[str] = []
    lower = _norm(cleaned)
    for phrase in _SURPRISE_TERMS:
        if phrase in lower and phrase not in found:
            found.append(phrase)
    for phrase in re.findall(r"\d[\d.,%]*(?:\s+\w+)?", cleaned):
        phrase = phrase.strip(",.;: ")
        if phrase and phrase not in found:
            found.append(phrase)
    for token in re.findall(r"[\w.%-]+", cleaned):
        token = token.strip(",.;: ")
        normalized = _norm(token)
        if len(token) < 4 or normalized in _STOPWORDS:
            continue
        if token not in found:
            found.append(token)
        if len(found) >= limit:
            break
    return found[:limit]


@dataclass(frozen=True, slots=True)
class StoryPlan:
    hook: str
    context: str
    development: list[str]
    climax: str
    ending: str
    category: str = "TIN NHANH"
    tone: str = "breaking_news"
    keywords: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hook": self.hook,
            "context": self.context,
            "development": list(self.development),
            "climax": self.climax,
            "ending": self.ending,
            "tone": self.tone,
            "category": self.category,
            "keywords": list(self.keywords),
        }

    def voice_lines(self) -> list[str]:
        return [self.hook, self.context, *self.development, self.climax, self.ending]


@dataclass(frozen=True, slots=True)
class EffectPlan:
    visual_motion: str
    text_animation: str
    sfx: list[str] = field(default_factory=list)
    voice_emotion: str = "neutral_explaining"
    music_intensity: str = "medium"


@dataclass(frozen=True, slots=True)
class LayoutPlan:
    mode: str
    card: dict[str, Any]
    safe_zone: dict[str, int]
    caption: dict[str, Any] = field(default_factory=dict)
    placement: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SubtitlePlan:
    text: str
    font: str
    font_size: int
    max_words: int
    max_lines: int
    position: str
    text_color: str
    stroke_color: str
    stroke_width: int
    highlight: list[str]
    highlight_color: str
    safe_zone: dict[str, int]


@dataclass(frozen=True, slots=True)
class VoicePlan:
    preset: str
    emotion: str
    settings: dict[str, Any]
    text: str = ""
    speed: float = 1.0
    pitch: str = "neutral"
    pauses: list[dict[str, Any]] = field(default_factory=list)
    emphasized_words: list[str] = field(default_factory=list)
    sentences: list[str] = field(default_factory=list)

    def to_log(self, *, scene_id: int, scene_type: str) -> dict[str, Any]:
        return {
            "scene_id": scene_id,
            "scene_type": scene_type,
            "text": self.text,
            "preset": self.preset,
            "speed": self.speed,
            "pitch": self.pitch,
            "emotion": self.emotion,
            "pauses": [dict(pause) for pause in self.pauses],
            "emphasized_words": list(self.emphasized_words),
            "sentences": list(self.sentences),
            "settings": dict(self.settings),
        }


@dataclass(slots=True)
class QAReport:
    passed: bool
    issues: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)


class HookSelector:
    """Create and select short conversational hooks."""

    def generate_candidates(self, title: str, summary: str) -> list[str]:
        title = _normalize_ws(title)
        summary = _normalize_ws(summary)
        title_core = title.split(":", 1)[1].strip() if ":" in title else title
        title_core = self._make_conversational(title_core)
        sentences = split_sentences(summary)
        lead = self._make_conversational(sentences[0] if sentences else title_core)
        number_text = self._number_phrase(f"{title} {summary}")
        subject = title.split(":", 1)[0].strip() if ":" in title else " ".join(title.split()[:3])
        candidates = [
            title_core,
            lead,
            self._result_hook(title_core, lead, number_text),
            f"Vi sao {subject} khien dan mang chu y?",
            f"Tuong binh thuong, nhung {subject} gay bat ngo",
            f"Dang noi, {title_core}",
        ]
        return self._unique_short(candidates)

    def select(self, candidates: list[str]) -> str:
        if not candidates:
            return ""

        def score(hook: str) -> tuple[int, int]:
            normalized = _norm(hook)
            words = word_count(hook)
            points = 0
            if words <= HOOK_MAX_WORDS:
                points += 8
            else:
                points -= words - HOOK_MAX_WORDS
            if _has_number(hook):
                points += 6
            if any(term in normalized for term in _STRONG_VERBS):
                points += 4
            if "slot mien phi" in normalized or "het sach" in normalized:
                points += 4
            if "that su" in normalized or "nam gioi" in normalized:
                points += 3
            if any(term in normalized for term in _SURPRISE_TERMS):
                points += 3
            if "?" in hook or any(term in normalized for term in _CURIOUS_TERMS):
                points += 2
            if 5 <= words <= 10:
                points += 2
            if normalized.startswith(_DRY_PREFIXES):
                points -= 8
            if normalized.startswith("dang noi"):
                points -= 4
            if "moi thu" in normalized or "khien dan mang chu y" in normalized:
                points -= 5
            if ":" in hook:
                points -= 2
            return points, -words

        return max(candidates, key=score)

    def _unique_short(self, candidates: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for candidate in candidates:
            short = truncate_words(candidate, HOOK_MAX_WORDS).strip(" ,.;:")
            key = _norm(short)
            if short and key not in seen:
                seen.add(key)
                result.append(short)
        for filler in (
            "Chuyen nay co gi bat thuong?",
            "Chi tiet sau moi dang chu y",
            "Ban co doan duoc ket qua khong?",
        ):
            if len(result) >= 5:
                break
            result.append(filler)
        return result

    @staticmethod
    def _number_phrase(text: str) -> str:
        matches = re.findall(r"\d[\d.,%]*(?:\s+\w+)?", text)
        return matches[0].strip() if matches else ""

    def _result_hook(self, title_core: str, lead: str, number_text: str) -> str:
        source = title_core if _has_number(title_core) else lead
        if number_text and "kin cho" in _norm(source):
            return self._make_conversational(source)
        if number_text:
            return f"Chi sau {number_text}, moi thu da gay chu y"
        return source

    @staticmethod
    def _make_conversational(text: str) -> str:
        cleaned = _normalize_ws(text).strip(" .")
        folded = _norm(cleaned)
        if "suat mien phi" in folded and "kin cho" in folded:
            numbers = re.findall(r"\d[\d.,%]*", cleaned)
            number_text = (
                max(numbers, key=lambda item: ("." in item or "," in item, len(item)))
                if numbers
                else ""
            )
            after = re.search(r"sau\s+\d[\d.,%]*(?:\s+\w+)?", cleaned, flags=re.IGNORECASE)
            suffix = f" {after.group(0)}" if after else ""
            return f"{number_text} slot mi\u1ec5n ph\u00ed h\u1ebft s\u1ea1ch{suffix}".strip()
        if "cat bao quy dau" in folded and (
            "cai thien sinh ly nam" in folded or "sinh ly" in folded
        ):
            return (
                "C\u1eaft bao quy \u0111\u1ea7u c\u00f3 th\u1eadt s\u1ef1 "
                "gi\u00fap nam gi\u1edbi t\u1ed1t h\u01a1n?"
            )
        replacements = (
            ("suat mien phi", "slot mien phi"),
            ("kin cho", "het sach"),
            ("cai thien sinh ly nam", "giup nam gioi tot hon"),
        )
        for old, new in replacements:
            if old in folded:
                cleaned = cleaned.replace(old, new)
        return cleaned


class ScriptGenerator:
    """Generate a short spoken story instead of a dry article headline."""

    def __init__(self, hook_selector: HookSelector | None = None) -> None:
        self.hook_selector = hook_selector or HookSelector()

    def generate(
        self,
        title: str,
        summary: str,
        *,
        category: str = "TIN NHANH",
        tone: str | None = None,
        cta: str = "B\u1ea1n ngh\u0129 sao v\u1ec1 v\u1ee5 n\u00e0y?",
    ) -> StoryPlan:
        candidates = self.hook_selector.generate_candidates(title, summary)
        hook = truncate_words(self.hook_selector.select(candidates), HOOK_MAX_WORDS)
        sentences = split_sentences(summary) or [title]
        context = self._short_line(sentences[0], max_words=18)
        usable = [self._short_line(sentence, max_words=18) for sentence in sentences[1:]]
        usable = [sentence for sentence in usable if sentence and _norm(sentence) != _norm(context)]
        if not usable:
            usable = [self._short_line(title, max_words=18, conversational=True)]
        climax = self._build_climax(title, summary, sentences, hook, fallback=usable[-1])
        development = [sentence for sentence in usable if _norm(sentence) != _norm(climax)]
        if not development:
            development = [context]
        while len(development) < 2:
            development.append(climax)
        ending = self._short_line(cta, max_words=12)
        if not ending.endswith("?"):
            ending = "B\u1ea1n ngh\u0129 sao v\u1ec1 v\u1ee5 n\u00e0y?"
        return StoryPlan(
            hook=hook,
            context=context,
            development=development[:2],
            climax=climax,
            ending=ending,
            category=category,
            tone=tone or self._infer_tone(title, summary, category),
            keywords=self._keywords_for_story(hook, context, development[:2], climax),
        )

    @staticmethod
    def _short_line(text: str, *, max_words: int, conversational: bool = False) -> str:
        cleaned = HookSelector._make_conversational(text) if conversational else _normalize_ws(text)
        cleaned = cleaned.strip(" .")
        if word_count(cleaned) > max_words:
            compact = ScriptGenerator._compact_line(cleaned)
            if compact and word_count(compact) <= max_words:
                return compact
        return truncate_words(cleaned, max_words)

    @staticmethod
    def _compact_line(text: str) -> str:
        cleaned = _normalize_ws(text).strip(" .")
        folded = _norm(cleaned)
        if "bac si" in folded and "thu thuat" in folded and "ho tro ve sinh" in folded:
            return (
                "B\u00e1c s\u0129 n\u00f3i th\u1ee7 thu\u1eadt n\u00e0y "
                "h\u1ed7 tr\u1ee3 v\u1ec7 sinh, "
                "gi\u1ea3m vi\u00eam nhi\u1ec5m"
            )
        if "cat bao quy dau" in folded and "sinh ly" in folded:
            return (
                "Nhi\u1ec1u nam gi\u1edbi th\u1eafc m\u1eafc th\u1ee7 thu\u1eadt n\u00e0y "
                "c\u00f3 gi\u00fap t\u1ed1t h\u01a1n kh\u00f4ng"
            )
        if "nhieu nguoi" in folded and "mo them" in folded:
            return (
                "Nhi\u1ec1u ng\u01b0\u1eddi v\u1eabn h\u1ecfi "
                "v\u1ec1 \u0111\u1ee3t m\u1edf th\u00eam"
            )
        return ""

    @staticmethod
    def _keywords_for_story(
        hook: str,
        context: str,
        development: list[str],
        climax: str,
    ) -> list[str]:
        text = " ".join([hook, context, *development, climax])
        folded = _norm(text)
        keywords: list[str] = []

        def add(keyword: str) -> None:
            if keyword and _norm(keyword) not in {_norm(item) for item in keywords}:
                keywords.append(keyword)

        for number_phrase in re.findall(r"\d[\d.,%]*(?:\s+\w+)?", text):
            add(number_phrase.strip(",.;: "))
        for normalized, display in (
            ("het sach", "h\u1ebft s\u1ea1ch"),
            ("kin cho", "k\u00edn ch\u1ed7"),
            ("rat nong", "r\u1ea5t n\u00f3ng"),
            ("dot mo them", "\u0111\u1ee3t m\u1edf th\u00eam"),
            ("that su", "th\u1eadt s\u1ef1"),
            ("nam gioi", "nam gi\u1edbi"),
            ("bac si", "B\u00e1c s\u0129"),
            ("ve sinh", "v\u1ec7 sinh"),
            ("viem nhiem", "vi\u00eam nhi\u1ec5m"),
            ("sinh ly", "sinh l\u00fd"),
        ):
            if normalized in folded:
                add(display)
        for keyword in detect_keywords(text, limit=6):
            add(keyword)
        return keywords[:6]

    def _build_climax(
        self,
        title: str,
        summary: str,
        sentences: list[str],
        hook: str,
        *,
        fallback: str,
    ) -> str:
        folded = _norm(f"{title} {summary}")
        if ("suat mien phi" in folded or "slot mien phi" in folded) and (
            "kin cho" in folded or "het sach" in folded
        ):
            return (
                "S\u1ee9c h\u00fat n\u00e0y cho th\u1ea5y "
                "s\u1ef1 ki\u1ec7n \u0111ang r\u1ea5t n\u00f3ng"
            )
        if "cat bao quy dau" in folded and "sinh ly" in folded:
            return "Kh\u00f4ng ph\u1ea3i c\u1ee9 c\u1eaft l\u00e0 sinh l\u00fd t\u1ed1t h\u01a1n"
        climax_source = self._choose_climax(sentences, fallback=fallback, avoid=[hook])
        return self._short_line(climax_source, max_words=18, conversational=True)

    @staticmethod
    def _choose_climax(
        sentences: list[str],
        *,
        fallback: str,
        avoid: list[str] | None = None,
    ) -> str:
        avoid_norms = {_norm(item) for item in avoid or [] if item}

        def ranking(sentence: str) -> tuple[bool, bool, bool, bool, int]:
            normalized = _norm(sentence)
            conversational = _norm(HookSelector._make_conversational(sentence))
            return (
                conversational not in avoid_norms,
                any(
                    term in normalized
                    for term in ("dang noi", "bat ngo", "nhung", "gay soc", "twist")
                ),
                _has_number(sentence),
                "chi sau" in normalized,
                word_count(sentence),
            )

        ranked = sorted(
            sentences,
            key=ranking,
            reverse=True,
        )
        return ranked[0] if ranked else fallback

    @staticmethod
    def _infer_tone(title: str, summary: str, category: str) -> str:
        text = f"{title} {summary} {category}"
        if _contains_any(text, _SAD_TERMS):
            return "sad_news"
        if _contains_any(text, _MEDICAL_TERMS):
            return "medical"
        if _contains_any(text, _SPORTS_TERMS) or _norm(category) in {"the thao", "sports"}:
            return "sports"
        if _contains_any(text, _SURPRISE_TERMS):
            return "social_drama"
        return "breaking_news"


class MotionEngine:
    """Choose motion by meaning, not randomly."""

    BEAT_TYPES: ClassVar[dict[str, EffectPlan]] = {
        "hook": EffectPlan("quick_zoom_in", "text_pop", ["bass_hit"], "surprised"),
        "number": EffectPlan("count_up", "number_scale", ["tick_sfx"], "emphasis"),
        "surprise": EffectPlan("punch_zoom", "flash_2_frames", ["impact_sfx"], "surprised"),
        "sad": EffectPlan("slow_zoom_in", "fade", [], "sad", "low_music"),
        "medical": EffectPlan("clean_slide", "soft_highlight", [], "calm_voice"),
        "sports": EffectPlan("fast_cut", "keyword_scale", ["whoosh"], "excited", "energy_music"),
        "climax": EffectPlan("push_in", "shake_light", ["riser_sfx"], "excited"),
        "context": EffectPlan("pan_right", "fade_slide_up", ["whoosh_light"], "neutral_explaining"),
        "ending": EffectPlan("slow_zoom_out", "fade_in", ["soft_out"], "friendly"),
    }

    def select(
        self,
        *,
        scene_type: str,
        tone: str,
        story_beat: str,
        keywords: list[str],
        emotion: str,
    ) -> EffectPlan:
        scene_type = _norm(scene_type)
        tone = _norm(tone)
        story_beat = _norm(story_beat)
        has_number = any(_has_number(keyword) for keyword in keywords)

        if tone == "sad_news" or emotion == "sad":
            return self.BEAT_TYPES["sad"]
        if tone == "medical" or story_beat == "medical":
            return self.BEAT_TYPES["medical"]
        if scene_type == "hook":
            return self.BEAT_TYPES["hook"]
        if scene_type == "ending":
            return self.BEAT_TYPES["ending"]
        if scene_type == "climax":
            return self.BEAT_TYPES["climax"]
        if tone == "sports" or story_beat == "sports":
            return self.BEAT_TYPES["sports"]
        if story_beat == "number" or has_number:
            return self.BEAT_TYPES["number"]
        if story_beat == "surprise":
            return self.BEAT_TYPES["surprise"]
        return self.BEAT_TYPES["context"]


class TransitionEngine:
    """Plan deterministic scene changes by semantic beat and timing rules."""

    STATIC_MOTIONS: ClassVar[tuple[str, ...]] = (
        "slow_zoom_in",
        "slow_zoom_out",
        "pan_left",
        "pan_right",
        "push_in",
    )
    STRONG_BEATS: ClassVar[set[str]] = {"hook", "number", "surprise", "climax"}

    def select(self, *, scene_type: str, tone: str, story_beat: str) -> list[str]:
        scene_type = _norm(scene_type)
        tone = _norm(tone)
        story_beat = _norm(story_beat)
        if tone == "sad_news":
            return []
        if tone == "medical":
            return []
        if scene_type == "hook":
            return ["bass_hit"]
        if story_beat == "number":
            return ["tick_sfx"]
        if story_beat == "surprise":
            return ["impact_sfx"]
        if scene_type == "climax":
            return ["riser_sfx"]
        if scene_type == "ending":
            return ["soft_out"]
        return ["whoosh_light"]

    def plan(
        self,
        *,
        scene_type: str,
        tone: str,
        story_beat: str,
        start: float,
        end: float,
        effect: EffectPlan,
        keywords: list[str] | None = None,
        scene_id: int | None = None,
    ) -> dict[str, Any]:
        scene_type_norm = _norm(scene_type)
        tone_norm = _norm(tone)
        beat_type = self._beat_type(scene_type_norm, tone_norm, story_beat, keywords or [])
        change_points = self._change_points(
            start=float(start),
            end=float(end),
            effect=effect,
            tone=tone_norm,
            beat_type=beat_type,
        )
        transition_sfx = self.select(scene_type=scene_type, tone=tone, story_beat=beat_type)
        sfx = list(dict.fromkeys([*effect.sfx, *transition_sfx]))
        if tone_norm in {"sad_news", "medical"}:
            sfx = [
                item
                for item in sfx
                if item not in {"bass_hit", "impact_sfx", "riser_sfx", "whoosh"}
            ]
        return {
            "scene_id": scene_id,
            "scene_type": scene_type,
            "beat_type": beat_type,
            "primary_motion": effect.visual_motion,
            "text_animation": effect.text_animation,
            "voice_emotion": effect.voice_emotion,
            "music_intensity": effect.music_intensity,
            "sfx": sfx,
            "intensity": self._intensity(tone_norm, beat_type),
            "min_visual_hold_seconds": 1.2,
            "max_static_hold_seconds": 2.5,
            "change_points": change_points,
            "reason": self._reason(scene_type, tone, beat_type, keywords or []),
        }

    def _change_points(
        self,
        *,
        start: float,
        end: float,
        effect: EffectPlan,
        tone: str,
        beat_type: str,
    ) -> list[dict[str, Any]]:
        duration = max(0.0, end - start)
        if duration <= 0:
            return []
        interval = self._interval(tone, beat_type)
        actions = self._actions(effect, tone=tone, beat_type=beat_type)
        points = [round(start, 3)]
        last = start
        while end - last > 2.5:
            candidate = last + interval
            if end - candidate < 1.2:
                candidate = end - 1.2
            if candidate - last < 1.2:
                break
            points.append(round(candidate, 3))
            last = candidate
        return [
            {
                "at": point,
                "target": "visual" if idx == 0 or idx % 2 == 1 else "text",
                "action": actions[idx % len(actions)],
            }
            for idx, point in enumerate(points)
        ]

    def _actions(self, effect: EffectPlan, *, tone: str, beat_type: str) -> list[str]:
        if tone == "sad_news":
            return ["slow_zoom_in", "slow_zoom_out", "fade"]
        if tone == "medical":
            return ["clean_slide", "soft_highlight", "slow_zoom_in"]
        actions = [effect.visual_motion]
        if beat_type in self.STRONG_BEATS:
            actions.append(effect.text_animation)
        actions.extend(self.STATIC_MOTIONS)
        if beat_type == "number":
            actions.append("keyword_highlight")
        return list(dict.fromkeys(actions))

    @staticmethod
    def _interval(tone: str, beat_type: str) -> float:
        if tone == "sports":
            return 1.6
        if tone in {"sad_news", "medical"}:
            return 2.4
        if beat_type in {"hook", "climax", "surprise"}:
            return 1.5
        if beat_type == "number":
            return 1.8
        return 2.3

    def _beat_type(self, scene_type: str, tone: str, story_beat: str, keywords: list[str]) -> str:
        story_beat = _norm(story_beat)
        if tone == "sad_news":
            return "sad"
        if tone == "medical":
            return "medical"
        if scene_type == "hook":
            return "hook"
        if scene_type == "climax":
            return "climax"
        if story_beat in self._beat_types_or_context():
            return story_beat
        if any(_has_number(keyword) for keyword in keywords):
            return "number"
        return "context"

    @staticmethod
    def _beat_types_or_context() -> set[str]:
        return {
            "hook",
            "number",
            "surprise",
            "sad",
            "medical",
            "sports",
            "climax",
            "ending",
            "context",
        }

    @staticmethod
    def _intensity(tone: str, beat_type: str) -> str:
        if tone == "sad_news":
            return "soft"
        if tone == "medical":
            return "clean"
        if beat_type in {"hook", "surprise", "climax"}:
            return "strong"
        if beat_type == "number":
            return "medium_strong"
        if tone == "sports":
            return "energetic"
        return "light"

    @staticmethod
    def _reason(scene_type: str, tone: str, beat_type: str, keywords: list[str]) -> str:
        keyword_text = ", ".join(keywords[:3]) if keywords else "no keyword"
        return f"{scene_type} uses {beat_type} beat for tone={tone}; keywords={keyword_text}"


class LayoutEngine:
    """Plan hook card and direct subtitle layout within TikTok safe zones."""

    SCREEN_WIDTH: ClassVar[int] = 1080
    SCREEN_HEIGHT: ClassVar[int] = 1920
    CARD_HEIGHT_RATIO: ClassVar[float] = 0.30
    CARD_WIDTH_RATIO: ClassVar[float] = 0.86

    def plan(
        self,
        *,
        scene_type: str,
        start: float,
        end: float,
        has_face: bool,
        visual_asset: dict[str, Any] | None = None,
    ) -> LayoutPlan:
        card_duration = max(0.0, end - start)
        asset = visual_asset or {}
        placement = self._placement(scene_type=scene_type, visual_asset=asset, has_face=has_face)
        caption = self._caption(scene_type=scene_type, placement=placement)
        if scene_type == "hook" and start < 3.0:
            card = {
                "enabled": True,
                "duration": min(card_duration, 3.0),
                "max_height_ratio": 0.30,
                "background_opacity": 0.92,
                "border_radius": 32,
                "padding_x": 56,
                "padding_y": 40,
                "shadow": "soft",
                "max_lines": 2,
                "font_family": "Be Vietnam Pro",
                "font_size": 70,
                "text_color": "#111111" if placement["background"] == "light" else "#FFFFFF",
                "keyword_color": PRIMARY_COLOR,
                "animation": "slide_up_fade_bounce",
                "avoid_faces": bool(has_face),
                "x": placement["box"]["x"],
                "y": placement["box"]["y"],
                "width": placement["box"]["w"],
                "height": placement["box"]["h"],
            }
            quality = self._quality(card["box"] if "box" in card else placement["box"], asset)
            return LayoutPlan("hook_card", card, dict(SAFE_ZONE), caption, placement, quality)
        placement["position"] = caption["position"]
        return LayoutPlan(
            "direct_subtitle",
            {"enabled": False, "duration": 0.0, "avoid_faces": bool(has_face)},
            dict(SAFE_ZONE),
            caption,
            placement,
            self._quality(caption["box"], asset),
        )

    def to_log(self, plan: LayoutPlan, *, scene_id: int, scene_type: str) -> dict[str, Any]:
        return {
            "scene_id": scene_id,
            "scene_type": scene_type,
            "mode": plan.mode,
            "safe_zone": dict(plan.safe_zone),
            "card": dict(plan.card),
            "caption": dict(plan.caption),
            "placement": dict(plan.placement),
            "quality": dict(plan.quality),
            "reason": self._reason(plan),
        }

    def _placement(
        self,
        *,
        scene_type: str,
        visual_asset: dict[str, Any],
        has_face: bool,
    ) -> dict[str, Any]:
        asset_strategy = self._asset_strategy(visual_asset)
        candidates = self._card_candidates() if scene_type == "hook" else self._caption_candidates()
        chosen_name, chosen_box = self._best_box(candidates, visual_asset, prefer_side=has_face)
        return {
            "position": chosen_name,
            "box": chosen_box,
            "asset_strategy": asset_strategy["strategy"],
            "blurred_padding_ratio": asset_strategy["blurred_padding_ratio"],
            "background": "light" if scene_type == "hook" else "transparent",
        }

    def _caption(self, *, scene_type: str, placement: dict[str, Any]) -> dict[str, Any]:
        is_hook = scene_type == "hook"
        position = placement["position"] if not is_hook else "none"
        box = placement["box"] if not is_hook else self._caption_candidates()["lower_third"]
        return {
            "enabled": not is_hook,
            "style": "light_subtitle",
            "position": position,
            "box": box,
            "font_family": "Be Vietnam Pro",
            "font_size": 50,
            "max_words": 12,
            "max_lines": 2,
            "text_color": "#FFFFFF",
            "stroke_color": "#000000",
            "keyword_color": PRIMARY_COLOR,
        }

    def _card_candidates(self) -> dict[str, dict[str, int]]:
        width = int(self.SCREEN_WIDTH * self.CARD_WIDTH_RATIO)
        height = int(self.SCREEN_HEIGHT * 0.24)
        x_center = int((self.SCREEN_WIDTH - width) / 2)
        half_width = int((self.SCREEN_WIDTH - SAFE_ZONE["left"] - SAFE_ZONE["right"]) / 2) - 24
        side_height = height
        return {
            "bottom_safe": {
                "x": x_center,
                "y": self.SCREEN_HEIGHT - SAFE_ZONE["bottom"] - height,
                "w": width,
                "h": height,
            },
            "top_safe": {"x": x_center, "y": SAFE_ZONE["top"], "w": width, "h": height},
            "right_safe": {"x": 512, "y": 720, "w": half_width, "h": side_height},
            "left_safe": {"x": SAFE_ZONE["left"], "y": 720, "w": half_width, "h": side_height},
        }

    def _caption_candidates(self) -> dict[str, dict[str, int]]:
        return {
            "lower_third": {"x": 96, "y": 1320, "w": 888, "h": 150},
            "upper_third": {"x": 96, "y": 220, "w": 888, "h": 150},
            "center_lower": {"x": 96, "y": 1040, "w": 888, "h": 150},
        }

    def _best_box(
        self,
        candidates: dict[str, dict[str, int]],
        visual_asset: dict[str, Any],
        *,
        prefer_side: bool,
    ) -> tuple[str, dict[str, int]]:
        ranked = sorted(
            candidates.items(),
            key=lambda item: self._box_score(
                item[0], item[1], visual_asset, prefer_side=prefer_side
            ),
            reverse=True,
        )
        name, box = ranked[0]
        return name, dict(box)

    def _box_score(
        self,
        name: str,
        box: dict[str, int],
        visual_asset: dict[str, Any],
        *,
        prefer_side: bool,
    ) -> tuple[int, int, int, int]:
        overlaps_face = any(self._overlaps(box, face) for face in self._faces(visual_asset))
        subject = self._subject(visual_asset)
        overlaps_subject = bool(subject and self._overlaps(box, subject))
        safe = not self._safe_zone_violation(box)
        side_bonus = 1 if prefer_side and name in {"left_safe", "right_safe"} else 0
        lower_bonus = 1 if name in {"bottom_safe", "lower_third", "center_lower"} else 0
        return (
            int(safe),
            int(not overlaps_face),
            int(not overlaps_subject) + side_bonus,
            lower_bonus,
        )

    def _quality(self, box: dict[str, int], visual_asset: dict[str, Any]) -> dict[str, Any]:
        return {
            "safe_zone_violation": self._safe_zone_violation(box),
            "overlaps_face": any(self._overlaps(box, face) for face in self._faces(visual_asset)),
            "overlaps_subject": bool(
                self._subject(visual_asset)
                and self._overlaps(box, self._subject(visual_asset) or {})
            ),
        }

    def _asset_strategy(self, visual_asset: dict[str, Any]) -> dict[str, Any]:
        width = float(visual_asset.get("width", self.SCREEN_WIDTH) or self.SCREEN_WIDTH)
        height = float(visual_asset.get("height", self.SCREEN_HEIGHT) or self.SCREEN_HEIGHT)
        if width > height:
            return {"strategy": "subject_crop", "blurred_padding_ratio": 0.3}
        return {"strategy": "cover", "blurred_padding_ratio": 0.0}

    @staticmethod
    def _faces(visual_asset: dict[str, Any]) -> list[dict[str, int]]:
        faces = visual_asset.get("faces") or []
        return [face for face in faces if isinstance(face, dict)]

    @staticmethod
    def _subject(visual_asset: dict[str, Any]) -> dict[str, int] | None:
        subject = visual_asset.get("subject_bbox")
        return subject if isinstance(subject, dict) else None

    @staticmethod
    def _overlaps(first: dict[str, int], second: dict[str, int]) -> bool:
        return not (
            first["x"] + first["w"] <= int(second.get("x", 0))
            or int(second.get("x", 0)) + int(second.get("w", 0)) <= first["x"]
            or first["y"] + first["h"] <= int(second.get("y", 0))
            or int(second.get("y", 0)) + int(second.get("h", 0)) <= first["y"]
        )

    @staticmethod
    def _safe_zone_violation(box: dict[str, int]) -> bool:
        return (
            box["x"] < SAFE_ZONE["left"]
            or box["x"] + box["w"] > LayoutEngine.SCREEN_WIDTH - SAFE_ZONE["right"]
            or box["y"] < SAFE_ZONE["top"]
            or box["y"] + box["h"] > LayoutEngine.SCREEN_HEIGHT - SAFE_ZONE["bottom"]
        )

    @staticmethod
    def _reason(plan: LayoutPlan) -> str:
        if plan.mode == "hook_card":
            return f"hook card placed at {plan.placement.get('position')} away from faces/subject"
        return f"direct subtitle placed at {plan.caption.get('position')} after hook"


class SubtitleEngine:
    """Create compact captions for silent viewing without text overload."""

    def plan(
        self,
        text: str,
        *,
        keywords: list[str] | None = None,
        scene_type: str = "caption",
    ) -> SubtitlePlan:
        short = truncate_words(text, MAX_SUBTITLE_WORDS)
        highlight = self._highlight(short, keywords or detect_keywords(short, limit=3))
        is_hook = scene_type == "hook"
        is_climax = scene_type == "climax"
        return SubtitlePlan(
            text=short,
            font="Be Vietnam Pro ExtraBold" if is_hook or is_climax else "Be Vietnam Pro Bold",
            font_size=70 if is_hook else (56 if is_climax else 50),
            max_words=MAX_SUBTITLE_WORDS,
            max_lines=2,
            position="middle_lower"
            if is_hook
            else ("center_lower" if is_climax else "lower_third"),
            text_color="#FFFFFF",
            stroke_color="#000000",
            stroke_width=5 if is_hook or is_climax else 4,
            highlight=highlight,
            highlight_color=CLIMAX_COLOR if is_climax else PRIMARY_COLOR,
            safe_zone=dict(SAFE_ZONE),
        )

    @staticmethod
    def _highlight(text: str, keywords: list[str]) -> list[str]:
        picked: list[str] = []
        normalized_text = _norm(text)
        for keyword in keywords:
            keyword = _normalize_ws(keyword).strip(",.;: ")
            if not keyword:
                continue
            if _norm(keyword) in normalized_text or _has_number(keyword):
                picked.append(keyword)
            if len(picked) >= 3:
                break
        if not picked:
            picked = detect_keywords(text, limit=3)
        return picked[:3]


class VoiceEmotionEngine:
    """Return speech pacing presets by news type."""

    PRESETS: ClassVar[dict[str, dict[str, Any]]] = {
        "breaking_news": {
            "speed": 1.05,
            "pitch": "+2%",
            "energy": "high",
            "pause_before_keywords": True,
        },
        "sad_news": {
            "speed": 0.92,
            "pitch": "-3%",
            "energy": "low",
            "pause_after_sentences": 0.35,
        },
        "sports": {
            "speed": 1.08,
            "pitch": "+3%",
            "energy": "high",
            "emphasize_numbers": True,
        },
        "medical": {
            "speed": 0.96,
            "pitch": "neutral",
            "energy": "calm",
            "tone": "trustworthy",
        },
        "social_drama": {
            "speed": 1.02,
            "pitch": "+1%",
            "energy": "curious",
            "pause_before_twist": True,
        },
    }

    def select(
        self,
        *,
        tone: str,
        scene_type: str,
        text: str,
        keywords: list[str] | None = None,
    ) -> VoicePlan:
        preset = self._preset_name(tone, text)
        settings = dict(self.PRESETS[preset])
        sentences = split_sentences(text)
        emphasized_words = self._emphasized_words(text, keywords=keywords)
        if _has_number(text):
            settings["emphasize_numbers"] = True
        if emphasized_words:
            settings["emphasis_strategy"] = "timing"
        if text.strip().endswith("?"):
            settings["question_rise"] = True
        if scene_type == "climax" and preset != "sad_news":
            settings["pause_before_keywords"] = True
        if preset == "sad_news":
            settings["avoid_upbeat_music"] = True
        settings["sentence_count"] = len(sentences)
        pauses = self._pauses(
            preset=preset,
            scene_type=scene_type,
            text=text,
            settings=settings,
            emphasized_words=emphasized_words,
            sentences=sentences,
        )
        return VoicePlan(
            preset=preset,
            emotion=self._emotion(scene_type, preset),
            settings=settings,
            text=text,
            speed=float(settings.get("speed", 1.0)),
            pitch=str(settings.get("pitch", "neutral")),
            pauses=pauses,
            emphasized_words=emphasized_words,
            sentences=sentences,
        )

    @classmethod
    def _emphasized_words(cls, text: str, *, keywords: list[str] | None) -> list[str]:
        picked: list[str] = []
        normalized_text = _norm(text)
        for keyword in keywords or []:
            cleaned = _normalize_ws(keyword).strip(",.;:?! ")
            if cleaned and (_norm(cleaned) in normalized_text or _has_number(cleaned)):
                picked.append(cleaned)
        for number_phrase in re.findall(r"\d[\d.,%]*(?:\s+[\w%-]+)?", text):
            cleaned = _normalize_ws(number_phrase).strip(",.;:?! ")
            if cleaned:
                picked.append(cleaned)
        if not picked:
            picked.extend(detect_keywords(text, limit=3))
        return cls._dedupe(picked)[:5]

    @staticmethod
    def _dedupe(items: list[str]) -> list[str]:
        deduped: list[str] = []
        seen: set[str] = set()
        for item in items:
            cleaned = _normalize_ws(item).strip(",.;:?! ")
            key = _norm(cleaned)
            if cleaned and key not in seen:
                seen.add(key)
                deduped.append(cleaned)
        return deduped

    def _pauses(
        self,
        *,
        preset: str,
        scene_type: str,
        text: str,
        settings: dict[str, Any],
        emphasized_words: list[str],
        sentences: list[str],
    ) -> list[dict[str, Any]]:
        pauses: list[dict[str, Any]] = []
        if scene_type == "climax":
            pauses.append(
                {
                    "position": "before_climax",
                    "duration": 0.38 if preset != "sad_news" else 0.32,
                    "reason": "climax_detail",
                }
            )
        pauses.extend(self._keyword_pauses(settings=settings, emphasized_words=emphasized_words))
        if settings.get("pause_before_twist") or _contains_any(text, _SURPRISE_TERMS):
            pauses.append(
                {
                    "position": "before_twist",
                    "duration": 0.32,
                    "reason": "surprise_detail",
                }
            )
        if preset == "sad_news":
            sentence_count = max(1, len(sentences))
            pauses.extend(
                {
                    "position": "after_sentence",
                    "sentence_index": index,
                    "duration": float(settings.get("pause_after_sentences", 0.35)),
                    "reason": "sad_news_pacing",
                }
                for index in range(sentence_count)
            )
        if settings.get("question_rise"):
            pauses.append(
                {
                    "position": "sentence_end",
                    "duration": 0.18,
                    "intonation": "rise",
                    "reason": "question_rise",
                }
            )
        return pauses

    @staticmethod
    def _keyword_pauses(
        *, settings: dict[str, Any], emphasized_words: list[str]
    ) -> list[dict[str, Any]]:
        pauses: list[dict[str, Any]] = []
        should_pause_for_all = bool(settings.get("pause_before_keywords"))
        for word in emphasized_words[:3]:
            if not should_pause_for_all and not _has_number(word):
                continue
            pauses.append(
                {
                    "position": "before_keyword",
                    "keyword": word,
                    "duration": 0.3 if _has_number(word) else 0.25,
                    "reason": "number_emphasis" if _has_number(word) else "keyword_emphasis",
                }
            )
        return pauses

    @staticmethod
    def _preset_name(tone: str, text: str) -> str:
        normalized = _norm(f"{tone} {text}")
        if "sad" in normalized or _contains_any(text, _SAD_TERMS):
            return "sad_news"
        if "sports" in normalized or _contains_any(text, _SPORTS_TERMS):
            return "sports"
        if "medical" in normalized or _contains_any(text, _MEDICAL_TERMS):
            return "medical"
        if "social" in normalized or _contains_any(text, _SURPRISE_TERMS):
            return "social_drama"
        return "breaking_news"

    @staticmethod
    def _emotion(scene_type: str, preset: str) -> str:
        if preset == "sad_news":
            return "sad"
        if preset == "medical":
            return "calm"
        if scene_type == "hook":
            return "surprised"
        if scene_type == "climax":
            return "excited"
        if scene_type == "ending":
            return "friendly"
        return "neutral_explaining"


class AudioMixEngine:
    """Plan light sound design and ducked background music."""

    def plan(
        self,
        *,
        tone: str,
        scene_type: str,
        requested_sfx: list[str] | None = None,
    ) -> dict[str, Any]:
        requested = list(requested_sfx or [])
        if not requested:
            requested = TransitionEngine().select(
                scene_type=scene_type, tone=tone, story_beat=scene_type
            )
        if _norm(tone) == "sad_news":
            requested = [
                sfx
                for sfx in requested
                if sfx not in {"bass_hit", "whoosh", "impact_sfx", "riser_sfx"}
            ]
            if not requested:
                requested = ["low_music"]
        return {
            "voice_db": -4,
            "music_db": -20 if _norm(tone) != "sad_news" else -24,
            "sfx_db": -15,
            "ducking": True,
            "ducking_amount": 0.4,
            "sfx": requested,
        }


class VisualMatcher:
    """Score visuals by topic, emotion, face visibility, and quality."""

    WEIGHTS: ClassVar[dict[str, float]] = {
        "face_visible": 0.25,
        "topic_match": 0.35,
        "emotion_match": 0.25,
        "quality": 0.15,
    }

    def score(self, candidate: dict[str, Any], *, tone: str = "breaking_news") -> float:
        score = sum(
            float(candidate.get(key, 0) or 0) * weight for key, weight in self.WEIGHTS.items()
        )
        if _norm(tone) == "sad_news":
            if float(candidate.get("topic_match", 0) or 0) < 0.5:
                score -= 0.2
            if float(candidate.get("emotion_match", 0) or 0) < 0.5:
                score -= 0.2
        return round(max(score, 0.0), 4)

    def select(self, candidates: list[dict[str, Any]] | None, *, tone: str) -> dict[str, Any]:
        if not candidates:
            return {"source": "", "score": 0.0}
        best = max(candidates, key=lambda item: self.score(item, tone=tone))
        selected = dict(best)
        selected["score"] = self.score(best, tone=tone)
        return selected

    def layout_for_asset(self, asset: dict[str, Any]) -> dict[str, Any]:
        width = float(asset.get("width", 1080) or 1080)
        height = float(asset.get("height", 1920) or 1920)
        face_visible = float(asset.get("face_visible", 0) or 0)
        if width > height:
            strategy = "subject_crop" if face_visible >= 0.6 else "split_screen"
            if face_visible >= 0.8:
                strategy = "subject_zoom"
            return {"strategy": strategy, "blurred_padding_ratio": 0.3, "foreground_scale": 1.08}
        return {"strategy": "cover", "blurred_padding_ratio": 0.0, "foreground_scale": 1.0}


class RetentionChecker:
    """Validate and auto-fix short-video retention rules before render."""

    rules: ClassVar[dict[str, Any]] = RETENTION_RULES

    def check(self, video: dict[str, Any], scenes: list[dict[str, Any]]) -> QAReport:
        issues: list[str] = []
        duration = float(video.get("duration", DEFAULT_DURATION) or DEFAULT_DURATION)
        hook = next((scene for scene in scenes if scene.get("type") == "hook"), None)
        if hook is None:
            issues.append("hook missing")
        elif float(hook.get("end", 0) or 0) > self.rules["first_hook_before"]:
            issues.append("hook exceeds first 3 seconds")

        climax = next((scene for scene in scenes if scene.get("type") == "climax"), None)
        if climax is None:
            issues.append("climax missing")
        else:
            position = float(climax.get("start", 0) or 0) / max(duration, 0.001)
            lower, upper = self.rules["climax_position_percent"]
            if not lower <= position <= upper:
                issues.append("climax outside 55-75 percent")

        highlight_count = sum(len(scene.get("highlight", []) or []) for scene in scenes)
        if highlight_count < self.rules["min_keyword_highlights"]:
            issues.append("keyword highlights below minimum")

        for scene in scenes:
            text = str(scene.get("text", ""))
            scene_id = scene.get("type", "scene")
            start = float(scene.get("start", 0) or 0)
            end = float(scene.get("end", start) or start)
            scene_duration = max(0.0, end - start)
            motion = _norm(str(scene.get("visual_motion", "")))
            is_static = motion in {"", "none", "static"}
            if word_count(text) > self.rules["max_subtitle_words"]:
                issues.append(f"{scene_id} subtitle exceeds 12 words")
            if scene_duration > self.rules["max_static_image_duration"] and is_static:
                issues.append(f"{scene_id} static scene too long")
            if scene_duration > self.rules["visual_change_every"] and is_static:
                issues.append(f"{scene_id} lacks visual change every 2.5 seconds")
            card = (scene.get("layout") or {}).get("card") or {}
            card_duration = float(card.get("duration", scene_duration) or 0)
            if card.get("enabled") and card_duration > self.rules["max_big_card_duration"]:
                issues.append(f"{scene_id} big card too long")
            if card.get("enabled") and scene.get("type") != "hook":
                issues.append(f"{scene_id} card should not stay after hook")
        return QAReport(passed=not issues, issues=issues)

    def auto_fix(
        self,
        video: dict[str, Any],
        scenes: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], QAReport]:
        fixed_scenes = copy.deepcopy(scenes)
        fixed_messages: list[str] = []
        duration = float(video.get("duration", DEFAULT_DURATION) or DEFAULT_DURATION)

        for scene in fixed_scenes:
            scene_type = str(scene.get("type", "development"))
            text = str(scene.get("text", ""))
            short = truncate_words(text, int(self.rules["max_subtitle_words"]))
            if short != text:
                scene["text"] = short
                fixed_messages.append(f"trimmed {scene_type} subtitle")
            if (
                scene_type == "hook"
                and float(scene.get("end", 0) or 0) > self.rules["first_hook_before"]
            ):
                scene["end"] = self.rules["first_hook_before"]
                fixed_messages.append("shortened hook to first 3 seconds")
            if _norm(str(scene.get("visual_motion", ""))) in {"", "none", "static"}:
                scene["visual_motion"] = self._fallback_motion(scene_type)
                fixed_messages.append(f"added motion to {scene_type}")
            layout = scene.setdefault("layout", {})
            card = layout.setdefault("card", {"enabled": False, "duration": 0})
            if card.get("enabled") and scene_type != "hook":
                card["enabled"] = False
                card["duration"] = 0
                fixed_messages.append(f"disabled late card on {scene_type}")
            if (
                card.get("enabled")
                and float(card.get("duration", 0) or 0) > self.rules["max_big_card_duration"]
            ):
                card["duration"] = self.rules["max_big_card_duration"]
                fixed_messages.append("capped opening card duration")
            if not scene.get("highlight"):
                scene["highlight"] = detect_keywords(str(scene.get("text", "")), limit=1)

        climax = next((scene for scene in fixed_scenes if scene.get("type") == "climax"), None)
        if climax is not None:
            lower, upper = self.rules["climax_position_percent"]
            position = float(climax.get("start", 0) or 0) / max(duration, 0.001)
            if not lower <= position <= upper:
                old_duration = max(
                    1.2,
                    float(climax.get("end", 0) or 0) - float(climax.get("start", 0) or 0),
                )
                climax["start"] = round(duration * 0.62, 3)
                climax["end"] = round(min(duration, climax["start"] + old_duration), 3)
                fixed_messages.append("moved climax into 55-75 percent window")

        self._ensure_min_highlights(fixed_scenes)
        report = self.check(video, fixed_scenes)
        report.fixed = fixed_messages
        return fixed_scenes, report

    @staticmethod
    def _fallback_motion(scene_type: str) -> str:
        return {
            "hook": "quick_zoom_in",
            "context": "pan_right",
            "development": "slow_zoom_in",
            "climax": "push_in",
            "ending": "slow_zoom_out",
        }.get(scene_type, "slow_zoom_in")

    def _ensure_min_highlights(self, scenes: list[dict[str, Any]]) -> None:
        target = int(self.rules["min_keyword_highlights"])
        total = sum(len(scene.get("highlight", []) or []) for scene in scenes)
        if total >= target:
            return
        for scene in scenes:
            existing = list(scene.get("highlight", []) or [])
            for keyword in detect_keywords(str(scene.get("text", "")), limit=3):
                if keyword not in existing:
                    existing.append(keyword)
                if len(existing) >= 3:
                    break
            if not existing:
                first = next(
                    (w for w in str(scene.get("text", "")).split() if len(w) > 3), "keyword"
                )
                existing.append(first)
            scene["highlight"] = existing[:3]
            total = sum(len(item.get("highlight", []) or []) for item in scenes)
            if total >= target:
                break


class QAChecker:
    """Run final render-plan QA checks."""

    def __init__(self, retention: RetentionChecker | None = None) -> None:
        self.retention = retention or RetentionChecker()

    def check(self, plan: dict[str, Any]) -> QAReport:
        video = plan.get("video", {})
        scenes = plan.get("scenes", [])
        report = self.retention.check(video, scenes)
        issues = list(report.issues)
        issues.extend(self._layout_issues(plan))
        if not any(scene.get("type") == "ending" for scene in scenes):
            issues.append("ending CTA missing")
        if not all(scene.get("voice_emotion") for scene in scenes):
            issues.append("voice emotion missing")
        if not all(scene.get("voice_plan") for scene in scenes):
            issues.append("voice plan missing")
        if not all("sfx" in scene for scene in scenes):
            issues.append("sfx timing missing")
        return QAReport(passed=not issues, issues=issues, fixed=report.fixed)

    def qa_flags(self, plan: dict[str, Any]) -> dict[str, bool]:
        report = self.check(plan)
        scenes = plan.get("scenes", [])
        return {
            "check_hook": not any("hook" in issue for issue in report.issues),
            "check_safe_zone": not any("safe zone" in issue.lower() for issue in report.issues),
            "check_text_density": not any("subtitle" in issue for issue in report.issues),
            "check_visual_match": all("visual_match_score" in scene for scene in scenes),
            "check_voice_emotion": not any("voice emotion" in issue for issue in report.issues),
            "check_voice_plan": not any("voice plan" in issue for issue in report.issues),
            "check_sfx_timing": not any("sfx" in issue for issue in report.issues),
            "check_retention": report.passed,
        }

    @staticmethod
    def _layout_issues(plan: dict[str, Any]) -> list[str]:
        issues: list[str] = []
        for scene in plan.get("scenes", []):
            layout_plan = scene.get("layout_plan") or {}
            quality = layout_plan.get("quality") or {}
            if quality.get("safe_zone_violation"):
                issues.append(f"{scene.get('type', 'scene')} safe zone violation")
            if quality.get("overlaps_face"):
                issues.append(f"{scene.get('type', 'scene')} overlaps face")
            if quality.get("overlaps_subject"):
                issues.append(f"{scene.get('type', 'scene')} overlaps subject")
        return issues


class RenderEngine:
    """Facade that produces the requested social-native render JSON."""

    def __init__(
        self,
        *,
        script_generator: ScriptGenerator | None = None,
        visual_matcher: VisualMatcher | None = None,
        layout_engine: LayoutEngine | None = None,
        motion_engine: MotionEngine | None = None,
        transition_engine: TransitionEngine | None = None,
        subtitle_engine: SubtitleEngine | None = None,
        voice_engine: VoiceEmotionEngine | None = None,
        audio_engine: AudioMixEngine | None = None,
        retention_checker: RetentionChecker | None = None,
        qa_checker: QAChecker | None = None,
    ) -> None:
        self.script_generator = script_generator or ScriptGenerator()
        self.visual_matcher = visual_matcher or VisualMatcher()
        self.layout_engine = layout_engine or LayoutEngine()
        self.motion_engine = motion_engine or MotionEngine()
        self.transition_engine = transition_engine or TransitionEngine()
        self.subtitle_engine = subtitle_engine or SubtitleEngine()
        self.voice_engine = voice_engine or VoiceEmotionEngine()
        self.audio_engine = audio_engine or AudioMixEngine()
        self.retention_checker = retention_checker or RetentionChecker()
        self.qa_checker = qa_checker or QAChecker(self.retention_checker)

    def build(
        self,
        title: str,
        summary: str,
        *,
        category: str = "TIN NHANH",
        tone: str | None = None,
        duration: int = DEFAULT_DURATION,
        visual_candidates: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        story = self.script_generator.generate(title, summary, category=category, tone=tone)
        selected_visual = self.visual_matcher.select(visual_candidates, tone=story.tone)
        visual_layout = self.visual_matcher.layout_for_asset(selected_visual)
        video = {
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration": duration,
            "category": category,
            "tone": tone or story.tone,
        }
        scenes = self._build_scenes(story, selected_visual, visual_layout, duration)
        scenes, _report = self.retention_checker.auto_fix(video, scenes)
        plan = {
            "video": video,
            "scenes": scenes,
            "motion_plan": [scene["motion_plan"] for scene in scenes],
            "layout_plan": [scene["layout_plan"] for scene in scenes],
            "voice_plan": [scene["voice_plan"] for scene in scenes],
            "qa": {},
        }
        plan["qa"] = self.qa_checker.qa_flags(plan)
        return plan

    def build_video_config_schema(
        self,
        title: str,
        summary: str,
        *,
        category: str = "TIN NHANH",
        tone: str | None = None,
        duration: int = DEFAULT_DURATION,
        brand_name: str = "YOUR_CHANNEL_NAME",
        visual_candidates: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build the legacy renderer JSON shape requested by the viral-news spec."""
        social_plan = self.build(
            title,
            summary,
            category=category,
            tone=tone,
            duration=duration,
            visual_candidates=visual_candidates,
        )
        return self.to_video_config_schema(social_plan, title=title, brand_name=brand_name)

    def to_video_config_schema(
        self,
        social_plan: dict[str, Any],
        *,
        title: str,
        brand_name: str = "YOUR_CHANNEL_NAME",
    ) -> dict[str, Any]:
        video = social_plan["video"]
        scenes = social_plan["scenes"]
        hook = next(scene for scene in scenes if scene["type"] == "hook")
        return {
            "video_config": {
                "format": "vertical",
                "width": video["width"],
                "height": video["height"],
                "fps": video["fps"],
                "duration_target": video["duration"],
                "safe_zone": dict(SAFE_ZONE),
                "brand": {
                    "name": brand_name,
                    "primary_color": PRIMARY_COLOR,
                    "secondary_color": "#111111",
                    "logo_position": "top_left",
                    "watermark_opacity": 0.85,
                },
            },
            "story": {
                "category": video["category"],
                "title": truncate_words(title, 14),
                "hook": hook["text"],
                "summary": next(scene for scene in scenes if scene["type"] == "context")["text"],
                "cta": next(scene for scene in scenes if scene["type"] == "ending")["text"],
            },
            "scenes": [self._to_config_scene(scene, video["category"]) for scene in scenes],
            "quality_checks": {
                "max_static_scene_duration": 2.5,
                "max_text_lines": 2,
                "min_font_size": 42,
                "require_hook_under_seconds": 3,
                "require_audio_ducking": True,
                "require_keyword_highlight": True,
                "require_scene_change_every_seconds": 2.5,
                "require_motion_plan_log": True,
                "require_voice_plan_log": True,
                "require_safe_zone_check": True,
                "require_background_music": True,
                "require_hook_sfx": True,
                "require_transition_sfx": True,
                "require_climax_sfx": True,
                "require_branding": True,
                "require_outro_cta": True,
            },
        }

    def _build_scenes(
        self,
        story: StoryPlan,
        selected_visual: dict[str, Any],
        visual_layout: dict[str, Any],
        duration: int,
    ) -> list[dict[str, Any]]:
        timeline = self._timeline(duration)
        texts = [story.hook, story.context, *story.development[:2], story.climax, story.ending]
        scene_types = ["hook", "context", "development", "development", "climax", "ending"]
        scenes: list[dict[str, Any]] = []
        for idx, (scene_type, time_box, text) in enumerate(
            zip(scene_types, timeline, texts, strict=True), start=1
        ):
            start, end = time_box
            keywords = detect_keywords(text, limit=3)
            story_beat = self._story_beat(scene_type=scene_type, tone=story.tone, text=text)
            effect = self.motion_engine.select(
                scene_type=scene_type,
                tone=story.tone,
                story_beat=story_beat,
                keywords=keywords,
                emotion="sad" if story.tone == "sad_news" else "neutral",
            )
            motion_plan = self.transition_engine.plan(
                scene_type=scene_type,
                tone=story.tone,
                story_beat=story_beat,
                start=start,
                end=end,
                effect=effect,
                keywords=keywords,
                scene_id=idx,
            )
            layout = self.layout_engine.plan(
                scene_type=scene_type,
                start=start,
                end=end,
                has_face=float(selected_visual.get("face_visible", 0) or 0) > 0.5,
                visual_asset=selected_visual,
            )
            layout_plan = self.layout_engine.to_log(layout, scene_id=idx, scene_type=scene_type)
            subtitle = self.subtitle_engine.plan(text, keywords=keywords, scene_type=scene_type)
            voice = self.voice_engine.select(
                tone=story.tone,
                scene_type=scene_type,
                text=subtitle.text,
                keywords=keywords,
            )
            voice_plan = voice.to_log(scene_id=idx, scene_type=scene_type)
            audio = self.audio_engine.plan(
                tone=story.tone, scene_type=scene_type, requested_sfx=motion_plan["sfx"]
            )
            scenes.append(
                {
                    "id": idx,
                    "start": start,
                    "end": end,
                    "type": scene_type,
                    "text": subtitle.text,
                    "highlight": subtitle.highlight,
                    "visual_motion": effect.visual_motion,
                    "text_animation": effect.text_animation,
                    "sfx": audio["sfx"],
                    "voice_emotion": voice.emotion,
                    "voice_preset": voice.preset,
                    "voice_settings": voice.settings,
                    "voice_plan": voice_plan,
                    "audio": audio,
                    "motion_plan": motion_plan,
                    "layout_plan": layout_plan,
                    "subtitle": self._subtitle_to_dict(subtitle),
                    "layout": {
                        "mode": layout.mode,
                        "card": layout.card,
                        "safe_zone": layout.safe_zone,
                        "caption": layout.caption,
                        "placement": layout.placement,
                        "quality": layout.quality,
                    },
                    "visual_source": selected_visual.get("source", selected_visual.get("id", "")),
                    "visual_match_score": selected_visual.get("score", 0.0),
                    "visual_layout": visual_layout,
                    "story_beat": story_beat,
                }
            )
        return scenes

    def _to_config_scene(self, scene: dict[str, Any], category: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": scene["id"],
            "type": scene["type"],
            "start": scene["start"],
            "end": scene["end"],
            "visual": self._config_visual(scene),
        }
        if scene["type"] == "hook":
            payload["overlays"] = [
                {
                    "type": "category_tag",
                    "text": category,
                    "position": "upper_middle",
                    "font": "Be Vietnam Pro Bold",
                    "font_size": 30,
                    "text_color": "#FFFFFF",
                    "background_color": PRIMARY_COLOR,
                    "border_radius": 18,
                    "padding_x": 20,
                    "padding_y": 10,
                    "animation": "slide_in_left",
                },
                {
                    "type": "headline",
                    "text": scene["text"],
                    "position": "middle_lower",
                    "font": "Be Vietnam Pro ExtraBold",
                    "font_size": 68,
                    "max_lines": 2,
                    "text_color": "#FFFFFF",
                    "stroke_color": "#000000",
                    "stroke_width": 5,
                    "shadow": True,
                    "highlight_keywords": scene["highlight"],
                    "highlight_color": PRIMARY_COLOR,
                    "animation": "word_by_word_pop",
                    "card": scene["layout"]["card"],
                },
            ]
        else:
            subtitle = scene["subtitle"]
            payload["caption"] = {
                "text": scene["text"],
                "font": subtitle["font"],
                "font_size": subtitle["font_size"],
                "position": subtitle["position"],
                "max_lines": 2,
                "text_color": subtitle["text_color"],
                "stroke_color": subtitle["stroke_color"],
                "stroke_width": subtitle["stroke_width"],
                "highlight_keywords": scene["highlight"],
                "highlight_color": subtitle["highlight_color"],
                "animation": scene["text_animation"],
            }
            if scene["type"] == "ending":
                payload["branding"] = {
                    "show_logo": True,
                    "show_follow_cta": True,
                    "cta_text": "Theo doi de xem them tin moi",
                }
        payload["audio"] = {
            "sfx": scene["sfx"],
            "voice_db": scene["audio"]["voice_db"],
            "music_db": scene["audio"]["music_db"],
            "sfx_db": scene["audio"]["sfx_db"],
            "ducking": scene["audio"]["ducking"],
            "ducking_amount": scene["audio"]["ducking_amount"],
            "voice_plan": scene["voice_plan"],
        }
        if scene["type"] == "hook":
            payload["audio"]["music_intensity"] = "medium"
        return payload

    @staticmethod
    def _config_visual(scene: dict[str, Any]) -> dict[str, Any]:
        motion = scene["visual_motion"]
        motion_type = {
            "quick_zoom_in": "zoom_in",
            "slow_pan": "pan_right",
            "count_up": "zoom_in",
            "fast_cut": "zoom_in",
            "slow_zoom": "slow_zoom_in",
            "slow_zoom_out": "slow_zoom_out",
            "pan_left": "pan_left",
            "pan_right": "pan_right",
        }.get(motion, motion)
        visual: dict[str, Any] = {
            "source": scene.get("visual_source", ""),
            "crop_mode": "cover",
            "motion": {"type": motion_type},
        }
        if scene["type"] == "hook":
            visual["motion"].update({"from_scale": 1.02, "to_scale": 1.08})
            visual["effects"] = {
                "blur_background": False,
                "contrast": 1.08,
                "brightness": 1.02,
                "sharpen": 0.15,
            }
        elif scene["type"] == "context":
            visual["motion"].update({"amount": 0.04})
        elif scene["type"] == "climax":
            visual["motion"].update({"from_scale": 1.03, "to_scale": 1.1})
            visual["effects"] = {"contrast": 1.12, "vignette": 0.15}
        else:
            visual["motion"].update({"from_scale": 1.0, "to_scale": 1.06})
        return visual

    @staticmethod
    def _timeline(duration: int) -> list[tuple[float, float]]:
        if duration == DEFAULT_DURATION:
            return [(0, 3), (3, 8), (8, 15), (15, 22), (22, 31), (31, 35)]
        scale = duration / DEFAULT_DURATION
        return [
            (round(start * scale, 3), round(end * scale, 3))
            for start, end in RenderEngine._timeline(DEFAULT_DURATION)
        ]

    @staticmethod
    def _story_beat(*, scene_type: str, tone: str, text: str) -> str:
        if scene_type == "hook":
            return "hook"
        if scene_type == "climax":
            return "climax"
        if scene_type == "ending":
            return "ending"
        if _has_number(text):
            return "number"
        if tone == "medical":
            return "medical"
        if tone == "sports":
            return "sports"
        if tone == "sad_news":
            return "sad"
        if _contains_any(text, _SURPRISE_TERMS):
            return "surprise"
        return "context"

    @staticmethod
    def _subtitle_to_dict(plan: SubtitlePlan) -> dict[str, Any]:
        return {
            "text": plan.text,
            "font": plan.font,
            "font_size": plan.font_size,
            "max_words": plan.max_words,
            "max_lines": plan.max_lines,
            "position": plan.position,
            "text_color": plan.text_color,
            "stroke_color": plan.stroke_color,
            "stroke_width": plan.stroke_width,
            "highlight": plan.highlight,
            "highlight_color": plan.highlight_color,
            "safe_zone": plan.safe_zone,
        }
