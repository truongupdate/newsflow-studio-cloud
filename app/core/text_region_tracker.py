from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median
from typing import Any

from app.core.ocr_text_detector import TextBBox, TextDetection, classify_region, union_bbox

LogCallback = Callable[[str], None]
_VISUAL_SUBTITLE_MAX_TRACK_SECONDS = 2.4


@dataclass(slots=True)
class TextRegionTrackerConfig:
    min_duration: float = 0.5
    max_gap: float = 1.25
    bbox_merge_threshold: float = 0.35
    padding: int = 12
    bbox_mode: str = "average"

    def normalized(self) -> TextRegionTrackerConfig:
        return TextRegionTrackerConfig(
            min_duration=max(0.0, float(self.min_duration or 0.0)),
            max_gap=max(0.1, float(self.max_gap or 1.25)),
            bbox_merge_threshold=max(0.0, min(1.0, float(self.bbox_merge_threshold or 0.35))),
            padding=max(8, min(36, int(self.padding or 12))),
            bbox_mode="union" if str(self.bbox_mode).strip().lower() == "union" else "average",
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class TextRegionTimelineEntry:
    id: str
    start_time: float
    end_time: float
    bbox: TextBBox
    confidence: float
    text: str = ""
    region: str = "body"
    frame_count: int = 0
    bbox_union: TextBBox | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "bbox": self.bbox.to_dict(),
            "confidence": round(float(self.confidence), 3),
            "text": self.text,
            "region": self.region,
            "frame_count": int(self.frame_count),
        }
        if self.bbox_union is not None:
            data["bbox_union"] = self.bbox_union.to_dict()
        return data


@dataclass(slots=True)
class TextRegionTimelineResult:
    input_ocr_json: str = ""
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    config: TextRegionTrackerConfig = field(default_factory=TextRegionTrackerConfig)
    source_detection_count: int = 0
    timeline_count: int = 0
    timeline: list[TextRegionTimelineEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    json_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_ocr_json": self.input_ocr_json,
            "generated_at": self.generated_at,
            "config": self.config.to_dict(),
            "source_detection_count": self.source_detection_count,
            "timeline_count": self.timeline_count,
            "warnings": list(self.warnings),
            "timeline": [item.to_dict() for item in self.timeline],
            "json_path": self.json_path,
        }


