from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.auto_translate_video import (
    DEFAULT_AUTO_TRANSLATE_CONFIG,
    AutoTranslateVideoLoop,
    _build_transcript_segments_from_ocr_entries,
    _filter_subtitle_regions_for_final_render,
    _final_render_text_remove_mode,
    _infer_text_language,
    _merge_transcript_segments_with_ocr_entries,
    _ocr_fallback_text_is_usable,
    _ocr_segment_needs_stt_repair,
    _score_functional_quality,
    _should_prefer_ocr_transcript,
    _strict_bottom_clean_regions_for_final_render,
    _stt_repair_is_better,
    _timeline_clean_regions_for_final_render,
    _trim_stt_repair_context_overlap,
)
from app.core.cache_manager import auto_translate_config_from_payload, workflow_payload_from_saved_config
from app.core.config import AppConfig
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translated_segments import TranslationTimingConfig


def test_auto_translate_fast_defaults_skip_expensive_optional_passes():
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["tts_reuse_cache"] is True
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["asr_confirm_detected_language"] is False
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["source_ocr_refine_enabled"] is False
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["ocr_fast_visual_detector"] is True
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["ocr_max_frames"] <= 32
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["ocr_parallelism"] >= 2
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["final_render_max_clean_regions"] >= 48
    assert DEFAULT_AUTO_TRANSLATE_CONFIG["post_render_ocr_eval"] is False


def test_payload_auto_translate_config_sets_fast_step_budgets():
    payload = {
        "ocr_sample_count": 6,
        "ocr_blur_strength": 34,
        "tts_voice": "edge:vi-VN-NamMinhNeural",
        "translation_language": "Tiếng Việt",
    }

    config = auto_translate_config_from_payload(payload, AppConfig())

    assert config["tts_reuse_cache"] is True
    assert config["translation_reuse_cache"] is True
    assert config["asr_confirm_detected_language"] is False
    assert config["source_ocr_refine_enabled"] is False
    assert config["ocr_fast_visual_detector"] is True
    assert config["ocr_max_frames"] <= 32
    assert config["ocr_parallelism"] == 4

def test_saved_workflow_payload_uses_precise_ocr_render_defaults():
    payload = workflow_payload_from_saved_config(AppConfig())

    assert payload["ocr_sample_count"] == 8
    assert payload["ocr_min_confidence"] == 45.0
    assert payload["ocr_remove_watermarks"] is True
    assert payload["crf"] == 20

    config = auto_translate_config_from_payload(payload, AppConfig())

    assert config["ocr_max_frames"] == 32
    assert config["ocr_min_confidence"] == 45.0
    assert config["ocr_remove_watermarks"] is True
    assert config["final_render_max_clean_regions"] >= 48
    assert config["strict_bottom_subtitle_blur"] is False
    assert config["render_crf"] == 20

def test_payload_auto_translate_config_preserves_selected_translation_engine():
    payload = {
        "translation_language": "Tieng Viet",
        "translation_engine": "google_web",
    }

    config = auto_translate_config_from_payload(payload, AppConfig())

    assert config["translation_engine"] == "google_web"


def test_ocr_fallback_text_quality_rejects_single_character_noise():
    assert _ocr_fallback_text_is_usable("图") is False
    assert _ocr_fallback_text_is_usable("M") is False
    assert _ocr_fallback_text_is_usable("他们回来了") is True
    assert _ocr_fallback_text_is_usable("Where are you") is True


def test_build_transcript_segments_from_ocr_entries_filters_short_noise():
    entries = [
        SimpleNamespace(text="图", timestamp=1.0, confidence=82.0, start_time=0.7, end_time=2.2),
        SimpleNamespace(text="李", timestamp=13.0, confidence=58.0, start_time=12.7, end_time=14.2),
        SimpleNamespace(text="Where are you", timestamp=15.0, confidence=91.0, start_time=14.6, end_time=16.1),
    ]

    segments = _build_transcript_segments_from_ocr_entries(entries, source_duration=20.0)

    assert [item["original_text"] for item in segments] == ["Where are you"]


