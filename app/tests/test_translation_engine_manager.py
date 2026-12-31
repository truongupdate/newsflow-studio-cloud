from __future__ import annotations

import json
import re

import pytest

from app.core.config import ApiSecrets, AppConfig
from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translator import (
    RewriteMode,
    SubtitleTranslator,
    TranslationEngineManager,
    infer_source_language_for_translation,
)
from app.providers.openai_compatible_translation import OpenAICompatibleTranslationProvider
from app.providers.translation_base import (
    TranslationProvider,
    detect_language_from_text,
    is_usable_translation,
    looks_garbled_translation,
    stabilize_vietnamese_subtitle_pronouns,
)
from app.ui.translation_engines import TRANSLATION_ENGINE_CHOICES


class FakeTranslationProvider(TranslationProvider):
    def __init__(self, name: str, *, ready: bool = True, fail: bool = False):
        self.name = name
        self.ready = ready
        self.fail = fail
        self.calls: list[list[str]] = []

    def validate_config(self) -> bool:
        return self.ready

    def supported_languages(self) -> list[str]:
        return ["en", "vi", "zh"]

    def translate_texts(self, texts, source_lang, target_lang, progress_callback=None):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError(f"{self.name} failed")
        return [f"{self.name}:{target_lang}:{text}" for text in texts]


def _srt_indices_from_prompt(prompt: str) -> list[int]:
    lines = str(prompt or "").replace("\r\n", "\n").splitlines()
    indices: list[int] = []
    for offset, line in enumerate(lines[:-1]):
        value = line.strip()
        if value.isdigit() and "-->" in lines[offset + 1]:
            indices.append(int(value))
    if indices:
        return indices
    for line in lines:
        match = re.match(r"^\s*(\d+)\t", line)
        if match:
            indices.append(int(match.group(1)))
    return indices


def _ninerouter_srt_payload(indices: list[int]) -> dict[str, str]:
    return {"output_text": "\n".join(f"{index}\tVI line {index}" for index in indices)}


def test_translation_manager_prefers_gemini_when_key_exists(monkeypatch):
    config = AppConfig(secrets=ApiSecrets(gemini_api_key="key"))
    manager = TranslationEngineManager(config, "auto")
    gemini = FakeTranslationProvider("gemini")
    nllb = FakeTranslationProvider("nllb_ct2")

    monkeypatch.setattr(manager, "_gemini", lambda: gemini)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web", ready=False))
    monkeypatch.setattr(manager, "_nllb", lambda: nllb)
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager.translate_texts(["hello"], "en", "vi") == ["gemini:vi:hello"]
    assert manager.last_provider_name == "gemini"
    assert gemini.calls == [["hello"]]
    assert nllb.calls == []


def test_quality_translation_engine_dropdown_hides_low_context_engines():
    visible_values = {value for _label, value in TRANSLATION_ENGINE_CHOICES}

    assert {"auto", "high_quality_api", "ninerouter", "groq", "openai_compatible", "gemini", "openai"} <= visible_values
    assert "google_web" not in visible_values
    assert "commercial_local" not in visible_values
    assert "madlad400" not in visible_values
    assert "opus_to_vi" not in visible_values
    assert "opus_en_vi" not in visible_values
    assert "fast_offline" not in visible_values
    assert "nllb_ct2" not in visible_values
    assert "hybrid_review" not in visible_values
    assert "argos" not in visible_values
    assert "libretranslate" not in visible_values
    assert "custom" not in visible_values


def test_translation_manager_nllb_mode_no_longer_quality_default(monkeypatch):
    config = AppConfig()
    manager = TranslationEngineManager(config, "nllb_ct2")

    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2", ready=False))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos"))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager._candidate_providers("nllb_ct2") == []


def test_translation_manager_quality_mode_fails_closed_when_first_ready_engine_fails(monkeypatch):
    monkeypatch.delenv("NINEROUTER_API_KEY", raising=False)
    monkeypatch.delenv("KROUTER_API_KEY", raising=False)
    config = AppConfig(secrets=ApiSecrets(gemini_api_key="key"))
    manager = TranslationEngineManager(config, "auto")
    gemini = FakeTranslationProvider("gemini", fail=True)

    monkeypatch.setattr(manager, "_gemini", lambda: gemini)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web", ready=False))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2"))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    try:
        manager.translate_texts(["hello"], "en", "vi")
    except RuntimeError as exc:
        assert "gemini failed" in str(exc)
    else:
        raise AssertionError("quality mode should not silently fall back to low-context engines")
    assert gemini.calls == [["hello"]]


def test_translation_manager_auto_without_quality_api_returns_no_candidates(monkeypatch):
    monkeypatch.delenv("NINEROUTER_API_KEY", raising=False)
    monkeypatch.delenv("KROUTER_API_KEY", raising=False)
    config = AppConfig()
    manager = TranslationEngineManager(config, "auto")

    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web"))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2"))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager._candidate_providers("auto") == []


