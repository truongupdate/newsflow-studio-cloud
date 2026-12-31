import json

from app.core.video_evaluator import _auto_translate_report_problems, _blocking_problem, _old_text_blur_score


def test_auto_translate_original_text_issue_blocks_pass(tmp_path):
    report = tmp_path / "evaluation_round_1.json"
    report.write_text(
        json.dumps(
            {
                "detected_issues": ["original_text_not_clean"],
                "old_text_blurred": False,
                "original_text_removed_score": 0.65,
                "points_no_original_text": 0,
            }
        ),
        encoding="utf-8",
    )

    score = _old_text_blur_score({"auto_translate_report_json": str(report)})

    assert score < 70
    assert _blocking_problem([f"original_text_not_clean: score={score}"]) is True

def test_auto_translate_localization_reject_blocks_batch_quality_retry(tmp_path):
    report = tmp_path / "evaluation_round_1.json"
    report.write_text(
        json.dumps(
            {
                "detected_issues": ["localization_reject"],
                "localization_decision": {
                    "final_decision": "reject",
                    "reasons": ["translation: Segments failed translation: seg_0003."],
                },
            }
        ),
        encoding="utf-8",
    )

    problems = _auto_translate_report_problems({"auto_translate_report_json": str(report)})

    assert any("localization_reject" in problem for problem in problems)
    assert any("translation" in problem for problem in problems)
    assert _blocking_problem(problems) is True
