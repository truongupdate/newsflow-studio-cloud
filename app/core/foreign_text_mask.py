from __future__ import annotations

import csv
import io
import shutil
import subprocess
import tempfile
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.core.frame_extractor import FrameExtractor
from app.core.media_probe import MediaProbe
from app.core.ocr_text_detector import OCRTextDetector, TextDetection, VisualTextRegionAdapter
from app.core.old_subtitle_cleaner import SubtitleCleanOptions

LogCallback = Callable[[str], None]

_WINDOWS_TESSERACT_CANDIDATES = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    r"C:\Users\Public\Tesseract-OCR\tesseract.exe",
)

_COMMON_OCR_LANGS = ("eng", "vie", "chi_sim", "chi_tra", "jpn", "kor", "tha", "ara", "rus")
_MAX_MERGED_TEXT_BOX_TIMESPAN_SECONDS = 3.0


@dataclass(slots=True)
class OCRTextBox:
    x: int
    y: int
    width: int
    height: int
    text: str
    confidence: float
    timestamp: float
    start_time: float = 0.0
    end_time: float = 0.0
    hits: int = 1


@dataclass(slots=True)
class ForeignTextMaskPlan:
    target_language: str
    engine: str = ""
    sampled_frames: int = 0
    detections: int = 0
    regions: list[SubtitleCleanOptions] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def found_regions(self) -> bool:
        return bool(self.regions)


