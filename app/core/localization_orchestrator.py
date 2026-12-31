from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.core.final_sync_renderer import load_subtitle_events, load_text_regions
from app.core.translated_segments import (
    _ascii_fold,
    _clean_text,
    _semantic_gate_issue,
    _target_language_leak_issue,
)

StageName = str


def build_localization_decision(
    *,
    transcript_segments_json: str | Path | None = None,
    translated_segments_json: str | Path | None = None,
    voice_timeline_json: str | Path | None = None,
    subtitle_ass: str | Path | None = None,
    subtitle_srt: str | Path | None = None,
    text_region_timeline_json: str | Path | None = None,
    text_removal_report_json: str | Path | None = None,
    render_report: Mapping[str, Any] | str | Path | None = None,
    require_tts: bool = True,
) -> dict[str, Any]:
    transcript_segments = _load_json_segments(transcript_segments_json)
    translated_segments = _load_json_segments(translated_segments_json)
    voice_segments = _load_json_segments(voice_timeline_json)
    subtitle_events = load_subtitle_events(subtitle_srt or subtitle_ass)
    text_regions = load_text_regions(text_region_timeline_json)
    removal_report = _load_json_object(text_removal_report_json)
    render_payload = _load_report(render_report)

    transcript_by_id = {_segment_id(item): item for item in transcript_segments if _segment_id(item)}
    voice_by_id = {_segment_id(item): item for item in voice_segments if _segment_id(item)}

    segment_rows: list[dict[str, Any]] = []
    segment_source = translated_segments if translated_segments else transcript_segments
    for item in segment_source:
        fallback = transcript_by_id.get(_segment_id(item), {})
        segment_rows.append(_build_segment_row(item, fallback=fallback, voice=voice_by_id.get(_segment_id(item), {})))

    stage_results = {
        "asr_repair": _stage("ok"),
        "translation_routing": _stage("ok"),
        "translation": _stage("ok"),
        "rewrite": _stage("ok"),
        "tts_alignment": _stage("ok"),
        "text_removal": _stage("ok", residual_text_detected=False),
        "final_qa": _stage("ok"),
    }

    if not transcript_segments:
        if any(row["source_text"] for row in segment_rows):
            _mark_stage(
                stage_results,
                "asr_repair",
                "needs_review",
                issue="missing_transcript_segments_json",
                decision="Use source_text embedded in translated segments only.",
                reason="Raw ASR/word timestamp artifact is missing, so ASR repair cannot be fully audited.",
            )
        else:
            _mark_stage(
                stage_results,
                "asr_repair",
                "failed",
                issue="missing_source_dialogue",
                decision="Reject semantic pass.",
                reason="No raw ASR/source text is available.",
            )

    if not translated_segments:
        _mark_stage(
            stage_results,
            "translation_routing",
            "failed",
            issue="missing_translated_segments_json",
            decision="Do not pass translation routing.",
            reason="No translated segment artifact is available.",
        )
        _mark_stage(
            stage_results,
            "translation",
            "failed",
            issue="missing_translation",
            decision="Reject semantic pass.",
            reason="No translated segment artifact is available.",
        )

    failed_translation_ids = [_segment_id(item) for item in translated_segments if _segment_status(item) != "ok"]
    if failed_translation_ids:
        _mark_stage(
            stage_results,
            "translation_routing",
            "failed",
            issue="unusable_translated_segment",
            decision="Treat translator output as failed.",
            reason=f"Segments failed schema/status validation: {', '.join(failed_translation_ids)}.",
        )
        _mark_stage(
            stage_results,
            "translation",
            "failed",
            issue="failed_translated_segment",
            decision="Reject output.",
            reason=f"Segments failed translation: {', '.join(failed_translation_ids)}.",
        )

    any_segment_review = False
    any_semantic_failure = False
    any_rewrite_failure = False
    any_tts_review = False
    review_count = 0
    tts_only_review_count = 0
    duration_only_review_count = 0
    total_segments = len(segment_rows)
    for row in segment_rows:
        row_issues = set(row["issues"])
        if row["needs_review"]:
            any_segment_review = True
            review_count += 1
            # Classify the type of review needed
            is_tts_only = bool(row_issues) and all(_is_tts_timing_issue(issue) for issue in row_issues)
            is_duration_only = bool(row_issues) and all(
                _is_duration_or_tts_timing_issue(issue)
                for issue in row_issues
                if issue
            ) and not any(
                issue in {
                    "fragment_or_semantic_loss",
                    "empty_translation",
                    "dangling_or_fragment_rewrite",
                }
                for issue in row_issues
            )
            if is_tts_only:
                tts_only_review_count += 1
            if is_duration_only or is_tts_only:
                duration_only_review_count += 1
        if "fragment_or_semantic_loss" in row_issues or "empty_translation" in row_issues:
            any_semantic_failure = True
        if "dangling_or_fragment_rewrite" in row_issues:
            any_rewrite_failure = True
        if "tts_too_long" in row_issues:
            any_tts_review = True

    # Improvement D: relax gate for near-final cases.
    # If review issues are minor (only TTS/duration) and affect ≤10% of
    # segments (max 3), treat as soft-pass instead of blocking as DRAFT.
    near_final_threshold = max(3, int(total_segments * 0.10))
    is_near_final = (
        not any_semantic_failure
        and not any_rewrite_failure
        and review_count <= near_final_threshold
        and duration_only_review_count == review_count
    )

    if any_semantic_failure:
        _mark_stage(
            stage_results,
            "translation",
            "failed",
            issue="semantic_anchor_loss",
            decision="Reject instead of draft/final.",
            reason="At least one translated segment is a fragment or loses required semantic anchors.",
        )
    elif any_segment_review and not is_near_final:
        _mark_stage(
            stage_results,
            "translation",
            "needs_review",
            issue="segment_needs_review",
            decision="Keep quality as draft.",
            reason="At least one segment is explicitly marked needs_review or lacks source certainty.",
        )
    elif any_segment_review and is_near_final:
        _mark_stage(
            stage_results,
            "translation",
            "ok",
            issue="near_final_soft_pass",
            decision="Allow final: minor duration issues in ≤10% segments.",
            reason=(
                f"Only {review_count}/{total_segments} segments have minor "
                "duration/TTS issues (soft-pass threshold)."
            ),
        )

    if any_rewrite_failure:
        _mark_stage(
            stage_results,
            "rewrite",
            "failed",
            issue="rewrite_created_fragment",
            decision="Reject instead of fitting duration by cutting meaning.",
            reason="Duration-aware text is dangling or fragmentary.",
        )
    elif any_segment_review and not is_near_final:
        _mark_stage(
            stage_results,
            "rewrite",
            "needs_review",
            issue="rewrite_uncertain",
            decision="Keep draft.",
            reason="Segment-level review is required before duration rewrite can be final.",
        )
    elif any_segment_review and is_near_final:
        _mark_stage(
            stage_results,
            "rewrite",
            "ok",
            issue="near_final_soft_pass",
            decision="Allow final: minor rewrite issues within tolerance.",
            reason=(
                f"Only {review_count}/{total_segments} segments need review "
                "(duration/TTS only, soft-pass)."
            ),
        )

    if require_tts:
        if not voice_segments:
            _mark_stage(
                stage_results,
                "tts_alignment",
                "needs_review",
                issue="missing_voice_timeline_json",
                decision="Do not pass final dubbing.",
                reason="No TTS timeline is available for alignment QA.",
            )
        elif any_tts_review and not is_near_final:
            _mark_stage(
                stage_results,
                "tts_alignment",
                "needs_review",
                issue="tts_duration_outside_policy",
                decision="Review timing or merge/rewrite.",
                reason="At least one raw TTS duration is longer than the slot policy.",
            )
        elif any_tts_review and is_near_final:
            _mark_stage(
                stage_results,
                "tts_alignment",
                "ok",
                issue="near_final_tts_soft_pass",
                decision="Allow final: TTS alignment issues within tolerance.",
                reason=(
                    f"Only {tts_only_review_count}/{total_segments} segments "
                    "have TTS timing issues (soft-pass)."
                ),
            )
    else:
        _mark_stage(
            stage_results,
            "tts_alignment",
            "ok",
            decision="Skip voice gate for subtitles-only mode.",
            reason="TTS is not required by the current pipeline mode.",
        )

    residual_text = _render_report_has_residual_text(render_payload)
    if residual_text:
        _mark_stage(
            stage_results,
            "text_removal",
            "failed",
            issue="residual_source_text",
            decision="Reject output.",
            reason="Render QA indicates readable original text remains in the subtitle/text lane.",
            residual_text_detected=True,
        )
    elif (
        text_regions
        and not _text_removal_has_evidence(removal_report)
        and not _render_report_passes_text_removal(render_payload)
    ):
        _mark_stage(
            stage_results,
            "text_removal",
            "needs_review",
            issue="text_regions_without_final_preview_pass",
            decision="Require preview/render QA before final.",
            reason="OCR/text regions exist, but no removal report or render pass proves they are clean.",
            residual_text_detected=False,
        )
    elif not render_payload:
        _mark_stage(
            stage_results,
            "text_removal",
            "needs_review",
            issue="missing_render_artifact",
            decision="Do not final-pass text removal.",
            reason="No render QA artifact is available for visual text removal verification.",
            residual_text_detected=False,
        )

    _apply_render_gate(stage_results, render_payload)
    if (subtitle_ass or subtitle_srt) and not subtitle_events and translated_segments:
        _mark_stage(
            stage_results,
            "final_qa",
            "failed",
            issue="missing_subtitle_events",
            decision="Reject output.",
            reason="Subtitle file exists but has no valid events.",
        )

    failed_stages = [
        name for name, stage in stage_results.items() if stage["status"] == "failed" and name != "final_qa"
    ]
    review_stages = [
        name for name, stage in stage_results.items() if stage["status"] == "needs_review" and name != "final_qa"
    ]
    if failed_stages:
        _mark_stage(
            stage_results,
            "final_qa",
            "failed",
            issue="blocking_stage_failed",
            decision="Reject final render.",
            reason=f"Blocking stages failed: {', '.join(failed_stages)}.",
        )
    elif review_stages or (any_segment_review and not is_near_final):
        _mark_stage(
            stage_results,
            "final_qa",
            "needs_review",
            issue="review_required",
            decision="Keep as draft.",
            reason="At least one stage or segment requires review.",
        )
    elif any_segment_review and is_near_final:
        # Improvement D: near-final soft-pass — minor issues don't block final.
        _mark_stage(
            stage_results,
            "final_qa",
            "ok",
            issue="near_final_soft_pass",
            decision="Allow final: all review issues are minor and within tolerance.",
            reason=(
                f"Near-final: {review_count}/{total_segments} segments have "
                f"minor issues (≤{near_final_threshold} threshold)."
            ),
        )

    final_decision = "final"
    if stage_results["final_qa"]["status"] == "failed":
        final_decision = "reject"
    elif stage_results["final_qa"]["status"] == "needs_review":
        final_decision = "draft"

    quality = "final" if final_decision == "final" else "draft"
    status = "ok" if final_decision == "final" else ("failed" if final_decision == "reject" else "needs_review")
    reasons = _top_reasons(stage_results)
    if not reasons and final_decision == "final":
        reasons = ["All localization gates passed."]

    return {
        "status": status,
        "quality": quality,
        "final_decision": final_decision,
        "reasons": reasons,
        "stage_results": stage_results,
        "segments": segment_rows,
    }


