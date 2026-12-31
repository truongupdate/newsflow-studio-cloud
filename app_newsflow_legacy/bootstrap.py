"""Application composition root.

File: app/bootstrap.py
Purpose: Wire the data layer (database, repositories) and services into the
    desktop UI. ``main.py`` builds a bare :class:`~app.ui.main_window.MainWindow`
    with only a theme; this module turns that shell into a working app by opening
    the SQLite database, running migrations, constructing repositories and
    services, and injecting them into the pages so their buttons (Refresh, Crawl
    Now, Open Selected, Refresh Accounts, Save, ...) actually do something.

Why this exists:
    The pages are intentionally serviceless at construction (placeholder-friendly
    for tests and early bring-up). Their actions stay disabled until a store or
    service is attached via the page's ``set_store``/``set_service(s)`` method.
    The composition root below performs that attachment, connects cross-page
    navigation (selecting a video opens the Renderer), and shows toast feedback.

Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.database import AppDatabase
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from app_newsflow_legacy.core.config import AIConfig, AppConfig, load_config
from app_newsflow_legacy.core.constants import (
    DEFAULT_AUTO_GENERATE,
    DEFAULT_CONTENT_DURATION,
    DEFAULT_IMAGE_SOURCE,
    SETTINGS_KEY_AI_9ROUTER_BASE_URL,
    SETTINGS_KEY_AI_9ROUTER_KEY,
    SETTINGS_KEY_AI_9ROUTER_MODEL,
    SETTINGS_KEY_AI_GEMINI_KEY,
    SETTINGS_KEY_AI_GEMINI_MODEL,
    SETTINGS_KEY_AI_OLLAMA_BASE_URL,
    SETTINGS_KEY_AI_OLLAMA_ENABLED,
    SETTINGS_KEY_AI_OLLAMA_MODEL,
    SETTINGS_KEY_AI_OPENAI_KEY,
    SETTINGS_KEY_AI_OPENAI_MODEL,
    SETTINGS_KEY_AI_PROVIDER,
    SETTINGS_KEY_AI_ROUTER_BASE_URL,
    SETTINGS_KEY_AI_ROUTER_KEY,
    SETTINGS_KEY_AI_ROUTER_MODEL,
    SETTINGS_KEY_AI_TEMPERATURE,
    SETTINGS_KEY_AUTO_GENERATE,
    SETTINGS_KEY_DEFAULT_DURATION,
    SETTINGS_KEY_IMAGE_SOURCE,
    SETTINGS_KEY_LANGUAGE,
    SETTINGS_KEY_THEME,
    THEME_DARK,
    THEME_LIGHT,
    theme_overrides_key,
)
from app_newsflow_legacy.core.exceptions import AIProviderError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.core.settings import SettingsManager
from app_newsflow_legacy.database.engine import create_async_db_engine
from app_newsflow_legacy.database.migrator import upgrade_to_head
from app_newsflow_legacy.database.session import SessionManager
from app_newsflow_legacy.repositories import (
    ArticleAssetRepository,
    ArticleRepository,
    LogRepository,
    NewsSourceRepository,
    ScriptRepository,
    TikTokAccountRepository,
    TikTokScheduledPostRepository,
    TikTokUploadHistoryRepository,
    TikTokUploadQueueRepository,
    TikTokVideoRepository,
    VideoRepository,
)
from app_newsflow_legacy.repositories.content_job_repository import ContentJobRepository
from app_newsflow_legacy.services.autonomous_video_workflow import AutonomousVideoWorkflowService
from app_newsflow_legacy.services.content_job_pipeline import (
    AIContentSummarizer,
    ContentJobPipeline,
)
from app_newsflow_legacy.services.content_job_service import ContentJobService
from app_newsflow_legacy.services.content_studio_service import ContentStudioService
from app_newsflow_legacy.services.crawler_service import CrawlerService
from app_newsflow_legacy.services.dashboard_service import DashboardService
from app_newsflow_legacy.services.extraction_service import (
    ExtractionService,
    create_playwright_fetcher,
)
from app_newsflow_legacy.services.extraction_stage import ArticleExtractionStage
from app_newsflow_legacy.services.job_queue import QueueManager
from app_newsflow_legacy.services.news_feed_service import NewsFeedService
from app_newsflow_legacy.services.news_feed_settings import NewsFeedSettingsManager
from app_newsflow_legacy.services.providers.ai_provider import (
    AIProvider,
    ProviderRegistry,
    UnconfiguredProvider,
    build_ai_registry,
)
from app_newsflow_legacy.services.render_backend import (
    MoviePyRenderBackend,
    resolve_moviepy_video_encoder,
)
from app_newsflow_legacy.services.render_service import RenderService
from app_newsflow_legacy.services.script_service import ScriptService
from app_newsflow_legacy.services.tiktok_auth import TikTokAuthService
from app_newsflow_legacy.services.tiktok_queue import TikTokQueueService
from app_newsflow_legacy.services.tiktok_runner import TikTokLockManager, TikTokUploadRunner
from app_newsflow_legacy.services.tiktok_scheduler import TikTokSchedulerService
from app_newsflow_legacy.services.tiktok_service import TikTokService
from app_newsflow_legacy.services.video_downloader import (
    VideoDownloaderFacade,
)
from app_newsflow_legacy.services.video_downloader import (
    build_facade as build_video_downloader_facade,
)
from app_newsflow_legacy.services.video_pipeline_service import VideoPipelineService
from app_newsflow_legacy.services.video_quality_reviewer import AIFrameVideoReviewer
from app_newsflow_legacy.services.vietnamese_tn import VietnameseTextNormalizer
from app_newsflow_legacy.services.visual_service import ArticleVisuals, VisualService
from app_newsflow_legacy.services.voice_catalog import (
    filter_allowed_model_paths,
    filter_allowed_voice_ids,
)
from app_newsflow_legacy.ui.main_window import MainWindow
from app_newsflow_legacy.ui.pages.dashboard import DashboardPage
from app_newsflow_legacy.ui.pages.facebook_manager import FacebookManagerPage
from app_newsflow_legacy.ui.pages.logs import LogsPage
from app_newsflow_legacy.ui.pages.news_feed import NewsFeedPage
from app_newsflow_legacy.ui.pages.settings import SettingsPage
from app_newsflow_legacy.ui.pages.studio import StudioPage
from app_newsflow_legacy.ui.pages.theme_editor import ThemeEditorPage
from app_newsflow_legacy.ui.pages.tiktok_manager import TikTokManagerPage
from app_newsflow_legacy.ui.pages.video_downloader import VideoDownloaderPage
from app_newsflow_legacy.ui.pages.video_studio import VideoStudioPage
from app_newsflow_legacy.ui.pages.youtube_manager import YouTubeManagerPage
from app_newsflow_legacy.ui.widgets.toast import ToastManager
from app_newsflow_legacy.ui.windows.navigation import NAV_ITEMS

logger = get_logger(__name__)

# Nav index of the unified Video Studio page (replaces the former Renderer).
_VIDEO_STUDIO_INDEX = next((item.index for item in NAV_ITEMS if item.key == "video_studio"), 3)

# Nav index of TikTok Manager for Video Studio's "Upload to TikTok" handoff.
_TIKTOK_MANAGER_INDEX = next((item.index for item in NAV_ITEMS if item.key == "tiktok_manager"), 4)

# Nav index of the unified Studio page (AI Rewrite + Content Studio tabs).
_STUDIO_INDEX = next((item.index for item in NAV_ITEMS if item.key == "studio"), 2)


@dataclass
class AppContext:
    """Live runtime context: the data layer kept alive for the app's lifetime.

    Holding these references prevents the engine/session manager and services
    from being garbage-collected while the window is open, and gives
    :meth:`dispose` a handle to release them on exit. Service/repository fields
    are ``None`` when the data layer failed to initialize, in which case
    :attr:`db_connected` is ``False`` and the UI runs in a degraded state.
    """

    config: AppConfig
    db_connected: bool = False
    db: AppDatabase | None = None
    session_manager: SessionManager | None = None
    settings_manager: SettingsManager | None = None
    article_repository: ArticleRepository | None = None
    video_repository: VideoRepository | None = None
    log_repository: LogRepository | None = None
    job_queue_manager: QueueManager | None = None
    news_source_repository: NewsSourceRepository | None = None
    crawler_service: CrawlerService | None = None
    extraction_service: ExtractionService | None = None
    extraction_stage: ArticleExtractionStage | None = None
    feed_service: NewsFeedService | None = None
    feed_settings_manager: NewsFeedSettingsManager | None = None
    script_repository: ScriptRepository | None = None
    script_service: ScriptService | None = None
    ai_registry: ProviderRegistry | None = None
    visual_service: VisualService | None = None
    content_job_pipeline: ContentJobPipeline | None = None
    render_service: RenderService | None = None
    voice_service: Any | None = None
    pipeline_service: VideoPipelineService | None = None
    content_studio_service: ContentStudioService | None = None
    content_job_service: ContentJobService | None = None
    autonomous_workflow_service: AutonomousVideoWorkflowService | None = None
    dashboard_service: DashboardService | None = None
    tiktok_account_repository: TikTokAccountRepository | None = None
    tiktok_scheduled_repository: TikTokScheduledPostRepository | None = None
    tiktok_history_repository: TikTokUploadHistoryRepository | None = None
    tiktok_queue_repository: TikTokUploadQueueRepository | None = None
    tiktok_video_repository: TikTokVideoRepository | None = None
    tiktok_auth_service: TikTokAuthService | None = None
    tiktok_service: TikTokService | None = None
    tiktok_queue_service: TikTokQueueService | None = None
    tiktok_scheduler_service: TikTokSchedulerService | None = None
    tiktok_lock_manager: TikTokLockManager | None = None
    tiktok_upload_runner: TikTokUploadRunner | None = None
    video_downloader_facade: VideoDownloaderFacade | None = None
    _disposables: list[object] = field(default_factory=list)

    def dispose(self) -> None:
        """Release the database engine and any async clients (best effort).

        Called from ``main``'s ``finally`` on application exit. Each disposable
        is closed on a throwaway event loop; failures are logged and never
        propagate so shutdown always completes.
        """

        async def _close_all() -> None:
            if self.session_manager is not None:
                await self.session_manager.dispose()
            for disposable in self._disposables:
                aclose = getattr(disposable, "aclose", None)
                if aclose is not None:
                    await aclose()

        if self.session_manager is None and not self._disposables:
            return
        try:
            asyncio.run(_close_all())
        except Exception as exc:  # pragma: no cover - best-effort cleanup
            logger.warning("Error during shutdown cleanup: %s", exc)
        # Stop the multi-platform downloader queue last so any final progress
        # writes have flushed through their session before the engine closes.
        if self.video_downloader_facade is not None:
            try:
                self.video_downloader_facade.shutdown()
            except Exception as exc:  # pragma: no cover - best-effort
                logger.warning("Failed to shut down downloader queue: %s", exc)


class _ContentJobArticleLookup:
    """Adapter exposing the article lookup contract expected by ContentJobPipeline."""

    def __init__(self, article_store: Any) -> None:
        self._article_store = article_store

    async def get(self, article_id: int) -> Any:
        getter = getattr(self._article_store, "get_detailed", None)
        if callable(getter):
            return await getter(article_id)
        return await self._article_store.get(article_id)


class _ContentJobScriptAdapter:
    """Adapter from ContentJobPipeline's article-id API to ScriptService."""

    def __init__(self, script_service: ScriptService, article_lookup: Any) -> None:
        self._script_service = script_service
        self._article_lookup = article_lookup

    async def generate(
        self,
        article_id: int,
        *,
        duration: Any,
        provider: str | None = None,
    ) -> list[Any]:
        article = await self._article_lookup.get(article_id)
        if article is None:
            return []
        return await self._script_service.generate(article, duration)


