import pytest

from app.core.models.errors import ProviderError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.translation_service import (
    GROQ_DEFAULT_MODEL,
    GROQ_TRANSLATION_MODELS,
    AiTranslationConfig,
    GoogleHttpTranslationService,
    KRouterAiTranslationService,
    MockTranslationService,
    detect_basic_language,
)


class FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self.payload = payload
        self.status_code = status_code
        self.text = text
        self.content = b"{}" if payload is not None else b""

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_detect_basic_language_reads_chinese_as_zh_cn():
    text = "\u514d\u8d39\u7206\u6539\u7c89\u4e1d\u51fa\u79df\u5c4b"

    assert detect_basic_language(text) == "zh-CN"


def test_detect_basic_language_reads_pinyin_as_zh_cn():
    assert detect_basic_language("Ni Zai Jin Lai Ba Mei Shi") == "zh-CN"


def test_groq_ai_translation_defaults_to_quality_model_and_long_timeout(monkeypatch):
    monkeypatch.delenv("AI_TRANSLATION_TIMEOUT", raising=False)

    class Settings:
        ai_translation_base_url = "https://api.groq.com/openai/v1"
        ai_translation_model = ""
        ai_translation_glossary = ""
        ai_translation_chunk_size = 30
        ai_translation_overlap = 4
        ai_translation_quality_check = True
        cache_dir = ""

    config = AiTranslationConfig.from_settings(Settings())

    assert config.model == "qwen/qwen3-32b"
    assert config.timeout == 300


def test_groq_ai_translation_timeout_can_come_from_settings(monkeypatch):
    monkeypatch.delenv("AI_TRANSLATION_TIMEOUT", raising=False)

    class Settings:
        ai_translation_base_url = "https://api.groq.com/openai/v1"
        ai_translation_model = ""
        ai_translation_glossary = ""
        ai_translation_chunk_size = 30
        ai_translation_overlap = 4
        ai_translation_quality_check = True
        ai_translation_timeout = 420
        cache_dir = ""

    config = AiTranslationConfig.from_settings(Settings())

    assert config.timeout == 420


def test_groq_ai_translation_replaces_rejected_saved_model_with_benchmark_winner(monkeypatch):
    monkeypatch.delenv("AI_TRANSLATION_TIMEOUT", raising=False)

    class Settings:
        ai_translation_base_url = "https://api.groq.com/openai/v1"
        ai_translation_model = "llama-3.3-70b-versatile"
        ai_translation_glossary = ""
        ai_translation_chunk_size = 30
        ai_translation_overlap = 4
        ai_translation_quality_check = True
        cache_dir = ""

    config = AiTranslationConfig.from_settings(Settings())

    assert config.model == "qwen/qwen3-32b"


def test_groq_translation_models_are_quality_first():
    assert GROQ_DEFAULT_MODEL == "qwen/qwen3-32b"
    assert GROQ_TRANSLATION_MODELS[0] == GROQ_DEFAULT_MODEL
    assert "llama-3.3-70b-versatile" not in GROQ_TRANSLATION_MODELS
    assert "llama-3.1-8b-instant" not in GROQ_TRANSLATION_MODELS


def test_krouter_ai_translation_prompt_includes_chinese_game_context_rules(monkeypatch, tmp_path):
    captured = {}

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, timeout
        captured["json"] = json
        return FakeResponse(
            {
                "choices": [
                    {"message": {"content": '{"segments":[{"index":0,"translation":"Kinh nho va rau quai non"}]}'}}
                ]
            }
        )

    import requests

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )
    track = SubtitleTrack(
        language="zh-CN",
        segments=[SubtitleSegment(16380, 22720, "\u5c0f\u773c\u955c\u52a0\u7edc\u816e\u80e1\uff1f")],
    )

    service.translate_track(track, "vi", source_language="zh-CN")

    user_prompt = captured["json"]["messages"][1]["content"]
    assert "do not translate each subtitle line in isolation" in user_prompt
    assert "du gou" in user_prompt
    assert "luosaihu" in user_prompt
    assert "Small Glasses" in user_prompt
    assert "Tiger" in user_prompt
    assert "full_vi" in user_prompt
    assert "anchors_preserved" in user_prompt
    assert "needs_review" in user_prompt


