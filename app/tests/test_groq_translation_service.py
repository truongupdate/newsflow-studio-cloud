from __future__ import annotations

import json

import pytest

from app.core.services.groq_translation_service import (
    GROQ_DEFAULT_BASE_URL,
    ContextBatch,
    GroqNeedReviewError,
    GroqTranslationConfig,
    GroqTranslationService,
    SrtBlock,
    get_model_fallback_list,
    load_groq_config,
    validate_translated_srt,
)
from app.core.subtitle import SubtitleDocument, SubtitleLine, SubtitleProcessor, ms_to_srt_time
from app.core.translator import SubtitleTranslator


class FakeResponse:
    def __init__(self, payload=None, *, status_code: int = 200, text: str = "", headers: dict[str, str] | None = None):
        self._payload = payload
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _make_items(count: int = 2) -> list[dict[str, object]]:
    return [
        {
            "index": index + 1,
            "start_ms": index * 1000,
            "end_ms": index * 1000 + 800,
            "text": f"Source line {index + 1}",
        }
        for index in range(count)
    ]


def _make_srt_for_items(items: list[dict[str, object]], prefix: str = "Dich") -> str:
    return "\n\n".join(
        [
            f"{int(item['index'])}\n"
            f"{ms_to_srt_time(int(item['start_ms']))} --> {ms_to_srt_time(int(item['end_ms']))}\n"
            f"{prefix} dong {int(item['index'])}"
            for item in items
        ]
    )


def _extract_batch_items(prompt: str) -> list[dict[str, object]]:
    marker = "CURRENT_BATCH_SRT:\n"
    current = prompt.split(marker, 1)[1].split("\n\nQUY TAC DICH:", 1)[0].strip()
    document = SubtitleProcessor().parse_srt(current, language="en")
    return [
        {
            "index": line.index,
            "start_ms": line.start_ms,
            "end_ms": line.end_ms,
            "text": line.text,
        }
        for line in document.lines
    ]


def _context_payload():
    return {
        "summary": "Movie dialogue recap.",
        "setting": "Police station",
        "characters": ["Lee", "Carter"],
        "relationship": "Partners",
        "tone": "comedic",
        "vietnamese_pronouns": "anh/toi",
        "names_to_keep": ["Lee", "Carter"],
        "slang_notes": ["keep jokes natural"],
        "translation_style": "review phim / hoi thoai phim",
        "important_context": ["giu nhip doi dap nhanh"],
    }


def _service(tmp_path, **overrides) -> GroqTranslationService:
    config = GroqTranslationConfig(
        api_key="test-key",
        base_url=GROQ_DEFAULT_BASE_URL,
        cache_dir=str(tmp_path),
        batch_size=overrides.pop("batch_size", 4),
        batch_overlap=overrides.pop("batch_overlap", 0),
        min_batch_size=overrides.pop("min_batch_size", 1),
        use_translation_cache=overrides.pop("use_translation_cache", True),
        **overrides,
    )
    return GroqTranslationService(config)


def test_groq_translation_config_defaults_to_quality_first_long_timeout():
    config = GroqTranslationConfig(translation_mode="quality")
    models = get_model_fallback_list(config)

    assert config.primary_model == "qwen/qwen3-32b"
    assert config.request_timeout == 300
    assert models == ["qwen/qwen3-32b"]


def test_load_groq_config_replaces_rejected_saved_model_with_benchmark_winner():
    class Settings:
        openai_compatible_model = "llama-3.3-70b-versatile"
        ai_translation_model = ""
        openai_compatible_base_url = "https://api.groq.com/openai/v1"
        secrets = object()

    config = load_groq_config(Settings(), api_key="test-key")

    assert config.primary_model == "qwen/qwen3-32b"


def test_groq_batch_prompt_includes_chinese_game_context_rules(tmp_path):
    service = _service(tmp_path, batch_size=4, use_translation_cache=False)
    blocks = [
        SrtBlock(
            index=3,
            timestamp="00:00:10,040 --> 00:00:16,360",
            text="\u4f60\u76f4\u63a5\u8bf4\u4f60\u559c\u6b22\u8d4c\u4e0d",
            start_ms=10040,
            end_ms=16360,
        ),
        SrtBlock(
            index=4,
            timestamp="00:00:16,380 --> 00:00:22,720",
            text="\u5b8c\u4e86\u5417\uff1f\u5c0f\u773c\u955c\u52a0\u7edc\u816e\u80e1\uff1f",
            start_ms=16380,
            end_ms=22720,
        ),
    ]

    prompt = service._batch_translation_prompt(
        current_batch=blocks,
        global_context=_context_payload(),
        previous_translation_summary="",
        source_language="zh-CN",
        target_language="vi",
    )

    assert "do not translate each subtitle line in isolation" in prompt
    assert "du gou" in prompt
    assert "luosaihu" in prompt
    assert "Small Glasses" in prompt
    assert "Tiger" in prompt
    assert "line break" in prompt