class _AIProviderAvailability:
    """Provider availability check for ContentJobService lifecycle guards."""

    def __init__(self, registry: ProviderRegistry | None) -> None:
        self._registry = registry

    def has_provider(self) -> bool:
        return self._registry is not None and bool(self._registry.names)


def build_app_context(config: AppConfig | None = None) -> AppContext:
    """Open the database, migrate it, and construct shared services.

    Initialization failures (e.g. the database can't be opened or migrated) are
    caught and reported through a degraded :class:`AppContext` with
    ``db_connected=False`` so the application can still launch.

    Args:
        config: Optional pre-loaded configuration. Loaded from defaults/env when
            omitted.

    Returns:
        A populated :class:`AppContext`.
    """
    cfg = config or load_config()

    try:
        db_path = Path(cfg.db_path)
        # Bring the schema up to date before opening the app engine so the very
        # first query (lazy page load) sees the expected tables.
        upgrade_to_head(db_path)

        # NullPool: each background worker runs its coroutine on its own
        # short-lived event loop (``asyncio.run`` in the worker thread). A pooled
        # connection would be bound to a loop that has already closed, raising on
        # reuse; NullPool opens a fresh connection per operation instead.
        engine = create_async_db_engine(db_path, poolclass=NullPool)
        session_manager = SessionManager(engine)
        factory = session_manager.session_factory

        job_queue_manager = QueueManager(factory)
        article_repository = ArticleRepository(factory)
        video_repository = VideoRepository(factory)
        tiktok_account_repository = TikTokAccountRepository(factory)
        tiktok_scheduled_repository = TikTokScheduledPostRepository(factory)
        tiktok_history_repository = TikTokUploadHistoryRepository(factory)
        tiktok_queue_repository = TikTokUploadQueueRepository(factory)
        tiktok_video_repository = TikTokVideoRepository(factory)
        news_source_repository = NewsSourceRepository(factory)
        settings_manager = SettingsManager(session_manager)
        tiktok_auth_service = TikTokAuthService()
        tiktok_service = TikTokService()
        tiktok_queue_service = TikTokQueueService(
            queue_repo=tiktok_queue_repository,
            account_repo=tiktok_account_repository,
            history_repo=tiktok_history_repository,
            tiktok_service=tiktok_service,
            video_repo=tiktok_video_repository,
        )
        tiktok_scheduler_service = TikTokSchedulerService(
            scheduled_repo=tiktok_scheduled_repository,
            queue_service=tiktok_queue_service,
        )
        tiktok_lock_manager = TikTokLockManager.from_session_factory(factory)
        tiktok_upload_runner = TikTokUploadRunner(
            queue_service=tiktok_queue_service,
            lock_manager=tiktok_lock_manager,
        )
        context = AppContext(
            config=cfg,
            db_connected=True,
            db=AppDatabase(),
            session_manager=session_manager,
            settings_manager=settings_manager,
            article_repository=article_repository,
            video_repository=video_repository,
            log_repository=LogRepository(factory),
            job_queue_manager=job_queue_manager,
            news_source_repository=news_source_repository,
            tiktok_account_repository=tiktok_account_repository,
            tiktok_scheduled_repository=tiktok_scheduled_repository,
            tiktok_history_repository=tiktok_history_repository,
            tiktok_queue_repository=tiktok_queue_repository,
            tiktok_video_repository=tiktok_video_repository,
            tiktok_auth_service=tiktok_auth_service,
            tiktok_service=tiktok_service,
            tiktok_queue_service=tiktok_queue_service,
            tiktok_scheduler_service=tiktok_scheduler_service,
            tiktok_lock_manager=tiktok_lock_manager,
            tiktok_upload_runner=tiktok_upload_runner,
        )
        context.dashboard_service = DashboardService(
            article_repository,
            video_repository,
            tiktok_history_repository,
        )
        context.crawler_service = CrawlerService(
            article_store=article_repository,
            source_store=news_source_repository,
        )
        # Full-article extraction runs as a distinct stage after crawling
        # (NEW â†' EXTRACTED): fetch the original HTML and extract content,
        # images, and metadata instead of relying on the RSS summary.
        article_asset_repository = ArticleAssetRepository(factory)
        # JavaScript-rendered pages (e.g. Dan Tri dt360/PhotoStory/e-magazine)
        # return an empty shell over HTTP. A headless-browser fallback renders
        # them so their body text and gallery images are crawled in full. It is
        # only invoked when static extraction yields nothing, so the common fast
        # path is unaffected. Build it best-effort: if Playwright is unavailable,
        # extraction still works for the static majority of articles.
        try:
            js_fetcher = create_playwright_fetcher()
        except Exception:  # pragma: no cover - optional dependency/runtime
            js_fetcher = None
        context.extraction_service = ExtractionService(
            asset_store=article_asset_repository,
            quality_threshold=cfg.quality_threshold,
            js_fetcher=js_fetcher,
        )
        context.extraction_stage = ArticleExtractionStage(
            extraction_service=context.extraction_service,
            article_store=article_repository,
            concurrency=cfg.extraction_concurrency,
        )
        context.feed_service = NewsFeedService(article_store=article_repository)
        context.feed_settings_manager = NewsFeedSettingsManager(settings_store=settings_manager)
        _wire_script_service(cfg, context, factory)
        _wire_content_video_services(cfg, context, factory)
        _wire_video_downloader(cfg, context, factory)
        logger.info("Data layer initialized at %s", db_path)
        return context
    except Exception as exc:
        logger.exception("Failed to initialize the data layer: %s", exc)
        return AppContext(config=cfg, db_connected=False)