def test_google_http_translation_reads_translated_payload(monkeypatch):
    captured = {}

    def fake_get(url, *, params, timeout):
        captured["url"] = url
        captured["params"] = params
        captured["timeout"] = timeout
        return FakeResponse([[["Xin chao", params["q"], None, None]]])

    import requests

    monkeypatch.setattr(requests, "get", fake_get)

    service = GoogleHttpTranslationService(timeout=3)
    result = service.translate_text(
        "\u514d\u8d39\u7206\u6539\u7c89\u4e1d\u51fa\u79df\u5c4b",
        "vi",
        "zh-CN",
    )

    assert result == "Xin chao"
    assert captured["params"]["sl"] == "zh-CN"
    assert captured["params"]["tl"] == "vi"
    assert captured["params"]["client"] == "gtx"
    assert captured["timeout"] == 3


def test_google_http_translation_retries_429_then_succeeds(monkeypatch):
    import requests

    import app.core.http_retry as http_retry

    calls = {"count": 0}

    def fake_get(url, *, params, timeout):
        del url, timeout
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResponse({"error": "rate limit"}, status_code=429, text="rate limit")
        return FakeResponse([[["Xin chao", params["q"], None, None]]])

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)

    service = GoogleHttpTranslationService(timeout=3)

    assert service.translate_text("Hello", "vi", "en") == "Xin chao"
    assert calls["count"] == 2


def test_translate_track_reports_progress():
    track = SubtitleTrack(
        language="zh-CN",
        segments=[
            SubtitleSegment(0, 1000, "mot"),
            SubtitleSegment(1000, 2000, "hai"),
        ],
    )
    progress = []
    service = MockTranslationService()
    service.batch_size = 1

    service.translate_track(
        track,
        "vi",
        source_language="zh-CN",
        on_progress=lambda completed, total, elapsed: progress.append((completed, total, elapsed)),
    )

    assert progress[0] == (0, 2, 0.0)
    assert [(completed, total) for completed, total, _elapsed in progress[1:]] == [(1, 2), (2, 2)]
    assert all(elapsed >= 0 for _completed, _total, elapsed in progress)


def test_google_http_translation_batches_with_stable_delimiter(monkeypatch):
    captured = {}

    def fake_get(url, *, params, timeout):
        captured["q"] = params["q"]
        return FakeResponse([[["mot\n###REVIEWPHIM_LINE###\nhai", params["q"], None, None]]])

    import requests

    monkeypatch.setattr(requests, "get", fake_get)

    service = GoogleHttpTranslationService(timeout=3)
    result = service.translate_texts(["一", "二"], "vi", "zh-CN")

    assert result == ["mot", "hai"]
    assert "###REVIEWPHIM_LINE###" in captured["q"]


def test_krouter_ai_translation_preserves_timing_and_uses_cache(monkeypatch, tmp_path):
    calls = {"count": 0}

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, timeout
        calls["count"] += 1
        segments = json["messages"][1]["content"]
        assert "glossary" in segments
        return FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": '{"segments":[{"index":0,"translation":"Xin chao"},{"index":1,"translation":"Tam biet"}]}'
                        }
                    }
                ],
                "usage": {"total_tokens": 42},
            }
        )

    import requests

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(
            api_key="test-key",
            cache_dir=str(tmp_path),
            glossary="John => John",
            quality_check=False,
        )
    )
    track = SubtitleTrack(
        language="en",
        segments=[SubtitleSegment(0, 1000, "Hello"), SubtitleSegment(1200, 2000, "Bye")],
    )

    first = service.translate_track(track, "vi", source_language="en")
    second = service.translate_track(track, "vi", source_language="en")

    assert [segment.start_ms for segment in first.segments] == [0, 1200]
    assert [segment.end_ms for segment in first.segments] == [1000, 2000]
    assert [segment.translation for segment in first.segments] == ["Xin chao", "Tam biet"]
    assert [segment.translation for segment in second.segments] == ["Xin chao", "Tam biet"]
    assert calls["count"] == 1


