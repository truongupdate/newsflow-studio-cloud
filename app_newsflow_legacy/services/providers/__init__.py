"""Provider adapters and protocols for external services (AI, TTS, image gen, social).

The AI provider abstraction (``AIProvider`` protocol, ``OpenAIProvider`` adapter,
``ProviderRegistry`` and ``build_default_registry`` helper) is the shared contract
consumed by both the viral-scoring stream (Phase 6) and the script-generation
stream (Phase 8). It is re-exported here so callers can depend on the package
surface rather than the concrete module path.
"""

from __future__ import annotations

from app_newsflow_legacy.services.providers.ai_provider import (
    AI9RouterResponsesProvider,
    AIProvider,
    ClaudeProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    ProviderRegistry,
    build_ai_registry,
    build_default_registry,
    parse_into_schema,
)
from app_newsflow_legacy.services.providers.nghitts_provider import NghiTtsProvider

__all__ = [
    "AIProvider",
    "AI9RouterResponsesProvider",
    "ClaudeProvider",
    "GeminiProvider",
    "NghiTtsProvider",
    "OpenAICompatibleProvider",
    "OpenAIProvider",
    "ProviderRegistry",
    "build_ai_registry",
    "build_default_registry",
    "parse_into_schema",
]