def _wire_script_service(
    cfg: AppConfig,
    context: AppContext,
    factory: Callable[[], AsyncSession],
) -> None:
    """Build the :class:`ScriptService` that powers the AI Content Studio.

    Builds a multi-provider AI registry (OpenAI / Gemini / ...) from the file/env
    configuration, then layers any persisted Settings overrides on top (active
    provider, per-provider model, temperature) so the operator's choices in the
    Settings page take effect at runtime. When no AI key is configured the
    registry is empty; the studio still renders but its Generate action surfaces
    a provider error rather than crashing. Generated scripts are persisted via
    the :class:`ScriptRepository` so the Video Studio can reuse them later.

    Args:
        cfg: The application configuration.
        context: The context to populate with the script service.
        factory: The async session factory for building the script repository.
    """
    try:
        ai_cfg, active, temperature, model = _resolve_ai_overrides(cfg, context)
        registry = build_ai_registry(ai_cfg, active=active, temperature=temperature)
        context.ai_registry = registry
        store = ScriptRepository(factory)
        context.script_repository = store
        provider = _resolve_script_provider(registry, active)
        context.script_service = ScriptService(provider, store=store, ai_model=model)
        if registry.names:
            logger.info(
                "AI Content Studio enabled (active=%s, providers=%s).",
                active,
                registry.names,
            )
        else:
            logger.info("AI Content Studio: no AI provider configured (read-only).")
    except Exception as exc:  # pragma: no cover - best-effort wiring
        logger.warning("Failed to build script service: %s", exc)


def _resolve_script_provider(registry: ProviderRegistry, active: str | None) -> AIProvider:
    """Resolve the active provider, degrading gracefully when unavailable.

    When no provider is configured (empty registry) or the persisted active
    name is not registered, fall back to the registry's primary provider, and
    finally to an :class:`UnconfiguredProvider` placeholder. This lets the
    Content Studio and Video Studio script tools wire up read-only (the Generate
    action surfaces an actionable provider error at call time) instead of
    leaving the script store unwired when no AI key is present.

    Args:
        registry: The built provider registry (possibly empty).
        active: The persisted/active provider name, if any.

    Returns:
        A usable :class:`AIProvider`; never raises for an unconfigured registry.
    """
    for candidate in (active, None):
        try:
            return registry.resolve(candidate)
        except AIProviderError:
            continue
    return UnconfiguredProvider()


def _refresh_ai_runtime(context: AppContext) -> bool:
    """Rebuild AI-dependent runtime services from persisted Settings.

    Settings can change while the desktop app is already open. The Settings
    connectivity test builds a one-off provider from the form values, but Studio
    generation uses the long-lived provider registry stored in ``AppContext``.
    Refreshing this runtime keeps Content Studio, Content Jobs, and Video Studio
    script generation aligned with the just-saved provider/model.

    Args:
        context: The live runtime context to update in place.

    Returns:
        True when the AI runtime was rebuilt; False if required data-layer
        dependencies are unavailable or the refresh failed.
    """
    if context.session_manager is None:
        logger.warning("AI runtime refresh skipped: no session manager.")
        return False

    factory = context.session_manager.session_factory
    try:
        ai_cfg, active, temperature, model = _resolve_ai_overrides(context.config, context)
        registry = build_ai_registry(ai_cfg, active=active, temperature=temperature)
        context.ai_registry = registry

        script_store = context.script_repository or ScriptRepository(factory)
        context.script_repository = script_store
        provider = registry.resolve(active)
        context.script_service = ScriptService(provider, store=script_store, ai_model=model)

        _refresh_visual_keyword_builder(context)

        if (
            context.article_repository is not None
            and context.video_repository is not None
            and context.visual_service is not None
        ):
            context.content_studio_service = ContentStudioService(
                article_store=context.article_repository,
                registry=registry,
                visual_service=context.visual_service,
                video_store=context.video_repository,
                script_store=ScriptRepository(factory),
                ai_model=model,
            )

        context.content_job_pipeline = _build_content_job_pipeline(context)
        if context.content_job_service is not None:
            context.content_job_service._draft_port = context.content_studio_service
            context.content_job_service._provider_port = _AIProviderAvailability(registry)
            context.content_job_service._pipeline = context.content_job_pipeline

        _refresh_video_pipeline_ai_hooks(context)
        logger.info(
            "AI runtime refreshed (active=%s, providers=%s, model=%s).",
            active,
            registry.names,
            model,
        )
        return True
    except Exception as exc:  # pragma: no cover - best-effort runtime refresh
        logger.warning("Failed to refresh AI runtime from settings: %s", exc)
        return False


def _refresh_visual_keyword_builder(context: AppContext) -> None:
    """Point AI-assisted image search at the current provider registry."""
    if context.visual_service is None:
        return
    try:
        from app_newsflow_legacy.services.providers.imagesearch_provider import KeywordBuilder

        context.visual_service._keywords = KeywordBuilder(completer=context.ai_registry)
    except Exception as exc:  # pragma: no cover - optional provider module
        logger.warning("Failed to refresh visual keyword builder: %s", exc)


def _refresh_video_pipeline_ai_hooks(context: AppContext) -> None:
    """Point Video Studio AI edit/review hooks at the current registry."""
    if context.pipeline_service is None:
        return
    try:
        from app_newsflow_legacy.services.video_edit_planner import AIEditPlanner
        from app_newsflow_legacy.services.voice_emotion import VoiceEmotionPlanner

        context.pipeline_service._edit_planner = AIEditPlanner(context.ai_registry)
        context.pipeline_service._voice_emotion_planner = VoiceEmotionPlanner(context.ai_registry)
        context.pipeline_service._quality_reviewer = (
            AIFrameVideoReviewer(context.ai_registry)
            if context.ai_registry is not None and context.ai_registry.names
            else None
        )
    except Exception as exc:  # pragma: no cover - optional AI hooks
        logger.warning("Failed to refresh video pipeline AI hooks: %s", exc)


