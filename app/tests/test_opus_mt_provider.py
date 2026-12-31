import json

import pytest

from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translator import SubtitleTranslator
from app.providers.ai_base import AiRequest
from app.providers.opus_mt_provider import (
    OPUS_TO_VI_MODELS,
    OpusMtEnViTranslationProvider,
    OpusMtToViTranslationProvider,
)


class FakeOpusProvider(OpusMtEnViTranslationProvider):
    def __init__(self):
        super().__init__()
        self.calls: list[list[str]] = []

    def _translate_batch(self, texts: list[str], model_id: str) -> list[str]:
        self.calls.append(texts)
        return [f"vi:{text}" for text in texts]


class FakeOpusToViProvider(OpusMtToViTranslationProvider):
    def __init__(self):
        super().__init__()
        self.calls: list[tuple[list[str], str]] = []

    def _translate_batch(self, texts: list[str], model_id: str) -> list[str]:
        self.calls.append((texts, model_id))
        return [f"vi:{text}" for text in texts]


def test_subtitle_translator_uses_opus_segment_translator_for_english_to_vietnamese():
    provider = FakeOpusProvider()
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "hello"),
            SubtitleLine(2, 1000, 2000, "world"),
        ],
        language="en",
    )

    translated = SubtitleTranslator(provider=provider, chunk_size=2).translate(
        document,
        target_language="Vietnamese",
        source_language="English",
    )

    assert provider.calls == [["hello", "world"]]
    assert [line.translation for line in translated.lines] == ["vi:hello", "vi:world"]


def test_opus_provider_generate_returns_subtitle_json():
    provider = FakeOpusProvider()
    prompt = (
        "Translate or rewrite these subtitle lines for voice-over.\n"
        "Source language: English\n"
        "Target language: Vietnamese\n"
        'Segments: [{"index": 7, "text": "hello"}]'
    )

    response = provider.generate(AiRequest(prompt=prompt))
    payload = json.loads(response.text)

    assert response.provider == "opus_en_vi"
    assert payload == {"segments": [{"index": 7, "translation": "vi:hello"}]}


def test_opus_provider_rejects_non_english_source():
    provider = FakeOpusProvider()

    with pytest.raises(RuntimeError, match="nguon English"):
        provider.translate_segments(
            [{"index": 1, "text": "bonjour"}],
            target_language="Vietnamese",
            source_language="French",
        )


def test_opus_provider_accepts_vietnamese_ui_label():
    provider = FakeOpusProvider()

    translations = provider.translate_segments(
        [{"index": 1, "text": "hello"}],
        target_language="Tiếng Việt",
        source_language="English",
    )

    assert translations == {1: "vi:hello"}


def test_opus_provider_supports_translation_provider_interface():
    provider = FakeOpusProvider()

    assert provider.translate_texts(["hello", ""], "English", "Vietnamese") == ["vi:hello", ""]
    assert "vi" in provider.supported_languages()


def test_opus_to_vi_provider_selects_chinese_pair():
    provider = FakeOpusToViProvider()

    translations = provider.translate_segments(
        [{"index": 1, "text": "你好"}],
        target_language="Vietnamese",
        source_language="Chinese",
    )

    assert translations == {1: "vi:你好"}
    assert provider.calls == [(["你好"], OPUS_TO_VI_MODELS["zh"])]


def test_opus_to_vi_provider_detects_japanese_script_when_source_auto():
    provider = FakeOpusToViProvider()

    provider.translate_segments(
        [{"index": 1, "text": "こんにちは"}],
        target_language="Vietnamese",
        source_language="auto",
    )

    assert provider.calls == [(["こんにちは"], OPUS_TO_VI_MODELS["ja"])]