def test_translate_round_subtitles_prefers_document_translation(monkeypatch, tmp_path):
    class _FakeManager:
        def __init__(self, config, engine):
            self.config = config
            self.engine = engine
            self.last_provider_name = "groq:qwen/qwen3-32b"

        def validate_config(self) -> bool:
            return True

        def bind_runtime_callbacks(self, *, on_log=None) -> None:
            self.on_log = on_log

        def translate_document(self, document, **kwargs):
            del kwargs
            return SubtitleDocument(
                [
                    SubtitleLine(
                        line.index,
                        line.start_ms,
                        line.end_ms,
                        line.text,
                        f"vi:{line.text}",
                    )
                    for line in document.lines
                ],
                language="vi",
            )

    monkeypatch.setattr("app.core.auto_translate_video.TranslationEngineManager", _FakeManager)
    monkeypatch.setattr(
        "app.core.auto_translate_video.AppConfig.load", lambda: AppConfig(translation_default_engine="groq")
    )

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "language": "en",
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.5,
                        "duration": 1.5,
                        "original_text": "Have you ever been depressed?",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 1.5,
                        "end_time": 3.2,
                        "duration": 1.7,
                        "original_text": "I've always been depressed.",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )
    translated_json = tmp_path / "translated_segments.json"

    loop._translate_round_subtitles(
        transcript_json=transcript_json,
        translated_json=translated_json,
        source_language="en",
        timing_config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=64,
            chars_per_second=15.0,
            words_per_second=3.0,
            max_speech_duration_ratio=1.35,
        ),
    )

    data = json.loads(translated_json.read_text(encoding="utf-8"))
    assert data["summary"]["failed_count"] == 0
    assert data["segments"][0]["translated_text"] == "vi:Have you ever been depressed?"
    assert data["segments"][1]["translated_text"] == "vi:I've always been depressed."


def test_translate_round_subtitles_reuses_document_translation_cache(monkeypatch, tmp_path):
    calls = {"count": 0}

    class _FakeManager:
        def __init__(self, config, engine):
            self.config = config
            self.engine = engine
            self.last_provider_name = "ninerouter:cx/gpt-5.5"

        def validate_config(self) -> bool:
            return True

        def bind_runtime_callbacks(self, *, on_log=None) -> None:
            self.on_log = on_log

        def translate_document(self, document, **kwargs):
            calls["count"] += 1
            target = str(kwargs.get("target_language") or "vi")
            return SubtitleDocument(
                [
                    SubtitleLine(
                        line.index,
                        line.start_ms,
                        line.end_ms,
                        line.text,
                        f"{target}:{line.text}",
                    )
                    for line in document.lines
                ],
                language=target,
            )

    monkeypatch.setattr("app.core.auto_translate_video.TranslationEngineManager", _FakeManager)
    monkeypatch.setattr(
        "app.core.auto_translate_video.AppConfig.load",
        lambda: AppConfig(
            translation_default_engine="ninerouter",
            openai_compatible_base_url="https://api.trannhatcse.tokyo/v1",
            openai_compatible_model="cx/gpt-5.5",
        ),
    )

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "language": "zh",
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.2,
                        "duration": 1.2,
                        "original_text": "第一句",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 1.2,
                        "end_time": 2.6,
                        "duration": 1.4,
                        "original_text": "第二句",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )
    timing = TranslationTimingConfig(target_language="vi")
    first_json = tmp_path / "translated_first.json"
    second_json = tmp_path / "translated_second.json"

    loop._translate_round_subtitles(
        transcript_json=transcript_json,
        translated_json=first_json,
        source_language="zh",
        timing_config=timing,
    )
    loop._translate_round_subtitles(
        transcript_json=transcript_json,
        translated_json=second_json,
        source_language="zh",
        timing_config=timing,
    )

    assert calls["count"] == 1
    data = json.loads(second_json.read_text(encoding="utf-8"))
    assert data["json_path"] == str(second_json)
    assert data["input_json"] == str(transcript_json)
    assert data["segments"][0]["translated_text"] == "vi:第一句"

    loop._translate_round_subtitles(
        transcript_json=transcript_json,
        translated_json=tmp_path / "translated_en.json",
        source_language="zh",
        timing_config=TranslationTimingConfig(target_language="en"),
    )
    assert calls["count"] == 2


def test_translate_round_subtitles_requires_groq_when_selected(monkeypatch, tmp_path):
    class _FakeManager:
        def __init__(self, config, engine):
            self.config = config
            self.engine = engine
            self.last_provider_name = ""

        def validate_config(self) -> bool:
            return False

    monkeypatch.setattr("app.core.auto_translate_video.TranslationEngineManager", _FakeManager)
    monkeypatch.setattr(
        "app.core.auto_translate_video.AppConfig.load", lambda: AppConfig(translation_default_engine="groq")
    )

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "language": "en",
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.5,
                        "duration": 1.5,
                        "original_text": "Have you ever been depressed?",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )

    with pytest.raises(RuntimeError, match="Groq translation duoc chon"):
        loop._translate_round_subtitles(
            transcript_json=transcript_json,
            translated_json=tmp_path / "translated_segments.json",
            source_language="en",
            timing_config=TranslationTimingConfig(target_language="vi"),
        )


def test_translation_chunk_size_prefers_run_config(monkeypatch, tmp_path):
    monkeypatch.setattr("app.core.auto_translate_video.AppConfig.load", lambda: AppConfig(translation_chunk_size=35))
    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        config={"translation_chunk_size": 18},
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )

    assert loop._translation_chunk_size() == 18


