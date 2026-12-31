from __future__ import annotations

import json
from pathlib import Path

from app.core.localization_orchestrator import build_localization_decision


def _write_json(path: Path, payload: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def test_localization_decision_rejects_fragment_even_when_render_scores_pass(tmp_path):
    transcript = _write_json(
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
    translated = _write_json(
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
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "raw_duration": 0.4,
                    "final_duration": 1.2,
                    "text": "Ted",
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        voice_timeline_json=voice,
        render_report=render_report,
    )

    assert decision["final_decision"] == "reject"
    assert decision["quality"] == "draft"
    assert decision["stage_results"]["translation"]["status"] == "failed"
    assert decision["stage_results"]["final_qa"]["status"] == "failed"
    assert decision["segments"][0]["needs_review"] is True
    assert "fragment_or_semantic_loss" in decision["segments"][0]["issues"]


def test_localization_decision_rejects_thats_what_he_said_pronoun_only_rewrite(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0005",
                    "start_time": 10.42,
                    "end_time": 11.14,
                    "duration": 0.72,
                    "original_text": "That's what he said.",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0005",
                    "start_time": 10.42,
                    "end_time": 11.14,
                    "duration": 0.72,
                    "original_text": "That's what he said.",
                    "full_vi": "Anh ấy đã nói vậy.",
                    "spoken_vi": "Anh ấy",
                    "subtitle_vi": "Anh ấy",
                    "translated_text": "Anh ấy",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        render_report=render_report,
        require_tts=False,
    )

    assert decision["final_decision"] == "reject"
    assert decision["stage_results"]["translation"]["status"] == "failed"
    assert decision["segments"][0]["needs_review"] is True
    assert "fragment_or_semantic_loss" in decision["segments"][0]["issues"]


def test_localization_decision_allows_filler_when_source_is_filler_only(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.79,
                    "end_time": 1.63,
                    "duration": 0.84,
                    "original_text": "Oh",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.79,
                    "end_time": 1.63,
                    "duration": 0.84,
                    "original_text": "Oh",
                    "full_vi": "Oi",
                    "spoken_vi": "Oi",
                    "subtitle_vi": "Oi",
                    "translated_text": "Oi",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        render_report=render_report,
        require_tts=False,
    )

    assert decision["final_decision"] == "final"
    assert decision["stage_results"]["translation"]["status"] == "ok"
    assert decision["stage_results"]["rewrite"]["status"] == "ok"
    assert "fragment_or_semantic_loss" not in decision["segments"][0]["issues"]
    assert "dangling_or_fragment_rewrite" not in decision["segments"][0]["issues"]


def test_localization_decision_rejects_ok_segment_that_keeps_source_english(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0008",
                    "start_time": 12.15,
                    "end_time": 14.83,
                    "duration": 2.68,
                    "original_text": "My daddy wants to arrest 15 people in one night by himself.",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0008",
                    "start_time": 12.15,
                    "end_time": 14.83,
                    "duration": 2.68,
                    "original_text": "My daddy wants to arrest 15 people in one night by himself.",
                    "full_vi": "My daddy wants to arrest 15 people in one night by himself.",
                    "spoken_vi": "My daddy wants to arrest 15 people in one night by himself.",
                    "subtitle_vi": "My daddy wants to arrest 15 people in one night by himself.",
                    "translated_text": "My daddy wants to arrest 15 people in one night by himself.",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        render_report=render_report,
        require_tts=False,
    )

    assert decision["final_decision"] == "reject"
    assert decision["stage_results"]["translation"]["status"] == "failed"
    assert "fragment_or_semantic_loss" in decision["segments"][0]["issues"]


def test_localization_decision_uses_final_voice_duration_when_raw_cache_duration_is_zero(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "original_text": "Hello there.",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "original_text": "Hello there.",
                    "full_vi": "Xin chao.",
                    "spoken_vi": "Xin chao.",
                    "subtitle_vi": "Xin chao.",
                    "translated_text": "Xin chao.",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 1.2,
                    "duration": 1.2,
                    "raw_duration": 0.0,
                    "final_duration": 1.2,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        voice_timeline_json=voice,
        render_report=render_report,
    )

    assert decision["final_decision"] == "final"
    assert "tts_too_short_for_slot" not in decision["segments"][0]["issues"]


def test_localization_decision_allows_short_tts_when_translation_is_complete(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.12,
                    "end_time": 3.555,
                    "duration": 3.435,
                    "original_text": "Sometimes I feel like everyone I work with is.",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.12,
                    "end_time": 3.555,
                    "duration": 3.435,
                    "original_text": "Sometimes I feel like everyone I work with is.",
                    "full_vi": "Doi khi toi thay ai lam cung toi cung vay.",
                    "spoken_vi": "Doi khi toi thay ai lam cung toi cung vay.",
                    "subtitle_vi": "Doi khi toi thay ai lam cung toi cung vay.",
                    "translated_text": "Doi khi toi thay ai lam cung toi cung vay.",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    voice = _write_json(
        tmp_path / "voice_timeline.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.12,
                    "end_time": 3.555,
                    "duration": 3.435,
                    "raw_duration": 1.92,
                    "final_duration": 1.92,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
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
    }

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        voice_timeline_json=voice,
        render_report=render_report,
    )

    assert decision["final_decision"] == "final"
    assert decision["stage_results"]["tts_alignment"]["status"] == "ok"
    assert decision["segments"][0]["needs_review"] is False
    assert "tts_too_short_for_slot" not in decision["segments"][0]["issues"]


def test_localization_decision_drafts_when_any_segment_needs_review(tmp_path):
    transcript = _write_json(
        tmp_path / "transcript_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "original_text": "Are you coming to eatừ",
                }
            ]
        },
    )
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "original_text": "Are you coming to eatừ",
                    "full_vi": "Cậu định đi ăn không?",
                    "spoken_vi": "Cậu định đi ăn không?",
                    "subtitle_vi": "Cậu định đi ăn không?",
                    "translated_text": "Cậu định đi ăn không?",
                    "needs_review": True,
                    "reason": "manual semantic check required",
                    "status": "ok",
                }
            ]
        },
    )

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
    )

    assert decision["status"] == "needs_review"
    assert decision["quality"] == "draft"
    assert decision["final_decision"] == "draft"
    assert decision["stage_results"]["final_qa"]["status"] == "needs_review"
    assert decision["segments"][0]["needs_review"] is True