def _resolve_ai_overrides(
    cfg: AppConfig, context: AppContext
) -> tuple[AIConfig, str, float | None, str]:
    """Apply persisted AI settings on top of the file/env configuration.

    Reads the active provider, per-provider model, and temperature from the
    settings table (when a manager is available) and returns a config copy with
    those overrides applied, along with the active provider name, temperature,
    and the model identifier recorded with persisted scripts.

    Args:
        cfg: The base application configuration.
        context: The live runtime context (provides the settings manager).

    Returns:
        A tuple ``(ai_config, active_provider, temperature, model_name)``.
    """
    active = cfg.ai.provider
    temperature: float | None = None
    ai_cfg = cfg.ai

    manager = context.settings_manager
    if manager is not None:

        async def _load() -> dict[str, Any]:
            return {
                SETTINGS_KEY_AI_PROVIDER: await manager.get(
                    SETTINGS_KEY_AI_PROVIDER, cfg.ai.provider
                ),
                SETTINGS_KEY_AI_OPENAI_KEY: await manager.get(SETTINGS_KEY_AI_OPENAI_KEY, None),
                SETTINGS_KEY_AI_OPENAI_MODEL: await manager.get(
                    SETTINGS_KEY_AI_OPENAI_MODEL, cfg.ai.openai_model
                ),
                SETTINGS_KEY_AI_GEMINI_KEY: await manager.get(SETTINGS_KEY_AI_GEMINI_KEY, None),
                SETTINGS_KEY_AI_GEMINI_MODEL: await manager.get(
                    SETTINGS_KEY_AI_GEMINI_MODEL, cfg.ai.gemini_model
                ),
                SETTINGS_KEY_AI_9ROUTER_KEY: await manager.get(
                    SETTINGS_KEY_AI_9ROUTER_KEY, None
                ),
                SETTINGS_KEY_AI_9ROUTER_MODEL: await manager.get(
                    SETTINGS_KEY_AI_9ROUTER_MODEL, cfg.ai.ai_9router_model
                ),
                SETTINGS_KEY_AI_9ROUTER_BASE_URL: await manager.get(
                    SETTINGS_KEY_AI_9ROUTER_BASE_URL, cfg.ai.ai_9router_base_url
                ),
                SETTINGS_KEY_AI_ROUTER_KEY: await manager.get(SETTINGS_KEY_AI_ROUTER_KEY, None),
                SETTINGS_KEY_AI_ROUTER_MODEL: await manager.get(
                    SETTINGS_KEY_AI_ROUTER_MODEL, cfg.ai.ai_router_model
                ),
                SETTINGS_KEY_AI_ROUTER_BASE_URL: await manager.get(
                    SETTINGS_KEY_AI_ROUTER_BASE_URL, cfg.ai.ai_router_base_url
                ),
                SETTINGS_KEY_AI_OLLAMA_ENABLED: await manager.get(
                    SETTINGS_KEY_AI_OLLAMA_ENABLED, cfg.ai.ollama_enabled
                ),
                SETTINGS_KEY_AI_OLLAMA_BASE_URL: await manager.get(
                    SETTINGS_KEY_AI_OLLAMA_BASE_URL, cfg.ai.ollama_base_url
                ),
                SETTINGS_KEY_AI_OLLAMA_MODEL: await manager.get(
                    SETTINGS_KEY_AI_OLLAMA_MODEL, cfg.ai.ollama_model
                ),
                SETTINGS_KEY_AI_TEMPERATURE: await manager.get(SETTINGS_KEY_AI_TEMPERATURE, None),
            }

        try:
            stored = asyncio.run(_load())
        except Exception as exc:  # pragma: no cover - best-effort settings load
            logger.warning("Failed to load AI settings overrides: %s", exc)
            stored = {}

        active = str(stored.get(SETTINGS_KEY_AI_PROVIDER) or cfg.ai.provider)
        openai_model = str(stored.get(SETTINGS_KEY_AI_OPENAI_MODEL) or cfg.ai.openai_model)
        gemini_model = str(stored.get(SETTINGS_KEY_AI_GEMINI_MODEL) or cfg.ai.gemini_model)
        raw_temp = stored.get(SETTINGS_KEY_AI_TEMPERATURE)
        temperature = float(raw_temp) if isinstance(raw_temp, int | float) else None

        # Persisted API keys (entered in Settings) override the file/env keys.
        stored_openai_key = stored.get(SETTINGS_KEY_AI_OPENAI_KEY)
        stored_gemini_key = stored.get(SETTINGS_KEY_AI_GEMINI_KEY)
        stored_9router_key = stored.get(SETTINGS_KEY_AI_9ROUTER_KEY)
        stored_router_key = stored.get(SETTINGS_KEY_AI_ROUTER_KEY)
        openai_key = (
            stored_openai_key
            if isinstance(stored_openai_key, str) and stored_openai_key.strip()
            else cfg.ai.openai_api_key
        )
        gemini_key = (
            stored_gemini_key
            if isinstance(stored_gemini_key, str) and stored_gemini_key.strip()
            else cfg.ai.gemini_api_key
        )
        ai_9router_key = (
            stored_9router_key
            if isinstance(stored_9router_key, str) and stored_9router_key.strip()
            else cfg.ai.ai_9router_api_key
        )
        router_key = (
            stored_router_key
            if isinstance(stored_router_key, str) and stored_router_key.strip()
            else cfg.ai.ai_router_api_key
        )
        ai_9router_model = str(
            stored.get(SETTINGS_KEY_AI_9ROUTER_MODEL) or cfg.ai.ai_9router_model
        )
        ai_9router_base_url = str(
            stored.get(SETTINGS_KEY_AI_9ROUTER_BASE_URL) or cfg.ai.ai_9router_base_url
        )
        router_model = str(stored.get(SETTINGS_KEY_AI_ROUTER_MODEL) or cfg.ai.ai_router_model)
        router_base_url = str(
            stored.get(SETTINGS_KEY_AI_ROUTER_BASE_URL) or cfg.ai.ai_router_base_url
        )
        ollama_enabled = bool(
            stored.get(SETTINGS_KEY_AI_OLLAMA_ENABLED)
            or active == "ollama"
            or cfg.ai.ollama_enabled
        )
        ollama_base_url = str(stored.get(SETTINGS_KEY_AI_OLLAMA_BASE_URL) or cfg.ai.ollama_base_url)
        ollama_model = str(stored.get(SETTINGS_KEY_AI_OLLAMA_MODEL) or cfg.ai.ollama_model)
        ai_cfg = ai_cfg.model_copy(
            update={
                "provider": active,
                "openai_api_key": openai_key,
                "openai_model": openai_model,
                "gemini_api_key": gemini_key,
                "gemini_model": gemini_model,
                "ai_9router_api_key": ai_9router_key,
                "ai_9router_model": ai_9router_model,
                "ai_9router_base_url": ai_9router_base_url,
                "ai_router_api_key": router_key,
                "ai_router_model": router_model,
                "ai_router_base_url": router_base_url,
                "ollama_enabled": ollama_enabled,
                "ollama_base_url": ollama_base_url,
                "ollama_model": ollama_model,
            }
        )

    model_by_provider = {
        "gemini": ai_cfg.gemini_model,
        "ai_9router": ai_cfg.ai_9router_model,
        "ai_router": ai_cfg.ai_router_model,
        "ollama": ai_cfg.ollama_model,
    }
    model_name = model_by_provider.get(active, ai_cfg.openai_model)
    return ai_cfg, active, temperature, model_name


def _build_image_provider(cfg: AppConfig) -> Any:
    """Build an AI image generator when an image API key is configured.

    Returns ``None`` when no key is set, in which case the "Generate AI Images"
    action falls back to a local stock background rather than failing.

    Args:
        cfg: The application configuration.

    Returns:
        A :class:`StabilityImageProvider`, or ``None`` when unconfigured.
    """
    api_key = (cfg.ai.image_api_key or "").strip()
    if not api_key:
        return None
    try:
        from app_newsflow_legacy.services.providers.imagegen_provider import StabilityImageProvider

        return StabilityImageProvider(api_key, endpoint=cfg.ai.image_endpoint)
    except Exception as exc:  # pragma: no cover - defensive: never block startup
        logger.warning("AI image provider unavailable: %s", exc)
        return None


def _build_image_search(cfg: AppConfig, context: AppContext) -> tuple[Any, Any]:
    """Build the web image-search backend and an AI-backed keyword builder.

    The default Openverse provider is keyless, so AI-assisted image *search*
    works out of the box. The keyword builder uses the AI registry (when
    available) to translate articles into effective English search phrases.

    Args:
        cfg: The application configuration.
        context: The app context (used for the AI provider registry).

    Returns:
        A ``(image_search_provider, keyword_builder)`` tuple. Either element may
        be ``None`` when unavailable; the visual service degrades to stock.
    """
    try:
        from app_newsflow_legacy.services.providers.imagesearch_provider import (
            DDGSImageSearchProvider,
            KeywordBuilder,
            WikimediaImageSearchProvider,
        )

        try:
            provider = DDGSImageSearchProvider()
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning("DDGS image search unavailable, using Wikimedia: %s", exc)
            provider = WikimediaImageSearchProvider()
        keyword_builder = KeywordBuilder(completer=context.ai_registry)
        return provider, keyword_builder
    except Exception as exc:  # pragma: no cover - defensive: never block startup
        logger.warning("Web image search unavailable: %s", exc)
        return None, None


def _coerce_json_list(value: Any) -> list[str]:
    """Return a list of strings from ORM JSON/list/string fields."""
    raw = value
    if isinstance(value, str):
        try:
            raw = json.loads(value)
        except json.JSONDecodeError:
            raw = [value]
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict) and isinstance(item.get("url"), str):
            result.append(item["url"].strip())
    return result


def _build_nghitts_provider(cfg: AppConfig) -> Any:
    """Build the offline NGHI-TTS provider when configured, else ``None``.

    Returns ``None`` (no error) when NGHI-TTS is disabled or its installation
    directory isn't set, so the caller can fall back to Piper or silent video.

    Args:
        cfg: The application configuration.

    Returns:
        A ``NghiTtsProvider`` instance, or ``None`` when unavailable.
    """
    if not cfg.tts.nghitts_enabled or cfg.tts.nghitts_base_dir is None:
        return None
    try:
        from app_newsflow_legacy.services.providers.nghitts_provider import NghiTtsProvider

        return NghiTtsProvider.from_config(cfg.tts)
    except Exception as exc:  # pragma: no cover - best-effort wiring
        logger.warning("NGHI-TTS voice unavailable: %s", exc)
        return None


