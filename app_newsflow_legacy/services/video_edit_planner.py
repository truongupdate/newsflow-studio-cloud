"""AI-assisted edit planning for short-form news videos."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field, ValidationError

from app_newsflow_legacy.core.exceptions import AIProviderError
from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text

_LOG = get_logger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_MIN_SCENE_CUT_SECONDS = 1.2
_MAX_SCENE_CUT_SECONDS = 6.0
_DEFAULT_TIMEOUT_SECONDS = 45.0
_DEFAULT_DISABLE_AFTER_FAILURES = 2
_MAX_CALLOUT_TERMS = 6

_ALLOWED_STYLES = {"news_tiktok", "clean_editorial", "urgent", "explainer"}
_ALLOWED_ZOOM = {"gentle", "strong"}
_ALLOWED_SUBTITLE_POSITIONS = {"lower_safe", "center", "top"}
_ALLOWED_MODES = {"safe", "balanced", "aggressive"}


@runtime_checkable
class AIProvider(Protocol):
    """Minimal AI provider contract used by the edit planner."""

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Return a schema-validated JSON completion."""
        ...


class EditPlannerInput(BaseModel):
    """Inputs needed to decide how a draft video should be edited."""

    article_title: str = ""
    article_category: str = ""
    source_name: str = ""
    narration: str = ""
    visuals: list[str] = Field(default_factory=list)
    voice_duration: float = 0.0
    mode: str = "balanced"
    timeout_sec: float = _DEFAULT_TIMEOUT_SECONDS
    current_options: dict[str, Any] = Field(default_factory=dict)


class RawEditPlan(BaseModel):
    """Loose model matching the AI response before repair/clamping."""

    enabled: bool = True
    style: str = "news_tiktok"
    visual_order: list[int] = Field(default_factory=list)
    scene_cut_seconds: float = 2.2
    zoom_intensity: str = "strong"
    subtitle_position: str = "lower_safe"
    show_subtitles: bool = True
    show_news_banner: bool = False
    show_number_popups: bool = True
    show_progress_bar: bool = True
    callout_terms: list[str] = Field(default_factory=list)
    rationale: str = ""


class EditPlan(BaseModel):
    """Validated edit decisions the pipeline can safely apply."""

    enabled: bool = True
    style: str = "news_tiktok"
    visual_order: list[int] = Field(default_factory=list)
    scene_cut_seconds: float = 2.2
    zoom_intensity: str = "strong"
    subtitle_position: str = "lower_safe"
    show_subtitles: bool = True
    show_news_banner: bool = False
    show_number_popups: bool = True
    show_progress_bar: bool = True
    callout_terms: list[str] = Field(default_factory=list)
    rationale: str = ""
    fallback_reason: str | None = None


class VideoEditPlanner(Protocol):
    """Planning port consumed by :class:`VideoPipelineService`."""

    async def plan(self, inputs: EditPlannerInput) -> EditPlan:
        """Return an edit plan for a draft video."""
        ...


class RuleBasedEditPlanner:
    """Deterministic fallback planner used when AI is unavailable."""

    async def plan(self, inputs: EditPlannerInput) -> EditPlan:
        """Return a stable media-first edit plan without calling AI."""
        mode = _normalize_mode(inputs.mode)
        if mode == "safe":
            scene_cut = 4.5
            zoom = "gentle"
            show_numbers = False
        elif mode == "aggressive":
            scene_cut = 1.8
            zoom = "strong"
            show_numbers = True
        else:
            scene_cut = 2.8 if len(inputs.visuals) >= 4 else 3.5
            zoom = "strong"
            show_numbers = True

        return EditPlan(
            enabled=True,
            style=_rule_style(inputs),
            visual_order=list(range(len(inputs.visuals))),
            scene_cut_seconds=scene_cut,
            zoom_intensity=zoom,
            subtitle_position="lower_safe",
            show_subtitles=True,
            show_news_banner=False,
            show_number_popups=show_numbers,
            show_progress_bar=True,
            callout_terms=_extract_simple_callouts(inputs.narration),
            rationale="Rule-based media-first short-news fallback.",
        )