def _is_tts_timing_issue(issue: object) -> bool:
    text = str(issue or "").lower().replace("_", " ")
    return "tts" in text and ("too long" in text or "duration" in text or "timing" in text)

def _is_duration_or_tts_timing_issue(issue: object) -> bool:
    text = str(issue or "").lower().replace("_", " ")
    return (
        "duration" in text
        or "too long" in text
        or "timing" in text
        or _is_tts_timing_issue(issue)
    )

def _build_segment_row(item: dict[str, Any], *, fallback: dict[str, Any], voice: dict[str, Any]) -> dict[str, Any]:
    segment_id = _segment_id(item) or _segment_id(fallback)
    source_text = _clean_text(
        item.get("source_text")
        or item.get("original_text")
        or item.get("text_source")
        or fallback.get("source_text")
        or fallback.get("original_text")
        or fallback.get("text")
        or ""
    )
    repaired_text = _clean_text(item.get("repaired_text") or source_text)
    full_vi = _clean_text(item.get("full_vi") or item.get("translated_text") or "")
    spoken_vi = _clean_text(item.get("spoken_vi") or item.get("translated_text") or full_vi)
    subtitle_vi = _clean_text(item.get("subtitle_vi") or item.get("translated_text") or spoken_vi)
    start = _safe_float(
        item.get("start_time", item.get("start", fallback.get("start_time", fallback.get("start")))), 0.0
    )
    end = _safe_float(item.get("end_time", item.get("end", fallback.get("end_time", fallback.get("end")))), start)
    duration = _safe_float(item.get("duration", fallback.get("duration")), max(0.0, end - start))
    if end <= start and duration > 0:
        end = start + duration
    elif duration <= 0 and end > start:
        duration = end - start

    issues: list[str] = []
    needs_review = bool(item.get("needs_review", False))
    if item.get("reason") and needs_review:
        issues.append(str(item.get("reason")))
    if not source_text:
        issues.append("missing_source_text")
        needs_review = True
    if _segment_status(item) != "ok":
        issues.append("translation_status_failed")
        needs_review = True
    if not (full_vi or spoken_vi or subtitle_vi):
        issues.append("empty_translation")
        needs_review = True

    semantic_issue = _candidate_semantic_issue(source_text, full_vi, spoken_vi) or _candidate_semantic_issue(
        source_text, full_vi, subtitle_vi
    )
    if semantic_issue:
        issues.append("fragment_or_semantic_loss")
        needs_review = True
    if _is_fragment(spoken_vi, source_text) or _is_fragment(subtitle_vi, source_text):
        issues.append("dangling_or_fragment_rewrite")
        needs_review = True

    actual_tts_duration = _actual_tts_duration(item, voice)
    if actual_tts_duration is not None and duration > 0 and actual_tts_duration > duration * 1.15:
        issues.append("tts_too_long")
        needs_review = True

    issues = _dedupe(issues)
    return {
        "id": segment_id,
        "source_text": source_text,
        "repaired_text": repaired_text,
        "full_vi": full_vi,
        "spoken_vi": spoken_vi,
        "subtitle_vi": subtitle_vi,
        "start": round(float(start), 3),
        "end": round(float(end), 3),
        "duration": round(float(max(0.0, duration)), 3),
        "anchors_preserved": list(
            item.get("anchors_preserved") or _infer_anchors_preserved(source_text, spoken_vi or subtitle_vi)
        ),
        "dropped": list(item.get("dropped") or []),
        "needs_review": bool(needs_review),
        "issues": issues,
    }