def test_groq_translation_prefers_quality_model_for_chinese_to_vietnamese(monkeypatch, tmp_path):
    service = _service(tmp_path, use_translation_cache=False)
    models_seen: list[str] = []
    blocks = [
        SrtBlock(
            index=1,
            timestamp="00:00:00,000 --> 00:00:01,000",
            text="\u5c0f\u773c\u955c\u52a0\u7edc\u816e\u80e1\uff1f",
            start_ms=0,
            end_ms=1000,
        )
    ]

    def fake_chat_completion(*, model, system_prompt, user_prompt):
        del system_prompt, user_prompt
        models_seen.append(model)
        return (
            "1\n00:00:00,000 --> 00:00:01,000\nCặp kính nhỏ cộng thêm râu quai nón à?",
            {},
        )

    monkeypatch.setattr(service, "_chat_completion", fake_chat_completion)

    service._translate_context_batch(
        ContextBatch("batch_0001", 1, 1, blocks),
        _context_payload(),
        "",
        "zh-CN",
        "vi",
        available_models=["qwen/qwen3-32b", "llama-3.3-70b-versatile"],
    )

    assert models_seen[0] == "qwen/qwen3-32b"


def test_groq_translation_service_preserves_srt_structure(monkeypatch, tmp_path):
    service = _service(tmp_path, batch_size=4)
    calls = {"post": 0}

    def fake_get(url, *, headers, timeout):
        del url, headers, timeout
        return FakeResponse({"data": [{"id": "llama-3.3-70b-versatile"}, {"id": "qwen/qwen3-32b"}]})

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        calls["post"] += 1
        prompt = json["messages"][1]["content"]
        if "NOI DUNG SRT:" in prompt:
            return FakeResponse({"choices": [{"message": {"content": json_module_dumps(_context_payload())}}]})
        items = _extract_batch_items(prompt)
        return FakeResponse(
            {"choices": [{"message": {"content": _make_srt_for_items(items)}}], "usage": {"total_tokens": 321}}
        )

    def json_module_dumps(value):
        return json.dumps(value, ensure_ascii=False)

    monkeypatch.setattr("app.core.services.groq_translation_service.requests.get", fake_get)
    monkeypatch.setattr("app.core.services.groq_translation_service.requests.post", fake_post)

    translated = service.translate_srt_items(_make_items(2), "en", "vi")

    assert calls["post"] == 2
    assert [item["translation"] for item in translated] == ["Dich dong 1", "Dich dong 2"]
    assert [item["start_ms"] for item in translated] == [0, 1000]
    assert [item["end_ms"] for item in translated] == [800, 1800]
    assert service.last_context_model == "qwen/qwen3-32b"
    assert service.last_model_used == "qwen/qwen3-32b"


def test_groq_validation_rejects_known_semantic_translation_traps():
    original = "1\n00:00:00,000 --> 00:00:01,000\nYou said you had my back, but when things got ugly, you disappeared."
    bad = "1\n00:00:00,000 --> 00:00:01,000\nBạn nói có lưng cho tôi, nhưng khi mọi thứ tồi tệ, bạn biến mất."
    good = "1\n00:00:00,000 --> 00:00:01,000\nBạn nói sẽ đứng về phía tôi, nhưng khi mọi thứ tồi tệ, bạn biến mất."

    bad_result = validate_translated_srt(original, bad)
    good_result = validate_translated_srt(original, good)

    assert not bad_result.passed
    assert any("semantic_trap" in error for error in bad_result.errors)
    assert good_result.passed


def test_groq_translation_service_uses_final_cache(monkeypatch, tmp_path):
    service = _service(tmp_path, batch_size=4, use_translation_cache=True)
    calls = {"post": 0}

    def fake_get(url, *, headers, timeout):
        del url, headers, timeout
        return FakeResponse({"data": [{"id": "qwen/qwen3-32b"}]})

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        calls["post"] += 1
        prompt = json["messages"][1]["content"]
        if "NOI DUNG SRT:" in prompt:
            return FakeResponse(
                {"choices": [{"message": {"content": json.dumps(_context_payload(), ensure_ascii=False)}}]}
            )
        return FakeResponse({"choices": [{"message": {"content": _make_srt_for_items(_extract_batch_items(prompt))}}]})

    monkeypatch.setattr("app.core.services.groq_translation_service.requests.get", fake_get)
    monkeypatch.setattr("app.core.services.groq_translation_service.requests.post", fake_post)

    items = _make_items(2)
    first = service.translate_srt_items(items, "en", "vi")
    calls_after_first = calls["post"]
    second = service.translate_srt_items(items, "en", "vi")

    assert [item["translation"] for item in first] == [item["translation"] for item in second]
    assert calls_after_first >= 2
    assert calls["post"] == calls_after_first


