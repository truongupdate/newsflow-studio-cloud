from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from app.core.frame_extractor import FrameExtractor
from app.core.services.ffmpeg_service import FfmpegService

LogCallback = Callable[[str], None]
OCR_FRAME_TIMEOUT_SECONDS = 20
OCR_BATCH_FRAME_MIN_COUNT = 12
OCR_HIGH_BITRATE_SEEK_THRESHOLD_BPS = 16_000_000
OCR_HIGH_BITRATE_SEEK_MAX_SAMPLES = 36
VISUAL_TEXT_BRIGHTNESS_FLOOR = 165


@dataclass(slots=True)
class TextBBox:
    x: int
    y: int
    w: int
    h: int

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(slots=True)
class TextDetection:
    timestamp: float
    text: str
    bbox: TextBBox
    confidence: float
    source: str = "ocr"
    region: str = "body"
    words: int = 1

    def to_dict(self) -> dict[str, Any]:
        x2 = self.bbox.x + self.bbox.w
        y2 = self.bbox.y + self.bbox.h
        return {
            "timestamp": self.timestamp,
            "text": self.text,
            "bbox": self.bbox.to_dict(),
            "bbox_xyxy": {"x1": self.bbox.x, "y1": self.bbox.y, "x2": x2, "y2": y2},
            "confidence": self.confidence,
            "source": self.source,
            "region": self.region,
            "words": self.words,
        }


@dataclass(slots=True)
class OCRTextDetectionResult:
    input_video: str
    generated_at: str
    engine: str
    sample_interval: float
    frame_count: int = 0
    raw_detection_count: int = 0
    text_region_count: int = 0
    warnings: list[str] = field(default_factory=list)
    detections: list[TextDetection] = field(default_factory=list)
    json_path: str = ""
    debug_image_dir: str = ""
    debug_video_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_video": self.input_video,
            "generated_at": self.generated_at,
            "engine": self.engine,
            "sample_interval": self.sample_interval,
            "frame_count": self.frame_count,
            "raw_detection_count": self.raw_detection_count,
            "text_region_count": self.text_region_count,
            "warnings": list(self.warnings),
            "detections": [item.to_dict() for item in self.detections],
            "json_path": self.json_path,
            "debug_image_dir": self.debug_image_dir,
            "debug_video_path": self.debug_video_path,
        }


class OCRAdapter(Protocol):
    name: str

    def available(self) -> bool: ...

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]: ...


class NullOCRAdapter:
    name = "none"

    def available(self) -> bool:
        return False

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        return []


class TesseractOCRAdapter:
    name = "tesseract"

    def __init__(self, tesseract_path: str = "tesseract", languages: str = ""):
        self.tesseract_path = tesseract_path or "tesseract"
        self.languages = languages.strip()

    def available(self) -> bool:
        return bool(self.resolved_path())

    def resolved_path(self) -> str:
        if Path(self.tesseract_path).exists():
            return str(Path(self.tesseract_path))
        resolved = shutil.which(self.tesseract_path)
        return str(resolved) if resolved else ""

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        tesseract = self.resolved_path()
        if not tesseract:
            return []
        command = [tesseract, image_path, "stdout", "--psm", "6", "tsv"]
        if self.languages:
            command[3:3] = ["-l", self.languages]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
        if completed.returncode != 0:
            return []
        return parse_tesseract_tsv(completed.stdout or "", timestamp=timestamp, min_confidence=min_confidence)