def test_translation_manager_auto_does_not_fallback_to_low_context_engines(monkeypatch):
    monkeypatch.delenv("NINEROUTER_API_KEY", raising=False)
    monkeypatch.delenv("KROUTER_API_KEY", raising=False)
    config = AppConfig()
    manager = TranslationEngineManager(config, "auto")

    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web"))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2"))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos"))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate"))

    assert manager._candidate_providers("auto") == []


def test_translation_manager_groq_does_not_fallback_to_low_context_engines(monkeypatch):
    config = AppConfig(
        openai_compatible_base_url="https://api.groq.com/openai/v1",
        secrets=ApiSecrets(groq_api_key="key"),
    )
    manager = TranslationEngineManager(config, "groq")
    api_provider = FakeTranslationProvider("groq")

    monkeypatch.setattr(manager, "_openai_compatible", lambda: api_provider)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web"))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2"))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos"))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate"))

    assert manager._candidate_providers("groq") == [api_provider]


def test_translation_manager_commercial_local_prefers_madlad_then_opus(monkeypatch):
    config = AppConfig()
    manager = TranslationEngineManager(config, "commercial_local")
    madlad = FakeTranslationProvider("madlad400")
    opus = FakeTranslationProvider("local_auto_vi")

    monkeypatch.setattr(manager, "_madlad", lambda: madlad)
    monkeypatch.setattr(manager, "_local_auto_vi", lambda: opus)

    assert manager.translate_texts(["hello"], "en", "vi") == ["madlad400:vi:hello"]
    assert manager.last_provider_name == "madlad400"
    assert madlad.calls == [["hello"]]
    assert opus.calls == []


def test_translation_manager_commercial_local_falls_back_to_opus(monkeypatch):
    config = AppConfig()
    manager = TranslationEngineManager(config, "commercial_local")
    opus = FakeTranslationProvider("local_auto_vi")

    monkeypatch.setattr(manager, "_madlad", lambda: FakeTranslationProvider("madlad400", ready=False))
    monkeypatch.setattr(manager, "_local_auto_vi", lambda: opus)

    assert manager.translate_texts(["hello"], "en", "vi") == ["local_auto_vi:vi:hello"]
    assert manager.last_provider_name == "local_auto_vi"


def test_translation_manager_explicit_opus_uses_opus_provider(monkeypatch):
    config = AppConfig()
    manager = TranslationEngineManager(config, "opus_to_vi")
    opus = FakeTranslationProvider("opus_to_vi")
    nllb = FakeTranslationProvider("nllb_ct2")

    monkeypatch.setattr(manager, "_opus_to_vi", lambda: opus)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web", ready=False))
    monkeypatch.setattr(manager, "_nllb", lambda: nllb)
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager.translate_texts(["hello"], "en", "vi") == ["opus_to_vi:vi:hello"]
    assert manager.last_provider_name == "opus_to_vi"
    assert nllb.calls == []


def test_translation_manager_explicit_openai_compatible_uses_provider(monkeypatch):
    config = AppConfig(secrets=ApiSecrets(openai_compatible_api_key="key"))
    manager = TranslationEngineManager(config, "openai_compatible")
    api_provider = FakeTranslationProvider("openai_compatible")

    monkeypatch.setattr(manager, "_openai_compatible", lambda: api_provider)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web", ready=False))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2", ready=False))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager.translate_texts(["hello"], "en", "vi") == ["openai_compatible:vi:hello"]
    assert manager.last_provider_name == "openai_compatible"


def test_translation_manager_explicit_ninerouter_uses_responses_provider(monkeypatch):
    config = AppConfig(secrets=ApiSecrets(openai_compatible_api_key="key"))
    manager = TranslationEngineManager(config, "ninerouter")
    api_provider = FakeTranslationProvider("ninerouter")

    monkeypatch.setattr(manager, "_ninerouter", lambda: api_provider)
    monkeypatch.setattr(manager, "_google", lambda: FakeTranslationProvider("google_web", ready=False))
    monkeypatch.setattr(manager, "_nllb", lambda: FakeTranslationProvider("nllb_ct2", ready=False))
    monkeypatch.setattr(manager, "_argos", lambda: FakeTranslationProvider("argos", ready=False))
    monkeypatch.setattr(manager, "_libre", lambda: FakeTranslationProvider("libretranslate", ready=False))

    assert manager.translate_texts(["hello"], "en", "vi") == ["ninerouter:vi:hello"]
    assert manager.last_provider_name == "ninerouter"


def test_translation_manager_system_ai_overrides_requested_engine_with_settings_provider(monkeypatch):
    config = AppConfig(
        ai_provider="openai",
        translation_use_system_ai=True,
        translation_default_engine="google_web",
        secrets=ApiSecrets(openai_api_key="key"),
    )
    manager = TranslationEngineManager(config, "madlad400")
    openai_provider = FakeTranslationProvider("openai")
    madlad_provider = FakeTranslationProvider("madlad400")

    monkeypatch.setattr(manager, "_openai", lambda: openai_provider)
    monkeypatch.setattr(manager, "_madlad", lambda: madlad_provider)

    assert manager.engine == "openai"
    assert manager.translate_texts(["hello"], "en", "vi") == ["openai:vi:hello"]
    assert manager.last_provider_name == "openai"
    assert madlad_provider.calls == []