def test_krouter_ai_translation_retries_bad_json(monkeypatch, tmp_path):
    responses = [
        {"choices": [{"message": {"content": "not json"}}]},
        {"choices": [{"message": {"content": '{"segments":[{"index":0,"translation":"On"}]}'}}]},
    ]

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, json, timeout
        return FakeResponse(responses.pop(0))

    import requests

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )
    track = SubtitleTrack(language="en", segments=[SubtitleSegment(0, 1000, "OK")])

    result = service.translate_track(track, "vi", source_language="en")

    assert result.segments[0].translation == "On"
    assert responses == []


def test_krouter_ai_translation_retries_timeout_then_succeeds(monkeypatch, tmp_path):
    import requests

    import app.core.http_retry as http_retry

    calls = {"count": 0}
    logs: list[str] = []

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, json, timeout
        calls["count"] += 1
        if calls["count"] == 1:
            raise requests.Timeout("temporary timeout")
        return FakeResponse({"choices": [{"message": {"content": '{"segments":[{"index":0,"translation":"On"}]}'}}]})

    monkeypatch.setattr(requests, "request", fake_request)
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )
    track = SubtitleTrack(language="en", segments=[SubtitleSegment(0, 1000, "OK")])

    result = service.translate_track(track, "vi", source_language="en", on_log=logs.append)

    assert result.segments[0].translation == "On"
    assert calls["count"] == 2
    assert any("reason=Timeout" in item for item in logs)


def test_krouter_ai_translation_does_not_retry_non_retryable_401(monkeypatch, tmp_path):
    import requests

    calls = {"count": 0}

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, json, timeout
        calls["count"] += 1
        return FakeResponse({"error": "bad token"}, status_code=401, text="bad token")

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="bad-key", cache_dir=str(tmp_path), quality_check=False)
    )
    track = SubtitleTrack(language="en", segments=[SubtitleSegment(0, 1000, "OK")])

    with pytest.raises(ProviderError):
        service.translate_track(track, "vi", source_language="en")

    assert calls["count"] == 1


def test_krouter_ai_translation_falls_back_to_line_by_line_on_bad_chunk(monkeypatch, tmp_path):
    responses = [
        {
            "choices": [
                {
                    "message": {
                        "content": '{"segments":[{"index":0,"translation":"Ban dich rat dai vuot muc hop ly cho mot dong ngan"},{"index":1,"translation":"Hop le"}]}'
                    }
                }
            ]
        },
        {"choices": [{"message": {"content": '{"segments":[{"index":0,"translation":"Xin chao"}]}'}}]},
        {"choices": [{"message": {"content": '{"segments":[{"index":1,"translation":"Tam biet"}]}'}}]},
    ]

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, json, timeout
        return FakeResponse(responses.pop(0))

    import requests

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )
    track = SubtitleTrack(
        language="en",
        segments=[SubtitleSegment(0, 1000, "Hi"), SubtitleSegment(1200, 2200, "Bye")],
    )
    logs: list[str] = []

    result = service.translate_track(track, "vi", source_language="en", on_log=logs.append)

    assert [segment.translation for segment in result.segments] == ["Xin chao", "Tam biet"]
    assert any("chunk_retry_fallback" in line for line in logs)


def test_krouter_ai_translation_resumes_completed_chunk_after_failure(monkeypatch, tmp_path):
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), chunk_size=5, overlap=0, quality_check=False)
    )
    track = SubtitleTrack(
        language="en",
        segments=[SubtitleSegment(index * 1000, index * 1000 + 800, f"line {index}") for index in range(7)],
    )
    calls: list[list[int]] = []
    fail_second_chunk = True

    def fake_translate_chunk(chunk, target_language, source_language, *, should_cancel, should_pause, on_log):
        del target_language, source_language, should_cancel, should_pause, on_log
        indices = [index for index, _segment in chunk]
        calls.append(indices)
        if fail_second_chunk and indices[0] >= 5:
            raise ProviderError("network down")
        return {index: f"dong {index}" for index in indices}

    monkeypatch.setattr(service, "_translate_chunk", fake_translate_chunk)
    logs: list[str] = []

    with pytest.raises(ProviderError):
        service.translate_track(track, "vi", source_language="en", on_log=logs.append)

    assert calls[:2] == [[0, 1, 2, 3, 4], [5, 6]]
    assert any("chunk_cache_saved" in line for line in logs)

    calls.clear()
    logs.clear()
    fail_second_chunk = False
    resumed = service.translate_track(track, "vi", source_language="en", on_log=logs.append)

    assert calls == [[5, 6]]
    assert [segment.translation for segment in resumed.segments] == [f"dong {index}" for index in range(7)]
    assert any("chunk_cache_reused" in line for line in logs)