class ForeignTextMaskDetector:
    def __init__(
        self,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        tesseract_path: str = "tesseract",
    ):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.tesseract_path = tesseract_path or "tesseract"
        self.frame_extractor = FrameExtractor(ffmpeg_path)
        self.media_probe = MediaProbe(ffprobe_path)

    def detect_for_video(
        self,
        video_path: str,
        *,
        target_language: str,
        blur_strength: int = 12,
        sample_count: int = 6,
        min_confidence: float = 45.0,
        on_log: LogCallback | None = None,
    ) -> ForeignTextMaskPlan:
        normalized_target = normalize_target_language(target_language)
        plan = ForeignTextMaskPlan(target_language=normalized_target or str(target_language or ""))
        tesseract = self._resolve_tesseract_path()
        visual_fallback_requested = not tesseract
        tesseract = tesseract or "__visual_text_region__"
        if not tesseract:
            plan.warnings.append("Không tìm thấy Tesseract OCR, dùng fallback che vùng cũ.")
            self._log(on_log, plan.warnings[-1])
            return plan
        plan.engine = tesseract
        try:
            info = self.media_probe.probe_video(video_path, require_audio=False)
        except Exception as exc:
            plan.warnings.append(f"Không đọc được metadata video để OCR: {exc}")
            self._log(on_log, plan.warnings[-1])
            return plan
        if not info.width or not info.height or info.duration <= 0:
            plan.warnings.append("Video không có kích thước/thời lượng hợp lệ để OCR.")
            self._log(on_log, plan.warnings[-1])
            return plan

        if visual_fallback_requested:
            plan.engine = ""
            plan.warnings.append(
                "KhÃng tìm thấy Tesseract OCR, dùng visual detector đề lấy bbox chữ; khÃng fallback che vùng đáy."
            )
            self._log(on_log, plan.warnings[-1])
            return self._detect_visual_regions(
                video_path,
                plan=plan,
                video_width=int(info.width or 0),
                video_height=int(info.height or 0),
                duration=float(info.duration or 0.0),
                blur_strength=blur_strength,
                sample_count=sample_count,
                min_confidence=min_confidence,
                on_log=on_log,
            )

        timestamps = _sample_timestamps(float(info.duration), max(1, int(sample_count)))
        if not timestamps:
            timestamps = [0.0]
        languages = self._available_ocr_languages(tesseract)
        boxes: list[OCRTextBox] = []
        with tempfile.TemporaryDirectory(prefix="foreign_text_mask_") as tmp_dir:
            workdir = Path(tmp_dir)
            for index, timestamp in enumerate(timestamps, 1):
                frame_path = workdir / f"frame_{index:03d}.png"
                try:
                    self.frame_extractor.extract_frame(video_path, str(frame_path), timestamp=timestamp)
                except Exception as exc:
                    self._log(on_log, f"OCR: không trích được frame tại {timestamp:.2f}s: {exc}")
                    continue
                frame_boxes = self._ocr_frame(
                    frame_path,
                    timestamp=timestamp,
                    tesseract_path=tesseract,
                    available_languages=languages,
                    min_confidence=min_confidence,
                )
                for item in frame_boxes:
                    if _is_foreign_text(item.text, normalized_target):
                        boxes.append(item)
            plan.sampled_frames = len(timestamps)
        plan.detections = len(boxes)
        merged = _merge_text_boxes(boxes, canvas_width=int(info.width or 0), canvas_height=int(info.height or 0))
        min_hits = 2 if len(timestamps) >= 4 else 1
        filtered = [item for item in merged if item.hits >= min_hits]
        plan.regions = _boxes_to_clean_regions(
            filtered,
            canvas_width=int(info.width or 0),
            canvas_height=int(info.height or 0),
            duration=float(info.duration or 0.0),
            blur_strength=blur_strength,
            time_padding_seconds=_mask_time_padding_seconds(_sample_interval_from_timestamps(timestamps)),
            limit=12,
        )
        if plan.regions:
            self._log(
                on_log,
                f"OCR: phát hiện {len(plan.regions)} vùng chữ khác ngôn ngữ đích "
                f"({target_language or normalized_target or 'auto'}).",
            )
        else:
            self._log(on_log, "OCR: không phát hiện vùng chữ lạ ổn định, giữ fallback che vùng cũ.")
        return plan

    def _detect_visual_regions(
        self,
        video_path: str,
        *,
        plan: ForeignTextMaskPlan,
        video_width: int,
        video_height: int,
        duration: float,
        blur_strength: int,
        sample_count: int,
        min_confidence: float,
        on_log: LogCallback | None,
    ) -> ForeignTextMaskPlan:
        adapter = VisualTextRegionAdapter()
        if not adapter.available():
            plan.warnings.append(
                "Visual detector khÃng sẵn sàng (thiá¿u Pillow/numpy), bỏ qua che chữ tự đứng."
            )
            self._log(on_log, plan.warnings[-1])
            return plan

        frame_budget = max(12, min(240, int(sample_count or 6) * 10))
        sample_interval = max(0.35, float(duration or 0.0) / max(1, frame_budget))
        detector = OCRTextDetector(
            ffmpeg_path=self.ffmpeg_path,
            ffprobe_path=self.ffprobe_path,
            adapter=adapter,
        )
        try:
            result = detector.detect_video_text(
                video_path,
                sample_interval=sample_interval,
                min_confidence=min_confidence,
                padding=16,
                bottom_priority=True,
                max_frames=frame_budget,
                on_log=on_log,
            )
        except Exception as exc:
            plan.warnings.append(f"Visual detector lỗi, bỏ qua che chữ tự đứng: {exc}")
            self._log(on_log, plan.warnings[-1])
            return plan

        plan.engine = result.engine
        plan.sampled_frames = result.frame_count
        plan.detections = result.text_region_count
        plan.warnings.extend(result.warnings)
        boxes = [
            _text_detection_to_box(item)
            for item in result.detections
            if _is_visual_mask_candidate(item, canvas_width=video_width, canvas_height=video_height)
        ]
        merged = _merge_text_boxes(boxes, canvas_width=video_width, canvas_height=video_height)
        min_hits = 2 if plan.sampled_frames >= 8 else 1
        filtered = [item for item in merged if item.hits >= min_hits]
        plan.regions = _boxes_to_clean_regions(
            filtered,
            canvas_width=video_width,
            canvas_height=video_height,
            duration=duration,
            blur_strength=blur_strength,
            time_padding_seconds=_mask_time_padding_seconds(sample_interval),
            limit=16,
        )
        plan.regions = _prefer_subtitle_lane_regions(
            plan.regions,
            canvas_width=video_width,
            canvas_height=video_height,
        )
        if plan.regions:
            self._log(
                on_log,
                f"Visual detector: phát hiển {len(plan.regions)} bbox chữ/watermark đề blur đúng vá‹ trí.",
            )
        else:
            self._log(on_log, "Visual detector: khÃng cà bbox chữ ổn đá‹nh, bỏ qua che tự đứng.")
        return plan

    def _resolve_tesseract_path(self) -> str:
        if Path(self.tesseract_path).exists():
            return str(Path(self.tesseract_path))
        resolved = shutil.which(self.tesseract_path)
        if resolved:
            return str(resolved)
        for candidate in _WINDOWS_TESSERACT_CANDIDATES:
            if Path(candidate).exists():
                return candidate
        return ""

    def _available_ocr_languages(self, tesseract_path: str) -> set[str]:
        try:
            completed = subprocess.run(
                [tesseract_path, "--list-langs"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=20,
            )
        except Exception:
            return set()
        if completed.returncode != 0:
            return set()
        lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
        return {line for line in lines if line.lower() != "list of available languages in"}

    def _ocr_frame(
        self,
        frame_path: Path,
        *,
        timestamp: float,
        tesseract_path: str,
        available_languages: set[str],
        min_confidence: float,
    ) -> list[OCRTextBox]:
        command = [
            tesseract_path,
            str(frame_path),
            "stdout",
            "--psm",
            "6",
            "tsv",
        ]
        selected_langs = [item for item in _COMMON_OCR_LANGS if item in available_languages]
        if selected_langs:
            command[3:3] = ["-l", "+".join(selected_langs)]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=45,
        )
        if completed.returncode != 0 and selected_langs:
            fallback_command = [tesseract_path, str(frame_path), "stdout", "--psm", "6", "tsv"]
            completed = subprocess.run(
                fallback_command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=45,
            )
        if completed.returncode != 0:
            return []
        return _parse_tesseract_tsv(completed.stdout or "", timestamp=timestamp, min_confidence=min_confidence)

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


