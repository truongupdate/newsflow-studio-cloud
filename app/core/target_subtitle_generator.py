from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from textwrap import wrap
from typing import Any, Literal

from app.core.services.subtitle_service import ms_to_ass_time, ms_to_srt_time

SubtitlePositionMode = Literal["auto", "bottom", "top", "same_as_original"]
LogCallback = Callable[[str], None]
_FINAL_SUBTITLE_TAIL_START_TOLERANCE_SECONDS = 0.45
_FINAL_SUBTITLE_TAIL_MIN_EXTENSION_SECONDS = 0.35
_FINAL_SUBTITLE_TAIL_MAX_EXTENSION_SECONDS = 4.0
_ORIGINAL_SUBTITLE_NEARBY_TOLERANCE_SECONDS = 0.65
_EMPTY_VISUAL_SUBTITLE_MIN_LANE_COUNT = 2


@dataclass(slots=True)
class TargetSubtitleOptions:
    position: SubtitlePositionMode = "auto"
    video_width: int = 1920
    video_height: int = 1080
    font_name: str = "Arial"
    font_size: int = 48
    max_lines: int = 2
    max_chars_per_line: int = 32
    margin_vertical: int = 80
    margin_horizontal: int = 70
    outline: float = 3.2
    shadow: float = 0.9
    avoid_original_text: bool = True

    def normalized(self) -> TargetSubtitleOptions:
        mode = str(self.position or "auto").strip().lower()
        if mode not in {"auto", "bottom", "top", "same_as_original"}:
            mode = "auto"
        width = max(320, int(self.video_width or 1920))
        height = max(240, int(self.video_height or 1080))
        font_size = max(18, min(96, int(self.font_size or 48)))
        return TargetSubtitleOptions(
            position=mode,  # type: ignore[arg-type]
            video_width=width,
            video_height=height,
            font_name=str(self.font_name or "Arial").replace(",", " ").strip() or "Arial",
            font_size=font_size,
            max_lines=1 if int(self.max_lines or 2) <= 1 else 2,
            max_chars_per_line=max(12, min(72, int(self.max_chars_per_line or 32))),
            margin_vertical=max(16, min(height // 3, int(self.margin_vertical or 80))),
            margin_horizontal=max(18, min(width // 4, int(self.margin_horizontal or 70))),
            outline=max(0.0, min(12.0, float(self.outline or 3.2))),
            shadow=max(0.0, min(8.0, float(self.shadow or 0.9))),
            avoid_original_text=bool(self.avoid_original_text),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class TargetSubtitleLine:
    id: str
    start_time: float
    end_time: float
    text: str
    original_text: str = ""
    position: str = "bottom"
    warnings: list[str] = field(default_factory=list)
    source_timing: str = "segment"
    original_bbox: dict[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "text": self.text,
            "original_text": self.original_text,
            "position": self.position,
            "warnings": list(self.warnings),
            "source_timing": self.source_timing,
        }
        if self.original_bbox:
            data["original_bbox"] = dict(self.original_bbox)
        return data


@dataclass(slots=True)
class TargetSubtitleResult:
    ass_path: str
    srt_path: str
    line_count: int
    position_changed_count: int
    too_long_count: int
    warnings: list[str] = field(default_factory=list)
    lines: list[TargetSubtitleLine] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ass_path": self.ass_path,
            "srt_path": self.srt_path,
            "line_count": self.line_count,
            "position_changed_count": self.position_changed_count,
            "too_long_count": self.too_long_count,
            "warnings": list(self.warnings),
            "lines": [line.to_dict() for line in self.lines],
        }


class TargetSubtitleGenerator:
    def generate(
        self,
        translated_segments_json: str | Path,
        output_dir: str | Path,
        *,
        voice_timeline_json: str | Path | None = None,
        text_region_timeline_json: str | Path | None = None,
        options: TargetSubtitleOptions | None = None,
        on_log: LogCallback | None = None,
    ) -> TargetSubtitleResult:
        opts = (options or TargetSubtitleOptions()).normalized()
        translated = load_translated_subtitle_segments(translated_segments_json)
        voice_by_id = load_voice_timeline(voice_timeline_json) if voice_timeline_json else {}
        original_regions = load_text_region_timeline(text_region_timeline_json) if text_region_timeline_json else []
        lines = self.build_lines(translated, voice_by_id, original_regions, options=opts, on_log=on_log)

        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        ass_path = output / "subtitle_target.ass"
        srt_path = output / "subtitle_target.srt"
        write_target_srt(lines, srt_path)
        write_target_ass(lines, ass_path, options=opts)
        warnings = [f"{line.id}: {warning}" for line in lines for warning in line.warnings]
        result = TargetSubtitleResult(
            ass_path=str(ass_path),
            srt_path=str(srt_path),
            line_count=len(lines),
            position_changed_count=sum(
                1 for line in lines if any("đổi vị trí" in warning.lower() for warning in line.warnings)
            ),
            too_long_count=sum(1 for line in lines if any("quá dài" in warning.lower() for warning in line.warnings)),
            warnings=warnings,
            lines=lines,
        )
        _log(
            on_log,
            f"Phụ đề đích: {result.line_count} dòng, đổi vị trí={result.position_changed_count}, "
            f"quá dài={result.too_long_count}.",
        )
        _log(on_log, f"Phụ đề đích đã xuất: ASS={ass_path} SRT={srt_path}")
        return result

    def build_lines(
        self,
        translated_segments: list[dict[str, Any]],
        voice_by_id: dict[str, dict[str, Any]],
        original_regions: list[dict[str, Any]],
        *,
        options: TargetSubtitleOptions,
        on_log: LogCallback | None = None,
    ) -> list[TargetSubtitleLine]:
        opts = options.normalized()
        original_regions = _annotate_subtitle_lanes(original_regions, opts)
        lines: list[TargetSubtitleLine] = []
        for index, item in enumerate(translated_segments, start=1):
            if str(item.get("status") or "ok") != "ok":
                continue
            text = _clean_text(item.get("translated_text") or item.get("text") or "")
            if not text:
                continue
            line_id = str(item.get("id") or f"seg_{index:04d}")
            voice = voice_by_id.get(line_id)
            timing_source = "voice" if voice and str(voice.get("status") or "ok") == "ok" else "segment"
            start = _safe_float((voice or {}).get("start_time"), _safe_float(item.get("start_time"), 0.0))
            end = _safe_float((voice or {}).get("end_time"), _safe_float(item.get("end_time"), start))
            if timing_source == "voice":
                # Phu de phai khop CHINH XAC voi cua so audio thuc te cua giong doc:
                # [start_time, start_time + final_duration]. start_time la vi tri clip
                # duoc dat tren timeline (sau smoothing) va final_duration la do dai
                # thuc cua clip da synth. Truoc day dung max(end_time, ...) khien phu de
                # bi giu lai theo end_time goc (dai hon), nen chu con tren man hinh sau
                # khi giong doc da dut va de tran sang audio cua doan ke tiep.
                final_duration = _safe_float(voice.get("final_duration"), 0.0)
                if final_duration > 0:
                    end = start + final_duration
            if end <= start:
                duration = _safe_float(item.get("duration"), 0.5)
                end = start + max(0.12, duration)
            formatted = format_target_subtitle_text(text, opts)
            warnings: list[str] = []
            if _subtitle_overflow(formatted, opts):
                warnings.append("Dòng phụ đề quá dài, cần kiểm tra thủ công.")
                _log(on_log, f"Phụ đề {line_id}: quá dài sau khi xuống dòng.")
            if formatted != text and "\n" in formatted:
                _log(on_log, f"Phụ đề {line_id}: đã tự xuống dòng.")
            active_regions = _regions_for_line(start, end, original_regions, options=opts)
            position, original_bbox, changed = choose_subtitle_position(
                start,
                end,
                active_regions,
                options=opts,
            )
            if changed:
                warnings.append(f"Đổi vị trí sang {position} để tránh vùng chữ gốc chưa xử lý.")
                _log(on_log, f"Phụ đề {line_id}: đổi vị trí sang {position}.")
            lines.append(
                TargetSubtitleLine(
                    id=line_id,
                    start_time=start,
                    end_time=end,
                    text=formatted,
                    original_text=str(item.get("original_text") or ""),
                    position=position,
                    warnings=warnings,
                    source_timing=timing_source,
                    original_bbox=original_bbox,
                )
            )
        lines.sort(key=lambda line: (line.start_time, line.end_time))
        _extend_final_line_to_original_tail(lines, original_regions, options=opts, on_log=on_log)
        return lines


def load_translated_subtitle_segments(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        raise ValueError("translated_segments.json thiếu mảng segments")
    return [item for item in segments if isinstance(item, dict)]


def load_voice_timeline(path: str | Path | None) -> dict[str, dict[str, Any]]:
    if not path:
        return {}
    source = Path(path)
    if not source.exists():
        return {}
    data = json.loads(source.read_text(encoding="utf-8"))
    segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(segments, list):
        return {}
    return {str(item.get("id") or ""): item for item in segments if isinstance(item, dict) and item.get("id")}


def load_text_region_timeline(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        return []
    data = json.loads(source.read_text(encoding="utf-8"))
    entries = data.get("timeline") or data.get("regions") or data.get("segments") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return []
    regions: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox") or item.get("bbox_union") or {}
        if not isinstance(bbox, dict):
            continue
        region_data = {
            "id": str(item.get("id") or ""),
            "start_time": _safe_float(item.get("start_time"), _safe_float(item.get("timestamp"), 0.0)),
            "end_time": _safe_float(item.get("end_time"), _safe_float(item.get("timestamp"), 0.0)),
            "bbox": {
                "x": int(_safe_float(bbox.get("x"), 0)),
                "y": int(_safe_float(bbox.get("y"), 0)),
                "w": int(_safe_float(bbox.get("w", bbox.get("width")), 0)),
                "h": int(_safe_float(bbox.get("h", bbox.get("height")), 0)),
            },
            "region": str(item.get("region") or ""),
            "text": str(item.get("text") or ""),
            "confidence": _safe_float(item.get("confidence"), 0.0),
            "source": str(item.get("source") or ""),
        }
        if "frame_count" in item:
            region_data["frame_count"] = int(_safe_float(item.get("frame_count"), 0.0))
        regions.append(region_data)
    return regions


def choose_subtitle_position(
    start_time: float,
    end_time: float,
    active_regions: list[dict[str, Any]],
    *,
    options: TargetSubtitleOptions,
) -> tuple[str, dict[str, int] | None, bool]:
    opts = options.normalized()
    bottom_blocked = _position_blocked("bottom", active_regions, opts)
    top_blocked = _position_blocked("top", active_regions, opts)
    original_bbox = _best_original_subtitle_bbox(active_regions, opts, start_time=start_time, end_time=end_time)
    mode = opts.position
    if mode == "same_as_original":
        return "same_as_original", original_bbox, False
    if not opts.avoid_original_text:
        return "top" if mode == "top" else "bottom", None, False
    if mode == "auto":
        if not bottom_blocked:
            return "bottom", None, False
        return "top", None, True
    if mode == "bottom":
        if bottom_blocked and not top_blocked:
            return "top", None, True
        return "bottom", None, False
    if mode == "top":
        if top_blocked and not bottom_blocked:
            return "bottom", None, True
        return "top", None, False
    return "bottom", None, False


def _extend_final_line_to_original_tail(
    lines: list[TargetSubtitleLine],
    original_regions: list[dict[str, Any]],
    *,
    options: TargetSubtitleOptions,
    on_log: LogCallback | None = None,
) -> None:
    if not lines or not original_regions:
        return
    opts = options.normalized()
    last = lines[-1]
    last_end = float(last.end_time or 0.0)
    candidates: list[tuple[float, dict[str, Any]]] = []
    for region in original_regions:
        if not _is_subtitle_tail_region(region, opts):
            continue
        region_start = _safe_float(region.get("start_time"), 0.0)
        region_end = _safe_float(region.get("end_time"), region_start)
        if region_end <= last_end + _FINAL_SUBTITLE_TAIL_MIN_EXTENSION_SECONDS:
            continue
        if region_start > last_end + _FINAL_SUBTITLE_TAIL_START_TOLERANCE_SECONDS:
            continue
        capped_end = min(region_end, last_end + _FINAL_SUBTITLE_TAIL_MAX_EXTENSION_SECONDS)
        candidates.append((capped_end, region))
    if not candidates:
        return
    new_end, _region = max(candidates, key=lambda item: item[0])
    new_end = round(float(new_end), 3)
    if new_end <= last_end:
        return

    active_regions = [
        region
        for region in original_regions
        if _time_overlap(last.start_time, new_end, region["start_time"], region["end_time"])
    ]
    position, original_bbox, _changed = choose_subtitle_position(last.start_time, new_end, active_regions, options=opts)
    if position != last.position:
        last.position = position
        last.original_bbox = original_bbox
        last.warnings.append(f"Doi vi tri sang {position} de tranh vung chu goc keo dai.")
    elif original_bbox and last.original_bbox is None:
        last.original_bbox = original_bbox
    last.end_time = new_end
    last.warnings.append(f"Mo rong phu de cuoi tu {last_end:.2f}s den {new_end:.2f}s vi vung chu goc con xuat hien.")
    _log(on_log, f"Phu de {last.id}: mo rong den {new_end:.2f}s theo vung chu goc con xuat hien.")


def _is_subtitle_tail_region(region: dict[str, Any], options: TargetSubtitleOptions) -> bool:
    bbox = _normalized_bbox(region.get("bbox") or {})
    if bbox is None or not _is_original_subtitle_bbox(region, bbox, options.normalized()):
        return False
    explicit = str(region.get("region") or "").lower()
    if any(token in explicit for token in ("subtitle", "caption", "bottom")):
        return True
    width = _safe_float(bbox.get("w", bbox.get("width")), 0.0)
    height = _safe_float(bbox.get("h", bbox.get("height")), 0.0)
    if width <= 0 or height <= 0:
        return False
    center_y = _safe_float(bbox.get("y"), 0.0) + height / 2.0
    return width >= options.video_width * 0.12 and center_y >= options.video_height * 0.45


def write_target_srt(lines: list[TargetSubtitleLine], path: str | Path) -> str:
    blocks: list[str] = []
    for index, line in enumerate(lines, start=1):
        blocks.append(
            "\n".join(
                [
                    str(index),
                    f"{ms_to_srt_time(_sec_to_ms(line.start_time))} --> {ms_to_srt_time(_sec_to_ms(line.end_time))}",
                    line.text.strip() or " ",
                ]
            )
        )
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
    return str(output)


def write_target_ass(lines: list[TargetSubtitleLine], path: str | Path, *, options: TargetSubtitleOptions) -> str:
    opts = options.normalized()
    width = opts.video_width
    height = opts.video_height
    bottom_margin = opts.margin_vertical
    top_margin = opts.margin_vertical
    ass_lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        _ass_style("TargetBottom", opts, alignment=2, margin_v=bottom_margin),
        _ass_style("TargetTop", opts, alignment=8, margin_v=top_margin),
        _ass_style("TargetOriginal", opts, alignment=5, margin_v=bottom_margin),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for line in lines:
        style = "TargetTop" if line.position == "top" else "TargetBottom"
        text = _escape_ass(line.text)
        if line.position == "same_as_original" and line.original_bbox:
            style = "TargetOriginal"
            x, y = _ass_original_center(line.original_bbox, opts)
            text = f"{{\\an5\\pos({x},{y})}}{text}"
        ass_lines.append(
            f"Dialogue: 0,{ms_to_ass_time(_sec_to_ms(line.start_time))},{ms_to_ass_time(_sec_to_ms(line.end_time))},"
            f"{style},,0,0,0,,{text}"
        )
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(ass_lines), encoding="utf-8-sig")
    return str(output)


def format_target_subtitle_text(text: str, options: TargetSubtitleOptions) -> str:
    opts = options.normalized()
    cleaned = _clean_text(text)
    if not cleaned:
        return ""
    if opts.max_lines <= 1:
        return _limit_single_line(cleaned, opts.max_chars_per_line)
    wrapped = wrap(cleaned, width=opts.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    if len(wrapped) <= opts.max_lines and all(len(line) <= opts.max_chars_per_line for line in wrapped):
        return "\n".join(wrapped)
    balanced = _balance_two_lines(cleaned, opts.max_chars_per_line)
    if len(balanced) <= opts.max_lines and all(len(line) <= opts.max_chars_per_line for line in balanced):
        return "\n".join(balanced)
    limited = _limit_words(cleaned, opts.max_lines * opts.max_chars_per_line)
    wrapped = wrap(limited, width=opts.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    return "\n".join(wrapped[: opts.max_lines])


def _position_blocked(position: str, regions: list[dict[str, Any]], options: TargetSubtitleOptions) -> bool:
    opts = options.normalized()
    if not regions:
        return False
    for region in regions:
        explicit = str(region.get("region") or "").lower()
        bbox = region.get("bbox") or {}
        center_y = int(bbox.get("y", 0)) + int(bbox.get("h", 0)) / 2
        if position == "bottom" and (explicit == "bottom" or center_y >= opts.video_height * 0.58):
            return True
        if position == "top" and (explicit == "top" or center_y <= opts.video_height * 0.28):
            return True
    return False


def _regions_for_line(
    start: float,
    end: float,
    original_regions: list[dict[str, Any]],
    *,
    options: TargetSubtitleOptions,
) -> list[dict[str, Any]]:
    overlapping = [
        region
        for region in original_regions
        if _time_overlap(start, end, region["start_time"], region["end_time"])
    ]
    if overlapping or options.normalized().position != "same_as_original":
        return overlapping

    nearby: list[tuple[float, dict[str, Any]]] = []
    for region in original_regions:
        if not _region_can_be_original_subtitle(region, options):
            continue
        gap = _time_gap(
            start,
            end,
            _safe_float(region.get("start_time"), 0.0),
            _safe_float(region.get("end_time"), 0.0),
        )
        if gap <= _ORIGINAL_SUBTITLE_NEARBY_TOLERANCE_SECONDS:
            nearby.append((gap, region))
    nearby.sort(key=lambda item: item[0])
    return [region for _gap, region in nearby[:3]]


def _best_original_subtitle_bbox(
    regions: list[dict[str, Any]],
    options: TargetSubtitleOptions,
    *,
    start_time: float,
    end_time: float,
) -> dict[str, int] | None:
    opts = options.normalized()
    if regions and not any("_subtitle_lane_score" in region for region in regions):
        regions = _annotate_subtitle_lanes(regions, opts)
    best: dict[str, int] | None = None
    best_score = float("-inf")
    for region in regions:
        bbox = _normalized_bbox(region.get("bbox") or {})
        if bbox is None or not _is_original_subtitle_bbox(region, bbox, opts):
            continue
        score = _original_subtitle_bbox_score(region, bbox, opts, start_time=start_time, end_time=end_time)
        if score > best_score:
            best = bbox
            best_score = score
    if best is not None:
        return best
    return None


def _region_can_be_original_subtitle(region: dict[str, Any], options: TargetSubtitleOptions) -> bool:
    bbox = _normalized_bbox(region.get("bbox") or {})
    return bool(bbox is not None and _is_original_subtitle_bbox(region, bbox, options.normalized()))


def _is_original_subtitle_bbox(region: dict[str, Any], bbox: dict[str, int], options: TargetSubtitleOptions) -> bool:
    explicit = str(region.get("region") or "").strip().lower()
    if explicit.startswith(("watermark", "logo")) or explicit in {"side_overlay", "side", "title", "top"}:
        return False
    text = str(region.get("text") or "").strip()
    frame_count = int(_safe_float(region.get("frame_count"), 0.0)) if "frame_count" in region else 0
    lane_score = _safe_float(region.get("_subtitle_lane_score"), 0.0)
    if not _is_inside_reliable_subtitle_lane(region, bbox, options):
        return False
    if not text and "frame_count" in region and frame_count <= 1 and lane_score < _EMPTY_VISUAL_SUBTITLE_MIN_LANE_COUNT:
        return False
    width = max(1.0, float(options.video_width or 1))
    height = max(1.0, float(options.video_height or 1))
    box_w = float(bbox["w"])
    box_h = float(bbox["h"])
    if box_w <= 4 or box_h <= 4:
        return False
    width_ratio = box_w / width
    height_ratio = box_h / height
    center_x_ratio = (float(bbox["x"]) + box_w / 2.0) / width
    center_y_ratio = (float(bbox["y"]) + box_h / 2.0) / height
    if width_ratio < 0.06 or width_ratio > 0.94:
        return False
    if height_ratio < 0.006 or height_ratio > 0.22:
        return False
    aspect_ratio = box_w / max(1.0, box_h)
    if aspect_ratio < 1.18:
        return False
    if center_x_ratio < 0.05 or center_x_ratio > 0.95:
        return False
    if center_y_ratio < 0.30:
        return False
    bottom_edge_limit = 0.985 if any(token in explicit for token in ("subtitle", "caption", "bottom", "sub")) else 0.94
    if center_y_ratio > bottom_edge_limit:
        return False
    return True


def _is_geometric_original_subtitle_bbox(
    region: dict[str, Any], bbox: dict[str, int], options: TargetSubtitleOptions
) -> bool:
    explicit = str(region.get("region") or "").strip().lower()
    if explicit.startswith(("watermark", "logo")) or explicit in {"side_overlay", "side", "title", "top"}:
        return False
    width = max(1.0, float(options.video_width or 1))
    height = max(1.0, float(options.video_height or 1))
    box_w = float(bbox["w"])
    box_h = float(bbox["h"])
    if box_w <= 4 or box_h <= 4:
        return False
    width_ratio = box_w / width
    height_ratio = box_h / height
    center_x_ratio = (float(bbox["x"]) + box_w / 2.0) / width
    center_y_ratio = (float(bbox["y"]) + box_h / 2.0) / height
    if width_ratio < 0.06 or width_ratio > 0.94:
        return False
    if height_ratio < 0.006 or height_ratio > 0.22:
        return False
    if center_x_ratio < 0.05 or center_x_ratio > 0.95:
        return False
    if center_y_ratio < 0.30:
        return False
    bottom_edge_limit = 0.985 if any(token in explicit for token in ("subtitle", "caption", "bottom", "sub")) else 0.94
    return center_y_ratio <= bottom_edge_limit


def _is_inside_reliable_subtitle_lane(
    region: dict[str, Any], bbox: dict[str, int], options: TargetSubtitleOptions
) -> bool:
    center = region.get("_subtitle_reliable_lane_center")
    if center is None:
        return True
    height = max(1.0, float(options.video_height or 1))
    box_h = max(1.0, float(bbox["h"]))
    center_y = float(bbox["y"]) + box_h / 2.0
    tolerance = _safe_float(region.get("_subtitle_reliable_lane_tolerance"), max(48.0, box_h * 1.45))
    tolerance = max(tolerance, min(height * 0.085, box_h * 1.55 + 18.0))
    delta = center_y - _safe_float(center, center_y)
    upper_tolerance = max(18.0, min(30.0, tolerance * 0.45))
    lower_tolerance = max(36.0, min(height * 0.09, tolerance))
    return -upper_tolerance <= delta <= lower_tolerance


def _original_subtitle_bbox_score(
    region: dict[str, Any],
    bbox: dict[str, int],
    options: TargetSubtitleOptions,
    *,
    start_time: float,
    end_time: float,
) -> float:
    explicit = str(region.get("region") or "").strip().lower()
    score = 0.0
    text = str(region.get("text") or "").strip()
    confidence = _safe_float(region.get("confidence"), 0.0)
    if any(token in explicit for token in ("subtitle", "caption", "sub")):
        score += 80.0
    elif "bottom" in explicit:
        score += 60.0
    elif explicit in {"", "body"}:
        if text and confidence >= 85.0:
            score += 88.0
        else:
            score += 68.0 if text else 18.0
    width = max(1.0, float(options.video_width or 1))
    height = max(1.0, float(options.video_height or 1))
    box_w = float(bbox["w"])
    box_h = float(bbox["h"])
    center_y_ratio = (float(bbox["y"]) + box_h / 2.0) / height
    width_ratio = box_w / width
    height_ratio = box_h / height
    score += max(0.0, 22.0 - abs(center_y_ratio - 0.72) * 55.0)
    score += max(0.0, 16.0 - abs(width_ratio - 0.55) * 18.0)
    if width_ratio >= 0.24:
        score += 10.0
    elif width_ratio < 0.14:
        score -= 10.0
    elif width_ratio < 0.18:
        score -= 6.0
    if 0.018 <= height_ratio <= 0.10:
        score += 12.0
    track_duration = max(
        0.0,
        _safe_float(region.get("end_time"), end_time) - _safe_float(region.get("start_time"), start_time),
    )
    score += min(10.0, track_duration * 2.5)
    if track_duration < 1.0 and width_ratio < 0.20:
        score -= 4.0
    overlap = _time_overlap_seconds(
        start_time,
        end_time,
        _safe_float(region.get("start_time"), start_time),
        _safe_float(region.get("end_time"), end_time),
    )
    score += min(12.0, overlap * 8.0)
    score += min(8.0, confidence / 12.5)
    if text:
        score += min(10.0, confidence / 18.0)
    score += min(28.0, _safe_float(region.get("_subtitle_lane_score"), 0.0) * 3.5)
    if bool(region.get("_subtitle_lane_stable")):
        score += 28.0
    if not text and int(_safe_float(region.get("frame_count"), 0.0)) == 1:
        score -= 18.0
    return score


def _annotate_subtitle_lanes(
    regions: list[dict[str, Any]], options: TargetSubtitleOptions
) -> list[dict[str, Any]]:
    opts = options.normalized()
    if not regions:
        return []
    lane_counts: dict[int, int] = {}
    lane_durations: dict[int, float] = {}
    lane_centers: dict[int, list[float]] = {}
    lane_heights: dict[int, list[float]] = {}
    prepared: list[tuple[dict[str, Any], dict[str, int] | None, int | None]] = []
    bucket_size = max(24.0, min(80.0, opts.video_height * 0.035))
    for region in regions:
        item = dict(region)
        bbox = _normalized_bbox(item.get("bbox") or {})
        lane_key: int | None = None
        if bbox is not None and _is_geometric_original_subtitle_bbox(item, bbox, opts):
            center_y = float(bbox["y"]) + float(bbox["h"]) / 2.0
            lane_key = int(round(center_y / bucket_size))
            lane_counts[lane_key] = lane_counts.get(lane_key, 0) + 1
            duration = max(
                0.1,
                _safe_float(item.get("end_time"), 0.0) - _safe_float(item.get("start_time"), 0.0),
            )
            lane_durations[lane_key] = lane_durations.get(lane_key, 0.0) + duration
            lane_centers.setdefault(lane_key, []).append(center_y)
            lane_heights.setdefault(lane_key, []).append(float(bbox["h"]))
        prepared.append((item, bbox, lane_key))
    reliable_lane_key = _reliable_subtitle_lane_key(lane_counts, lane_durations)
    reliable_lane_center: float | None = None
    reliable_lane_tolerance: float | None = None
    if reliable_lane_key is not None:
        centers = lane_centers.get(reliable_lane_key, [])
        heights = lane_heights.get(reliable_lane_key, [])
        if centers and heights:
            reliable_lane_center = _median(centers)
            median_height = _median(heights)
            reliable_lane_tolerance = max(42.0, min(88.0, median_height * 1.10 + bucket_size * 0.20))
    annotated: list[dict[str, Any]] = []
    for item, _bbox, lane_key in prepared:
        if lane_key is not None:
            item["_subtitle_lane_score"] = lane_counts.get(lane_key, 0)
            item["_subtitle_lane_duration"] = round(lane_durations.get(lane_key, 0.0), 3)
            item["_subtitle_lane_stable"] = bool(lane_key == reliable_lane_key)
        if reliable_lane_center is not None and reliable_lane_tolerance is not None:
            item["_subtitle_reliable_lane_center"] = reliable_lane_center
            item["_subtitle_reliable_lane_tolerance"] = reliable_lane_tolerance
        annotated.append(item)
    return annotated


def _reliable_subtitle_lane_key(lane_counts: dict[int, int], lane_durations: dict[int, float]) -> int | None:
    candidates: list[tuple[float, int, int]] = []
    for key, count in lane_counts.items():
        duration = lane_durations.get(key, 0.0)
        if count < 3 and duration < 3.0:
            continue
        candidates.append((duration + count * 0.75, count, key))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _normalized_bbox(bbox: dict[str, Any]) -> dict[str, int] | None:
    candidate = {
        "x": int(_safe_float(bbox.get("x"), 0)),
        "y": int(_safe_float(bbox.get("y"), 0)),
        "w": int(_safe_float(bbox.get("w", bbox.get("width")), 0)),
        "h": int(_safe_float(bbox.get("h", bbox.get("height")), 0)),
    }
    if candidate["w"] <= 0 or candidate["h"] <= 0:
        return None
    return candidate


def _ass_original_center(bbox: dict[str, int], options: TargetSubtitleOptions) -> tuple[int, int]:
    opts = options.normalized()
    x = int(round(_safe_float(bbox.get("x"), 0.0) + _safe_float(bbox.get("w"), 0.0) / 2.0))
    y = int(round(_safe_float(bbox.get("y"), 0.0) + _safe_float(bbox.get("h"), 0.0) / 2.0))
    min_x = max(0, min(opts.video_width // 2, opts.margin_horizontal))
    max_x = max(min_x + 1, opts.video_width - min_x)
    vertical_guard = max(18, int(round(opts.font_size * 0.75)))
    min_y = max(0, min(opts.video_height // 2, vertical_guard))
    max_y = max(min_y + 1, opts.video_height - min_y)
    return max(min_x, min(max_x, x)), max(min_y, min(max_y, y))


def _time_gap(start: float, end: float, other_start: float, other_end: float) -> float:
    if other_end <= other_start:
        other_end = other_start + 0.5
    if _time_overlap(start, end, other_start, other_end):
        return 0.0
    if end <= other_start:
        return max(0.0, other_start - end)
    return max(0.0, start - other_end)


def _time_overlap_seconds(start: float, end: float, other_start: float, other_end: float) -> float:
    if other_end <= other_start:
        other_end = other_start + 0.5
    return max(0.0, min(end, other_end) - max(start, other_start))


def _ass_style(name: str, options: TargetSubtitleOptions, *, alignment: int, margin_v: int) -> str:
    opts = options.normalized()
    return (
        f"Style: {name},{opts.font_name},{opts.font_size},&H00FFFFFF,&H000000FF,&H00000000,&H7A000000,"
        f"-1,0,0,0,100,100,0,0,1,{opts.outline:.1f},{opts.shadow:.1f},"
        f"{alignment},{opts.margin_horizontal},{opts.margin_horizontal},{margin_v},1"
    )


def _subtitle_overflow(text: str, options: TargetSubtitleOptions) -> bool:
    opts = options.normalized()
    lines = text.splitlines() or [text]
    return len(lines) > opts.max_lines or any(len(line) > opts.max_chars_per_line for line in lines)


def _time_overlap(start: float, end: float, other_start: float, other_end: float) -> bool:
    if other_end <= other_start:
        other_end = other_start + 0.5
    return max(start, other_start) < min(end, other_end)


def _sec_to_ms(value: float) -> int:
    return int(round(max(0.0, float(value or 0.0)) * 1000))


def _clean_text(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\ufeff", " ")).strip()


def _escape_ass(text: str) -> str:
    return text.replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _balance_two_lines(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if len(words) <= 1:
        return [text]
    best_index = 1
    best_score = 10**9
    for index in range(1, len(words)):
        left = " ".join(words[:index])
        right = " ".join(words[index:])
        overflow = max(0, len(left) - max_chars) + max(0, len(right) - max_chars)
        score = abs(len(left) - len(right)) + overflow * 100
        if score < best_score:
            best_index = index
            best_score = score
    return [" ".join(words[:best_index]), " ".join(words[best_index:])]


def _limit_single_line(text: str, max_chars: int) -> str:
    return _limit_words(text, max_chars)


def _limit_words(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    words = text.split()
    kept: list[str] = []
    for word in words:
        candidate = " ".join([*kept, word]).strip()
        if len(candidate) > max_chars:
            break
        kept.append(word)
    return " ".join(kept).strip() or text[:max_chars].strip()


def _log(on_log: LogCallback | None, message: str) -> None:
    if on_log:
        on_log(message)