def test_groq_translation_service_splits_smaller_after_413(monkeypatch, tmp_path):
    service = _service(tmp_path, batch_size=4, min_batch_size=1, use_translation_cache=False)
    batch_sizes: list[int] = []

    def fake_get(url, *, headers, timeout):
        del url, headers, timeout
        return FakeResponse({"data": [{"id": "qwen/qwen3-32b"}]})

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompt = json["messages"][1]["content"]
        if "NOI DUNG SRT:" in prompt:
            return FakeResponse(
                {"choices": [{"message": {"content": json.dumps(_context_payload(), ensure_ascii=False)}}]}
            )
        items = _extract_batch_items(prompt)
        batch_sizes.append(len(items))
        if len(items) >= 4:
            return FakeResponse(status_code=413, text="request entity too large")
        return FakeResponse({"choices": [{"message": {"content": _make_srt_for_items(items)}}]})

    monkeypatch.setattr("app.core.services.groq_translation_service.requests.get", fake_get)
    monkeypatch.setattr("app.core.services.groq_translation_service.requests.post", fake_post)

    translated = service.translate_srt_items(_make_items(4), "en", "vi")

    assert len(translated) == 4
    assert batch_sizes[0] == 4
    assert batch_sizes[1:] == [2, 2]


def test_groq_translation_service_switches_model_after_429(monkeypatch, tmp_path):
    service = _service(
        tmp_path,
        batch_size=2,
        use_translation_cache=False,
        primary_model="llama-3.3-70b-versatile",
        quality_models=("llama-3.3-70b-versatile", "qwen/qwen3-32b"),
        balanced_models=(),
        fast_models=(),
        fallback_models=(),
    )
    models_seen: list[str] = []

    def fake_get(url, *, headers, timeout):
        del url, headers, timeout
        return FakeResponse({"data": [{"id": "llama-3.3-70b-versatile"}, {"id": "qwen/qwen3-32b"}]})

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompt = json["messages"][1]["content"]
        model = json["model"]
        if "NOI DUNG SRT:" in prompt:
            return FakeResponse(
                {"choices": [{"message": {"content": json.dumps(_context_payload(), ensure_ascii=False)}}]}
            )
        models_seen.append(model)
        if model == "llama-3.3-70b-versatile":
            return FakeResponse(status_code=429, text="rate limit", headers={"retry-after": "1"})
        return FakeResponse(
            {"choices": [{"message": {"content": _make_srt_for_items(_extract_batch_items(prompt), prefix="Qwen")}}]}
        )

    monkeypatch.setattr("app.core.services.groq_translation_service.requests.get", fake_get)
    monkeypatch.setattr("app.core.services.groq_translation_service.requests.post", fake_post)

    translated = service.translate_srt_items(_make_items(2), "en", "vi")

    assert models_seen[:2] == ["llama-3.3-70b-versatile", "qwen/qwen3-32b"]
    assert service.last_model_used == "qwen/qwen3-32b"
    assert translated[0]["translation"] == "Qwen dong 1"
    assert any(
        entry.get("event") == "model_switch" and entry.get("reason") == "429"
        for entry in service.last_run_metadata["log_entries"]
    )


