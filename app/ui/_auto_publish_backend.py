"""Backend bridge for Auto Publish UI.

Pulls the configured AI provider from AppConfig so the auto-publish pipeline
runs with whatever the user picked in the global Settings tab (OpenAI /
Gemini / 9Router / custom / local mock) — no separate credentials.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.providers.ai_base import AiProviderBase
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.pipeline import AutoPublishPipeline
from app.services.auto_publish.shared_render_service import get_shared_render_service

if TYPE_CHECKING:
    from app.services.auto_publish.models import AutoPublishJob  # noqa: F401

logger = logging.getLogger(__name__)

_pipeline_instance: AutoPublishPipeline | None = None


def _build_ai_provider(config: AppConfig) -> AiProviderBase:
    """Resolve the AI provider configured in Settings → AI provider.

    Falls back to LocalMockProvider when the requested provider can't be
    constructed (missing key, missing endpoint) so the pipeline can still
    run in offline / smoke-test mode.
    """
    name = (config.ai_provider or "local").strip().lower()
    try:
        if name == "ai_9router":
            from app.providers.ninerouter_ai_provider import NineRouterAiProvider

            return NineRouterAiProvider(
                config.secrets.openai_compatible_api_key,
                base_url=config.ninerouter_base_url,
                model=config.ninerouter_model,
            )
        if name == "openai":
            from app.providers.openai_provider import OpenAiProvider

            return OpenAiProvider(config.secrets.openai_api_key)
        if name == "gemini":
            from app.providers.gemini_provider import GeminiProvider

            return GeminiProvider(config.secrets.gemini_api_key)
        if name == "custom":
            from app.providers.custom_ai_provider import CustomAiProvider

            return CustomAiProvider(config.custom_ai_endpoint, config.secrets.custom_ai_api_key)
    except Exception:
        logger.exception("Auto Publish: failed to build AI provider %r, using LocalMock", name)
    return LocalMockProvider()


def get_auto_publish_pipeline(*, force_refresh: bool = False) -> AutoPublishPipeline:
    """Get or create the auto publish pipeline instance.

    Pass ``force_refresh=True`` after the user changes Settings (so the
    pipeline picks up the new AI provider on the next job).
    """
    global _pipeline_instance

    if _pipeline_instance is None or force_refresh:
        try:
            db = AppDatabase()
            config = AppConfig.load()
            provider = _build_ai_provider(config)
            try:
                render_service = get_shared_render_service()
            except Exception:
                logger.exception("Auto Publish: shared RenderService unavailable, using legacy renderer")
                render_service = None
            _pipeline_instance = AutoPublishPipeline(
                db, provider, render_service=render_service
            )
            logger.info(
                "Initialized Auto Publish pipeline (provider=%s, render_service=%s)",
                config.ai_provider,
                "shared" if render_service else "legacy",
            )
        except Exception:
            logger.error("Failed to initialize pipeline", exc_info=True)
            raise

    return _pipeline_instance