def test_translation_manager_system_ai_local_uses_local_router(monkeypatch):
    config = AppConfig(ai_provider="local", translation_use_system_ai=True)
    manager = TranslationEngineManager(config, "openai")
    local_router = FakeTranslationProvider("ninerouter_local")

    monkeypatch.setattr(manager, "_ninerouter_local", lambda: local_router)

    assert manager.engine == "ninerouter_local"
    assert manager.translate_texts(["hello"], "en", "vi") == ["ninerouter_local:vi:hello"]
    assert manager.last_provider_name == "ninerouter_local"

def test_openai_compatible_translation_provider_posts_chat_payload(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": '{"segments":[{"index":1,"translation":"Xin chào"}]}'}}]}

    def fake_post(url, *, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret", "https://api.example.com/v1", "cx/gpt-5.5", enable_cache=False
    )
    result = provider.translate_texts(["Hello"], "en", "vi")

    assert result == ["Xin chào"]
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer secret"
    assert captured["json"]["model"] == "cx/gpt-5.5"


def test_openai_compatible_prompt_includes_chinese_game_context_rules(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {"message": {"content": '{"segments":[{"index":1,"translation":"Kinh nho va rau quai non"}]}'}}
                ]
            }

    def fake_post(url, *, headers, json, timeout):
        del url, headers
        captured["json"] = json
        return FakeResponse()

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret", "https://api.example.com/v1", "cx/gpt-5.5", enable_cache=False
    )
    provider.translate_texts(
        ["\u5c0f\u773c\u955c\u52a0\u7edc\u816e\u80e1\uff1f"],
        "zh-CN",
        "vi",
    )

    prompt = captured["json"]["messages"][1]["content"]
    assert "do not translate each subtitle line in isolation" in prompt
    assert "luosaihu" in prompt
    assert "Small Glasses" in prompt
    assert "Tiger" in prompt


def test_ninerouter_translation_provider_posts_responses_payload(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"output_text": '{"segments":[{"index":1,"translation":"Xin chao"}]}'}

    def fake_post(url, *, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    result = provider.translate_texts(["Hello"], "en", "vi")

    assert result == ["Xin chao"]
    assert provider.name == "ninerouter"
    assert captured["url"] == "https://api.trannhatcse.tokyo/v1/responses"
    assert captured["headers"]["Authorization"] == "Bearer secret"
    assert captured["json"]["model"] == "cx/gpt-5.5"
    assert "instructions" in captured["json"]
    assert "input" in captured["json"]
    assert "messages" not in captured["json"]


def test_ninerouter_prompt_includes_requested_rewrite_mode_from_subtitle_translator(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"output_text": "1\n00:00:00,000 --> 00:00:01,200\nCau nay nghe tu nhien hon."}

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        captured["json"] = json
        return FakeResponse()

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    assert "api_contextual_natural" in provider.cache_identity
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "啥情况?")], language="zh")

    translated = SubtitleTranslator(provider, chunk_size=1).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert translated.lines[0].translation == "Cau nay nghe tu nhien hon."
    prompt = captured["json"]["input"]
    assert "Mode: Dich tu nhien" in prompt
    assert "Length policy: Ngắn gọn cho TTS" in prompt
    assert "Do not translate word-by-word" in prompt
    assert "Segments:" not in prompt


def test_ninerouter_subtitle_translator_sends_full_document_in_one_request(monkeypatch):
    calls: list[list[int]] = []
    prompts: list[str] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompts.append(json["input"])
        indices = _srt_indices_from_prompt(json["input"])
        calls.append(indices)
        return FakeResponse(_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "第一句"),
            SubtitleLine(2, 1000, 2000, "第二句"),
            SubtitleLine(3, 2000, 3000, "第三句"),
        ],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=2).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert calls == [[1, 2, 3]]
    assert [line.translation for line in translated.lines] == ["VI line 1", "VI line 2", "VI line 3"]
    assert "Segments:" not in prompts[0]
    assert "Full video context for meaning only" not in prompts[0]
    assert "-->" not in prompts[0]
    assert "\t" in prompts[0]


def test_ninerouter_compact_stt_uses_default_supported_model_without_probe(monkeypatch):
    calls: list[tuple[str, list[int]]] = []

    class FakeResponse:
        def __init__(self, status_code, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        model = json["model"]
        indices = _srt_indices_from_prompt(json["input"])
        calls.append((model, indices))
        if model == "cx/gpt-5.5":
            return FakeResponse(503, text="model overloaded")
        return FakeResponse(200, payload=_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "第一句"),
            SubtitleLine(2, 1000, 2000, "第二句"),
            SubtitleLine(3, 2000, 3000, "第三句"),
        ],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=2).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert calls == [
        ("cx/gpt-5.4", [1, 2, 3]),
    ]
    assert provider.last_model_used == "cx/gpt-5.4"
    assert [line.translation for line in translated.lines] == ["VI line 1", "VI line 2", "VI line 3"]