class AIEditPlanner:
    """Ask an AI provider for a validated edit plan with safe fallback.

    When the AI provider is too slow (times out) or does not respond
    (transport/connection error), the planner counts the failure. After a few
    consecutive slow/unresponsive attempts it trips a circuit breaker and stops
    calling AI for the rest of the session, serving the deterministic
    rule-based fallback instead. This keeps batch editing fast when the AI
    endpoint is unreachable rather than waiting on the timeout for every video.
    """

    def __init__(
        self,
        provider: AIProvider | None,
        *,
        fallback: VideoEditPlanner | None = None,
        disable_after_failures: int = _DEFAULT_DISABLE_AFTER_FAILURES,
    ) -> None:
        self._provider = provider
        self._fallback = fallback or RuleBasedEditPlanner()
        self._disable_after_failures = max(1, int(disable_after_failures))
        self._consecutive_failures = 0
        self._disabled_reason: str | None = None

    @property
    def ai_disabled(self) -> bool:
        """Whether AI editing has been disabled for this session."""
        return self._disabled_reason is not None

    async def plan(self, inputs: EditPlannerInput) -> EditPlan:
        """Return an AI edit plan, or a fallback if AI is unavailable/slow."""
        if self._provider is None:
            return await self._fallback_plan(inputs, "AI provider unavailable")
        if self._disabled_reason is not None:
            return await self._fallback_plan(inputs, self._disabled_reason)

        try:
            raw = await asyncio.wait_for(
                self._provider.complete_json(
                    _system_prompt(), _user_prompt(inputs), RawEditPlan
                ),
                timeout=_clamp_float(
                    inputs.timeout_sec, _DEFAULT_TIMEOUT_SECONDS, 5.0, 180.0
                ),
            )
        except (AIProviderError, TimeoutError) as exc:
            # AI was too slow or did not respond; count it toward the breaker.
            return await self._handle_unresponsive(inputs, exc)
        except (ValidationError, ValueError) as exc:
            # AI responded but returned an unusable payload. The endpoint is
            # reachable, so fall back once without tripping the breaker.
            reason = redact_sensitive_text(exc)
            _LOG.warning("AI edit planner returned an invalid plan, using fallback: %s", reason)
            return await self._fallback_plan(inputs, reason)

        self._consecutive_failures = 0
        return _repair_plan(raw, inputs)

    async def _handle_unresponsive(self, inputs: EditPlannerInput, exc: Exception) -> EditPlan:
        """Count a slow/unreachable AI call and trip the breaker if needed."""
        self._consecutive_failures += 1
        reason = redact_sensitive_text(exc)
        if self._consecutive_failures >= self._disable_after_failures:
            self._disabled_reason = (
                f"AI editing disabled after {self._consecutive_failures} "
                f"slow/unresponsive attempt(s): {reason}"
            )
            _LOG.warning(
                "AI edit planner unresponsive %d time(s); disabling AI editing "
                "for this session and using rule-based fallback: %s",
                self._consecutive_failures,
                reason,
            )
            return await self._fallback_plan(inputs, self._disabled_reason)
        _LOG.warning(
            "AI edit planner failed (%d/%d), using fallback: %s",
            self._consecutive_failures,
            self._disable_after_failures,
            reason,
        )
        return await self._fallback_plan(inputs, reason)

    async def _fallback_plan(self, inputs: EditPlannerInput, reason: str) -> EditPlan:
        plan = await self._fallback.plan(inputs)
        return plan.model_copy(update={"fallback_reason": reason})