def _candidate_semantic_issue(source_text: str, full_vi: str, candidate: str) -> str:
    candidate = _clean_text(candidate)
    if not candidate:
        return "empty_text"
    if _is_fragment(candidate, source_text):
        return "fragment"
    if source_text:
        leak_issue = _target_language_leak_issue(candidate, source_text, "vi")
        if leak_issue:
            return leak_issue
        issue = _semantic_gate_issue(candidate, source_text)
        if issue:
            return issue
    numbers = re.findall(r"\d+(?::\d+)?", _clean_text(full_vi))
    if numbers and any(number not in candidate for number in numbers):
        return "missing_time_or_number"
    return ""


def _is_fragment(text: str, source_text: str = "") -> bool:
    folded = _ascii_fold(_clean_text(text)).strip(" .,!?:;")
    if not folded:
        return True
    if _is_filler_only_pair(folded, source_text):
        return False
    if folded in {
        "ted",
        "howard",
        "liz",
        "luc",
        "oh",
        "o",
        "oi",
        "se",
        "dang o",
        "toi phai xin",
        "anh goi co",
        "in the town",
        "tomorrow morning",
        "okay okay",
    }:
        return True
    words = folded.split()
    if len(words) == 1 and source_text and words[0] in _ascii_fold(source_text):
        return True
    dangling_prefixes = ("luc", "khi", "neu", "de", "voi", "trong", "dang o", "se")
    return any(
        folded == prefix or (folded.startswith(prefix + " ") and len(words) <= 3) for prefix in dangling_prefixes
    )