def _autodetect_piper_models(cfg: AppConfig) -> list[Path]:
    """Find downloaded Piper ``.onnx`` voice models without explicit config.

    Scans the standard voices directories for a ``*.onnx`` model that has its
    matching ``*.onnx.json`` sidecar, so a model dropped into ``output/voices/``
    (or ``cache/voices/``) enables the voiceover automatically.

    Args:
        cfg: The application configuration (provides output/cache dirs).

    Returns:
        Paths to usable models, or an empty list when none are found. The first
        directory wins when duplicate voice ids exist in output and cache.
    """
    candidates = [
        Path(cfg.output_dir) / "voices",
        Path(cfg.cache_dir) / "voices",
    ]
    models: list[Path] = []
    seen: set[str] = set()
    for directory in candidates:
        if not directory.is_dir():
            continue
        for model in sorted(directory.glob("*.onnx")):
            voice_id = model.stem.strip()
            if not voice_id or voice_id in seen or not model.with_suffix(".onnx.json").is_file():
                continue
            models.append(model)
            seen.add(voice_id)
    models = filter_allowed_model_paths(models)
    if models:
        logger.info(
            "Auto-detected %d Piper voice model(s): %s",
            len(models),
            ", ".join(model.stem for model in models),
        )
    return models


def _autodetect_piper_model(cfg: AppConfig) -> Path | None:
    """Return the first auto-detected Piper model for legacy callers."""
    models = _autodetect_piper_models(cfg)
    return models[0] if models else None


def _build_voice_service(cfg: AppConfig, factory: Callable[[], AsyncSession]) -> Any:
    """Build a :class:`VoiceService` backed by the offline Piper voice.

    Registers a keyless :class:`PiperTTSProvider` when ``tts.piper_model_path``
    points at a real ``.onnx`` model, so the "Generate Video" action produces a
    real Vietnamese voiceover with no cloud key. Returns ``None`` when no model
    is configured (the pipeline then renders silent video + subtitles).

    Args:
        cfg: The application configuration.
        factory: The async session factory for the voice history store.

    Returns:
        A configured ``VoiceService``, or ``None`` when no voice model is set.
    """
    # Prefer the local NGHI-TTS engine (what the UI's "NGHI-TTS (Local)" engine
    # uses) when it is enabled and points at a real installation. Fall back to a
    # standalone Piper model, then to no voice (silent video + subtitles).
    nghitts = _build_nghitts_provider(cfg)
    if nghitts is not None:
        try:
            approved_nghitts_voices = nghitts.list_voice_infos()
            if not approved_nghitts_voices:
                logger.warning("NGHI-TTS has no approved voice models; falling back to Piper.")
                nghitts = None

        except Exception as exc:  # pragma: no cover - best-effort wiring
            logger.warning("Failed to inspect NGHI-TTS voice catalog: %s", exc)
            nghitts = None

    if nghitts is not None:
        try:
            from app_newsflow_legacy.repositories import VoiceRepository
            from app_newsflow_legacy.services.providers.tts_provider import TTSRegistry
            from app_newsflow_legacy.services.voice_service import FfmpegNormalizer, VoiceService

            registry = TTSRegistry()
            registry.register(nghitts)
            normalizer = FfmpegNormalizer(ffmpeg=cfg.tts.ffmpeg, ffprobe=cfg.tts.ffprobe)
            voice_dir = Path(cfg.output_dir) / "voices"
            voice_dir.mkdir(parents=True, exist_ok=True)
            logger.info("Offline NGHI-TTS voice enabled.")
            return VoiceService(
                registry=registry,
                normalizer=normalizer,
                output_dir=voice_dir,
                store=VoiceRepository(factory),
            )
        except Exception as exc:  # pragma: no cover - best-effort wiring
            logger.warning("Failed to build NGHI-TTS voice service: %s", exc)

    model_paths = [Path(cfg.tts.piper_model_path)] if cfg.tts.piper_model_path else []
    if model_paths:
        approved_paths = filter_allowed_model_paths(model_paths)
        if not approved_paths:
            logger.warning(
                "Ignoring Piper voice model outside approved catalog: %s",
                model_paths[0].stem,
            )
        model_paths = approved_paths
    if not model_paths:
        # Auto-detect downloaded Piper models so every voice dropped into the
        # voices directory appears in Video Studio without .env changes.
        model_paths = _autodetect_piper_models(cfg)
    if not model_paths:
        logger.info("No voice engine configured; videos render without voice.")
        return None
    try:
        from app_newsflow_legacy.repositories import VoiceRepository
        from app_newsflow_legacy.services.providers.piper_tts_provider import (
            MultiPiperTTSProvider,
            VoiceExpression,
        )
        from app_newsflow_legacy.services.providers.tts_provider import TTSRegistry
        from app_newsflow_legacy.services.voice_service import FfmpegNormalizer, VoiceService

        expression = VoiceExpression(
            noise_scale=cfg.tts.voice_noise_scale,
            noise_w_scale=cfg.tts.voice_noise_w_scale,
            length_scale=cfg.tts.voice_length_scale,
        )
        provider = MultiPiperTTSProvider(
            model_paths=model_paths,
            language=cfg.tts.piper_language,
            expression=expression,
        )
        registry = TTSRegistry()
        registry.register(provider)
        normalizer = FfmpegNormalizer(ffmpeg=cfg.tts.ffmpeg, ffprobe=cfg.tts.ffprobe)
        voice_dir = Path(cfg.output_dir) / "voices"
        voice_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Offline Piper voice enabled (%d model(s)).", len(model_paths))
        return VoiceService(
            registry=registry,
            normalizer=normalizer,
            output_dir=voice_dir,
            store=VoiceRepository(factory),
        )
    except Exception as exc:  # pragma: no cover - best-effort wiring
        logger.warning("Failed to build Piper voice service: %s", exc)
        return None


def _voice_ids_from_service(voice_service: Any | None) -> list[str]:
    """Return de-duplicated voice ids exposed by a voice service."""
    if voice_service is None:
        return []
    list_voices = getattr(voice_service, "list_voices", None)
    if not callable(list_voices):
        return []
    try:
        voices = list_voices()
    except Exception as exc:  # pragma: no cover - defensive UI wiring
        logger.warning("Voice catalog unavailable: %s", exc)
        return []

    voice_ids: list[str] = []
    seen: set[str] = set()
    for voice in voices:
        voice_id = str(getattr(voice, "voice_id", voice) or "").strip()
        if not voice_id or voice_id in seen:
            continue
        voice_ids.append(voice_id)
        seen.add(voice_id)
    return filter_allowed_voice_ids(voice_ids)


def _build_content_job_pipeline(context: AppContext) -> ContentJobPipeline | None:
    """Build the Content Job pipeline with the configured AI provider."""
    if context.article_repository is None:
        return None
    article_lookup = _ContentJobArticleLookup(context.article_repository)
    script_port = (
        _ContentJobScriptAdapter(context.script_service, article_lookup)
        if context.script_service is not None
        else None
    )
    summary_service = (
        AIContentSummarizer(context.ai_registry)
        if context.ai_registry is not None and context.ai_registry.names
        else None
    )
    return ContentJobPipeline(
        script_service=script_port,
        visual_service=context.visual_service,
        article_lookup=article_lookup,
        summary_service=summary_service,
    )