def test_localization_decision_soft_passes_single_duration_tts_review(tmp_path):
    transcript_segments = []
    translated_segments = []
    voice_segments = []
    for index in range(1, 13):
        segment_id = f"seg_{index:04d}"
        start = float(index * 2)
        duration = 0.48 if index == 6 else 1.2
        end = start + duration
        source_text = "气货款" if index == 6 else f"Line {index}"
        full_vi = "Tiền hàng đâu?" if index == 6 else f"Câu {index}"
        spoken_vi = "Tiền hàng đâu" if index == 6 else f"Câu {index}"
        transcript_segments.append(
            {
                "id": segment_id,
                "start_time": start,
                "end_time": end,
                "duration": duration,
                "original_text": source_text,
            }
        )
        translated = {
            "id": segment_id,
            "start_time": start,
            "end_time": end,
            "duration": duration,
            "original_text": source_text,
            "full_vi": full_vi,
            "spoken_vi": spoken_vi,
            "subtitle_vi": spoken_vi,
            "translated_text": spoken_vi,
            "needs_review": False,
            "status": "ok",
        }
        voice = {
            "id": segment_id,
            "start_time": start,
            "end_time": end,
            "duration": duration,
            "raw_duration": duration,
            "final_duration": duration,
            "status": "ok",
        }
        if index == 6:
            translated["needs_review"] = True
            translated["reason"] = "duration_policy: still too long after rewrite; needs manual review."
            voice["raw_duration"] = 0.92
            voice["final_duration"] = 0.92
        translated_segments.append(translated)
        voice_segments.append(voice)

    transcript = _write_json(tmp_path / "transcript_segments.json", {"segments": transcript_segments})
    translated = _write_json(tmp_path / "translated_segments.json", {"segments": translated_segments})
    voice = _write_json(tmp_path / "voice_timeline.json", {"segments": voice_segments})

    decision = build_localization_decision(
        transcript_segments_json=transcript,
        translated_segments_json=translated,
        voice_timeline_json=voice,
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
    )

    assert decision["final_decision"] == "final"
    assert decision["quality"] == "final"
    assert decision["stage_results"]["tts_alignment"]["status"] == "ok"
    assert decision["segments"][5]["issues"] == [
        "duration_policy: still too long after rewrite; needs manual review.",
        "tts_too_long",
    ]

def test_localization_decision_rejects_residual_source_text_in_subtitle_lane(tmp_path):
    translated = _write_json(
        tmp_path / "translated_segments.json",
        {
            "segments": [
                {
                    "id": "seg_0001",
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "duration": 2.0,
                    "original_text": "Hello.",
                    "full_vi": "Xin chào.",
                    "spoken_vi": "Xin chào.",
                    "subtitle_vi": "Xin chào.",
                    "translated_text": "Xin chào.",
                    "needs_review": False,
                    "status": "ok",
                }
            ]
        },
    )
    render_report = {
        "blocking_errors": ["subtitle_original_removed_score < 90 (82.00)"],
        "subtitle_original_removed_score": 82.0,
        "target_subtitle_visible_score": 96.0,
        "subtitle_sync_score": 96.0,
        "audio_sync_score": 96.0,
        "render_quality_score": 96.0,
        "resolution_match": True,
        "fps_match": True,
        "audio_exists": True,
        "duration_diff_seconds": 0.01,
        "total_score": 93.0,
    }

    decision = build_localization_decision(
        translated_segments_json=translated,
        render_report=render_report,
    )

    assert decision["final_decision"] == "reject"
    assert decision["stage_results"]["text_removal"]["status"] == "failed"
    assert decision["stage_results"]["text_removal"]["residual_text_detected"] is True
