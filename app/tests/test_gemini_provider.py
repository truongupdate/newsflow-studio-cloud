from __future__ import annotations

import json

from app.providers.ai_base import AiRequest
from app.providers.gemini_provider import GeminiProvider
from app.providers.gemini_translation import GeminiTranslationProvider


class FakeResponse:
    def __init__(self, status_code: int, payload: dict, headers: dict | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers = headers or {}

    def json(self) -> dict:
        return self._payload


def test_gemini_provider_falls_back_from_removed_model(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kwargs):
        assert "models" in url
        return FakeResponse(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            },
        )

    def fake_post(url, **kwargs):
        calls.append(url)
        if "gemini-1.5-flash" in url:
            return FakeResponse(
                404,
                {"error": {"status": "NOT_FOUND", "message": "model not found"}},
            )
        return FakeResponse(
            200,
            {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"totalTokenCount": 1},
            },
        )

    monkeypatch.setattr("app.providers.gemini_provider.requests.get", fake_get)
    monkeypatch.setattr("app.providers.gemini_provider.requests.post", fake_post)

    response = GeminiProvider("test-key", model="gemini-1.5-flash").generate(
        AiRequest(prompt="ping")
    )

    assert response.text == "OK"
    assert response.usage["model"] == "gemini-2.5-flash"
    assert any("gemini-1.5-flash" in call for call in calls)
    assert any("gemini-2.5-flash" in call for call in calls)


def test_gemini_provider_falls_back_from_high_demand(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kwargs):
        assert "models" in url
        return FakeResponse(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-2.5-flash-lite",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            },
        )

    def fake_post(url, **kwargs):
        calls.append(url)
        if "gemini-2.5-flash:" in url:
            return FakeResponse(
                503,
                {
                    "error": {
                        "status": "UNAVAILABLE",
                        "message": "This model is currently experiencing high demand.",
                    }
                },
            )
        return FakeResponse(
            200,
            {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"totalTokenCount": 1},
            },
        )

    monkeypatch.setattr("app.providers.gemini_provider.time.sleep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("app.providers.gemini_provider.requests.get", fake_get)
    monkeypatch.setattr("app.providers.gemini_provider.requests.post", fake_post)

    response = GeminiProvider("test-key", model="gemini-2.5-flash").generate(
        AiRequest(prompt="ping")
    )

    assert response.text == "OK"
    assert response.usage["model"] == "gemini-2.5-flash-lite"
    assert sum("gemini-2.5-flash:" in call for call in calls) == 2
    assert any("gemini-2.5-flash-lite" in call for call in calls)


def test_gemini_provider_does_not_fallback_across_models_on_rate_limit(monkeypatch):
    calls: list[str] = []
    sleeps: list[float] = []

    def fake_get(url, **kwargs):
        assert "models" in url
        return FakeResponse(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-2.5-flash-lite",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            },
        )

    def fake_post(url, **kwargs):
        calls.append(url)
        return FakeResponse(
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Too many requests"}},
            headers={"Retry-After": "1"},
        )

    monkeypatch.setattr(
        "app.providers.gemini_provider.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )
    monkeypatch.setattr("app.providers.gemini_provider.requests.get", fake_get)
    monkeypatch.setattr("app.providers.gemini_provider.requests.post", fake_post)

    try:
        GeminiProvider("test-key", model="gemini-2.5-flash").generate(
            AiRequest(prompt="ping")
        )
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("Expected rate limit failure")

    assert "HTTP 429" in message
    assert "Không thử tiếp" in message
    assert len(calls) == 3
    assert all("gemini-2.5-flash:" in call for call in calls)
    assert not any("gemini-2.5-flash-lite" in call for call in calls)
    assert sleeps == [1.0, 1.0]

def test_gemini_provider_respects_request_timeout_arguments(monkeypatch):
    captured: dict[str, list[int]] = {"get": [], "post": []}

    def fake_get(url, **kwargs):
        assert "models" in url
        captured["get"].append(kwargs["timeout"])
        return FakeResponse(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            },
        )

    def fake_post(url, **kwargs):
        assert "gemini-2.5-flash" in url
        captured["post"].append(kwargs["timeout"])
        return FakeResponse(
            200,
            {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"totalTokenCount": 1},
            },
        )

    monkeypatch.setattr("app.providers.gemini_provider.requests.get", fake_get)
    monkeypatch.setattr("app.providers.gemini_provider.requests.post", fake_post)

    response = GeminiProvider("test-key", timeout=45, list_timeout=12).generate(
        AiRequest(prompt="ping")
    )

    assert response.text == "OK"
    assert captured == {"get": [12], "post": [45]}

def test_gemini_translation_provider_defaults_to_shorter_interactive_timeouts(monkeypatch):
    monkeypatch.delenv("GEMINI_TRANSLATION_TIMEOUT", raising=False)
    monkeypatch.delenv("GEMINI_MODEL_LIST_TIMEOUT", raising=False)
    monkeypatch.delenv("AI_TRANSLATION_TIMEOUT", raising=False)

    provider = GeminiTranslationProvider("test-key", enable_cache=False)

    assert provider.timeout == 45
    assert provider.model_list_timeout == 15
    assert provider._provider.timeout == 45
    assert provider._provider.list_timeout == 15

def test_gemini_translation_provider_accepts_timeout_env_override(monkeypatch):
    monkeypatch.setenv("GEMINI_TRANSLATION_TIMEOUT", "75")
    monkeypatch.setenv("GEMINI_MODEL_LIST_TIMEOUT", "20")

    provider = GeminiTranslationProvider("test-key", enable_cache=False)

    assert provider.timeout == 75
    assert provider.model_list_timeout == 20
    assert provider._provider.timeout == 75
    assert provider._provider.list_timeout == 20