def normalize_target_language(value: str | None) -> str:
    raw = str(value or "").strip().casefold()
    mapping = {
        "vi": "vi",
        "vietnamese": "vi",
        "tiếng việt": "vi",
        "tieng viet": "vi",
        "en": "en",
        "english": "en",
        "ja": "ja",
        "japanese": "ja",
        "jp": "ja",
        "ko": "ko",
        "korean": "ko",
        "zh": "zh",
        "chinese": "zh",
        "cn": "zh",
        "th": "th",
        "thai": "th",
        "ar": "ar",
        "arabic": "ar",
        "ru": "ru",
        "russian": "ru",
        "fr": "fr",
        "french": "fr",
        "es": "es",
        "spanish": "es",
        "de": "de",
        "german": "de",
        "id": "id",
        "indonesian": "id",
    }
    return mapping.get(raw, raw)


def _text_detection_to_box(detection: TextDetection) -> OCRTextBox:
    return OCRTextBox(
        x=int(detection.bbox.x),
        y=int(detection.bbox.y),
        width=int(detection.bbox.w),
        height=int(detection.bbox.h),
        text=str(detection.text or ""),
        confidence=float(detection.confidence or 0.0),
        timestamp=float(detection.timestamp or 0.0),
    )


def _is_visual_mask_candidate(detection: TextDetection, *, canvas_width: int, canvas_height: int) -> bool:
    if canvas_width <= 0 or canvas_height <= 0:
        return True
    bbox = detection.bbox
    width_ratio = max(0.0, float(bbox.w) / float(canvas_width))
    height_ratio = max(0.0, float(bbox.h) / float(canvas_height))
    area_ratio = width_ratio * height_ratio
    if bbox.w < 18 or bbox.h < 6:
        return False
    if width_ratio > 0.94 and height_ratio > 0.16:
        return False
    if area_ratio > 0.14:
        return False
    center_y = bbox.y + bbox.h * 0.5
    if getattr(detection, "source", "") == "visual" and center_y < canvas_height * 0.62:
        return False
    if center_y >= canvas_height * 0.50:
        return True
    return str(getattr(detection, "region", "") or "").lower() in {"top", "top_right", "watermark_right"}


def _parse_tesseract_tsv(tsv_text: str, *, timestamp: float, min_confidence: float) -> list[OCRTextBox]:
    reader = csv.DictReader(io.StringIO(tsv_text), delimiter="\t")
    boxes: list[OCRTextBox] = []
    for row in reader:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        try:
            confidence = float(row.get("conf") or -1)
        except (TypeError, ValueError):
            confidence = -1
        if confidence < min_confidence:
            continue
        try:
            x = int(float(row.get("left") or 0))
            y = int(float(row.get("top") or 0))
            width = int(float(row.get("width") or 0))
            height = int(float(row.get("height") or 0))
        except (TypeError, ValueError):
            continue
        if width <= 2 or height <= 2:
            continue
        boxes.append(
            OCRTextBox(
                x=x,
                y=y,
                width=width,
                height=height,
                text=text,
                confidence=confidence,
                timestamp=timestamp,
            )
        )
    return boxes


