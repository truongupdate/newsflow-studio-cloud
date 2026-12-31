from __future__ import annotations

from app.providers.google_web_translation import GoogleWebTranslationProvider


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_google_web_provider_batches_with_delimiter(monkeypatch):
    captured = {}

    def fake_get(url, *, params, timeout):
        captured["url"] = url
        captured["params"] = params
        captured["timeout"] = timeout
        return FakeResponse([[["mot\n###REVIEWPHIM_LINE###\nhai", params["q"], None, None]]])

    import requests

    monkeypatch.setattr(requests, "get", fake_get)
    provider = GoogleWebTranslationProvider(timeout=7, enable_cache=False)

    assert provider.translate_texts(["one", "two"], "en", "vi") == ["mot", "hai"]
    assert captured["params"]["sl"] == "en"
    assert captured["params"]["tl"] == "vi"
    assert captured["timeout"] == 7


def test_google_web_provider_maps_chinese_code(monkeypatch):
    captured = {}

    def fake_get(url, *, params, timeout):
        del url, timeout
        captured["params"] = params
        return FakeResponse([[["xin chao", params["q"], None, None]]])

    import requests

    monkeypatch.setattr(requests, "get", fake_get)
    provider = GoogleWebTranslationProvider(enable_cache=False)

    assert provider.translate_texts(["\u4f60\u597d"], "zh", "vi") == ["xin chao"]
    assert captured["params"]["sl"] == "zh-CN"
