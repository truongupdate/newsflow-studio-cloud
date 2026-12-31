import json

import pytest

from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translator import SubtitleTranslator
from app.providers import madlad_provider as madlad_module
from app.providers.ai_base import AiRequest
from app.providers.madlad_provider import MadladTranslationProvider


class FakeMadladProvider(MadladTranslationProvider):
    def __init__(self):
        super().__init__()
        self.calls: list[tuple[list[str], str]] = []

    def _translate_batch(self, texts: list[str], target_code: str) -> list[str]:
        self.calls.append((texts, target_code))
        return [f"{target_code}:{text}" for text in texts]


def test_subtitle_translator_uses_madlad_segment_translator():
    provider = FakeMadladProvider()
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

    assert provider.calls == [(["hello", "world"], "vi")]
    assert [line.translation for line in translated.lines] == ["vi:hello", "vi:world"]


def test_madlad_provider_generate_returns_subtitle_json():
    provider = FakeMadladProvider()
    prompt = (
        "Translate or rewrite these subtitle lines for voice-over.\n"
        "Target language: Vietnamese\n"
        'Segments: [{"index": 7, "text": "hello"}]'
    )

    response = provider.generate(AiRequest(prompt=prompt))
    payload = json.loads(response.text)

    assert response.provider == "madlad400"
    assert payload == {"segments": [{"index": 7, "translation": "vi:hello"}]}


def test_madlad_provider_accepts_vietnamese_ui_label():
    provider = FakeMadladProvider()

    translations = provider.translate_segments(
        [{"index": 1, "text": "hello"}],
        target_language="Tiếng Việt",
    )

    assert translations == {1: "vi:hello"}


def test_madlad_provider_supports_translation_provider_interface():
    provider = FakeMadladProvider()

    assert provider.translate_texts(["hello", ""], "en", "vi") == ["vi:hello", ""]
    assert "vi" in provider.supported_languages()


def test_madlad_cpu_preflight_rejects_low_memory(monkeypatch):
    monkeypatch.setattr(madlad_module, "_available_ram_gib", lambda: 4.25)

    with pytest.raises(RuntimeError, match="MADLAD-400-3B-MT"):
        madlad_module._ensure_madlad_cpu_memory_available(min_free_gib=8.0)


def test_madlad_cpu_preflight_allows_unknown_memory(monkeypatch):
    monkeypatch.setattr(madlad_module, "_available_ram_gib", lambda: None)

    madlad_module._ensure_madlad_cpu_memory_available(min_free_gib=8.0)


def test_madlad_cpu_preflight_allows_enough_memory(monkeypatch):
    monkeypatch.setattr(madlad_module, "_available_ram_gib", lambda: 16.0)

    madlad_module._ensure_madlad_cpu_memory_available(min_free_gib=8.0)


def test_madlad_provider_preflight_checks_cpu_memory(monkeypatch):
    provider = MadladTranslationProvider(device="cpu")
    called: list[bool] = []

    monkeypatch.setattr(provider, "_import_torch_for_preflight", lambda: object())
    monkeypatch.setattr(madlad_module, "_ensure_madlad_cpu_memory_available", lambda: called.append(True))

    provider.preflight()

    assert called == [True]


def test_madlad_provider_preflight_skips_cpu_memory_when_cuda(monkeypatch):
    class FakeCuda:
        @staticmethod
        def is_available() -> bool:
            return True

    class FakeTorch:
        cuda = FakeCuda()

    provider = MadladTranslationProvider(device="auto")
    monkeypatch.setattr(provider, "_import_torch_for_preflight", lambda: FakeTorch())
    monkeypatch.setattr(
        madlad_module,
        "_ensure_madlad_cpu_memory_available",
        lambda: pytest.fail("CPU memory preflight should not run for CUDA"),
    )

    provider.preflight()