def test_evaluate_round_uses_localization_gate_to_reject_semantic_fragment(tmp_path):
    class _FakeFfmpeg:
        def probe_video(self, path, require_audio=False):
            del path, require_audio
            return SimpleNamespace(
                duration=1.2,
                width=1280,
                height=720,
                fps=30.0,
                bitrate=1_000_000,
                has_audio=True,
            )

        def probe_audio_details(self, path, include_volume=True):
            del path, include_volume
            return {"duration": 1.2, "max_volume_db": -1.0}

    def _bytes(path: Path, size: int = 128) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return str(path)

    def _json(path: Path, payload: dict) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    transcript_json = _json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "original_text": "Ted, I need to speak to Liz.",
                }
            ]
        },
    )
    translated_json = _json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "original_text": "Ted, I need to speak to Liz.",
                    "full_vi": "Ted, tôi cần nói chuyện với Liz.",
                    "spoken_vi": "Ted",
                    "subtitle_vi": "Ted",
                    "translated_text": "Ted",
                    "status": "ok",
                }
            ]
        },
    )
    voice_timeline_json = _json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "raw_duration": 0.5,
                    "final_duration": 1.2,
                    "status": "ok",
                }
            ]
        },
    )
    subtitle_srt = tmp_path / "subtitle_target.srt"
    subtitle_srt.write_text("1\n00:00:00,000 --> 00:00:01,200\nTed\n\n", encoding="utf-8")
    text_regions = _json(tmp_path / "text_region_timeline.json", {"timeline": []})
    output_video = _bytes(tmp_path / "out.mp4")

    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )
    loop.ffmpeg = _FakeFfmpeg()
    evaluation = loop._evaluate_round(
        1,
        output_video=output_video,
        source_analysis=SimpleNamespace(
            duration=1.2,
            width=1280,
            height=720,
            fps=30.0,
            container_bitrate=1_000_000,
            video_bitrate=1_000_000,
        ),
        artifacts={
            "original_audio": _bytes(tmp_path / "original.wav"),
            "transcript_json": transcript_json,
            "source_srt": str(subtitle_srt),
            "translated_json": translated_json,
            "translated_srt": str(subtitle_srt),
            "translated_ass": "",
            "voice_timeline_json": voice_timeline_json,
            "full_voice_track": _bytes(tmp_path / "voice.wav"),
            "final_audio": _bytes(tmp_path / "final_audio.aac"),
            "text_region_timeline_json": text_regions,
            "text_removal_report_json": "",
            "processed_video": str(tmp_path / "input.mp4"),
            "subtitle_ass": "",
            "subtitle_srt": str(subtitle_srt),
            "round_video": output_video,
        },
        round_config=loop._initial_round_config(),
    )

    assert evaluation.passed is False
    assert "localization_reject" in evaluation.detected_issues
    assert evaluation.localization_decision["final_decision"] == "reject"

def test_evaluate_round_allows_draft_localization_review_warning(tmp_path):
    class _FakeFfmpeg:
        def probe_video(self, path, require_audio=False):
            del path, require_audio
            return SimpleNamespace(
                duration=2.0,
                width=1280,
                height=720,
                fps=30.0,
                bitrate=1_000_000,
                has_audio=True,
            )

        def probe_audio_details(self, path, include_volume=True):
            del path, include_volume
            return {"duration": 2.0, "max_volume_db": -1.0}

    def _bytes(path: Path, size: int = 128) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return str(path)

    def _json(path: Path, payload: dict) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    transcript_json = _json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "original_text": "A boy touched the frozen stream.",
                }
            ]
        },
    )
    translated_json = _json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "original_text": "A boy touched the frozen stream.",
                    "full_vi": "Một cậu bé chạm vào con suối đóng băng.",
                    "spoken_vi": "Một cậu bé chạm vào con suối đóng băng.",
                    "subtitle_vi": "Một cậu bé chạm vào con suối đóng băng.",
                    "translated_text": "Một cậu bé chạm vào con suối đóng băng.",
                    "status": "ok",
                    "needs_review": True,
                }
            ]
        },
    )
    voice_timeline_json = _json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "raw_duration": 1.0,
                    "final_duration": 2.0,
                    "status": "ok",
                }
            ]
        },
    )
    source_srt = tmp_path / "source.srt"
    source_srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nA boy touched the frozen stream.\n\n", encoding="utf-8")
    target_srt = tmp_path / "target.srt"
    target_srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nMột cậu bé chạm vào con suối đóng băng.\n\n",
        encoding="utf-8",
    )
    text_regions = _json(tmp_path / "text_region_timeline.json", {"timeline": []})
    output_video = _bytes(tmp_path / "out.mp4")

    loop = AutoTranslateVideoLoop(
        input_video=str(tmp_path / "input.mp4"),
        output_dir=tmp_path / "output",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
    )
    loop.ffmpeg = _FakeFfmpeg()
    evaluation = loop._evaluate_round(
        1,
        output_video=output_video,
        source_analysis=SimpleNamespace(
            duration=2.0,
            width=1280,
            height=720,
            fps=30.0,
            container_bitrate=1_000_000,
            video_bitrate=1_000_000,
        ),
        artifacts={
            "original_audio": _bytes(tmp_path / "original.wav"),
            "transcript_json": transcript_json,
            "source_srt": str(source_srt),
            "translated_json": translated_json,
            "translated_srt": str(target_srt),
            "translated_ass": "",
            "voice_timeline_json": voice_timeline_json,
            "full_voice_track": _bytes(tmp_path / "voice.wav"),
            "final_audio": _bytes(tmp_path / "final_audio.aac"),
            "text_region_timeline_json": text_regions,
            "text_removal_report_json": "",
            "processed_video": str(tmp_path / "input.mp4"),
            "subtitle_ass": "",
            "subtitle_srt": str(target_srt),
            "round_video": output_video,
        },
        round_config=loop._initial_round_config(),
    )

    assert evaluation.localization_decision["final_decision"] == "draft"
    assert evaluation.passed is True
    assert "localization_needs_review" not in evaluation.detected_issues


