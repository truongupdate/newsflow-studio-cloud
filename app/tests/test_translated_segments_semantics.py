from __future__ import annotations

from app.core.translated_segments import (
    SourceTranscriptSegment,
    TranslationTimingConfig,
    _ascii_fold,
    build_translated_segment,
    shorten_translation,
)


def test_build_translated_segment_keeps_action_and_object_when_shortening():
    segment = SourceTranscriptSegment(
        id="seg_0003",
        start_time=6.18,
        end_time=8.0,
        original_text="Nah, yo, hold my poodle. Hold my poodle.",
        duration=1.82,
    )

    item = build_translated_segment(
        segment,
        "Không, ê, giữ chó poodle của tao. Giữ chó poodle đi.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=28,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert "poodle" in lowered
    assert "giu" in lowered
    assert lowered != "khong e"


def test_build_translated_segment_keeps_santa_arrival_anchor_when_shortening():
    segment = SourceTranscriptSegment(
        id="seg_0002",
        start_time=3.105,
        end_time=6.16,
        original_text="people tomorrow morning 10 a.m. Santa's coming",
        duration=3.055,
    )

    item = build_translated_segment(
        segment,
        "Mọi người ơi, sáng mai 10 giờ, ông già Noel sẽ đến.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert "noel" in lowered
    assert "den" in lowered


def test_build_translated_segment_does_not_reduce_speak_to_liz_into_name_only():
    segment = SourceTranscriptSegment(
        id="seg_0006",
        start_time=8.66,
        end_time=9.74,
        original_text="Ted, I need to speak to Liz.",
        duration=1.08,
    )

    item = build_translated_segment(
        segment,
        "Ted, tôi cần nói chuyện với Liz.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert ("liz" in lowered) or ("vo toi" in lowered)
    assert ("noi chuyen" in lowered) or ("gap" in lowered)
    assert lowered != "ted"


def test_build_translated_segment_does_not_reduce_explanation_to_name_only():
    segment = SourceTranscriptSegment(
        id="seg_0004",
        start_time=11.39,
        end_time=12.57,
        original_text="Rose, listen to me. I can explain.",
        duration=1.18,
    )

    item = build_translated_segment(
        segment,
        "Rose, nghe anh noi. Anh co the giai thich.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=32,
            chars_per_second=18.9,
            words_per_second=3.645,
            max_speech_duration_ratio=1.5,
            manual_review_ratio=1.8,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert item.status == "ok"
    assert "rose" in lowered
    assert any(token in lowered for token in ("nghe", "noi"))
    assert "giai thich" in lowered
    assert lowered != "rose"


def test_build_translated_segment_does_not_reduce_thats_what_he_said_to_pronoun_only():
    segment = SourceTranscriptSegment(
        id="seg_0005",
        start_time=10.42,
        end_time=11.14,
        original_text="That's what he said.",
        duration=0.72,
    )

    item = build_translated_segment(
        segment,
        "Anh ấy đã nói vậy.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert item.status == "ok"
    assert "anh ay" in lowered
    assert "noi" in lowered
    assert any(token in lowered for token in ("vay", "the"))
    assert lowered != "anh ay"


def test_build_translated_segment_relaxed_timing_keeps_fuller_dialogue_for_natural_tts():
    segment = SourceTranscriptSegment(
        id="seg_school_0005",
        start_time=11.59,
        end_time=12.67,
        original_text="That one might be mine.",
        duration=1.08,
    )

    item = build_translated_segment(
        segment,
        "Cái đó có thể là của tôi.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=2,
            max_chars_per_line=32,
            chars_per_second=20.0,
            words_per_second=3.8,
            max_speech_duration_ratio=1.9,
            manual_review_ratio=2.5,
        ),
    )

    lowered = _ascii_fold(item.spoken_vi)
    assert "cua toi" in lowered
    assert lowered != "cai do co the"


def test_build_translated_segment_does_not_leave_dangling_im_here_phrase():
    segment = SourceTranscriptSegment(
        id="seg_0021",
        start_time=40.82,
        end_time=41.36,
        original_text="I'm here.",
        duration=0.54,
    )

    item = build_translated_segment(
        segment,
        "Tôi đang ở đây mà.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = " ".join(_ascii_fold(item.translated_text).split())
    assert "toi" in lowered
    assert "day" in lowered
    assert lowered != "toi dang o"


def test_build_translated_segment_does_not_keep_only_dangling_temporal_clause():
    segment = SourceTranscriptSegment(
        id="seg_0018",
        start_time=34.8,
        end_time=36.86,
        original_text="On your way out, just tell her it would",
        duration=2.06,
    )

    item = build_translated_segment(
        segment,
        "Lúc ra ngoài, anh cứ nói với cô ấy là tôi sẽ",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert "co ay" in lowered
    assert any(token in lowered for token in ("bao", "nhan", "noi", "gium"))
    assert lowered != "luc"


def test_build_translated_segment_repairs_rush_hour_cop_question_in_tight_slot():
    segment = SourceTranscriptSegment(
        id="rush_seg_0004",
        start_time=5.39,
        end_time=5.93,
        original_text="Your daddy was a cop?",
        duration=0.54,
    )

    item = build_translated_segment(
        segment,
        "Bố cậu từng là cảnh sát à?",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=16,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "cau" in lowered
    assert any(token in lowered for token in ("com", "canh sat", "si quan"))
    assert lowered != "bo cau tung"


def test_build_translated_segment_repairs_rush_hour_officer_fragment():
    segment = SourceTranscriptSegment(
        id="rush_seg_0005",
        start_time=6.23,
        end_time=9.59,
        original_text="Not a cop. An officer. A legend. All over Hong Kong.",
        duration=3.36,
    )

    item = build_translated_segment(
        segment,
        "Không phải cảnh sát thường. Là sĩ",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "si quan" in lowered
    assert lowered != "khong phai canh sat thuong la si"


def test_build_translated_segment_compacts_subtitle_before_formatter_cuts_location_phrase():
    segment = SourceTranscriptSegment(
        id="rush_seg_0005",
        start_time=6.23,
        end_time=9.59,
        original_text="Not a cop. An officer. A legend. All over Hong Kong.",
        duration=3.36,
    )

    item = build_translated_segment(
        segment,
        "Khong phai canh sat thuong. La si quan. Mot huyen thoai khap Hong Kong.",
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
    assert "si quan" in lowered
    assert not lowered.endswith("khap")
    assert "huyen thoai khap" not in lowered


def test_build_translated_segment_repairs_rush_hour_not_a_cop_without_stub():
    segment = SourceTranscriptSegment(
        id="rush_seg_0005",
        start_time=6.33,
        end_time=6.75,
        original_text="Not a cop.",
        duration=0.42,
    )

    item = build_translated_segment(
        segment,
        "Không phải cảnh sát.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "khong" in lowered
    assert any(token in lowered for token in ("com", "canh sat", "si quan"))
    assert lowered != "khong phai canh"


def test_build_translated_segment_repairs_youre_not_a_loser_fragment():
    segment = SourceTranscriptSegment(
        id="loser_seg_0002",
        start_time=2.28,
        end_time=3.04,
        original_text="You're not a loser.",
        duration=0.76,
    )

    item = build_translated_segment(
        segment,
        "Con không phải kẻ thất bại.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "khong phai ke that bai" in lowered
    assert lowered != "con khong phai"


def test_build_translated_segment_repairs_youre_a_loser_fragment():
    segment = SourceTranscriptSegment(
        id="loser_seg_0004",
        start_time=4.14,
        end_time=4.66,
        original_text="You're a loser.",
        duration=0.52,
    )

    item = build_translated_segment(
        segment,
        "Con là kẻ thất bại.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "that bai" in lowered
    assert lowered != "con la ke"


def test_build_translated_segment_repairs_trying_right_question_fragment():
    segment = SourceTranscriptSegment(
        id="loser_seg_0011",
        start_time=20.33,
        end_time=21.39,
        original_text="Now, you're trying, rightừ",
        duration=1.06,
    )

    item = build_translated_segment(
        segment,
        "Còn con đang cố gắng, đúng không?",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=32,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "dung khong" in lowered
    assert any(token in lowered for token in ("co gang", "dang co"))
    assert lowered != "dung khong"


def test_build_translated_segment_repairs_rush_hour_bare_hands_bullet_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0011",
        start_time=20.73,
        end_time=23.07,
        original_text="My daddy caught a bullet with his bare hands.",
        duration=2.34,
    )

    item = build_translated_segment(
        segment,
        "Bố tôi đã từng đỡ được một viên đạn bằng súng của mình tay trần.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=26,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "dan" in lowered
    assert any(token in lowered for token in ("tay khong", "tay tran", "bat"))
    assert "bang sung" not in lowered


def test_build_translated_segment_repairs_rush_hour_misheard_cut_bullet_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0011",
        start_time=20.73,
        end_time=23.07,
        original_text="My daddy wants to cut a bullet with his bare hands.",
        duration=2.34,
    )

    item = build_translated_segment(
        segment,
        "Bo toi con muon tay khong che doi vien dan.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=26,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "dan" in lowered
    assert any(token in lowered for token in ("tay khong", "tay tran", "bat"))
    assert "che doi" not in lowered


def test_build_translated_segment_repairs_rush_hour_great_wall_punchline():
    segment = SourceTranscriptSegment(
        id="rush_seg_0013",
        start_time=27.47,
        end_time=29.41,
        original_text="Wherever they hear you from and all up that great wall too.",
        duration=1.94,
    )

    item = build_translated_segment(
        segment,
        "Bất cứ nơi nào họ nghe thấy bạn từ và tất cả bức tường vĩ đại đó nữa.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert lowered != "bat cu noi nao ho nghe thay ban tu va"
    assert not lowered.endswith(" va")
    assert any(token in lowered for token in ("truong thanh", "van ly", "toi do"))


def test_build_translated_segment_keeps_china_and_japan_in_rush_hour_boast_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0012",
        start_time=23.33,
        end_time=27.31,
        original_text="My daddy would kick your daddy's ass all the way from here to China or Japan,",
        duration=3.98,
    )

    item = build_translated_segment(
        segment,
        "Bo tao se dap bo may mot tran tu day sang tan Trung Quoc hay Nhat Ban luon,",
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
    assert "dap" in lowered
    assert "trung quoc" in lowered
    assert "nhat ban" in lowered
    assert not lowered.endswith(" tu")


def test_build_translated_segment_keeps_hear_anchor_in_rush_hour_great_wall_line():
    segment = SourceTranscriptSegment(
        id="rush_seg_0013",
        start_time=27.41,
        end_time=29.37,
        original_text="wherever they hear you from, and all up that Great Wall too.",
        duration=1.96,
    )

    item = build_translated_segment(
        segment,
        "Noi nao nguoi ta nghe ra giong cau, roi doc het ca Van Ly Truong Thanh nua.",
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
    assert any(token in lowered for token in ("nghe", "giong"))
    assert any(token in lowered for token in ("truong thanh", "van ly"))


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


def test_orchestrator_gate_repairs_known_bad_name_only_translation():
    segment = SourceTranscriptSegment(
        id="seg_0015",
        start_time=28.36,
        end_time=29.84,
        original_text="I think she's in the shower, Howard.",
        duration=1.48,
    )

    item = build_translated_segment(
        segment,
        "Howard",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "tam" in lowered
    assert lowered != "howard"
    assert any("semantic gate" in warning.lower() for warning in item.warnings)


def test_orchestrator_gate_repairs_dangling_action_phrase():
    segment = SourceTranscriptSegment(
        id="seg_0024",
        start_time=45.0,
        end_time=46.08,
        original_text="I gotta get the recipe from Les.",
        duration=1.08,
    )

    item = build_translated_segment(
        segment,
        "Tôi phải xin",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=24,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "cong thuc" in lowered
    assert "les" in lowered
    assert lowered != "toi phai xin"


def test_orchestrator_gate_fails_closed_when_bad_translation_has_no_safe_repair():
    segment = SourceTranscriptSegment(
        id="seg_x",
        start_time=0.0,
        end_time=0.8,
        original_text="Howard, buddy.",
        duration=0.8,
    )

    item = build_translated_segment(
        segment,
        "Howard",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=24),
    )

    assert item.status == "failed"
    assert item.translated_text == ""
    assert "semantic gate" in item.error.lower()


def test_semantic_gate_allows_filler_when_source_is_filler_only():
    segment = SourceTranscriptSegment(
        id="seg_0001",
        start_time=0.79,
        end_time=1.63,
        original_text="Oh",
        duration=0.84,
    )

    item = build_translated_segment(
        segment,
        "Oi",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=16),
    )

    assert item.status == "ok"
    assert item.translated_text
    assert item.reason != "failed_segment"


def test_orchestrator_gate_restores_dropped_greeting_anchor():
    segment = SourceTranscriptSegment(
        id="seg_0001",
        start_time=0.02,
        end_time=1.30,
        original_text="Merry Christmas, Langston residents.",
        duration=1.28,
    )

    item = build_translated_segment(
        segment,
        "cư dân Langston",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=28,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "langston" in lowered
    assert "giang sinh" in lowered
    assert "vui ve" in lowered


def test_duration_rewrite_keeps_full_line_when_actual_tts_fits():
    segment = SourceTranscriptSegment(
        id="seg_fit",
        start_time=8.66,
        end_time=9.74,
        original_text="Ted, I need to speak to Liz.",
        duration=1.08,
    )

    item = build_translated_segment(
        segment,
        "Ted, tôi cần nói chuyện với Liz.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=40,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
        actual_tts_duration=1.20,
    )

    lowered = _ascii_fold(item.spoken_vi)
    assert item.status == "ok"
    assert "ted" in lowered
    assert "toi can noi chuyen voi liz" in lowered
    assert item.needs_review is False
    assert "actual_tts_duration" in item.reason


def test_duration_rewrite_expands_too_short_line_to_semantic_minimal():
    segment = SourceTranscriptSegment(
        id="seg_short",
        start_time=8.66,
        end_time=11.66,
        original_text="Ted, I need to speak to Liz.",
        duration=3.0,
    )

    item = build_translated_segment(
        segment,
        "Gặp Liz.",
        config=TranslationTimingConfig(
            target_language="vi",
            max_lines=1,
            max_chars_per_line=40,
            chars_per_second=14.0,
            words_per_second=2.7,
        ),
        actual_tts_duration=0.8,
    )

    lowered = _ascii_fold(item.spoken_vi)
    assert "cho toi gap liz" in lowered
    assert item.spoken_vi != "Gặp Liz."
    assert item.needs_review is False
    assert any("mở rộng" in warning.lower() for warning in item.warnings)


def test_duration_rewrite_metadata_is_written_to_json():
    segment = SourceTranscriptSegment(
        id="seg_meta",
        start_time=0.0,
        end_time=1.82,
        original_text="Nah, yo, hold my poodle.",
        duration=1.82,
    )

    item = build_translated_segment(
        segment,
        "Không, ê, giữ chó poodle của tao.",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=40),
    )
    data = item.to_dict()

    assert data["spoken_vi"] == item.spoken_vi
    assert data["subtitle_vi"] == item.subtitle_vi
    assert data["full_vi"] == item.full_vi
    assert "anchors_preserved" in data
    assert "dropped" in data
    assert data["needs_review"] is False


def test_eat_pray_love_allows_short_love_line_without_semantic_failure():
    segment = SourceTranscriptSegment(
        id="seg_0001",
        start_time=0.02,
        end_time=0.64,
        original_text="I'm in love.",
        duration=0.62,
    )

    item = build_translated_segment(
        segment,
        "Tôi đang yêu.",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=24),
    )

    assert item.status == "ok"
    assert "yeu" in _ascii_fold(item.translated_text)


def test_eat_pray_love_repairs_pizza_relationship_fragment():
    segment = SourceTranscriptSegment(
        id="seg_0002",
        start_time=1.72,
        end_time=3.54,
        original_text="I'm having a relationship with my pizza.",
        duration=1.82,
    )

    item = build_translated_segment(
        segment,
        "Tôi đang có mối quan hệ",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=28),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "pizza" in lowered
    assert lowered != "toi dang co moi quan he"


def test_eat_pray_love_repairs_broken_up_with_pizza_fragment():
    segment = SourceTranscriptSegment(
        id="seg_0003",
        start_time=4.16,
        end_time=5.88,
        original_text="You look like you're breaking up with pizza. What's the matter?",
        duration=1.72,
    )

    item = build_translated_segment(
        segment,
        "Có vẻ như bạn đang chia tay",
        config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=30),
    )

    lowered = _ascii_fold(item.translated_text)
    assert item.status == "ok"
    assert "pizza" in lowered
    assert "chia tay" in lowered


def test_eat_pray_love_repairs_question_and_possession_fragments():
    cases = [
        (
            "seg_word",
            "You know, this is what you call, what's a word for itừ",
            "cái gì là từ cho nó",
            ("goi",),
        ),
        (
            "seg_one_too",
            "I have one, too.",
            "Tôi cũng có",
            ("cung",),
        ),
        (
            "seg_question",
            "Let me ask you a question.",
            "Hãy để tôi",
            ("hoi",),
        ),
        (
            "seg_care",
            "Because he doesn't care.",
            "Bởi vì cô",
            ("khong quan tam",),
        ),
    ]
    for seg_id, source, bad_translation, required_tokens in cases:
        segment = SourceTranscriptSegment(
            id=seg_id,
            start_time=0.0,
            end_time=1.0,
            original_text=source,
            duration=1.0,
        )

        item = build_translated_segment(
            segment,
            bad_translation,
            config=TranslationTimingConfig(target_language="vi", max_lines=1, max_chars_per_line=30),
        )

        lowered = _ascii_fold(item.translated_text)
        assert item.status == "ok"
        assert all(token in lowered for token in required_tokens)
        assert lowered != _ascii_fold(bad_translation)


def test_eat_pray_love_repairs_nearby_mistranslated_scene_anchors():
    cases = [
        (
            "seg_pizza_enjoy",
            "It is immoral imperative to eat and enjoy that pizza.",
            "Ăn và hưởng thụ là vô đạo đức chiếc bánh pizza đó.",
            ("pizza",),
        ),
        (
            "seg_gained_weight",
            "I want to, but I've gained, like, 10 pounds.",
            "Tôi muốn, nhưng tôi đã đạt được khoảng 10 cân.",
            ("tang", "10"),
        ),
        (
            "seg_gentleman",
            "front of a gentleman, hasn't been that many.",
            "Trước mặt một quý cô bé, chưa từng như vậy nhiều.",
            ("dan ong",),
        ),
    ]
    for seg_id, source, bad_translation, required_tokens in cases:
        segment = SourceTranscriptSegment(
            id=seg_id,
            start_time=0.0,
            end_time=2.4,
            original_text=source,
            duration=2.4,
        )

        item = build_translated_segment(
            segment,
            bad_translation,
            config=TranslationTimingConfig(target_language="vi", max_lines=2, max_chars_per_line=32),
        )

        lowered = _ascii_fold(item.translated_text)
        assert item.status == "ok"
        assert all(token in lowered for token in required_tokens)


def test_shorten_translation_keeps_full_sentence_instead_of_truncating_tail():
    # The duration budget is tight, but truncating mid-sentence destroys
    # meaning. shorten_translation must keep the complete sentence and let TTS
    # speed-up / needs_review absorb the slight overflow rather than emitting a
    # fragment like "Co le la bon" or "Toi muon xuat ban".
    cfg = TranslationTimingConfig()
    cases = [
        "Co le la bon muoi hoac nam muoi tuoi",
        "Toi muon xuat ban mot cuon tieu thuyet bang cach",
        "Ban co biet anh ay song o dau khong",
    ]
    for sentence in cases:
        result = shorten_translation(sentence, 1.2, cfg)
        result_words = result.split()
        source_words = sentence.split()
        # No mid-sentence word-truncation: keep at least 75% of the words.
        assert len(result_words) >= int(len(source_words) * 0.75), (sentence, result)


def test_shorten_translation_still_compacts_filler_heavy_lines():
    # Semantic compaction for known filler-heavy lines must still apply; we only
    # stopped the meaning-destroying word-by-word tail truncation.
    cfg = TranslationTimingConfig(max_lines=1, max_chars_per_line=28)
    result = shorten_translation(
        "Không, ê, giữ chó poodle của tao. Giữ chó poodle đi.",
        1.82,
        cfg,
        source_text="Nah, yo, hold my poodle. Hold my poodle.",
    )
    lowered = _ascii_fold(result)
    assert "poodle" in lowered
    assert "giu" in lowered