def _is_filler_only_pair(candidate_folded: str, source_text: str) -> bool:
    filler_tokens = {"oh", "o", "oi", "uh", "ah", "um", "hmm"}
    candidate_words = [word.strip(".,!?;:") for word in str(candidate_folded or "").split() if word.strip(".,!?;:")]
    source_words = [word.strip(".,!?;:") for word in _ascii_fold(source_text).split() if word.strip(".,!?;:")]
    return (
        bool(candidate_words)
        and bool(source_words)
        and all(word in filler_tokens for word in candidate_words)
        and all(word in filler_tokens for word in source_words)
    )


def _actual_tts_duration(item: dict[str, Any], voice: dict[str, Any]) -> float | None:
    for key in ("actual_tts_duration", "raw_tts_duration", "raw_duration", "tts_duration"):
        value = item.get(key)
        parsed = _optional_float(value)
        if parsed is not None and parsed > 0:
            return parsed
    for key in ("actual_tts_duration", "raw_tts_duration", "raw_duration", "tts_duration"):
        parsed = _optional_float(voice.get(key))
        if parsed is not None and parsed > 0:
            return parsed
    for key in ("final_duration",):
        parsed = _optional_float(voice.get(key))
        if parsed is not None and parsed > 0:
            return parsed
    return None