def test_filter_subtitle_regions_for_final_render_keeps_safe_top_and_body_regions():
    regions = [
        SimpleNamespace(
            region="subtitle",
            start_time=3.0,
            bbox=SimpleNamespace(x=680, y=920, w=560, h=120),
        ),
        SimpleNamespace(
            region="top",
            start_time=1.0,
            bbox=SimpleNamespace(x=840, y=64, w=180, h=120),
        ),
        SimpleNamespace(
            region="body",
            start_time=2.0,
            bbox=SimpleNamespace(x=860, y=320, w=260, h=170),
        ),
        SimpleNamespace(
            region="body",
            start_time=4.0,
            bbox=SimpleNamespace(x=0, y=308, w=307, h=772),
        ),
    ]

    filtered = _filter_subtitle_regions_for_final_render(
        regions,
        canvas_width=1920,
        canvas_height=1080,
        max_regions=24,
    )

    assert [getattr(item, "region", "") for item in filtered] == ["top", "body", "subtitle"]


def test_timeline_clean_regions_for_final_render_keeps_more_safe_regions_before_compacting(tmp_path):
    timeline = tmp_path / "text_region_timeline.json"
    items = []
    for index in range(30):
        items.append(
            {
                "id": f"region_{index:04d}",
                "start_time": float(index),
                "end_time": float(index) + 1.2,
                "text": f"text {index}",
                "region": "top" if index % 3 == 0 else ("body" if index % 3 == 1 else "subtitle"),
                "bbox": {
                    "x": 720 + (index % 4) * 12,
                    "y": 56 if index % 3 == 0 else (320 if index % 3 == 1 else 930),
                    "w": 180 if index % 3 == 0 else (240 if index % 3 == 1 else 420),
                    "h": 72 if index % 3 == 0 else (120 if index % 3 == 1 else 86),
                },
                "confidence": 96.0,
            }
        )
    timeline.write_text(json.dumps({"timeline": items}, ensure_ascii=False), encoding="utf-8")

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=1920,
        canvas_height=1080,
        padding=16,
        blur_strength=20,
        max_regions=24,
    )

    assert len(clean_regions) == 30


def test_timeline_clean_regions_for_final_render_keeps_safe_regions_outside_old_language_lanes(tmp_path):
    timeline = tmp_path / "off_lane_text_region_timeline.json"
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "title_mid",
                        "start_time": 0.0,
                        "end_time": 2.0,
                        "text": "",
                        "region": "title",
                        "bbox": {"x": 320, "y": 520, "w": 260, "h": 72},
                        "confidence": 95.0,
                    },
                    {
                        "id": "body_upper",
                        "start_time": 1.0,
                        "end_time": 3.0,
                        "text": "",
                        "region": "body",
                        "bbox": {"x": 760, "y": 320, "w": 240, "h": 148},
                        "confidence": 95.0,
                    },
                    {
                        "id": "subtitle_lane",
                        "start_time": 2.0,
                        "end_time": 4.0,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 240, "y": 1508, "w": 540, "h": 96},
                        "confidence": 96.0,
                    },
                    {
                        "id": "side_overlay_lower",
                        "start_time": 4.0,
                        "end_time": 6.0,
                        "text": "",
                        "region": "side_overlay",
                        "bbox": {"x": 862, "y": 660, "w": 110, "h": 88},
                        "confidence": 92.0,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=1080,
        canvas_height=1920,
        padding=16,
        blur_strength=20,
        max_regions=24,
    )

    assert len(clean_regions) == 4


