from __future__ import annotations

from app_newsflow_legacy.services.voice_emotion import (
    VoiceEmotionInput,
    VoiceEmotionPlanner,
)


class _NoisyEmotionAI:
    async def complete_json(self, system, user, schema):
        del system, user
        return schema(
            profile="dramatic",
            voice_id="deepman3909",
            speech_text="Aaa... tin nay that bat ngo! Noi them mot cau khong co trong bai.",
            segments=[
                {"index": 0, "profile": "serious", "rationale": "Policy update"},
                {"index": 1, "profile": "warm", "rationale": "Public benefit"},
            ],
            rationale="High tension",
        )


def _inputs(**overrides):
    values = {
        "title": "Ha Noi khoi cong tuyen metro moi",
        "category": "Thoi su",
        "narration": "Ha Noi khoi cong tuyen metro moi.\n\nDu an duoc ky vong giam un tac.",
        "tts_text": "Ha Noi khoi cong tuyen metro moi.\n\nDu an duoc ky vong giam un tac.",
        "requested_voice_id": "omnivoice:clone:the-anh-28-nu",
        "profile": "auto",
        "enabled": True,
    }
    values.update(overrides)
    return VoiceEmotionInput(**values)


def test_voice_emotion_ai_cannot_rewrite_tts_text() -> None:
    import asyncio

    plan = asyncio.run(VoiceEmotionPlanner(_NoisyEmotionAI()).plan(_inputs()))

    assert plan.profile == "dramatic"
    assert plan.tts_text == "Ha Noi khoi cong tuyen metro moi.\n\nDu an duoc ky vong giam un tac."
    assert "Aaa" not in plan.tts_text
    assert "khong co trong bai" not in plan.tts_text
    assert [(segment.text, segment.profile) for segment in plan.segments] == [
        ("Ha Noi khoi cong tuyen metro moi.", "serious"),
        ("Du an duoc ky vong giam un tac.", "warm"),
    ]


def test_voice_emotion_fallback_keeps_tts_text_clean() -> None:
    import asyncio

    plan = asyncio.run(VoiceEmotionPlanner(None).plan(_inputs(profile="urgent")))

    assert plan.profile == "urgent"
    assert plan.tts_text == "Ha Noi khoi cong tuyen metro moi.\n\nDu an duoc ky vong giam un tac."
    assert all(segment.profile == "urgent" for segment in plan.segments)
    assert "..." not in plan.tts_text