def _apply_render_gate(stage_results: dict[str, dict[str, Any]], render_payload: dict[str, Any]) -> None:
    if not render_payload:
        _mark_stage(
            stage_results,
            "final_qa",
            "needs_review",
            issue="missing_render_report",
            decision="Do not pass final without rendered artifact QA.",
            reason="No render QA report was provided.",
        )
        return
    blockers = render_payload.get("blocking_errors") or []
    if isinstance(blockers, str):
        blockers = [blockers]
    fatal = [
        str(item)
        for item in blockers
        if any(
            token in str(item)
            for token in (
                "duration_diff",
                "resolution_match",
                "fps_match",
                "audio_exists",
                "subtitle_original_removed",
                "target_subtitle_visible",
                "subtitle_sync",
                "audio_sync",
            )
        )
    ]
    if fatal:
        _mark_stage(
            stage_results,
            "final_qa",
            "failed",
            issue="render_blocking_errors",
            decision="Reject render output.",
            reason="; ".join(fatal[:4]),
        )
        return
    checks = {
        "resolution_match": bool(render_payload.get("resolution_match", True)),
        "fps_match": bool(render_payload.get("fps_match", True)),
        "audio_exists": bool(render_payload.get("audio_exists", True)),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        _mark_stage(
            stage_results,
            "final_qa",
            "failed",
            issue="render_integrity_failed",
            decision="Reject render output.",
            reason=f"Render integrity checks failed: {', '.join(failed)}.",
        )


def _render_report_has_residual_text(render_payload: dict[str, Any]) -> bool:
    if not render_payload:
        return False
    blockers = render_payload.get("blocking_errors") or []
    if isinstance(blockers, str):
        blockers = [blockers]
    if any("subtitle_original_removed" in str(item) or "original_text" in str(item) for item in blockers):
        return True
    score = _optional_float(render_payload.get("subtitle_original_removed_score"))
    return score is not None and score < 90.0


def _render_report_passes_text_removal(render_payload: dict[str, Any]) -> bool:
    if not render_payload:
        return False
    score = _optional_float(render_payload.get("subtitle_original_removed_score"))
    return score is not None and score >= 90.0 and not _render_report_has_residual_text(render_payload)


def _text_removal_has_evidence(report: dict[str, Any]) -> bool:
    if not report:
        return False
    if report.get("skipped") is True:
        return False
    removed = int(_safe_float(report.get("removed_region_count", report.get("region_count")), 0.0))
    return removed > 0 or bool(report.get("output_video"))


def _infer_anchors_preserved(source_text: str, translated_text: str) -> list[str]:
    folded_source = _ascii_fold(source_text)
    folded_translation = _ascii_fold(translated_text)
    anchors: list[str] = []
    for token in re.findall(r"\b[A-Z][A-Za-z']+\b", source_text or ""):
        folded = _ascii_fold(token)
        if folded in folded_translation:
            anchors.append(token)
    for number in re.findall(r"\d+(?::\d+)?", source_text or ""):
        if number in translated_text:
            anchors.append(number)
    if "khong" in folded_translation and any(token in folded_source for token in ("not", "no", "n't", "khong")):
        anchors.append("negation")
    return _dedupe(anchors)


def _stage(status: str, *, residual_text_detected: bool | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"status": status, "issues": [], "decisions": [], "reasons": []}
    if residual_text_detected is not None:
        data["residual_text_detected"] = bool(residual_text_detected)
    return data


def _mark_stage(
    stage_results: dict[str, dict[str, Any]],
    stage_name: StageName,
    status: str,
    *,
    issue: str = "",
    decision: str = "",
    reason: str = "",
    residual_text_detected: bool | None = None,
) -> None:
    stage = stage_results[stage_name]
    stage["status"] = _worst_status(stage["status"], status)
    if issue:
        stage["issues"] = _dedupe([*stage["issues"], issue])
    if decision:
        stage["decisions"] = _dedupe([*stage["decisions"], decision])
    if reason:
        stage["reasons"] = _dedupe([*stage["reasons"], reason])
    if residual_text_detected is not None:
        stage["residual_text_detected"] = bool(residual_text_detected)


def _worst_status(current: str, candidate: str) -> str:
    rank = {"ok": 0, "needs_review": 1, "failed": 2}
    return candidate if rank.get(candidate, 0) > rank.get(current, 0) else current


def _top_reasons(stage_results: dict[str, dict[str, Any]]) -> list[str]:
    reasons: list[str] = []
    for name, stage in stage_results.items():
        if stage["status"] == "ok":
            continue
        for reason in stage.get("reasons") or []:
            reasons.append(f"{name}: {reason}")
    return _dedupe(reasons)[:12]


def _load_json_segments(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        return []
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = data.get("segments") if isinstance(data, dict) else data
    return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []


def _load_json_object(path: str | Path | None) -> dict[str, Any]:
    if not path:
        return {}
    source = Path(path)
    if not source.exists():
        return {}
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_report(report: Mapping[str, Any] | str | Path | None) -> dict[str, Any]:
    if report is None:
        return {}
    if isinstance(report, Mapping):
        return dict(report)
    return _load_json_object(report)


def _segment_id(item: dict[str, Any]) -> str:
    return str(item.get("id") or item.get("segment_id") or "").strip()


def _segment_status(item: dict[str, Any]) -> str:
    return str(item.get("status") or "ok").strip().lower() or "ok"


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dedupe(items: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    result: list[Any] = []
    for item in items:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True) if isinstance(item, (dict, list)) else item
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result
