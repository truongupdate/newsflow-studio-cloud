from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.frame_extractor import FrameExtractor
from app.core.models.errors import ValidationError
from app.core.ocr_text_detector import RapidOCRAdapter, TesseractOCRAdapter, TextDetection, VisualTextRegionAdapter
from app.core.services.ffmpeg_service import FfmpegService

LogCallback = Callable[[str], None]


@dataclass(slots=True)
class TextDetectionBox:
    timestamp: float
    text: str
    bbox: dict[str, int]
    confidence: float
    in_bottom_region: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HardTextDetectionSummary:
    engine: str = ""
    sampled_frames: int = 0
    detection_count: int = 0
    bottom_detection_count: int = 0
    likely_hardcoded_text: bool | None = None
    warnings: list[str] = field(default_factory=list)
    detections: list[TextDetectionBox] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["detections"] = [item.to_dict() for item in self.detections]
        return data


@dataclass(slots=True)
class VideoAnalysis:
    input_path: str
    analyzed_at: str
    duration: float
    width: int | None
    height: int | None
    fps: float | None
    format_name: str
    container_bitrate: int | None
    video_bitrate: int | None
    audio_bitrate: int | None
    audio_sample_rate: int | None
    audio_track_count: int
    has_audio: bool
    video_streams: list[dict[str, Any]]
    audio_streams: list[dict[str, Any]]
    subtitle_streams: list[dict[str, Any]]
    hard_text_detection: HardTextDetectionSummary
    metadata_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["hard_text_detection"] = self.hard_text_detection.to_dict()
        return data


class _ResolvedTesseractAdapter(TesseractOCRAdapter):
    def resolved_path(self) -> str:
        return self.tesseract_path