def test_ninerouter_compact_stt_auto_uses_supported_model_without_line_by_line_retry(monkeypatch):
    calls: list[tuple[str, list[int]]] = []

    class FakeResponse:
        def __init__(self, status_code, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        model = json["model"]
        indices = _srt_indices_from_prompt(json["input"])
        calls.append((model, indices))
        if model == "cx/gpt-5.1-codex-mini" and indices == [1, 2, 3]:
            return FakeResponse(200, payload=_ninerouter_srt_payload([1]))
        return FakeResponse(200, payload=_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "第一句"),
            SubtitleLine(2, 1000, 2000, "第二句"),
            SubtitleLine(3, 2000, 3000, "第三句"),
        ],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=2).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert calls == [("cx/gpt-5.4", [1, 2, 3])]
    assert [line.translation for line in translated.lines] == ["VI line 1", "VI line 2", "VI line 3"]
    assert provider.last_model_used == "cx/gpt-5.4"


def test_ninerouter_repairs_unusable_raw_srt_lines_as_one_group(monkeypatch):
    calls: list[list[int]] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        indices = _srt_indices_from_prompt(json["input"])
        calls.append(indices)
        if indices == [1, 2, 3, 4]:
            return FakeResponse(
                {
                    "output_text": (
                        "1\n00:00:01,000 --> 00:00:02,000\nVI line 1\n\n"
                        "2\n00:00:02,000 --> 00:00:03,000\n还没翻译\n\n"
                        "3\n00:00:03,000 --> 00:00:04,000\n还没翻译\n\n"
                        "4\n00:00:04,000 --> 00:00:05,000\nVI line 4"
                    )
                }
            )
        return FakeResponse(_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "source 2"),
            SubtitleLine(3, 2000, 3000, "source 3"),
            SubtitleLine(4, 3000, 4000, "source 4"),
        ],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=4).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngan gon cho TTS",
    )

    assert calls == [[1, 2, 3, 4], [2, 3]]
    assert [line.translation for line in translated.lines] == ["VI line 1", "VI line 2", "VI line 3", "VI line 4"]


def test_ninerouter_salvages_json_chunk_when_one_line_is_unusable(monkeypatch):
    calls: list[tuple[str, list[int]]] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def _segments_payload(items):
        return {
            "output_text": json.dumps(
                {
                    "segments": items,
                },
                ensure_ascii=False,
            )
        }

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompt = str(json["input"])
        if "Lines:\n" in prompt:
            indices = _srt_indices_from_prompt(prompt)
            calls.append(("raw", indices))
            if indices == [1, 2, 3]:
                return FakeResponse(
                    _segments_payload(
                        [
                            {"index": 1, "translation": "VI line 1"},
                            {"index": 2, "translation": "还没翻译"},
                            {"index": 3, "translation": "VI line 3"},
                        ]
                    )
                )
            if indices == [2]:
                return FakeResponse(_segments_payload([{"index": 2, "translation": "还没翻译"}]))
        items = __import__("json").loads(prompt.split("Segments: ", 1)[1])
        indices = [int(item["index"]) for item in items]
        calls.append(("line", indices))
        return FakeResponse(
            _segments_payload(
                [
                    {
                        "index": 2,
                        "translation": "Bố tôi cứu năm gã nghiện khỏi nhà cháy.",
                        "full_vi": "Bố tôi cứu năm gã nghiện khỏi nhà cháy.",
                        "anchors_preserved": ["năm", "nhà cháy"],
                        "dropped": [],
                        "needs_review": False,
                        "reason": "line_repair",
                    }
                ]
            )
        )

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "My daddy saved five crackheads from a burning building by himself."),
            SubtitleLine(3, 2000, 3000, "source 3"),
        ],
        language="en",
    )

    translated = SubtitleTranslator(provider, chunk_size=3).translate(
        document,
        target_language="vi",
        source_language="en",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert calls == [("raw", [1, 2, 3]), ("raw", [2]), ("line", [2])]
    assert [line.translation for line in translated.lines] == [
        "VI line 1",
        "Bố tôi cứu năm gã nghiện khỏi nhà cháy.",
        "VI line 3",
    ]


def test_ninerouter_individual_line_repair_does_not_fan_out_to_codex_models(monkeypatch):
    compact_calls: list[tuple[str, list[int]]] = []
    line_repair_models: list[str] = []
    line_repair_timeouts: list[tuple[int, int]] = []

    class FakeResponse:
        def __init__(self, status_code=200, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers
        model = json["model"]
        prompt = str(json["input"])
        if "Segments:" in prompt:
            line_repair_models.append(model)
            line_repair_timeouts.append(timeout)
            return FakeResponse(503, text="model overloaded")

        indices = _srt_indices_from_prompt(prompt)
        compact_calls.append((model, indices))
        if indices == [1, 2, 3, 4]:
            return FakeResponse(
                payload={
                    "output_text": "\n".join(
                        [
                            "1\tVI line 1",
                            "2\t\u8fd8\u6ca1\u7ffb\u8bd1",
                            "3\t\u8fd8\u6ca1\u7ffb\u8bd1",
                            "4\tVI line 4",
                        ]
                    )
                }
            )
        if indices == [2, 3]:
            return FakeResponse(payload={"output_text": "2\t\u8fd8\u6ca1\u7ffb\u8bd1\n3\t\u8fd8\u6ca1\u7ffb\u8bd1"})
        return FakeResponse(payload=_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "source 2"),
            SubtitleLine(3, 2000, 3000, "source 3"),
            SubtitleLine(4, 3000, 4000, "source 4"),
        ],
        language="en",
    )

    SubtitleTranslator(provider, chunk_size=4).translate(
        document,
        target_language="vi",
        source_language="en",
        mode=RewriteMode.NATURAL,
        length_policy="Ngan gon cho TTS",
    )

    assert compact_calls == [("cx/gpt-5.4", [1, 2, 3, 4]), ("cx/gpt-5.4", [2, 3])]
    assert line_repair_models == ["cx/gpt-5.4"]
    assert line_repair_timeouts == [(10, 35)]