def test_timeline_clean_regions_for_final_render_keeps_wide_real_subtitle_bands(tmp_path):
    timeline = tmp_path / "wide_subtitle_bands.json"
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "region_0001",
                        "start_time": 0.0,
                        "end_time": 2.12,
                        "text": "say hi daddy say hi daddy hi daddy",
                        "region": "subtitle",
                        "bbox": {"x": 456, "y": 818, "w": 1007, "h": 193},
                        "confidence": 96.0,
                    },
                    {
                        "id": "region_0002",
                        "start_time": 57.12,
                        "end_time": 60.12,
                        "text": "that's almost a grown white man you brought in here",
                        "region": "subtitle",
                        "bbox": {"x": 236, "y": 817, "w": 1446, "h": 193},
                        "confidence": 95.0,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=1920,
        canvas_height=1048,
        padding=22,
        blur_strength=34,
        max_regions=24,
    )

    assert len(clean_regions) == 2


def test_timeline_clean_regions_for_final_render_keeps_mid_screen_visual_subtitle_mask_tight(tmp_path):
    timeline = tmp_path / "spiderman_visual_subtitle.json"
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "region_0001",
                        "start_time": 0.12,
                        "end_time": 2.12,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 183, "y": 603, "w": 355, "h": 78},
                        "confidence": 92.0,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=34,
        max_regions=24,
    )

    assert len(clean_regions) == 1
    assert clean_regions[0].width <= 400
    assert clean_regions[0].height <= 110


def test_timeline_clean_regions_for_final_render_keeps_high_companion_subtitle(tmp_path):
    timeline = tmp_path / "high_companion_subtitle.json"
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "high_caption",
                        "start_time": 0.0,
                        "end_time": 2.12,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 208, "y": 322, "w": 128, "h": 63},
                        "confidence": 78.0,
                    },
                    {
                        "id": "normal_lane",
                        "start_time": 0.0,
                        "end_time": 3.12,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 162, "y": 563, "w": 265, "h": 45},
                        "confidence": 94.0,
                    },
                    {
                        "id": "left_edge_noise",
                        "start_time": 0.12,
                        "end_time": 2.12,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 0, "y": 322, "w": 71, "h": 61},
                        "confidence": 68.0,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=576,
        canvas_height=1024,
        padding=22,
        blur_strength=34,
        max_regions=24,
    )

    assert any(region.y <= 322 <= region.y + region.height for region in clean_regions)
    assert any(region.y <= 563 <= region.y + region.height for region in clean_regions)
    assert not any(region.x == 0 and region.y <= 322 <= region.y + region.height for region in clean_regions)


def test_timeline_clean_regions_for_final_render_merges_same_line_ocr_fragments(tmp_path):
    timeline = tmp_path / "fragmented_visual_subtitle.json"
    fragments = [
        (145, 1001, 107, 52),
        (285, 1001, 129, 52),
        (449, 1001, 110, 52),
        (581, 1001, 105, 52),
        (922, 1001, 149, 52),
    ]
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": f"fragment_{index}",
                        "start_time": 0.0,
                        "end_time": 2.61,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": x, "y": y, "w": w, "h": h},
                        "confidence": 72.0,
                    }
                    for index, (x, y, w, h) in enumerate(fragments, start=1)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=1080,
        canvas_height=1920,
        padding=22,
        blur_strength=30,
        max_regions=24,
    )

    assert any(region.x <= 130 and region.x + region.width >= 1080 for region in clean_regions)
    assert len(clean_regions) < len(fragments)

def test_timeline_clean_regions_for_final_render_keeps_low_res_landscape_bottom_hardsubs(tmp_path):
    timeline = tmp_path / "landscape_bottom_hardsubs.json"
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "bottom_line_1",
                        "start_time": 19.37,
                        "end_time": 25.98,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 327, "y": 488, "w": 329, "h": 79},
                        "confidence": 77.0,
                    },
                    {
                        "id": "bottom_line_2",
                        "start_time": 20.37,
                        "end_time": 25.98,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 257, "y": 486, "w": 517, "h": 82},
                        "confidence": 88.0,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=1024,
        canvas_height=576,
        padding=22,
        blur_strength=30,
        max_regions=24,
    )

    assert clean_regions
    assert any(region.start_time <= 20.37 and region.end_time >= 25.98 for region in clean_regions)
    assert any(region.y <= 486 <= region.y + region.height for region in clean_regions)