def apply_edit_plan_to_options(
    plan: EditPlan,
    visuals: list[str],
    options: dict[str, object] | None = None,
) -> tuple[list[str], dict[str, object]]:
    """Apply safe edit decisions to visuals and pipeline overlay options."""
    resolved = dict(options or {})
    if not plan.enabled:
        return list(visuals), resolved

    ordered_visuals = [visuals[index] for index in plan.visual_order if 0 <= index < len(visuals)]
    if len(ordered_visuals) != len(visuals):
        ordered_visuals = list(visuals)

    resolved.update(
        {
            "style_preset": _style_to_preset(plan.style),
            "scene_cut_seconds": plan.scene_cut_seconds,
            "zoom_intensity": plan.zoom_intensity,
            "subtitle_position": plan.subtitle_position,
        }
    )
    current_subtitles = bool(resolved.get("subtitles_enabled", True))
    resolved["subtitles_enabled"] = current_subtitles and bool(plan.show_subtitles)
    current_news_banner = bool(resolved.get("news_banner", False))
    current_number_popups = bool(resolved.get("number_popups", False))
    current_progress_bar = bool(resolved.get("progress_bar", False))
    resolved["news_banner"] = current_news_banner and bool(plan.show_news_banner)
    resolved["number_popups"] = current_number_popups and bool(plan.show_number_popups)
    resolved["progress_bar"] = current_progress_bar and bool(plan.show_progress_bar)
    if not plan.show_news_banner:
        resolved["banner_style"] = "none"
    return ordered_visuals, resolved


def _system_prompt() -> str:
    return "\n".join(
        (
            "You are a Vietnamese short-form news video editor.",
            "Keep the source language.",
            "Do not invent facts, dates, names, places, or numbers.",
            "Do not ask for assets that are not in the visual list.",
            "Use a reference-inspired news edit grammar without copying any official logo: "
            "alternate full-frame cover crops with fit-over-blur shots for screenshots, maps, "
            "wide images, and non-9:16 source media.",
            "Match a Vietnamese social-news card style: an opening news card with real media "
            "on the top half, a green gradient lower panel, date/source label, and a large "
            "uppercase headline; do not copy real channel names, logos, or watermarks.",
            "Prefer visible zoom/slide motion on stills; choose strong zoom when the asset set "
            "is static or repetitive, and gentle only when the source footage already moves.",
            "Keep a media-first TikTok news style: small source label, lower-safe subtitles, "
            "short scene holds, and no large persistent headline banner after the opening beat.",
            "Return only one valid JSON object matching the requested schema.",
        )
    )


