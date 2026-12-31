from __future__ import annotations

import os

from app.providers.gemini_provider import GeminiProvider
from app.providers.translation_base import AiClientTranslationProvider

DEFAULT_GEMINI_TRANSLATION_TIMEOUT = 45
DEFAULT_GEMINI_MODEL_LIST_TIMEOUT = 15


class GeminiTranslationProvider(AiClientTranslationProvider):
    name = "gemini"
    chunk_progress_message = "gemini chunk"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        *,
        enable_cache: bool = True,
        smooth_vietnamese: bool = True,
        timeout: int | None = None,
        model_list_timeout: int | None = None,
    ):
        self.api_key = api_key
        self.model = model
        self.timeout = _resolve_timeout(
            timeout,
            env_names=("GEMINI_TRANSLATION_TIMEOUT", "AI_TRANSLATION_TIMEOUT"),
            default=DEFAULT_GEMINI_TRANSLATION_TIMEOUT,
            minimum=10,
            maximum=180,
        )
        self.model_list_timeout = _resolve_timeout(
            model_list_timeout,
            env_names=("GEMINI_MODEL_LIST_TIMEOUT",),
            default=min(DEFAULT_GEMINI_MODEL_LIST_TIMEOUT, self.timeout),
            minimum=5,
            maximum=60,
        )
        super().__init__(
            GeminiProvider(
                api_key,
                model=model,
                timeout=self.timeout,
                list_timeout=self.model_list_timeout,
            ),
            enable_cache=enable_cache,
            smooth_vietnamese=smooth_vietnamese,
        )

    def validate_config(self) -> bool:
        return bool(self.api_key)

    def _not_configured_message(self) -> str:
        return "Chua nhap Gemini API key."

def _resolve_timeout(
    explicit: int | None,
    *,
    env_names: tuple[str, ...],
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    raw_value: object = explicit
    if raw_value is None:
        for env_name in env_names:
            env_value = os.getenv(env_name, "").strip()
            if env_value:
                raw_value = env_value
                break
    if raw_value is None:
        raw_value = default
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))