def test_krouter_ai_translation_repairs_missing_line_in_100_segment_srt(monkeypatch, tmp_path):
    calls: list[list[int]] = []

    def fake_request(method, url, *, headers, json=None, timeout):
        del method, url, headers, timeout
        prompt = json["messages"][1]["content"]
        payload = json_module_loads(prompt[prompt.find("{") :])
        indices = [int(item["index"]) for item in payload["segments"]]
        calls.append(indices)
        response_items = payload["segments"]
        if len(response_items) == 50 and indices[0] == 0:
            response_items = [item for item in response_items if int(item["index"]) != 17]
        segments = [
            {"index": int(item["index"]), "translation": f"VI line {int(item['index'])}"} for item in response_items
        ]
        return FakeResponse({"choices": [{"message": {"content": json_module_dumps({"segments": segments})}}]})

    def json_module_loads(value: str):
        import json as json_module

        return json_module.loads(value)

    def json_module_dumps(value):
        import json as json_module

        return json_module.dumps(value)

    import requests

    monkeypatch.setattr(requests, "request", fake_request)
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), chunk_size=50, overlap=0, quality_check=False)
    )
    track = SubtitleTrack(
        language="en",
        segments=[SubtitleSegment(index * 1000, index * 1000 + 800, f"source {index}") for index in range(100)],
    )

    translated = service.translate_track(track, "vi", source_language="en")

    assert len(translated.segments) == 100
    assert translated.segments[17].start_ms == 17_000
    assert translated.segments[17].end_ms == 17_800
    assert translated.segments[17].translation == "VI line 17"
    assert calls[0] == list(range(50))
    assert calls[1:51] == [[index] for index in range(50)]
    assert calls[51] == list(range(50, 100))


def test_krouter_ai_translation_rejects_duplicate_indices(tmp_path):
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )

    with pytest.raises(ProviderError, match="trung index"):
        service._validate_translation_payload(
            {
                "segments": [
                    {"index": 0, "text": "A", "start_ms": 0, "end_ms": 1000, "translation": "Mot"},
                    {"index": 0, "text": "A", "start_ms": 0, "end_ms": 1000, "translation": "Hai"},
                ]
            },
            [0],
        )


def test_krouter_ai_translation_rejects_pinyin_vietnamese_output(tmp_path):
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )

    with pytest.raises(ProviderError, match="pinyin"):
        service._validate_translation_payload(
            {
                "_request_segments": [{"index": 0, "text": "谢谢", "start_ms": 0, "end_ms": 1000}],
                "segments": [{"index": 0, "translation": "Xie Xie"}],
            },
            [0],
            "vi",
        )


def test_krouter_ai_translation_accepts_full_vi_json_contract(tmp_path):
    service = KRouterAiTranslationService(
        AiTranslationConfig(api_key="test-key", cache_dir=str(tmp_path), quality_check=False)
    )

    validated = service._validate_translation_payload(
        {
            "_request_segments": [{"index": 0, "text": "I need to speak to Liz.", "start_ms": 0, "end_ms": 1200}],
            "segments": [
                {
                    "id": "0",
                    "full_vi": "Cho tôi gặp Liz.",
                    "anchors_preserved": ["gặp Liz"],
                    "dropped": [],
                    "needs_review": False,
                    "reason": "Giữ hành động cần gặp Liz.",
                }
            ],
        },
        [0],
        "vi",
    )

    assert validated == {0: "Cho tôi gặp Liz."}