def _merge_text_boxes(boxes: list[OCRTextBox], *, canvas_width: int, canvas_height: int) -> list[OCRTextBox]:
    merged: list[OCRTextBox] = []
    for item in sorted(boxes, key=lambda value: (value.y, value.x)):
        expanded = _expand_box(item, canvas_width=canvas_width, canvas_height=canvas_height)
        found = None
        for current in merged:
            if _boxes_should_merge(current, expanded):
                found = current
                break
        if found is None:
            merged.append(expanded)
            continue
        left = min(found.x, expanded.x)
        top = min(found.y, expanded.y)
        right = max(found.x + found.width, expanded.x + expanded.width)
        bottom = max(found.y + found.height, expanded.y + expanded.height)
        found.x = left
        found.y = top
        found.width = right - left
        found.height = bottom - top
        found.text = f"{found.text} {expanded.text}".strip()
        found.confidence = max(found.confidence, expanded.confidence)
        found.start_time = min(_box_start_time(found), _box_start_time(expanded))
        found.end_time = max(_box_end_time(found), _box_end_time(expanded))
        found.timestamp = found.start_time
        found.hits += expanded.hits
    return merged


def _expand_box(box: OCRTextBox, *, canvas_width: int, canvas_height: int) -> OCRTextBox:
    pad_x = max(8, min(24, int(box.width * 0.08)))
    pad_y = max(5, min(14, int(box.height * 0.28)))
    left = max(0, box.x - pad_x)
    top = max(0, box.y - pad_y)
    right = min(canvas_width, box.x + box.width + pad_x) if canvas_width > 0 else box.x + box.width + pad_x
    bottom = min(canvas_height, box.y + box.height + pad_y) if canvas_height > 0 else box.y + box.height + pad_y
    return OCRTextBox(
        x=left,
        y=top,
        width=max(1, right - left),
        height=max(1, bottom - top),
        text=box.text,
        confidence=box.confidence,
        timestamp=box.timestamp,
        start_time=_box_start_time(box),
        end_time=_box_end_time(box),
        hits=box.hits,
    )

def _boxes_to_clean_regions(
    boxes: list[OCRTextBox],
    *,
    canvas_width: int,
    canvas_height: int,
    duration: float,
    blur_strength: int,
    time_padding_seconds: float,
    limit: int,
) -> list[SubtitleCleanOptions]:
    regions: list[SubtitleCleanOptions] = []
    safe_duration = max(0.0, float(duration or 0.0))
    pad_time = max(0.05, float(time_padding_seconds or 0.0))
    for item in boxes:
        if not _is_safe_mask_box(item, canvas_width=canvas_width, canvas_height=canvas_height):
            continue
        start = max(0.0, _box_start_time(item) - pad_time)
        end = _box_end_time(item) + pad_time
        if safe_duration > 0.0:
            end = min(safe_duration, end)
        if end <= start:
            end = min(safe_duration or (start + pad_time * 2.0), start + max(0.12, pad_time * 2.0))
        if end <= start:
            continue
        regions.append(
            SubtitleCleanOptions(
                x=item.x,
                y=item.y,
                width=item.width,
                height=item.height,
                blur_enabled=True,
                blur_strength=max(1, min(40, int(blur_strength or 12))),
                start_time=start,
                end_time=end,
            ).clamped(canvas_width, canvas_height)
        )
        if len(regions) >= max(1, int(limit or 1)):
            break
    return regions

def _is_safe_mask_box(box: OCRTextBox, *, canvas_width: int, canvas_height: int) -> bool:
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    if int(box.width or 0) < 18 or int(box.height or 0) < 6:
        return False
    if width <= 1 or height <= 1:
        return True
    width_ratio = float(box.width) / float(width)
    height_ratio = float(box.height) / float(height)
    area_ratio = width_ratio * height_ratio
    center_y_ratio = (float(box.y) + float(box.height) / 2.0) / float(height)
    if height_ratio > 0.20 or area_ratio > 0.11:
        return False
    subtitle_lane_wide_box = center_y_ratio <= 0.78 and width_ratio <= 0.92 and height_ratio <= 0.10 and area_ratio <= 0.09
    if width_ratio > 0.90 and height_ratio > 0.075 and not subtitle_lane_wide_box:
        return False
    if center_y_ratio < 0.50:
        return width_ratio <= 0.45 and height_ratio <= 0.14 and area_ratio <= 0.055
    if subtitle_lane_wide_box:
        return True
    return width_ratio <= 0.84 and height_ratio <= 0.18 and area_ratio <= 0.10

