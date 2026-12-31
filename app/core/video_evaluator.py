from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.core.cache_manager import read_json, write_json
from app.core.config import AppConfig
from app.core.services.ffmpeg_service import FfmpegService

FRAME_SAMPLE_PERCENTS = (5, 15, 30, 50, 70, 90)


@dataclass(slots=True)
class VideoQualityEvaluation:
    input_video: str
    output_video: str
    attempt: int
    duration_input: float = 0.0
    duration_output: float = 0.0
    resolution_input: str = ""
    resolution_output: str = ""
    fps_input: float = 0.0
    fps_output: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    has_subtitle_file: bool = False
    has_voice: bool = False
    subtitle_burned: bool = False
    old_text_blur_score: float = 0.0
    voice_sync_score: float = 0.0
    audio_score: float = 0.0
    visual_score: float = 0.0
    quality_score: int = 0
    passed: bool = False
    problems: list[str] = field(default_factory=list)
    auto_fixes: list[str] = field(default_factory=list)
    manual_check_required: bool = False
    frame_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["quality_score"] = int(round(float(self.quality_score)))
        for key in (
            "duration_input",
            "duration_output",
            "fps_input",
            "fps_output",
            "old_text_blur_score",
            "voice_sync_score",
            "audio_score",
            "visual_score",
        ):
            data[key] = round(float(data[key] or 0.0), 4)
        return data


