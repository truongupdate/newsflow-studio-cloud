from __future__ import annotations

from app_newsflow_legacy.services.render_backend import (
    ClipBuildSpec,
    _caption_intro_hold_for_subtitles,
)
from app_newsflow_legacy.services.render_service import SubtitleCue


def test_headline_card_hides_regular_captions_even_when_cues_start_at_zero():
    spec = ClipBuildSpec(
        width=720,
        height=1280,
        duration=45.0,
        background=None,
        ken_burns=False,
        subtitle_count=1,
        watermark=False,
        lower_third="",
        headline="Tiêu đề mở đầu",
        headline_card=True,
        opening_overlay_end=5.0,
    )
    cues = [SubtitleCue(index=1, start=0.0, end=2.0, text="Phụ đề không được đè title")]

    assert _caption_intro_hold_for_subtitles(spec, cues) == 5.0