def _user_prompt(inputs: EditPlannerInput) -> str:
    visual_lines = [f"{index}: {path}" for index, path in enumerate(inputs.visuals)]
    payload = {
        "article_title": inputs.article_title,
        "article_category": inputs.article_category,
        "source_name": inputs.source_name,
        "narration": inputs.narration,
        "voice_duration": inputs.voice_duration,
        "mode": _normalize_mode(inputs.mode),
        "current_options": inputs.current_options,
        "visuals": visual_lines,
        "reference_style_target": {
            "format": "vertical Vietnamese short-news video, TikTok/Reels pacing",
            "opening_layout": "top half real article media, bottom half green news panel",
            "headline": "large uppercase white condensed headline with subtle dark stroke/shadow",
            "palette": "serious green, white, black, and neutral gray; no neon colors",
            "branding": "generic NEWS/source/date labels only; avoid copying real channel identity",
            "motion": "fast but readable cuts, slow zoom or slide on still images",
        },
        "visual_style_rules": [
            "first 2-4 seconds should feel like an opening news card: top half uses the strongest real image/video, bottom half uses a green news panel with a large headline",
            "keep the headline short, bold, uppercase, and readable; do not let it cover faces, documents, police evidence, maps, or important article details",
            "alternate full-frame cover crops with fit-over-blur scenes so some shots fill the frame and some preserve the full image over a blurred background",
            "use strong zoom/slide for static images, maps, screenshots, or repeated visuals",
            "keep scene_cut_seconds around 2.2-3.2 for balanced news pacing; use faster cuts only for aggressive mode",
            "preserve readable screenshots/maps/product photos; do not crop away the main subject or text",
            "use real article/source media whenever possible; avoid cartoon, decorative, marketing, or unrelated AI-looking visuals",
            "after the opening card, keep overlays small and media-first: source/date label, lower-safe subtitles, and factual callouts only when useful",
        ],
        "schema_notes": {
            "style": sorted(_ALLOWED_STYLES),
            "visual_order": "zero-based indexes from the visual list only",
            "scene_cut_seconds": "number from 1.2 to 6.0",
            "zoom_intensity": sorted(_ALLOWED_ZOOM),
            "subtitle_position": sorted(_ALLOWED_SUBTITLE_POSITIONS),
            "callout_terms": "up to six short factual terms from the narration",
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _repair_plan(raw: RawEditPlan, inputs: EditPlannerInput) -> EditPlan:
    mode = _normalize_mode(inputs.mode)
    fallback = _mode_defaults(mode, len(inputs.visuals))
    style = raw.style if raw.style in _ALLOWED_STYLES else _rule_style(inputs)
    zoom = raw.zoom_intensity if raw.zoom_intensity in _ALLOWED_ZOOM else fallback["zoom"]
    subtitle_position = (
        raw.subtitle_position
        if raw.subtitle_position in _ALLOWED_SUBTITLE_POSITIONS
        else "lower_safe"
    )
    return EditPlan(
        enabled=bool(raw.enabled),
        style=style,
        visual_order=_repair_visual_order(raw.visual_order, len(inputs.visuals)),
        scene_cut_seconds=_clamp_float(
            raw.scene_cut_seconds,
            float(fallback["scene_cut"]),
            _MIN_SCENE_CUT_SECONDS,
            _MAX_SCENE_CUT_SECONDS,
        ),
        zoom_intensity=str(zoom),
        subtitle_position=subtitle_position,
        show_subtitles=bool(raw.show_subtitles),
        show_news_banner=bool(raw.show_news_banner),
        show_number_popups=bool(raw.show_number_popups),
        show_progress_bar=bool(raw.show_progress_bar),
        callout_terms=_clean_callouts(raw.callout_terms),
        rationale=str(raw.rationale or "").strip(),
    )


def _repair_visual_order(order: list[int], visual_count: int) -> list[int]:
    if visual_count <= 0:
        return []
    repaired: list[int] = []
    seen: set[int] = set()
    for index in order:
        if 0 <= index < visual_count and index not in seen:
            repaired.append(index)
            seen.add(index)
    for index in range(visual_count):
        if index not in seen:
            repaired.append(index)
    return repaired


def _mode_defaults(mode: str, visual_count: int) -> dict[str, object]:
    if mode == "safe":
        return {"scene_cut": 4.5, "zoom": "gentle"}
    if mode == "aggressive":
        return {"scene_cut": 1.8, "zoom": "strong"}
    return {
        "scene_cut": 2.8 if visual_count >= 4 else 3.5,
        "zoom": "strong",
    }


def _normalize_mode(value: object) -> str:
    normalized = str(value or "balanced").strip().lower()
    return normalized if normalized in _ALLOWED_MODES else "balanced"


def _rule_style(inputs: EditPlannerInput) -> str:
    folded = f"{inputs.article_title} {inputs.article_category} {inputs.narration}".lower()
    if any(
        token in folded
        for token in (
            "tai nan",
            "cháy",
            "chay",
            "khẩn",
            "khan",
            "tin nóng",
            "tin nong",
        )
    ):
        return "urgent"
    if any(
        token in folded
        for token in (
            "vì sao",
            "vi sao",
            "giải thích",
            "giai thich",
            "là gì",
            "la gi",
        )
    ):
        return "explainer"
    return "news_tiktok"


def _clean_callouts(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or len(text) > 40:
            continue
        key = text.lower()
        if key in seen:
            continue
        cleaned.append(text)
        seen.add(key)
        if len(cleaned) >= _MAX_CALLOUT_TERMS:
            break
    return cleaned


def _extract_simple_callouts(narration: str) -> list[str]:
    import re

    values = re.findall(
        r"\d[\d.,]*(?:\s?(?:%|ha|km2?|m2?|tỷ|tỉ|triệu|nghìn|năm))?",
        narration,
        re.IGNORECASE,
    )
    return _clean_callouts(values)


def _clamp_float(value: object, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return round(max(minimum, min(maximum, number)), 3)


def _style_to_preset(style: str) -> str:
    if style == "clean_editorial":
        return "clean_editorial"
    return "newsflow_viral_news"


__all__ = [
    "AIEditPlanner",
    "AIProvider",
    "EditPlan",
    "EditPlannerInput",
    "RawEditPlan",
    "RuleBasedEditPlanner",
    "VideoEditPlanner",
    "apply_edit_plan_to_options",
]