class RapidOCRAdapter:
    name = "rapidocr_onnxruntime"

    def __init__(self):
        self._engine = None

    def available(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except Exception:
            return False
        return True

    def _ocr(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        if not self.available():
            return []
        try:
            from PIL import Image

            with Image.open(image_path) as image:
                canvas_width, canvas_height = image.size
        except Exception:
            canvas_width = canvas_height = 0
        try:
            raw_result, _elapsed = self._ocr()(image_path)
        except Exception:
            return []
        detections: list[TextDetection] = []
        for item in raw_result or []:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            points, text, confidence = item[0], str(item[1] or "").strip(), _safe_float(item[2], 0.0) * 100.0
            if not text or confidence < min_confidence:
                continue
            bbox = _polygon_to_bbox(points)
            if bbox is None or bbox.w <= 2 or bbox.h <= 2:
                continue
            detections.append(
                TextDetection(
                    timestamp=float(timestamp),
                    text=text,
                    bbox=bbox,
                    confidence=float(confidence),
                    source=self.name,
                    region=_classify_named_region(bbox, canvas_width=canvas_width, canvas_height=canvas_height),
                    words=max(1, len(text.split())),
                )
            )
        return detections


class PaddleOCRAdapter(NullOCRAdapter):
    name = "paddleocr"

    def __init__(
        self,
        *,
        lang: str = "ch",
        bottom_crop_ratio: float = 0.45,
        engine_factory: Callable[[], Any] | None = None,
    ):
        self.lang = str(lang or "ch").strip() or "ch"
        self.bottom_crop_ratio = max(0.10, min(0.90, float(bottom_crop_ratio or 0.45)))
        self._engine_factory = engine_factory
        self._engine: Any | None = None

    def available(self) -> bool:
        if self._engine_factory is not None:
            return True
        try:
            from paddleocr import PaddleOCR  # noqa: F401
        except Exception:
            return False
        return True

    def _ensure_engine(self) -> Any | None:
        if self._engine is not None:
            return self._engine
        if self._engine_factory is not None:
            self._engine = self._engine_factory()
            return self._engine
        try:
            from paddleocr import PaddleOCR
        except Exception:
            return None
        init_attempts = [
            {"use_textline_orientation": False, "lang": self.lang},
            {"use_angle_cls": False, "lang": self.lang, "show_log": False},
            {"use_angle_cls": False, "lang": self.lang},
            {"lang": self.lang},
        ]
        for kwargs in init_attempts:
            try:
                self._engine = PaddleOCR(**kwargs)
                return self._engine
            except (TypeError, ValueError):
                continue
            except Exception:
                return None
        return None

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        engine = self._ensure_engine()
        if engine is None:
            return []
        try:
            from PIL import Image
        except Exception:
            return []
        source = Path(image_path)
        if not source.exists():
            return []
        try:
            with Image.open(source) as image:
                width, height = image.size
                crop_top = max(0, min(max(0, height - 1), int(round(height * (1.0 - self.bottom_crop_ratio)))))
                crop = image.crop((0, crop_top, width, height)).convert("RGB")
        except Exception:
            return []

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
            crop_path = Path(handle.name)
        try:
            crop.save(crop_path)
            try:
                raw_result = engine.ocr(str(crop_path), cls=False)
            except TypeError:
                raw_result = engine.ocr(str(crop_path))
        except Exception:
            return []
        finally:
            with suppress(OSError):
                crop_path.unlink(missing_ok=True)

        detections: list[TextDetection] = []
        for item in _iter_paddleocr_items(raw_result):
            parsed = _parse_paddleocr_item(item, timestamp=timestamp, crop_top=crop_top, min_confidence=min_confidence)
            if parsed is None:
                continue
            if not _is_paddle_subtitle_detection(parsed.bbox, canvas_width=width, canvas_height=height):
                continue
            detections.append(parsed)
        return detections


class EasyOCRAdapter(NullOCRAdapter):
    name = "easyocr"


class VisualTextRegionAdapter:
    """Fallback text-region detector when no OCR engine is installed.

    It cannot read text content, but it can detect dense high-contrast glyph
    regions in common subtitle/source-caption areas and return bbox candidates
    for blur/removal.
    """

    name = "visual_frame_text"

    def available(self) -> bool:
        try:
            import numpy  # noqa: F401
            from PIL import Image  # noqa: F401
        except Exception:
            return False
        return True

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        del min_confidence
        try:
            import numpy as np
            from PIL import Image
        except Exception:
            return []
        try:
            image = Image.open(image_path).convert("L")
        except Exception:
            return []
        pixels = np.asarray(image).astype("int16")
        if pixels.ndim != 2:
            return []
        height, width = pixels.shape
        if width <= 0 or height <= 0:
            return []

        gx = np.zeros_like(pixels)
        gy = np.zeros_like(pixels)
        gx[:, 1:] = np.abs(pixels[:, 1:] - pixels[:, :-1])
        gy[1:, :] = np.abs(pixels[1:, :] - pixels[:-1, :])
        bright_pixels = pixels > VISUAL_TEXT_BRIGHTNESS_FLOOR
        vertical_mask = (gx > 22) & bright_pixels
        horizontal_mask = (gy > 22) & bright_pixels
        glyph_mask = vertical_mask | horizontal_mask

        detections: list[TextDetection] = []
        if width > height:
            zones = [
                ("title", int(width * 0.08), int(height * 0.14), int(width * 0.92), int(height * 0.62), 86, 12),
                ("side_overlay", int(width * 0.88), int(height * 0.18), width, int(height * 0.72), 8, 32),
                ("subtitle", 0, int(height * 0.58), width, int(height * 0.99), 42, 6),
                ("watermark_right", int(width * 0.78), int(height * 0.72), width, int(height * 0.96), 32, 6),
            ]
        else:
            zones = [
                ("subtitle", 0, int(height * 0.34), width, int(height * 0.62), 36, 8),
                ("subtitle", 0, int(height * 0.62), width, int(height * 0.79), 24, 8),
                (
                    "watermark_center",
                    int(width * 0.12),
                    int(height * 0.79),
                    int(width * 0.88),
                    int(height * 0.92),
                    42,
                    6,
                ),
                ("watermark_right", int(width * 0.58), int(height * 0.79), width, int(height * 0.96), 32, 6),
            ]
        for region, x1, y1, x2, y2, min_width, min_height in zones:
            detections.extend(
                _detect_visual_text_bands(
                    glyph_mask,
                    timestamp=timestamp,
                    region=region,
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    min_width=min_width,
                    min_height=min_height,
                    vertical_mask=vertical_mask,
                    horizontal_mask=horizontal_mask,
                    canvas_width=width,
                    canvas_height=height,
                )
            )
        return detections


class OCRTextDetector:
    def __init__(
        self,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        adapter: OCRAdapter | None = None,
    ):
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.ffmpeg = FfmpegService(self.ffmpeg_path, self.ffprobe_path)
        self.frame_extractor = FrameExtractor(self.ffmpeg_path)
        self.adapter: OCRAdapter = adapter or default_ocr_adapter()

    def detect_video_text(
        self,
        video_path: str,
        *,
        output_json_path: str | Path | None = None,
        sample_interval: float = 1.0,
        min_confidence: float = 45.0,
        padding: int = 12,
        bottom_priority: bool = True,
        max_frames: int = 0,
        scan_every_frame: bool = False,
        ocr_parallelism: int = 0,
        scan_windows: list[dict[str, float]] | None = None,
        debug_output_dir: str | Path | None = None,
        on_log: LogCallback | None = None,
    ) -> OCRTextDetectionResult:
        source = self.ffmpeg.validate_input_file(video_path, known_media_only=True, min_size_bytes=32)
        metadata = self.ffmpeg.probe_video(str(source), require_audio=False)
        width = int(metadata.width or 0)
        height = int(metadata.height or 0)
        duration = float(metadata.duration or 0.0)
        result = OCRTextDetectionResult(
            input_video=str(source),
            generated_at=datetime.now(UTC).isoformat(),
            engine=getattr(self.adapter, "name", "unknown"),
            sample_interval=max(0.1, float(sample_interval or 1.0)),
        )
        if duration <= 0 or width <= 0 or height <= 0:
            result.warnings.append("Video không có duration/resolution hợp lệ để OCR.")
            self._save_if_requested(result, output_json_path)
            return result
        adapter = self.adapter
        if not adapter.available():
            fallback = VisualTextRegionAdapter()
            if fallback.available():
                result.warnings.append(
                    f"OCR engine '{result.engine}' chưa sẵn sàng, dùng fallback visual text-region detector để lấy bbox."
                )
                self._log(on_log, result.warnings[-1])
                adapter = fallback
                result.engine = fallback.name
            else:
                result.warnings.append(
                    f"OCR engine '{result.engine}' chưa sẵn sàng. Có thể cài Tesseract, PaddleOCR hoặc EasyOCR rồi thay adapter."
                )
                self._log(on_log, result.warnings[-1])
                self._save_if_requested(result, output_json_path)
                return result

        scan_label = _scan_progress_label(adapter)
        source_fps = float(getattr(metadata, "fps", 0.0) or 0.0)
        source_bitrate = _metadata_bitrate_bps(metadata, source, duration)
        if scan_every_frame and scan_windows:
            self._log(on_log, f"{scan_label}: co scan_windows, uu tien smart scan thay vi quet toan bo frame.")
            scan_every_frame = False
        if scan_every_frame:
            safe_fps = max(0.001, source_fps or 30.0)
            expected_frames = max(1, int(round(duration * safe_fps)))
            timestamps = [index / safe_fps for index in range(expected_frames)]
            result.sample_interval = round(1.0 / safe_fps, 4)
            self._log(
                on_log,
                f"OCR: quét toàn bộ frame ({expected_frames} frame, fps={safe_fps:.2f}); bước này chậm nhưng bắt bbox chính xác nhất.",
            )
        elif scan_windows:
            timestamps = _smart_scan_timestamps_from_windows(
                duration,
                scan_windows,
                interval=result.sample_interval,
                max_frames=max_frames,
            )
            if max_frames and max_frames > 0 and len(timestamps) > int(max_frames):
                original_count = len(timestamps)
                timestamps = _evenly_limit_timestamps(timestamps, int(max_frames))
                result.sample_interval = _effective_sample_interval(timestamps, fallback=result.sample_interval)
                self._log(
                    on_log, f"{scan_label}: gioi han smart scan {len(timestamps)}/{original_count} frame de tang toc."
                )
            self._log(
                on_log,
                f"OCR: smart scan {len(timestamps)} frame trong {len(scan_windows)} cửa sổ subtitle/timeline; nhanh hơn quét toàn frame.",
            )
        else:
            timestamps = sample_timestamps_by_interval(
                duration,
                result.sample_interval,
                start_offset=0.12,
                end_offset=max(0.30, min(1.0, result.sample_interval * 0.5)),
                include_tail=False,
            )
            if max_frames and max_frames > 0 and len(timestamps) > int(max_frames):
                original_count = len(timestamps)
                timestamps = _evenly_limit_timestamps(timestamps, int(max_frames))
                result.sample_interval = _effective_sample_interval(timestamps, fallback=result.sample_interval)
                self._log(
                    on_log,
                    f"{scan_label}: gioi han {len(timestamps)}/{original_count} frame, chon deu toan video de tang toc.",
                )
        padding = max(8, min(36, int(padding or 12)))
        paddle_subtitle_postprocess = _adapter_uses_paddle_subtitle_postprocess(adapter)
        debug_dir = _resolve_ocr_debug_output_dir(
            debug_output_dir,
            output_json_path,
            enable_default=paddle_subtitle_postprocess,
        )
        raw_count = 0
        merged_detections: list[TextDetection] = []
        self._log(
            on_log, f"{scan_label}: bat dau quet {len(timestamps)} frame, interval {result.sample_interval:.2f}s."
        )
        with self._temporary_frame_directory(output_json_path) as tmp_dir:
            workdir = Path(tmp_dir)
            if scan_every_frame:
                frame_samples = self._extract_every_frame_samples(
                    source,
                    workdir / "all_frames",
                    fps=source_fps or 30.0,
                    expected_count=len(timestamps),
                    result=result,
                    on_log=on_log,
                )
            else:
                frame_samples = self._extract_sample_frames(
                    source,
                    workdir,
                    timestamps,
                    source_fps=source_fps,
                    source_bitrate=source_bitrate,
                    duration_seconds=duration,
                    result=result,
                    on_log=on_log,
                )
            if frame_samples:
                result.sample_interval = _effective_sample_interval(
                    [timestamp for _frame_path, timestamp in frame_samples],
                    fallback=result.sample_interval,
                )
            timestamps = []
            for index, timestamp in enumerate(timestamps, start=1):
                frame_path = workdir / f"frame_{index:06d}.png"
                try:
                    self.frame_extractor.extract_frame(
                        str(source),
                        str(frame_path),
                        timestamp=timestamp,
                        timeout_seconds=OCR_FRAME_TIMEOUT_SECONDS,
                    )
                except Exception as exc:
                    result.warnings.append(f"Không trích được frame tại {timestamp:.2f}s: {exc}")
                    self._log(on_log, result.warnings[-1])
                    continue
                result.frame_count += 1
                try:
                    frame_boxes = adapter.detect_text(
                        str(frame_path), timestamp=timestamp, min_confidence=min_confidence
                    )
                except Exception as exc:
                    result.warnings.append(f"OCR lỗi tại frame {timestamp:.2f}s: {exc}")
                    self._log(on_log, result.warnings[-1])
                    continue
                raw_count += len(frame_boxes)
                merged_detections.extend(
                    merge_frame_text_boxes(
                        frame_boxes,
                        canvas_width=width,
                        canvas_height=height,
                        padding=padding,
                    )
                )
                if index == len(timestamps) or index % 20 == 0:
                    self._log(on_log, f"OCR: đã quét {index}/{len(timestamps)} frame...")

            scan = self._detect_frame_samples(
                frame_samples,
                adapter,
                min_confidence=min_confidence,
                canvas_width=width,
                canvas_height=height,
                padding=padding,
                ocr_parallelism=ocr_parallelism,
                on_log=on_log,
            )
            result.frame_count += scan["frame_count"]
            raw_count += scan["raw_count"]
            scan_detections = list(scan["detections"])
            if paddle_subtitle_postprocess:
                before_count = len(scan_detections)
                frame_timestamps = [timestamp for _frame_path, timestamp in frame_samples]
                scan_detections = postprocess_paddle_subtitle_regions(
                    scan_detections,
                    frame_timestamps=frame_timestamps,
                    canvas_width=width,
                    canvas_height=height,
                    padding=min(20, padding),
                    min_confidence=min_confidence,
                    max_fallback_frames=3,
                    already_padded=False,
                )
                self._log(
                    on_log,
                    f"PaddleOCR bbox: gom/smooth/fallback {len(scan_detections)} subtitle regions tu {before_count} raw boxes.",
                )
            merged_detections.extend(scan_detections)
            result.warnings.extend(scan["warnings"])

            if debug_dir is not None:
                self._write_debug_artifacts(
                    frame_samples,
                    merged_detections,
                    debug_dir,
                    result=result,
                    fps=_debug_video_fps(result.sample_interval),
                    on_log=on_log,
                )

        for detection in merged_detections:
            if detection.region not in {"", "body"}:
                continue
            detection.region = classify_region(detection.bbox, canvas_height=height)
        if bottom_priority:
            merged_detections.sort(
                key=lambda item: (0 if item.region == "bottom" else 1, item.timestamp, item.bbox.y, item.bbox.x)
            )
        else:
            merged_detections.sort(key=lambda item: (item.timestamp, item.bbox.y, item.bbox.x))

        result.raw_detection_count = raw_count
        result.detections = merged_detections
        result.text_region_count = len(merged_detections)
        scanned_label = bytes.fromhex("c491c3a3207175c3a974").decode("utf-8")
        self._log(
            on_log,
            f"{scan_label}: {scanned_label} {result.frame_count} frame, phat hien {result.text_region_count} vung chu "
            f"tu {result.raw_detection_count} box tho.",
        )
        self._save_if_requested(result, output_json_path)
        return result

    def _extract_sample_frames(
        self,
        source: Path,
        workdir: Path,
        timestamps: list[float],
        *,
        source_fps: float = 0.0,
        source_bitrate: int = 0,
        duration_seconds: float = 0.0,
        result: OCRTextDetectionResult,
        on_log: LogCallback | None,
    ) -> list[tuple[Path, float]]:
        if _prefer_seek_extraction_for_sparse_high_bitrate(
            sample_count=len(timestamps),
            duration_seconds=duration_seconds,
            bitrate_bps=source_bitrate,
        ):
            self._log(
                on_log,
                "Frame extract: video bitrate cao, dung seek tung timestamp thay vi batch-decode ca video de tang toc.",
            )
            return self._extract_sample_frames_individually(source, workdir, timestamps, result=result, on_log=on_log)
        if len(timestamps) >= OCR_BATCH_FRAME_MIN_COUNT:
            try:
                samples = self._extract_sample_frames_batch(
                    source, workdir / "batch", timestamps, source_fps=source_fps
                )
                if samples:
                    self._log(
                        on_log,
                        f"Frame extract: batch extracted {len(samples)}/{len(timestamps)} frames with one FFmpeg run.",
                    )
                    return samples
            except Exception as exc:
                result.warnings.append(f"OCR batch frame extraction failed, fallback per-frame: {exc}")
                self._log(on_log, result.warnings[-1])
        return self._extract_sample_frames_individually(source, workdir, timestamps, result=result, on_log=on_log)

    def _extract_every_frame_samples(
        self,
        source: Path,
        output_dir: Path,
        *,
        fps: float,
        expected_count: int,
        result: OCRTextDetectionResult,
        on_log: LogCallback | None,
    ) -> list[tuple[Path, float]]:
        safe_fps = max(0.001, float(fps or 30.0))
        try:
            frame_paths = self.frame_extractor.extract_all_frames(
                str(source),
                str(output_dir),
                timeout_seconds=_all_frame_timeout(expected_count),
            )
        except Exception as exc:
            result.warnings.append(f"OCR all-frame extraction failed: {exc}")
            self._log(on_log, result.warnings[-1])
            return []
        self._log(on_log, f"OCR: extracted {len(frame_paths)}/{expected_count} frames for full-frame OCR.")
        return [(Path(path), index / safe_fps) for index, path in enumerate(frame_paths)]

    def _extract_sample_frames_batch(
        self, source: Path, output_dir: Path, timestamps: list[float], *, source_fps: float = 0.0
    ) -> list[tuple[Path, float]]:
        if source_fps > 0:
            selected_timestamps = _dedupe_timestamps_by_frame(timestamps, source_fps)
            frame_paths = self.frame_extractor.extract_frames_at_timestamps(
                str(source),
                str(output_dir),
                timestamps=selected_timestamps,
                fps=source_fps,
                timeout_seconds=_batch_frame_timeout(len(selected_timestamps)),
            )
            mapped = _map_batch_frames_to_timestamps(frame_paths, selected_timestamps)
        else:
            fps = _batch_frame_fps(timestamps)
            start_time = max(0.0, float(timestamps[0])) if timestamps else 0.0
            frame_paths = self.frame_extractor.extract_frames(
                str(source),
                str(output_dir),
                fps=fps,
                start_time=start_time,
                duration=_batch_frame_duration(timestamps, fps=fps),
                timeout_seconds=_batch_frame_timeout(len(timestamps)),
            )
            mapped = _map_batch_frames_to_timestamps(frame_paths, timestamps)
        minimum = max(1, int(len(timestamps) * 0.60))
        if len(mapped) < minimum:
            raise RuntimeError(f"only extracted {len(mapped)}/{len(timestamps)} frames")
        return [(Path(path), timestamp) for path, timestamp in mapped]

    def _extract_sample_frames_individually(
        self,
        source: Path,
        workdir: Path,
        timestamps: list[float],
        *,
        result: OCRTextDetectionResult,
        on_log: LogCallback | None,
    ) -> list[tuple[Path, float]]:
        samples: list[tuple[Path, float]] = []
        for index, timestamp in enumerate(timestamps, start=1):
            frame_path = workdir / f"frame_{index:06d}.png"
            try:
                self.frame_extractor.extract_frame(
                    str(source),
                    str(frame_path),
                    timestamp=timestamp,
                    timeout_seconds=OCR_FRAME_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                result.warnings.append(f"Khong trich duoc frame tai {timestamp:.2f}s: {exc}")
                self._log(on_log, result.warnings[-1])
                continue
            samples.append((frame_path, timestamp))
        return samples

    def _detect_frame_samples(
        self,
        frame_samples: list[tuple[Path, float]],
        adapter: OCRAdapter,
        *,
        min_confidence: float,
        canvas_width: int,
        canvas_height: int,
        padding: int,
        ocr_parallelism: int,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        if not frame_samples:
            return {"frame_count": 0, "raw_count": 0, "detections": [], "warnings": []}
        total = len(frame_samples)
        scan_label = _scan_progress_label(adapter)
        parallelism = _resolve_ocr_parallelism(ocr_parallelism, scan_every_frame=False, sample_count=total)
        if parallelism <= 1:
            return self._detect_frame_samples_sequential(
                frame_samples,
                adapter,
                min_confidence=min_confidence,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
                padding=padding,
                on_log=on_log,
            )

        self._log(on_log, f"{scan_label}: xu ly song song {parallelism} luong cho {total} frame.")
        thread_local = threading.local()

        def _worker(index: int, frame_path: Path, timestamp: float) -> tuple[int, int, list[TextDetection], str]:
            local_adapter = getattr(thread_local, "adapter", None)
            if local_adapter is None:
                local_adapter = _clone_adapter_for_thread(adapter)
                thread_local.adapter = local_adapter
            try:
                frame_boxes = local_adapter.detect_text(
                    str(frame_path), timestamp=timestamp, min_confidence=min_confidence
                )
                if _adapter_uses_paddle_subtitle_postprocess(local_adapter):
                    frame_detections = list(frame_boxes)
                else:
                    frame_detections = merge_frame_text_boxes(
                        frame_boxes,
                        canvas_width=canvas_width,
                        canvas_height=canvas_height,
                        padding=padding,
                    )
                return index, len(frame_boxes), frame_detections, ""
            except Exception as exc:
                return index, 0, [], f"OCR lỗi tại frame {timestamp:.2f}s: {exc}"

        raw_count = 0
        detections: list[TextDetection] = []
        warnings: list[str] = []
        completed = 0
        with ThreadPoolExecutor(max_workers=parallelism) as pool:
            futures = [
                pool.submit(_worker, index, frame_path, timestamp)
                for index, (frame_path, timestamp) in enumerate(frame_samples, start=1)
            ]
            for future in as_completed(futures):
                _index, frame_raw_count, frame_detections, warning = future.result()
                completed += 1
                raw_count += frame_raw_count
                detections.extend(frame_detections)
                if warning:
                    warnings.append(warning)
                    self._log(on_log, warning)
                if completed == total or completed % 20 == 0:
                    self._log(on_log, f"{scan_label}: scanned {completed}/{total} frames...")
        return {"frame_count": total, "raw_count": raw_count, "detections": detections, "warnings": warnings}

    def _detect_frame_samples_sequential(
        self,
        frame_samples: list[tuple[Path, float]],
        adapter: OCRAdapter,
        *,
        min_confidence: float,
        canvas_width: int,
        canvas_height: int,
        padding: int,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        raw_count = 0
        detections: list[TextDetection] = []
        warnings: list[str] = []
        total = len(frame_samples)
        scan_label = _scan_progress_label(adapter)
        for index, (frame_path, timestamp) in enumerate(frame_samples, start=1):
            try:
                frame_boxes = adapter.detect_text(str(frame_path), timestamp=timestamp, min_confidence=min_confidence)
            except Exception as exc:
                warning = f"OCR lỗi tại frame {timestamp:.2f}s: {exc}"
                warnings.append(warning)
                self._log(on_log, warning)
                continue
            raw_count += len(frame_boxes)
            if _adapter_uses_paddle_subtitle_postprocess(adapter):
                detections.extend(frame_boxes)
            else:
                detections.extend(
                    merge_frame_text_boxes(
                        frame_boxes,
                        canvas_width=canvas_width,
                        canvas_height=canvas_height,
                        padding=padding,
                    )
                )
            if index == total or index % 20 == 0:
                self._log(on_log, f"{scan_label}: scanned {index}/{total} frames...")
        return {"frame_count": total, "raw_count": raw_count, "detections": detections, "warnings": warnings}

    def _write_debug_artifacts(
        self,
        frame_samples: list[tuple[Path, float]],
        detections: list[TextDetection],
        output_root: Path,
        *,
        result: OCRTextDetectionResult,
        fps: float,
        on_log: LogCallback | None,
    ) -> None:
        if not frame_samples:
            return
        try:
            from PIL import Image, ImageDraw
        except Exception as exc:
            result.warnings.append(f"OCR debug: khong the ve bbox vi thieu Pillow: {exc}")
            self._log(on_log, result.warnings[-1])
            return
        try:
            output_root.mkdir(parents=True, exist_ok=True)
            debug_dir = output_root / f"bbox_{datetime.now(UTC):%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
            debug_dir.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            result.warnings.append(f"OCR debug: khong tao duoc thu muc debug bbox: {exc}")
            self._log(on_log, result.warnings[-1])
            return

        by_timestamp: dict[float, list[TextDetection]] = {}
        for detection in detections:
            by_timestamp.setdefault(round(float(detection.timestamp), 3), []).append(detection)

        written = 0
        for index, (frame_path, timestamp) in enumerate(frame_samples, start=1):
            try:
                with Image.open(frame_path) as image:
                    canvas = image.convert("RGB")
            except Exception as exc:
                result.warnings.append(f"OCR debug: khong doc duoc frame debug {frame_path}: {exc}")
                self._log(on_log, result.warnings[-1])
                continue
            draw = ImageDraw.Draw(canvas)
            for detection in by_timestamp.get(round(float(timestamp), 3), []):
                x1 = max(0, int(detection.bbox.x))
                y1 = max(0, int(detection.bbox.y))
                x2 = max(x1 + 1, int(detection.bbox.x + detection.bbox.w))
                y2 = max(y1 + 1, int(detection.bbox.y + detection.bbox.h))
                color = "#ffd166" if str(detection.source).endswith("fallback") else "#00e676"
                draw.rectangle((x1, y1, x2, y2), outline=color, width=3)
                label = f"{timestamp:.2f}s {detection.source} {detection.confidence:.0f}%"
                draw.text((x1, max(0, y1 - 18)), label, fill=color)
            output_path = debug_dir / f"frame_{index:06d}.png"
            canvas.save(output_path)
            written += 1

        if written <= 0:
            return
        result.debug_image_dir = str(debug_dir)
        result.debug_video_path = self._render_debug_video(debug_dir, image_count=written, fps=fps)
        self._log(on_log, f"OCR debug: da xuat {written} anh bbox -> {debug_dir}")
        if result.debug_video_path:
            self._log(on_log, f"OCR debug: da xuat video bbox -> {result.debug_video_path}")

    def _render_debug_video(self, image_dir: Path, *, image_count: int, fps: float) -> str:
        if image_count <= 0:
            return ""
        output_path = image_dir / "ocr_debug_bbox.mp4"
        ffmpeg = str(Path(self.ffmpeg_path)) if Path(self.ffmpeg_path).exists() else shutil.which(self.ffmpeg_path)
        if not ffmpeg:
            return ""
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-framerate",
            f"{max(0.1, float(fps or 1.0)):.3f}",
            "-i",
            str(image_dir / "frame_%06d.png"),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(output_path),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=max(20, min(180, image_count * 3)),
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if completed.returncode != 0 or not output_path.exists() or output_path.stat().st_size <= 0:
            return ""
        return str(output_path)

    @contextmanager
    def _temporary_frame_directory(self, output_json_path: str | Path | None) -> Iterator[str]:
        if output_json_path is None:
            temp_root = _writable_ocr_temp_root()
            if temp_root is None:
                temp_root = Path.cwd() / ".tmp" / "ocr_text_frames"
                temp_root.mkdir(parents=True, exist_ok=True)
            workdir = _create_unique_frame_workdir(temp_root)
            try:
                yield str(workdir)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
            return
        frame_root = Path(output_json_path).parent / "ocr_frames"
        frame_root.mkdir(parents=True, exist_ok=True)
        workdir = _create_unique_frame_workdir(frame_root)
        try:
            yield str(workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _save_if_requested(self, result: OCRTextDetectionResult, output_json_path: str | Path | None) -> None:
        if not output_json_path:
            return
        output = Path(output_json_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        result.json_path = str(output)
        output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


def parse_tesseract_tsv(tsv_text: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
    reader = csv.DictReader(io.StringIO(tsv_text), delimiter="\t")
    detections: list[TextDetection] = []
    for row in reader:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        confidence = _safe_float(row.get("conf"), -1.0)
        if confidence < min_confidence:
            continue
        x = _safe_int(row.get("left"), 0)
        y = _safe_int(row.get("top"), 0)
        width = _safe_int(row.get("width"), 0)
        height = _safe_int(row.get("height"), 0)
        if width <= 2 or height <= 2:
            continue
        detections.append(
            TextDetection(
                timestamp=float(timestamp),
                text=text,
                bbox=TextBBox(x=x, y=y, w=width, h=height),
                confidence=float(confidence),
            )
        )
    return detections


def default_ocr_adapter() -> OCRAdapter:
    rapid = RapidOCRAdapter()
    if rapid.available():
        return rapid
    return TesseractOCRAdapter()


def _writable_ocr_temp_root() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("AI_VIDEO_FACTORY_TEMP_DIR"):
        candidates.append(Path(str(os.environ["AI_VIDEO_FACTORY_TEMP_DIR"])))
    candidates.append(Path.cwd() / ".tmp" / "ocr_text_frames")
    for value in (os.environ.get("TMP"), os.environ.get("TEMP")):
        if value:
            candidates.append(Path(value))
    candidates.append(Path(tempfile.gettempdir()))
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            resolved = candidate.expanduser().absolute()
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            resolved.mkdir(parents=True, exist_ok=True)
            probe = resolved / f".write_probe_{uuid.uuid4().hex}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return resolved
        except OSError:
            continue
    return None


def _create_unique_frame_workdir(frame_root: Path) -> Path:
    for _ in range(100):
        candidate = frame_root / f"ocr_text_frames_{uuid.uuid4().hex[:12]}"
        try:
            candidate.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"Khong tao duoc thu muc frame tam trong {frame_root}")


def _metadata_bitrate_bps(metadata: Any, source: Path, duration_seconds: float) -> int:
    bitrate = _safe_int(getattr(metadata, "bitrate", 0), 0)
    if bitrate > 0:
        return bitrate
    duration = max(0.0, float(duration_seconds or 0.0))
    if duration <= 0:
        return 0
    try:
        return int(source.stat().st_size * 8 / duration)
    except OSError:
        return 0


def _prefer_seek_extraction_for_sparse_high_bitrate(
    *, sample_count: int, duration_seconds: float, bitrate_bps: int
) -> bool:
    count = max(0, int(sample_count or 0))
    duration = max(0.0, float(duration_seconds or 0.0))
    bitrate = max(0, int(bitrate_bps or 0))
    if count < OCR_BATCH_FRAME_MIN_COUNT or count > OCR_HIGH_BITRATE_SEEK_MAX_SAMPLES:
        return False
    if duration < 45.0 or bitrate < OCR_HIGH_BITRATE_SEEK_THRESHOLD_BPS:
        return False
    return duration / max(1, count) >= 1.5


def _resolve_ocr_parallelism(value: int, *, scan_every_frame: bool, sample_count: int = 0) -> int:
    requested = int(value or 0)
    if requested > 0:
        return max(1, min(8, requested))
    cpu_count = os.cpu_count() or 2
    if not scan_every_frame and int(sample_count or 0) >= 24:
        return max(2, min(4, int(sample_count or 0), cpu_count // 3 or 2))
    if not scan_every_frame:
        return 1
    return max(2, min(4, cpu_count // 3 or 2))


def _clone_adapter_for_thread(adapter: OCRAdapter) -> OCRAdapter:
    if isinstance(adapter, RapidOCRAdapter):
        return RapidOCRAdapter()
    if isinstance(adapter, TesseractOCRAdapter):
        return TesseractOCRAdapter(adapter.tesseract_path, adapter.languages)
    if isinstance(adapter, VisualTextRegionAdapter):
        return VisualTextRegionAdapter()
    if isinstance(adapter, PaddleOCRAdapter):
        return PaddleOCRAdapter(
            lang=adapter.lang,
            bottom_crop_ratio=adapter.bottom_crop_ratio,
            engine_factory=adapter._engine_factory,
        )
    return adapter


def _scan_progress_label(adapter: OCRAdapter) -> str:
    return "Visual bbox" if isinstance(adapter, VisualTextRegionAdapter) else "OCR"

def _adapter_uses_paddle_subtitle_postprocess(adapter: OCRAdapter) -> bool:
    return isinstance(adapter, PaddleOCRAdapter) or str(getattr(adapter, "name", "")).strip().lower() == "paddleocr"

def _resolve_ocr_debug_output_dir(
    debug_output_dir: str | Path | None,
    output_json_path: str | Path | None,
    *,
    enable_default: bool,
) -> Path | None:
    if debug_output_dir:
        return Path(debug_output_dir)
    if enable_default and output_json_path:
        return Path(output_json_path).parent / "ocr_debug"
    return None

def _debug_video_fps(sample_interval: float) -> float:
    interval = max(0.05, float(sample_interval or 1.0))
    return max(1.0, min(8.0, 1.0 / interval))


def _polygon_to_bbox(points: Any) -> TextBBox | None:
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except Exception:
        return None
    if not xs or not ys:
        return None
    left = int(max(0, min(xs)))
    top = int(max(0, min(ys)))
    right = int(max(xs))
    bottom = int(max(ys))
    return TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top))


def _classify_named_region(bbox: TextBBox, *, canvas_width: int, canvas_height: int) -> str:
    if canvas_width <= 0 or canvas_height <= 0:
        return "body"
    center_x = bbox.x + bbox.w / 2
    center_y = bbox.y + bbox.h / 2
    width_ratio = bbox.w / max(1.0, float(canvas_width))
    height_ratio = bbox.h / max(1.0, float(canvas_height))
    if canvas_width > canvas_height:
        if (
            center_y <= canvas_height * 0.62
            and 0.20 <= center_x / canvas_width <= 0.82
            and width_ratio >= 0.26
            and height_ratio >= 0.055
        ):
            return "title"
        if center_x >= canvas_width * 0.90 and height_ratio >= 0.12:
            return "side_overlay"
        if center_y >= canvas_height * 0.60:
            if center_y < canvas_height * 0.72:
                return "subtitle"
            if center_x <= canvas_width * 0.18:
                return "watermark_center"
            if center_x >= canvas_width * 0.82:
                return "watermark_right"
            return "subtitle"
        if center_y <= canvas_height * 0.25:
            return "top"
        return "body"
    if center_y >= canvas_height * 0.78:
        if center_x >= canvas_width * 0.55:
            return "watermark_right"
        return "watermark_center"
    if center_y >= canvas_height * 0.58:
        return "subtitle"
    if center_y <= canvas_height * 0.25:
        return "top"
    return "body"


def merge_frame_text_boxes(
    boxes: list[TextDetection],
    *,
    canvas_width: int,
    canvas_height: int,
    padding: int = 12,
) -> list[TextDetection]:
    merged: list[TextDetection] = []
    for item in sorted(
        boxes, key=lambda value: (classify_region(value.bbox, canvas_height=canvas_height), value.bbox.y, value.bbox.x)
    ):
        expanded = expand_detection_box(
            item,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            padding=_merge_padding_for_detection(
                item,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
                requested_padding=padding,
            ),
        )
        target = None
        for current in merged:
            if (current.region or "body") != (expanded.region or "body"):
                continue
            if boxes_should_merge(current.bbox, expanded.bbox):
                target = current
                break
        if target is None:
            merged.append(expanded)
            continue
        target.bbox = union_bbox(target.bbox, expanded.bbox)
        target.text = f"{target.text} {expanded.text}".strip()
        target.confidence = max(target.confidence, expanded.confidence)
        target.words += expanded.words
    return merged

def postprocess_paddle_subtitle_regions(
    detections: list[TextDetection],
    *,
    frame_timestamps: list[float],
    canvas_width: int,
    canvas_height: int,
    padding: int = 12,
    min_confidence: float = 45.0,
    max_fallback_frames: int = 3,
    already_padded: bool = False,
) -> list[TextDetection]:
    padding = max(8, min(20, int(padding or 12)))
    normalized = [item for item in detections if _is_paddle_subtitle_detection(item.bbox, canvas_width=canvas_width, canvas_height=canvas_height)]
    normalized = [item for item in normalized if float(item.confidence or 0.0) >= float(min_confidence or 0.0)]
    if not frame_timestamps or not normalized:
        return []

    by_timestamp: dict[float, list[TextDetection]] = {}
    for item in normalized:
        key = round(float(item.timestamp), 3)
        by_timestamp.setdefault(key, []).append(item)

    max_fallback_frames = max(0, int(max_fallback_frames or 0))
    output: list[TextDetection] = []
    previous_regions: list[TextDetection] = []
    missed_frames = 0

    for timestamp in frame_timestamps:
        frame_key = round(float(timestamp), 3)
        frame_regions = list(by_timestamp.get(frame_key, []))
        if frame_regions and not already_padded:
            frame_regions = merge_frame_text_boxes(
                frame_regions,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
                padding=padding,
            )
        elif frame_regions:
            frame_regions = sorted(frame_regions, key=lambda item: (item.bbox.y, item.bbox.x))

        if not frame_regions:
            if previous_regions and missed_frames < max_fallback_frames:
                output.extend(_clone_paddle_regions(previous_regions, timestamp=timestamp, source="paddleocr_fallback"))
                missed_frames += 1
            continue

        if previous_regions:
            frame_regions = _smooth_paddle_regions(previous_regions, frame_regions)
        previous_regions = [
            TextDetection(
                timestamp=float(timestamp),
                text="",
                bbox=TextBBox(item.bbox.x, item.bbox.y, item.bbox.w, item.bbox.h),
                confidence=float(item.confidence),
                source="paddleocr",
                region="subtitle",
                words=max(1, int(item.words or 1)),
            )
            for item in frame_regions
        ]
        for item in previous_regions:
            item.region = "subtitle"
            item.text = ""
            item.source = "paddleocr"
            item.timestamp = float(timestamp)
        output.extend(previous_regions)
        missed_frames = 0
    return output

def _smooth_paddle_regions(previous: list[TextDetection], current: list[TextDetection]) -> list[TextDetection]:
    if not previous:
        return list(current)
    prev_sorted = sorted(previous, key=lambda item: (item.bbox.y, item.bbox.x))
    cur_sorted = sorted(current, key=lambda item: (item.bbox.y, item.bbox.x))
    used: set[int] = set()
    smoothed: list[TextDetection] = []
    for index, item in enumerate(cur_sorted):
        best_index = None
        best_distance = None
        current_center = item.bbox.y + item.bbox.h / 2.0
        for prev_index, prev in enumerate(prev_sorted):
            if prev_index in used:
                continue
            prev_center = prev.bbox.y + prev.bbox.h / 2.0
            distance = abs(current_center - prev_center)
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_index = prev_index
        if best_index is None or best_distance is None:
            smoothed.append(item)
            continue
        used.add(best_index)
        prev = prev_sorted[best_index]
        bbox = _blend_paddle_bbox(prev.bbox, item.bbox, weight=0.60)
        if best_distance <= max(24.0, float(max(prev.bbox.h, item.bbox.h)) * 1.10):
            bbox = union_bbox(bbox, item.bbox)
        smoothed.append(
            TextDetection(
                timestamp=item.timestamp,
                text="",
                bbox=bbox,
                confidence=max(float(prev.confidence), float(item.confidence)),
                source=item.source or "paddleocr",
                region="subtitle",
                words=max(1, int(item.words or prev.words or 1)),
            )
        )
    return smoothed

def _clone_paddle_regions(regions: list[TextDetection], *, timestamp: float, source: str) -> list[TextDetection]:
    return [
        TextDetection(
            timestamp=float(timestamp),
            text="",
            bbox=TextBBox(region.bbox.x, region.bbox.y, region.bbox.w, region.bbox.h),
            confidence=float(region.confidence),
            source=source,
            region="subtitle",
            words=max(1, int(region.words or 1)),
        )
        for region in regions
    ]

def _blend_paddle_bbox(left: TextBBox, right: TextBBox, *, weight: float = 0.60) -> TextBBox:
    alpha = max(0.0, min(1.0, float(weight or 0.60)))
    x = round(left.x * (1.0 - alpha) + right.x * alpha)
    y = round(left.y * (1.0 - alpha) + right.y * alpha)
    w = round(left.w * (1.0 - alpha) + right.w * alpha)
    h = round(left.h * (1.0 - alpha) + right.h * alpha)
    return TextBBox(x=max(0, x), y=max(0, y), w=max(1, w), h=max(1, h))

def _is_paddle_subtitle_detection(bbox: TextBBox, *, canvas_width: int, canvas_height: int) -> bool:
    if canvas_width <= 0 or canvas_height <= 0:
        return bbox.w > 0 and bbox.h > 0
    if bbox.w <= 6 or bbox.h <= 6:
        return False
    width_ratio = bbox.w / max(1, canvas_width)
    height_ratio = bbox.h / max(1, canvas_height)
    center_x_ratio = (bbox.x + bbox.w / 2.0) / max(1, canvas_width)
    center_y_ratio = (bbox.y + bbox.h / 2.0) / max(1, canvas_height)
    if center_y_ratio < 0.54 or center_y_ratio > 0.99:
        return False
    if height_ratio < 0.015 or height_ratio > 0.14:
        return False
    if width_ratio < 0.03 or width_ratio > 0.98:
        return False
    if center_x_ratio < 0.04 or center_x_ratio > 0.96:
        return False
    return True

def _iter_paddleocr_items(raw_result: Any) -> list[Any]:
    if raw_result is None:
        return []
    if isinstance(raw_result, dict):
        boxes = raw_result.get("dt_polys") or raw_result.get("dt_boxes") or raw_result.get("boxes") or []
        texts = raw_result.get("rec_texts") or raw_result.get("texts") or []
        scores = raw_result.get("rec_scores") or raw_result.get("scores") or []
        items: list[Any] = []
        if isinstance(boxes, list):
            for index, points in enumerate(boxes):
                text = texts[index] if index < len(texts) else ""
                score = scores[index] if index < len(scores) else 0.0
                items.append([points, (text, score)])
        return items
    if isinstance(raw_result, (list, tuple)):
        if _is_paddleocr_item(raw_result):
            return [raw_result]
        if len(raw_result) == 1 and isinstance(raw_result[0], (list, tuple)) and raw_result[0]:
            if _is_paddleocr_item(raw_result[0]):
                return [raw_result[0]]
            first = raw_result[0][0]
            if _is_paddleocr_item(first):
                return list(raw_result[0])
        return list(raw_result)
    return []

def _is_paddleocr_item(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return False
    return _is_polygon_points(value[0])

def _is_polygon_points(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return False
    point_like = 0
    for point in value:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return False
        try:
            float(point[0])
            float(point[1])
        except (TypeError, ValueError):
            return False
        point_like += 1
    return point_like >= 2

def _parse_paddleocr_item(
    item: Any,
    *,
    timestamp: float,
    crop_top: int,
    min_confidence: float,
) -> TextDetection | None:
    points: Any = None
    text = ""
    confidence = 0.0
    if isinstance(item, dict):
        points = item.get("points") or item.get("dt_polys") or item.get("bbox") or item.get("box")
        text = str(item.get("text") or item.get("rec_text") or item.get("rec_texts") or "").strip()
        confidence = _safe_float(item.get("score", item.get("confidence", item.get("rec_score"))), 0.0)
    elif isinstance(item, (list, tuple)) and item:
        if len(item) >= 2 and isinstance(item[0], (list, tuple)):
            points = item[0]
            second = item[1]
            if isinstance(second, dict):
                text = str(second.get("text") or second.get("rec_text") or second.get("value") or "").strip()
                confidence = _safe_float(second.get("score", second.get("confidence", second.get("prob"))), 0.0)
            elif isinstance(second, (list, tuple)) and second:
                text = str(second[0] or "").strip()
                confidence = _safe_float(second[1] if len(second) > 1 else 0.0, 0.0)
            else:
                text = str(second or "").strip()
                confidence = _safe_float(item[2] if len(item) > 2 else 0.0, 0.0)
        elif len(item) >= 3:
            points = item[0]
            text = str(item[1] or "").strip()
            confidence = _safe_float(item[2], 0.0)
    if points is None:
        return None
    if confidence <= 1.5:
        confidence *= 100.0
    if confidence < float(min_confidence or 0.0):
        return None
    bbox = _points_to_bbox(points)
    if bbox is None:
        return None
    bbox.y += max(0, int(crop_top))
    return TextDetection(
        timestamp=float(timestamp),
        text="",
        bbox=bbox,
        confidence=float(confidence),
        source="paddleocr",
        region="subtitle",
        words=max(1, len(text.split())) if text else 1,
    )

def _points_to_bbox(points: Any) -> TextBBox | None:
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except Exception:
        return None
    if not xs or not ys:
        return None
    left = int(max(0, min(xs)))
    top = int(max(0, min(ys)))
    right = int(max(xs))
    bottom = int(max(ys))
    return TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top))


def _merge_padding_for_detection(
    detection: TextDetection,
    *,
    canvas_width: int,
    canvas_height: int,
    requested_padding: int,
) -> int:
    requested = max(0, int(requested_padding or 12))
    source = str(detection.source or "").strip().lower()
    if source not in {"visual", "visual_frame_text"} or str(detection.text or "").strip():
        return requested
    bbox = detection.bbox
    if canvas_width <= 0 or canvas_height <= 0 or bbox.w <= 0 or bbox.h <= 0:
        return min(requested, 8)
    region = str(detection.region or "").strip().lower()
    center_y_ratio = (float(bbox.y) + float(bbox.h) / 2.0) / float(canvas_height)
    if canvas_height > canvas_width and region in {"subtitle", "bottom"}:
        if 0.42 <= center_y_ratio <= 0.58:
            return min(requested, 4)
        return min(requested, 8)
    return min(requested, 8)


def expand_detection_box(
    detection: TextDetection,
    *,
    canvas_width: int,
    canvas_height: int,
    padding: int,
) -> TextDetection:
    source = str(detection.source or "").strip().lower()
    tight_visual = source in {"visual", "visual_frame_text"} and not str(detection.text or "").strip()
    min_pad = 0 if tight_visual else 8
    pad = max(min_pad, min(36, int(padding if padding is not None else 12)))
    left = max(0, detection.bbox.x - pad)
    top = max(0, detection.bbox.y - pad)
    right = detection.bbox.x + detection.bbox.w + pad
    bottom = detection.bbox.y + detection.bbox.h + pad
    if canvas_width > 0:
        right = min(canvas_width, right)
    if canvas_height > 0:
        bottom = min(canvas_height, bottom)
    return TextDetection(
        timestamp=detection.timestamp,
        text=detection.text,
        bbox=TextBBox(x=left, y=top, w=max(1, right - left), h=max(1, bottom - top)),
        confidence=detection.confidence,
        source=detection.source,
        region=detection.region,
        words=detection.words,
    )


def boxes_should_merge(left: TextBBox, right: TextBBox) -> bool:
    left_x2 = left.x + left.w
    left_y2 = left.y + left.h
    right_x2 = right.x + right.w
    right_y2 = right.y + right.h
    horizontal_gap = max(0, max(left.x, right.x) - min(left_x2, right_x2))
    vertical_gap = max(0, max(left.y, right.y) - min(left_y2, right_y2))
    overlap_width = max(0, min(left_x2, right_x2) - max(left.x, right.x))
    overlap_height = max(0, min(left_y2, right_y2) - max(left.y, right.y))
    if overlap_width > 0 and overlap_height > 0:
        return True
    same_line = vertical_gap <= max(8, int(min(left.h, right.h) * 0.25))
    return bool(same_line and horizontal_gap <= 36)


def union_bbox(left: TextBBox, right: TextBBox) -> TextBBox:
    x1 = min(left.x, right.x)
    y1 = min(left.y, right.y)
    x2 = max(left.x + left.w, right.x + right.w)
    y2 = max(left.y + left.h, right.y + right.h)
    return TextBBox(x=x1, y=y1, w=max(1, x2 - x1), h=max(1, y2 - y1))


def classify_region(bbox: TextBBox, *, canvas_height: int) -> str:
    if canvas_height <= 0:
        return "body"
    center_y = bbox.y + bbox.h / 2
    if center_y >= canvas_height * 0.58:
        return "bottom"
    if center_y <= canvas_height * 0.25:
        return "top"
    return "body"


def sample_timestamps_by_interval(
    duration: float,
    interval: float,
    *,
    start_offset: float = 0.0,
    end_offset: float = 0.05,
    include_tail: bool = True,
) -> list[float]:
    total = max(0.0, float(duration or 0.0))
    step = max(0.1, float(interval or 1.0))
    if total <= 0.05:
        return []
    start = max(0.0, min(max(0.0, total - 0.05), float(start_offset or 0.0)))
    last = max(0.0, total - max(0.05, float(end_offset or 0.05)))
    if last < start:
        midpoint = max(0.0, min(max(0.0, total - 0.05), total / 2.0))
        return [round(midpoint, 3)]
    values: list[float] = []
    cursor = start
    while cursor <= last + 0.0001:
        values.append(round(cursor, 3))
        cursor += step
    if include_tail and values and values[-1] < last and total > step:
        values.append(round(last, 3))
    return values or [round(start, 3)]


def sample_timestamps_from_windows(
    duration: float,
    windows: list[dict[str, float]],
    *,
    interval: float,
    padding: float = 0.18,
) -> list[float]:
    total = max(0.0, float(duration or 0.0))
    step = max(0.18, float(interval or 0.5))
    if total <= 0.05:
        return []
    values: set[float] = set()
    for window in windows or []:
        if not isinstance(window, dict):
            continue
        start = _safe_float(window.get("start_time", window.get("start", 0.0)), 0.0)
        end = _safe_float(window.get("end_time", window.get("end", 0.0)), 0.0)
        if end <= start:
            continue
        start = max(0.0, start - max(0.0, float(padding or 0.0)))
        end = min(total, end + max(0.0, float(padding or 0.0)))
        cursor = start
        while cursor <= end + 0.0001:
            values.add(round(max(0.0, min(total - 0.02, cursor)), 3))
            cursor += step
        values.add(round(max(0.0, min(total - 0.02, (start + end) / 2.0)), 3))
        values.add(round(max(0.0, min(total - 0.02, end)), 3))
    return sorted(values)


def _smart_scan_timestamps_from_windows(
    duration: float,
    windows: list[dict[str, float]],
    *,
    interval: float,
    max_frames: int = 0,
    padding: float = 0.18,
) -> list[float]:
    window_timestamps = sample_timestamps_from_windows(duration, windows, interval=interval, padding=padding)
    gap_timestamps = _sample_gap_timestamps_from_windows(duration, windows, interval=interval, padding=padding)
    limit = max(0, int(max_frames or 0))
    if limit <= 0:
        return sorted({*window_timestamps, *gap_timestamps})
    combined = sorted({*window_timestamps, *gap_timestamps})
    if len(combined) <= limit:
        return combined
    if not gap_timestamps:
        return _evenly_limit_timestamps(window_timestamps, limit)
    gap_anchors = _sample_gap_anchor_timestamps_from_windows(duration, windows, interval=interval, padding=padding)
    window_anchors = _sample_window_anchor_timestamps_from_windows(duration, windows, padding=padding)
    protected = set(gap_anchors) | set(window_anchors)
    if len(protected) >= limit:
        return _evenly_limit_timestamps(sorted(protected), limit)
    remaining_budget = max(0, limit - len(protected))
    remaining = [timestamp for timestamp in combined if timestamp not in protected]
    kept_remaining = _evenly_limit_timestamps(remaining, remaining_budget) if remaining_budget else []
    return sorted({*protected, *kept_remaining})


def _sample_window_anchor_timestamps_from_windows(
    duration: float,
    windows: list[dict[str, float]],
    *,
    padding: float = 0.18,
) -> list[float]:
    total = max(0.0, float(duration or 0.0))
    if total <= 0.05:
        return []
    anchors: set[float] = set()
    for start, end in _normalized_scan_windows(total, windows, padding=padding):
        anchors.add(round(max(0.0, min(total - 0.02, (start + end) / 2.0)), 3))
    return sorted(anchors)


def _sample_gap_anchor_timestamps_from_windows(
    duration: float,
    windows: list[dict[str, float]],
    *,
    interval: float,
    padding: float = 0.18,
) -> list[float]:
    total = max(0.0, float(duration or 0.0))
    if total <= 0.05:
        return []
    coverage = _normalized_scan_windows(total, windows, padding=padding)
    if not coverage:
        return []
    step = max(0.18, float(interval or 0.5))
    gap_step = max(2.0, min(3.0, step * 3.0))
    min_gap = max(2.4, gap_step * 1.2)
    anchors: set[float] = set()

    def add_anchor(value: float) -> None:
        anchors.add(round(max(0.0, min(total - 0.02, float(value))), 3))

    gaps: list[tuple[float, float]] = []
    for (_left_start, left_end), (right_start, _right_end) in zip(coverage, coverage[1:], strict=False):
        gaps.append((left_end, right_start))

    for left, right in gaps:
        gap = max(0.0, right - left)
        if gap < min_gap:
            continue
        add_anchor(_gap_grid_anchor(left, right, gap_step, fraction=0.5))
        add_anchor(left + gap_step * 0.5)
        add_anchor(right - gap_step * 0.5)
    return sorted(anchors)


def _gap_grid_anchor(left: float, right: float, gap_step: float, *, fraction: float) -> float:
    target = float(left) + max(0.0, float(right) - float(left)) * max(0.0, min(1.0, float(fraction)))
    cursor = float(left) + max(0.18, float(gap_step or 0.18)) * 0.5
    best = cursor
    while cursor <= float(right) - 0.20:
        if abs(cursor - target) < abs(best - target):
            best = cursor
        cursor += max(0.18, float(gap_step or 0.18))
    return best


def _sample_gap_timestamps_from_windows(
    duration: float,
    windows: list[dict[str, float]],
    *,
    interval: float,
    padding: float = 0.18,
) -> list[float]:
    total = max(0.0, float(duration or 0.0))
    if total <= 0.05:
        return []
    coverage = _normalized_scan_windows(total, windows, padding=padding)
    if not coverage:
        return []
    step = max(0.18, float(interval or 0.5))
    gap_step = max(2.0, min(3.0, step * 3.0))
    min_gap = max(2.4, gap_step * 1.2)
    values: set[float] = set()
    gaps: list[tuple[float, float, bool]] = []
    first_start = coverage[0][0]
    if first_start > 0.12:
        gaps.append((0.12, first_start, False))
    for (_left_start, left_end), (right_start, _right_end) in zip(coverage, coverage[1:], strict=False):
        gaps.append((left_end, right_start, True))
    last_end = coverage[-1][1]
    tail_end = max(0.0, total - 0.30)
    if tail_end > last_end:
        gaps.append((last_end, tail_end, False))
    for left, right, is_internal in gaps:
        gap = max(0.0, right - left)
        if gap < min_gap:
            continue
        if not is_internal:
            values.add(round(max(0.0, min(total - 0.02, (left + right) / 2.0)), 3))
            continue
        cursor = left + gap_step * 0.5
        while cursor <= right - 0.20:
            values.add(round(max(0.0, min(total - 0.02, cursor)), 3))
            cursor += gap_step
        values.add(round(max(0.0, min(total - 0.02, (left + right) / 2.0)), 3))
    return sorted(values)


def _normalized_scan_windows(
    total: float, windows: list[dict[str, float]], *, padding: float
) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for window in windows or []:
        if not isinstance(window, dict):
            continue
        start = _safe_float(window.get("start_time", window.get("start", 0.0)), 0.0)
        end = _safe_float(window.get("end_time", window.get("end", 0.0)), 0.0)
        if end <= start:
            continue
        start = max(0.0, start - max(0.0, float(padding or 0.0)))
        end = min(total, end + max(0.0, float(padding or 0.0)))
        if end <= start:
            continue
        if merged and start <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _evenly_limit_timestamps(timestamps: list[float], max_frames: int) -> list[float]:
    limit = max(1, int(max_frames or 1))
    if len(timestamps) <= limit:
        return list(timestamps)
    if limit == 1:
        return [timestamps[len(timestamps) // 2]]
    last_index = len(timestamps) - 1
    selected: list[float] = []
    seen: set[int] = set()
    for index in range(limit):
        source_index = round(index * last_index / max(1, limit - 1))
        source_index = max(0, min(last_index, int(source_index)))
        if source_index in seen:
            continue
        seen.add(source_index)
        selected.append(timestamps[source_index])
    return selected


def _effective_sample_interval(timestamps: list[float], *, fallback: float) -> float:
    values = sorted({round(float(timestamp), 3) for timestamp in timestamps})
    gaps = [right - left for left, right in zip(values, values[1:], strict=False) if right > left]
    if not gaps:
        return max(0.1, float(fallback or 1.0))
    gaps.sort()
    middle = len(gaps) // 2
    interval = gaps[middle] if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2.0
    return max(0.1, round(float(interval), 3))


def _evenly_limit_items(items: list[Any], max_items: int) -> list[Any]:
    limit = max(1, int(max_items or 1))
    if len(items) <= limit:
        return list(items)
    if limit == 1:
        return [items[len(items) // 2]]
    last_index = len(items) - 1
    selected: list[Any] = []
    seen: set[int] = set()
    for index in range(limit):
        source_index = round(index * last_index / max(1, limit - 1))
        source_index = max(0, min(last_index, int(source_index)))
        if source_index in seen:
            continue
        seen.add(source_index)
        selected.append(items[source_index])
    return selected


def _map_batch_frames_to_timestamps(frame_paths: list[str], timestamps: list[float]) -> list[tuple[str, float]]:
    if not frame_paths or not timestamps:
        return []
    count = min(len(frame_paths), len(timestamps))
    selected_paths = _evenly_limit_items(list(frame_paths), count)
    selected_timestamps = _evenly_limit_timestamps(timestamps, count)
    return list(zip(selected_paths, selected_timestamps, strict=False))


def _dedupe_timestamps_by_frame(timestamps: list[float], fps: float) -> list[float]:
    safe_fps = max(0.001, float(fps or 0.0))
    selected: list[float] = []
    seen: set[int] = set()
    for timestamp in timestamps:
        frame_number = max(0, int(round(max(0.0, float(timestamp)) * safe_fps)))
        if frame_number in seen:
            continue
        seen.add(frame_number)
        selected.append(timestamp)
    return selected


def _batch_frame_fps(timestamps: list[float]) -> float:
    if len(timestamps) <= 1:
        return 1.0
    span = max(0.1, float(timestamps[-1]) - float(timestamps[0]))
    return max(0.05, min(30.0, len(timestamps) / span))


def _batch_frame_duration(timestamps: list[float], *, fps: float) -> float:
    if len(timestamps) <= 1:
        return max(0.1, 1.0 / max(0.001, fps))
    span = max(0.1, float(timestamps[-1]) - float(timestamps[0]))
    return span + max(0.05, min(15.0, 1.5 / max(0.001, fps)))


def _batch_frame_timeout(frame_count: int) -> int:
    return max(30, min(300, 30 + int(max(1, frame_count) * 1.5)))


def _all_frame_timeout(frame_count: int) -> int:
    return max(120, min(3600, 60 + int(max(1, frame_count) * 0.25)))


def _detect_visual_text_bands(
    glyph_mask: Any,
    *,
    timestamp: float,
    region: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    min_width: int,
    min_height: int,
    vertical_mask: Any | None = None,
    horizontal_mask: Any | None = None,
    canvas_width: int = 0,
    canvas_height: int = 0,
) -> list[TextDetection]:
    try:
        import numpy as np
    except Exception:
        return []
    height, width = glyph_mask.shape
    x1 = max(0, min(width - 1, int(x1)))
    x2 = max(x1 + 1, min(width, int(x2)))
    y1 = max(0, min(height - 1, int(y1)))
    y2 = max(y1 + 1, min(height, int(y2)))
    zone = glyph_mask[y1:y2, x1:x2]
    if zone.size == 0:
        return []
    vertical_zone = vertical_mask[y1:y2, x1:x2] if vertical_mask is not None else zone
    horizontal_zone = horizontal_mask[y1:y2, x1:x2] if horizontal_mask is not None else zone

    row_density = zone.mean(axis=1)
    threshold = max(0.010, float(row_density.mean() + row_density.std() * 1.15))
    active_rows = np.where(row_density > threshold)[0]
    detections: list[TextDetection] = []
    row_gap = _visual_row_cluster_gap(region, y2 - y1)
    for start_row, end_row in _cluster_indices(active_rows, max_gap=row_gap):
        band = zone[start_row : end_row + 1, :]
        if band.size == 0:
            continue
        col_density = band.mean(axis=0)
        col_threshold = max(0.004, float(col_density.mean() + col_density.std() * 0.5))
        active_cols = np.where(col_density > col_threshold)[0]
        if len(active_cols) == 0:
            continue
        column_gap = _visual_column_cluster_gap(region, x2 - x1)
        for start_col, end_col in _cluster_indices(active_cols, max_gap=column_gap):
            left = int(start_col) + x1
            right = int(end_col) + x1 + 1
            top = int(start_row) + y1
            bottom = int(end_row) + y1 + 1
            box_width = right - left
            box_height = bottom - top
            if box_width < min_width or box_height < min_height:
                continue
            local_mask = zone[start_row : end_row + 1, start_col : end_col + 1]
            local_vertical = vertical_zone[start_row : end_row + 1, start_col : end_col + 1]
            local_horizontal = horizontal_zone[start_row : end_row + 1, start_col : end_col + 1]
            if not _looks_like_visual_text_candidate(
                local_mask,
                local_vertical,
                local_horizontal,
                box_width=box_width,
                box_height=box_height,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
            ):
                continue
            confidence = max(
                45.0,
                min(
                    94.0,
                    50.0
                    + float(row_density[start_row : end_row + 1].max()) * 220.0
                    + min(0.18, float(local_mask.mean())) * 80.0,
                ),
            )
            detections.append(
                TextDetection(
                    timestamp=float(timestamp),
                    text="",
                    bbox=TextBBox(x=left, y=top, w=box_width, h=box_height),
                    confidence=confidence,
                    source="visual",
                    region=region,
                    words=0,
                )
            )
    return detections


def _visual_column_cluster_gap(region: str, zone_width: int) -> int:
    if str(region or "").lower() == "subtitle":
        return max(18, min(42, int(max(1, zone_width) * 0.035)))
    return 20


def _visual_row_cluster_gap(region: str, zone_height: int) -> int:
    if str(region or "").lower() == "side_overlay":
        return max(28, min(52, int(max(1, zone_height) * 0.12)))
    return 4


def _looks_like_visual_text_candidate(
    glyph_mask: Any,
    vertical_mask: Any,
    horizontal_mask: Any,
    *,
    box_width: int,
    box_height: int,
    canvas_width: int,
    canvas_height: int,
) -> bool:
    try:
        import numpy as np
    except Exception:
        return True
    if getattr(glyph_mask, "size", 0) == 0:
        return False
    density = float(glyph_mask.mean())
    if density < 0.010:
        return False
    vertical_density = float(vertical_mask.mean()) if getattr(vertical_mask, "size", 0) else density
    horizontal_density = float(horizontal_mask.mean()) if getattr(horizontal_mask, "size", 0) else density
    aspect = float(box_width) / max(1.0, float(box_height))

    # Long bright scene edges often have almost no vertical strokes. Real
    # captions keep a mix of vertical and horizontal edges from glyph shapes.
    if aspect > 12.0 and horizontal_density > 0 and vertical_density < horizontal_density * 0.35:
        return False

    if canvas_width > 0 and canvas_height > 0:
        width_ratio = float(box_width) / float(canvas_width)
        height_ratio = float(box_height) / float(canvas_height)
        if width_ratio > 0.92 and height_ratio < 0.035 and vertical_density < max(0.010, horizontal_density * 0.65):
            return False
        if aspect > 45.0 and box_height < max(10.0, canvas_height * 0.028) and density < 0.10:
            return False

    col_density = glyph_mask.mean(axis=0)
    col_presence = col_density > max(0.004, density * 0.20)
    active_cols = np.where(col_presence)[0]
    if len(active_cols) == 0:
        return False
    runs = [end - start + 1 for start, end in _cluster_indices(active_cols, max_gap=2)]
    longest_run = max(runs) if runs else 0
    if aspect > 30.0 and longest_run > box_width * 0.55 and vertical_density < horizontal_density * 0.80:
        return False
    return not (len(runs) <= 1 and aspect > 18.0 and canvas_width > 0 and box_width > canvas_width * 0.25)


def _cluster_indices(values: Any, *, max_gap: int) -> list[tuple[int, int]]:
    items = [int(value) for value in values]
    if not items:
        return []
    clusters: list[tuple[int, int]] = []
    start = previous = items[0]
    for value in items[1:]:
        if value - previous <= max_gap:
            previous = value
            continue
        clusters.append((start, previous))
        start = previous = value
    clusters.append((start, previous))
    return clusters


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default
