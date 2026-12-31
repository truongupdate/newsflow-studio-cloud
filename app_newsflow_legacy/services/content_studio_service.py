"""Content Studio service (Requirement 19).

File: app/services/content_studio_service.py
Purpose: Orchestrate the article → script → assets authoring flow that powers the
    Content Studio page. It lists articles eligible for video production, drives
    :class:`~app.services.script_service.ScriptService` to generate A/B script
    variants via a chosen AI provider, selects visuals through
    :class:`~app.services.visual_service.VisualService`, and persists a draft
    :class:`~app.database.models.video.Video` linking the article, the chosen
    script, the selected visuals, and a template — making it available to the
    Video Studio queue.

Design:
    Depends only on typed ports (Protocols) so it is fully unit-testable without
    a database. The AI provider used for scripting is resolved from the injected
    :class:`~app.services.providers.ai_provider.ProviderRegistry` (multi-model,
    Req 18), so the operator's provider choice in the UI flows through here.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-01
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import (
    SCRIPT_DURATION_SECONDS,
    SCRIPT_WORD_RANGES,
    ArticleStatus,
    AssetOrigin,
    ScriptDuration,
)
from app_newsflow_legacy.core.exceptions import ScriptError, VisualError
from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text
from app_newsflow_legacy.services.providers.ai_provider import ProviderRegistry
from app_newsflow_legacy.services.script_service import ScriptResult, ScriptService, tokenize_words
from app_newsflow_legacy.services.visual_service import ArticleVisuals, SelectedVisual, VisualService

logger = get_logger(__name__)

__all__ = [
    "BatchDraftCreationOutcome",
    "BatchScriptGenerationOutcome",
    "BatchVisualFetchOutcome",
    "ContentStudioService",
    "EligibleArticle",
    "ScriptVariant",
]

@dataclass(frozen=True)
class EligibleArticle:
    """A flat, UI-ready projection of an article eligible for video production.

    Attributes:
        id: The article primary key.
        title: Article headline.
        source_name: Originating outlet name.
        category: Article category value.
        language: Detected language code.
        viral_score: Viral score, if scored.
        status: Pipeline status value.
    """

    id: int
    title: str
    source_name: str
    category: str
    language: str
    viral_score: float | None
    status: str
    #: Persisted scripting state for the article: ``"scripted"`` when at least
    #: one script row exists, ``"none"`` when none has been generated yet, or
    #: ``"unknown"`` when not computed. The UI may override with ``"failed"``
    #: for a row whose most recent batch generation errored.
    script_status: str = "unknown"
    #: Persisted visual asset state for the article: ``"ready"`` when at least
    #: one usable visual asset exists, ``"none"`` when no visual asset exists,
    #: or ``"unknown"`` when the asset relationship was not loaded.
    visual_status: str = "unknown"


@dataclass(frozen=True)
class ScriptVariant:
    """A UI-ready projection of one generated script variant.

    Attributes:
        version: 1-based variant index.
        duration_type: Length preset value.
        hook: Opening line.
        body: Main narration.
        ending: Closing line.
        title: Suggested video title.
        caption: Suggested caption.
        hashtags: Suggested hashtags.
        keywords: SEO keywords.
        word_count: Total narration word count.
        estimated_duration: Estimated narration duration in seconds.
        narration: Concatenated hook + body + ending.
    """

    version: int
    duration_type: str
    hook: str
    body: str
    ending: str
    title: str
    caption: str
    hashtags: list[str]
    keywords: list[str]
    word_count: int
    estimated_duration: float
    narration: str
    quality_score: float

@dataclass
class BatchScriptGenerationOutcome:
    completed_article_ids: list[int]
    failed_article_ids: list[int]
    skipped_article_ids: list[int]
    errors: list[str]
    variants_by_article: dict[int, list[ScriptVariant]]

@dataclass
class BatchVisualFetchOutcome:
    completed_article_ids: list[int]
    failed_article_ids: list[int]
    skipped_article_ids: list[int]
    errors: list[str]
    visuals_by_article: dict[int, list[SelectedVisual]]

@dataclass
class BatchDraftCreationOutcome:
    completed_article_ids: list[int]
    failed_article_ids: list[int]
    skipped_article_ids: list[int]
    errors: list[str]
    video_ids_by_article: dict[int, int]


# --- Ports -------------------------------------------------------------------


class ArticleReadPort(Protocol):
    """Read port for eligible articles (satisfied by ``ArticleRepository``)."""

    async def list_feed(
        self,
        *,
        status: ArticleStatus | None = ...,
        limit: int | None = ...,
    ) -> list[Any]:
        """List articles (source/assets eagerly loaded) filtered by status."""
        ...

    async def get_detailed(self, article_id: int) -> Any | None:
        """Return a single article with source/assets loaded."""
        ...


class ScriptReadPort(Protocol):
    """Read port for persisted scripts (satisfied by ``ScriptRepository``)."""

    async def list_for_article(self, article_id: int) -> list[Any]:
        """List scripts for an article ordered by version."""
        ...

    async def article_ids_with_scripts(
        self, article_ids: list[int]
    ) -> set[int]:
        """Return the subset of ``article_ids`` that already have a script.

        Optional fast path used to badge the article list without loading
        every article's scripts individually. Implementations may omit it;
        callers fall back to per-article lookups.
        """
        ...


class VideoWritePort(Protocol):
    """Write port for draft videos (satisfied by ``VideoRepository``)."""

    async def create(self, **fields: Any) -> Any:
        """Persist a video row and return it."""
        ...


class _SelectedScriptProvider:
    """AIProvider adapter that uses the selected script provider only."""

    def __init__(self, registry: ProviderRegistry, preferred_name: str | None) -> None:
        self._registry = registry
        self._preferred_name = preferred_name

    async def complete_json(self, system: str, user: str, schema: type[Any]) -> Any:
        name = self._provider_name()
        try:
            return await self._registry.resolve(name).complete_json(system, user, schema)
        except Exception as exc:
            logger.warning(
                "AI provider %s failed during scripting: %s",
                name or "primary",
                redact_sensitive_text(exc),
            )
            raise

    def _provider_name(self) -> str | None:
        return self._preferred_name or None

# --- Service -----------------------------------------------------------------


class ContentStudioService:
    """Drive article → script → assets authoring and draft creation (Req 19)."""

    #: Shared UI/service ceiling for batch concurrency (thread count / Số luồng).
    BATCH_CONCURRENCY_MAX = 16

    def __init__(
        self,
        *,
        article_store: ArticleReadPort,
        registry: ProviderRegistry,
        visual_service: VisualService,
        video_store: VideoWritePort,
        script_store: ScriptReadPort | None = None,
        ai_model: str = "unknown",
    ) -> None:
        """Initialize the service.

        Args:
            article_store: Read port for eligible articles.
            registry: AI provider registry; scripting resolves the selected
                provider without falling through to another model.
            visual_service: Visual selection/generation service.
            video_store: Write port for persisting draft videos.
            script_store: Optional read port to look up a persisted script id
                after generation (needed to link the draft video to a script
                row). When omitted, draft creation requires an explicit id.
            ai_model: Identifier recorded with generated scripts.
        """
        self._articles = article_store
        self._registry = registry
        self._visuals = visual_service
        self._videos = video_store
        self._scripts = script_store
        self._ai_model = ai_model

    async def list_eligible_articles(
        self, *, limit: int | None = None
    ) -> list[EligibleArticle]:
        """List latest News Feed articles for video production (Req 19.1).

        Args:
            limit: Optional maximum number of feed rows.

        Returns:
            UI-ready :class:`EligibleArticle` projections, newest first.
        """
        seen: set[int] = set()
        results: list[EligibleArticle] = []
        for article in await self._articles.list_feed(status=None, limit=limit):
            article_id = int(getattr(article, "id", 0) or 0)
            if article_id in seen or article_id <= 0:
                continue
            seen.add(article_id)
            results.append(_project_article(article))
        await self._attach_script_status(results)
        return results

    async def _attach_script_status(
        self, articles: list[EligibleArticle]
    ) -> None:
        """Annotate each article with its persisted scripting state.

        Sets :attr:`EligibleArticle.script_status` to ``"scripted"`` when the
        article already has at least one script row, otherwise ``"none"``. The
        field is left as ``"unknown"`` when no script store is wired or the
        lookup fails, so the UI simply omits the badge instead of guessing.
        """
        if self._scripts is None or not articles:
            return
        ids = [a.id for a in articles if a.id > 0]
        if not ids:
            return
        scripted: set[int] | None = None
        bulk = getattr(self._scripts, "article_ids_with_scripts", None)
        if callable(bulk):
            try:
                scripted = set(await bulk(ids))
            except Exception as exc:  # pragma: no cover - defensive: DB hiccup
                logger.warning(
                    "Could not load script status in bulk: %s",
                    redact_sensitive_text(exc),
                )
                scripted = None
        if scripted is None:
            scripted = set()
            for article_id in ids:
                try:
                    rows = await self._scripts.list_for_article(article_id)
                except Exception as exc:  # pragma: no cover - defensive: DB hiccup
                    logger.warning(
                        "Could not load scripts for article %s: %s",
                        article_id,
                        redact_sensitive_text(exc),
                    )
                    return
                if rows:
                    scripted.add(article_id)
        for index, article in enumerate(articles):
            if article.id <= 0:
                continue
            status = "scripted" if article.id in scripted else "none"
            articles[index] = replace(article, script_status=status)

    async def get_article_detail(self, article_id: int) -> Any | None:
        """Return the full article detail including content and images.

        Args:
            article_id: The article primary key.

        Returns:
            The article object with content, images, etc. or None if not found.
        """
        article = await self._articles.get_detailed(article_id)
        return _studio_article_detail(article) if article is not None else None

    @staticmethod
    def _unique_article_ids(article_ids: list[int]) -> list[int]:
        """Return positive article ids once, preserving input order."""
        ids: list[int] = []
        seen: set[int] = set()
        for raw_id in article_ids:
            try:
                article_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if article_id <= 0 or article_id in seen:
                continue
            ids.append(article_id)
            seen.add(article_id)
        return ids

    @staticmethod
    def _batch_limit(max_concurrent: int) -> int:
        """Clamp batch concurrency to the shared 1..BATCH_CONCURRENCY_MAX range."""
        return max(1, min(ContentStudioService.BATCH_CONCURRENCY_MAX, int(max_concurrent or 1)))

    @staticmethod
    def _normalize_visual_mode(mode: str) -> str:
        """Normalize the image source selector used by batch operations."""
        normalized = str(mode or "article").strip().lower()
        if normalized in {"article", "ai", "ddgs"}:
            return normalized
        raise ScriptError(f"Unknown visual mode: {mode}")

    async def _fetch_visuals_by_mode(
        self, *, article_id: int, mode: str
    ) -> list[SelectedVisual]:
        """Fetch visuals for one article through a named source mode."""
        normalized = self._normalize_visual_mode(mode)
        if normalized == "ai":
            return await self.search_ai_visuals(article_id=article_id)
        if normalized == "ddgs":
            return await self.search_ddgs_visuals(article_id=article_id)
        return await self.fetch_article_visuals(article_id=article_id)

    async def _existing_visuals(self, article_id: int) -> list[SelectedVisual]:
        """Return the article's already-persisted visual assets as visuals.

        Used so a batch draft accumulates onto (instead of wiping) images the
        operator previously fetched via DDGS/AI in the Content Studio — those
        are persisted as article assets, and a ``replace=True`` draft would
        otherwise delete them.
        """
        article = await self._articles.get_detailed(article_id)
        if article is None:
            return []
        raw_assets = getattr(article, "assets", None) or []
        if not isinstance(raw_assets, list | tuple):
            return []
        visuals: list[SelectedVisual] = []
        for asset in raw_assets:
            media_type = str(getattr(asset, "type", "image") or "image").lower()
            if media_type not in {"image", "video"}:
                continue
            url = getattr(asset, "url", None)
            local_path = getattr(asset, "local_path", None)
            if not (isinstance(url, str) and url.strip()) and not (
                isinstance(local_path, str) and local_path.strip()
            ):
                continue
            origin = getattr(asset, "origin", AssetOrigin.ARTICLE)
            if not isinstance(origin, AssetOrigin):
                try:
                    origin = AssetOrigin(str(origin))
                except ValueError:
                    origin = AssetOrigin.ARTICLE
            visuals.append(
                SelectedVisual(
                    origin=origin,
                    type=media_type,
                    url=url if isinstance(url, str) and url.strip() else None,
                    local_path=local_path
                    if isinstance(local_path, str) and local_path.strip()
                    else None,
                )
            )
        return visuals

    @staticmethod
    def _merge_visuals(*groups: list[SelectedVisual]) -> list[SelectedVisual]:
        """Union visuals across groups, de-duplicating by url/local_path."""
        merged: list[SelectedVisual] = []
        seen: set[str] = set()
        for group in groups:
            for visual in group:
                key = (
                    (getattr(visual, "url", None) or "").strip()
                    or (getattr(visual, "local_path", None) or "").strip()
                )
                if not key or key in seen:
                    continue
                seen.add(key)
                merged.append(visual)
        return merged

    async def generate_scripts(
        self,
        *,
        article_id: int,
        duration: ScriptDuration,
        provider_name: str | None = None,
        n: int = 3,
        target_seconds: int | None = None,
    ) -> list[ScriptVariant]:
        """Generate at least ``n`` distinct script variants for an article.

        Resolves the chosen AI provider from the registry (or the primary when
        ``provider_name`` is None) and runs :class:`ScriptService`, which
        persists the variants via its store.

        Args:
            article_id: The source article id.
            duration: The target script length preset.
            provider_name: Optional provider key (e.g. ``"gemini"``); defaults
                to the registry's primary provider.
            n: Minimum number of variants to produce.
            target_seconds: Optional exact target duration in seconds, used for
                custom-length scripts.

        Returns:
            UI-ready :class:`ScriptVariant` projections.

        Raises:
            ScriptError: If the article is missing or generation fails.
        """
        article, results = await self._generate_script_results(
            article_id=article_id,
            duration=duration,
            provider_name=provider_name,
            n=n,
            target_seconds=target_seconds,
        )
        await self._persist_script_results(
            int(getattr(article, 'id', article_id) or article_id),
            results,
            replace_existing=False,
        )
        return [_project_variant(r) for r in results]

    async def generate_scripts_for_articles(
        self,
        article_ids: list[int],
        *,
        duration: ScriptDuration,
        provider_name: str | None = None,
        n: int = 3,
        target_seconds: int | None = None,
        max_concurrent: int = 2,
    ) -> BatchScriptGenerationOutcome:
        """Generate replacement script variants for many articles concurrently."""
        ids: list[int] = []
        seen: set[int] = set()
        for raw_id in article_ids:
            try:
                article_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if article_id <= 0 or article_id in seen:
                continue
            ids.append(article_id)
            seen.add(article_id)

        outcome = BatchScriptGenerationOutcome(
            completed_article_ids=[],
            failed_article_ids=[],
            skipped_article_ids=[],
            errors=[],
            variants_by_article={},
        )
        if not ids:
            return outcome

        limit = self._batch_limit(max_concurrent)
        semaphore = asyncio.Semaphore(limit)

        async def _run_one(article_id: int) -> tuple[int, list[ScriptVariant] | None, str | None]:
            async with semaphore:
                try:
                    article, results = await self._generate_script_results(
                        article_id=article_id,
                        duration=duration,
                        provider_name=provider_name,
                        n=n,
                        target_seconds=target_seconds,
                    )
                    resolved_id = int(getattr(article, 'id', article_id) or article_id)
                    await self._persist_script_results(
                        resolved_id,
                        results,
                        replace_existing=True,
                    )
                    return resolved_id, [_project_variant(r) for r in results], None
                except Exception as exc:
                    message = redact_sensitive_text(exc)
                    logger.warning(
                        "Batch script generation failed for article %s: %s",
                        article_id,
                        message,
                    )
                    return article_id, None, message

        results = await asyncio.gather(*(_run_one(article_id) for article_id in ids))
        for article_id, variants, error in results:
            if variants is None:
                outcome.failed_article_ids.append(article_id)
                if error:
                    outcome.errors.append(f'Article {article_id}: {error}')
                continue
            outcome.completed_article_ids.append(article_id)
            outcome.variants_by_article[article_id] = variants
        return outcome

    async def list_script_variants(self, *, article_id: int) -> list[ScriptVariant]:
        """Return persisted script variants for an article, ordered by version."""
        if article_id <= 0 or self._scripts is None:
            return []
        scripts = await self._scripts.list_for_article(article_id)
        return [_project_script_variant(script) for script in scripts]

    async def _generate_script_results(
        self,
        *,
        article_id: int,
        duration: ScriptDuration,
        provider_name: str | None,
        n: int,
        target_seconds: int | None,
    ) -> tuple[Any, list[ScriptResult]]:
        article = await self._articles.get_detailed(article_id)
        if article is None:
            raise ScriptError(f'Article {article_id} not found.')
        script_article = _script_article_input(article)
        provider = _SelectedScriptProvider(self._registry, provider_name)
        service = ScriptService(provider, None, ai_model=self._ai_model)
        try:
            results = await service.generate(
                script_article,
                duration,
                n=n,
                target_seconds=target_seconds,
            )
        except ScriptError as exc:
            if not self._should_use_rule_based_fallback(exc):
                raise
            logger.warning(
                "Falling back to a rule-based script for article %s: %s",
                article_id,
                redact_sensitive_text(exc),
            )
            results = self._rule_based_script_results(
                script_article,
                duration,
                n=n,
                target_seconds=target_seconds,
            )
        return article, results

    @staticmethod
    def _is_no_provider_error(exc: ScriptError) -> bool:
        message = str(exc).lower()
        return "no ai providers" in message

    @classmethod
    def _should_use_rule_based_fallback(cls, exc: ScriptError) -> bool:
        """Decide whether a script failure should degrade to a rule-based draft.

        Two failure modes are recoverable so the operator still gets a usable
        script instead of an empty result:

        - No AI provider is configured at all ("no ai providers").
        - A provider responded but its drafts never satisfied the content
          constraints (word band / schema / verbatim guard) across all retries
          ("could not produce a valid variant").

        A genuine provider/connection failure ("AI provider failed during
        scripting") is NOT recovered here: it must surface so the operator can
        fix credentials or connectivity rather than silently shipping a
        templated script.
        """
        message = str(exc).lower()
        # A genuine provider/connection failure must surface visibly; only the
        # "no providers" / "no valid variant" cases fall back to a rule-based
        # script.
        return "no ai providers" in message or "could not produce a valid variant" in message

    def _rule_based_script_results(
        self,
        article: Any,
        duration: ScriptDuration,
        *,
        n: int,
        target_seconds: int | None,
    ) -> list[ScriptResult]:
        title = str(getattr(article, "title", "") or "Tin moi").strip() or "Tin moi"
        content = str(getattr(article, "content", "") or "").strip()
        language = str(getattr(article, "language", "") or "vi").strip() or "vi"
        keywords = self._fallback_keywords(article)
        _low, high = self._fallback_word_range(duration, target_seconds)
        body_words = max(12, high - 18)
        body = self._fallback_body(
            content or title,
            body_words,
        )

        results: list[ScriptResult] = []
        for version in range(1, max(1, n) + 1):
            hook = self._fallback_hook(title, language, version)
            ending = self._fallback_ending(language, version)
            narration = f"{hook} {body} {ending}".strip()
            word_count = len(tokenize_words(narration))
            results.append(
                ScriptResult(
                    duration_type=duration,
                    hook=hook,
                    body=body,
                    ending=ending,
                    title=title[:60],
                    caption=self._fallback_caption(title, keywords),
                    hashtags=self._fallback_hashtags(keywords),
                    keywords=keywords,
                    language=language,
                    word_count=word_count,
                    estimated_duration=round(word_count / 2.5, 1) if word_count else 0.0,
                    version=version,
                    quality_score=4.0,
                )
            )
        return results

    @staticmethod
    def _fallback_word_range(
        duration: ScriptDuration, target_seconds: int | None
    ) -> tuple[int, int]:
        if duration == ScriptDuration.CUSTOM and target_seconds:
            target_words = max(20, int(target_seconds * 2.5))
            low = max(20, int(target_words * 0.9 + 0.999999))
            high = max(low + 5, int(target_words * 1.1))
            return low, high
        return SCRIPT_WORD_RANGES.get(duration, SCRIPT_WORD_RANGES[ScriptDuration.SHORT_15])

    @staticmethod
    def _fallback_body(text: str, max_words: int) -> str:
        words = text.split()
        if len(words) <= max_words:
            return " ".join(words)
        return " ".join(words[:max_words]).rstrip(" ,.;:") + "..."

    @staticmethod
    def _fallback_hook(title: str, language: str, version: int) -> str:
        if language.lower().startswith("vi"):
            prefixes = ("Cap nhat nhanh", "Diem dang chu y", "Tin moi")
        else:
            prefixes = ("Quick update", "Key point", "News update")
        return f"{prefixes[(version - 1) % len(prefixes)]}: {title}"

    @staticmethod
    def _fallback_ending(language: str, version: int) -> str:
        if language.lower().startswith("vi"):
            endings = (
                "Theo doi de cap nhat dien bien tiep theo.",
                "Day la nhung diem chinh can chu y.",
                "Chung toi se tiep tuc cap nhat khi co thong tin moi.",
            )
        else:
            endings = (
                "Follow for the next update.",
                "These are the key points to watch.",
                "We will keep tracking the story as it develops.",
            )
        return endings[(version - 1) % len(endings)]

    @staticmethod
    def _fallback_caption(title: str, keywords: list[str]) -> str:
        tags = " ".join(f"#{keyword.replace(' ', '')}" for keyword in keywords[:3])
        return f"{title} {tags}".strip()

    @staticmethod
    def _fallback_keywords(article: Any) -> list[str]:
        raw_keywords = getattr(article, "keywords", []) or []
        keywords: list[str] = []
        for raw in raw_keywords:
            text = str(raw or "").strip().lower()
            if text and text not in keywords:
                keywords.append(text)
        for fallback in ("tin tuc", "cap nhat", "video", "news", "vietnam"):
            if fallback not in keywords:
                keywords.append(fallback)
        return keywords[:8]

    @staticmethod
    def _fallback_hashtags(keywords: list[str]) -> list[str]:
        tags: list[str] = []
        for keyword in keywords:
            tag = "#" + "".join(ch for ch in keyword.title() if ch.isalnum())
            if len(tag) > 1 and tag not in tags:
                tags.append(tag)
        defaults = [
            "#TinTuc",
            "#CapNhat",
            "#News",
            "#Video",
            "#Shorts",
            "#TikTokNews",
            "#VietNam",
            "#XuHuong",
            "#NewsFlow",
            "#DailyNews",
        ]
        for tag in defaults:
            if tag not in tags:
                tags.append(tag)
            if len(tags) >= 10:
                break
        return tags[:10]

    async def _persist_script_results(
        self,
        article_id: int,
        results: list[ScriptResult],
        *,
        replace_existing: bool,
    ) -> None:
        if self._scripts is None:
            return
        rows = [self._script_fields(article_id, result) for result in results]
        if replace_existing:
            replace = getattr(self._scripts, 'replace_for_article', None)
            if callable(replace):
                await replace(article_id, rows)
                return
            await self._replace_script_results_fallback(article_id, rows)
            return
        for fields in rows:
            await self._scripts.create(**fields)

    async def _replace_script_results_fallback(
        self, article_id: int, rows: list[dict[str, Any]]
    ) -> None:
        existing = await self._scripts.list_for_article(article_id)
        by_version: dict[int, list[Any]] = {}
        for script in existing:
            version = int(getattr(script, 'version', 0) or 0)
            if version > 0:
                by_version.setdefault(version, []).append(script)
        update = getattr(self._scripts, 'update', None)
        for fields in rows:
            version = int(fields.get('version', 0) or 0)
            matched = by_version.get(version, [])
            if matched and callable(update):
                for script in matched:
                    script_id = int(getattr(script, 'id', 0) or 0)
                    if script_id > 0:
                        await update(script_id, **fields)
                continue
            await self._scripts.create(**fields)

    def _script_fields(self, article_id: int, result: ScriptResult) -> dict[str, Any]:
        return {
            'article_id': article_id,
            'duration_type': result.duration_type.value,
            'hook': result.hook,
            'body': result.body,
            'ending': result.ending,
            'title': result.title,
            'caption': result.caption,
            'hashtags': result.hashtags,
            'keywords': result.keywords,
            'version': result.version,
            'ai_model': self._ai_model,
            'word_count': result.word_count,
            'estimated_duration': result.estimated_duration,
            'quality_score': result.quality_score,
        }

    async def fetch_visuals(self, *, article_id: int) -> list[SelectedVisual]:
        """Select visuals for an article via the priority pipeline (Req 19.4).

        Args:
            article_id: The source article id.

        Returns:
            The selected visuals (always non-empty when a stock fallback exists).

        Raises:
            ScriptError: If the article is missing.
        """
        return await self.fetch_article_visuals(article_id=article_id)

    async def fetch_article_visuals(self, *, article_id: int) -> list[SelectedVisual]:
        """Select only images/videos embedded in the source article."""
        article = await self._articles.get_detailed(article_id)
        if article is None:
            raise ScriptError(f"Article {article_id} not found.")
        visuals = _article_visuals(article)
        return await self._visuals.select_article(visuals)

    async def fetch_web_visuals(self, *, article_id: int) -> list[SelectedVisual]:
        """Select matching real-world visuals from the article/web (Req 19.4).

        Uses the article's own images (and embedded video), with a local stock
        fallback — but never generates an AI image. Backs the "fetch matching
        images from the web" action.

        Args:
            article_id: The source article id.

        Returns:
            The selected visuals (always non-empty when a stock fallback exists).

        Raises:
            ScriptError: If the article is missing.
        """
        return await self.fetch_article_visuals(article_id=article_id)

    async def search_ddgs_visuals(self, *, article_id: int) -> list[SelectedVisual]:
        """Find matching real images with direct DDGS web image search."""
        article = await self._articles.get_detailed(article_id)
        if article is None:
            raise ScriptError(f"Article {article_id} not found.")
        visuals = _article_visuals(article)
        return await self._visuals.search_ddgs(visuals)

    async def clear_visuals(self, *, article_id: int) -> int:
        """Delete all persisted visual assets for an article.

        This backs the Content Studio "clear all images" action. It removes
        selected/generated/search assets from the article asset store, but does
        not mutate the source article's own ``images`` field.
        """
        if article_id <= 0:
            raise ScriptError("A valid article is required to clear visuals.")
        return await self._visuals.clear_selection(article_id)

    async def search_ai_visuals(self, *, article_id: int) -> list[SelectedVisual]:
        """Find matching real images on the web using AI (Req 19.4).

        Uses AI to derive optimized image-search phrases from the article, then
        fetches real, matching photos from the web image-search backend. Falls
        back to local stock only when search is unavailable. Backs the "find
        matching images with AI" action.

        Args:
            article_id: The source article id.

        Returns:
            The selected visuals (always non-empty when a stock fallback exists).

        Raises:
            ScriptError: If the article is missing.
        """
        article = await self._articles.get_detailed(article_id)
        if article is None:
            raise ScriptError(f"Article {article_id} not found.")
        visuals = _article_visuals(article)
        return await self._visuals.search_web_ai(visuals)

    async def fetch_visuals_for_articles(
        self,
        article_ids: list[int],
        *,
        mode: str = "article",
        max_concurrent: int = 2,
    ) -> BatchVisualFetchOutcome:
        """Fetch and persist visuals for many articles with isolated results."""
        ids = self._unique_article_ids(article_ids)
        outcome = BatchVisualFetchOutcome(
            completed_article_ids=[],
            failed_article_ids=[],
            skipped_article_ids=[],
            errors=[],
            visuals_by_article={},
        )
        if not ids:
            return outcome

        normalized_mode = self._normalize_visual_mode(mode)
        semaphore = asyncio.Semaphore(self._batch_limit(max_concurrent))

        async def _run_one(
            article_id: int,
        ) -> tuple[int, list[SelectedVisual] | None, str | None]:
            async with semaphore:
                try:
                    visuals = await self._fetch_visuals_by_mode(
                        article_id=article_id,
                        mode=normalized_mode,
                    )
                    return article_id, visuals, None
                except Exception as exc:
                    logger.warning(
                        "Batch visual fetch failed for article %s: %s",
                        article_id,
                        exc,
                    )
                    return article_id, None, str(exc)

        results = await asyncio.gather(*(_run_one(article_id) for article_id in ids))
        for article_id, visuals, error in results:
            if visuals is None:
                outcome.failed_article_ids.append(article_id)
                if error:
                    outcome.errors.append(f"Article {article_id}: {error}")
                continue
            outcome.completed_article_ids.append(article_id)
            outcome.visuals_by_article[article_id] = visuals
        return outcome

    async def create_drafts_for_articles(
        self,
        article_ids: list[int],
        *,
        template: str,
        script_version: int = 1,
        visual_mode: str = "article",
        target_seconds: int | None = None,
        max_concurrent: int = 2,
    ) -> BatchDraftCreationOutcome:
        """Create video drafts for many articles with per-article assets/scripts."""
        ids = self._unique_article_ids(article_ids)
        outcome = BatchDraftCreationOutcome(
            completed_article_ids=[],
            failed_article_ids=[],
            skipped_article_ids=[],
            errors=[],
            video_ids_by_article={},
        )
        if not ids:
            return outcome
        if not template:
            raise ScriptError("A draft requires a template.")

        normalized_mode = self._normalize_visual_mode(visual_mode)
        version = max(1, int(script_version or 1))
        semaphore = asyncio.Semaphore(self._batch_limit(max_concurrent))

        async def _run_one(article_id: int) -> tuple[int, int | None, str | None]:
            async with semaphore:
                try:
                    # Capture images the operator already fetched (DDGS/AI) so a
                    # ``replace=True`` draft does not wipe them, then union with
                    # the freshly fetched mode.
                    existing = await self._existing_visuals(article_id)
                    fetched: list[SelectedVisual] = []
                    try:
                        fetched = await self._fetch_visuals_by_mode(
                            article_id=article_id,
                            mode=normalized_mode,
                        )
                    except VisualError as exc:
                        logger.warning(
                            "Batch draft creation found no visuals for article %s "
                            "in %s mode; draft will use render fallback backgrounds: %s",
                            article_id,
                            normalized_mode,
                            exc,
                        )
                    visuals = self._merge_visuals(existing, fetched)
                    try:
                        video_id = await self.create_draft(
                            article_id=article_id,
                            script_version=version,
                            template=template,
                            visuals=visuals or None,
                            target_seconds=target_seconds,
                        )
                    except ScriptError as exc:
                        if "No script version" not in str(exc):
                            raise
                        video_id = await self.create_draft_from_source(
                            article_id=article_id,
                            template=template,
                            target_seconds=target_seconds,
                        )
                    return article_id, video_id, None
                except Exception as exc:
                    logger.warning(
                        "Batch draft creation failed for article %s: %s",
                        article_id,
                        exc,
                    )
                    return article_id, None, str(exc)

        results = await asyncio.gather(*(_run_one(article_id) for article_id in ids))
        for article_id, video_id, error in results:
            if video_id is None:
                outcome.failed_article_ids.append(article_id)
                if error:
                    outcome.errors.append(f"Article {article_id}: {error}")
                continue
            outcome.completed_article_ids.append(article_id)
            outcome.video_ids_by_article[article_id] = video_id
        return outcome

    async def create_draft(
        self,
        *,
        article_id: int,
        script_version: int,
        script_id: int | None = None,
        template: str,
        visuals: list[SelectedVisual] | None = None,
        images: list[str] | None = None,
        target_seconds: int | None = None,
    ) -> int:
        """Persist a draft video linking article, script, visuals, and template.

        The chosen script is usually identified by its 1-based
        ``script_version`` and resolved to the persisted script row via the
        script store. Content Job handoff can pass ``script_id`` to pin the
        exact generated row when an article has older scripts with the same
        version number. The visuals are persisted as article assets by
        :meth:`fetch_visuals` (via the visual service's store), so here we only
        create the video row.

        Args:
            article_id: The source article id.
            script_version: The chosen script's 1-based variant index.
            script_id: Optional exact persisted script id to use for handoff.
            template: The chosen template value.
            visuals: Optional already-selected visuals (recorded for context).
            images: Optional list of image URLs/paths (e.g. the DDGS/AI matches
                gathered by the Content Job pipeline during handoff). They are
                persisted as WEB-origin article assets so the Video Studio
                preview and render pipeline can resolve the same images. Used
                only when ``visuals`` is not provided.
            target_seconds: Optional exact video duration selected by the operator.

        Returns:
            The created draft video's id.

        Raises:
            ScriptError: If required references are missing or unresolved.
        """
        if article_id <= 0 or script_version <= 0:
            raise ScriptError("A draft requires a valid article and script.")
        if not template:
            raise ScriptError("A draft requires a template.")
        if visuals is not None and not visuals:
            raise ScriptError("A draft requires at least one visual asset.")

        if not visuals and images:
            # Handoff path: the pipeline already searched DDGS/AI and produced a
            # list of image URLs. Promote them to selected visuals so they are
            # persisted as article assets (otherwise only the article's own
            # images would survive into Video Studio).
            visuals = _visuals_from_image_refs(images)

        if visuals:
            await self._visuals.persist_selection(article_id, visuals, replace=True)

        script = (
            await self._resolve_script_by_id(article_id, script_id)
            if script_id is not None
            else await self._resolve_script(article_id, script_version)
        )
        script_id = int(getattr(script, "id", 0) or 0)
        duration_sec = _target_seconds_for_script(script, target_seconds)
        video_fields: dict[str, Any] = {
            "article_id": article_id,
            "script_id": script_id,
            "template": template,
        }
        if duration_sec is not None:
            video_fields["duration_sec"] = duration_sec
        video = await self._videos.create(**video_fields)
        video_id = int(getattr(video, "id", 0) or 0)
        logger.info(
            "Created draft video %s (article=%s, script=%s, template=%s)",
            video_id,
            article_id,
            script_id,
            template,
        )
        return video_id

    async def create_draft_from_source(
        self,
        *,
        article_id: int,
        template: str,
        target_seconds: int | None = None,
    ) -> int:
        """Create a draft using the original article text (no AI script).

        Fallback used when the operator hasn't generated/selected any script
        variant: a script row is built straight from the source article's
        title + content so a video can still be produced from the raw article.

        Args:
            article_id: The source article id.
            template: The chosen template value.
            target_seconds: Optional exact video duration selected by the operator.

        Returns:
            The created draft video's id.

        Raises:
            ScriptError: If the article is missing, has no usable text, or no
                script store is configured.
        """
        if article_id <= 0:
            raise ScriptError("A draft requires a valid article.")
        if not template:
            raise ScriptError("A draft requires a template.")
        if self._scripts is None:
            raise ScriptError(
                "Cannot create a draft without a script store configured."
            )

        article = await self._articles.get_detailed(article_id)
        if article is None:
            raise ScriptError(f"Article {article_id} not found.")

        title = str(getattr(article, "title", "") or "").strip()
        content = str(getattr(article, "content", "") or "").strip()
        if not content and not title:
            raise ScriptError("The source article has no text to use.")

        source = getattr(article, "source", None)
        source_name = str(getattr(source, "name", "") or "").strip()
        ending = (
            f"Nguồn: {source_name}" if source_name else "Theo bài báo gốc"
        )
        body = content or title
        word_count = len(f"{title} {body} {ending}".split())
        # Determine the next 1-based version so the source script doesn't clash
        # with any previously generated variants for this article.
        existing = await self._scripts.list_for_article(article_id)
        next_version = max(
            (int(getattr(s, "version", 0) or 0) for s in existing),
            default=0,
        ) + 1

        created = await self._scripts.create(
            article_id=article_id,
            duration_type=ScriptDuration.AUTO.value,
            hook=title or body[:80],
            body=body,
            ending=ending,
            title=title[:60] or "Bài báo gốc",
            caption=title,
            hashtags=[],
            keywords=[],
            version=next_version,
            ai_model="source-article",
            word_count=word_count,
            estimated_duration=round(word_count / 2.5, 1) if word_count else 0.0,
        )
        script_id = int(getattr(created, "id", 0) or 0)
        video_fields: dict[str, Any] = {
            "article_id": article_id,
            "script_id": script_id,
            "template": template,
        }
        duration_sec = _positive_seconds(target_seconds)
        if duration_sec is not None:
            video_fields["duration_sec"] = duration_sec
        video = await self._videos.create(**video_fields)
        video_id = int(getattr(video, "id", 0) or 0)
        logger.info(
            "Created draft video %s from source article (article=%s, script=%s).",
            video_id,
            article_id,
            script_id,
        )
        return video_id

    async def _resolve_script(self, article_id: int, version: int) -> Any:
        """Resolve a persisted script row from the article + variant version.

        Args:
            article_id: The owning article id.
            version: The 1-based script variant index.

        Returns:
            The persisted script row.

        Raises:
            ScriptError: If no script store is configured or the version is not
                found among the article's scripts.
        """
        if self._scripts is None:
            raise ScriptError(
                "Cannot resolve a script without a script store configured."
            )
        scripts = await self._scripts.list_for_article(article_id)
        for script in scripts:
            if int(getattr(script, "version", 0) or 0) == version:
                return script
        raise ScriptError(
            f"No script version {version} found for article {article_id}."
        )

    async def _resolve_script_by_id(self, article_id: int, script_id: int) -> Any:
        """Resolve a persisted script row by exact id for a specific article."""
        if self._scripts is None:
            raise ScriptError(
                "Cannot resolve a script without a script store configured."
            )
        scripts = await self._scripts.list_for_article(article_id)
        for script in scripts:
            if int(getattr(script, "id", 0) or 0) == int(script_id):
                return script
        raise ScriptError(f"Script {script_id} was not found for article {article_id}.")

    async def _resolve_script_id(self, article_id: int, version: int) -> int:
        """Resolve a persisted script id from the article + variant version."""
        script = await self._resolve_script(article_id, version)
        return int(getattr(script, "id", 0) or 0)

    def _script_create_port(self) -> Any:
        """Return a store object for ScriptService, or None when unavailable."""
        return self._scripts


# --- Projection helpers ------------------------------------------------------


def _positive_seconds(value: int | float | str | None) -> float | None:
    """Return a positive seconds value or None when the input is unusable."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None

def _target_seconds_for_script(script: Any, explicit: int | None = None) -> float | None:
    """Return exact video seconds from UI input or the script duration preset."""
    explicit_seconds = _positive_seconds(explicit)
    if explicit_seconds is not None:
        return explicit_seconds
    raw_duration = getattr(script, "duration_type", None)
    raw_value = getattr(raw_duration, "value", raw_duration)
    try:
        duration = ScriptDuration(str(raw_value))
    except ValueError:
        return None
    seconds = SCRIPT_DURATION_SECONDS.get(duration)
    return float(seconds) if seconds is not None else None

def _has_usable_visual_asset(asset: Any) -> bool:
    """Return whether an asset row can be used as a Studio visual."""
    target = getattr(asset, "local_path", None) or getattr(asset, "url", None)
    if not isinstance(target, str) or not target.strip():
        return False
    media_type = str(getattr(asset, "type", "image") or "image").strip().lower()
    return media_type in {"image", "video"}


def _visual_status_from_article(article: Any) -> str:
    """Project loaded article assets into a compact visual status."""
    assets = getattr(article, "assets", None)
    if assets is None:
        return "unknown"
    try:
        return "ready" if any(_has_usable_visual_asset(asset) for asset in assets) else "none"
    except TypeError:
        return "unknown"
def _project_article(article: Any) -> EligibleArticle:
    """Project an article row into an :class:`EligibleArticle`."""
    source = getattr(article, "source", None)
    status = getattr(article, "status", None)
    return EligibleArticle(
        id=int(getattr(article, "id", 0) or 0),
        title=str(getattr(article, "title", "") or ""),
        source_name=str(getattr(source, "name", "") or ""),
        category=str(getattr(article, "category", "") or ""),
        language=str(getattr(article, "language", "") or ""),
        viral_score=getattr(article, "viral_score", None),
        status=str(getattr(status, "value", status) or ""),
        visual_status=_visual_status_from_article(article),
    )


def _project_variant(result: ScriptResult) -> ScriptVariant:
    """Project a :class:`ScriptResult` into a UI-ready :class:`ScriptVariant`."""
    return ScriptVariant(
        version=result.version,
        duration_type=result.duration_type.value,
        hook=result.hook,
        body=result.body,
        ending=result.ending,
        title=result.title,
        caption=result.caption,
        hashtags=list(result.hashtags),
        keywords=list(result.keywords),
        word_count=result.word_count,
        estimated_duration=result.estimated_duration,
        narration=result.narration,
        quality_score=result.quality_score,
    )


def _project_script_variant(script: Any) -> ScriptVariant:
    """Project a persisted script row into a UI-ready variant."""
    duration = getattr(script, "duration_type", "")
    duration_value = getattr(duration, "value", duration)
    hook = str(getattr(script, "hook", "") or "")
    body = str(getattr(script, "body", "") or "")
    ending = str(getattr(script, "ending", "") or "")
    narration = " ".join(part for part in (hook, body, ending) if part).strip()
    hashtags = getattr(script, "hashtags", []) or []
    keywords = getattr(script, "keywords", []) or []
    return ScriptVariant(
        version=int(getattr(script, "version", 0) or 0),
        duration_type=str(duration_value or ""),
        hook=hook,
        body=body,
        ending=ending,
        title=str(getattr(script, "title", "") or ""),
        caption=str(getattr(script, "caption", "") or ""),
        hashtags=[str(tag) for tag in hashtags] if isinstance(hashtags, list) else [],
        keywords=[str(keyword) for keyword in keywords] if isinstance(keywords, list) else [],
        word_count=int(getattr(script, "word_count", 0) or 0),
        estimated_duration=float(getattr(script, "estimated_duration", 0.0) or 0.0),
        narration=narration,
        quality_score=float(getattr(script, "quality_score", 0.0) or 0.0),
    )

def _visuals_from_image_refs(images: list[str]) -> list[SelectedVisual]:
    """Build WEB-origin selected visuals from a list of image URLs/paths.

    Used on the Content Job handoff path: the pipeline already searched DDGS/AI
    and produced plain image references (URLs), which we promote to
    :class:`SelectedVisual` objects so they get persisted as article assets and
    reach the Video Studio preview/render. Remote URLs are stored as ``url`` and
    local filesystem paths as ``local_path``; duplicates are dropped.
    """
    visuals: list[SelectedVisual] = []
    seen: set[str] = set()
    for entry in images:
        ref = str(entry or "").strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        is_remote = ref.lower().startswith(("http://", "https://"))
        visuals.append(
            SelectedVisual(
                origin=AssetOrigin.WEB,
                type="image",
                url=ref if is_remote else None,
                local_path=None if is_remote else ref,
            )
        )
    return visuals


def _coalesce_article_text(article: Any, *names: str) -> str:
    """Return the first non-empty text field from an article-like object."""
    for name in names:
        value = getattr(article, name, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _article_content_text(article: Any) -> str:
    """Return body text, falling back to summary for RSS-only rows."""
    return _coalesce_article_text(article, "content", "summary")


def _article_image_refs(article: Any) -> list[str]:
    """Collect usable article image refs from JSON fields, assets, and blocks."""
    refs: list[str] = []
    seen: set[str] = set()

    def add(candidate: object) -> None:
        if isinstance(candidate, str):
            ref = candidate.strip()
        elif isinstance(candidate, dict):
            raw = candidate.get("url") or candidate.get("src") or candidate.get("local_path")
            ref = raw.strip() if isinstance(raw, str) else ""
        else:
            ref = ""
        if not ref or ref.startswith("data:") or ref in seen:
            return
        seen.add(ref)
        refs.append(ref)

    raw_images = getattr(article, "images", None)
    if isinstance(raw_images, list | tuple):
        for entry in raw_images:
            add(entry)

    for asset in getattr(article, "assets", []) or []:
        add(getattr(asset, "url", None) or getattr(asset, "local_path", None))

    raw_blocks = getattr(article, "content_blocks", None)
    if isinstance(raw_blocks, list | tuple):
        for block in raw_blocks:
            if not isinstance(block, dict):
                continue
            if str(block.get("type", "")).lower() in {"image", "video"}:
                add(block)
    return refs


def _article_video_refs(article: Any) -> list[str]:
    """Collect scraped article video clip refs from ``video`` assets.

    Only ``type="video"`` assets are returned (image assets are excluded) so the
    Content Studio video section shows exactly the editorial clips crawled from
    the source article.
    """
    refs: list[str] = []
    seen: set[str] = set()
    for asset in getattr(article, "assets", []) or []:
        media_type = str(getattr(asset, "type", "image") or "image")
        media_type = str(getattr(media_type, "value", media_type)).lower()
        if media_type != "video":
            continue
        raw = getattr(asset, "url", None) or getattr(asset, "local_path", None)
        if not isinstance(raw, str):
            continue
        ref = raw.strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        refs.append(ref)
    return refs


def _studio_article_detail(article: Any) -> SimpleNamespace:
    """Project raw articles into the detail shape Content Studio previews."""
    return SimpleNamespace(
        id=int(getattr(article, "id", 0) or 0),
        title=_coalesce_article_text(article, "title"),
        content=_article_content_text(article),
        summary=_coalesce_article_text(article, "summary"),
        images=_article_image_refs(article),
        video_urls=_article_video_refs(article),
        assets=list(getattr(article, "assets", []) or []),
        content_blocks=list(getattr(article, "content_blocks", []) or []),
    )


def _script_article_input(article: Any) -> SimpleNamespace:
    """Return the article shape ScriptService needs, with summary fallback."""
    return SimpleNamespace(
        id=int(getattr(article, "id", 0) or 0),
        title=_coalesce_article_text(article, "title") or "Tin moi",
        content=_article_content_text(article),
        language=str(getattr(article, "language", "") or ""),
        keywords=list(getattr(article, "keywords", []) or []),
    )


def _article_visuals(article: Any) -> ArticleVisuals:
    """Build :class:`ArticleVisuals` inputs from an article row."""
    keywords = getattr(article, "keywords", None)
    keyword_list = [str(k) for k in keywords] if isinstance(keywords, list) else []
    source = getattr(article, "source", None)
    return ArticleVisuals(
        article_id=int(getattr(article, "id", 0) or 0),
        title=str(getattr(article, "title", "") or ""),
        category=str(getattr(article, "category", "") or ""),
        keywords=keyword_list,
        image_urls=_article_image_refs(article),
        content=_article_content_text(article),
        language=str(getattr(article, "language", "") or ""),
        source_name=str(getattr(source, "name", "") or ""),
    )
