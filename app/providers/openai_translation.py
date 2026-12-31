from __future__ import annotations

from app.providers.openai_provider import OpenAiProvider
from app.providers.translation_base import AiClientTranslationProvider


class OpenAiTranslationProvider(AiClientTranslationProvider):
    name = "openai"
    chunk_progress_message = "openai chunk"

    def __init__(
        self, api_key: str, model: str = "gpt-4.1-mini", *, enable_cache: bool = True, smooth_vietnamese: bool = True
    ):
        self.api_key = api_key
        self.model = model
        super().__init__(
            OpenAiProvider(api_key, model=model),
            enable_cache=enable_cache,
            smooth_vietnamese=smooth_vietnamese,
        )

    def validate_config(self) -> bool:
        return bool(self.api_key)

    def _not_configured_message(self) -> str:
        return "Chua nhap OpenAI API key."