def test_timeline_clean_regions_for_final_render_skips_scattered_visual_scene_text(tmp_path):
    timeline = tmp_path / "white_chicks_scene_text.json"
    raw_regions = [
        (2.44, 3.99, "subtitle", 328, 701, 136, 55),
        (2.44, 3.99, "subtitle", 337, 870, 187, 121),
        (2.44, 3.99, "subtitle", 355, 963, 111, 65),
        (6.10, 9.89, "subtitle", 270, 659, 312, 98),
        (6.10, 12.13, "subtitle", 194, 666, 302, 88),
        (6.10, 9.89, "subtitle", 251, 882, 151, 141),
        (9.90, 15.05, "subtitle", 269, 409, 311, 73),
        (9.90, 15.05, "subtitle", 260, 458, 92, 60),
        (12.10, 15.05, "subtitle", 0, 532, 124, 78),
        (12.10, 15.05, "subtitle", 358, 546, 271, 56),
        (12.10, 15.05, "subtitle", 375, 724, 260, 125),
        (12.10, 15.05, "subtitle", 419, 854, 76, 60),
    ]
    timeline.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": f"region_{index:04d}",
                        "start_time": start,
                        "end_time": end,
                        "text": "",
                        "region": region,
                        "bbox": {"x": x, "y": y, "w": w, "h": h},
                        "confidence": 70.0,
                    }
                    for index, (start, end, region, x, y, w, h) in enumerate(raw_regions, start=1)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    clean_regions = _timeline_clean_regions_for_final_render(
        str(timeline),
        canvas_width=720,
        canvas_height=1280,
        padding=22,
        blur_strength=34,
        max_regions=24,
    )

    assert clean_regions == []


def test_final_render_text_remove_mode_uses_box_only_for_persistent_visual_lane(tmp_path):
    scattered = tmp_path / "scattered.json"
    scattered.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": f"scene_{index}",
                        "start_time": float(index),
                        "end_time": float(index) + 1.2,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 220 + index * 8, "y": y, "w": 220, "h": 56},
                    }
                    for index, y in enumerate([410, 540, 670, 860, 960, 530, 720, 850], start=1)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    persistent = tmp_path / "persistent.json"
    persistent.write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": f"caption_{index}",
                        "start_time": index * 1.8,
                        "end_time": index * 1.8 + 1.5,
                        "text": "",
                        "region": "subtitle",
                        "bbox": {"x": 243, "y": 716, "w": 341, "h": 103},
                    }
                    for index in range(8)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert _final_render_text_remove_mode("blur", str(scattered), canvas_width=720, canvas_height=1280) == "blur"
    assert (
        _final_render_text_remove_mode("blur", str(persistent), canvas_width=720, canvas_height=1280) == "subtitle_box"
    )


def test_filter_subtitle_regions_for_final_render_drops_off_lane_visual_false_positive():
    regions = [
        SimpleNamespace(
            id="region_0001",
            region="subtitle",
            text="",
            start_time=0.0,
            bbox=SimpleNamespace(x=286, y=920, w=506, h=98),
        ),
        SimpleNamespace(
            id="region_0002",
            region="subtitle",
            text="",
            start_time=2.12,
            bbox=SimpleNamespace(x=164, y=1113, w=497, h=114),
        ),
        SimpleNamespace(
            id="region_0003",
            region="subtitle",
            text="",
            start_time=5.12,
            bbox=SimpleNamespace(x=346, y=920, w=382, h=98),
        ),
        SimpleNamespace(
            id="region_0004",
            region="subtitle",
            text="",
            start_time=8.12,
            bbox=SimpleNamespace(x=310, y=920, w=456, h=98),
        ),
    ]

    filtered = _filter_subtitle_regions_for_final_render(
        regions,
        canvas_width=1080,
        canvas_height=1920,
        max_regions=24,
    )

    assert [getattr(item, "id", "") for item in filtered] == ["region_0001", "region_0003", "region_0004"]


def test_filter_subtitle_regions_for_final_render_keeps_lower_left_credit_text():
    regions = [
        SimpleNamespace(
            id="subtitle",
            region="subtitle",
            text="",
            start_time=0.0,
            end_time=3.12,
            bbox=SimpleNamespace(x=286, y=920, w=506, h=98),
        ),
        SimpleNamespace(
            id="lower_left_credit",
            region="watermark_center",
            text="",
            start_time=2.0,
            end_time=4.0,
            bbox=SimpleNamespace(x=96, y=1558, w=138, h=94),
        ),
        SimpleNamespace(
            id="right_menu_false_positive",
            region="watermark_center",
            text="",
            start_time=2.0,
            end_time=4.0,
            bbox=SimpleNamespace(x=742, y=1576, w=252, h=233),
        ),
        SimpleNamespace(
            id="next_subtitle",
            region="subtitle",
            text="",
            start_time=5.12,
            end_time=9.12,
            bbox=SimpleNamespace(x=346, y=920, w=382, h=98),
        ),
    ]

    filtered = _filter_subtitle_regions_for_final_render(
        regions,
        canvas_width=1080,
        canvas_height=1920,
        max_regions=24,
    )

    assert [getattr(item, "id", "") for item in filtered] == ["subtitle", "lower_left_credit", "next_subtitle"]
    assert filtered[0].end_time == 5.12
    assert filtered[1].bbox.x == 0
    assert filtered[1].bbox.y <= 1450
    assert filtered[1].bbox.w >= 500


