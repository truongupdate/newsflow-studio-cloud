from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.core.cache_manager import write_json
from app.core.workflow_executor import STEP_KEYS


@dataclass(slots=True)
class VideoPerformanceEvaluation:
    input_video: str
    output_video: str
    attempt: int
    duration_video_seconds: float = 0.0
    total_process_seconds: float = 0.0
    speed_ratio: float = 0.0
    speed_score: int = 0
    acceptable: bool = False
    steps: dict[str, float] = field(default_factory=dict)
    slowest_steps: list[dict[str, Any]] = field(default_factory=list)
    bottlenecks: list[str] = field(default_factory=list)
    cache_used: list[str] = field(default_factory=list)
    cache_missed: list[str] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)
    optimization_suggestions: list[str] = field(default_factory=list)
    auto_speed_fixes: list[str] = field(default_factory=list)
    speed_improvement_percent: float = 0.0
    quality_score: int = 0
    overall_score: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration_video_seconds"] = round(float(self.duration_video_seconds), 4)
        data["total_process_seconds"] = round(float(self.total_process_seconds), 4)
        data["speed_ratio"] = round(float(self.speed_ratio), 4)
        data["speed_improvement_percent"] = round(float(self.speed_improvement_percent), 2)
        data["steps"] = {key: round(float(value), 4) for key, value in self.steps.items()}
        data["cache_skipped_steps"] = list(self.skipped_steps)
        return data


class PerformanceEvaluator:
    def evaluate_video_performance(
        self,
        *,
        input_video: str | Path,
        output_video: str | Path,
        attempt_dir: str | Path,
        attempt: int,
        duration_video_seconds: float,
        step_timings: dict[str, float],
        evaluation_quality_score: int,
        speed_ratio_threshold: float = 5.0,
        cache_used: list[str] | None = None,
        cache_missed: list[str] | None = None,
        skipped_steps: list[str] | None = None,
        previous_performance: dict[str, Any] | None = None,
    ) -> VideoPerformanceEvaluation:
        steps = {key: float(step_timings.get(key, 0.0) or 0.0) for key in STEP_KEYS}
        total = sum(steps.values())
        if total <= 0:
            total = float(step_timings.get("total", 0.0) or 0.0)
        duration = max(0.001, float(duration_video_seconds or 0.0))
        ratio = total / duration if duration > 0 else 0.0
        score = _speed_score(ratio)
        slowest = [
            {"step": key, "seconds": round(value, 4)}
            for key, value in sorted(steps.items(), key=lambda item: item[1], reverse=True)
            if value > 0
        ][:5]
        bottlenecks = _bottlenecks(slowest, ratio)
        suggestions = _suggestions(bottlenecks, ratio)
        improvement = 0.0
        if previous_performance:
            previous_total = float(previous_performance.get("total_process_seconds") or 0.0)
            if previous_total > 0 and total > 0:
                improvement = max(-100.0, min(100.0, ((previous_total - total) / previous_total) * 100.0))
        overall = int(round((int(evaluation_quality_score or 0) * 0.7) + (score * 0.3)))
        performance = VideoPerformanceEvaluation(
            input_video=str(input_video),
            output_video=str(output_video),
            attempt=attempt,
            duration_video_seconds=duration_video_seconds,
            total_process_seconds=total,
            speed_ratio=ratio,
            speed_score=score,
            acceptable=ratio <= float(speed_ratio_threshold or 5.0),
            steps=steps,
            slowest_steps=slowest,
            bottlenecks=bottlenecks,
            cache_used=list(cache_used or []),
            cache_missed=list(cache_missed or []),
            skipped_steps=list(skipped_steps or []),
            optimization_suggestions=suggestions,
            speed_improvement_percent=improvement,
            quality_score=int(evaluation_quality_score or 0),
            overall_score=overall,
        )
        write_json(Path(attempt_dir) / "performance.json", performance.to_dict())
        return performance


def _speed_score(speed_ratio: float) -> int:
    if speed_ratio <= 1.5:
        return 100
    if speed_ratio <= 3.0:
        return 88
    if speed_ratio <= 5.0:
        return 75
    if speed_ratio <= 10.0:
        return 55
    return 35


def _bottlenecks(slowest: list[dict[str, Any]], ratio: float) -> list[str]:
    result: list[str] = []
    for item in slowest[:3]:
        step = str(item.get("step") or "")
        if step:
            result.append(step)
    if ratio > 10:
        result.append("total_process_very_slow")
    elif ratio > 5:
        result.append("total_process_slow")
    return _dedupe(result)


def _suggestions(bottlenecks: list[str], ratio: float) -> list[str]:
    suggestions: list[str] = []
    if "ocr_detect" in bottlenecks or "blur_old_text" in bottlenecks:
        suggestions.append("cache OCR region, OCR vùng subtitle thay vì toàn khung hình")
    if "tts" in bottlenecks or "voice_sync" in bottlenecks:
        suggestions.append("cache TTS theo text + voice + speed và chỉ tạo lại segment lỗi")
    if "translate" in bottlenecks:
        suggestions.append("cache bản dịch theo hash SRT + ngôn ngữ + config")
    if "render" in bottlenecks:
        suggestions.append("dùng preset nhanh hơn hoặc GPU encoder nếu khả dụng, giữ CRF hợp lý")
    if ratio > 5:
        suggestions.append("retry sau ưu tiên dùng cache và không chạy lại bước không phụ thuộc lỗi")
    return _dedupe(suggestions)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result