class VideoEvaluator:
    def __init__(self, app_config: AppConfig | None = None):
        self.app_config = app_config or AppConfig.load()
        self.ffmpeg = FfmpegService(self.app_config.ffmpeg_path, self.app_config.ffprobe_path)

    def evaluate_video_quality(
        self,
        *,
        input_video: str | Path,
        output_video: str | Path,
        attempt_dir: str | Path,
        attempt: int,
        artifacts: dict[str, str] | None = None,
        quality_threshold: int = 85,
        render_error: str = "",
    ) -> VideoQualityEvaluation:
        artifacts = artifacts or {}
        attempt_dir = Path(attempt_dir)
        frames_dir = attempt_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        evaluation = VideoQualityEvaluation(str(input_video), str(output_video), attempt)
        problems: list[str] = []
        input_meta = None
        output_meta = None

        try:
            input_meta = self.ffmpeg.probe_video(str(input_video))
            evaluation.duration_input = float(input_meta.duration or 0.0)
            evaluation.resolution_input = _resolution(input_meta.width, input_meta.height)
            evaluation.fps_input = float(input_meta.fps or 0.0)
        except Exception as exc:
            problems.append(f"ffprobe input lỗi: {exc}")

        output_path = Path(output_video)
        if render_error:
            problems.append(f"render lỗi: {render_error}")
        if not output_path.exists():
            problems.append("output không tồn tại")
        elif output_path.stat().st_size <= 0:
            problems.append("output 0 byte")
        else:
            try:
                output_meta = self.ffmpeg.probe(str(output_path))
                evaluation.duration_output = float(output_meta.duration or 0.0)
                evaluation.resolution_output = _resolution(output_meta.width, output_meta.height)
                evaluation.fps_output = float(output_meta.fps or 0.0)
                evaluation.has_video = bool(output_meta.video_streams)
                evaluation.has_audio = bool(output_meta.audio_streams)
            except Exception as exc:
                problems.append(f"ffprobe output lỗi: {exc}")

        subtitle_path = _first_existing(
            artifacts.get("subtitle_srt"),
            artifacts.get("translated_srt"),
            artifacts.get("source_srt"),
            Path(attempt_dir).parent / "cache" / "translated.srt",
            Path(attempt_dir).parent / "cache" / "source.srt",
        )
        voice_path = _first_existing(
            artifacts.get("full_voice_track"),
            Path(attempt_dir).parent / "cache" / "synced_audio.wav",
        )
        evaluation.has_subtitle_file = bool(
            subtitle_path and _valid_srt(subtitle_path, evaluation.duration_input or evaluation.duration_output)
        )
        evaluation.has_voice = bool(voice_path and Path(voice_path).stat().st_size > 1024)

        if output_path.exists() and output_path.stat().st_size > 0 and evaluation.duration_output > 0:
            evaluation.frame_paths = self._extract_sample_frames(output_path, frames_dir, evaluation.duration_output)
        black_ratio, visual_score = _frame_visual_score(evaluation.frame_paths)
        evaluation.visual_score = visual_score
        if black_ratio >= 0.5:
            problems.append("video có nhiều frame đen")

        evaluation.subtitle_burned = (
            evaluation.has_subtitle_file and visual_score >= 55.0 and bool(evaluation.frame_paths)
        )
        if not evaluation.subtitle_burned:
            problems.append("chưa xác nhận được phụ đề mới đã burn vào video")

        evaluation.old_text_blur_score = _old_text_blur_score(artifacts)
        problems.extend(_auto_translate_report_problems(artifacts))
        if evaluation.old_text_blur_score < 70:
            problems.append("original_text_not_clean: chữ gốc có thể còn lộ hoặc chưa có dữ liệu blur/OCR")

        evaluation.voice_sync_score = self._voice_sync_score(
            voice_path, subtitle_path, evaluation.duration_output or evaluation.duration_input
        )
        if evaluation.has_voice and evaluation.voice_sync_score < 70:
            problems.append("voice lệch timestamp hoặc duration voice chưa khớp timeline")
        if not evaluation.has_voice:
            problems.append("không tìm thấy voice tiếng đích")

        evaluation.audio_score = self._audio_score(str(output_path)) if evaluation.has_audio else 0.0
        if not evaluation.has_audio:
            problems.append("output không có audio stream")
        elif evaluation.audio_score < 60:
            problems.append("âm lượng nhỏ hoặc audio có vấn đề")

        score = 0
        if output_path.exists() and output_path.stat().st_size > 0 and output_meta and evaluation.has_video:
            score += 20
        if _duration_close(evaluation.duration_input, evaluation.duration_output):
            score += 15
        else:
            problems.append("duration output lệch video gốc")
        if _resolution_fps_close(input_meta, output_meta):
            score += 10
        else:
            problems.append("resolution/fps output lệch nguồn")
        if evaluation.has_voice:
            score += 15
        score += int(round(15 * min(1.0, evaluation.voice_sync_score / 100.0)))
        if evaluation.subtitle_burned:
            score += 10
        score += int(round(10 * min(1.0, evaluation.old_text_blur_score / 100.0)))
        score += int(round(5 * min(1.0, evaluation.audio_score / 100.0)))

        evaluation.quality_score = max(0, min(100, score))
        evaluation.passed = evaluation.quality_score >= int(quality_threshold) and not _blocking_problem(problems)
        evaluation.manual_check_required = not evaluation.passed and evaluation.quality_score < int(quality_threshold)
        evaluation.problems = _dedupe(problems)
        write_json(attempt_dir / "evaluation.json", evaluation.to_dict())
        return evaluation

    def _extract_sample_frames(self, output_path: Path, frames_dir: Path, duration: float) -> list[str]:
        frames: list[str] = []
        for percent in FRAME_SAMPLE_PERCENTS:
            timestamp = max(0.05, min(duration - 0.05, duration * percent / 100.0)) if duration > 0.1 else 0.0
            frame_path = frames_dir / f"frame_{percent:02d}.jpg"
            command = [
                self.app_config.ffmpeg_path,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(output_path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame_path),
            ]
            subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
            )
            if frame_path.exists() and frame_path.stat().st_size > 0:
                frames.append(str(frame_path))
        return frames

    def _voice_sync_score(self, voice_path: str, subtitle_path: str, video_duration: float) -> float:
        if not voice_path:
            return 0.0
        voice_duration = self.ffmpeg.probe_duration(voice_path) or 0.0
        if voice_duration <= 0:
            return 0.0
        timeline_duration = _srt_timeline_duration(subtitle_path) if subtitle_path else video_duration
        target = timeline_duration or video_duration or voice_duration
        if target <= 0:
            return 70.0
        diff_ratio = abs(voice_duration - target) / max(target, 0.1)
        return max(0.0, min(100.0, 100.0 - diff_ratio * 120.0))

    def _audio_score(self, output_path: str) -> float:
        try:
            details = self.ffmpeg.probe_audio_details(output_path, include_volume=True)
        except Exception:
            return 45.0
        mean = details.get("mean_volume_db")
        max_volume = details.get("max_volume_db")
        score = 84.0
        if mean is not None:
            score -= min(24.0, abs(float(mean) + 20.0) * 1.2)
        if max_volume is not None and float(max_volume) < -14.0:
            score -= 18.0
        if details.get("duration") and details.get("duration", 0) <= 0:
            score -= 40.0
        return max(0.0, min(100.0, score))


