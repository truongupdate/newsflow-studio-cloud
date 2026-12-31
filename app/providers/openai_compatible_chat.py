from __future__ import annotations

from collections.abc import Callable

import requests

from app.core.http_retry import is_retryable_http_status, run_with_retry
from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse

DEFAULT_SYSTEM_PROMPT = "You are a concise video automation assistant."
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_RETRY_ATTEMPTS = 3


class OpenAiCompatibleChatProvider(AiProviderBase):
    """Shared base for providers that speak the OpenAI ``/chat/completions`` wire.

    OpenAI and Custom (self-hosted/OpenAI-compatible) providers previously each
    re-implemented the identical request/parse logic with no retry. This base
    centralizes the payload, transient-failure retry (429/5xx/timeout/connection)
    with exponential backoff, and response parsing. Subclasses provide the URL,
    auth headers, and a missing-config check.
    """

    name = "openai_compatible_chat"
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    retry_attempts: int = DEFAULT_RETRY_ATTEMPTS
    error_label: str = "OpenAI"

    def __init__(self, model: str, *, on_retry: Callable[[str], None] | None = None):
        self.model = model
        self._on_retry = on_retry

    # --- Subclass hooks --------------------------------------------------------
    def _completions_url(self) -> str:
        raise NotImplementedError

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _ensure_configured(self) -> None:
        """Raise a clear RuntimeError if the provider is not configured."""
        return None

    # --- Core flow -------------------------------------------------------------
    def generate(self, request: AiRequest) -> AiResponse:
        self._ensure_configured()
        url = self._completions_url()
        headers = {"Content-Type": "application/json", **self._headers()}
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system or DEFAULT_SYSTEM_PROMPT},
                {"role": "user", "content": request.prompt},
            ],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }

        response = run_with_retry(
            lambda: requests.post(url, headers=headers, json=payload, timeout=self.timeout_seconds),
            attempts=self.retry_attempts,
            context=self.name,
            should_retry_result=lambda resp: is_retryable_http_status(getattr(resp, "status_code", 0)),
            on_retry=self._on_retry,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"{self.error_label} HTTP {response.status_code}: {response.text[:800]}")
        data = response.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
        return AiResponse(text=content.strip(), provider=self.name, usage=data.get("usage"))