def test_strict_bottom_clean_regions_replaces_bottom_regions_with_single_band():
    strict = SubtitleCleanOptions(x=0, y=1498, width=1080, height=422, start_time=0.0, end_time=191.0)
    regions = [
        SubtitleCleanOptions(x=0, y=1207, width=543, height=226, start_time=0.0, end_time=167.0),
        SubtitleCleanOptions(x=98, y=1424, width=884, height=235, start_time=3.7, end_time=177.0),
        SubtitleCleanOptions(x=405, y=806, width=402, height=157, start_time=13.2, end_time=172.5),
        SubtitleCleanOptions(x=840, y=64, width=180, height=90, start_time=1.0, end_time=4.0),
    ]

    clean_regions = _strict_bottom_clean_regions_for_final_render(
        regions,
        strict,
        canvas_width=1080,
        canvas_height=1920,
    )

    assert clean_regions[0] == regions[-1]
    assert clean_regions[1].x == 0
    assert clean_regions[1].y == 1207
    assert clean_regions[1].width == 1080
    assert clean_regions[1].height == 713
    assert clean_regions[1].start_time == 0.0
    assert clean_regions[1].end_time == 191.0


def test_strict_bottom_clean_regions_covers_high_lower_half_subtitle_lane():
    strict = SubtitleCleanOptions(x=0, y=1574, width=1080, height=346, start_time=0.0, end_time=144.433)
    regions = [
        SubtitleCleanOptions(x=314, y=1075, width=422, height=78, start_time=0.0, end_time=1.27),
        SubtitleCleanOptions(x=368, y=1076, width=304, height=77, start_time=1.97, end_time=4.27),
        SubtitleCleanOptions(x=0, y=1304, width=905, height=243, start_time=1.97, end_time=4.27),
        SubtitleCleanOptions(x=840, y=64, width=180, height=90, start_time=1.0, end_time=4.0),
    ]

    clean_regions = _strict_bottom_clean_regions_for_final_render(
        regions,
        strict,
        canvas_width=1080,
        canvas_height=1920,
    )

    assert clean_regions[0] == regions[-1]
    assert clean_regions[1].x == 0
    assert clean_regions[1].y <= 1015
    assert clean_regions[1].height == 1920 - clean_regions[1].y
    assert clean_regions[1].start_time == 0.0
    assert clean_regions[1].end_time == 144.433


def test_infer_text_language_detects_common_scripts():
    assert _infer_text_language("Xin chào mọi người") == "vi"
    assert _infer_text_language("Hello everyone") == "en"
    assert _infer_text_language("你好世界") == "zh"
    assert _infer_text_language("こんにちは") == "ja"
    assert _infer_text_language("안녕하세요") == "ko"


def test_score_functional_quality_requires_subtitle_and_blur_checks():
    points = _score_functional_quality(
        audio_extracted=True,
        source_language_detected="en",
        source_srt_created=True,
        source_srt_valid=True,
        translated_srt_created=True,
        translated_srt_language_valid=True,
        target_voice_created=True,
        target_voice_synced=True,
        video_text_detected=True,
        detected_text_matches_target_language=False,
        old_text_blurred=True,
        target_subtitle_burned=True,
        target_voice_mixed=True,
        duration_match=True,
        resolution_match=True,
        fps_match=True,
        output_has_audio=True,
        output_openable=True,
        original_text_removed_score=0.95,
        overall_score=0.94,
    )

    assert points["points_text_detection_blur"] == 15
    assert points["points_target_subtitle"] == 10
    assert points["total_quality_points"] >= 90


def test_merge_transcript_segments_with_ocr_entries_merges_short_group():
    segments = [
        {
            "id": "seg_0001",
            "start_time": 0.0,
            "end_time": 1.0,
            "duration": 1.0,
            "original_text": "Oh, I",
        },
        {
            "id": "seg_0002",
            "start_time": 1.0,
            "end_time": 2.2,
            "duration": 1.2,
            "original_text": "never said that.",
        },
        {
            "id": "seg_0003",
            "start_time": 2.2,
            "end_time": 3.5,
            "duration": 1.3,
            "original_text": "Next line stays.",
        },
    ]
    ocr_entries = [
        {
            "start_time": 0.1,
            "end_time": 2.1,
            "confidence": 99.0,
            "text": "Oh, you did not hear that.",
        }
    ]

    merged, stats = _merge_transcript_segments_with_ocr_entries(segments, ocr_entries)

    assert stats["replaced_segment_count"] == 2
    assert stats["merged_group_count"] == 1
    assert len(merged) == 2
    assert merged[0]["original_text"] == "Oh, you did not hear that."
    assert merged[0]["start_time"] == 0.0
    assert merged[0]["end_time"] == 2.2
    assert merged[1]["original_text"] == "Next line stays."


def test_merge_transcript_segments_with_ocr_entries_keeps_nearly_identical_text():
    segments = [
        {
            "id": "seg_0001",
            "start_time": 0.0,
            "end_time": 2.0,
            "duration": 2.0,
            "original_text": "Martha Stewart is perfect.",
        }
    ]
    ocr_entries = [
        {
            "start_time": 0.1,
            "end_time": 1.9,
            "confidence": 98.0,
            "text": "Martha Stewart is perfect.",
        }
    ]

    merged, stats = _merge_transcript_segments_with_ocr_entries(segments, ocr_entries)

    assert stats["replaced_segment_count"] == 0
    assert stats["merged_group_count"] == 0
    assert merged[0]["original_text"] == "Martha Stewart is perfect."


