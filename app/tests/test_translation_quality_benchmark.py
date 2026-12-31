from __future__ import annotations

from app.core.translation_quality_benchmark import (
    TRANSLATION_QUALITY_CASES,
    evaluate_translation_outputs,
)


def test_quality_benchmark_contains_chinese_and_english_cases():
    languages = {case.source_language for case in TRANSLATION_QUALITY_CASES}

    assert "zh-CN" in languages
    assert "en" in languages
    assert len(TRANSLATION_QUALITY_CASES) >= 6


def test_quality_benchmark_accepts_meaning_preserving_outputs():
    outputs = {
        "zh_return_call": "Ro rang anh ay da hua voi toi se quay lai, vay ma gio den dien thoai cung khong nghe.",
        "zh_help_denial": "Chang phai anh noi se giup toi sao? Sao gio lai choi roi?",
        "en_had_my_back": "Anh noi se dung ve phia toi, nhung khi moi chuyen te di thi anh bien mat.",
        "en_covering_brother": "Co ay khong trom tien, co ay dang bao che cho anh trai minh.",
        "zh_game_lu_gambling": "Tat nhien la nhu cu roi, ban sach dan cua minh ra chu sao. Toi biet ngay ten nghien co bac nha cau thich choi anh Lu den the ma.",
        "zh_game_glasses_beard": "Co phai la xong roi khong? Khong, cau nhin Uluulu kia. Deo kinh nho voi bo rau quai non a? Khong dung. Phien qua! Rot cuoc cau ban loai dan gi?",
    }

    report = evaluate_translation_outputs(outputs)

    assert report.passed
    assert report.score == report.total
    assert not report.failed_cases


def test_quality_benchmark_accepts_alternate_meaning_preserving_outputs():
    outputs = {
        "zh_return_call": "Ro rang anh ay da hua voi toi se tro lai, vay ma gio den cuoc goi cung khong bat may.",
        "zh_help_denial": "Chang phai anh da noi se giup toi sao? Sao gio lai khong nhan roi?",
        "en_had_my_back": "Anh noi se ho tro toi, nhung khi moi chuyen xau di thi anh bo di.",
        "en_covering_brother": "Co ay chang an cap tien, co ay chi che giau cho em trai minh.",
        "zh_game_lu_gambling": "Van nhu cu, xa het toan bo dan ra. Toi biet ngay cau ham do den va cu thich dung Lu Ge ma.",
        "zh_game_glasses_beard": "Xong roi dung khong? Dau co, nhin Uluulu di. Cap kinh nho cong them rau quai ham? Khong phai. Roi rac qua! Cau vua dung loai dan nao?",
    }

    report = evaluate_translation_outputs(outputs)

    assert report.passed


def test_quality_benchmark_rejects_known_bad_local_outputs():
    outputs = {
        "zh_return_call": "\u4ed6\u660e\u660e\u7b54\u5e94\u6211\u4f1a\u56de\u6765\uff0c"
        "\u53ef\u73b0\u5728\u8fde\u7535\u8bdd\u90fd\u4e0d\u63a5\u3002",
        "zh_help_denial": "Toi tuong anh noi la anh se giup toi.",
        "en_had_my_back": "Anh noi la anh da quay lai, nhung khi moi thu xay ra, anh da bien mat.",
        "en_covering_brother": "Co ay khong an cap tien, co ay tim kiem cho anh trai minh.",
        "zh_game_lu_gambling": "Tat nhien nhu cu, toi dung het dan. Toi biet ban la nguoi hay danh cuoc, thich choi voi Lu Ge.",
        "zh_game_glasses_beard": "Khong, ban nhin mat Uluulu nay. Co le la Small Glasses va Lese Tiger. Khong dung. Toi qua met moi! Ban da dung loai dan gi?",
    }

    report = evaluate_translation_outputs(outputs)

    assert not report.passed
    assert report.score < report.total
    assert {case.case_id for case in report.failed_cases} == {
        "zh_return_call",
        "zh_help_denial",
        "en_had_my_back",
        "en_covering_brother",
        "zh_game_lu_gambling",
        "zh_game_glasses_beard",
    }


def test_quality_benchmark_rejects_wrong_return_subject():
    outputs = {
        "zh_return_call": "Ong ay da hua voi toi rang toi se quay lai, nhung bay gio toi cung khong tra loi dien thoai.",
        "zh_help_denial": "Chang phai anh noi se giup toi sao? Sao gio lai choi roi?",
        "en_had_my_back": "Anh noi se dung ve phia toi, nhung khi moi chuyen te di thi anh bien mat.",
        "en_covering_brother": "Co ay khong trom tien, co ay dang bao che cho anh trai minh.",
        "zh_game_lu_gambling": "Tat nhien la nhu cu roi, ban sach dan ra. Toi biet ngay cau thich do den va thich choi Lu Ge.",
        "zh_game_glasses_beard": "Co phai la xong roi khong? Nhin Uluulu di. Kinh nho voi rau quai non. Khong dung. Cau ban loai dan gi?",
    }

    report = evaluate_translation_outputs(outputs)

    assert not report.passed
    assert {case.case_id for case in report.failed_cases} == {"zh_return_call"}