def test_ninerouter_compact_stt_sends_single_full_request_and_no_duplicate_context(monkeypatch):
    inputs: list[str] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        inputs.append(json["input"])
        indices = _srt_indices_from_prompt(json["input"])
        return FakeResponse(_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "第一句"),
            SubtitleLine(2, 1000, 2000, "第二句"),
            SubtitleLine(3, 2000, 3000, "第三句"),
        ],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=2).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngắn gọn cho TTS",
    )

    assert translated.lines[0].translation == "VI line 1"
    assert len(inputs) == 1
    assert "Segments:" not in inputs[0]
    assert "-->" not in inputs[0]
    assert "\t" in inputs[0]
    assert "Full video context for meaning only" not in inputs[0]


def test_ninerouter_raw_srt_gateway_errors_stop_model_fanout_early(monkeypatch):
    calls: list[str] = []

    class FakeResponse:
        status_code = 502
        text = "Bad gateway"

        def json(self):
            return {}

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        calls.append(json["model"])
        return FakeResponse()

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "source 2"),
            SubtitleLine(3, 2000, 3000, "source 3"),
        ],
        language="en",
    )

    with pytest.raises(RuntimeError, match="failed after model fallback"):
        SubtitleTranslator(provider, chunk_size=3).translate(
            document,
            target_language="vi",
            source_language="en",
            mode=RewriteMode.NATURAL,
            length_policy="Ngan gon cho TTS",
        )

    assert calls == ["cx/gpt-5.4"]


def test_ninerouter_compact_stt_accepts_prefixed_fenced_json_without_probe_retry(monkeypatch):
    calls: list[tuple[str, list[int]]] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        model = json["model"]
        indices = _srt_indices_from_prompt(json["input"])
        calls.append((model, indices))
        entries = [
            {
                "id": str(index),
                "full_vi": f"VI line {index}",
                "anchors_preserved": [],
                "dropped": [],
                "needs_review": False,
                "reason": "ok",
            }
            for index in indices
        ]
        return FakeResponse(
            {"output_text": "Here is the JSON you requested:\n```json\n" + json_module_dumps(entries) + "\n```"}
        )

    def json_module_dumps(value):
        return json.dumps(value, ensure_ascii=False)

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.4",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "source 2"),
            SubtitleLine(3, 2000, 3000, "source 3"),
        ],
        language="en",
    )

    translated = SubtitleTranslator(provider, chunk_size=3).translate(
        document,
        target_language="vi",
        source_language="en",
        mode=RewriteMode.NATURAL,
        length_policy="Ngan gon cho TTS",
    )

    assert [line.translation for line in translated.lines] == ["VI line 1", "VI line 2", "VI line 3"]
    assert calls == [("cx/gpt-5.4", [1, 2, 3])]


def test_ninerouter_compact_stt_auto_uses_fast_shortlist_before_provider_fallback(monkeypatch):
    calls: list[str] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        calls.append(json["model"])
        return FakeResponse({"output_text": "Not JSON and not compact rows either."})

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "source 1"),
            SubtitleLine(2, 1000, 2000, "source 2"),
            SubtitleLine(3, 2000, 3000, "source 3"),
        ],
        language="en",
    )

    with pytest.raises(RuntimeError, match="failed after model fallback"):
        SubtitleTranslator(provider, chunk_size=3).translate(
            document,
            target_language="vi",
            source_language="en",
            mode=RewriteMode.NATURAL,
            length_policy="Ngan gon cho TTS",
        )

    assert calls == ["cx/gpt-5.4"]


