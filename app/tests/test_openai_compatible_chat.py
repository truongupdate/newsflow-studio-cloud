from __future__ import annotations

import pytest

import app.core.http_retry as http_retry
import app.providers.openai_compatible_chat as chat_module
import app.providers.ninerouter_ai_provider as ninerouter_module
from app.providers.ai_base import AiRequest
from app.providers.custom_ai_provider import CustomAiProvider
from app.providers.ninerouter_ai_provider import NineRouterAiProvider
from app.providers.openai_provider import OpenAiProvider


class FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = ""):
        self._payload = payload if payload is not None else {}
        self.status_code = status_code
        self.text = text

    def json(self):
        return self._payload


def _ok_payload(content: str = "hello") -> dict:
    return {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 3}}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)


def test_openai_provider_success(monkeypatch):
    captured = {}

    def fake_post(url, *, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResponse(_ok_payload("xin chao"))

    monkeypatch.setattr(chat_module.requests, "post", fake_post)

    provider = OpenAiProvider("key-123", model="gpt-4.1-mini")
    result = provider.generate(AiRequest(prompt="hi", system="be nice"))

    assert result.text == "xin chao"
    assert result.provider == "openai"
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer key-123"
    assert captured["json"]["messages"][0] == {"role": "system", "content": "be nice"}


def test_openai_provider_retries_transient_500_then_succeeds(monkeypatch):
    calls = {"count": 0}
    retries: list[str] = []

    def fake_post(url, *, headers, json, timeout):
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResponse({"error": "server"}, status_code=503, text="overloaded")
        return FakeResponse(_ok_payload("ok"))

    monkeypatch.setattr(chat_module.requests, "post", fake_post)

    provider = OpenAiProvider("key", on_retry=retries.append)
    result = provider.generate(AiRequest(prompt="hi"))

    assert result.text == "ok"
    assert calls["count"] == 2
    assert retries and "503" in retries[0]


def test_openai_provider_does_not_retry_client_error(monkeypatch):
    calls = {"count": 0}

    def fake_post(url, *, headers, json, timeout):
        calls["count"] += 1
        return FakeResponse({"error": "bad request"}, status_code=400, text="bad request")

    monkeypatch.setattr(chat_module.requests, "post", fake_post)

    provider = OpenAiProvider("key")
    with pytest.raises(RuntimeError, match="OpenAI HTTP 400"):
        provider.generate(AiRequest(prompt="hi"))
    assert calls["count"] == 1


def test_openai_provider_requires_api_key():
    provider = OpenAiProvider("")
    with pytest.raises(RuntimeError, match="OpenAI API key"):
        provider.generate(AiRequest(prompt="hi"))


def test_custom_provider_normalizes_endpoint(monkeypatch):
    seen_urls: list[str] = []

    def fake_post(url, *, headers, json, timeout):
        seen_urls.append(url)
        return FakeResponse(_ok_payload())

    monkeypatch.setattr(chat_module.requests, "post", fake_post)

    cases = {
        "https://api.example.com": "https://api.example.com/v1/chat/completions",
        "https://api.example.com/v1": "https://api.example.com/v1/chat/completions",
        "https://api.example.com/v1/chat/completions": "https://api.example.com/v1/chat/completions",
    }
    for endpoint, expected in cases.items():
        seen_urls.clear()
        CustomAiProvider(endpoint, "tok").generate(AiRequest(prompt="hi"))
        assert seen_urls == [expected]


def test_custom_provider_requires_endpoint():
    provider = CustomAiProvider("", "tok")
    with pytest.raises(RuntimeError, match="Custom AI endpoint"):
        provider.generate(AiRequest(prompt="hi"))


def test_custom_provider_omits_auth_header_without_key(monkeypatch):
    captured = {}

    def fake_post(url, *, headers, json, timeout):
        captured["headers"] = headers
        return FakeResponse(_ok_payload())

    monkeypatch.setattr(chat_module.requests, "post", fake_post)

    CustomAiProvider("https://api.example.com/v1", "").generate(AiRequest(prompt="hi"))
    assert "Authorization" not in captured["headers"]

def test_ninerouter_ai_provider_posts_responses_payload(monkeypatch):
    captured = {}

    def fake_post(url, *, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResponse({"output_text": "OK", "usage": {"total_tokens": 4}})

    monkeypatch.setattr(ninerouter_module.requests, "post", fake_post)

    provider = NineRouterAiProvider(
        "router-key",
        base_url="https://api.trannhatcse.tokyo/v1",
        model="cx/gpt-5.5",
    )
    result = provider.generate(AiRequest(prompt="hi", system="be direct", max_tokens=32))

    assert result.text == "OK"
    assert result.provider == "ai_9router"
    assert captured["url"] == "https://api.trannhatcse.tokyo/v1/responses"
    assert captured["headers"]["Authorization"] == "Bearer router-key"
    assert captured["json"]["model"] == "cx/gpt-5.5"
    assert captured["json"]["instructions"] == "be direct"
    assert captured["json"]["input"] == "hi"
    assert captured["json"]["max_output_tokens"] == 32

def test_ninerouter_ai_provider_requires_key():
    provider = NineRouterAiProvider("")

    with pytest.raises(RuntimeError, match="AI 9router API key"):
        provider.generate(AiRequest(prompt="hi"))
