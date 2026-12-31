from __future__ import annotations

import json

from app.core.translated_segments import (
    DurationAwareSegmentTranslator,
    SourceTranscriptSegment,
    TranslationTimingConfig,
    _ascii_fold,
    build_translated_segment,
)


def test_build_translated_segment_repairs_untranslated_rush_hour_boast_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0008",
        start_time=12.15,
        end_time=14.83,
        original_text="My daddy wants to arrest 15 people in one night by himself.",
        duration=2.68,
    )

    item = build_translated_segment(
        segment,
        "My daddy wants to arrest 15 people in one night by himself.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=32,
            chars_per_second=19.6,
            words_per_second=3.78,
            max_speech_duration_ratio=1.5,
            manual_review_ratio=1.8,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert item.status == "ok"
    assert "my daddy" not in lowered
    assert "arrest" not in lowered
    assert "15" in lowered
    assert any(token in lowered for token in ("bo toi", "ba toi"))
    assert any(token in lowered for token in ("bat", "tom"))


def test_build_translated_segment_repairs_untranslated_dont_talk_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0014",
        start_time=29.41,
        end_time=30.23,
        original_text="Don't talk about my father.",
        duration=0.82,
    )

    item = build_translated_segment(
        segment,
        "Don't talk about my father.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=19.6,
            words_per_second=3.78,
            max_speech_duration_ratio=1.5,
            manual_review_ratio=1.8,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert item.status == "ok"
    assert "don't" not in lowered
    assert "talk" not in lowered
    assert any(token in lowered for token in ("dung", "nhac", "noi"))
    assert any(token in lowered for token in ("bo toi", "ba toi"))


def test_translator_repairs_empty_provider_output_when_source_has_known_semantic_minimal(tmp_path):
    input_json = tmp_path / "transcript_segments.json"
    output_json = tmp_path / "translated_segments.json"
    input_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 3.19,
                        "end_time": 4.91,
                        "duration": 1.72,
                        "original_text": "My father was also a policeman.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    class _EmptyProvider:
        def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
            del text, target_language, source_language
            return ""

    translator = DurationAwareSegmentTranslator(_EmptyProvider(), TranslationTimingConfig(target_language="vi"))

    result = translator.translate_file(input_json, output_json, source_language="en")
    data = json.loads(output_json.read_text(encoding="utf-8"))
    lowered = data["segments"][0]["translated_text"].casefold()

    assert result.ok_count == 1
    assert result.failed_count == 0
    assert data["segments"][0]["status"] == "ok"
    assert "policeman" not in lowered
    assert data["segments"][0]["translated_text"]