def test_ninerouter_long_document_uses_large_raw_srt_chunks_not_line_by_line(monkeypatch):
    calls: list[list[int]] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        indices = _srt_indices_from_prompt(json["input"])
        calls.append(indices)
        return FakeResponse(_ninerouter_srt_payload(indices))

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "cx/gpt-5.5",
        enable_cache=False,
        wire_api="responses",
    )
    document = SubtitleDocument(
        [SubtitleLine(index, index * 1000, index * 1000 + 800, f"source line {index}") for index in range(1, 182)],
        language="zh",
    )

    translated = SubtitleTranslator(provider, chunk_size=2).translate(
        document,
        target_language="vi",
        source_language="zh",
        mode=RewriteMode.NATURAL,
        length_policy="Ngan gon cho TTS",
    )

    assert [len(call) for call in calls] == [90, 90, 1]
    assert calls[0] == list(range(1, 91))
    assert calls[1] == list(range(91, 181))
    assert calls[2] == [181]
    assert translated.lines[180].translation == "VI line 181"


def test_ninerouter_translation_provider_auto_switches_model_on_error(monkeypatch):
    calls: list[str] = []

    class FakeResponse:
        def __init__(self, status_code, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        model = json["model"]
        calls.append(model)
        if model == "cx/gpt-5.4":
            return FakeResponse(503, text="model overloaded")
        return FakeResponse(200, payload={"output_text": '{"segments":[{"index":1,"translation":"Xin chao"}]}'})

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)

    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )
    result = provider.translate_texts(["Hello"], "en", "vi")

    assert result == ["Xin chao"]
    assert calls[:2] == ["cx/gpt-5.4", "cx/gpt-5.5"]


def test_ninerouter_translation_provider_uses_longer_request_timeouts(monkeypatch):
    monkeypatch.delenv("NINEROUTER_TRANSLATION_TIMEOUT", raising=False)
    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )

    assert provider.timeout == 240
    assert provider._request_timeout_seconds([{"index": 1, "text": "hello"}]) == 60
    assert provider._request_timeout_seconds([{"index": 1, "text": "a"}] * 4) == 90
    assert provider._request_timeout_seconds([{"index": 1, "text": "a"}] * 12) == 150
    assert provider._request_timeout_seconds([{"index": 1, "text": "a"}] * 50) == 240
    assert provider._attempts_per_model([{"index": 1, "text": "a"}] * 50) == 1


def test_ninerouter_compact_stt_short_clip_timeout_is_capped_for_fast_fallback(monkeypatch):
    monkeypatch.delenv("NINEROUTER_TRANSLATION_TIMEOUT", raising=False)
    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )

    assert provider._raw_srt_timeout_seconds([{"index": index, "text": "a"} for index in range(22)]) <= 35


def test_ninerouter_translation_provider_accepts_higher_timeout_override(monkeypatch):
    monkeypatch.setenv("NINEROUTER_TRANSLATION_TIMEOUT", "150")
    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.trannhatcse.tokyo/v1",
        "auto",
        enable_cache=False,
        wire_api="responses",
    )

    assert provider.timeout == 150
    assert provider._request_timeout_seconds([{"index": 1, "text": "a"}] * 50) == 150


def test_groq_openai_compatible_provider_defaults_to_long_timeout(monkeypatch):
    monkeypatch.delenv("AI_TRANSLATION_TIMEOUT", raising=False)
    provider = OpenAICompatibleTranslationProvider(
        "secret",
        "https://api.groq.com/openai/v1",
        "",
        enable_cache=False,
    )

    assert provider.timeout == 300
    assert provider._request_timeout_seconds([{"index": 1, "text": "a"}] * 50) == 300


def test_ninerouter_auto_model_excludes_image_models_for_translation():
    from app.providers.openai_compatible_translation import NINEROUTER_ALL_MODELS, NINEROUTER_MODEL_CANDIDATES

    assert "cx/gpt-5.4-image" in NINEROUTER_ALL_MODELS
    assert "cx/gpt-5.3-image" in NINEROUTER_ALL_MODELS
    assert "cx/gpt-5.3-codex" in NINEROUTER_ALL_MODELS
    assert "cx/gpt-5.4-image" not in NINEROUTER_MODEL_CANDIDATES
    assert "cx/gpt-5.3-image" not in NINEROUTER_MODEL_CANDIDATES
    assert all("codex" not in model for model in NINEROUTER_MODEL_CANDIDATES)


