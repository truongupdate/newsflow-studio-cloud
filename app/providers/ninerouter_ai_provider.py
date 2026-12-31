from __future__ import annotations

from collections.abc import Callable
from typing import Any

import requests

from app.core.http_retry import is_retryable_http_status, run_with_retry
from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.providers.openai_compatible_chat import DEFAULT_SYSTEM_PROMPT

NINEROUTER_AI_BASE_URL = "https://api.trannhatcse.tokyo/v1"
NINEROUTER_AI_MODEL = "cx/gpt-5.5"
NINEROUTER_AI_TIMEOUT_SECONDS = 300
NINEROUTER_AI_RETRY_ATTEMPTS = 3


class NineRouterAiProvider(AiProviderBase):
    """AI provider for the public 9Router online Responses endpoint."""

    name = "ai_9router"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = NINEROUTER_AI_BASE_URL,
        model: str = NINEROUTER_AI_MODEL,
        on_retry: Callable[[str], None] | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or NINEROUTER_AI_BASE_URL).strip().rstrip("/")
        self.model = (model or NINEROUTER_AI_MODEL).strip()
        self._on_retry = on_retry

    def generate(self, request: AiRequest) -> AiResponse:
        if not self.api_key:
            raise RuntimeError("Chua nhap AI 9router API key.")
        if not self.base_url:
            raise RuntimeError("Chua cau hinh AI 9router base URL.")
        if not self.model:
            raise RuntimeError("Chua cau hinh AI 9router model.")

        payload = {
            "model": self.model,
            "instructions": request.system or DEFAULT_SYSTEM_PROMPT,
            "input": request.prompt,
            "temperature": request.temperature,
            "max_output_tokens": request.max_tokens,
        }
        response = run_with_retry(
            lambda: requests.post(
                self._responses_url(),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=NINEROUTER_AI_TIMEOUT_SECONDS,
            ),
            attempts=NINEROUTER_AI_RETRY_ATTEMPTS,
            context=self.name,
            should_retry_result=lambda resp: is_retryable_http_status(
                getattr(resp, "status_code", 0)
            ),
            on_retry=self._on_retry,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"AI 9router HTTP {response.status_code}: {response.text[:800]}")

        data = response.json()
        text = _extract_responses_text(data)
        return AiResponse(text=text.strip(), provider=self.name, usage=_responses_usage(data))

    def _responses_url(self) -> str:
        if self.base_url.endswith("/responses"):
            return self.base_url
        return f"{self.base_url}/responses"


def _extract_responses_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    output_text = data.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text

    parts: list[str] = []
    for output_item in data.get("output") or []:
        if not isinstance(output_item, dict):
            continue
        content = output_item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for content_item in content:
            if not isinstance(content_item, dict):
                continue
            text = content_item.get("text")
            if isinstance(text, str):
                parts.append(text)
            elif isinstance(text, dict):
                nested = text.get("value") or text.get("text")
                if isinstance(nested, str):
                    parts.append(nested)
    return "\n".join(part.strip() for part in parts if part and part.strip())


def _responses_usage(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None
    usage = data.get("usage")
    return usage if isinstance(usage, dict) else None