class TextRegionTracker:
    def __init__(self, config: TextRegionTrackerConfig | None = None):
        self.config = (config or TextRegionTrackerConfig()).normalized()

    def build_timeline(
        self,
        detections: list[TextDetection | dict[str, Any]],
        *,
        sample_interval: float | None = None,
        canvas_width: int = 0,
        canvas_height: int = 0,
        input_ocr_json: str = "",
        output_json_path: str | Path | None = None,
        on_log: LogCallback | None = None,
    ) -> TextRegionTimelineResult:
        normalized_detections = [_coerce_detection(item) for item in detections]
        normalized_detections = [item for item in normalized_detections if item is not None]
        normalized_detections.sort(key=lambda item: (item.timestamp, item.region, item.bbox.y, item.bbox.x))

        result = TextRegionTimelineResult(
            input_ocr_json=str(input_ocr_json or ""),
            config=self.config,
            source_detection_count=len(normalized_detections),
        )
        if not normalized_detections:
            result.warnings.append("Không có bbox OCR để tạo timeline vùng chữ.")
            self._save_if_requested(result, output_json_path)
            self._log(on_log, "Text timeline: không có bbox OCR để gom timeline.")
            return result

        if canvas_height > 0:
            for detection in normalized_detections:
                if detection.region not in {"", "body"}:
                    continue
                detection.region = classify_region(detection.bbox, canvas_height=canvas_height)

        active: list[_Track] = []
        closed: list[_Track] = []
        for detection in normalized_detections:
            still_active: list[_Track] = []
            for track in active:
                track_age = float(detection.timestamp) - float(track.detections[0].timestamp)
                subtitle_track_expired = track.region == "subtitle" and track_age > _VISUAL_SUBTITLE_MAX_TRACK_SECONDS
                if not subtitle_track_expired and detection.timestamp - track.last_timestamp <= self.config.max_gap:
                    still_active.append(track)
                else:
                    closed.append(track)
            active = still_active

            best_track: _Track | None = None
            best_score = 0.0
            for track in active:
                if track.region != detection.region:
                    continue
                if not _track_text_compatible(track, detection):
                    continue
                score = bbox_similarity(track.last_bbox, detection.bbox)
                if score > best_score:
                    best_score = score
                    best_track = track
            if best_track is not None and best_score >= self.config.bbox_merge_threshold:
                best_track.add(detection)
            else:
                active.append(_Track(detection))
        closed.extend(active)

        interval = _resolve_sample_interval(
            normalized_detections, sample_interval=sample_interval, default=self.config.max_gap
        )
        entries = [
            entry
            for index, track in enumerate(closed, start=1)
            if (
                entry := _track_to_entry(
                    track,
                    index=index,
                    config=self.config,
                    sample_interval=interval,
                    canvas_width=canvas_width,
                    canvas_height=canvas_height,
                )
            )
            is not None
        ]
        entries.sort(key=lambda item: (item.start_time, item.region, item.bbox.y, item.bbox.x))
        for index, entry in enumerate(entries, start=1):
            entry.id = f"region_{index:04d}"

        result.timeline = entries
        result.timeline_count = len(entries)
        self._save_if_requested(result, output_json_path)
        self._log(
            on_log,
            f"Text timeline: đã tạo {result.timeline_count} vùng chữ theo timeline từ {result.source_detection_count} bbox OCR.",
        )
        return result

    def build_timeline_from_ocr_json(
        self,
        input_json_path: str | Path,
        *,
        output_json_path: str | Path | None = None,
        on_log: LogCallback | None = None,
    ) -> TextRegionTimelineResult:
        source = Path(input_json_path)
        data = json.loads(source.read_text(encoding="utf-8"))
        detections = list(data.get("detections") or [])
        result = self.build_timeline(
            detections,
            sample_interval=_safe_float(data.get("sample_interval")),
            input_ocr_json=str(source),
            output_json_path=output_json_path,
            on_log=on_log,
        )
        return result

    def _save_if_requested(self, result: TextRegionTimelineResult, output_json_path: str | Path | None) -> None:
        if not output_json_path:
            return
        output = Path(output_json_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        result.json_path = str(output)
        output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


@dataclass(slots=True)
class _Track:
    detections: list[TextDetection]
    region: str
    last_timestamp: float
    last_bbox: TextBBox

    def __init__(self, detection: TextDetection):
        self.detections = [detection]
        self.region = detection.region
        self.last_timestamp = float(detection.timestamp)
        self.last_bbox = detection.bbox

    def add(self, detection: TextDetection) -> None:
        self.detections.append(detection)
        self.last_timestamp = float(detection.timestamp)
        self.last_bbox = detection.bbox


def bbox_similarity(left: TextBBox, right: TextBBox) -> float:
    iou = bbox_iou(left, right)
    left_center = (left.x + left.w / 2, left.y + left.h / 2)
    right_center = (right.x + right.w / 2, right.y + right.h / 2)
    distance = ((left_center[0] - right_center[0]) ** 2 + (left_center[1] - right_center[1]) ** 2) ** 0.5
    diagonal = max(1.0, ((max(left.w, right.w) ** 2) + (max(left.h, right.h) ** 2)) ** 0.5)
    center_score = max(0.0, 1.0 - distance / (diagonal * 2.0))
    left_area = max(1, left.w * left.h)
    right_area = max(1, right.w * right.h)
    size_score = min(left_area, right_area) / max(left_area, right_area)
    return max(iou, center_score * size_score)


def bbox_iou(left: TextBBox, right: TextBBox) -> float:
    x1 = max(left.x, right.x)
    y1 = max(left.y, right.y)
    x2 = min(left.x + left.w, right.x + right.w)
    y2 = min(left.y + left.h, right.y + right.h)
    intersection = max(0, x2 - x1) * max(0, y2 - y1)
    if intersection <= 0:
        return 0.0
    left_area = max(1, left.w * left.h)
    right_area = max(1, right.w * right.h)
    return intersection / max(1, left_area + right_area - intersection)


def _track_to_entry(
    track: _Track,
    *,
    index: int,
    config: TextRegionTrackerConfig,
    sample_interval: float,
    canvas_width: int,
    canvas_height: int,
) -> TextRegionTimelineEntry | None:
    detections = sorted(track.detections, key=lambda item: item.timestamp)
    source_names = {str(item.source or "") for item in detections}
    needs_lead_in = bool(source_names & {"rapidocr_onnxruntime", "visual", "visual_frame_text"})
    start_time = float(detections[0].timestamp)
    if needs_lead_in:
        start_time = max(0.0, start_time - max(0.1, min(config.max_gap, sample_interval)))
    end_time = float(detections[-1].timestamp) + max(0.1, min(config.max_gap, sample_interval))
    if end_time - start_time < config.min_duration:
        return None
    union = detections[0].bbox
    for detection in detections[1:]:
        union = union_bbox(union, detection.bbox)
    average = _average_bbox([item.bbox for item in detections])
    base = average if track.region == "subtitle" else (union if config.bbox_mode == "union" else average)
    # OCR boxes are already expanded per frame. For subtitle tracks, adding a
    # second large padding creates oversized masks over faces; keep this tight
    # while still covering glyph outlines/shadows.
    padding = _track_padding(
        track.region,
        base,
        config=config,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    subtitle_like = _is_subtitle_like_band(
        track.region,
        base,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    if subtitle_like:
        pad_x = max(6, min(18, int(round(padding * 0.9))))
        pad_top = max(3, min(8, int(round(padding * 0.45))))
        pad_bottom = max(pad_top + 2, min(14, int(round(padding * 1.05))))
        bbox = _pad_bbox_asymmetric(
            base,
            padding_x=pad_x,
            padding_top=pad_top,
            padding_bottom=pad_bottom,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        union_padded = _pad_bbox_asymmetric(
            union,
            padding_x=pad_x,
            padding_top=pad_top,
            padding_bottom=pad_bottom,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
    else:
        bbox = _pad_bbox(base, padding=padding, canvas_width=canvas_width, canvas_height=canvas_height)
        union_padded = _pad_bbox(union, padding=padding, canvas_width=canvas_width, canvas_height=canvas_height)
    motion_padding = _single_sample_motion_padding(
        track.region,
        base,
        frame_count=len(detections),
        sample_interval=sample_interval,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    if motion_padding > 0:
        if subtitle_like:
            bbox = _pad_bbox_asymmetric(
                bbox,
                padding_x=min(32, max(6, motion_padding // 4)),
                padding_top=max(0, motion_padding // 5),
                padding_bottom=max(0, motion_padding // 2),
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
            union_padded = _pad_bbox_asymmetric(
                union_padded,
                padding_x=min(32, max(6, motion_padding // 4)),
                padding_top=max(0, motion_padding // 5),
                padding_bottom=max(0, motion_padding // 2),
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
        else:
            bbox = _pad_bbox_directional(
                bbox,
                padding_x=min(48, motion_padding // 3),
                padding_y=motion_padding,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
            union_padded = _pad_bbox_directional(
                union_padded,
                padding_x=min(48, motion_padding // 3),
                padding_y=motion_padding,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            )
    confidence = sum(float(item.confidence) for item in detections) / max(1, len(detections))
    return TextRegionTimelineEntry(
        id=f"region_{index:04d}",
        start_time=start_time,
        end_time=end_time,
        bbox=bbox,
        bbox_union=union_padded,
        confidence=confidence,
        text=_join_texts(detections),
        region=track.region,
        frame_count=len(detections),
    )


def _average_bbox(boxes: list[TextBBox]) -> TextBBox:
    count = max(1, len(boxes))
    return TextBBox(
        x=round(sum(item.x for item in boxes) / count),
        y=round(sum(item.y for item in boxes) / count),
        w=max(1, round(sum(item.w for item in boxes) / count)),
        h=max(1, round(sum(item.h for item in boxes) / count)),
    )


def _track_padding(
    region: str,
    box: TextBBox,
    *,
    config: TextRegionTrackerConfig,
    canvas_width: int,
    canvas_height: int,
) -> int:
    subtitle_like = _is_subtitle_like_band(
        region,
        box,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )
    padding = (
        min(config.padding, 10)
        if subtitle_like
        else (min(config.padding, 18) if region == "subtitle" else config.padding)
    )
    if canvas_width <= 0 or canvas_height <= 0:
        return padding
    width_ratio = float(box.w) / max(1.0, float(canvas_width))
    height_ratio = float(box.h) / max(1.0, float(canvas_height))
    if not subtitle_like:
        if region == "subtitle" and (height_ratio >= 0.13 or (width_ratio >= 0.45 and height_ratio >= 0.09)):
            return max(padding, min(48, int(round(config.padding * 2.2))))
        return padding
    if height_ratio >= 0.085 or (width_ratio >= 0.42 and height_ratio >= 0.06):
        return max(6, min(10, int(round(config.padding * 0.8))))
    return max(6, min(10, padding))


def _single_sample_motion_padding(
    region: str,
    box: TextBBox,
    *,
    frame_count: int,
    sample_interval: float,
    canvas_width: int,
    canvas_height: int,
) -> int:
    if frame_count != 1 or region not in {"subtitle", "title"} or canvas_width <= 0 or canvas_height <= 0:
        return 0
    width_ratio = float(box.w) / max(1.0, float(canvas_width))
    height_ratio = float(box.h) / max(1.0, float(canvas_height))
    center_y_ratio = (float(box.y) + float(box.h) / 2.0) / max(1.0, float(canvas_height))
    if region == "subtitle" and center_y_ratio >= 0.78:
        return 0
    if height_ratio < 0.13 and not (width_ratio >= 0.35 and height_ratio >= 0.10):
        return 0
    interval = max(0.1, float(sample_interval or 0.0))
    return int(round(max(80.0, min(canvas_height * 0.24, interval * canvas_height * 0.22))))


def _is_subtitle_like_band(
    region: str,
    box: TextBBox,
    *,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    if canvas_width <= 0 or canvas_height <= 0:
        return region == "subtitle"
    if region not in {"subtitle", "body", "bottom"}:
        return False
    width_ratio = float(box.w) / max(1.0, float(canvas_width))
    height_ratio = float(box.h) / max(1.0, float(canvas_height))
    center_y_ratio = (float(box.y) + float(box.h) / 2.0) / max(1.0, float(canvas_height))
    if width_ratio < 0.14 or width_ratio > 0.84:
        return False
    if height_ratio <= 0.0 or height_ratio > 0.09:
        return False
    return 0.44 <= center_y_ratio <= 0.84


def _pad_bbox(box: TextBBox, *, padding: int, canvas_width: int, canvas_height: int) -> TextBBox:
    pad = max(8, min(64, int(padding or 12)))
    left = max(0, int(box.x) - pad)
    top = max(0, int(box.y) - pad)
    right = int(box.x) + int(box.w) + pad
    bottom = int(box.y) + int(box.h) + pad
    if canvas_width > 0:
        right = min(canvas_width, right)
    if canvas_height > 0:
        bottom = min(canvas_height, bottom)
    return TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top))


def _pad_bbox_asymmetric(
    box: TextBBox,
    *,
    padding_x: int,
    padding_top: int,
    padding_bottom: int,
    canvas_width: int,
    canvas_height: int,
) -> TextBBox:
    pad_x = max(0, min(64, int(padding_x or 0)))
    pad_top = max(0, min(48, int(padding_top or 0)))
    pad_bottom = max(0, min(64, int(padding_bottom or 0)))
    left = max(0, int(box.x) - pad_x)
    top = max(0, int(box.y) - pad_top)
    right = int(box.x) + int(box.w) + pad_x
    bottom = int(box.y) + int(box.h) + pad_bottom
    if canvas_width > 0:
        right = min(canvas_width, right)
    if canvas_height > 0:
        bottom = min(canvas_height, bottom)
    return TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top))


def _pad_bbox_directional(
    box: TextBBox,
    *,
    padding_x: int,
    padding_y: int,
    canvas_width: int,
    canvas_height: int,
) -> TextBBox:
    pad_x = max(0, int(padding_x or 0))
    pad_y = max(0, int(padding_y or 0))
    left = max(0, int(box.x) - pad_x)
    top = max(0, int(box.y) - pad_y)
    right = int(box.x) + int(box.w) + pad_x
    bottom = int(box.y) + int(box.h) + pad_y
    if canvas_width > 0:
        right = min(canvas_width, right)
    if canvas_height > 0:
        bottom = min(canvas_height, bottom)
    return TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top))


def _join_texts(detections: list[TextDetection]) -> str:
    seen: set[str] = set()
    parts: list[str] = []
    for detection in detections:
        text = " ".join(str(detection.text or "").split())
        if not text or text in seen:
            continue
        seen.add(text)
        parts.append(text)
    return " | ".join(parts[:12])


def _track_text_compatible(track: _Track, detection: TextDetection) -> bool:
    if track.region != "subtitle":
        return True
    previous = str(track.detections[-1].text or "")
    current = str(detection.text or "")
    return _texts_compatible(previous, current)


def _texts_compatible(left: str, right: str) -> bool:
    left_key = _compact_text_key(left)
    right_key = _compact_text_key(right)
    if len(left_key) < 5 or len(right_key) < 5:
        return True
    if left_key in right_key or right_key in left_key:
        return True
    return SequenceMatcher(None, left_key, right_key).ratio() >= 0.58


def _compact_text_key(value: str) -> str:
    return "".join(char.lower() for char in str(value or "") if char.isalnum())


def _coerce_detection(item: TextDetection | dict[str, Any]) -> TextDetection | None:
    if isinstance(item, TextDetection):
        return item
    if not isinstance(item, dict):
        return None
    bbox_data = item.get("bbox") or {}
    try:
        bbox = TextBBox(
            x=int(float(bbox_data.get("x") or 0)),
            y=int(float(bbox_data.get("y") or 0)),
            w=int(float(bbox_data.get("w") or bbox_data.get("width") or 0)),
            h=int(float(bbox_data.get("h") or bbox_data.get("height") or 0)),
        )
        if bbox.w <= 0 or bbox.h <= 0:
            return None
        return TextDetection(
            timestamp=float(item.get("timestamp") or item.get("time") or 0.0),
            text=str(item.get("text") or ""),
            bbox=bbox,
            confidence=float(item.get("confidence") or 0.0),
            source=str(item.get("source") or "ocr"),
            region=str(item.get("region") or "body"),
            words=int(item.get("words") or 1),
        )
    except (TypeError, ValueError):
        return None


def _resolve_sample_interval(
    detections: list[TextDetection], *, sample_interval: float | None, default: float
) -> float:
    explicit = _safe_float(sample_interval)
    if explicit and explicit > 0:
        return explicit
    timestamps = sorted({round(float(item.timestamp), 3) for item in detections})
    gaps = [right - left for left, right in zip(timestamps, timestamps[1:], strict=False) if right > left]
    if gaps:
        return max(0.1, float(median(gaps)))
    return max(0.1, float(default or 1.0))


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