class VideoAnalyzer:
    def __init__(
        self,
        *,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        tesseract_path: str = "tesseract",
    ):
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.tesseract_path = tesseract_path or "tesseract"
        self.ffmpeg = FfmpegService(self.ffmpeg_path, self.ffprobe_path)
        self.frame_extractor = FrameExtractor(self.ffmpeg_path)

    def analyze(
        self,
        video_path: str,
        *,
        output_dir: str | Path | None = None,
        sample_count: int = 5,
        min_confidence: float = 45.0,
        on_log: LogCallback | None = None,
    ) -> VideoAnalysis:
        source = self.ffmpeg.validate_input_file(video_path, known_media_only=True, min_size_bytes=32)
        if not self._binary_exists(self.ffprobe_path):
            raise ValidationError(
                f"Không tìm thấy ffprobe: {self.ffprobe_path}. Hãy cài FFmpeg hoặc cấu hình đúng đường dẫn ffprobe."
            )

        self._log(on_log, f"Phân tích video đầu vào bằng ffprobe: {source}")
        probe = self.ffmpeg.probe_json(str(source), compact=False)
        analysis = self._analysis_from_probe(str(source), probe)
        self.ffmpeg.validate_media_metadata(self.ffmpeg.probe(str(source)), require_video=True, require_audio=False)

        analysis.hard_text_detection = self._detect_basic_hard_text_with_adapter(
            str(source),
            duration=analysis.duration,
            width=int(analysis.width or 0),
            height=int(analysis.height or 0),
            sample_count=sample_count,
            min_confidence=min_confidence,
            frame_temp_root=Path(output_dir) if output_dir is not None else None,
            on_log=on_log,
        )

        if output_dir is not None:
            analysis.metadata_path = str(self.save_analysis(analysis, output_dir=Path(output_dir)))
        self._log(on_log, format_video_analysis_summary(analysis))
        if analysis.metadata_path:
            self._log(on_log, f"Đã lưu metadata video: {analysis.metadata_path}")
        return analysis

    def save_analysis(self, analysis: VideoAnalysis, *, output_dir: Path) -> Path:
        metadata_dir = output_dir / "metadata"
        metadata_dir.mkdir(parents=True, exist_ok=True)
        output_path = metadata_dir / f"{_safe_name(Path(analysis.input_path).stem)}_video_analysis.json"
        analysis.metadata_path = str(output_path)
        output_path.write_text(json.dumps(analysis.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output_path

    def _analysis_from_probe(self, input_path: str, probe: dict[str, Any]) -> VideoAnalysis:
        streams = [item for item in probe.get("streams") or [] if isinstance(item, dict)]
        format_data = probe.get("format") if isinstance(probe.get("format"), dict) else {}
        video_streams = [item for item in streams if item.get("codec_type") == "video"]
        audio_streams = [item for item in streams if item.get("codec_type") == "audio"]
        subtitle_streams = [item for item in streams if item.get("codec_type") == "subtitle"]
        first_video = video_streams[0] if video_streams else {}
        first_audio = audio_streams[0] if audio_streams else {}
        video_bitrate = _safe_int(first_video.get("bit_rate")) or _safe_int(format_data.get("bit_rate"))
        audio_bitrate = _sum_known_ints(item.get("bit_rate") for item in audio_streams)
        return VideoAnalysis(
            input_path=input_path,
            analyzed_at=datetime.now(UTC).isoformat(),
            duration=_first_float(format_data.get("duration"), *(item.get("duration") for item in streams)) or 0.0,
            width=_safe_int(first_video.get("width")),
            height=_safe_int(first_video.get("height")),
            fps=_parse_ratio(first_video.get("avg_frame_rate") or first_video.get("r_frame_rate")),
            format_name=str(format_data.get("format_name") or ""),
            container_bitrate=_safe_int(format_data.get("bit_rate")),
            video_bitrate=video_bitrate,
            audio_bitrate=audio_bitrate,
            audio_sample_rate=_safe_int(first_audio.get("sample_rate")),
            audio_track_count=len(audio_streams),
            has_audio=bool(audio_streams),
            video_streams=[_compact_stream(item) for item in video_streams],
            audio_streams=[_compact_stream(item) for item in audio_streams],
            subtitle_streams=[_compact_stream(item) for item in subtitle_streams],
            hard_text_detection=HardTextDetectionSummary(),
        )

    def _detect_basic_hard_text(
        self,
        video_path: str,
        *,
        duration: float,
        width: int,
        height: int,
        sample_count: int,
        min_confidence: float,
        frame_temp_root: Path | None = None,
        on_log: LogCallback | None,
    ) -> HardTextDetectionSummary:
        summary = HardTextDetectionSummary()
        if duration <= 0 or width <= 0 or height <= 0:
            summary.warnings.append("Không đủ metadata duration/resolution để quét chữ trên frame.")
            return summary
        if not self._binary_exists(self.ffmpeg_path):
            summary.warnings.append(
                f"Không tìm thấy ffmpeg: {self.ffmpeg_path}. Bỏ qua trích frame để kiểm tra chữ cứng."
            )
            self._log(on_log, summary.warnings[-1])
            return summary

        timestamps = _sample_timestamps(duration, max(1, int(sample_count or 5)))
        tesseract = self._resolve_tesseract_path()
        if not tesseract:
            summary.likely_hardcoded_text = None
            summary.warnings.append("Không tìm thấy Tesseract OCR, đã bỏ qua đọc chữ trên frame mẫu.")
            self._log(on_log, summary.warnings[-1])
        else:
            summary.engine = tesseract

        detections: list[TextDetectionBox] = []
        with self._temporary_frame_directory(frame_temp_root) as tmp_dir:
            workdir = Path(tmp_dir)
            for index, timestamp in enumerate(timestamps, start=1):
                frame_path = workdir / f"frame_{index:03d}.png"
                try:
                    self.frame_extractor.extract_frame(video_path, str(frame_path), timestamp=timestamp)
                    summary.sampled_frames += 1
                except Exception as exc:
                    summary.warnings.append(f"Không trích được frame tại {timestamp:.2f}s: {exc}")
                    self._log(on_log, summary.warnings[-1])
                    continue
                if tesseract:
                    detections.extend(
                        self._ocr_frame(
                            frame_path,
                            timestamp=timestamp,
                            tesseract_path=tesseract,
                            width=width,
                            height=height,
                            min_confidence=min_confidence,
                        )
                    )
        summary.detections = detections[:100]
        summary.detection_count = len(detections)
        summary.bottom_detection_count = sum(1 for item in detections if item.in_bottom_region)
        if tesseract:
            summary.likely_hardcoded_text = summary.bottom_detection_count > 0 or summary.detection_count >= max(
                2, summary.sampled_frames // 2
            )
        self._log(
            on_log,
            f"Phân tích frame: đã quét {summary.sampled_frames} frame, phát hiện {summary.detection_count} box chữ "
            f"({summary.bottom_detection_count} box ở vùng dưới).",
        )
        return summary

    def _detect_basic_hard_text_with_adapter(
        self,
        video_path: str,
        *,
        duration: float,
        width: int,
        height: int,
        sample_count: int,
        min_confidence: float,
        frame_temp_root: Path | None = None,
        on_log: LogCallback | None,
    ) -> HardTextDetectionSummary:
        summary = HardTextDetectionSummary()
        if duration <= 0 or width <= 0 or height <= 0:
            summary.warnings.append("Không đủ metadata duration/resolution để quét chữ trên frame.")
            return summary
        if not self._binary_exists(self.ffmpeg_path):
            summary.warnings.append(
                f"Không tìm thấy ffmpeg: {self.ffmpeg_path}. Bỏ qua trích frame để kiểm tra chữ cứng."
            )
            self._log(on_log, summary.warnings[-1])
            return summary

        adapter = self._analysis_ocr_adapter(summary, on_log=on_log)
        if adapter is None:
            summary.likely_hardcoded_text = None
            return summary
        summary.engine = getattr(adapter, "name", "unknown")

        detections: list[TextDetectionBox] = []
        timestamps = _sample_timestamps(duration, max(1, int(sample_count or 5)))
        with self._temporary_frame_directory(frame_temp_root) as tmp_dir:
            workdir = Path(tmp_dir)
            for index, timestamp in enumerate(timestamps, start=1):
                frame_path = workdir / f"frame_{index:03d}.png"
                try:
                    self.frame_extractor.extract_frame(video_path, str(frame_path), timestamp=timestamp)
                    summary.sampled_frames += 1
                except Exception as exc:
                    summary.warnings.append(f"Không trích được frame tại {timestamp:.2f}s: {exc}")
                    self._log(on_log, summary.warnings[-1])
                    continue
                try:
                    frame_detections = adapter.detect_text(
                        str(frame_path), timestamp=timestamp, min_confidence=min_confidence
                    )
                except Exception as exc:
                    summary.warnings.append(f"OCR phân tích frame lỗi tại {timestamp:.2f}s: {exc}")
                    self._log(on_log, summary.warnings[-1])
                    continue
                detections.extend(_analysis_boxes_from_detections(frame_detections, width=width, height=height))

        summary.detections = detections[:100]
        summary.detection_count = len(detections)
        summary.bottom_detection_count = sum(1 for item in detections if item.in_bottom_region)
        summary.likely_hardcoded_text = summary.bottom_detection_count > 0 or summary.detection_count >= max(
            2, summary.sampled_frames // 2
        )
        self._log(
            on_log,
            f"Phân tích frame bằng {summary.engine}: đã quét {summary.sampled_frames} frame, "
            f"phát hiện {summary.detection_count} box chữ ({summary.bottom_detection_count} box ở vùng dưới).",
        )
        return summary

    def _analysis_ocr_adapter(
        self,
        summary: HardTextDetectionSummary,
        *,
        on_log: LogCallback | None,
    ) -> TesseractOCRAdapter | RapidOCRAdapter | VisualTextRegionAdapter | None:
        tesseract = self._resolve_tesseract_path()
        if tesseract:
            return _ResolvedTesseractAdapter(tesseract_path=tesseract)

        visual = VisualTextRegionAdapter()
        if visual.available():
            summary.warnings.append(
                "Phan tich nhanh: dung visual detector de tim vung chu tren frame mau, khong doc OCR nang."
            )
            self._log(on_log, summary.warnings[-1])
            return visual

        rapid = RapidOCRAdapter()
        if rapid.available():
            summary.warnings.append("Không tìm thấy Tesseract OCR; dùng RapidOCR để đọc chữ trên frame mẫu.")
            self._log(on_log, summary.warnings[-1])
            return rapid

        visual = VisualTextRegionAdapter()
        if visual.available():
            summary.warnings.append(
                "Không tìm thấy Tesseract/RapidOCR; dùng visual detector để tìm vùng chữ trên frame mẫu."
            )
            self._log(on_log, summary.warnings[-1])
            return visual

        summary.warnings.append("Không tìm thấy OCR engine hoặc visual detector để kiểm tra chữ trên frame mẫu.")
        self._log(on_log, summary.warnings[-1])
        return None

    def _ocr_frame(
        self,
        frame_path: Path,
        *,
        timestamp: float,
        tesseract_path: str,
        width: int,
        height: int,
        min_confidence: float,
    ) -> list[TextDetectionBox]:
        command = [tesseract_path, str(frame_path), "stdout", "--psm", "6", "tsv"]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=45,
            )
        except Exception:
            return []
        if completed.returncode != 0:
            return []
        return _parse_tesseract_tsv(
            completed.stdout or "", timestamp=timestamp, width=width, height=height, min_confidence=min_confidence
        )

    def _resolve_tesseract_path(self) -> str:
        if Path(self.tesseract_path).exists():
            return str(Path(self.tesseract_path))
        resolved = shutil.which(self.tesseract_path)
        return str(resolved) if resolved else ""

    def _binary_exists(self, binary: str) -> bool:
        return bool(Path(binary).exists() or shutil.which(binary))

    @contextmanager
    def _temporary_frame_directory(self, output_dir: Path | None) -> Iterator[str]:
        if output_dir is None:
            with tempfile.TemporaryDirectory(prefix="video_analysis_frames_") as tmp_dir:
                yield tmp_dir
            return
        frame_root = Path(output_dir) / "work" / "analysis_frames"
        frame_root.mkdir(parents=True, exist_ok=True)
        workdir: Path | None = None
        for _ in range(100):
            candidate = frame_root / f"video_analysis_frames_{uuid.uuid4().hex[:12]}"
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            workdir = candidate
            break
        if workdir is None:
            raise RuntimeError(f"Khong tao duoc thu muc frame tam trong {frame_root}")
        try:
            yield str(workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


def format_video_analysis_summary(analysis: VideoAnalysis) -> str:
    resolution = f"{analysis.width}x{analysis.height}" if analysis.width and analysis.height else "unknown"
    fps = f"{analysis.fps:.2f}fps" if analysis.fps else "unknown fps"
    video_bitrate = _kbps(analysis.video_bitrate)
    audio_bitrate = _kbps(analysis.audio_bitrate)
    sample_rate = f"{analysis.audio_sample_rate}Hz" if analysis.audio_sample_rate else "unknown Hz"
    hard_text = analysis.hard_text_detection.likely_hardcoded_text
    hard_text_text = (
        "có khả năng có chữ/phụ đề cứng"
        if hard_text is True
        else "chưa xác định chữ cứng"
        if hard_text is None
        else "chưa thấy chữ cứng rõ ràng"
    )
    return (
        f"Video {analysis.duration:.2f}s | {resolution} | {fps} | "
        f"video bitrate {video_bitrate} | audio bitrate {audio_bitrate} | "
        f"audio {sample_rate}, {analysis.audio_track_count} track | "
        f"{'có audio' if analysis.has_audio else 'không có audio'} | {hard_text_text}"
    )


def _analysis_boxes_from_detections(
    detections: list[TextDetection], *, width: int, height: int
) -> list[TextDetectionBox]:
    boxes: list[TextDetectionBox] = []
    for detection in detections:
        bbox = detection.bbox
        top = int(bbox.y)
        region = str(getattr(detection, "region", "") or "").lower()
        boxes.append(
            TextDetectionBox(
                timestamp=float(detection.timestamp),
                text=str(detection.text or ""),
                bbox={"x": int(bbox.x), "y": top, "w": int(bbox.w), "h": int(bbox.h)},
                confidence=float(detection.confidence or 0.0),
                in_bottom_region=bool(
                    region in {"bottom", "subtitle", "watermark_center", "watermark_right"}
                    or (height and top >= int(height * 0.55))
                ),
            )
        )
    return boxes


def _parse_tesseract_tsv(
    text: str,
    *,
    timestamp: float,
    width: int,
    height: int,
    min_confidence: float,
) -> list[TextDetectionBox]:
    rows = csv.DictReader(io.StringIO(text), delimiter="\t")
    boxes: list[TextDetectionBox] = []
    for row in rows:
        raw_text = str(row.get("text") or "").strip()
        confidence = _safe_float(row.get("conf"))
        if not raw_text or confidence is None or confidence < min_confidence:
            continue
        left = _safe_int(row.get("left")) or 0
        top = _safe_int(row.get("top")) or 0
        box_width = _safe_int(row.get("width")) or 0
        box_height = _safe_int(row.get("height")) or 0
        if box_width <= 2 or box_height <= 2:
            continue
        boxes.append(
            TextDetectionBox(
                timestamp=float(timestamp),
                text=raw_text,
                bbox={"x": left, "y": top, "w": box_width, "h": box_height},
                confidence=float(confidence),
                in_bottom_region=bool(height and top >= int(height * 0.55)),
            )
        )
    return boxes


def _sample_timestamps(duration: float, sample_count: int) -> list[float]:
    duration = max(0.0, float(duration or 0.0))
    if duration <= 0:
        return []
    ratios = [0.10, 0.25, 0.50, 0.75, 0.90]
    if sample_count <= len(ratios):
        selected = ratios[:sample_count]
    else:
        selected = [(index + 1) / (sample_count + 1) for index in range(sample_count)]
    return [max(0.0, min(duration - 0.1, duration * ratio)) for ratio in selected]


def _compact_stream(stream: dict[str, Any]) -> dict[str, Any]:
    tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
    return {
        "index": _safe_int(stream.get("index")),
        "codec_type": stream.get("codec_type") or "",
        "codec_name": stream.get("codec_name") or "",
        "width": _safe_int(stream.get("width")),
        "height": _safe_int(stream.get("height")),
        "fps": _parse_ratio(stream.get("avg_frame_rate") or stream.get("r_frame_rate")),
        "duration": _safe_float(stream.get("duration")),
        "bit_rate": _safe_int(stream.get("bit_rate")),
        "sample_rate": _safe_int(stream.get("sample_rate")),
        "channels": _safe_int(stream.get("channels")),
        "language": tags.get("language") or "",
        "title": tags.get("title") or "",
    }


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        if isinstance(value, str) and value.strip().upper() in {"", "N/A", "NAN"}:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        if isinstance(value, str) and value.strip().upper() in {"", "N/A", "NAN"}:
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _first_float(*values: Any) -> float | None:
    for value in values:
        parsed = _safe_float(value)
        if parsed is not None:
            return parsed
    return None


def _parse_ratio(value: Any) -> float | None:
    raw = str(value or "").strip()
    if not raw or raw in {"0/0", "N/A"}:
        return None
    if "/" not in raw:
        return _safe_float(raw)
    numerator, denominator = raw.split("/", 1)
    numerator_value = _safe_float(numerator)
    denominator_value = _safe_float(denominator)
    if numerator_value is None or not denominator_value:
        return None
    return numerator_value / denominator_value


def _sum_known_ints(values: Any) -> int | None:
    total = 0
    found = False
    for value in values:
        parsed = _safe_int(value)
        if parsed is None:
            continue
        total += parsed
        found = True
    return total if found else None


def _kbps(value: int | None) -> str:
    if not value:
        return "unknown"
    return f"{value / 1000:.0f} kbps"


def _safe_name(value: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(value or "").strip())
    return (safe.strip("._") or "video")[:80]
