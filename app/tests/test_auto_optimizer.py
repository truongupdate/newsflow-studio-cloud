from __future__ import annotations

from types import SimpleNamespace

from app.core.auto_optimizer import optimize_quality_for_this_video


def test_quality_optimizer_changes_translation_retry_after_localization_reject():
    config = {
        "translation_engine": "groq",
        "translation_reuse_cache": True,
        "translation_max_speech_duration_ratio": 1.05,
        "subtitle_max_chars_per_line": 32,
    }
    evaluation = SimpleNamespace(
        problems=[
            "localization_reject: translation: Segments failed translation: seg_0003.",
        ]
    )

    new_config, result = optimize_quality_for_this_video(config, evaluation, attempt=1)

    assert new_config["translation_reuse_cache"] is False
    assert new_config["translation_engine"] != "groq"
    assert new_config["translation_max_speech_duration_ratio"] > 1.05
    assert any("translation" in item.lower() or "ban dich" in item.lower() for item in result.fixes)