def _prefer_subtitle_lane_regions(
    regions: list[SubtitleCleanOptions],
    *,
    canvas_width: int,
    canvas_height: int,
) -> list[SubtitleCleanOptions]:
    if not regions or canvas_width <= 0 or canvas_height <= 0:
        return regions
    width = max(1, int(canvas_width or 0))
    height = max(1, int(canvas_height or 0))
    subtitle_lane = []
    for region in regions:
        center_y_ratio = (float(region.y) + float(region.height) / 2.0) / float(height)
        width_ratio = float(region.width) / float(width)
        height_ratio = float(region.height) / float(height)
        if 0.56 <= center_y_ratio <= 0.78 and width_ratio >= 0.25 and height_ratio <= 0.16:
            subtitle_lane.append(region)
    if not subtitle_lane:
        return regions
    filtered = [
        region
        for region in regions
        if (float(region.y) + float(region.height) / 2.0) / float(height) <= 0.80
    ]
    return filtered or regions

def _box_start_time(box: OCRTextBox) -> float:
    timestamp = max(0.0, float(box.timestamp or 0.0))
    start = max(0.0, float(box.start_time or 0.0))
    end = max(0.0, float(box.end_time or 0.0))
    if end > start:
        return min(start, timestamp, end)
    return timestamp

def _box_end_time(box: OCRTextBox) -> float:
    timestamp = max(0.0, float(box.timestamp or 0.0))
    start = max(0.0, float(box.start_time or 0.0))
    end = max(0.0, float(box.end_time or 0.0))
    if end > start:
        return max(start, timestamp, end)
    return timestamp

def _sample_interval_from_timestamps(timestamps: list[float]) -> float:
    ordered = sorted(float(value) for value in timestamps if float(value) >= 0.0)
    if len(ordered) < 2:
        return 0.6
    gaps = [right - left for left, right in zip(ordered, ordered[1:], strict=False) if right > left]
    if not gaps:
        return 0.6
    gaps.sort()
    return gaps[len(gaps) // 2]

def _mask_time_padding_seconds(sample_interval: float) -> float:
    return max(0.18, min(1.20, float(sample_interval or 0.0) * 0.65))


def _boxes_should_merge(left: OCRTextBox, right: OCRTextBox) -> bool:
    start = min(_box_start_time(left), _box_start_time(right))
    end = max(_box_end_time(left), _box_end_time(right))
    if end - start > _MAX_MERGED_TEXT_BOX_TIMESPAN_SECONDS:
        return False
    left_x2 = left.x + left.width
    left_y2 = left.y + left.height
    right_x2 = right.x + right.width
    right_y2 = right.y + right.height
    horizontal_gap = max(0, max(left.x, right.x) - min(left_x2, right_x2))
    vertical_gap = max(0, max(left.y, right.y) - min(left_y2, right_y2))
    overlap_width = max(0, min(left_x2, right_x2) - max(left.x, right.x))
    overlap_height = max(0, min(left_y2, right_y2) - max(left.y, right.y))
    if overlap_width > 0 and overlap_height > 0:
        return True
    return horizontal_gap <= 24 and vertical_gap <= 18


def _sample_timestamps(duration: float, sample_count: int) -> list[float]:
    total = max(float(duration or 0.0), 0.0)
    if total <= 0.01:
        return [0.0]
    if sample_count <= 1:
        return [max(0.0, min(total - 0.05, total * 0.5))]
    start = min(total * 0.08, 8.0)
    end = max(start, total - min(total * 0.08, 8.0))
    if end <= start:
        return [max(0.0, min(total - 0.05, total * 0.5))]
    step = (end - start) / max(sample_count - 1, 1)
    values = [round(start + step * index, 3) for index in range(sample_count)]
    return [max(0.0, min(total - 0.05, value)) for value in values]


def _is_foreign_text(text: str, target_language: str) -> bool:
    normalized = normalize_target_language(target_language)
    letters = [char for char in text if _is_meaningful_char(char)]
    if not letters:
        return False
    allowed = _allowed_scripts_for_language(normalized)
    has_latin = False
    has_non_latin_foreign = False
    for char in letters:
        script = _char_script(char)
        if script == "latin":
            has_latin = True
            continue
        if script not in allowed:
            has_non_latin_foreign = True
            break
    if has_non_latin_foreign:
        return True
    if has_latin and normalized == "vi":
        return not _has_vietnamese_mark(text)
    return bool(has_latin and normalized not in {"", "en", "vi"})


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


def _is_meaningful_char(char: str) -> bool:
    if char.isspace():
        return False
    category = unicodedata.category(char)
    return category.startswith(("L", "N"))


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
    if 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F:
        return "arabic"
    if 0x0400 <= code <= 0x04FF or 0x0500 <= code <= 0x052F:
        return "cyrillic"
    return "other"
