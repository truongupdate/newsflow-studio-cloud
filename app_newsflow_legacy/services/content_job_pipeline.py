"""Content Job pipeline — orchestrates AI content production steps.

File: app/services/content_job_pipeline.py
Purpose: Run the ordered AI content production steps for a single Content Job,
    reporting per-step progress and checking for cancellation between steps.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from inspect import Parameter, signature
from itertools import pairwise
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app_newsflow_legacy.core.constants import (
    ContentJobStep,
    ScriptDuration,
    content_job_progress_for,
)
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.repositories.content_job_repository import ContentJobResult

logger = get_logger(__name__)


# --- Ports ---


class ScriptServicePort(Protocol):
    """Port for generating script variants from an article."""

    async def generate(
        self,
        article_id: int,
        *,
        duration: ScriptDuration,
        provider: str | None = None,
        custom_prompt: str | None = None,
    ) -> list[Any]:
        """Generate script variants and return them."""
        ...


class VisualServicePort(Protocol):
    """Port for selecting visuals for an article."""

    async def select(self, visuals: Any) -> list[Any]:
        """Select visuals and return them."""
        ...


class ArticleLookupPort(Protocol):
    """Port for looking up article details."""

    async def get(self, article_id: int) -> Any:
        """Return the article or None."""
        ...

class ContentSummaryServicePort(Protocol):
    """Port for AI-assisted article summarization."""

    async def summarize(
        self,
        *,
        title: str,
        content: str,
        category: str = "",
        language: str = "",
    ) -> Any:
        """Return an object exposing ``summary`` and optional ``keywords``."""
        ...

class AICompleterPort(Protocol):
    """Minimal structured-completion port used by the summarizer."""

    async def complete_json(self, system: str, user: str, schema: type[Any]) -> Any:
        """Return a schema-validated JSON completion."""
        ...

class ContentSummaryDraft(BaseModel):
    """Structured AI output for the Content Job SUMMARY step."""

    summary: str = ""
    keywords: list[str] = Field(default_factory=list)

class AIContentSummarizer:
    """AI-backed summary service for Content Jobs."""

    _SYSTEM = (
        "You summarize Vietnamese news articles for short-form video production. "
        "Return compact JSON only. The summary must be Vietnamese, factual, "
        "neutral, and 2-3 concise sentences, about 45-90 words. Cover the main "
        "event, who/where, important numbers/dates, and why it matters. Use only "
        "facts supported by the article or SOURCE ANCHORS; do not invent facts. "
        "Avoid generic summaries, vague filler, and unsupported interpretation. "
        "Keywords must be 6-10 concrete visual/search phrases tied to the main "
        "subject, location, people, organizations, or objects in the article. "
        "Avoid generic words like news, article, video, image, people, and content."
    )
    _MAX_CONTENT_CHARS = 6000

    def __init__(self, completer: AICompleterPort) -> None:
        self._completer = completer

    async def summarize(
        self,
        *,
        title: str,
        content: str,
        category: str = "",
        language: str = "",
    ) -> ContentSummaryDraft:
        """Summarize article text and derive visual-search keywords."""
        anchors = _source_anchors(title, content)
        anchor_block = ""
        if anchors:
            anchor_lines = "\n".join(f"- {anchor}" for anchor in anchors)
            anchor_block = (
                "SOURCE ANCHORS (keep these concrete facts when relevant):\n"
                f"{anchor_lines}\n\n"
            )
        user = (
            f"Title: {title}\n"
            f"Category: {category}\n"
            f"Language: {language}\n"
            "Return JSON with fields: summary (string) and keywords "
            "(6-10 concrete short strings).\n\n"
            f"{anchor_block}"
            f"Article content:\n{content[: self._MAX_CONTENT_CHARS]}"
        )
        result = await self._completer.complete_json(
            self._SYSTEM, user, ContentSummaryDraft
        )
        summary = " ".join(str(result.summary or "").split()).strip()
        keywords = _clean_keywords(getattr(result, "keywords", []) or [])
        return ContentSummaryDraft(summary=summary, keywords=keywords)


# --- Input/Output ---


@dataclass(frozen=True)
class ContentJobInput:
    """Input data for running a Content Job pipeline."""

    job_id: int
    article_id: int
    duration_type: str = "medium_30"
    template: str = "tiktok_news"
    selected_angle: dict[str, Any] | None = None


@dataclass
class StepTimeline:
    """Records the start/end time of each pipeline step."""

    entries: list[dict[str, str]] = field(default_factory=list)

    def start(self, step: ContentJobStep) -> None:
        """Record the start of a step."""
        self.entries.append({
            "step": step.value,
            "started_at": datetime.now(UTC).isoformat(),
            "ended_at": "",
        })

    def end(self) -> None:
        """Record the end of the current step."""
        if self.entries:
            self.entries[-1]["ended_at"] = datetime.now(UTC).isoformat()


_ANCHOR_NUMBER_RE = re.compile(
    r"(?<!\w)(?:\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d+(?:[.,]\d+)?%?)(?!\w)"
)
_ANCHOR_WORD_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)?", re.UNICODE)
_ANCHOR_STOPWORDS = {
    "anh",
    "article",
    "bao",
    "bai",
    "cac",
    "cho",
    "content",
    "cua",
    "dang",
    "day",
    "duoc",
    "image",
    "khi",
    "la",
    "mot",
    "nay",
    "news",
    "nhung",
    "noi",
    "sau",
    "the",
    "theo",
    "tin",
    "title",
    "trong",
    "video",
    "voi",
    "ve",
    "va",
    "và",
    "về",
    "của",
    "các",
    "đang",
    "được",
    "một",
    "này",
    "những",
    "nói",
}
_ENTITY_LOWER_WORDS = {
    "ban",
    "benh",
    "bo",
    "bệnh",
    "bộ",
    "chi",
    "cong",
    "công",
    "dan",
    "dân",
    "dai",
    "doan",
    "dong",
    "duong",
    "hang",
    "huyen",
    "hàng",
    "học",
    "hội",
    "huyện",
    "minh",
    "nha",
    "nhan",
    "nhà",
    "nhân",
    "nuoc",
    "nước",
    "phuong",
    "phố",
    "quan",
    "quận",
    "so",
    "sở",
    "tam",
    "thanh",
    "thi",
    "thành",
    "tinh",
    "trung",
    "trường",
    "tâm",
    "ty",
    "tỉnh",
    "uong",
    "viện",
    "xa",
    "xã",
    "ương",
}


def _source_anchors(title: str, content: str, *, max_anchors: int = 12) -> list[str]:
    """Extract concrete facts that the AI summary should preserve."""
    text = " ".join(part for part in (title, content[:2500]) if part).strip()
    anchors: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        clean = _clean_anchor(value)
        key = clean.casefold()
        if not clean or key in seen:
            return
        seen.add(key)
        anchors.append(clean)

    for value in _ANCHOR_NUMBER_RE.findall(text):
        add(value)
        if len(anchors) >= max_anchors:
            return anchors

    for phrase in _proper_phrases(text):
        add(phrase)
        if len(anchors) >= max_anchors:
            return anchors

    for term in _topical_terms(title, content):
        add(term)
        if len(anchors) >= max_anchors:
            return anchors

    return anchors


def _clean_anchor(value: str) -> str:
    """Normalize an anchor without changing its spelling."""
    return " ".join(value.strip(" \t\r\n-,:;.!?()[]{}\"'").split())


def _proper_phrases(text: str) -> list[str]:
    """Return likely names, locations, and organizations from article text."""
    phrases: list[str] = []
    for segment in re.split(r"[\r\n,.;:!?()\[\]{}]+", text):
        words = _ANCHOR_WORD_RE.findall(segment)
        index = 0
        while index < len(words):
            word = words[index]
            if not _starts_upper(word):
                index += 1
                continue

            phrase = [word]
            upper_count = 1
            next_index = index + 1
            while next_index < len(words) and len(phrase) < 6:
                candidate = words[next_index]
                if _starts_upper(candidate):
                    phrase.append(candidate)
                    upper_count += 1
                    next_index += 1
                    continue
                if candidate.casefold() in _ENTITY_LOWER_WORDS:
                    phrase.append(candidate)
                    next_index += 1
                    continue
                if (
                    next_index + 1 < len(words)
                    and _starts_upper(words[next_index + 1])
                ):
                    phrase.append(candidate)
                    next_index += 1
                    continue
                break

            if len(phrase) >= 2 and upper_count >= 1:
                phrases.append(" ".join(phrase))
            index = max(next_index, index + 1)
    return phrases


def _starts_upper(value: str) -> bool:
    """Return whether the first cased character is uppercase."""
    for char in value:
        if char.isalpha():
            return char.upper() == char and char.lower() != char
    return False


def _topical_terms(title: str, content: str, *, max_terms: int = 5) -> list[str]:
    """Extract short topical bigrams as a fallback when names are sparse."""
    text = " ".join(part for part in (title, content[:1200]) if part)
    words = [word.casefold() for word in _ANCHOR_WORD_RE.findall(text)]
    filtered = [
        word
        for word in words
        if len(word) >= 3 and not word.isdigit() and word not in _ANCHOR_STOPWORDS
    ]
    candidates = [
        f"{left} {right}"
        for left, right in pairwise(filtered)
        if left != right
    ]
    counts = Counter(candidates)
    ordered: list[str] = []
    seen: set[str] = set()
    for term in candidates:
        if term in seen:
            continue
        seen.add(term)
        ordered.append(term)
    positions = {term: index for index, term in enumerate(ordered)}
    ordered.sort(key=lambda term: (-counts[term], positions[term]))
    return ordered[:max_terms]


def _string_value(value: object) -> str:
    """Return a clean string for scalar article metadata."""
    if value is None:
        return ""
    enum_value = getattr(value, "value", None)
    if enum_value is not None:
        value = enum_value
    return str(value).strip()

def _clean_keywords(values: object) -> list[str]:
    """Normalize keyword-like values while preserving order."""
    if not isinstance(values, list | tuple | set):
        return []
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        clean = " ".join(str(value).split()).strip()
        key = clean.casefold()
        if not clean or key in seen:
            continue
        seen.add(key)
        output.append(clean)
        if len(output) >= 10:
            break
    return output

def _extract_article_image_urls(raw_images: object) -> list[str]:
    """Extract usable image URLs/paths from article image payloads."""
    if not isinstance(raw_images, list | tuple):
        return []
    urls: list[str] = []
    for entry in raw_images:
        if isinstance(entry, str) and entry.strip():
            urls.append(entry.strip())
            continue
        if isinstance(entry, dict):
            for key in ("url", "image", "src", "local_path", "path"):
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    urls.append(value.strip())
                    break
    return urls

def _fallback_summary(content: str) -> str | None:
    """Return the legacy content-truncation summary fallback."""
    return (content[:200] + "...") if content else None

def _visual_references(visuals: list[Any]) -> list[str]:
    """Extract renderable URL/path references from selected visuals."""
    references: list[str] = []
    for visual in visuals:
        if isinstance(visual, str) and visual.strip():
            references.append(visual.strip())
            continue
        for attr in ("local_path", "path", "url"):
            value = getattr(visual, attr, None)
            if isinstance(value, str) and value.strip():
                references.append(value.strip())
                break
    return references

def _selected_angle_prompt(selected_angle: dict[str, Any] | None) -> str | None:
    """Return compact script guidance from selected-angle metadata."""
    if not isinstance(selected_angle, dict) or not selected_angle:
        return None
    name = _string_value(selected_angle.get("name"))
    hook = _string_value(selected_angle.get("hook"))
    script_direction = _string_value(selected_angle.get("script_direction"))
    caption_direction = _string_value(selected_angle.get("caption_direction"))
    risk_notes = _string_value(selected_angle.get("risk_notes"))
    visual_keywords = _clean_keywords(selected_angle.get("visual_keywords") or [])
    parts = ["Use the selected editorial angle for this Content Job."]
    if name:
        parts.append(f"Angle: {name}.")
    if hook:
        parts.append(f"Suggested hook: {hook}.")
    if script_direction:
        parts.append(f"Script direction: {script_direction}")
    if visual_keywords:
        parts.append(f"Visual/search keywords: {', '.join(visual_keywords)}.")
    if caption_direction:
        parts.append(f"Caption direction: {caption_direction}")
    if risk_notes:
        parts.append(f"Risk notes: {risk_notes}")
    return " ".join(parts)[:1200]

def _selected_angle_keywords(selected_angle: dict[str, Any] | None) -> list[str]:
    """Return visual keywords from selected-angle metadata."""
    if not isinstance(selected_angle, dict):
        return []
    return _clean_keywords(selected_angle.get("visual_keywords") or [])

def _merge_keywords(primary: list[str] | None, extra: list[str]) -> list[str] | None:
    """Merge keyword lists while preserving order and avoiding duplicates."""
    merged = _clean_keywords(list(primary or []) + list(extra or []))
    return merged or primary

def _call_accepts_kwarg(callable_obj: Any, name: str) -> bool:
    """Return whether a callable accepts a keyword argument."""
    try:
        params = signature(callable_obj).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        param.kind == Parameter.VAR_KEYWORD for param in params.values()
    )

# --- Pipeline ---


class ContentJobPipeline:
    """Orchestrates the AI content production steps for a Content Job.

    Steps: Analyze → Summary → Script → Caption → Hashtags → Thumbnail Text
    → Gather Images → Save Result.

    The pipeline reuses existing services (ScriptService, VisualService) and
    optionally uses an AI summary service for content shortening and visual
    keywords, with deterministic fallbacks when AI is unavailable.
    """

    def __init__(
        self,
        *,
        script_service: ScriptServicePort | None = None,
        visual_service: VisualServicePort | None = None,
        article_lookup: ArticleLookupPort | None = None,
        summary_service: ContentSummaryServicePort | None = None,
    ) -> None:
        self._script_service = script_service
        self._visual_service = visual_service
        self._article_lookup = article_lookup
        self._summary_service = summary_service

    async def run(
        self,
        job: ContentJobInput,
        *,
        on_step: Callable[[ContentJobStep, float], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> ContentJobResult:
        """Run the full pipeline for a job.

        Args:
            job: The job input data.
            on_step: Callback invoked at each step with (step, progress).
            is_cancelled: Callback returning True if the job should stop.

        Returns:
            The completed :class:`ContentJobResult`.

        Raises:
            Exception: If any step fails (caller should mark the job FAILED).
        """
        timeline = StepTimeline()
        article_title = ""
        article_content = ""
        article_category = ""
        article_language = ""
        article_source_name = ""
        article_keywords: list[str] = []
        article_images: list[str] = []
        selected_angle_keywords = _selected_angle_keywords(job.selected_angle)
        selected_angle_prompt = _selected_angle_prompt(job.selected_angle)

        # Partial results accumulated across steps.
        summary: str | None = None
        script_text: str | None = None
        caption: str | None = None
        hashtags: list[str] | None = None
        keywords: list[str] | None = None
        thumbnail_text: str | None = None
        images: list[str] | None = None
        script_id: int | None = None

        def _report(step: ContentJobStep) -> None:
            progress = content_job_progress_for(step)
            if on_step:
                on_step(step, progress)

        def _check_cancel() -> bool:
            return is_cancelled() if is_cancelled else False

        # --- Step: ANALYZE ---
        timeline.start(ContentJobStep.ANALYZE)
        _report(ContentJobStep.ANALYZE)
        if self._article_lookup:
            article = await self._article_lookup.get(job.article_id)
            if article:
                article_title = getattr(article, "title", "") or ""
                article_content = getattr(article, "content", "") or ""
                article_category = _string_value(getattr(article, "category", ""))
                article_language = _string_value(getattr(article, "language", ""))
                source = getattr(article, "source", None)
                article_source_name = _string_value(getattr(source, "name", ""))
                article_keywords = _clean_keywords(getattr(article, "keywords", []) or [])
                article_images = _extract_article_image_urls(
                    getattr(article, "images", []) or []
                )
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: SUMMARY ---
        timeline.start(ContentJobStep.SUMMARY)
        _report(ContentJobStep.SUMMARY)
        if self._summary_service is not None and (article_title or article_content):
            try:
                summary_draft = await self._summary_service.summarize(
                    title=article_title,
                    content=article_content,
                    category=article_category,
                    language=article_language,
                )
                ai_summary = str(getattr(summary_draft, "summary", "") or "").strip()
                ai_keywords = _clean_keywords(
                    getattr(summary_draft, "keywords", []) or []
                )
                summary = ai_summary or _fallback_summary(article_content)
                if ai_keywords:
                    keywords = ai_keywords
            except Exception as exc:
                logger.warning(
                    "AI summary failed for job %d; using fallback: %s",
                    job.job_id,
                    exc,
                )
                summary = _fallback_summary(article_content)
        else:
            summary = _fallback_summary(article_content)
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: SCRIPT ---
        timeline.start(ContentJobStep.SCRIPT)
        _report(ContentJobStep.SCRIPT)
        variants: list[Any] = []
        if self._script_service:
            duration = ScriptDuration(job.duration_type)
            variants = await self._generate_script_variants(
                job.article_id,
                duration=duration,
                custom_prompt=selected_angle_prompt,
            )
        if variants:
            first = variants[0]
            script_text = (
                getattr(first, "body", None)
                or getattr(first, "script", None)
                or str(first)
            )
            script_id = getattr(first, "id", None)
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: CAPTION ---
        timeline.start(ContentJobStep.CAPTION)
        _report(ContentJobStep.CAPTION)
        if variants:
            first = variants[0]
            caption = getattr(first, "caption", None) or ""
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: HASHTAGS ---
        timeline.start(ContentJobStep.HASHTAGS)
        _report(ContentJobStep.HASHTAGS)
        if variants:
            first = variants[0]
            hashtags = list(getattr(first, "hashtags", []) or [])
            script_keywords = _clean_keywords(getattr(first, "keywords", []) or [])
            if script_keywords:
                keywords = _merge_keywords(script_keywords, selected_angle_keywords)
        elif selected_angle_keywords:
            keywords = selected_angle_keywords
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: THUMBNAIL_TEXT ---
        timeline.start(ContentJobStep.THUMBNAIL_TEXT)
        _report(ContentJobStep.THUMBNAIL_TEXT)
        if variants:
            first = variants[0]
            thumbnail_text = getattr(first, "title", None) or article_title
        else:
            thumbnail_text = article_title
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: GATHER_IMAGES ---
        timeline.start(ContentJobStep.GATHER_IMAGES)
        _report(ContentJobStep.GATHER_IMAGES)
        if self._visual_service:
            try:
                from app_newsflow_legacy.services.visual_service import ArticleVisuals

                visuals_input = ArticleVisuals(
                    article_id=job.article_id,
                    title=article_title,
                    category=article_category,
                    keywords=keywords or selected_angle_keywords or article_keywords,
                    image_urls=article_images,
                    content=article_content,
                    language=article_language,
                    source_name=article_source_name,
                )
                selected = await self._select_visuals(visuals_input)
                images = _visual_references(selected) or article_images[:5]
            except Exception as exc:
                logger.warning("Visual selection failed for job %d: %s", job.job_id, exc)
                images = article_images[:5]
        else:
            images = article_images[:5]
        timeline.end()

        if _check_cancel():
            return self._partial_result(
                summary, script_text, caption, hashtags, keywords,
                thumbnail_text, images, timeline, script_id,
            )

        # --- Step: SAVE_RESULT ---
        timeline.start(ContentJobStep.SAVE_RESULT)
        _report(ContentJobStep.SAVE_RESULT)
        timeline.end()

        # Report DONE.
        _report(ContentJobStep.DONE)

        return ContentJobResult(
            summary=summary,
            script_text=script_text,
            caption=caption,
            hashtags=hashtags,
            keywords=keywords,
            thumbnail_text=thumbnail_text,
            images=images,
            timeline=timeline.entries,
            script_id=script_id,
        )

    async def _select_visuals(self, visuals_input: Any) -> list[Any]:
        """Select visuals, preferring AI-assisted web search when available."""
        if self._visual_service is None:
            return []
        search_web_ai = getattr(self._visual_service, "search_web_ai", None)
        if callable(search_web_ai):
            try:
                selected = await search_web_ai(visuals_input)
                if selected:
                    return list(selected)
            except Exception as exc:
                logger.warning("AI/web visual search failed, using default select: %s", exc)
        return list(await self._visual_service.select(visuals_input))

    async def _generate_script_variants(
        self,
        article_id: int,
        *,
        duration: ScriptDuration,
        custom_prompt: str | None,
    ) -> list[Any]:
        """Call the script service with selected-angle guidance when supported."""
        if self._script_service is None:
            return []
        kwargs: dict[str, Any] = {"duration": duration}
        generate = self._script_service.generate
        if custom_prompt and _call_accepts_kwarg(generate, "custom_prompt"):
            kwargs["custom_prompt"] = custom_prompt
        return list(await generate(article_id, **kwargs))

    @staticmethod
    def _partial_result(
        summary: str | None,
        script_text: str | None,
        caption: str | None,
        hashtags: list[str] | None,
        keywords: list[str] | None,
        thumbnail_text: str | None,
        images: list[str] | None,
        timeline: StepTimeline,
        script_id: int | None,
    ) -> ContentJobResult:
        """Build a partial result from whatever steps completed before cancel."""
        return ContentJobResult(
            summary=summary,
            script_text=script_text,
            caption=caption,
            hashtags=hashtags,
            keywords=keywords,
            thumbnail_text=thumbnail_text,
            images=images,
            timeline=timeline.entries,
            script_id=script_id,
        )
