from __future__ import annotations

from typing import Any

SYSTEM_TRANSLATION_ENGINE = "system_ai"


def translation_uses_system_ai(config: Any) -> bool:
    return bool(getattr(config, "translation_use_system_ai", False))


def system_translation_engine(config: Any) -> str:
    provider = str(getattr(config, "ai_provider", "local") or "local").strip().lower()
    if provider == "gemini":
        return "gemini"
    if provider == "openai":
        return "openai"
    if provider == "custom":
        return "custom_ai"
    if provider == "ai_9router":
        return "ninerouter"
    if provider == "local":
        return "ninerouter_local"
    return str(getattr(config, "translation_default_engine", "auto") or "auto").strip().lower() or "auto"


def resolve_translation_engine(config: Any, requested_engine: str | None = None) -> str:
    requested = str(requested_engine or getattr(config, "translation_default_engine", "auto") or "auto")
    requested = requested.strip().lower() or "auto"
    if translation_uses_system_ai(config) or requested in {SYSTEM_TRANSLATION_ENGINE, "settings_ai", "settings"}:
        return system_translation_engine(config)
    return requested


def system_translation_label(config: Any) -> str:
    provider = str(getattr(config, "ai_provider", "local") or "local").strip().lower()
    if provider == "gemini":
        return "Settings AI: Gemini"
    if provider == "openai":
        return "Settings AI: OpenAI"
    if provider == "custom":
        endpoint = str(getattr(config, "custom_ai_endpoint", "") or "").strip() or "custom endpoint"
        return f"Settings AI: Custom ({endpoint})"
    if provider == "ai_9router":
        model = str(getattr(config, "ninerouter_model", "") or "").strip() or "cx/gpt-5.5"
        return f"Settings AI: AI 9router Online ({model})"
    if provider == "local":
        model = str(getattr(config, "ninerouter_local_model", "") or "").strip() or "local model"
        return f"Settings AI: 9Router Local ({model})"
    return f"Settings AI: {provider or 'auto'}"