def test_openai_compatible_translation_repairs_missing_line_in_100_item_srt(monkeypatch):
    calls: list[list[int]] = []

    class FakeResponse:
        status_code = 200
        text = ""

        def __init__(self, content: str):
            self._content = content

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompt = json["messages"][1]["content"]
        items = json_module_loads(prompt.split("Segments: ", 1)[1])
        indices = [int(item["index"]) for item in items]
        calls.append(indices)
        response_items = items
        if len(items) == 50 and indices[0] == 1:
            response_items = [item for item in items if int(item["index"]) != 17]
        segments = [
            {"index": int(item["index"]), "translation": f"VI line {int(item['index'])}"} for item in response_items
        ]
        return FakeResponse(json_module_dumps({"segments": segments}))

    def json_module_loads(value: str):
        return json.loads(value)

    def json_module_dumps(value):
        return json.dumps(value)

    monkeypatch.setattr("app.providers.openai_compatible_translation.requests.post", fake_post)
    provider = OpenAICompatibleTranslationProvider(
        "secret", "https://api.example.com/v1", "cx/gpt-5.5", enable_cache=False
    )
    items = [
        {"index": index, "start_ms": index * 1000, "end_ms": index * 1000 + 800, "text": f"source {index}"}
        for index in range(1, 101)
    ]

    translated = provider.translate_srt_items(items, "en", "vi", chunk_size=50)

    assert len(translated) == 100
    assert translated[16]["translation"] == "VI line 17"
    assert translated[16]["start_ms"] == 17_000
    assert translated[16]["end_ms"] == 17_800
    assert calls[0] == list(range(1, 51))
    assert calls[1:51] == [[index] for index in range(1, 51)]
    assert calls[51] == list(range(51, 101))


def test_subtitle_translator_can_resume_from_chunk_file(tmp_path):
    provider = FakeTranslationProvider("fake")
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "one"),
            SubtitleLine(2, 1000, 2000, "two"),
        ],
        language="en",
    )
    resume_path = tmp_path / "resume.json"

    translated = SubtitleTranslator(
        provider,
        chunk_size=1,
        resume_enabled=True,
        resume_path=resume_path,
    ).translate(document, target_language="vi")

    assert resume_path.exists()
    assert [line.translation for line in translated.lines] == ["fake:vi:one", "fake:vi:two"]

    failing_provider = FakeTranslationProvider("fail")
    failing_provider.translate_texts = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("should not run"))
    resumed = SubtitleTranslator(
        failing_provider,
        chunk_size=1,
        resume_enabled=True,
        resume_path=resume_path,
    ).translate(document, target_language="vi")

    assert [line.translation for line in resumed.lines] == ["fake:vi:one", "fake:vi:two"]


def test_subtitle_translator_falls_back_line_by_line_when_chunk_fails():
    class ChunkFailProvider(FakeTranslationProvider):
        def translate_texts(self, texts, source_lang, target_lang, progress_callback=None):
            del source_lang, progress_callback
            self.calls.append(list(texts))
            if len(texts) > 1:
                raise RuntimeError("chunk failed")
            return [f"{target_lang}:{text}" for text in texts]

    provider = ChunkFailProvider("chunk_fail")
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "one"),
            SubtitleLine(2, 1000, 2000, "two"),
        ],
        language="en",
    )

    translated = SubtitleTranslator(provider, chunk_size=2, max_retries=1).translate(document, target_language="vi")

    assert provider.calls == [["one", "two"], ["one"], ["two"]]
    assert [line.translation for line in translated.lines] == ["vi:one", "vi:two"]


def test_subtitle_translator_resumes_after_mid_chunk_failure(tmp_path):
    class FailingAfterFirstChunkProvider(FakeTranslationProvider):
        def translate_texts(self, texts, source_lang, target_lang, progress_callback=None):
            del source_lang, progress_callback
            self.calls.append(list(texts))
            if "three" in texts:
                raise RuntimeError("network down")
            return [f"{target_lang}:{text}" for text in texts]

    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "one"),
            SubtitleLine(2, 1000, 2000, "two"),
            SubtitleLine(3, 2000, 3000, "three"),
            SubtitleLine(4, 3000, 4000, "four"),
        ],
        language="en",
    )
    resume_path = tmp_path / "resume.json"
    failing_provider = FailingAfterFirstChunkProvider("fail_mid")

    try:
        SubtitleTranslator(
            failing_provider,
            chunk_size=2,
            resume_enabled=True,
            resume_path=resume_path,
            max_retries=1,
        ).translate(document, target_language="vi")
    except RuntimeError:
        pass
    else:
        raise AssertionError("translation should fail after saving the first chunk")

    assert resume_path.exists()
    assert failing_provider.calls[:2] == [["one", "two"], ["three", "four"]]

    success_provider = FakeTranslationProvider("resume_ok")
    resumed = SubtitleTranslator(
        success_provider,
        chunk_size=2,
        resume_enabled=True,
        resume_path=resume_path,
        max_retries=1,
    ).translate(document, target_language="vi")

    assert success_provider.calls == [["three", "four"]]
    assert [line.translation for line in resumed.lines] == [
        "vi:one",
        "vi:two",
        "resume_ok:vi:three",
        "resume_ok:vi:four",
    ]


def test_subtitle_translator_handles_1000_lines_in_chunks():
    provider = FakeTranslationProvider("bulk")
    document = SubtitleDocument(
        [SubtitleLine(index, index * 1000, index * 1000 + 800, f"line {index}") for index in range(1, 1001)],
        language="en",
    )
    progress: list[tuple[int, int]] = []

    translated = SubtitleTranslator(provider, chunk_size=50).translate(
        document,
        target_language="vi",
        on_progress=lambda done, total: progress.append((done, total)),
    )

    assert len(translated.lines) == 1000
    assert translated.lines[999].index == 1000
    assert translated.lines[999].translation == "bulk:vi:line 1000"
    assert progress[-1] == (20, 20)