def test_groq_translation_service_switches_model_after_invalid_srt_twice(monkeypatch, tmp_path):
    service = _service(
        tmp_path,
        batch_size=2,
        use_translation_cache=False,
        switch_model_after_consecutive_errors=2,
        primary_model="llama-3.3-70b-versatile",
        quality_models=("llama-3.3-70b-versatile", "qwen/qwen3-32b"),
        balanced_models=(),
        fast_models=(),
        fallback_models=(),
    )
    call_count = {"llama": 0, "qwen": 0}

    def fake_get(url, *, headers, timeout):
        del url, headers, timeout
        return FakeResponse({"data": [{"id": "llama-3.3-70b-versatile"}, {"id": "qwen/qwen3-32b"}]})

    def fake_post(url, *, headers, json, timeout):
        del url, headers, timeout
        prompt = json["messages"][1]["content"]
        model = json["model"]
        if "NOI DUNG SRT:" in prompt:
            return FakeResponse(
                {"choices": [{"message": {"content": json.dumps(_context_payload(), ensure_ascii=False)}}]}
            )
        if model == "llama-3.3-70b-versatile":
            call_count["llama"] += 1
            return FakeResponse({"choices": [{"message": {"content": "1\n00:00:00,000 --> 00:00:00,800\nloi format"}}]})
        call_count["qwen"] += 1
        return FakeResponse(
            {"choices": [{"message": {"content": _make_srt_for_items(_extract_batch_items(prompt), prefix="Tot")}}]}
        )

    monkeypatch.setattr("app.core.services.groq_translation_service.requests.get", fake_get)
    monkeypatch.setattr("app.core.services.groq_translation_service.requests.post", fake_post)

    translated = service.translate_srt_items(_make_items(2), "en", "vi")

    assert call_count["llama"] == 2
    assert call_count["qwen"] == 1
    assert service.last_model_used == "qwen/qwen3-32b"
    assert translated[1]["translation"] == "Tot dong 2"


def test_validate_translated_srt_rejects_foreign_script_leftovers():
    original = "1\n00:00:00,000 --> 00:00:01,000\nThe thing that will help me most.\n"
    translated = "1\n00:00:00,000 --> 00:00:01,000\nDieu se giup toi nhieu nhat просто.\n"

    validation = validate_translated_srt(original, translated)

    assert not validation.passed
    assert "foreign_script:1" in validation.errors


def test_groq_translation_service_resumes_from_checkpoint(monkeypatch, tmp_path):
    service = _service(tmp_path, batch_size=2, batch_overlap=0, use_translation_cache=False)
    items = _make_items(3)
    visited_batches: list[str] = []

    monkeypatch.setattr(service, "create_translation_context", lambda *args, **kwargs: _context_payload())

    def fake_translate_first(batch, *args, **kwargs):
        visited_batches.append(batch.batch_id)
        if batch.batch_id == "batch_0002":
            raise GroqNeedReviewError("stop after batch 1")
        return _make_srt_for_items(
            [
                {
                    "index": block.index,
                    "start_ms": block.start_ms,
                    "end_ms": block.end_ms,
                    "text": block.text,
                }
                for block in batch.blocks
            ]
        ), {
            "batch_id": batch.batch_id,
            "sequence": batch.sequence,
            "model": "llama-3.3-70b-versatile",
            "log_entries": [],
        }

    monkeypatch.setattr(service, "_translate_context_batch", fake_translate_first)

    with pytest.raises(GroqNeedReviewError):
        service.translate_srt_items(items, "en", "vi")

    assert visited_batches == ["batch_0001", "batch_0002"]

    resumed = _service(tmp_path, batch_size=2, batch_overlap=0, use_translation_cache=False)
    resumed_batches: list[str] = []
    monkeypatch.setattr(resumed, "create_translation_context", lambda *args, **kwargs: _context_payload())

    def fake_translate_second(batch, *args, **kwargs):
        resumed_batches.append(batch.batch_id)
        return _make_srt_for_items(
            [
                {
                    "index": block.index,
                    "start_ms": block.start_ms,
                    "end_ms": block.end_ms,
                    "text": block.text,
                }
                for block in batch.blocks
            ]
        ), {
            "batch_id": batch.batch_id,
            "sequence": batch.sequence,
            "model": "llama-3.3-70b-versatile",
            "log_entries": [],
        }

    monkeypatch.setattr(resumed, "_translate_context_batch", fake_translate_second)

    translated = resumed.translate_srt_items(items, "en", "vi")

    assert resumed_batches == ["batch_0002"]
    assert [item["translation"] for item in translated] == ["Dich dong 1", "Dich dong 2", "Dich dong 3"]


def test_subtitle_translator_prefers_full_document_provider():
    class FullDocumentProvider:
        force_full_document_translation = True
        name = "groq"

        def translate_document(self, document, **kwargs):
            del kwargs
            return SubtitleDocument(
                [
                    SubtitleLine(
                        index=line.index,
                        start_ms=line.start_ms,
                        end_ms=line.end_ms,
                        text=line.text,
                        translation=f"VI {line.index}",
                    )
                    for line in document.lines
                ],
                language="vi",
            )

    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 800, "one"),
            SubtitleLine(2, 1000, 1800, "two"),
        ],
        language="en",
    )

    translated = SubtitleTranslator(FullDocumentProvider(), chunk_size=1).translate(
        document,
        target_language="vi",
        source_language="en",
    )

    assert [line.translation for line in translated.lines] == ["VI 1", "VI 2"]