def _wire_content_video_services(
    cfg: AppConfig,
    context: AppContext,
    factory: Callable[[], AsyncSession],
) -> None:
    """Build the content-to-video services (visual, render, pipeline, studio).

    Constructs the visual selection service, the MoviePy/FFmpeg-backed render
    service, the content-to-video pipeline orchestrator, and the Content Studio
    service that ties article â†' script â†' assets â†' draft together. All heavy
    encoding stays behind the render backend so the rest of the app is unchanged
    when FFmpeg is absent.

    Args:
        cfg: The application configuration.
        context: The context to populate (must already have the AI registry,
            article repository, and video repository set).
        factory: The async session factory for building repositories.
    """
    if context.article_repository is None or context.video_repository is None:
        return
    try:
        from app_newsflow_legacy.repositories import ArticleAssetRepository, ScriptRepository
        from app_newsflow_legacy.services.reference_style_benchmark import (
            RuleBasedReferenceStyleBenchmark,
        )
        from app_newsflow_legacy.services.video_edit_planner import AIEditPlanner
        from app_newsflow_legacy.services.video_frame_sampler import RenderBackendFrameSampler
        from app_newsflow_legacy.services.voice_emotion import VoiceEmotionPlanner

        asset_repo = ArticleAssetRepository(factory)
        stock_dir = Path(cfg.output_dir) / "stock"
        image_provider = _build_image_provider(cfg)
        image_search, keyword_builder = _build_image_search(cfg, context)
        context.visual_service = VisualService(
            stock_dir=stock_dir,
            store=asset_repo,
            image_provider=image_provider,
            image_search=image_search,
            keyword_builder=keyword_builder,
        )

        async def _visual_enricher(article: Any, needed: int) -> list[str]:
            if context.visual_service is None or needed <= 0:
                return []
            source = getattr(article, "source", None)
            selected = await context.visual_service.search_web_ai(
                ArticleVisuals(
                    article_id=int(getattr(article, "id", 0) or 0),
                    title=str(getattr(article, "title", "") or ""),
                    category=str(getattr(article, "category", "") or ""),
                    keywords=_coerce_json_list(getattr(article, "keywords", None)),
                    image_urls=_coerce_json_list(getattr(article, "images", None)),
                    content=str(getattr(article, "content", "") or ""),
                    language=str(getattr(article, "language", "") or ""),
                    source_name=str(getattr(source, "name", "") or ""),
                ),
                limit=needed,
            )
            paths: list[str] = []
            for visual in selected:
                path = visual.local_path or visual.url
                if path:
                    paths.append(str(path))
                if len(paths) >= needed:
                    break
            return paths

        output_dir = Path(cfg.output_dir) / "videos"
        # Default to the fastest x264 preset so generation is quick; quality is
        # still good for vertical short-form news at crf 28.
        render_encoder = resolve_moviepy_video_encoder(cfg.tts.ffmpeg)
        backend = MoviePyRenderBackend(
            ffmpeg=cfg.tts.ffmpeg,
            ffprobe=cfg.tts.ffprobe,
            preset="ultrafast",
            crf=28,
            encoder=render_encoder,
        )
        context.render_service = RenderService(backend=backend, output_dir=output_dir)
        voice_service = _build_voice_service(cfg, factory)
        context.voice_service = voice_service
        voice_ids = _voice_ids_from_service(voice_service)
        provider_registry = (
            context.ai_registry
            if context.ai_registry is not None and context.ai_registry.names
            else None
        )
        quality_reviewer = AIFrameVideoReviewer(
            provider_registry,
            style_benchmark=RuleBasedReferenceStyleBenchmark(),
        )
        frame_sampler = RenderBackendFrameSampler(
            backend=backend,
            output_dir=Path(cfg.output_dir) / "review_frames",
        )
        # Video Studio renders from transferred/downloaded assets; optional AI
        # planner/reviewer hooks adjust edit settings when configured.
        context.pipeline_service = VideoPipelineService(
            video_store=context.video_repository,
            render_service=context.render_service,
            asset_store=asset_repo,
            voice_service=voice_service,
            default_voice_id=voice_ids[0] if voice_ids else "default",
            visual_enricher=_visual_enricher,
            edit_planner=AIEditPlanner(context.ai_registry),
            voice_emotion_planner=VoiceEmotionPlanner(context.ai_registry),
            quality_reviewer=quality_reviewer,
            frame_sampler=frame_sampler,
            text_normalizer=VietnameseTextNormalizer(provider_registry),
        )
        context.content_job_pipeline = _build_content_job_pipeline(context)

        if context.ai_registry is not None:
            ai_model = getattr(context.script_service, "_ai_model", None)
            if not ai_model:
                _ai_cfg, _active, _temperature, ai_model = _resolve_ai_overrides(cfg, context)
            context.content_studio_service = ContentStudioService(
                article_store=context.article_repository,
                registry=context.ai_registry,
                visual_service=context.visual_service,
                video_store=context.video_repository,
                script_store=ScriptRepository(factory),
                ai_model=str(ai_model),
            )

        # Content Job service (Req 22-24).
        content_job_repo = ContentJobRepository(factory)
        context.content_job_service = ContentJobService(
            content_job_repo,
            draft_port=context.content_studio_service,
            provider_port=_AIProviderAvailability(context.ai_registry),
            pipeline=context.content_job_pipeline,
        )
        _wire_autonomous_workflow_service(context)
        recovered = asyncio.run(context.content_job_service.recover_interrupted_jobs())
        if recovered:
            logger.info("Recovered %d interrupted Content Job(s).", recovered)

        logger.info("Content-to-video services initialized.")
    except Exception as exc:  # pragma: no cover - best-effort wiring
        logger.warning("Failed to build content/video services: %s", exc)


def _wire_autonomous_workflow_service(context: AppContext) -> None:
    if context.crawler_service is None:
        return
    if context.content_job_service is None or context.pipeline_service is None:
        return
    context.autonomous_workflow_service = AutonomousVideoWorkflowService(
        crawler=context.crawler_service,
        content_jobs=context.content_job_service,
        video_pipeline=context.pipeline_service,
    )


def _apply_content_settings(page: Any, context: AppContext) -> None:
    """Apply persisted Auto Content settings to a compatible studio page.

    Reads the default script duration and image-source strategy from the
    settings table (best effort) and pushes them into the page so the operator's
    Settings choices take effect on open.

    Args:
        page: Studio page to configure.
        context: The live runtime context (provides the settings manager).
    """
    manager = context.settings_manager
    if manager is None:
        return

    async def _load() -> tuple[Any, Any, Any]:
        duration = await manager.get(SETTINGS_KEY_DEFAULT_DURATION, DEFAULT_CONTENT_DURATION)
        image_source = await manager.get(SETTINGS_KEY_IMAGE_SOURCE, DEFAULT_IMAGE_SOURCE)
        auto_generate = await manager.get(SETTINGS_KEY_AUTO_GENERATE, DEFAULT_AUTO_GENERATE)
        return duration, image_source, auto_generate

    try:
        duration, image_source, auto_generate = asyncio.run(_load())
    except Exception as exc:  # pragma: no cover - best-effort settings load
        logger.warning("Failed to load Auto Content settings: %s", exc)
        return

    if isinstance(image_source, str) and hasattr(page, "set_image_source"):
        page.set_image_source(image_source)
    if isinstance(duration, str) and hasattr(page, "set_default_duration"):
        page.set_default_duration(duration)
    if hasattr(page, "set_auto_generate"):
        page.set_auto_generate(bool(auto_generate))


def _apply_ai_runtime_to_pages(window: MainWindow, context: AppContext) -> None:
    """Reattach refreshed AI services to already-constructed UI pages."""
    studio_page = window.page("studio")
    if isinstance(studio_page, StudioPage) and context.content_studio_service is not None:
        provider_names = context.ai_registry.names if context.ai_registry is not None else []
        studio_page.set_service(
            context.content_studio_service,
            provider_names=provider_names,
        )
        _apply_content_settings(studio_page, context)
        if context.content_job_service is not None:
            studio_page.set_content_job_service(context.content_job_service)
        if context.autonomous_workflow_service is not None:
            studio_page.set_autonomous_workflow_service(context.autonomous_workflow_service)

    video_studio = window.page("video_studio")
    if (
        isinstance(video_studio, VideoStudioPage)
        and context.script_service is not None
        and context.script_repository is not None
    ):
        video_studio.set_script_tools(
            context.script_service,
            context.script_repository,
        )


def _on_settings_saved_refresh_ai_runtime(
    window: MainWindow,
    context: AppContext,
    toasts: ToastManager,
    _values: dict[str, Any],
) -> None:
    """Apply saved AI settings to the live services used by Studio."""
    if _refresh_ai_runtime(context):
        _apply_ai_runtime_to_pages(window, context)
        return
    toasts.error("Failed to apply AI settings; restart the app to use them.")


