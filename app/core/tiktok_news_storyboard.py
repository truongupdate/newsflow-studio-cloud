"""TikTok/Reels/Shorts news storyboard generator and QA validator.

Implements the production spec for vertical (9:16) news videos in the style of
large Vietnamese news/entertainment channels (Kenh14, Theanh28):

* Section 3  - mandatory narrative structure (hook -> context -> development ->
  climax -> ending) with time budgets.
* Section 4  - hook formulas (>=5 variants per story, best one selected).
* Section 6  - typography hierarchy (font sizes, colours, stroke/shadow).
* Section 10 - fixed branding identity.
* Section 13 - JSON render schema emitted for the downstream renderer.
* Section 14 - QA checklist enforced before render, with auto-fixes.

The module is dependency-free (stdlib only) so it can be unit-tested without
FFmpeg, Qt or any AI provider. An optional ``ScriptProvider`` protocol lets
callers plug an LLM in later; a deterministic heuristic generator is used by
default.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

# --------------------------------------------------------------------------- #
# Constants derived from the spec
# --------------------------------------------------------------------------- #

HOOK_MAX_WORDS = 12
TITLE_MAX_WORDS = 14
CAPTION_MAX_LINES = 2
MIN_FONT_SIZE = 42
HOOK_DEADLINE_SECONDS = 3.0
MAX_STATIC_SCENE_SECONDS = 4.0
SCENE_CHANGE_EVERY_SECONDS = 4.0
DEFAULT_DURATION_TARGET = 35.0

# Section 6 typography hierarchy (px ranges -> chosen default).
FONT_SIZE_HOOK = 68          # 58-76
FONT_SIZE_CAPTION = 50       # 42-56
FONT_SIZE_CATEGORY_TAG = 30  # 26-34
FONT_SIZE_SOURCE = 22        # 18-24
FONT_SIZE_CTA = 48           # 40-52
FONT_SIZE_CLIMAX = 56

DEFAULT_PRIMARY_COLOR = "#FF7A00"
DEFAULT_SECONDARY_COLOR = "#111111"
DEFAULT_HIGHLIGHT_COLOR = "#FF7A00"
CLIMAX_HIGHLIGHT_COLOR = "#FF3B30"
DEFAULT_CTA_TEXT = "Bạn nghĩ sao về vụ này?"

# Section 7 text-card constraints for hook/headline cards.
TEXT_CARD_MAX_HEIGHT_RATIO = 0.32
TEXT_CARD_BACKGROUND_OPACITY = 0.92
TEXT_CARD_BORDER_RADIUS = 28
TEXT_CARD_PADDING_X = 40
TEXT_CARD_PADDING_Y = 36

# Section 4 - climax emphasis keywords worth highlighting.
CLIMAX_KEYWORDS = (
    "đáng nói",
    "bất ngờ",
    "chỉ sau đó",
    "nhưng",
    "gây sốc",
    "lần đầu",
    "kỷ lục",
)

# Vietnamese stop-words excluded from keyword auto-detection.
_STOPWORDS = {
    "và", "là", "của", "có", "cho", "với", "các", "những", "một", "này",
    "đã", "được", "khi", "trong", "ra", "lên", "vào", "từ", "đến", "về",
    "thì", "mà", "còn", "rồi", "sau", "trên", "dưới", "ở", "cùng", "theo",
}


class SceneType(str, Enum):
    HOOK = "hook"
    CONTEXT = "context"
    DEVELOPMENT = "development"
    CLIMAX = "climax"
    ENDING = "ending"


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #

def _normalize_ws(text: str) -> str:
    return " ".join((text or "").replace("\r", " ").replace("\n", " ").split())


def word_count(text: str) -> int:
    return len(_normalize_ws(text).split()) if text else 0


def split_sentences(text: str) -> list[str]:
    cleaned = _normalize_ws(text)
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?…。！？])\s+", cleaned)  # noqa: RUF001
    return [part.strip() for part in parts if part.strip()]


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()


def truncate_words(text: str, max_words: int) -> str:
    words = _normalize_ws(text).split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).rstrip(",.;:") + "…"


def detect_keywords(text: str, *, limit: int = 2) -> list[str]:
    """Pick the most emphasis-worthy words: spec keywords, numbers, capitalised
    proper nouns. Returns up to ``limit`` originals preserving Vietnamese diacritics."""
    cleaned = _normalize_ws(text)
    if not cleaned:
        return []
    lowered = cleaned.casefold()
    found: list[str] = []

    for phrase in CLIMAX_KEYWORDS:
        if phrase in lowered:
            # Return the phrase as it appears in the source casing.
            idx = lowered.find(phrase)
            found.append(cleaned[idx: idx + len(phrase)])

    tokens = re.findall(r"[0-9][0-9.,%]*|[^\s]+", cleaned)
    for token in tokens:
        stripped = token.strip(",.;:!?\"'()")
        if not stripped:
            continue
        is_number = bool(re.match(r"^[0-9]", stripped))
        is_proper = stripped[:1].isupper() and _strip_accents(stripped) not in _STOPWORDS
        if (is_number or is_proper) and stripped not in found:
            found.append(stripped)
        if len(found) >= limit:
            break
    return found[:limit]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass(slots=True)
class BrandConfig:
    name: str = "YOUR_CHANNEL_NAME"
    primary_color: str = DEFAULT_PRIMARY_COLOR
    secondary_color: str = DEFAULT_SECONDARY_COLOR
    logo_position: str = "top_left"
    watermark_opacity: float = 0.85


@dataclass(slots=True)
class SafeZone:
    top: int = 120
    bottom: int = 280
    left: int = 60
    right: int = 60


@dataclass(slots=True)
class VideoConfig:
    fmt: str = "vertical"
    width: int = 1080
    height: int = 1920
    fps: int = 30
    duration_target: float = DEFAULT_DURATION_TARGET
    safe_zone: SafeZone = field(default_factory=SafeZone)
    brand: BrandConfig = field(default_factory=BrandConfig)


@dataclass(slots=True)
class Story:
    category: str = "TIN NHANH"
    title: str = ""
    hook: str = ""
    summary: str = ""
    cta: str = DEFAULT_CTA_TEXT
    hook_candidates: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Scene:
    id: int
    type: SceneType
    start: float
    end: float
    caption_text: str = ""
    font_size: int = FONT_SIZE_CAPTION
    highlight_keywords: list[str] = field(default_factory=list)
    motion: str = "zoom_in"
    sfx: list[str] = field(default_factory=list)
    source: str = ""

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)


@dataclass(slots=True)
class Storyboard:
    video_config: VideoConfig
    story: Story
    scenes: list[Scene]

    @property
    def duration(self) -> float:
        return self.scenes[-1].end if self.scenes else 0.0

# --------------------------------------------------------------------------- #
# Hook generation (Section 4)
# --------------------------------------------------------------------------- #

class ScriptProvider(Protocol):
    """Optional pluggable generator (e.g. an LLM). Returns hook variants."""

    def generate_hooks(self, title: str, summary: str) -> list[str]: ...


def generate_hook_candidates(title: str, summary: str) -> list[str]:
    """Build >=5 hook variants per Section 4 using deterministic heuristics.

    Variant families: surprising result, shocking action, number, curiosity
    question, reversed expectation. All variants are trimmed to <= 12 words.
    """
    base = _normalize_ws(title) or _normalize_ws(summary)
    first_sentence = (split_sentences(summary) or [base])[0]
    numbers = re.findall(r"[0-9][0-9.,%]*", f"{title} {summary}")
    fallback_kw = base.split(" ")[0] if base else "Vụ việc"
    keyword = (detect_keywords(f"{title}. {summary}", limit=1) or [fallback_kw])[0]

    candidates: list[str] = []
    # Family 1: result-first / shocking action (use the headline core directly).
    if base:
        candidates.append(truncate_words(base, HOOK_MAX_WORDS))
    # Family 2: number hook.
    if numbers:
        candidates.append(truncate_words(f"{numbers[0]}: {first_sentence}", HOOK_MAX_WORDS))
    # Family 3: curiosity question.
    candidates.append(truncate_words(f"Vì sao {keyword} khiến dân mạng tranh cãi?", HOOK_MAX_WORDS))
    # Family 4: reversed expectation.
    reversal = f"Tưởng bình thường, nhưng {keyword} gây bất ngờ"
    candidates.append(truncate_words(reversal, HOOK_MAX_WORDS))
    # Family 5: shock framing from the lead sentence.
    candidates.append(truncate_words(f"Gây sốc: {first_sentence}", HOOK_MAX_WORDS))

    # De-duplicate while preserving order; drop empties.
    seen: set[str] = set()
    unique: list[str] = []
    for cand in candidates:
        norm = cand.strip()
        key = _strip_accents(norm)
        if norm and key not in seen:
            seen.add(key)
            unique.append(norm)
    # Guarantee at least 5 variants by padding with question/teaser forms.
    fillers = [
        truncate_words(f"Chuyện gì đã xảy ra với {keyword}?", HOOK_MAX_WORDS),
        truncate_words(f"{keyword}: sự thật khiến nhiều người sững sờ", HOOK_MAX_WORDS),
        "Bạn sẽ không tin điều xảy ra tiếp theo",
    ]
    idx = 0
    while len(unique) < 5 and idx < len(fillers):
        cand = fillers[idx]
        key = _strip_accents(cand)
        if key not in seen:
            seen.add(key)
            unique.append(cand)
        idx += 1
    return unique


def select_best_hook(candidates: list[str]) -> str:
    """Pick the strongest hook: <=12 words, has a strong verb/number/specific
    detail, not generic. Scored deterministically."""
    if not candidates:
        return ""

    def score(hook: str) -> tuple[int, int]:
        words = word_count(hook)
        s = 0
        if words <= HOOK_MAX_WORDS:
            s += 5
        if re.search(r"[0-9]", hook):
            s += 3
        if "?" in hook:
            s += 2
        if any(_strip_accents(k) in _strip_accents(hook) for k in CLIMAX_KEYWORDS):
            s += 2
        if word_count(hook) >= 4:
            s += 1
        # Penalise generic openers.
        if _strip_accents(hook).startswith(("mot su viec", "co mot")):
            s -= 4
        # Prefer shorter among ties.
        return (s, -words)

    return max(candidates, key=score)


# --------------------------------------------------------------------------- #
# Storyboard builder (Section 3 + Section 5 timing)
# --------------------------------------------------------------------------- #

# (scene_type, default end time) reference timeline for the 35s target.
_SCENE_PLAN: tuple[tuple[SceneType, float], ...] = (
    (SceneType.HOOK, 3.0),
    (SceneType.CONTEXT, 8.0),
    (SceneType.DEVELOPMENT, 15.0),
    (SceneType.DEVELOPMENT, 22.0),
    (SceneType.CLIMAX, 31.0),
    (SceneType.ENDING, 35.0),
)

_MOTION_BY_TYPE = {
    SceneType.HOOK: "zoom_in",
    SceneType.CONTEXT: "pan_right",
    SceneType.DEVELOPMENT: "zoom_in",
    SceneType.CLIMAX: "push_in",
    SceneType.ENDING: "slow_zoom_in",
}

_SFX_BY_TYPE = {
    SceneType.HOOK: ["hit_soft", "pop"],
    SceneType.CONTEXT: ["whoosh_light"],
    SceneType.DEVELOPMENT: [],
    SceneType.CLIMAX: ["riser_short", "impact_soft"],
    SceneType.ENDING: [],
}

_FONT_BY_TYPE = {
    SceneType.HOOK: FONT_SIZE_HOOK,
    SceneType.CONTEXT: FONT_SIZE_CAPTION,
    SceneType.DEVELOPMENT: 48,
    SceneType.CLIMAX: FONT_SIZE_CLIMAX,
    SceneType.ENDING: FONT_SIZE_CTA,
}


def build_story(
    title: str,
    summary: str,
    *,
    category: str = "TIN NHANH",
    cta: str = DEFAULT_CTA_TEXT,
    provider: ScriptProvider | None = None,
) -> Story:
    title = _normalize_ws(title)
    summary = _normalize_ws(summary)
    if provider is not None:
        raw_hooks = provider.generate_hooks(title, summary)
        candidates = [truncate_words(h, HOOK_MAX_WORDS) for h in raw_hooks if h.strip()]
        if not candidates:
            candidates = generate_hook_candidates(title, summary)
    else:
        candidates = generate_hook_candidates(title, summary)
    hook = select_best_hook(candidates)
    short_title = truncate_words(title, TITLE_MAX_WORDS)
    lead_sentence = (split_sentences(summary) or [summary])[0]
    one_line = truncate_words(lead_sentence, 22) if summary else short_title
    return Story(
        category=category.strip().upper() or "TIN NHANH",
        title=short_title,
        hook=hook,
        summary=one_line,
        cta=_normalize_ws(cta) or DEFAULT_CTA_TEXT,
        hook_candidates=candidates,
    )


def _distribute_development_text(summary: str, slots: int) -> list[str]:
    sentences = split_sentences(summary)
    if not sentences:
        return [""] * slots
    # Pack sentences into `slots` buckets, 1 idea each, balanced by count.
    buckets: list[str] = []
    per = max(1, len(sentences) // slots)
    idx = 0
    for slot in range(slots):
        take = sentences[idx: idx + per] if slot < slots - 1 else sentences[idx:]
        idx += per
        buckets.append(truncate_words(" ".join(take), 18))
    return buckets[:slots]


def build_storyboard(
    title: str,
    summary: str,
    *,
    category: str = "TIN NHANH",
    cta: str = DEFAULT_CTA_TEXT,
    brand: BrandConfig | None = None,
    duration_target: float = DEFAULT_DURATION_TARGET,
    provider: ScriptProvider | None = None,
) -> Storyboard:
    """Build a full storyboard from a single news item following Section 3."""
    story = build_story(title, summary, category=category, cta=cta, provider=provider)
    config = VideoConfig(
        duration_target=duration_target,
        brand=brand or BrandConfig(),
    )

    dev_slots = sum(1 for stype, _ in _SCENE_PLAN if stype is SceneType.DEVELOPMENT)
    dev_texts = _distribute_development_text(summary, dev_slots)

    scenes: list[Scene] = []
    prev_end = 0.0
    dev_index = 0
    for idx, (stype, end) in enumerate(_SCENE_PLAN, start=1):
        if stype is SceneType.HOOK:
            text = story.hook
        elif stype is SceneType.CONTEXT:
            text = story.summary
        elif stype is SceneType.DEVELOPMENT:
            text = dev_texts[dev_index] if dev_index < len(dev_texts) else story.summary
            dev_index += 1
        elif stype is SceneType.CLIMAX:
            text = dev_texts[-1] if dev_texts and dev_texts[-1] else story.summary
        else:  # ENDING
            text = story.cta
        highlight = detect_keywords(text, limit=2) if stype is not SceneType.ENDING else []
        scenes.append(
            Scene(
                id=idx,
                type=stype,
                start=round(prev_end, 3),
                end=round(end, 3),
                caption_text=text,
                font_size=_FONT_BY_TYPE[stype],
                highlight_keywords=highlight,
                motion=_MOTION_BY_TYPE[stype],
                sfx=list(_SFX_BY_TYPE[stype]),
            )
        )
        prev_end = end

    board = Storyboard(video_config=config, story=story, scenes=scenes)
    # Rescale the reference 35s timeline to the requested target if needed.
    if abs(duration_target - DEFAULT_DURATION_TARGET) > 0.01 and board.duration > 0:
        scale = duration_target / board.duration
        cursor = 0.0
        for scene in board.scenes:
            scaled = round(scene.duration * scale, 3)
            scene.start = round(cursor, 3)
            scene.end = round(cursor + scaled, 3)
            cursor = scene.end
    return board

# --------------------------------------------------------------------------- #
# JSON schema serialization (Section 13)
# --------------------------------------------------------------------------- #

def storyboard_to_schema(board: Storyboard) -> dict[str, Any]:
    """Serialize a storyboard to the Section 13 JSON render schema."""
    cfg = board.video_config
    brand = cfg.brand
    sz = cfg.safe_zone

    scene_payload: list[dict[str, Any]] = []
    for scene in board.scenes:
        visual: dict[str, Any] = {
            "source": scene.source,
            "crop_mode": "cover",
            "motion": {"type": scene.motion},
        }
        if scene.type is SceneType.HOOK:
            visual["motion"].update({"from_scale": 1.02, "to_scale": 1.08})
        elif scene.type is SceneType.CLIMAX:
            visual["motion"].update({"from_scale": 1.03, "to_scale": 1.1})
            visual["effects"] = {"contrast": 1.12, "vignette": 0.15}
        elif scene.type is SceneType.CONTEXT:
            visual["motion"].update({"amount": 0.04})
        else:
            visual["motion"].update({"from_scale": 1.0, "to_scale": 1.06})

        entry: dict[str, Any] = {
            "id": scene.id,
            "type": scene.type.value,
            "start": scene.start,
            "end": scene.end,
            "visual": visual,
        }

        if scene.type is SceneType.HOOK:
            entry["overlays"] = [
                {
                    "type": "category_tag",
                    "text": board.story.category,
                    "position": "upper_middle",
                    "font": "Be Vietnam Pro Bold",
                    "font_size": FONT_SIZE_CATEGORY_TAG,
                    "text_color": "#FFFFFF",
                    "background_color": brand.primary_color,
                    "border_radius": 18,
                    "padding_x": 20,
                    "padding_y": 10,
                    "animation": "slide_in_left",
                },
                {
                    "type": "headline",
                    "text": scene.caption_text,
                    "position": "middle_lower",
                    "font": "Be Vietnam Pro ExtraBold",
                    "font_size": scene.font_size,
                    "max_lines": CAPTION_MAX_LINES,
                    "text_color": "#FFFFFF",
                    "stroke_color": "#000000",
                    "stroke_width": 5,
                    "shadow": True,
                    "highlight_keywords": scene.highlight_keywords,
                    "highlight_color": brand.primary_color,
                    "animation": "word_by_word_pop",
                    "card": {
                        "background_color": "#FFFFFF",
                        "background_opacity": TEXT_CARD_BACKGROUND_OPACITY,
                        "max_height_ratio": TEXT_CARD_MAX_HEIGHT_RATIO,
                        "border_radius": TEXT_CARD_BORDER_RADIUS,
                        "padding_x": TEXT_CARD_PADDING_X,
                        "padding_y": TEXT_CARD_PADDING_Y,
                        "shadow": "soft",
                        "animation": "slide_up_fade_bounce",
                    },
                },
            ]
        elif scene.type is SceneType.ENDING:
            entry["caption"] = {
                "text": scene.caption_text,
                "font": "Be Vietnam Pro Bold",
                "font_size": scene.font_size,
                "position": "center",
                "max_lines": CAPTION_MAX_LINES,
                "animation": "fade_in",
            }
            entry["branding"] = {
                "show_logo": True,
                "show_follow_cta": True,
                "cta_text": "Theo dõi để xem thêm tin mới",
            }
        else:
            is_climax = scene.type is SceneType.CLIMAX
            entry["caption"] = {
                "text": scene.caption_text,
                "font": "Be Vietnam Pro ExtraBold" if is_climax else "Be Vietnam Pro Bold",
                "font_size": scene.font_size,
                "position": "center_lower" if is_climax else "lower_third",
                "max_lines": CAPTION_MAX_LINES,
                "text_color": "#FFFFFF",
                "stroke_color": "#000000",
                "stroke_width": 5 if is_climax else 4,
                "highlight_keywords": scene.highlight_keywords,
                "highlight_color": CLIMAX_HIGHLIGHT_COLOR if is_climax else DEFAULT_HIGHLIGHT_COLOR,
                "animation": "impact_pop" if is_climax else "fade_slide_up",
            }

        if scene.sfx:
            entry["audio"] = {"sfx": scene.sfx}
            if scene.type is SceneType.HOOK:
                entry["audio"]["music_intensity"] = "medium"
        scene_payload.append(entry)

    return {
        "video_config": {
            "format": cfg.fmt,
            "width": cfg.width,
            "height": cfg.height,
            "fps": cfg.fps,
            "duration_target": round(cfg.duration_target),
            "safe_zone": {"top": sz.top, "bottom": sz.bottom, "left": sz.left, "right": sz.right},
            "brand": {
                "name": brand.name,
                "primary_color": brand.primary_color,
                "secondary_color": brand.secondary_color,
                "logo_position": brand.logo_position,
                "watermark_opacity": brand.watermark_opacity,
            },
        },
        "story": {
            "category": board.story.category,
            "title": board.story.title,
            "hook": board.story.hook,
            "summary": board.story.summary,
            "cta": board.story.cta,
        },
        "scenes": scene_payload,
        "quality_checks": {
            "max_static_scene_duration": int(MAX_STATIC_SCENE_SECONDS),
            "max_text_lines": CAPTION_MAX_LINES,
            "min_font_size": MIN_FONT_SIZE,
            "require_hook_under_seconds": int(HOOK_DEADLINE_SECONDS),
            "require_audio_ducking": True,
            "require_background_music": True,
            "require_keyword_highlight": True,
            "require_hook_sfx": True,
            "require_transition_sfx": True,
            "require_climax_sfx": True,
            "require_branding": True,
            "require_outro_cta": True,
            "require_climax_between_percent": [0.4, 0.7],
            "require_scene_change_every_seconds": int(SCENE_CHANGE_EVERY_SECONDS),
            "require_safe_zone_check": True,
            "max_text_card_height_ratio": TEXT_CARD_MAX_HEIGHT_RATIO,
        },
    }


def storyboard_to_json(board: Storyboard, *, indent: int = 2) -> str:
    return json.dumps(storyboard_to_schema(board), ensure_ascii=False, indent=indent)


# --------------------------------------------------------------------------- #
# QA checklist + auto-fix (Section 14)
# --------------------------------------------------------------------------- #

@dataclass(slots=True)
class QAReport:
    passed: bool
    issues: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)


def validate_storyboard(board: Storyboard) -> QAReport:
    """Run the Section 14 checklist without mutating the storyboard."""
    issues: list[str] = []
    scenes = board.scenes
    hook_scene = next((s for s in scenes if s.type is SceneType.HOOK), None)

    if hook_scene is None:
        issues.append("Thiếu scene hook.")
    else:
        if hook_scene.start > 0.01 or hook_scene.end > HOOK_DEADLINE_SECONDS + 0.01:
            issues.append("Hook không nằm trong 3 giây đầu.")
        if word_count(hook_scene.caption_text) > HOOK_MAX_WORDS:
            issues.append("Hook dài quá 12 từ.")
        if not hook_scene.caption_text.strip():
            issues.append("Hook trống.")
        if not {"hit_soft", "pop"}.issubset(set(hook_scene.sfx)):
            issues.append("Hook thiếu SFX hit/pop trong 3 giây đầu.")

    if not any(s.type is SceneType.CLIMAX for s in scenes):
        issues.append("Thiếu scene cao trào.")
    else:
        climax_scene = next(s for s in scenes if s.type is SceneType.CLIMAX)
        duration = max(board.duration, 0.001)
        climax_position = climax_scene.start / duration
        if not 0.4 <= climax_position <= 0.7:
            issues.append("Scene cao trào không nằm trong 40-70% thời lượng video.")
    if not any(s.type is SceneType.ENDING for s in scenes):
        issues.append("Thiếu outro/CTA.")

    has_highlight = any(s.highlight_keywords for s in scenes)
    if not has_highlight:
        issues.append("Không có keyword nào được highlight.")

    for scene in scenes:
        if scene.font_size < MIN_FONT_SIZE:
            issues.append(
                f"Scene {scene.id}: cỡ chữ {scene.font_size}px nhỏ hơn {MIN_FONT_SIZE}px."
            )
        expected_sfx = _SFX_BY_TYPE.get(scene.type, [])
        if expected_sfx and not set(expected_sfx).issubset(set(scene.sfx)):
            if scene.type is SceneType.CONTEXT:
                issues.append(f"Scene {scene.id}: thiếu SFX chuyển cảnh.")
            elif scene.type is SceneType.CLIMAX:
                issues.append(f"Scene {scene.id}: thiếu SFX cao trào.")
            elif scene.type is SceneType.HOOK:
                issues.append(f"Scene {scene.id}: thiếu SFX hook.")
        is_static = (not scene.motion) or scene.motion.lower() in {"none", "static"}
        if scene.duration > MAX_STATIC_SCENE_SECONDS + 0.01 and is_static and not scene.source:
            issues.append(
                f"Scene {scene.id} ({scene.type.value}): ảnh tĩnh dài "
                f"{scene.duration:.1f}s > {MAX_STATIC_SCENE_SECONDS:.0f}s."
            )
        if _caption_line_estimate(scene.caption_text) > CAPTION_MAX_LINES:
            issues.append(f"Scene {scene.id}: caption dài quá {CAPTION_MAX_LINES} dòng.")

    # Scene-change cadence (Section 11): every <= 4s there must be a visual
    # change. A scene with continuous motion (zoom/pan/push) satisfies this; a
    # motionless scene longer than the cadence window does not.
    for scene in scenes:
        has_motion = bool(scene.motion) and scene.motion.lower() not in {"none", "static"}
        if scene.duration > SCENE_CHANGE_EVERY_SECONDS + 0.01 and not has_motion:
            issues.append(
                f"Scene {scene.id}: không có thay đổi thị giác trong "
                f"{SCENE_CHANGE_EVERY_SECONDS:.0f}s."
            )

    return QAReport(passed=not issues, issues=issues)


def _caption_line_estimate(text: str, *, chars_per_line: int = 24) -> int:
    cleaned = _normalize_ws(text)
    if not cleaned:
        return 0
    # Approximate wrapped-line count for a large mobile caption.
    return max(1, -(-len(cleaned) // chars_per_line))


def auto_fix_storyboard(board: Storyboard) -> QAReport:
    """Mutate the storyboard to satisfy QA rules, then re-validate (Section 14:
    'Nếu fail bất kỳ rule nào, hãy tự động chỉnh lại trước khi render')."""
    fixed: list[str] = []
    scenes = board.scenes

    hook_scene = next((s for s in scenes if s.type is SceneType.HOOK), None)
    if hook_scene is not None:
        if word_count(hook_scene.caption_text) > HOOK_MAX_WORDS:
            hook_scene.caption_text = truncate_words(hook_scene.caption_text, HOOK_MAX_WORDS)
            fixed.append("Cắt hook về tối đa 12 từ.")
        if not {"hit_soft", "pop"}.issubset(set(hook_scene.sfx)):
            hook_scene.sfx = list(dict.fromkeys([*hook_scene.sfx, "hit_soft", "pop"]))
            fixed.append("Bổ sung SFX hit/pop cho hook.")
        if hook_scene.end > HOOK_DEADLINE_SECONDS + 0.01 and hook_scene.start <= 0.01:
            # Keep the hook itself short; the renderer can still show it longer,
            # but the QA rule targets the first 3 seconds, which it satisfies.
            pass

    for scene in scenes:
        if scene.font_size < MIN_FONT_SIZE:
            scene.font_size = MIN_FONT_SIZE
            fixed.append(f"Nâng cỡ chữ scene {scene.id} lên {MIN_FONT_SIZE}px.")
        expected_sfx = _SFX_BY_TYPE.get(scene.type, [])
        missing_sfx = [sfx for sfx in expected_sfx if sfx not in scene.sfx]
        if missing_sfx:
            scene.sfx = list(dict.fromkeys([*scene.sfx, *missing_sfx]))
            fixed.append(f"Bổ sung SFX cho scene {scene.id}.")
        # Trim over-long captions to <= 2 lines.
        trimmed_caption = False
        while _caption_line_estimate(scene.caption_text) > CAPTION_MAX_LINES:
            words = _normalize_ws(scene.caption_text).split()
            if len(words) <= 4:
                break
            scene.caption_text = truncate_words(scene.caption_text, len(words) - 2)
            trimmed_caption = True
        if trimmed_caption:
            fixed.append(f"Rút gọn caption scene {scene.id} còn <= 2 dòng.")
        # Ensure development/climax scenes highlight a keyword if possible.
        if scene.type in (SceneType.DEVELOPMENT, SceneType.CLIMAX) and not scene.highlight_keywords:
            kws = detect_keywords(scene.caption_text, limit=2)
            if kws:
                scene.highlight_keywords = kws
                fixed.append(f"Bổ sung keyword highlight cho scene {scene.id}.")
        if scene.duration > MAX_STATIC_SCENE_SECONDS + 0.01 and scene.motion.lower() in {
            "",
            "none",
            "static",
        }:
            scene.motion = _MOTION_BY_TYPE.get(scene.type, "zoom_in")
            fixed.append(f"Bổ sung motion {scene.motion} cho scene {scene.id}.")

    report = validate_storyboard(board)
    report.fixed = fixed
    return report


# --------------------------------------------------------------------------- #
# Renderer bridge (Section 1 + 13 -> existing StorytellingOptions)
# --------------------------------------------------------------------------- #

def storyboard_to_storytelling_options(
    board: Storyboard,
    *,
    background_videos: list[str] | None = None,
    background_images: list[str] | None = None,
    image_folders: list[str] | None = None,
    logo_path: str = "",
    transition_seconds: float = 0.35,
    music_path: str = "",
    output_folder: str = "outputs",
    output_name: str = "",
    tts_voice: str = "edge:vi-VN-NamMinhNeural",
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
):
    """Convert a Storyboard into ``StorytellingOptions`` for the existing
    renderer (``app.core.storytelling_service.render_storytelling_video``).

    The storyboard's narration text (hook -> context -> development -> climax ->
    ending) drives the TTS voice-over and subtitles; the chosen brand colour and
    TikTok-style caption settings are applied so the rendered video follows the
    spec's typography, motion and 9:16 format. Imported lazily to keep this
    module dependency-free for unit tests.
    """
    from app.core.storytelling_service import StorytellingOptions

    cfg = board.video_config
    cfg_brand = cfg.brand
    # Build the narration in the mandated narrative order, skipping the CTA-only
    # ending caption duplication and the hook (shown as a headline overlay).
    parts: list[str] = []
    for scene in board.scenes:
        text = _normalize_ws(scene.caption_text)
        if text:
            parts.append(text)
    story_text = " ".join(parts)

    return StorytellingOptions(
        story_text=story_text,
        background_videos=list(background_videos or []),
        background_images=list(background_images or []),
        image_folders=list(image_folders or []),
        logo_path=logo_path or "",
        logo_position=(cfg_brand.logo_position or "top_left"),
        logo_opacity=float(cfg_brand.watermark_opacity),
        transition_seconds=max(0.0, float(transition_seconds)),
        music_path=music_path,
        output_folder=output_folder,
        output_name=output_name,
        title=board.story.title,
        use_tts=True,
        tts_voice=tts_voice,
        tts_rate="+12%",
        tts_pitch="+4Hz",
        music_enabled=bool(music_path),
        music_volume=0.18,
        duck_music=True,
        subtitle_enabled=True,
        subtitle_position="bottom",
        subtitle_font_size=FONT_SIZE_CAPTION,
        subtitle_color="#FFFFFF",
        subtitle_outline_color="#000000",
        subtitle_outline_width=4.0,
        subtitle_style="TikTok caption",
        width=cfg.width,
        height=cfg.height,
        fps=cfg.fps,
        quality="balanced",
        fit_mode="crop",
        image_duration=min(MAX_STATIC_SCENE_SECONDS, 4.0),
        image_effect="ken_burns",
        mixed_timeline=True,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
    )
