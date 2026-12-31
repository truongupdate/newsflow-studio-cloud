from __future__ import annotations

import sys
import types

from app.providers.nllb_ct2_translation import NllbCt2TranslationProvider


def test_nllb_tokenizer_load_does_not_enable_mistral_regex_fix(monkeypatch, tmp_path):
    model_dir = tmp_path / "nllb_ct2"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"fake")
    tokenizer_calls: list[dict[str, object]] = []

    class FakeTranslator:
        def __init__(self, *args, **kwargs):
            pass

    class FakeAutoTokenizer:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            tokenizer_calls.append(dict(kwargs))
            return object()

    monkeypatch.setitem(
        sys.modules,
        "ctranslate2",
        types.SimpleNamespace(Translator=FakeTranslator, get_cuda_device_count=lambda: 0),
    )
    monkeypatch.setitem(sys.modules, "transformers", types.SimpleNamespace(AutoTokenizer=FakeAutoTokenizer))

    provider = NllbCt2TranslationProvider(model_dir, enable_cache=False)
    provider._load_model()

    assert tokenizer_calls == [{"local_files_only": True}]
    assert "fix_mistral_regex" not in tokenizer_calls[0]
