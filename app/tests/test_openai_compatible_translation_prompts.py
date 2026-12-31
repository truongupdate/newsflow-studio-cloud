from __future__ import annotations

from app.core.services.groq_translation_service import (
    GroqTranslationConfig,
    GroqTranslationService,
    SrtBlock,
)
from app.providers.openai_compatible_translation import (
    _build_compact_transcript_translation_prompt,
    _build_raw_srt_translation_prompt,
    _parse_and_validate_segments_response,
    _parse_compact_transcript_response,
)
from app.providers.translation_base import build_subtitle_translation_prompt, parse_json_segments_response


def test_compact_transcript_prompt_requires_semantic_anchor_preservation_for_vietnamese():
    prompt = _build_compact_transcript_translation_prompt(
        [{"index": 1, "text": "Nah, yo, hold my poodle. Santa's coming."}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "semantic anchors" in folded
    assert "hold my poodle" in folded
    assert "santa's coming" in folded
    assert "do not drop action/object" in folded


def test_compact_transcript_prompt_includes_hard_subtitle_localization_policy_for_vietnamese():
    prompt = _build_compact_transcript_translation_prompt(
        [{"index": 1, "text": "This OCR line is broken"}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "subtitle cứng trên màn hình" in folded
    assert "không dịch theo từng chữ" in folded
    assert "ocr bị vụn" in folded
    assert "ưu tiên chữ ocr/caption trên màn hình" in folded


def test_compact_transcript_prompt_requires_translation_editor_json_contract_for_vietnamese():
    prompt = _build_compact_transcript_translation_prompt(
        [{"index": 7, "text": "Ted, I need to speak to Liz."}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "return json only" in folded
    assert "full_vi" in prompt
    assert "anchors_preserved" in prompt
    assert "dropped" in prompt
    assert "needs_review" in prompt
    assert "reason" in prompt
    assert "i need to speak to liz" in folded


def test_raw_srt_prompt_requires_semantic_anchor_preservation_for_vietnamese():
    prompt = _build_raw_srt_translation_prompt(
        [{"index": 1, "start_ms": 0, "end_ms": 1000, "text": "Whatừ I'll take the ball for you."}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "semantic anchors" in folded
    assert "take the ball" in folded
    assert "do not drop action/object" in folded


def test_raw_srt_prompt_includes_hard_subtitle_localization_policy_for_vietnamese():
    prompt = _build_raw_srt_translation_prompt(
        [{"index": 1, "start_ms": 0, "end_ms": 1000, "text": "This OCR line is broken"}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "subtitle cứng trên màn hình" in folded
    assert "giữ mỗi câu đủ ngắn" in folded
    assert "đúng ngữ cảnh cảm xúc" in folded


def test_base_subtitle_prompt_requires_semantic_anchor_preservation_for_vietnamese():
    prompt = build_subtitle_translation_prompt(
        [{"index": 1, "text": "Nah, yo, hold my poodle. Santa's coming."}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "semantic anchors" in folded
    assert "hold my poodle" in folded
    assert "santa's coming" in folded


def test_base_subtitle_prompt_includes_hard_subtitle_localization_policy_for_vietnamese():
    prompt = build_subtitle_translation_prompt(
        [{"index": 1, "text": "This OCR line is broken"}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "subtitle cứng trên màn hình" in folded
    assert "không dịch theo từng chữ" in folded
    assert "ocr bị vụn" in folded
    assert "ưu tiên chữ ocr/caption trên màn hình" in folded


def test_base_subtitle_prompt_requires_full_vi_json_contract_for_vietnamese():
    prompt = build_subtitle_translation_prompt(
        [{"index": 3, "text": "Nah, yo, hold my poodle."}],
        "en",
        "vi",
    )

    folded = prompt.casefold()
    assert "return json only" in folded
    assert "full_vi" in prompt
    assert "anchors_preserved" in prompt
    assert "needs_review" in prompt
    assert "hold my poodle" in folded


def test_groq_batch_prompt_requires_semantic_anchor_preservation_for_vietnamese(tmp_path):
    service = GroqTranslationService(GroqTranslationConfig(cache_dir=str(tmp_path)))
    prompt = service._batch_translation_prompt(
        current_batch=[
            SrtBlock(
                index=1,
                timestamp="00:00:00,000 --> 00:00:01,000",
                text="Nah, yo, hold my poodle. Santa's coming.",
                start_ms=0,
                end_ms=1000,
            )
        ],
        global_context={},
        previous_translation_summary="",
        source_language="en",
        target_language="vi",
    )

    folded = prompt.casefold()
    assert "semantic anchors" in folded
    assert "hold my poodle" in folded
    assert "santa's coming" in folded


def test_full_document_parser_accepts_full_vi_id_and_preserves_review_metadata():
    parsed = _parse_and_validate_segments_response(
        """
        [
          {
            "id": "7",
            "full_vi": "Ted, cho tôi gặp Liz.",
            "anchors_preserved": ["Ted", "gặp Liz"],
            "dropped": [],
            "needs_review": false,
            "reason": "Giữ người được gọi và hành động cần gặp Liz."
          }
        ]
        """,
        [{"index": 7, "text": "Ted, I need to speak to Liz."}],
        "vi",
    )

    assert parsed[0]["translation"] == "Ted, cho tôi gặp Liz."
    assert parsed[0]["full_vi"] == "Ted, cho tôi gặp Liz."
    assert parsed[0]["anchors_preserved"] == ["Ted", "gặp Liz"]
    assert parsed[0]["needs_review"] is False


def test_compact_parser_accepts_translation_editor_json_array():
    parsed = _parse_compact_transcript_response(
        """
        [
          {
            "id": "1",
            "full_vi": "Không, giữ poodle tao.",
            "anchors_preserved": ["giữ poodle"],
            "dropped": ["yo"],
            "needs_review": false,
            "reason": "Bỏ filler, giữ lệnh và object."
          }
        ]
        """,
        [{"index": 1, "text": "Nah, yo, hold my poodle."}],
        "vi",
    )

    assert parsed[0]["translation"] == "Không, giữ poodle tao."
    assert parsed[0]["full_vi"] == "Không, giữ poodle tao."
    assert parsed[0]["dropped"] == ["yo"]


def test_base_json_parser_accepts_full_vi_contract():
    parsed = parse_json_segments_response(
        """
        [
          {
            "id": "2",
            "full_vi": "Sáng mai Noel tới.",
            "anchors_preserved": ["sáng mai", "Noel tới"],
            "dropped": [],
            "needs_review": false,
            "reason": "Giữ thời gian và hành động Santa tới."
          }
        ]
        """,
        [{"index": 2, "text": "Tomorrow morning, Santa's coming."}],
    )

    assert parsed[0]["translation"] == "Sáng mai Noel tới."
    assert parsed[0]["full_vi"] == "Sáng mai Noel tới."
    assert parsed[0]["anchors_preserved"] == ["sáng mai", "Noel tới"]
