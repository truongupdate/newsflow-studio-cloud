from __future__ import annotations

from collections.abc import Callable

from app.providers.openai_compatible_chat import OpenAiCompatibleChatProvider


class OpenAiProvider(OpenAiCompatibleChatProvider):
    name = "openai"
    error_label = "OpenAI"

    def __init__(self, api_key: str, model: str = "gpt-4.1-mini", *, on_retry: Callable[[str], None] | None = None):
        super().__init__(model, on_retry=on_retry)
        self.api_key = api_key

    def _completions_url(self) -> str:
        return "https://api.openai.com/v1/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _ensure_configured(self) -> None:
        if not self.api_key:
            raise RuntimeError("Chưa cấu hình OpenAI API key.")
