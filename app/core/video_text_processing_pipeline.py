from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from statistics import median
from threading import Event
from typing import Any

from app.core.ocr_text_detector import OCRTextDetector, PaddleOCRAdapter, VisualTextRegionAdapter
from app.core.text_region_tracker import TextRegionTracker, TextRegionTrackerConfig
from app.core.text_remover import TextRemovalOptions, TimelineTextRemover

LogCallback = Callable[[str], None]
TEXT_PROCESSING_CACHE_VERSION = 27
AUTO_BOX_REGION_THRESHOLD = 120
REPLACEMENT_REQUIRED_REGIONS = {"subtitle", "bottom", "title", "side_overlay", "top", "body"}


@dataclass(slots=True)
class VideoTextProcessingOptions:
    enabled: bool = True
    sample_interval: float = 1.0
    min_confidence: float = 45.0
    max_frames: int = 0
    padding: int = 12
    min_duration: float = 0.45
    max_gap: float = 1.15
    bbox_merge_threshold: float = 0.32
    bbox_mode: str = "union"
    remove_mode: str = "blur"
    blur_strength: int = 22
    box_opacity: float = 1.0
    crf: int = 23
    preset: str = "ultrafast"
    reuse_cache: bool = True
    target_language: str = "vi"
    remove_watermarks: bool = False
    prefer_visual_detector: bool = True
    force_visual_detector: bool = False
    prefer_paddleocr_detector: bool = True
    scan_every_frame: bool = False
    ocr_parallelism: int = 0
    scan_replacement_windows: bool = True
    require_replacement: bool = False
    uncovered_action: str = "error"
    replacement_windows: list[dict[str, float]] = field(default_factory=list)
    verification_passes: int = 0
    verification_sample_interval: float = 0.5
    verification_min_confidence: float = 35.0
    render_removed_video: bool = True
    remove_visual_fallback_text: bool = True

    def normalized(self) -> VideoTextProcessingOptions:
        return VideoTextProcessingOptions(
            enabled=bool(self.enabled),
            sample_interval=max(0.2, min(5.0, float(self.sample_interval or 1.0))),
            min_confidence=max(
                0.0, min(100.0, float(self.min_confidence if self.min_confidence is not None else 45.0))
            ),
            max_frames=max(0, int(self.max_frames or 0)),
            padding=max(8, min(36, int(self.padding or 12))),
            min_duration=max(0.0, min(10.0, float(self.min_duration or 0.45))),
            max_gap=max(0.1, min(10.0, float(self.max_gap or 1.15))),
            bbox_merge_threshold=max(0.0, min(1.0, float(self.bbox_merge_threshold or 0.32))),
            bbox_mode="average" if str(self.bbox_mode or "").strip().lower() == "average" else "union",
            remove_mode=_normalize_remove_mode(self.remove_mode),
            blur_strength=max(1, min(60, int(self.blur_strength or 22))),
            box_opacity=max(0.0, min(1.0, float(self.box_opacity if self.box_opacity is not None else 0.94))),
            crf=max(12, min(35, int(self.crf or 23))),
            preset=str(self.preset or "ultrafast").strip() or "ultrafast",
            reuse_cache=bool(self.reuse_cache),
            target_language=str(self.target_language or "").strip() or "vi",
            remove_watermarks=bool(self.remove_watermarks),
            prefer_visual_detector=bool(self.prefer_visual_detector),
            force_visual_detector=bool(self.force_visual_detector),
            prefer_paddleocr_detector=bool(self.prefer_paddleocr_detector),
            scan_every_frame=bool(self.scan_every_frame),
            ocr_parallelism=max(0, min(8, int(self.ocr_parallelism or 0))),
            scan_replacement_windows=bool(self.scan_replacement_windows),
            require_replacement=bool(self.require_replacement),
            uncovered_action="skip" if str(self.uncovered_action or "").strip().lower() == "skip" else "error",
            replacement_windows=_normalize_replacement_windows(self.replacement_windows),
            verification_passes=max(0, min(2, int(self.verification_passes or 0))),
            verification_sample_interval=max(0.25, min(2.0, float(self.verification_sample_interval or 0.5))),
            verification_min_confidence=max(
                0.0,
                min(
                    100.0,
                    float(self.verification_min_confidence if self.verification_min_confidence is not None else 35.0),
                ),
            ),
            render_removed_video=bool(self.render_removed_video),
            remove_visual_fallback_text=bool(self.remove_visual_fallback_text),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class VideoTextProcessingResult:
    input_video: str
    output_dir: str
    cache_version: int = TEXT_PROCESSING_CACHE_VERSION
    options: dict[str, Any] = field(default_factory=dict)
    processed_video_path: str = ""
    ocr_json_path: str = ""
    text_region_timeline_json: str = ""
    text_removal_report_json: str = ""
    preview_video_path: str = ""
    detection_count: int = 0
    timeline_count: int = 0
    removed_region_count: int = 0
    uncovered_region_count: int = 0
    verification_pass_count: int = 0
    verification_remaining_count: int = 0
    deferred_removal: bool = False
    uncovered_regions_json_path: str = ""
    skipped: bool = False
    processed_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["processed_seconds"] = round(float(self.processed_seconds), 3)
        return data


class VideoTextProcessingPipeline:
    def __init__(
        self,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        detector: OCRTextDetector | None = None,
        remover: TimelineTextRemover | None = None,
    ):
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.detector = detector or OCRTextDetector(ffmpeg_path=self.ffmpeg_path, ffprobe_path=self.ffprobe_path)
        self.remover = remover or TimelineTextRemover(ffmpeg_path=self.ffmpeg_path, ffprobe_path=self.ffprobe_path)

    def process(
        self,
        input_video: str,
        output_dir: str | Path,
        *,
        options: VideoTextProcessingOptions | None = None,
        cancel_event: Event | None = None,
        on_log: LogCallback | None = None,
    ) -> VideoTextProcessingResult:
        opts = (options or VideoTextProcessingOptions()).normalized()
        scan_windows = opts.replacement_windows if opts.scan_replacement_windows and opts.replacement_windows else None
        scan_every_frame_overridden = bool(opts.scan_every_frame and scan_windows)
        if scan_every_frame_overridden:
            opts = replace(opts, scan_every_frame=False)
        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        result = VideoTextProcessingResult(input_video=str(input_video), output_dir=str(output_root))
        result.options = opts.to_dict()
        report_path = output_root / "video_text_processing_report.json"
        started = time.monotonic()
        if not opts.enabled:
            result.skipped = True
            result.warnings.append("Tắt xử lý chữ gốc.")
            self._save_report(result, report_path)
            return result

        ocr_json = output_root / "ocr_text_detections.json"
        timeline_json = output_root / "text_region_timeline.json"
        processed_video = output_root / "text_removed.mp4"
        text_removal_report = output_root / "text_removal_report.json"

        if opts.reuse_cache and _valid_file(timeline_json) and _cache_matches_options(report_path, opts, input_video):
            if not opts.render_removed_video:
                _discard_stale_intermediate_video(processed_video)
                result.processed_video_path = ""
                result.ocr_json_path = str(ocr_json if ocr_json.exists() else "")
                result.text_region_timeline_json = str(timeline_json)
                result.text_removal_report_json = str(text_removal_report)
                result.timeline_count = _timeline_count(timeline_json)
                result.removed_region_count = result.timeline_count
                result.deferred_removal = result.timeline_count > 0
                result.skipped = result.timeline_count <= 0
                text_removal_report.write_text(
                    json.dumps(
                        {
                            "input_video": str(input_video),
                            "output_video": "",
                            "timeline_json": str(timeline_json),
                            "mode_requested": opts.remove_mode,
                            "mode_used": "deferred",
                            "skipped": result.skipped,
                            "region_count": result.removed_region_count,
                            "processed_seconds": 0.0,
                            "command": [],
                            "warnings": ["Text removal deferred to final subtitle render."],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                result.processed_seconds = time.monotonic() - started
                _log(on_log, f"Text processing: dung cache timeline va defer blur {result.removed_region_count} bbox sang render cuoi.")
                self._save_report(result, report_path)
                return result
            if not _valid_file(processed_video):
                _log(on_log, "Text processing: cache timeline co san nhung thieu text_removed.mp4, se render lai pass xoa chu.")
            else:
                result.processed_video_path = str(processed_video)
                result.ocr_json_path = str(ocr_json if ocr_json.exists() else "")
                result.text_region_timeline_json = str(timeline_json)
                result.text_removal_report_json = str(text_removal_report if text_removal_report.exists() else "")
                result.timeline_count = _timeline_count(timeline_json)
                result.removed_region_count = result.timeline_count
                result.processed_seconds = time.monotonic() - started
                _log(on_log, f"Text processing: dùng cache video đã xÃa chữ: {processed_video}")
                self._save_report(result, report_path)
                return result

        _check_cancel(cancel_event)
        detector = self.detector
        if opts.force_visual_detector and isinstance(self.detector, OCRTextDetector):
            visual_adapter = VisualTextRegionAdapter()
            if visual_adapter.available():
                detector = OCRTextDetector(
                    ffmpeg_path=self.ffmpeg_path, ffprobe_path=self.ffprobe_path, adapter=visual_adapter
                )
                _log(
                    on_log,
                    "OCR fast: ep dung visual bbox detector de tang toc, blur cac vung chu phu de/watermark nghi ngo.",
                )
            else:
                _log(on_log, "OCR fast: visual bbox detector khong san sang, fallback OCR text thong thuong.")
        elif opts.prefer_paddleocr_detector and isinstance(self.detector, OCRTextDetector):
            paddle_adapter = PaddleOCRAdapter()
            if paddle_adapter.available():
                detector = OCRTextDetector(
                    ffmpeg_path=self.ffmpeg_path,
                    ffprobe_path=self.ffprobe_path,
                    adapter=paddle_adapter,
                )
                _log(
                    on_log,
                    "OCR PaddleOCR: dung text boxes 45% duoi frame de dinh vi phu de cu cho blur.",
                )
            else:
                _log(on_log, "OCR PaddleOCR: chua san sang, fallback detector hien co/visual bbox.")
        if detector is self.detector and opts.prefer_visual_detector and isinstance(self.detector, OCRTextDetector):
            visual_adapter = VisualTextRegionAdapter()
            if visual_adapter.available():
                detector = OCRTextDetector(
                    ffmpeg_path=self.ffmpeg_path, ffprobe_path=self.ffprobe_path, adapter=visual_adapter
                )
                _log(on_log, "OCR fast: dung visual bbox detector; thay chu tren man hinh la dua vao timeline blur.")
            else:
                _log(
                    on_log,
                    "OCR text detector: visual bbox khong san sang, dung OCR text va blur moi text hop le phat hien duoc.",
                )

        if scan_every_frame_overridden:
            _log(
                on_log, "OCR: co timestamp phu de, dung smart scan theo cua so thay vi quet toan bo frame de tang toc."
            )

        ocr = detector.detect_video_text(
            input_video,
            output_json_path=ocr_json,
            sample_interval=opts.sample_interval,
            min_confidence=opts.min_confidence,
            padding=opts.padding,
            bottom_priority=True,
            max_frames=opts.max_frames,
            scan_every_frame=opts.scan_every_frame,
            ocr_parallelism=opts.ocr_parallelism,
            scan_windows=scan_windows,
            debug_output_dir=(output_root / "ocr_debug") if _detector_adapter_name(detector) == "paddleocr" else None,
            on_log=on_log,
        )
        if (
            not ocr.detections
            and opts.prefer_visual_detector
            and isinstance(detector, OCRTextDetector)
            and _detector_adapter_name(detector) != "visual_frame_text"
        ):
            visual_adapter = VisualTextRegionAdapter()
            if visual_adapter.available():
                _log(on_log, "OCR fallback: OCR khong bat duoc bbox, thu visual bbox detector da ngon ngu.")
                visual_detector = OCRTextDetector(
                    ffmpeg_path=self.ffmpeg_path,
                    ffprobe_path=self.ffprobe_path,
                    adapter=visual_adapter,
                )
                visual_ocr = visual_detector.detect_video_text(
                    input_video,
                    output_json_path=ocr_json,
                    sample_interval=opts.sample_interval,
                    min_confidence=opts.min_confidence,
                    padding=opts.padding,
                    bottom_priority=True,
                    max_frames=opts.max_frames,
                    scan_every_frame=opts.scan_every_frame,
                    ocr_parallelism=opts.ocr_parallelism,
                    scan_windows=scan_windows,
                    on_log=on_log,
                )
                if visual_ocr.detections:
                    ocr = visual_ocr
                else:
                    ocr.warnings.extend(visual_ocr.warnings)
        result.ocr_json_path = str(ocr_json)
        filtered_detections = [
            detection
            for detection in ocr.detections
            if should_remove_detection_for_target(
                detection,
                opts.target_language,
                remove_watermarks=opts.remove_watermarks,
                allow_visual_fallback=opts.remove_visual_fallback_text,
            )
        ]
        metadata_width = self._metadata_width(input_video)
        metadata_height = self._metadata_height(input_video)
        before_visual_safety = len(filtered_detections)
        filtered_detections = [
            detection
            for detection in filtered_detections
            if _is_safe_detection_bbox(detection, canvas_width=metadata_width, canvas_height=metadata_height)
        ]
        if before_visual_safety != len(filtered_detections):
            _log(
                on_log,
                f"OCR safety filter: bo {before_visual_safety - len(filtered_detections)} bbox qua lon/khong giong chu de tranh che man hinh.",
            )
        if len(filtered_detections) != len(ocr.detections):
            _log(
                on_log,
                f"OCR text filter: giu {len(filtered_detections)}/{len(ocr.detections)} bbox chu hop le de blur.",
            )
        result.detection_count = int(len(filtered_detections))
        result.warnings.extend(ocr.warnings)
        _check_cancel(cancel_event)

        tracker = TextRegionTracker(
            TextRegionTrackerConfig(
                min_duration=opts.min_duration,
                max_gap=opts.max_gap,
                bbox_merge_threshold=opts.bbox_merge_threshold,
                padding=opts.padding,
                bbox_mode=opts.bbox_mode,
            )
        )
        timeline = tracker.build_timeline(
            filtered_detections,
            sample_interval=ocr.sample_interval,
            canvas_width=metadata_width,
            canvas_height=metadata_height,
            input_ocr_json=str(ocr_json),
            output_json_path=timeline_json,
            on_log=on_log,
        )
        clamped_count = _clamp_visual_subtitle_entries_to_replacement_windows(
            timeline.timeline, opts.replacement_windows
        )
        if clamped_count:
            timeline_json.write_text(json.dumps(timeline.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            _log(on_log, f"Text timeline: clamp {clamped_count} bbox visual theo timestamp phu de thay the.")
        result.text_region_timeline_json = str(timeline_json)
        result.timeline_count = int(timeline.timeline_count)
        result.warnings.extend(timeline.warnings)
        if opts.require_replacement:
            uncovered = _timeline_entries_without_replacement(timeline.timeline, opts.replacement_windows)
            if uncovered:
                uncovered_json = output_root / "uncovered_text_regions.json"
                uncovered_json.write_text(
                    json.dumps([item.to_dict() for item in uncovered], ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                result.uncovered_region_count = len(uncovered)
                result.uncovered_regions_json_path = str(uncovered_json)
                message = (
                    f"Text processing: {len(uncovered)} vùng chữ gốc không có phụ đề {opts.target_language} "
                    f"thay thế đúng timestamp; không blur để tránh mất nội dung. Chi tiết: {uncovered_json}"
                )
                if opts.uncovered_action == "error":
                    result.processed_seconds = time.monotonic() - started
                    result.warnings.append(message)
                    self._save_report(result, report_path)
                    raise RuntimeError(message)
                _log(on_log, message)
                uncovered_ids = {item.id for item in uncovered}
                timeline.timeline = [item for item in timeline.timeline if item.id not in uncovered_ids]
                timeline.timeline_count = len(timeline.timeline)
                timeline_json.write_text(json.dumps(timeline.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
                result.timeline_count = int(timeline.timeline_count)

        if not timeline.timeline:
            result.skipped = True
            result.processed_seconds = time.monotonic() - started
            result.warnings.append("Không có timeline chữ gốc ổn định, bỏ qua render text_removed.mp4.")
            _log(on_log, result.warnings[-1])
            self._save_report(result, report_path)
            return result

        _check_cancel(cancel_event)
        remove_mode = opts.remove_mode
        box_opacity = opts.box_opacity
        if remove_mode == "auto":
            if result.timeline_count >= AUTO_BOX_REGION_THRESHOLD:
                remove_mode = "blur"
                _log(
                    on_log,
                    f"Text processing: {result.timeline_count} vùng OCR, dùng che bbox nhanh để giảm thời gian render.",
                )
            else:
                remove_mode = "blur"
                _log(on_log, f"Text processing: {result.timeline_count} vùng OCR, dùng blur bbox chính xác.")
        if not opts.render_removed_video:
            _discard_stale_intermediate_video(processed_video)
            result.deferred_removal = True
            result.removed_region_count = int(timeline.timeline_count)
            result.skipped = False
            text_removal_report.write_text(
                json.dumps(
                    {
                        "input_video": str(input_video),
                        "output_video": "",
                        "timeline_json": str(timeline_json),
                        "mode_requested": remove_mode,
                        "mode_used": "deferred",
                        "skipped": False,
                        "region_count": result.removed_region_count,
                        "processed_seconds": 0.0,
                        "command": [],
                        "warnings": ["Text removal deferred to final subtitle render."],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            result.text_removal_report_json = str(text_removal_report)
            result.processed_seconds = time.monotonic() - started
            _log(
                on_log,
                f"Text processing: defer blur {result.removed_region_count} bbox sang render cuoi de tranh encode trung gian.",
            )
            self._save_report(result, report_path)
            return result

        removal = self.remover.remove_from_timeline_json(
            input_video,
            timeline_json,
            str(processed_video),
            options=TextRemovalOptions(
                mode=remove_mode,
                padding=opts.padding,
                blur_strength=opts.blur_strength,
                box_opacity=box_opacity,
                crf=opts.crf,
                preset=opts.preset,
            ),
            cancel_event=cancel_event,
            on_log=on_log,
        )
        text_removal_report.write_text(json.dumps(removal.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        result.processed_video_path = str(processed_video)
        result.text_removal_report_json = str(text_removal_report)
        result.removed_region_count = int(removal.region_count)
        result.skipped = bool(removal.skipped)
        result.warnings.extend(removal.warnings)
        current_processed_video = processed_video
        current_timeline_json = timeline_json
        verification_reports: list[dict[str, Any]] = []
        for pass_index in range(1, opts.verification_passes + 1):
            _check_cancel(cancel_event)
            verify_ocr_json = output_root / f"ocr_text_detections_verify_{pass_index}.json"
            verify_timeline_json = output_root / f"text_region_timeline_verify_{pass_index}.json"
            verify_video = output_root / f"text_removed_verify_{pass_index}.mp4"
            verify_report_json = output_root / f"text_removal_report_verify_{pass_index}.json"
            verify_ocr = detector.detect_video_text(
                str(current_processed_video),
                output_json_path=verify_ocr_json,
                sample_interval=opts.verification_sample_interval,
                min_confidence=opts.verification_min_confidence,
                padding=min(36, opts.padding + 6),
                bottom_priority=True,
                max_frames=max(16, min(48, int(opts.max_frames or 48))),
                scan_every_frame=False,
                ocr_parallelism=opts.ocr_parallelism,
                on_log=on_log,
            )
            remaining_detections = [
                detection
                for detection in verify_ocr.detections
                if should_remove_detection_for_target(
                    detection,
                    opts.target_language,
                    remove_watermarks=opts.remove_watermarks,
                    allow_visual_fallback=opts.remove_visual_fallback_text,
                )
            ]
            result.verification_remaining_count = len(remaining_detections)
            if not remaining_detections:
                _log(on_log, f"Text processing verify {pass_index}: khong con bbox chu goc can xoa.")
                break
            verify_timeline = TextRegionTracker(
                TextRegionTrackerConfig(
                    min_duration=max(0.25, opts.min_duration * 0.6),
                    max_gap=opts.max_gap,
                    bbox_merge_threshold=max(0.18, opts.bbox_merge_threshold * 0.75),
                    padding=min(36, opts.padding + 6),
                    bbox_mode="union",
                )
            ).build_timeline(
                remaining_detections,
                sample_interval=verify_ocr.sample_interval,
                canvas_width=self._metadata_width(str(current_processed_video)),
                canvas_height=self._metadata_height(str(current_processed_video)),
                input_ocr_json=str(verify_ocr_json),
                output_json_path=verify_timeline_json,
                on_log=on_log,
            )
            if not verify_timeline.timeline:
                break
            verify_mode = "inpaint" if remove_mode in {"auto", "blur", "box"} else "delogo"
            verify_removal = self.remover.remove_from_timeline_json(
                str(current_processed_video),
                verify_timeline_json,
                str(verify_video),
                options=TextRemovalOptions(
                    mode=verify_mode,
                    padding=min(36, opts.padding + 6),
                    blur_strength=min(60, opts.blur_strength + 14),
                    box_opacity=max(0.94, box_opacity),
                    crf=opts.crf,
                    preset=opts.preset,
                ),
                cancel_event=cancel_event,
                on_log=on_log,
            )
            verify_report_json.write_text(
                json.dumps(verify_removal.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            verification_reports.append(
                {
                    "pass": pass_index,
                    "ocr_json": str(verify_ocr_json),
                    "timeline_json": str(verify_timeline_json),
                    "remaining_detection_count": len(remaining_detections),
                    "removed_region_count": int(verify_removal.region_count),
                    "mode": verify_removal.mode_used,
                    "output": str(verify_video),
                }
            )
            result.verification_pass_count = pass_index
            result.removed_region_count += int(verify_removal.region_count)
            result.warnings.extend(verify_ocr.warnings)
            result.warnings.extend(verify_timeline.warnings)
            result.warnings.extend(verify_removal.warnings)
            current_processed_video = verify_video
            current_timeline_json = verify_timeline_json
            result.processed_video_path = str(current_processed_video)
            result.text_region_timeline_json = str(current_timeline_json)
            result.text_removal_report_json = str(verify_report_json)
        if verification_reports:
            (output_root / "text_verification_report.json").write_text(
                json.dumps({"passes": verification_reports}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        result.processed_seconds = time.monotonic() - started
        _log(
            on_log,
            "Text processing: "
            f"ocr={result.detection_count}, timeline={result.timeline_count}, removed={result.removed_region_count}, "
            f"output={processed_video}",
        )
        self._save_report(result, report_path)
        return result

    def _metadata_width(self, input_video: str) -> int:
        with _suppress():
            return int(self.detector.ffmpeg.probe_video(input_video).width or 0)
        return 0

    def _metadata_height(self, input_video: str) -> int:
        with _suppress():
            return int(self.detector.ffmpeg.probe_video(input_video).height or 0)
        return 0

    def _save_report(self, result: VideoTextProcessingResult, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


class _suppress:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return True


def _timeline_count(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    entries = data.get("timeline") if isinstance(data, dict) else data
    return len(entries) if isinstance(entries, list) else 0


def _valid_file(path: Path) -> bool:
    return path.exists() and path.is_file() and path.stat().st_size > 0


def _discard_stale_intermediate_video(path: Path) -> None:
    try:
        if path.exists() and path.is_file():
            path.unlink()
    except OSError:
        pass

def _cache_matches_options(
    report_path: Path, options: VideoTextProcessingOptions, input_video: str | Path = ""
) -> bool:
    if not report_path.exists():
        return False
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if data.get("cache_version") != TEXT_PROCESSING_CACHE_VERSION or data.get("options") != options.to_dict():
        return False
    cached_input = str(data.get("input_video") or "")
    return not (input_video and cached_input and cached_input != str(input_video))


def _normalize_remove_mode(value: str) -> str:
    mode = str(value or "blur").strip().lower()
    if mode in {"auto", "smart", "fast_auto", "fast-auto"}:
        return "auto"
    if mode in {"subtitle_box", "text_background", "caption_box"}:
        return "subtitle_box"
    if mode in {
        "box",
        "blur_box",
        "softbox",
        "mask",
        "semi-transparent box",
        "semi_transparent_box",
        "semi-transparent-box",
    }:
        return "box"
    if mode in {"delogo", "remove", "smear"}:
        return "delogo"
    if mode == "inpaint":
        return "inpaint"
    return "blur"


def _normalize_replacement_windows(windows: Any) -> list[dict[str, float]]:
    if not isinstance(windows, list):
        return []
    normalized: list[dict[str, float]] = []
    for item in windows:
        if not isinstance(item, dict):
            continue
        start = _window_seconds(item, "start_time", "start", "start_seconds", "start_ms")
        end = _window_seconds(item, "end_time", "end", "end_seconds", "end_ms")
        if start is None or end is None:
            continue
        start = max(0.0, float(start))
        end = max(0.0, float(end))
        if end <= start:
            continue
        normalized.append({"start_time": round(start, 3), "end_time": round(end, 3)})
    normalized.sort(key=lambda value: (value["start_time"], value["end_time"]))
    merged: list[dict[str, float]] = []
    for window in normalized:
        if not merged or window["start_time"] > merged[-1]["end_time"] + 0.05:
            merged.append(dict(window))
        else:
            merged[-1]["end_time"] = max(merged[-1]["end_time"], window["end_time"])
    return merged


def _clamp_visual_subtitle_entries_to_replacement_windows(entries: list[Any], windows: Any) -> int:
    normalized_windows = _normalize_replacement_windows(windows)
    if not entries or not normalized_windows:
        return 0
    if _looks_like_persistent_visual_subtitle_overlay(entries, normalized_windows):
        return 0
    changed = 0
    for entry in entries:
        region = str(getattr(entry, "region", "") or "").strip().lower()
        text = str(getattr(entry, "text", "") or "").strip()
        if region not in {"subtitle", "bottom"} or text:
            continue
        start = _safe_float(getattr(entry, "start_time", 0.0), 0.0)
        end = _safe_float(getattr(entry, "end_time", 0.0), start)
        overlapping = [
            window
            for window in normalized_windows
            if _time_overlap(start, end, window["start_time"], window["end_time"]) > 0.0
        ]
        if not overlapping:
            continue
        clamped_start = max(0.0, min(window["start_time"] for window in overlapping) - 0.08)
        clamped_end = max(window["end_time"] for window in overlapping) + 0.25
        if clamped_end - clamped_start < 0.12:
            clamped_end = clamped_start + 0.12
        clamped_start = round(clamped_start, 3)
        clamped_end = round(clamped_end, 3)
        if abs(clamped_start - start) <= 0.001 and abs(clamped_end - end) <= 0.001:
            continue
        try:
            entry.start_time = clamped_start
            entry.end_time = clamped_end
        except Exception:
            continue
        changed += 1
    return changed


def _looks_like_persistent_visual_subtitle_overlay(entries: list[Any], windows: list[dict[str, float]]) -> bool:
    candidates = [
        entry
        for entry in entries
        if str(getattr(entry, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        and not str(getattr(entry, "text", "") or "").strip()
        and getattr(entry, "bbox", None) is not None
    ]
    if len(candidates) < 6 or len(windows) < 4:
        return False

    span_start = min(_safe_float(getattr(entry, "start_time", 0.0), 0.0) for entry in candidates)
    span_end = max(_safe_float(getattr(entry, "end_time", 0.0), 0.0) for entry in candidates)
    span_duration = max(0.001, span_end - span_start)
    if span_duration < 10.0:
        return False

    window_duration = sum(max(0.0, float(window["end_time"]) - float(window["start_time"])) for window in windows)
    if window_duration / span_duration >= 0.78:
        return False

    centers_x: list[float] = []
    centers_y: list[float] = []
    widths: list[float] = []
    heights: list[float] = []
    overlapping = 0
    for entry in candidates:
        bbox = getattr(entry, "bbox", None)
        if bbox is None:
            continue
        centers_x.append(float(getattr(bbox, "x", 0) or 0) + float(getattr(bbox, "w", 0) or 0) / 2.0)
        centers_y.append(float(getattr(bbox, "y", 0) or 0) + float(getattr(bbox, "h", 0) or 0) / 2.0)
        widths.append(float(getattr(bbox, "w", 0) or 0))
        heights.append(float(getattr(bbox, "h", 0) or 0))
        start = _safe_float(getattr(entry, "start_time", 0.0), 0.0)
        end = _safe_float(getattr(entry, "end_time", 0.0), 0.0)
        if any(_time_overlap(start, end, window["start_time"], window["end_time"]) > 0.0 for window in windows):
            overlapping += 1
    if overlapping / max(1, len(candidates)) < 0.80:
        return False

    median_center_x = float(median(centers_x))
    median_center_y = float(median(centers_y))
    median_width = max(1.0, float(median(widths)))
    median_height = max(1.0, float(median(heights)))
    max_center_dx = max(abs(value - median_center_x) for value in centers_x)
    max_center_dy = max(abs(value - median_center_y) for value in centers_y)
    max_width_delta = max(abs(value - median_width) for value in widths)
    max_height_delta = max(abs(value - median_height) for value in heights)
    return (
        max_center_dx <= max(18.0, median_width * 0.08)
        and max_center_dy <= max(16.0, median_height * 0.35)
        and max_width_delta <= max(20.0, median_width * 0.08)
        and max_height_delta <= max(12.0, median_height * 0.20)
    )


def _window_seconds(item: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        if key not in item:
            continue
        value = item.get(key)
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if key.endswith("_ms"):
            seconds /= 1000.0
        return seconds
    return None


def _timeline_entries_without_replacement(entries: list[Any], windows: list[dict[str, float]]) -> list[Any]:
    normalized_windows = _normalize_replacement_windows(windows)
    if not normalized_windows:
        return [entry for entry in entries if _entry_requires_replacement(entry)]
    missing: list[Any] = []
    for entry in entries:
        if not _entry_requires_replacement(entry):
            continue
        start = _safe_float(getattr(entry, "start_time", 0.0), 0.0)
        end = _safe_float(getattr(entry, "end_time", 0.0), 0.0)
        duration = max(0.001, end - start)
        overlap = sum(
            _time_overlap(start, end, window["start_time"], window["end_time"]) for window in normalized_windows
        )
        required_overlap = min(0.35, max(0.08, duration * 0.10))
        if overlap < required_overlap:
            missing.append(entry)
    return missing


def _entry_requires_replacement(entry: Any) -> bool:
    region = str(getattr(entry, "region", "") or "body").strip().lower()
    if region in {"watermark_center", "watermark_right"}:
        return False
    return region in REPLACEMENT_REQUIRED_REGIONS


def _time_overlap(left_start: float, left_end: float, right_start: float, right_end: float) -> float:
    return max(0.0, min(float(left_end), float(right_end)) - max(float(left_start), float(right_start)))


def should_remove_detection_for_target(
    detection: Any,
    target_language: str,
    *,
    remove_watermarks: bool = False,
    allow_visual_fallback: bool = False,
) -> bool:
    del target_language
    text = str(getattr(detection, "text", "") or "").strip()
    region = str(getattr(detection, "region", "") or "body").lower()
    if not remove_watermarks and region in {"side_overlay", "title", "top"}:
        return False
    if not text:
        return _should_remove_visual_fallback_detection(
            detection,
            region=region,
            allow_visual_fallback=allow_visual_fallback,
        )
    if _looks_like_single_glyph_false_positive(detection):
        return False
    return _looks_like_real_text_detection(detection)


def _should_remove_visual_fallback_detection(
    detection: Any,
    *,
    region: str,
    allow_visual_fallback: bool,
) -> bool:
    if not allow_visual_fallback:
        return False
    source = str(getattr(detection, "source", "") or "").strip().lower()
    if source not in {"visual", "visual_frame_text", "paddleocr", "paddleocr_fallback"}:
        return False
    if region in {"subtitle", "bottom", "title", "side_overlay", "watermark_center", "watermark_right", "top", "body"}:
        return _looks_like_visual_fallback_box(detection)
    return _looks_like_visual_fallback_box(detection)


def _looks_like_visual_fallback_box(detection: Any) -> bool:
    bbox = getattr(detection, "bbox", None)
    width = int(getattr(bbox, "w", 0) or 0)
    height = int(getattr(bbox, "h", 0) or 0)
    if width < 16 or height < 8:
        return False
    confidence = _safe_float(getattr(detection, "confidence", 0.0), 0.0)
    return confidence >= 42.0


def _is_safe_detection_bbox(detection: Any, *, canvas_width: int, canvas_height: int) -> bool:
    bbox = getattr(detection, "bbox", None)
    width = int(getattr(bbox, "w", 0) or 0)
    height = int(getattr(bbox, "h", 0) or 0)
    if width <= 0 or height <= 0 or canvas_width <= 0 or canvas_height <= 0:
        return True
    width_ratio = float(width) / max(1.0, float(canvas_width))
    height_ratio = float(height) / max(1.0, float(canvas_height))
    area_ratio = width_ratio * height_ratio
    source = str(getattr(detection, "source", "") or "").strip().lower()
    if source in {"visual", "visual_frame_text"}:
        if height_ratio > 0.14:
            return False
        if area_ratio > 0.08 and height_ratio > 0.10:
            return False
        if width_ratio > 0.88 and height_ratio > 0.075:
            return False
        if width_ratio > 0.72 and height_ratio > 0.105:
            return False
    else:
        if (
            str(getattr(detection, "text", "") or "").strip()
            and area_ratio <= 0.09
            and width_ratio <= 0.55
            and height_ratio <= 0.34
        ):
            return True
        if area_ratio > 0.12 or height_ratio > 0.24:
            return False
    return True


def _looks_like_real_text_detection(detection: Any) -> bool:
    text = str(getattr(detection, "text", "") or "").strip()
    if not text:
        return True
    compact = "".join(char for char in text if char.isalnum())
    if len(compact) >= 2:
        return True
    confidence = _safe_float(getattr(detection, "confidence", 0.0), 0.0)
    return confidence >= 88.0 and len(compact) >= 1


def _looks_like_single_glyph_false_positive(detection: Any) -> bool:
    text = str(getattr(detection, "text", "") or "").strip()
    compact = "".join(char for char in text if char.isalnum())
    if len(compact) != 1:
        return False
    bbox = getattr(detection, "bbox", None)
    width = int(getattr(bbox, "w", 0) or 0)
    height = int(getattr(bbox, "h", 0) or 0)
    confidence = _safe_float(getattr(detection, "confidence", 0.0), 0.0)
    return confidence < 88.0 or width >= 96 or height >= 96


def _looks_like_real_text_overlay(detection: Any) -> bool:
    text = str(getattr(detection, "text", "") or "").strip()
    compact = "".join(char for char in text if char.isalnum())
    if len(compact) < 3 and not any(mark in text for mark in ("@", "#", "$")):
        return False
    bbox = getattr(detection, "bbox", None)
    width = int(getattr(bbox, "w", 0) or 0)
    height = int(getattr(bbox, "h", 0) or 0)
    if width <= 0 or height <= 0:
        return False
    confidence = _safe_float(getattr(detection, "confidence", 0.0), 0.0)
    if confidence < 50.0:
        return False
    aspect = float(width) / max(1.0, float(height))
    return not (aspect < 0.65 and len(compact) < 6)


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _check_cancel(cancel_event: Event | None) -> None:
    if cancel_event and cancel_event.is_set():
        raise RuntimeError("Đã hủy xử lý chữ gốc.")


def _detector_adapter_name(detector: Any) -> str:
    adapter = getattr(detector, "adapter", None)
    return str(getattr(adapter, "name", "") or "").strip().lower()

def _log(on_log: LogCallback | None, message: str) -> None:
    if on_log:
        on_log(message)
