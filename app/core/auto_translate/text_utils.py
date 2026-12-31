"""Pure, side-effect-free helpers for the auto-translate pipeline.

Extracted verbatim from the former monolithic ``auto_translate_video`` module.
Every function here is deterministic given its arguments (file IO is read-only)
and therefore independently unit-testable without any pipeline state.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from app.core.foreign_text_mask import normalize_target_language
from app.core.models.subtitle import SubtitleSegment as TimedSubtitleSegment
from app.core.models.subtitle import SubtitleTrack
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.stt_presets import DEFAULT_STT_PRESET
from app.core.subtitle import SubtitleDocument, SubtitleLine, SubtitleProcessor
from app.core.subtitle_overlay import filter_final_render_text_regions, select_final_render_text_remove_mode
from app.core.text_remover import (
    load_text_regions_from_timeline,
    text_regions_to_clean_options,
    text_removal_regions_to_clean_options,
)
from app.core.translated_segments import load_transcript_segments

_FINAL_RENDER_MAX_CLEAN_REGIONS = 48


def _partial_translated_segments_error(result: Any) -> str:
    failed = int(getattr(result, "failed_count", 0) or 0)
    if failed <= 0:
        return ""
    total = max(1, int(getattr(result, "segment_count", 0) or 0))
    ok = int(getattr(result, "ok_count", 0) or 0)
    allowed_failed = max(2, int(math.ceil(total * 0.25)))
    if ok <= 0:
        return f"Khong tao duoc translated_segments.json hop le; failed_count={failed}."
    if failed > allowed_failed:
        return (
            "Ban dich theo timeline loi qua nhieu nen dung TTS "
            f"(failed_count={failed}/{total}, allowed={allowed_failed})."
        )
    return ""


def _auto_stt_rerun_language(*, requested_language: str, detected_language: str) -> str | None:
    requested = normalize_target_language(requested_language)
    detected = normalize_target_language(detected_language)
    if requested not in {"", "auto"}:
        return None
    if detected == "zh":
        return "zh"
    return None


def _auto_stt_rerun_model(current_model: str, detected_language: str) -> str:
    model = str(current_model or DEFAULT_STT_PRESET).strip() or DEFAULT_STT_PRESET
    detected = normalize_target_language(detected_language)
    if detected == "zh" and model.casefold() in {"large-v3-turbo", "turbo"}:
        return "large-v3"
    return model


def _normalize_text_remove_mode(value: str) -> str:
    mode = str(value or "blur").strip().lower()
    if mode in {"subtitle_box", "text_background", "caption_box"}:
        return "subtitle_box"
    if mode in {"box", "blur_box", "semi-transparent box", "semi_transparent_box"}:
        return "box"
    if mode == "inpaint":
        return "inpaint"
    return "blur"


def _json_segment_count(path: str) -> int:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return 0
    segments = data.get("segments") if isinstance(data, dict) else data
    return len(segments) if isinstance(segments, list) else 0


def _valid_transcript_json(path: str | Path) -> bool:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return False
    segments = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(segments, list) or not segments:
        return False
    for item in segments:
        if not isinstance(item, dict):
            continue
        start = _safe_float_value(item.get("start_time", item.get("start")), 0.0)
        end = _safe_float_value(item.get("end_time", item.get("end")), start)
        text = str(item.get("original_text") or item.get("text") or "").strip()
        if end > start and text:
            return True
    return False


def _json_ok_count(path: str) -> int:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return 0
    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        return 0
    return sum(1 for item in segments if isinstance(item, dict) and str(item.get("status") or "ok") == "ok")


def _valid_translated_json_cache(path: str | Path, *, expected_count: int) -> bool:
    if expected_count <= 0:
        return False
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return False
    segments = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(segments, list) or len(segments) != expected_count:
        return False
    ok_count = 0
    for item in segments:
        if not isinstance(item, dict):
            return False
        if str(item.get("status") or "ok") != "ok":
            continue
        if not str(item.get("original_text") or "").strip():
            return False
        if not str(item.get("translated_text") or "").strip():
            return False
        ok_count += 1
    return ok_count == expected_count


def _voice_counts(path: str) -> tuple[int, int]:
    if not path:
        return 0, 0
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return 0, 0
    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        return 0, 0
    ok = 0
    long = 0
    for item in segments:
        if not isinstance(item, dict) or str(item.get("status") or "ok") != "ok":
            continue
        ok += 1
        if any("quá dài" in str(w).lower() or "qua dai" in str(w).lower() for w in item.get("warnings") or []):
            long += 1
    return ok, long


def _srt_count(path: str) -> int:
    source = Path(path)
    if not source.exists():
        return 0
    count = 0
    for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().isdigit():
            count += 1
    return count


def _text_region_count(path: str) -> int:
    if not path:
        return 0
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return 0
    items = data.get("timeline") or data.get("regions") if isinstance(data, dict) else data
    return len(items) if isinstance(items, list) else 0


def _text_removal_count(path: str) -> int:
    if not path:
        return 0
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return 0
    return int(data.get("region_count") or 0) if isinstance(data, dict) and not data.get("skipped") else 0


def _timeline_clean_regions_for_final_render(
    timeline_json: str,
    *,
    canvas_width: int,
    canvas_height: int,
    padding: int,
    blur_strength: int,
    mode: str = "blur",
    box_opacity: float = 94.0,
    max_regions: int,
) -> list[SubtitleCleanOptions]:
    region_limit = max(1, int(max_regions or _FINAL_RENDER_MAX_CLEAN_REGIONS))
    requested_blur = max(1, min(36, int(blur_strength or 18)))
    try:
        regions = load_text_regions_from_timeline(timeline_json)
    except Exception:
        regions = []
    if regions:
        regions = _filter_subtitle_regions_for_final_render(
            regions,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            max_regions=max(region_limit, len(regions)),
        )
        if not regions:
            return []
        final_padding = _final_render_timeline_padding(padding)
        clean_regions = text_removal_regions_to_clean_options(
            regions,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            padding=final_padding,
            blur_strength=blur_strength,
            mode=mode,
            box_opacity=box_opacity,
            max_regions=max(region_limit, len(regions)),
        )
        for region in clean_regions:
            region.blur_strength = requested_blur
        return clean_regions
    all_safe_regions = text_regions_to_clean_options(
        timeline_json,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        padding=padding,
        blur_strength=blur_strength,
        mode=mode,
        box_opacity=box_opacity,
        max_regions=max(region_limit, 80),
    )
    if all_safe_regions:
        for region in all_safe_regions:
            region.blur_strength = requested_blur
        return all_safe_regions
    clean_regions = text_regions_to_clean_options(
        timeline_json,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        padding=padding,
        blur_strength=blur_strength,
        mode=mode,
        box_opacity=box_opacity,
        max_regions=max(region_limit, 80),
    )
    for region in clean_regions:
        region.blur_strength = requested_blur
    return clean_regions


def _final_render_text_remove_mode(
    value: str,
    timeline_json: str = "",
    *,
    canvas_width: int = 0,
    canvas_height: int = 0,
) -> str:
    mode = _normalize_text_remove_mode(value)
    if mode != "blur":
        return mode
    regions = []
    if timeline_json:
        try:
            regions = load_text_regions_from_timeline(timeline_json)
        except Exception:
            regions = []
    return select_final_render_text_remove_mode(
        mode,
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )


def _final_render_timeline_padding(padding: int) -> int:
    return max(4, min(14, int(round(max(0, int(padding or 0)) * 0.55))))


def _strict_bottom_subtitle_blur_region(
    *,
    canvas_width: int,
    canvas_height: int,
    duration: float,
    blur_strength: int,
) -> SubtitleCleanOptions:
    width = max(1, int(canvas_width or 1920))
    height = max(1, int(canvas_height or 1080))
    # Only blur the bottom subtitle lane (10-12%% of screen height)
    # Typical subtitle height: 80-120px for 1080p, proportional for other resolutions
    band_height = max(80, min(int(height * 0.12), 140))
    band_top = height - band_height
    return SubtitleCleanOptions(
        x=0,
        y=max(0, min(height - 1, band_top)),
        width=width,
        height=band_height,
        blur_enabled=True,
        blur_strength=max(1, min(36, int(blur_strength or 32))),
        box_enabled=False,
        start_time=0.0,
        end_time=max(0.0, float(duration or 0.0)),
    ).clamped(width, height)


def _strict_bottom_clean_regions_for_final_render(
    regions: list[SubtitleCleanOptions],
    strict_region: SubtitleCleanOptions,
    *,
    canvas_width: int,
    canvas_height: int,
    max_overlay_regions: int = 4,
) -> list[SubtitleCleanOptions]:
    width = max(1, int(canvas_width or strict_region.width or 1920))
    height = max(1, int(canvas_height or (strict_region.y + strict_region.height) or 1080))
    strict = strict_region.clamped(width, height)
    bottom_candidate_top = int(round(height * 0.60))
    bottom_candidate_bottom = int(round(height * 0.74))
    high_lower_subtitle_top = int(round(height * 0.54))
    high_lower_subtitle_bottom = int(round(height * 0.58))
    bottom_tops: list[int] = []
    high_lower_tops: list[int] = []
    for region in regions:
        item = region.clamped(width, height)
        area_ratio = (item.width * item.height) / max(1, width * height)
        width_ratio = item.width / max(1, width)
        height_ratio = item.height / max(1, height)
        center_x_ratio = (item.x + item.width / 2.0) / max(1, width)
        center_y = item.y + item.height / 2.0
        is_bottom_band = item.y >= bottom_candidate_top and item.y + item.height >= bottom_candidate_bottom
        is_high_lower_subtitle_lane = (
            item.y >= high_lower_subtitle_top
            and item.y + item.height >= high_lower_subtitle_bottom
            and center_y <= bottom_candidate_bottom
            and width_ratio >= 0.18
        )
        if not is_bottom_band and not is_high_lower_subtitle_lane:
            continue
        if width_ratio < 0.16 or center_x_ratio < 0.16 or center_x_ratio > 0.84:
            continue
        if area_ratio > 0.18 or height_ratio > 0.25:
            continue
        if is_high_lower_subtitle_lane and not is_bottom_band:
            high_lower_tops.append(item.y)
        else:
            bottom_tops.append(item.y)
    candidate_tops = [*bottom_tops, *high_lower_tops]
    if candidate_tops:
        raw_strict_y = min(candidate_tops)
        if high_lower_tops and min(high_lower_tops) <= raw_strict_y:
            raw_strict_y -= max(24, min(80, int(round(height * 0.05))))
        strict_y = max(0, min(strict.y, raw_strict_y))
        strict = SubtitleCleanOptions(
            x=0,
            y=strict_y,
            width=width,
            height=max(1, height - strict_y),
            blur_enabled=True,
            blur_strength=strict.blur_strength,
            box_enabled=False,
            start_time=strict.start_time,
            end_time=strict.end_time,
        ).clamped(width, height)
    strict_top = int(strict.y)
    top_limit = int(round(height * 0.32))
    max_area_ratio = 0.04
    max_width_ratio = 0.55
    max_height_ratio = 0.20
    overlays: list[SubtitleCleanOptions] = []
    for region in regions:
        item = region.clamped(width, height)
        bottom = item.y + item.height
        if bottom >= strict_top - 8:
            continue
        area_ratio = (item.width * item.height) / max(1, width * height)
        width_ratio = item.width / max(1, width)
        height_ratio = item.height / max(1, height)
        if item.y > top_limit:
            continue
        if area_ratio > max_area_ratio or width_ratio > max_width_ratio or height_ratio > max_height_ratio:
            continue
        overlays.append(item)
    overlays.sort(key=lambda item: (item.start_time, item.y, item.x))
    return overlays[: max(0, int(max_overlay_regions or 0))] + [strict]


def _filter_subtitle_regions_for_final_render(
    regions: list[Any],
    *,
    canvas_width: int,
    canvas_height: int,
    max_regions: int,
) -> list[Any]:
    return filter_final_render_text_regions(
        regions,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        max_regions=max_regions,
    )


def _ratio_score(done: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, float(done) / float(total)))


def _transcript_segment_dict(item: dict[str, Any]) -> dict[str, Any] | None:
    start = _safe_float_value(item.get("start_time", item.get("start")), 0.0)
    end = _safe_float_value(item.get("end_time", item.get("end")), start)
    duration = _safe_float_value(item.get("duration"), max(0.0, end - start))
    if end <= start and duration > 0:
        end = start + duration
    text = str(item.get("original_text") or item.get("text") or "").strip()
    if not text:
        return None
    confidence = item.get("confidence")
    output: dict[str, Any] = {
        "id": str(item.get("id") or ""),
        "start_time": max(0.0, start),
        "end_time": max(start, end),
        "duration": max(0.0, duration or (end - start)),
        "original_text": text,
    }
    if confidence is not None:
        output["confidence"] = confidence
    return output


def _merge_transcript_group(group: list[dict[str, Any]]) -> dict[str, Any]:
    start = min(float(item["start_time"]) for item in group)
    end = max(float(item["end_time"]) for item in group)
    text = " ".join(str(item.get("original_text") or "").strip() for item in group).strip()
    confidences = []
    for item in group:
        try:
            if item.get("confidence") is not None:
                confidences.append(float(item["confidence"]))
        except (TypeError, ValueError):
            pass
    merged: dict[str, Any] = {
        "id": str(group[0].get("id") or ""),
        "start_time": start,
        "end_time": end,
        "duration": max(0.0, end - start),
        "original_text": text,
    }
    if confidences:
        merged["confidence"] = sum(confidences) / len(confidences)
    return merged


def _very_short_text(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or ""))
    return len(compact) <= 5


def _safe_float_value(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _merge_transcript_segments_with_ocr_entries(
    segments: list[dict[str, Any]],
    ocr_entries: list[Any],
    *,
    source_duration: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    normalized_segments = [_transcript_segment_dict(item) for item in segments if isinstance(item, dict)]
    normalized_segments = [item for item in normalized_segments if item is not None and item["original_text"]]
    normalized_entries = [_ocr_timeline_entry_dict(item) for item in ocr_entries]
    normalized_entries = [item for item in normalized_entries if item is not None]
    if not normalized_segments or not normalized_entries:
        return list(segments), {"replaced_segment_count": 0, "merged_group_count": 0}

    groups: list[dict[str, Any]] = []
    for entry in normalized_entries:
        text = _clean_ocr_caption_text(entry["text"])
        if not text:
            continue
        overlapping_indexes: list[int] = []
        entry_start = max(0.0, float(entry["start_time"]) - 0.12)
        entry_end = float(entry["end_time"]) + 0.12
        entry_midpoint = (float(entry["start_time"]) + float(entry["end_time"])) / 2.0
        for index, segment in enumerate(normalized_segments):
            overlap = _time_overlap_seconds(segment["start_time"], segment["end_time"], entry_start, entry_end)
            segment_midpoint = (float(segment["start_time"]) + float(segment["end_time"])) / 2.0
            midpoint_distance = abs(segment_midpoint - entry_midpoint)
            allowed_distance = max(0.45, min(1.35, float(segment["duration"]) * 0.8 + 0.35))
            if overlap > 0.04 or midpoint_distance <= allowed_distance:
                overlapping_indexes.append(index)
        if not overlapping_indexes:
            continue
        start_index = overlapping_indexes[0]
        end_index = overlapping_indexes[-1]
        original_group = normalized_segments[start_index : end_index + 1]
        original_text = " ".join(str(item["original_text"]).strip() for item in original_group).strip()
        if not _should_replace_transcript_group_with_ocr(original_text, text, segment_count=len(original_group)):
            continue
        if groups and start_index <= groups[-1]["end_index"]:
            previous = groups[-1]
            previous_similarity = SequenceMatcher(
                None, _compact_text_compare(previous["text"]), _compact_text_compare(text)
            ).ratio()
            if previous_similarity >= 0.84 or end_index <= previous["end_index"]:
                continue
        start_time = min(float(item["start_time"]) for item in original_group)
        end_time = max(float(item["end_time"]) for item in original_group)
        if source_duration > 0:
            end_time = min(float(source_duration), end_time)
        groups.append(
            {
                "start_index": start_index,
                "end_index": end_index,
                "start_time": round(start_time, 3),
                "end_time": round(end_time, 3),
                "text": text,
                "confidence": float(entry["confidence"]),
            }
        )

    if not groups:
        return list(segments), {"replaced_segment_count": 0, "merged_group_count": 0}

    output: list[dict[str, Any]] = []
    replaced_segment_count = 0
    cursor = 0
    group_index = 0
    while cursor < len(normalized_segments):
        if group_index < len(groups) and cursor == groups[group_index]["start_index"]:
            group = groups[group_index]
            duration = max(0.0, float(group["end_time"]) - float(group["start_time"]))
            output.append(
                {
                    "id": "",
                    "start_time": round(float(group["start_time"]), 3),
                    "end_time": round(float(group["end_time"]), 3),
                    "duration": round(duration, 3),
                    "original_text": group["text"],
                    "confidence": round(float(group["confidence"]), 4),
                }
            )
            replaced_segment_count += group["end_index"] - group["start_index"] + 1
            cursor = group["end_index"] + 1
            group_index += 1
            continue
        output.append(dict(normalized_segments[cursor]))
        cursor += 1

    for index, item in enumerate(output, start=1):
        item["id"] = f"seg_{index:04d}"
        item["start_time"] = round(_safe_float_value(item.get("start_time"), 0.0), 3)
        item["end_time"] = round(
            max(item["start_time"], _safe_float_value(item.get("end_time"), item["start_time"])), 3
        )
        item["duration"] = round(max(0.0, item["end_time"] - item["start_time"]), 3)
        item["original_text"] = re.sub(r"\s+", " ", str(item.get("original_text") or "").strip())

    return output, {
        "replaced_segment_count": replaced_segment_count,
        "merged_group_count": len(groups),
    }


def _build_transcript_segments_from_ocr_entries(
    ocr_entries: list[Any],
    *,
    source_duration: float = 0.0,
) -> list[dict[str, Any]]:
    normalized_entries = [_ocr_timeline_entry_dict(item) for item in ocr_entries]
    normalized_entries = [item for item in normalized_entries if item is not None]
    if not normalized_entries:
        return []

    segments: list[dict[str, Any]] = []
    for entry in normalized_entries:
        text = _clean_ocr_caption_text(entry["text"])
        if not text:
            continue
        start_time = round(max(0.0, float(entry["start_time"])), 3)
        end_time = round(max(start_time, float(entry["end_time"])), 3)
        if source_duration > 0:
            end_time = round(min(float(source_duration), end_time), 3)
        if end_time <= start_time:
            continue
        if segments:
            previous = segments[-1]
            similarity = SequenceMatcher(
                None,
                _compact_text_compare(previous["original_text"]),
                _compact_text_compare(text),
            ).ratio()
            gap = float(start_time) - float(previous["end_time"])
            if (
                similarity >= 0.92 or text in previous["original_text"] or previous["original_text"] in text
            ) and gap <= 0.55:
                previous["end_time"] = round(max(float(previous["end_time"]), end_time), 3)
                previous["duration"] = round(max(0.0, float(previous["end_time"]) - float(previous["start_time"])), 3)
                if len(text) > len(str(previous["original_text"])):
                    previous["original_text"] = text
                previous["confidence"] = round(
                    max(float(previous.get("confidence") or 0.0), float(entry["confidence"])), 4
                )
                continue
            if gap < 0.12 and similarity >= 0.84:
                if len(text) > len(str(previous["original_text"])):
                    previous["original_text"] = text
                previous["end_time"] = round(max(float(previous["end_time"]), end_time), 3)
                previous["duration"] = round(max(0.0, float(previous["end_time"]) - float(previous["start_time"])), 3)
                previous["confidence"] = round(
                    max(float(previous.get("confidence") or 0.0), float(entry["confidence"])), 4
                )
                continue
        segments.append(
            {
                "id": "",
                "start_time": start_time,
                "end_time": end_time,
                "duration": round(max(0.0, end_time - start_time), 3),
                "original_text": text,
                "confidence": round(float(entry["confidence"]), 4),
            }
        )
    segments = _filter_low_quality_overlapping_ocr_segments(segments)
    for index, item in enumerate(segments, start=1):
        item["id"] = f"seg_{index:04d}"
    return segments


def _should_prefer_ocr_transcript(
    source_segments: list[dict[str, Any]],
    ocr_segments: list[dict[str, Any]],
    *,
    source_duration: float = 0.0,
) -> bool:
    if len(source_segments) < 3 or len(ocr_segments) < max(8, int(len(source_segments) * 0.6)):
        return False
    source_word_count = sum(
        len(re.findall(r"[A-Za-z0-9']+", str(item.get("original_text") or ""))) for item in source_segments
    )
    ocr_word_count = sum(
        len(re.findall(r"[A-Za-z0-9']+", str(item.get("original_text") or ""))) for item in ocr_segments
    )
    if ocr_word_count < max(24, int(source_word_count * 0.75)):
        return False
    if source_duration > 0:
        covered = _segments_union_duration(ocr_segments)
        if covered / max(0.1, float(source_duration)) < 0.28:
            return False
    source_quality = _transcript_segments_quality_score(source_segments)
    ocr_quality = _transcript_segments_quality_score(ocr_segments)
    source_repair_count = sum(
        1 for item in source_segments if _ocr_segment_needs_stt_repair(str(item.get("original_text") or ""))
    )
    ocr_repair_count = sum(
        1 for item in ocr_segments if _ocr_segment_needs_stt_repair(str(item.get("original_text") or ""))
    )
    if ocr_quality < source_quality + 0.8 and ocr_repair_count >= source_repair_count:
        return False
    if source_quality >= 4.3 and ocr_quality < source_quality + 1.1:
        return False
    return not (ocr_repair_count + 2 >= source_repair_count and ocr_quality <= source_quality)


def _ocr_timeline_entry_dict(item: Any) -> dict[str, Any] | None:
    if isinstance(item, dict):
        text = str(item.get("text") or "").strip()
        start_time = _safe_float_value(item.get("start_time", item.get("start")), 0.0)
        end_time = _safe_float_value(item.get("end_time", item.get("end")), start_time)
        confidence = _safe_float_value(item.get("confidence"), 0.0)
    else:
        text = str(getattr(item, "text", "") or "").strip()
        start_time = _safe_float_value(getattr(item, "start_time", 0.0), 0.0)
        end_time = _safe_float_value(getattr(item, "end_time", start_time), start_time)
        confidence = _safe_float_value(getattr(item, "confidence", 0.0), 0.0)
    if not text or end_time <= start_time:
        return None
    return {
        "start_time": max(0.0, start_time),
        "end_time": max(start_time, end_time),
        "confidence": confidence,
        "text": text,
    }


def _clean_ocr_caption_text(text: str) -> str:
    value = str(text or "").replace("\n", " ").replace("\r", " ").strip()
    parts = [re.sub(r"\s+", " ", chunk).strip(" -") for chunk in value.split("|")]
    deduped: list[str] = []
    for part in parts:
        if not part:
            continue
        if (
            deduped
            and SequenceMatcher(None, _compact_text_compare(deduped[-1]), _compact_text_compare(part)).ratio() >= 0.92
        ):
            continue
        deduped.append(part)
    value = max(deduped, key=len) if deduped else ""
    value = re.sub(r"\s+", " ", value)
    value = value.strip("- ").strip()
    if not _ocr_fallback_text_is_usable(value):
        return ""
    return value


def _ocr_fallback_text_is_usable(text: str) -> bool:
    value = re.sub(r"\s+", " ", str(text or "").strip())
    if not value:
        return False
    meaningful_chars = [char for char in value if _is_meaningful_char(char)]
    if len(meaningful_chars) < 2:
        return False
    scripts = [_char_script(char) for char in meaningful_chars]
    cjk_like_count = sum(
        1 for script in scripts if script in {"han", "hiragana", "katakana", "hangul", "thai", "arabic", "cyrillic"}
    )
    if cjk_like_count:
        return cjk_like_count >= 2
    words = [word for word in re.findall(r"[A-Za-z0-9']+", value) if word.strip()]
    if len(words) < 2:
        return False
    alpha_chars = [char for char in value if char.isalpha()]
    if len(alpha_chars) < 4:
        return False
    return not _ocr_text_looks_gibberish(value)


def _should_replace_transcript_group_with_ocr(original_text: str, ocr_text: str, *, segment_count: int) -> bool:
    source = str(original_text or "").strip()
    candidate = str(ocr_text or "").strip()
    if not source or not candidate:
        return False
    source_compact = _compact_text_compare(source)
    candidate_compact = _compact_text_compare(candidate)
    if not source_compact or not candidate_compact:
        return False
    similarity = SequenceMatcher(None, source_compact, candidate_compact).ratio()
    source_words = len(re.findall(r"[A-Za-z0-9']+", source))
    candidate_words = len(re.findall(r"[A-Za-z0-9']+", candidate))
    if similarity >= 0.94:
        return False
    if segment_count > 1:
        return True
    if source_words <= 3 and candidate_words >= source_words + 1:
        return True
    if candidate_words >= max(4, source_words) and similarity < 0.82:
        return True
    return bool(len(candidate) >= len(source) + 10 and similarity < 0.88)


def _compact_text_compare(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").casefold())


def _time_overlap_seconds(left_start: float, left_end: float, right_start: float, right_end: float) -> float:
    return max(0.0, min(float(left_end), float(right_end)) - max(float(left_start), float(right_start)))


def _ocr_text_looks_gibberish(text: str) -> bool:
    words = re.findall(r"[A-Za-z']+", str(text or ""))
    if not words:
        return True
    alpha_chars = [char.lower() for char in str(text) if char.isalpha()]
    if len(alpha_chars) >= 10:
        vowel_ratio = sum(char in "aeiouy" for char in alpha_chars) / max(1, len(alpha_chars))
        if vowel_ratio < 0.18:
            return True
    long_words = [word for word in words if len(word) >= 4]
    if long_words:
        suspect = 0
        for word in long_words:
            compact = word.casefold()
            vowel_ratio = sum(char in "aeiouy" for char in compact) / max(1, len(compact))
            if vowel_ratio < 0.18:
                suspect += 1
        if suspect >= max(2, len(long_words)):
            return True
    return False


def _ocr_segment_needs_stt_repair(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if _ocr_text_looks_gibberish(value):
        return True
    if any(_is_meaningful_char(char) and _char_script(char) not in {"latin", "other"} for char in value):
        return True
    words = [re.sub(r"[^a-z]+", "", word.casefold()) for word in re.findall(r"[A-Za-z']+", value)]
    words = [word for word in words if word]
    if not words:
        return False
    common_short_words = {
        "a",
        "am",
        "an",
        "and",
        "are",
        "but",
        "can",
        "do",
        "for",
        "get",
        "got",
        "had",
        "has",
        "her",
        "him",
        "how",
        "i",
        "if",
        "ill",
        "im",
        "in",
        "is",
        "it",
        "its",
        "ive",
        "me",
        "my",
        "no",
        "not",
        "now",
        "of",
        "oh",
        "on",
        "or",
        "our",
        "out",
        "she",
        "so",
        "the",
        "to",
        "too",
        "uh",
        "up",
        "us",
        "was",
        "we",
        "why",
        "will",
        "with",
        "you",
        "your",
    }
    weird_short_tokens = 0
    weird_short_streak = 0
    for word in words:
        if len(word) <= 3 and word not in common_short_words:
            weird_short_tokens += 1
            weird_short_streak += 1
            if weird_short_streak >= 3:
                return True
            continue
        weird_short_streak = 0
    return weird_short_tokens >= 4 and weird_short_tokens >= max(4, len(words) // 3)


def _stt_repair_is_better(original_text: str, repaired_text: str) -> bool:
    original = re.sub(r"\s+", " ", str(original_text or "").strip())
    repaired = re.sub(r"\s+", " ", str(repaired_text or "").strip())
    if not repaired or repaired == original:
        return False
    if _ocr_text_looks_gibberish(repaired):
        return False
    original_quality = _ocr_segment_quality_score(original)
    repaired_quality = _ocr_segment_quality_score(repaired)
    original_needs_repair = _ocr_segment_needs_stt_repair(original)
    repaired_needs_repair = _ocr_segment_needs_stt_repair(repaired)
    if original_needs_repair and not repaired_needs_repair:
        return True
    if repaired_quality >= original_quality + 1.4:
        return True
    original_words = len(re.findall(r"[A-Za-z']+", original))
    repaired_words = len(re.findall(r"[A-Za-z']+", repaired))
    return bool(repaired_words >= max(3, original_words - 1) and repaired_quality > original_quality + 0.8)


def _trim_stt_repair_context_overlap(previous_text: str, repaired_text: str) -> str:
    candidate = re.sub(r"\s+", " ", str(repaired_text or "").strip())
    if not candidate:
        return ""
    previous_tokens = str(previous_text or "").strip().split()
    candidate_tokens = candidate.split()
    if not previous_tokens or not candidate_tokens:
        return candidate
    max_overlap = min(4, len(previous_tokens), len(candidate_tokens))
    for overlap in range(max_overlap, 0, -1):
        previous_suffix = [_compact_text_compare(token) for token in previous_tokens[-overlap:]]
        candidate_prefix = [_compact_text_compare(token) for token in candidate_tokens[:overlap]]
        if previous_suffix == candidate_prefix and all(previous_suffix):
            trimmed = " ".join(candidate_tokens[overlap:]).lstrip(" ,.-")
            if trimmed and trimmed[0].islower():
                trimmed = trimmed[0].upper() + trimmed[1:]
            return trimmed or candidate
    return candidate


def _segments_union_duration(segments: list[dict[str, Any]]) -> float:
    intervals = sorted(
        [
            (
                max(0.0, _safe_float_value(item.get("start_time"), 0.0)),
                max(0.0, _safe_float_value(item.get("end_time"), 0.0)),
            )
            for item in segments
        ],
        key=lambda item: (item[0], item[1]),
    )
    if not intervals:
        return 0.0
    total = 0.0
    current_start, current_end = intervals[0]
    for start_time, end_time in intervals[1:]:
        if end_time <= start_time:
            continue
        if start_time <= current_end:
            current_end = max(current_end, end_time)
            continue
        total += max(0.0, current_end - current_start)
        current_start, current_end = start_time, end_time
    total += max(0.0, current_end - current_start)
    return total


def _transcript_segments_quality_score(segments: list[dict[str, Any]]) -> float:
    if not segments:
        return 0.0
    scores = [_ocr_segment_quality_score(str(item.get("original_text") or "")) for item in segments]
    average_score = sum(scores) / max(1, len(scores))
    repair_count = sum(1 for item in segments if _ocr_segment_needs_stt_repair(str(item.get("original_text") or "")))
    short_count = sum(
        1 for item in segments if len(re.findall(r"[A-Za-z0-9']+", str(item.get("original_text") or ""))) <= 2
    )
    return average_score - (repair_count * 0.7) - (short_count * 0.08)


def _filter_low_quality_overlapping_ocr_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(segments) <= 2:
        return list(segments)
    quality_scores = [_ocr_segment_quality_score(str(item.get("original_text") or "")) for item in segments]
    filtered: list[dict[str, Any]] = []
    for index, item in enumerate(segments):
        current_score = quality_scores[index]
        current_start = _safe_float_value(item.get("start_time"), 0.0)
        current_end = _safe_float_value(item.get("end_time"), current_start)
        neighbor_scores: list[float] = []
        for neighbor_index in (index - 1, index + 1):
            if not (0 <= neighbor_index < len(segments)):
                continue
            neighbor = segments[neighbor_index]
            overlap = _time_overlap_seconds(
                current_start,
                current_end,
                _safe_float_value(neighbor.get("start_time"), 0.0),
                _safe_float_value(neighbor.get("end_time"), 0.0),
            )
            if overlap >= 0.28:
                neighbor_scores.append(quality_scores[neighbor_index])
        if neighbor_scores and current_score < 3.2 and max(neighbor_scores) >= current_score + 1.8:
            continue
        filtered.append(dict(item))
    return filtered


def _ocr_segment_quality_score(text: str) -> float:
    words = [word.casefold() for word in re.findall(r"[A-Za-z']+", str(text or ""))]
    if not words:
        return 0.0
    common_words = {
        "a",
        "about",
        "actually",
        "and",
        "are",
        "at",
        "be",
        "but",
        "can",
        "do",
        "does",
        "even",
        "for",
        "get",
        "go",
        "have",
        "her",
        "here",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "like",
        "look",
        "me",
        "my",
        "no",
        "not",
        "now",
        "of",
        "oh",
        "on",
        "or",
        "our",
        "out",
        "please",
        "really",
        "she",
        "so",
        "that",
        "the",
        "their",
        "there",
        "they",
        "this",
        "to",
        "us",
        "we",
        "what",
        "when",
        "where",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
    common_hits = sum(1 for word in words if word in common_words)
    suspicious_long_words = 0
    for word in words:
        compact = re.sub(r"[^a-z]+", "", word)
        if len(compact) < 5:
            continue
        vowel_ratio = sum(char in "aeiouy" for char in compact) / max(1, len(compact))
        if vowel_ratio < 0.22:
            suspicious_long_words += 1
    return common_hits * 1.1 + min(3.0, len(words) * 0.18) - suspicious_long_words * 0.6


def _transcript_json_to_document(path: str | Path) -> SubtitleDocument:
    source = Path(path)
    segments = load_transcript_segments(source)
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        language = str(payload.get("language") or "und") if isinstance(payload, dict) else "und"
    except Exception:
        language = "und"
    return SubtitleDocument(
        [
            SubtitleLine(
                index=index,
                start_ms=int(round(float(item.start_time) * 1000)),
                end_ms=int(round(float(item.end_time) * 1000)),
                text=str(item.original_text or "").strip(),
            )
            for index, item in enumerate(segments, start=1)
            if str(item.original_text or "").strip()
        ],
        language=language,
    )


def _translated_segments_json_to_document(path: str | Path) -> SubtitleDocument:
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    raw_segments = data.get("segments") if isinstance(data, dict) else []
    language = str(data.get("target_language") or "vi") if isinstance(data, dict) else "vi"
    lines: list[SubtitleLine] = []
    if isinstance(raw_segments, list):
        for index, item in enumerate(raw_segments, start=1):
            if not isinstance(item, dict):
                continue
            text = str(item.get("translated_text") or "").strip()
            if not text:
                continue
            start_ms = int(round(_safe_float_value(item.get("start_time"), 0.0) * 1000))
            end_ms = int(round(_safe_float_value(item.get("end_time"), 0.0) * 1000))
            if end_ms <= start_ms:
                continue
            lines.append(SubtitleLine(index=index, start_ms=start_ms, end_ms=end_ms, text=text))
    return SubtitleDocument(lines, language=language)


def _subtitle_document_to_track(
    document: SubtitleDocument,
    *,
    language: str,
    name: str,
    use_translation: bool,
) -> SubtitleTrack:
    return SubtitleTrack(
        language=language,
        name=name,
        segments=[
            TimedSubtitleSegment(
                start_ms=int(line.start_ms),
                end_ms=int(line.end_ms),
                text=str(line.text or "").strip(),
                translation=str((line.translation if use_translation else "") or "").strip(),
            )
            for line in document.lines
            if int(line.end_ms) > int(line.start_ms) and str(line.text or "").strip()
        ],
    )


def _valid_text_file(path: str) -> bool:
    if not path:
        return False
    try:
        target = Path(path)
        return target.exists() and target.is_file() and bool(target.read_text(encoding="utf-8-sig").strip())
    except Exception:
        return False


def _valid_audio_file(path: str) -> bool:
    if not path:
        return False
    try:
        target = Path(path)
        return target.exists() and target.is_file() and target.stat().st_size > 44
    except Exception:
        return False


def _subtitle_srt_valid(path: str, *, duration_seconds: float) -> bool:
    if not _valid_text_file(path):
        return False
    try:
        document = SubtitleProcessor().load_srt(path)
        return bool(document.lines) and not SubtitleProcessor().validate_timing(document, duration_seconds)
    except Exception:
        return False


def _subtitle_matches_target_language(path: str, target_language: str) -> bool:
    if not _valid_text_file(path):
        return False
    try:
        document = SubtitleProcessor().load(path)
    except Exception:
        return False
    sample = " ".join(str(line.text or "").strip() for line in document.lines[:6]).strip()
    if not sample:
        return False
    return not _text_looks_foreign_to_target(sample, target_language)


def _detect_video_text_language_summary(text_region_timeline_json: str, *, target_language: str) -> tuple[str, bool]:
    entries = _load_text_timeline_entries(text_region_timeline_json)
    samples = [str(item.get("text") or "").strip() for item in entries if str(item.get("text") or "").strip()]
    if not samples:
        return "", True
    combined = " ".join(samples[:6]).strip()
    inferred = _infer_text_language(combined)
    return inferred, not _text_looks_foreign_to_target(combined, target_language)


def _metadata_has_audio(metadata: Any) -> bool:
    value = getattr(metadata, "has_audio", None)
    if value is not None:
        return bool(value)
    audio_track_count = getattr(metadata, "audio_track_count", None)
    if audio_track_count is not None:
        try:
            return int(audio_track_count) > 0
        except (TypeError, ValueError):
            pass
    audio_streams = getattr(metadata, "audio_streams", None)
    if isinstance(audio_streams, list):
        return bool(audio_streams)
    return False


def _detected_text_samples(text_region_timeline_json: str, *, limit: int = 12) -> list[str]:
    samples: list[str] = []
    seen: set[str] = set()
    for item in _load_text_timeline_entries(text_region_timeline_json):
        text = re.sub(r"\s+", " ", str(item.get("text") or "").strip())
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        samples.append(text[:160])
        if len(samples) >= limit:
            break
    return samples


def _blurred_region_summary(text_region_timeline_json: str, *, limit: int = 40) -> list[dict[str, Any]]:
    regions: list[dict[str, Any]] = []
    for item in _load_text_timeline_entries(text_region_timeline_json):
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox") or {}
        if not isinstance(bbox, dict):
            bbox = {}
        regions.append(
            {
                "id": str(item.get("id") or ""),
                "start_time": round(_safe_float_value(item.get("start_time"), 0.0), 3),
                "end_time": round(_safe_float_value(item.get("end_time"), 0.0), 3),
                "text": re.sub(r"\s+", " ", str(item.get("text") or "").strip())[:160],
                "region": str(item.get("region") or ""),
                "confidence": round(_safe_float_value(item.get("confidence"), 0.0), 3),
                "bbox": {
                    "x": int(_safe_float_value(bbox.get("x"), 0.0)),
                    "y": int(_safe_float_value(bbox.get("y"), 0.0)),
                    "w": int(_safe_float_value(bbox.get("w", bbox.get("width")), 0.0)),
                    "h": int(_safe_float_value(bbox.get("h", bbox.get("height")), 0.0)),
                },
            }
        )
        if len(regions) >= limit:
            break
    return regions


def _load_text_timeline_entries(path: str) -> list[dict[str, Any]]:
    if not path:
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    entries = data.get("timeline") if isinstance(data, dict) else data
    return entries if isinstance(entries, list) else []


def _text_looks_foreign_to_target(text: str, target_language: str) -> bool:
    normalized_target = normalize_target_language(target_language)
    letters = [char for char in text if _is_meaningful_char(char)]
    if not letters:
        return False
    if any(_char_script(char) not in {"latin"} for char in letters):
        allowed = _allowed_scripts_for_language(normalized_target)
        return any(_char_script(char) not in allowed for char in letters if _char_script(char) != "latin")
    if normalized_target == "vi":
        return not _has_vietnamese_mark(text)
    return normalized_target not in {"", "en"}


def _infer_text_language(text: str) -> str:
    letters = [char for char in text if _is_meaningful_char(char)]
    if not letters:
        return ""
    scripts = {_char_script(char) for char in letters}
    if "hiragana" in scripts or "katakana" in scripts:
        return "ja"
    if "hangul" in scripts:
        return "ko"
    if "thai" in scripts:
        return "th"
    if "arabic" in scripts:
        return "ar"
    if "cyrillic" in scripts:
        return "ru"
    if "han" in scripts:
        return "zh"
    if "latin" in scripts:
        return "vi" if _has_vietnamese_mark(text) else "en"
    return "unknown"


def _is_meaningful_char(char: str) -> bool:
    if str(char).isspace():
        return False
    return unicodedata.category(char).startswith(("L", "N"))


def _char_script(char: str) -> str:
    code = ord(char)
    if "LATIN" in unicodedata.name(char, ""):
        return "latin"
    if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF:
        return "han"
    if 0x3040 <= code <= 0x309F:
        return "hiragana"
    if 0x30A0 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF:
        return "katakana"
    if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
        return "hangul"
    if 0x0E00 <= code <= 0x0E7F:
        return "thai"
    if 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F or 0x08A0 <= code <= 0x08FF:
        return "arabic"
    if 0x0400 <= code <= 0x04FF or 0x0500 <= code <= 0x052F:
        return "cyrillic"
    return "other"


def _has_vietnamese_mark(text: str) -> bool:
    normalized = unicodedata.normalize("NFD", text or "")
    vietnamese_base = set("ăâđêôơưĂÂĐÊÔƠƯ")
    vietnamese_marks = {"\u0300", "\u0301", "\u0303", "\u0309", "\u0323", "\u0306", "\u031b"}
    return any(char in vietnamese_base or char in vietnamese_marks for char in normalized)


def _allowed_scripts_for_language(language: str) -> set[str]:
    if language == "ja":
        return {"han", "hiragana", "katakana"}
    if language == "zh":
        return {"han"}
    if language == "ko":
        return {"hangul"}
    if language == "th":
        return {"thai"}
    if language == "ar":
        return {"arabic"}
    if language == "ru":
        return {"cyrillic"}
    return set()


def _score_functional_quality(
    *,
    audio_extracted: bool,
    source_language_detected: str,
    source_srt_created: bool,
    source_srt_valid: bool,
    translated_srt_created: bool,
    translated_srt_language_valid: bool,
    target_voice_created: bool,
    target_voice_synced: bool,
    video_text_detected: bool,
    detected_text_matches_target_language: bool,
    old_text_blurred: bool,
    target_subtitle_burned: bool,
    target_voice_mixed: bool,
    duration_match: bool,
    resolution_match: bool,
    fps_match: bool,
    output_has_audio: bool,
    output_openable: bool,
    original_text_removed_score: float,
    overall_score: float,
) -> dict[str, int]:
    points_stt = _weighted_ratio_points(
        10,
        [
            audio_extracted,
            bool(source_language_detected and source_language_detected != "auto"),
            source_srt_created,
            source_srt_valid,
        ],
    )
    points_translation = _weighted_ratio_points(15, [translated_srt_created, translated_srt_language_valid])
    points_voice = _weighted_ratio_points(15, [target_voice_created, target_voice_synced])
    text_mask_ok = (
        (not video_text_detected)
        or (not detected_text_matches_target_language and old_text_blurred)
        or detected_text_matches_target_language
    )
    points_text_blur = 15 if text_mask_ok else 0
    points_target_subtitle = 10 if target_subtitle_burned else 0
    points_output = _weighted_ratio_points(
        15, [output_openable, output_has_audio, duration_match, resolution_match, fps_match]
    )
    points_no_old_text = 10 if original_text_removed_score >= 0.90 and text_mask_ok else 0
    points_watchable = (
        10
        if overall_score >= 0.90
        and output_openable
        and target_subtitle_burned
        and (target_voice_mixed or not target_voice_created)
        else 0
    )
    total = sum(
        [
            points_stt,
            points_translation,
            points_voice,
            points_text_blur,
            points_target_subtitle,
            points_output,
            points_no_old_text,
            points_watchable,
        ]
    )
    return {
        "points_stt_language_srt": points_stt,
        "points_translation": points_translation,
        "points_voice_sync": points_voice,
        "points_text_detection_blur": points_text_blur,
        "points_target_subtitle": points_target_subtitle,
        "points_output_integrity": points_output,
        "points_no_original_text": points_no_old_text,
        "points_overall_watchable": points_watchable,
        "total_quality_points": total,
    }


def _weighted_ratio_points(total_points: int, checks: list[bool]) -> int:
    if not checks:
        return 0
    score = sum(1 for item in checks if item) / len(checks)
    return int(round(total_points * score))


def _looks_bad_translation(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return True
    compact = value.replace(" ", "")
    if not compact:
        return True
    return value.count("?") >= max(3, len(compact) // 2)


def _safe_name(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(value or "").strip())
    return (cleaned.strip("._") or "video")[:80]


def _source_output_stem(path: str | Path) -> str:
    source = Path(path)
    stem = _safe_name(source.stem)[:42]
    digest_source = str(source).encode("utf-8", "ignore")
    digest = hashlib.sha1(digest_source).hexdigest()[:10]
    return f"{stem or 'video'}_{digest}"


def _dedupe(items: list[str]) -> list[str]:
    seen = set()
    output = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        output.append(item)
    return output
