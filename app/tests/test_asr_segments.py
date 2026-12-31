from __future__ import annotations

import json
from types import SimpleNamespace

from app.core.asr_segments import (
    AsrSegmentNormalizationConfig,
    AsrSegmentNormalizer,
    save_track_as_transcript_segments,
    transcript_segments_to_subtitle_document,
    transcript_segments_to_subtitle_track,
)
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack


def test_asr_normalizer_removes_silence_merges_short_splits_long_and_logs():
    logs: list[str] = []
    normalizer = AsrSegmentNormalizer(
        AsrSegmentNormalizationConfig(
            min_duration=0.25,
            short_duration=0.6,
            merge_max_gap=0.3,
            max_duration=2.0,
            low_confidence_threshold=0.55,
        )
    )
    raw_segments = [
        {"start": 0.0, "end": 0.15, "text": " ", "confidence": 0.9},
        {"start": 0.2, "end": 0.55, "text": "Xin", "confidence": 0.4},
        {"start": 0.65, "end": 1.0, "text": "chào", "confidence": 0.6},
        {
            "start": 2.0,
            "end": 7.0,
            "text": "đây là một câu rất dài cần được tách ra cho dễ dịch và tạo giọng",
            "confidence": 0.95,
        },
    ]

    result = normalizer.normalize(raw_segments, language="vi", on_log=logs.append)

    assert result.source_segment_count == 4
    assert result.removed_count == 1
    assert result.merged_count == 1
    assert result.split_count >= 1
    assert result.low_confidence_count == 1
    assert result.segments[0].original_text == "Xin chào"
    assert result.segments[0].id == "seg_0001"
    assert all(segment.duration <= 2.01 for segment in result.segments[1:])
    assert any("ASR chuẩn hóa" in line for line in logs)
    assert any("confidence thấp" in line for line in logs)


def test_asr_normalizer_saves_transcript_segments_json(tmp_path):
    output = tmp_path / "transcript_segments.json"
    result = AsrSegmentNormalizer().normalize(
        [SimpleNamespace(start=1.0, end=2.0, text=" hello ", no_speech_prob=0.1)],
        language="en",
        output_json_path=output,
    )

    data = json.loads(output.read_text(encoding="utf-8"))

    assert result.json_path == str(output)
    assert data["language"] == "en"
    assert data["segments"][0]["id"] == "seg_0001"
    assert data["segments"][0]["start_time"] == 1.0
    assert data["segments"][0]["end_time"] == 2.0
    assert data["segments"][0]["original_text"] == "hello"
    assert data["segments"][0]["duration"] == 1.0
    assert data["segments"][0]["confidence"] == 0.9


def test_asr_normalizer_splits_long_segment_by_word_timestamps_instead_of_even_windows():
    normalizer = AsrSegmentNormalizer(
        AsrSegmentNormalizationConfig(
            min_duration=0.4,
            short_duration=0.4,
            merge_max_gap=0.25,
            max_duration=3.0,
        )
    )
    raw_segments = [
        SimpleNamespace(
            start=0.0,
            end=9.0,
            text="First part. Second part. Third part.",
            confidence=0.92,
            words=[
                SimpleNamespace(start=0.0, end=0.6, word="First"),
                SimpleNamespace(start=0.6, end=1.2, word="part."),
                SimpleNamespace(start=3.0, end=3.8, word="Second"),
                SimpleNamespace(start=3.8, end=4.6, word="part."),
                SimpleNamespace(start=6.8, end=7.6, word="Third"),
                SimpleNamespace(start=7.6, end=8.4, word="part."),
            ],
        )
    ]

    result = normalizer.normalize(raw_segments, language="en")

    assert [(round(item.start_time, 1), round(item.end_time, 1), item.original_text) for item in result.segments] == [
        (0.0, 1.2, "First part."),
        (3.0, 4.6, "Second part."),
        (6.8, 8.4, "Third part."),
    ]


def test_transcript_segments_convert_back_to_subtitle_models():
    result = AsrSegmentNormalizer().normalize(
        [{"start_time": 0.0, "end_time": 1.2, "original_text": "Xin chào"}],
        language="vi",
    )

    track = transcript_segments_to_subtitle_track(result)
    document = transcript_segments_to_subtitle_document(result)

    assert track.language == "vi"
    assert track.segments[0].start_ms == 0
    assert track.segments[0].end_ms == 1200
    assert track.segments[0].text == "Xin chào"
    assert track.style["asr_normalization"]["segment_count"] == 1
    assert document.lines[0].text == "Xin chào"


def test_save_track_as_transcript_segments_writes_shared_schema(tmp_path):
    track = SubtitleTrack(
        language="en",
        segments=[
            SubtitleSegment(0, 1000, "Hello"),
            SubtitleSegment(1300, 2200, "World"),
        ],
    )
    output = tmp_path / "transcript_segments.json"
    logs: list[str] = []

    save_track_as_transcript_segments(track, output, source="test", extra_meta={"model": "fake"}, on_log=logs.append)
    data = json.loads(output.read_text(encoding="utf-8"))

    assert data["source"] == "test"
    assert data["meta"]["model"] == "fake"
    assert data["summary"]["segment_count"] == 2
    assert data["segments"][1]["id"] == "seg_0002"
    assert data["segments"][1]["start_time"] == 1.3
    assert any("transcript_segments.json" in line for line in logs)