def _resolution(width: Any, height: Any) -> str:
    return f"{int(width or 0)}x{int(height or 0)}" if width or height else ""


def _first_existing(*paths: Any) -> str:
    for path in paths:
        if not path:
            continue
        candidate = Path(path)
        if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
            return str(candidate)
    return ""


def _valid_srt(path: str, duration: float) -> bool:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return False
    ranges = _srt_ranges(text)
    if not ranges:
        return False
    overlaps = 0
    previous_end = -1.0
    for start, end in ranges:
        if start < 0 or end <= start:
            return False
        if duration and end > duration + 2.0:
            return False
        if previous_end > start:
            overlaps += 1
        previous_end = max(previous_end, end)
    return overlaps <= max(2, len(ranges) // 8)


def _srt_timeline_duration(path: str) -> float:
    if not path:
        return 0.0
    try:
        ranges = _srt_ranges(Path(path).read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return 0.0
    return max((end for _start, end in ranges), default=0.0)


def _srt_ranges(text: str) -> list[tuple[float, float]]:
    pattern = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
    ranges: list[tuple[float, float]] = []
    for match in pattern.finditer(text or ""):
        groups = [int(item) for item in match.groups()]
        start = groups[0] * 3600 + groups[1] * 60 + groups[2] + groups[3] / 1000.0
        end = groups[4] * 3600 + groups[5] * 60 + groups[6] + groups[7] / 1000.0
        ranges.append((start, end))
    return ranges


def _duration_close(source: float, output: float) -> bool:
    if source <= 0 or output <= 0:
        return False
    return abs(source - output) <= max(1.0, source * 0.04)


def _resolution_fps_close(input_meta: Any, output_meta: Any) -> bool:
    if input_meta is None or output_meta is None:
        return False
    resolution_ok = bool(input_meta.width and output_meta.width and input_meta.height and output_meta.height)
    if resolution_ok:
        source_pixels = int(input_meta.width or 0) * int(input_meta.height or 0)
        output_pixels = int(output_meta.width or 0) * int(output_meta.height or 0)
        resolution_ok = output_pixels >= source_pixels * 0.65
    fps_ok = True
    if input_meta.fps and output_meta.fps:
        fps_ok = abs(float(input_meta.fps) - float(output_meta.fps)) <= max(2.5, float(input_meta.fps) * 0.12)
    return resolution_ok and fps_ok


def _auto_translate_report_problems(artifacts: dict[str, str]) -> list[str]:
    path = artifacts.get("auto_translate_report_json")
    if not path:
        return []
    data = read_json(path, {})
    if not isinstance(data, dict) or not data:
        return []

    problems: list[str] = []
    detected_issues = data.get("detected_issues") or data.get("issues") or data.get("problems") or []
    if isinstance(detected_issues, str):
        detected_issues = [detected_issues]
    issue_text = " ".join(str(item) for item in detected_issues).strip()

    decision = data.get("localization_decision") if isinstance(data.get("localization_decision"), dict) else {}
    final_decision = str((decision or {}).get("final_decision") or "").strip().lower()
    reasons = [str(item) for item in ((decision or {}).get("reasons") or []) if str(item).strip()]
    reason_text = " | ".join(reasons[:3])
    if final_decision == "reject" or "localization_reject" in issue_text.lower():
        detail = reason_text or issue_text or "auto translate localization gate rejected"
        problems.append(f"localization_reject: {detail}")

    stage_results = (decision or {}).get("stage_results")
    if isinstance(stage_results, dict):
        for stage_name in ("translation_routing", "translation", "rewrite"):
            stage = stage_results.get(stage_name)
            if not isinstance(stage, dict):
                continue
            if str(stage.get("status") or "").strip().lower() != "failed":
                continue
            issue = str(stage.get("issue") or "failed")
            reason = str(stage.get("reason") or "")
            problems.append(f"translation_not_accepted:{stage_name}:{issue}: {reason}".strip())
    return _dedupe(problems)

def _old_text_blur_score(artifacts: dict[str, str]) -> float:
    for key in (
        "text_removal_report_json",
        "text_region_timeline_json",
        "text_region_timeline_json_alt",
        "ocr_text_detections_json",
        "auto_translate_report_json",
    ):
        path = artifacts.get(key)
        if not path:
            continue
        data = read_json(path, {})
        if data == {}:
            continue
        if isinstance(data, list):
            return 82.0 if data else 70.0
        if not isinstance(data, dict):
            continue
        if key == "auto_translate_report_json":
            detected_issues = data.get("detected_issues") or data.get("issues") or data.get("problems") or []
            if isinstance(detected_issues, str):
                detected_issues = [detected_issues]
            issue_text = " ".join(str(item) for item in detected_issues).lower()
            if "original_text_not_clean" in issue_text or "original_text_not_blurred" in issue_text:
                return 45.0

            quality_points = data.get("quality_points") if isinstance(data.get("quality_points"), dict) else {}
            points_no_old_text = data.get("points_no_original_text", quality_points.get("points_no_original_text"))
            if points_no_old_text is not None and int(float(points_no_old_text or 0)) <= 0:
                return 55.0

            removed_score = data.get("original_text_removed_score")
            if removed_score is not None:
                normalized_removed = float(removed_score or 0.0)
                if normalized_removed <= 1.0:
                    normalized_removed *= 100.0
                if normalized_removed < 70.0:
                    return max(35.0, normalized_removed)

        if "old_text_blurred" in data:
            return 95.0 if data.get("old_text_blurred") else 55.0
        removed = int(data.get("removed_region_count") or data.get("blurred_region_count") or 0)
        detected = int(data.get("text_region_count") or data.get("raw_detection_count") or removed)
        if detected <= 0:
            return 82.0
        return max(35.0, min(98.0, 72.0 + min(26.0, removed / max(detected, 1) * 26.0)))
    return 68.0


def _frame_visual_score(frame_paths: list[str]) -> tuple[float, float]:
    if not frame_paths:
        return 1.0, 0.0
    black = 0
    scores: list[float] = []
    try:
        import cv2
    except Exception:
        return 0.0, 70.0
    for frame in frame_paths:
        image = cv2.imread(frame)
        if image is None:
            black += 1
            continue
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        mean = float(gray.mean())
        std = float(gray.std())
        if mean < 8.0 and std < 8.0:
            black += 1
        scores.append(max(0.0, min(100.0, mean * 0.35 + std * 1.8)))
    black_ratio = black / max(len(frame_paths), 1)
    visual = sum(scores) / len(scores) if scores else 0.0
    return black_ratio, max(0.0, min(100.0, visual))


def _blocking_problem(problems: list[str]) -> bool:
    blockers = (
        "output không tồn tại",
        "output 0 byte",
        "ffprobe output lỗi",
        "output không có audio stream",
        "video có nhiều frame đen",
        "original_text_not_clean",
        "original_text_not_blurred",
        "localization_reject",
        "translation_not_accepted",
    )
    return any(any(marker in problem for marker in blockers) for problem in problems)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result
