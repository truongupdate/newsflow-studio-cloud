"""AI provider factory."""

from __future__ import annotations

import os
from app.providers.ai_base import AiProviderBase


def get_ai_provider() -> AiProviderBase | None:
    """Get AI provider based on environment configuration.
    
    Returns:
        Configured AI provider or None if not configured
    """
    # Check environment variable for provider type
    provider_type = os.getenv("AI_PROVIDER", "openai").lower()
    
    try:
        if provider_type == "openai" and os.getenv("OPENAI_API_KEY"):
            from app.providers.openai_provider import OpenAIProvider
            return OpenAIProvider()
        elif provider_type == "gemini" and os.getenv("GEMINI_API_KEY"):
            from app.providers.gemini_provider import GeminiProvider
            return GeminiProvider()
        elif provider_type == "custom":
            from app.providers.custom_ai_provider import CustomAIProvider
            return CustomAIProvider()
        elif provider_type == "local":
            from app.providers.local_provider import LocalProvider
            return LocalProvider()
        else:
            # Try OpenAI as default if API key is available
            if os.getenv("OPENAI_API_KEY"):
                from app.providers.openai_provider import OpenAIProvider
                return OpenAIProvider()
            # Otherwise return None - pipeline will work without AI for basic tasks
            import logging
            logging.getLogger(__name__).info("No AI provider configured - some features may be limited")
            return None
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to initialize AI provider {provider_type}: {e}")
        return None