def test_ocr_segment_needs_stt_repair_detects_garbled_tail():
    assert _ocr_segment_needs_stt_repair(
        "And, uh, I have a feeling that it's actually aey jo jno jab euuoh w,I Aem Aquo ey alive."
    )
    assert not _ocr_segment_needs_stt_repair(
        "And I have a feeling that it's actually the only way I'm going to get out of here alive."
    )


def test_stt_repair_is_better_prefers_clean_retranscription():
    original = "And, uh, I have a feeling that it's actually aey jo jno jab euuoh w,I Aem Aquo ey alive."
    repaired = "And I have a feeling that it's actually the only way I'm going to get out of here alive."
    assert _stt_repair_is_better(original, repaired)


def test_trim_stt_repair_context_overlap_removes_previous_tail():
    previous = "You will? - I like your entrepreneurial drive."
    repaired = "drive and I have a feeling that it's actually the only way I'm going to get out of here alive."
    assert (
        _trim_stt_repair_context_overlap(previous, repaired)
        == "And I have a feeling that it's actually the only way I'm going to get out of here alive."
    )


def test_should_prefer_ocr_transcript_rejects_noisy_ocr_primary():
    source_segments = [
        {"original_text": "Would you mind handing", "start_time": 38.2, "end_time": 45.3},
        {"original_text": "me a towel, I think?", "start_time": 45.3, "end_time": 52.4},
        {
            "original_text": "I like your entrepreneurial drive, and I have a feeling that it's",
            "start_time": 137.5,
            "end_time": 141.5,
        },
        {
            "original_text": "actually the only way I'm going to get out of here alive.",
            "start_time": 141.5,
            "end_time": 145.6,
        },
    ]
    ocr_segments = [
        {"original_text": "Would you mind handing me a towelette, please?", "start_time": 47.3, "end_time": 50.9},
        {"original_text": "You will? - I like your entrepreneurial drive.", "start_time": 135.4, "end_time": 139.7},
        {
            "original_text": "drive and I have a feeling that it's actually the only way I'm going to get out of here alive.",
            "start_time": 138.5,
            "end_time": 144.5,
        },
        {"original_text": "That you have not yet washed yourhandsuu", "start_time": 130.2, "end_time": 133.5},
    ]

    assert not _should_prefer_ocr_transcript(source_segments, ocr_segments, source_duration=186.0)


def test_should_prefer_ocr_transcript_accepts_cleaner_ocr_when_source_bad():
    source_segments = [
        {"original_text": "reelamo e ew bupuey pupw nos pinom please?", "start_time": 47.3, "end_time": 50.9},
        {"original_text": "aey jo jno jab euuoh w,I Aem Aquo ey alive.", "start_time": 138.5, "end_time": 144.5},
        {"original_text": "odno o s a e m no o intheladies'room?", "start_time": 92.0, "end_time": 95.0},
        {"original_text": "st i n aey jo jno jah euuon", "start_time": 140.0, "end_time": 142.0},
        {"original_text": "blah blah đã?", "start_time": 10.0, "end_time": 12.0},
        {"original_text": "x y z qqq", "start_time": 14.0, "end_time": 16.0},
        {"original_text": "foo", "start_time": 20.0, "end_time": 21.0},
        {"original_text": "bar", "start_time": 22.0, "end_time": 23.0},
    ]
    ocr_segments = [
        {"original_text": "Would you mind handing me a towelette, please?", "start_time": 47.3, "end_time": 50.9},
        {
            "original_text": "So you want me to taste your cupcake in the ladies' room?",
            "start_time": 92.0,
            "end_time": 95.0,
        },
        {
            "original_text": "And, uh, I have a feeling that it's actually the only way I'm going to get out of here alive.",
            "start_time": 138.5,
            "end_time": 144.5,
        },
        {
            "original_text": "That is our beer-batter, maple-bacon spring break cupcake.",
            "start_time": 144.5,
            "end_time": 149.0,
        },
        {"original_text": "Martha Stewart is perfect.", "start_time": 20.0, "end_time": 22.0},
        {"original_text": "The woman probably doesn't even go to the bathroom.", "start_time": 24.0, "end_time": 27.0},
        {"original_text": "What's inappropriate about thatừ", "start_time": 95.0, "end_time": 98.0},
        {
            "original_text": "I know this is inappropriate, but we brought a cupcake here tonight.",
            "start_time": 87.0,
            "end_time": 92.0,
        },
    ]

    assert _should_prefer_ocr_transcript(source_segments, ocr_segments, source_duration=60.0)