def _on_news_feed_ai_action(window: MainWindow, action: str, article_id: int) -> None:
    """Route a News Feed AI action to the right page.

    Handles the "translate" and "rewrite" actions by navigating to Content
    Studio and loading the selected article there. Unknown actions are
    ignored.

    Args:
        window: The main window (provides navigation and page access).
        action: The AI action key emitted by the News Feed (``"translate"`` or
            ``"rewrite"``).
        article_id: The article the action applies to.
    """
    if action not in {"translate", "rewrite"}:
        return
    window.navigate_to(_STUDIO_INDEX)
    studio = window.page("studio")
    if isinstance(studio, StudioPage):
        studio.load_article_by_id(article_id)


def _on_video_tiktok_publish(window: MainWindow, video_path: str) -> None:
    """Open TikTok Manager and preselect a rendered video for upload."""
    window.navigate_to(_TIKTOK_MANAGER_INDEX)
    page = window.page("tiktok_manager")
    if isinstance(page, TikTokManagerPage):
        page.prepare_upload_video(video_path)


def _on_batch_rewrite(
    window: MainWindow,
    service: ContentJobService,
    article_ids: list[int],
    toasts: ToastManager,
) -> None:
    """Enqueue multiple articles as Content Jobs and navigate to AI Studio.

    Args:
        window: The main window.
        service: The Content Job service.
        article_ids: Article IDs to enqueue.
        toasts: Toast manager for notifications.
    """
    import asyncio

    async def _enqueue() -> None:
        outcome = await service.enqueue(article_ids)
        if outcome.created_ids:
            toasts.info(f"Enqueued {len(outcome.created_ids)} job(s).")
        if outcome.skipped_article_ids:
            toasts.info(f"Skipped {len(outcome.skipped_article_ids)} (already queued).")

    try:
        asyncio.run(_enqueue())
    except Exception as exc:
        logger.warning("Batch rewrite enqueue failed: %s", exc)
        toasts.error(f"Enqueue failed: {exc}")
        return

    window.navigate_to(_STUDIO_INDEX)
    studio = window.page("studio")
    if isinstance(studio, StudioPage):
        studio.refresh_content_queue()
        show_queue = getattr(studio, "show_content_queue", None)
        if callable(show_queue):
            show_queue()


def _on_batch_content_handoff(
    window: MainWindow,
    service: ContentJobService,
    job_ids: list[int],
    toasts: ToastManager,
) -> None:
    """Create draft videos from completed Content Jobs and refresh Video Studio.

    Args:
        window: The main window.
        service: Content Job service with a configured draft port.
        job_ids: Content Job IDs to hand off.
        toasts: Toast manager for feedback.
    """

    async def _handoff() -> Any:
        return await service.handoff_many_to_video(job_ids)

    try:
        outcome = asyncio.run(_handoff())
    except Exception as exc:
        logger.warning("Batch content handoff failed: %s", exc)
        toasts.error(f"Batch handoff failed: {exc}")
        return

    created = len(getattr(outcome, "created_video_ids", []) or [])
    skipped = len(getattr(outcome, "skipped_job_ids", []) or [])
    failed = len(getattr(outcome, "failed_job_ids", []) or [])
    if created:
        toasts.info(f"Created {created} video draft(s).")
    if skipped:
        toasts.info(f"Skipped {skipped} job(s).")
    if failed:
        toasts.error(f"Failed {failed} job(s).")

    if created:
        window.navigate_to(_VIDEO_STUDIO_INDEX)
        studio = window.page("video_studio")
        refresh = getattr(studio, "refresh", None)
        if callable(refresh):
            refresh()
        run_many = getattr(studio, "run_pipeline_many", None)
        created_ids = list(getattr(outcome, "created_video_ids", []) or [])
        if callable(run_many) and created_ids:
            run_many(created_ids)


def wire_pages(window: MainWindow, context: AppContext) -> None:
    """Attach repositories/services to the window's pages and wire signals.

    After this call the data-backed pages have a live data layer, so their
    Refresh/Crawl/Save actions are enabled and cross-page navigation
    (video -> renderer) and toast notifications work.

    Args:
        window: The main window whose pages will be wired.
        context: The live runtime context.
    """
    window.set_db_status(context.db_connected)
    if not context.db_connected:
        logger.warning("Data layer unavailable; pages remain read-only.")
        return

    # Toasts overlay the central widget; keep a reference on the window so the
    # manager (and its event filter) is not garbage-collected.
    toasts = ToastManager(window.centralWidget() or window)
    window._toast_manager = toasts  # type: ignore[attr-defined]

    # --- Dashboard ---
    dashboard = window.page("dashboard")
    if isinstance(dashboard, DashboardPage) and context.dashboard_service is not None:
        dashboard.set_service(context.dashboard_service)
        dashboard.status_message.connect(toasts.info)

    # --- Video Studio (unified queue + renderer) ---
    video_studio = window.page("video_studio")
    if isinstance(video_studio, VideoStudioPage) and context.video_repository is not None:
        video_studio.set_store(context.video_repository)
        if context.settings_manager is not None:
            video_studio.set_settings_manager(context.settings_manager)
        if context.render_service is not None:
            video_studio.set_service(context.render_service)
        if context.pipeline_service is not None:
            video_studio.set_pipeline_service(context.pipeline_service)
        if context.script_service is not None and context.script_repository is not None:
            video_studio.set_script_tools(
                context.script_service,
                context.script_repository,
            )
        if context.voice_service is not None:
            video_studio.set_voice_service(context.voice_service)
        if context.job_queue_manager is not None:
            video_studio.set_queue_manager(context.job_queue_manager)
        voice_ids = _voice_ids_from_service(context.voice_service)
        if voice_ids:
            video_studio.settings_panel.set_voice_choices(voice_ids)
        video_studio.status_message.connect(toasts.info)
        # Selecting a video keeps the operator in Video Studio; rendering happens
        # in place. Ensure the unified page is focused.
        video_studio.video_selected.connect(
            lambda _video_id: window.navigate_to(_VIDEO_STUDIO_INDEX)
        )
        video_studio.tiktok_publish_requested.connect(
            lambda path: _on_video_tiktok_publish(window, path)
        )

    # --- News Feed ---
    news_feed = window.page("news_feed")
    if isinstance(news_feed, NewsFeedPage):
        news_feed.set_services(
            crawler_service=context.crawler_service,
            feed_service=context.feed_service,
            extraction_stage=context.extraction_stage,
            feed_settings_manager=context.feed_settings_manager,
        )
        news_feed.status_message.connect(toasts.info)
        # Rewrite: route the selected article to the AI Content Studio.
        news_feed.ai_action_requested.connect(
            lambda action, aid: _on_news_feed_ai_action(window, action, aid)
        )
        # Batch Rewrite: enqueue multiple articles as Content Jobs (Req 22).
        if context.content_job_service is not None:
            _job_service = context.content_job_service
            news_feed.batch_rewrite_requested.connect(
                lambda ids: _on_batch_rewrite(window, _job_service, ids, toasts)
            )

    # --- Studio (single Content Studio workspace) ---
    studio_page = window.page("studio")
    if isinstance(studio_page, StudioPage):
        content_studio = studio_page
        if context.content_studio_service is not None:
            provider_names = context.ai_registry.names if context.ai_registry is not None else []
            content_studio.set_service(
                context.content_studio_service, provider_names=provider_names
            )
        if context.settings_manager is not None:
            content_studio.set_settings_manager(context.settings_manager)
        _apply_content_settings(content_studio, context)
        if context.content_job_service is not None:
            content_studio.set_content_job_service(context.content_job_service)
            _job_service = context.content_job_service
            content_studio.batch_content_handoff_requested.connect(
                lambda ids: _on_batch_content_handoff(window, _job_service, list(ids), toasts)
            )
        if context.autonomous_workflow_service is not None:
            content_studio.set_autonomous_workflow_service(context.autonomous_workflow_service)
        content_studio.status_message.connect(toasts.info)
        content_studio.error_message.connect(toasts.error)
        if isinstance(news_feed, NewsFeedPage):
            news_feed.crawl_finished.connect(content_studio.refresh)
            news_feed.articles_changed.connect(lambda _total: content_studio.refresh())

        # A new draft jumps to the Video Studio and refreshes its queue so the
        # freshly created video appears immediately.
        def _on_draft_created(_video_id: int) -> None:
            window.navigate_to(_VIDEO_STUDIO_INDEX)
            studio = window.page("video_studio")
            if isinstance(studio, VideoStudioPage):
                studio.refresh()

        content_studio.draft_created.connect(_on_draft_created)

        # One-touch "Generate Video": after creating the draft, jump to the
        # Video Studio and run the full pipeline.
        def _on_generate_video_requested(video_id: int) -> None:
            window.navigate_to(_VIDEO_STUDIO_INDEX)
            studio = window.page("video_studio")
            if isinstance(studio, VideoStudioPage):
                studio.refresh()
                if context.pipeline_service is not None:
                    studio.run_pipeline(video_id)

        content_studio.generate_video_requested.connect(_on_generate_video_requested)

    # --- Logs ---
    logs = window.page("logs")
    if isinstance(logs, LogsPage) and context.log_repository is not None:
        logs.set_store(context.log_repository)
        logs.status_message.connect(toasts.info)


    # --- Auto Video Publisher ---
    auto_pub = window.page("auto_video_publisher")
    if hasattr(auto_pub, "set_context") and context is not None:
        auto_pub.set_context(context)

    # --- Multi-platform Video Downloader (yt-dlp) ---
    video_downloader = window.page("video_downloader")
    if (
        isinstance(video_downloader, VideoDownloaderPage)
        and context.video_downloader_facade is not None
    ):
        video_downloader.set_facade(context.video_downloader_facade)
        video_downloader.status_message.connect(toasts.info)
        video_downloader.error_message.connect(toasts.error)
    # --- Settings ---
    settings = window.page("settings")
    if isinstance(settings, SettingsPage) and context.settings_manager is not None:
        settings.set_services(
            settings_manager=context.settings_manager,
            i18n_controller=window.i18n_controller,
            voice_service=context.voice_service,
        )
        settings.status_message.connect(toasts.info)
        settings.settings_saved.connect(
            lambda values: _on_settings_saved_refresh_ai_runtime(
                window,
                context,
                toasts,
                dict(values),
            )
        )

    # --- Appearance preferences (language, theme, per-component overrides) ---
    _wire_language(window, context)
    _wire_theme(window, context)
    theme_editor = window.page("theme_editor")
    if isinstance(theme_editor, ThemeEditorPage):
        theme_editor.set_services(
            theme_controller=window.theme_controller,
            settings_manager=context.settings_manager,
        )
        theme_editor.status_message.connect(toasts.info)

    # --- TikTok Manager ---
    tiktok_page = window.page("tiktok_manager")
    if (
        isinstance(tiktok_page, TikTokManagerPage)
        and context.tiktok_account_repository is not None
        and context.tiktok_scheduled_repository is not None
        and context.tiktok_queue_repository is not None
        and context.tiktok_history_repository is not None
        and context.tiktok_video_repository is not None
        and context.tiktok_auth_service is not None
        and context.tiktok_queue_service is not None
        and context.tiktok_scheduler_service is not None
        and context.tiktok_upload_runner is not None
    ):
        tiktok_page.set_services(
            account_repo=context.tiktok_account_repository,
            scheduled_repo=context.tiktok_scheduled_repository,
            queue_repo=context.tiktok_queue_repository,
            history_repo=context.tiktok_history_repository,
            auth_service=context.tiktok_auth_service,
            queue_service=context.tiktok_queue_service,
            scheduler_service=context.tiktok_scheduler_service,
            video_repo=context.tiktok_video_repository,
            runner=context.tiktok_upload_runner,
        )
        tiktok_page.status_message.connect(toasts.info)
        tiktok_page.error_message.connect(toasts.error)

    # --- YouTube Manager ---
    youtube_page = window.page("youtube_manager")
    if isinstance(youtube_page, YouTubeManagerPage):
        youtube_page.status_message.connect(toasts.info)
        youtube_page.error_message.connect(toasts.error)

    # --- Facebook Manager ---
    facebook_page = window.page("facebook_manager")
    if isinstance(facebook_page, FacebookManagerPage):
        facebook_page.set_services(
            crawler_service=context.crawler_service,
            extraction_stage=context.extraction_stage,
            feed_settings_manager=context.feed_settings_manager,
        )
        facebook_page.status_message.connect(toasts.info)
        facebook_page.error_message.connect(toasts.error)

    logger.info("Pages wired to the data layer; database connected.")


