from __future__ import annotations

import json

from app.core.localization_orchestrator import build_localization_decision
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.translated_segments import (
    DurationAwareSegmentTranslator,
    SourceTranscriptSegment,
    TranslationTimingConfig,
    build_translated_segment,
    estimate_speech_duration,
    format_subtitle_text,
    load_transcript_segments,
    repair_translated_segments_file,
    save_translated_track_as_segments,
    translated_segments_to_subtitle_track,
)


class _FakeProvider:
    def __init__(self):
        self.calls: list[str] = []

    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        del target_language, source_language
        self.calls.append(text)
        if text == "bad":
            raise RuntimeError("network down")
        if text == "long":
            return "có thể thấy rằng nhân vật chính đang cố gắng giải thích toàn bộ sự việc một cách rất là chi tiết"
        return f"vi:{text}"


def test_translate_transcript_file_outputs_failed_and_shortened_segments(tmp_path):
    input_json = tmp_path / "transcript_segments.json"
    output_json = tmp_path / "translated_segments.json"
    input_json.write_text(
        json.dumps(
            {
                "segments": [
                    {"id": "seg_0001", "start_time": 0.0, "end_time": 1.0, "duration": 1.0, "original_text": "long"},
                    {"id": "seg_0002", "start_time": 1.2, "end_time": 2.0, "duration": 0.8, "original_text": "bad"},
                    {"id": "seg_0003", "start_time": 2.2, "end_time": 2.8, "duration": 0.6, "original_text": ""},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logs: list[str] = []
    provider = _FakeProvider()
    translator = DurationAwareSegmentTranslator(
        provider,
        TranslationTimingConfig(max_chars_per_line=16, max_lines=2, chars_per_second=11, words_per_second=2.4),
    )

    result = translator.translate_file(input_json, output_json, source_language="en", on_log=logs.append)
    data = json.loads(output_json.read_text(encoding="utf-8"))

    assert result.ok_count == 1
    assert result.failed_count == 2
    assert result.shortened_count == 1
    assert provider.calls == ["long", "bad"]
    assert data["segments"][0]["status"] == "ok"
    assert data["segments"][0]["translated_text"]
    assert all(len(line) <= 16 for line in data["segments"][0]["translated_text"].splitlines())
    assert data["segments"][1]["status"] == "failed"
    assert "network down" in data["segments"][1]["error"]
    assert data["segments"][2]["status"] == "failed"
    assert "segment rỗng" in data["segments"][2]["error"]
    assert any("rút gọn" in line for line in logs)


def test_load_transcript_segments_repairs_latin1_mojibake_chinese(tmp_path):
    input_json = tmp_path / "transcript_segments.json"
    original = bytes.fromhex(
        "e8bf99e6aca1e99da2e8af95e5a4aae9878de8a681e4ba86efbc8ce58d83e4b887e588abe8bf9fe588b0e38082"
    ).decode("utf-8")
    mojibake = original.encode("utf-8").decode("latin-1")
    input_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 2.0,
                        "duration": 2.0,
                        "original_text": mojibake,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    segments = load_transcript_segments(input_json)

    assert segments[0].original_text == original

def test_save_translated_track_as_segments_and_convert_back_to_subtitle_track(tmp_path):
    original = SubtitleTrack(
        language="en",
        segments=[
            SubtitleSegment(0, 1000, "hello"),
            SubtitleSegment(1200, 2500, "bye"),
        ],
    )
    translated = SubtitleTrack(
        language="vi",
        segments=[
            SubtitleSegment(0, 1000, "hello", "xin chào"),
            SubtitleSegment(1200, 2500, "bye", "tạm biệt nhé"),
        ],
    )
    output_json = tmp_path / "translated_segments.json"

    result = save_translated_track_as_segments(
        original,
        translated,
        output_json,
        target_language="vi",
        config=TranslationTimingConfig(max_chars_per_line=20),
    )
    track = translated_segments_to_subtitle_track(result)
    data = json.loads(output_json.read_text(encoding="utf-8"))

    assert result.failed_count == 0
    assert data["segments"][0]["translated_text"] == "xin chào"
    assert track.segments[0].text == "hello"
    assert track.segments[0].translation == "xin chào"
    assert track.style["translated_segments"]["failed_count"] == 0


def test_save_translated_track_rewrites_contextual_chinese_vi_lines(tmp_path):
    def u(hex_text: str) -> str:
        return bytes.fromhex(hex_text).decode("utf-8")

    original = SubtitleTrack(
        language="zh",
        segments=[
            SubtitleSegment(
                0, 4000, u("e982a3e68891e4bbace58ebbe689bee6a0bce6a191e58588e7949fe5819ae68385e4ba86e5989be38082")
            )
        ],
    )
    translated = SubtitleTrack(
        language="vi",
        segments=[
            SubtitleSegment(
                0,
                4000,
                original.segments[0].text,
                u(
                    "53617520c491c3b3206368c3ba6e672074c3b46920c49169206cc3a06d2074c3ac6e682076e1bb9b6920c3b46e6720476573616e672e"
                ),
            )
        ],
    )

    result = save_translated_track_as_segments(
        original,
        translated,
        tmp_path / "translated_segments.json",
        target_language="vi",
        config=TranslationTimingConfig(max_chars_per_line=80, max_speech_duration_ratio=2.0),
    )

    assert result.failed_count == 0
    assert result.segments[0].translated_text == u(
        "56e1baad79206368c3ba6e6720746120c491692074c3ac6d20c3b46e6720476573616e67206e68e1bb9d206769c3ba702063687579e1bb876e206ec3a07920c491692e"
    )


def test_format_subtitle_text_limits_to_two_lines():
    config = TranslationTimingConfig(max_chars_per_line=12, max_lines=2)

    formatted = format_subtitle_text("đây là một câu phụ đề cần xuống dòng gọn gàng", config)

    lines = formatted.splitlines()
    assert len(lines) <= 2
    assert all(len(line) <= 12 for line in lines)


def test_estimate_speech_duration_uses_words_and_chars():
    short = estimate_speech_duration("xin chào", TranslationTimingConfig())
    long = estimate_speech_duration("xin chào đây là một câu dài hơn rất nhiều", TranslationTimingConfig())

    assert short > 0
    assert long > short

def test_duration_rewrite_keeps_meaning_when_name_only_compaction_would_fragment():
    segment = SourceTranscriptSegment(
        id="seg_0009",
        start_time=18.21,
        end_time=19.07,
        duration=0.86,
        original_text="Plato, he went afraid.",
    )

    result = build_translated_segment(
        segment,
        "Plato, \u00f4ng \u1ea5y kh\u00f4ng h\u1ec1 s\u1ee3 h\u00e3i.",
        config=TranslationTimingConfig(
            max_chars_per_line=32,
            max_lines=2,
            chars_per_second=9.5,
            words_per_second=1.95,
            max_speech_duration_ratio=0.95,
            manual_review_ratio=1.25,
        ),
    )

    assert result.status == "ok"
    assert result.spoken_vi != "Plato"
    assert "kh\u00f4ng" in result.spoken_vi
    assert "s\u1ee3" in result.spoken_vi
    assert result.needs_review is True

def test_repair_translated_segments_file_rewrites_cached_name_only_fragment(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "target_language": "vi",
                "segments": [
                    {
                        "id": "seg_0009",
                        "start_time": 18.21,
                        "end_time": 19.07,
                        "duration": 0.86,
                        "original_text": "Plato, he went afraid.",
                        "translated_text": "Plato",
                        "full_vi": "Plato, \u00f4ng \u1ea5y kh\u00f4ng h\u1ec1 s\u1ee3 h\u00e3i.",
                        "spoken_vi": "Plato",
                        "subtitle_vi": "Plato",
                        "needs_review": False,
                        "status": "ok",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result, changed = repair_translated_segments_file(
        translated_json,
        config=TranslationTimingConfig(
            max_chars_per_line=32,
            max_lines=2,
            chars_per_second=9.5,
            words_per_second=1.95,
            max_speech_duration_ratio=0.95,
            manual_review_ratio=1.25,
        ),
    )
    repaired = json.loads(translated_json.read_text(encoding="utf-8"))["segments"][0]

    assert result is not None
    assert changed == 1
    assert repaired["spoken_vi"] != "Plato"
    assert "kh\u00f4ng" in repaired["spoken_vi"]
    assert "s\u1ee3" in repaired["spoken_vi"]
    assert repaired["needs_review"] is True

    decision = build_localization_decision(
        translated_segments_json=translated_json,
        render_report={
            "blocking_errors": [],
            "subtitle_original_removed_score": 96.0,
            "target_subtitle_visible_score": 97.0,
            "subtitle_sync_score": 98.0,
            "audio_sync_score": 98.0,
            "render_quality_score": 99.0,
            "resolution_match": True,
            "fps_match": True,
            "audio_exists": True,
            "duration_diff_seconds": 0.02,
            "total_score": 98.0,
        },
        require_tts=False,
    )

    assert decision["final_decision"] == "draft"
    assert "fragment_or_semantic_loss" not in decision["segments"][0]["issues"]
