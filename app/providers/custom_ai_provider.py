from __future__ import annotations

from collections.abc import Callable

from app.providers.openai_compatible_chat import OpenAiCompatibleChatProvider


class CustomAiProvider(OpenAiCompatibleChatProvider):
    name = "custom"
    error_label = "Custom AI"

    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        model: str = "default",
        *,
        on_retry: Callable[[str], None] | None = None,
    ):
        super().__init__(model, on_retry=on_retry)
        self.endpoint = (endpoint or "").strip().rstrip("/")
        self.api_key = api_key

    def _completions_url(self) -> str:
        url = self.endpoint
        if url.endswith("/chat/completions") or url.endswith("/v1/chat/completions"):
            return url
        return f"{url}/chat/completions" if url.endswith("/v1") else f"{url}/v1/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _ensure_configured(self) -> None:
        if not self.endpoint:
            raise RuntimeError("Chưa cấu hình Custom AI endpoint trong Settings.")