def _wire_language(window: MainWindow, context: AppContext) -> None:
    """Load the persisted UI language and save future language toggles.

    Reads ``ui.language`` from the settings table, applies it through the
    window's I18nController so all widgets retranslate, and installs a
    persister for sidebar/settings language changes.
    """
    manager = context.settings_manager
    if manager is None:
        return
    controller = window.i18n_controller

    async def _load() -> str | None:
        language = await manager.get(SETTINGS_KEY_LANGUAGE, None)
        logger.info("DEBUG: Loaded raw language setting: %r", language)
        return language if isinstance(language, str) else None

    try:
        saved_language = asyncio.run(_load())
        logger.info("DEBUG: saved_language after load: %r", saved_language)
    except Exception as exc:  # pragma: no cover - settings load is best-effort
        logger.warning("Failed to load language setting: %s", exc)
        saved_language = None

    def _persist_language(language: str) -> None:
        try:
            asyncio.run(manager.set(SETTINGS_KEY_LANGUAGE, language))
            logger.info("Persisted language preference: %s", language)
        except Exception as exc:  # pragma: no cover - best-effort persistence
            logger.warning("Failed to persist language preference: %s", exc)

    controller.set_persister(_persist_language)
    logger.info("DEBUG: About to check saved_language: %r", saved_language)
    if saved_language:
        applied = controller.apply(saved_language, persist=False)
        logger.info("Loaded language preference: %s", applied)
    else:
        _persist_language(controller.current_language)


def _wire_theme(window: MainWindow, context: AppContext) -> None:
    """Load persisted theme preference + per-component overrides and apply them.

    Reads the saved theme name (``ui.theme``) and per-theme color overrides
    (``ui.theme_overrides.<theme>``) from the settings table, registers the
    overrides on the engine, applies the saved theme, and installs a persister so
    future theme toggles are saved. All settings access happens on a throwaway
    event loop because the settings manager is async and the UI thread is not.

    Args:
        window: The main window whose theme controller is configured.
        context: The live runtime context (provides the settings manager).
    """
    manager = context.settings_manager
    if manager is None:
        return
    controller = window.theme_controller

    async def _load() -> tuple[str | None, dict[str, dict[str, str]]]:
        theme_name = await manager.get(SETTINGS_KEY_THEME, None)
        overrides: dict[str, dict[str, str]] = {}
        for name in (THEME_DARK, THEME_LIGHT):
            stored = await manager.get(theme_overrides_key(name), None)
            if isinstance(stored, dict):
                overrides[name] = {str(k): str(v) for k, v in stored.items() if isinstance(v, str)}
        return (theme_name if isinstance(theme_name, str) else None, overrides)

    try:
        saved_theme, overrides = asyncio.run(_load())
    except Exception as exc:  # pragma: no cover - settings load is best-effort
        logger.warning("Failed to load theme settings: %s", exc)
        saved_theme, overrides = (None, {})

    for name, mapping in overrides.items():
        controller.engine.set_overrides(name, mapping)

    # Apply the saved theme (or re-apply current so overrides take effect).
    controller.apply(saved_theme or controller.current_theme, persist=False)

    # Persist future theme-name changes (e.g. the sidebar toggle).
    def _persist_theme(name: str) -> None:
        try:
            asyncio.run(manager.set(SETTINGS_KEY_THEME, name))
        except Exception as exc:  # pragma: no cover - best-effort persistence
            logger.warning("Failed to persist theme preference: %s", exc)

    controller.set_persister(_persist_theme)


def _wire_video_downloader(
    cfg: AppConfig,
    context: AppContext,
    factory: Callable[[], AsyncSession],
) -> None:
    """Build the multi-platform downloader facade (yt-dlp).

    Best-effort: never fails app startup. When yt-dlp / FFmpeg are missing the
    page still mounts and exposes a "Kiểm tra phụ thuộc" panel so the user can
    diagnose what is missing.
    """
    try:
        default_dir = Path(cfg.output_dir) / "downloads"
        context.video_downloader_facade = build_video_downloader_facade(
            factory,
            default_output_dir=default_dir,
            concurrency=3,
            ffmpeg_path=getattr(getattr(cfg, "tts", None), "ffmpeg", None),
        )
        logger.info("Video downloader (yt-dlp) facade ready at %s.", default_dir)
    except Exception as exc:  # pragma: no cover - defensive wiring
        logger.warning("Failed to build video downloader facade: %s", exc)


__all__ = ["AppContext", "build_app_context", "wire_pages"]