def test_infer_source_language_ignores_target_language_after_reload():
    document = SubtitleDocument(
        [
            SubtitleLine(
                1, 0, 1000, "Tell me, how often do you use technology?", "Ban dung cong nghe thuong xuyen khong?"
            ),
            SubtitleLine(2, 1000, 2000, "Yesterday, I used Google Maps.", "Hom qua toi dung Google Maps."),
        ],
        language="Vietnamese",
    )

    assert infer_source_language_for_translation(document, "Vietnamese") == "en"


def test_infer_source_language_overrides_wrong_cjk_choice_for_latin_text():
    document = SubtitleDocument(
        [SubtitleLine(1, 0, 1000, "Tell me, how often do you use technology?")],
        language="en",
    )

    assert infer_source_language_for_translation(document, "Vietnamese", "Chinese") == "en"


def test_pinyin_like_transcript_stays_chinese_source():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "Ni Zai Jin Lai Ba"),
            SubtitleLine(2, 1000, 2000, "Mei Shi"),
            SubtitleLine(3, 2000, 3000, "Wo Men Zai Qu Kan Kan"),
        ],
        language="en",
    )

    assert detect_language_from_text(" ".join(line.text for line in document.lines)) == "zh"
    assert infer_source_language_for_translation(document, "Vietnamese") == "zh"
    assert infer_source_language_for_translation(document, "Vietnamese", "Chinese") == "Chinese"


def test_vietnamese_quality_rejects_pinyin_and_mojibake():
    assert looks_garbled_translation("Ni Zai Jin Lai Ba")
    assert looks_garbled_translation("łåĮåi¶ääĢè;çľĭäĢäĭ")
    assert not looks_garbled_translation("Vừa rồi anh có nhặt được tiền trong thang máy không?")
    assert not looks_garbled_translation("Nhưng giây tiếp theo, quả bóng lại trôi xuống từ thượng nguồn.")
    assert not looks_garbled_translation("Wang Zhan")
    assert not looks_garbled_translation("Ha ha ha..")
    assert not looks_garbled_translation("De toi ke cho ban nghe chuyen da xay ra voi ke cuoi cung dam che nhao toi.")
    # Regression: short Vietnamese phrases using precomposed à/á/â/ã/è/é/ò/ó vowels must
    # not be misclassified as romanized Chinese (the diacritic signal was incomplete).
    assert not looks_garbled_translation("xin chào")
    assert not looks_garbled_translation("Chào bạn, hôm nay thế nào?")
    assert not looks_garbled_translation("Mèo con đã về nhà rồi.")
    # Real romanized Chinese should still be flagged.
    assert looks_garbled_translation("wo shi ni de peng you ma")
    assert is_usable_translation("Ha-ha-ha.", "Ha ha ha..", "vi")
    assert not is_usable_translation("谢谢", "Xie Xie", "vi")
    assert not is_usable_translation(
        "You said you had my back, but when things got ugly, you disappeared.",
        "Bạn nói có lưng cho tôi, nhưng khi mọi thứ tồi tệ, bạn biến mất.",
        "vi",
    )


def test_detect_language_handles_precomposed_vietnamese_vowels():
    # All of these use only grave/acute/tilde diacritics in the Latin-1 range,
    # which the old hand-rolled regex (\u1EA0-\u1EF9) missed entirely.
    assert detect_language_from_text("xin chào") == "vi"
    assert detect_language_from_text("cà phê sữa đá") == "vi"
    assert detect_language_from_text("Hà Nội mùa thu") == "vi"
    assert detect_language_from_text("Mèo con đã về nhà") == "vi"
    # Plain English and Chinese must remain correctly classified.
    assert detect_language_from_text("hello world") == "en"
    assert detect_language_from_text("\u4f60\u597d") == "zh"


def test_vietnamese_pronoun_stabilizer_keeps_boy_consistent():
    source = [
        "The boy touched the ice.",
        "He thought it was an illusion.",
        "His mother appeared in front of him.",
        "He walked on the ice and it did not break.",
        "When the boy saw the stream, it seemed strange.",
    ]
    translated = [
        "Ông cúi xuống chạm vào băng.",
        "Anh ta nghĩ đó là một ảo giác.",
        "Mẹ anh ấy xuất hiện trước mặt anh.",
        "Cậu bé bước trên băng nó đã không vỡ.",
        "Khi thấy dòng suối, thì nó kêu lên.",
    ]

    assert stabilize_vietnamese_subtitle_pronouns(source, translated) == [
        "Cậu bé cúi xuống chạm vào băng.",
        "Cậu bé nghĩ đó là một ảo giác.",
        "Mẹ cậu bé xuất hiện trước mặt cậu bé.",
        "Cậu bé bước trên băng nó đã không vỡ.",
        "Khi thấy dòng suối, thì cậu bé kêu lên.",
    ]
