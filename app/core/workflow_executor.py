from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

from app.core.auto_translate_video import AutoTranslateVideoLoop
from app.core.cache_manager import VideoCacheManager, auto_translate_config_from_payload, copy_if_exists, write_json
from app.core.config import AppConfig
from app.core.services.ffmpeg_service import FfmpegService

STEP_KEYS = (
    "ffprobe",
    "srt_generate",
    "translate",
    "tts",
    "voice_sync",
    "ocr_detect",
    "blur_old_text",
    "burn_subtitle",
    "audio_mix",
    "render",
    "evaluate",
)

PASSTHROUGH_CONFIG_KEYS = {
    "audio_bitrate",
    "audio_mode",
    "avoid_intermediate_render",
    "bbox_padding",
    "blur_strength",
    "final_render_max_clean_regions",
    "keep_source_timeline",
    "ocr_fast_visual_detector",
    "ocr_max_frames",
    "ocr_min_confidence",
    "ocr_parallelism",
    "ocr_remove_watermarks",
    "ocr_sample_interval",
    "ocr_scan_every_frame",
    "render_crf",
    "render_encoder",
    "render_preset",
    "reuse_ocr_regions",
    "source_ocr_refine_enabled",
    "source_ocr_refine_min_confidence",
    "strict_bottom_subtitle_blur",
    "subtitle_max_chars_per_line",
    "subtitle_max_lines",
    "subtitle_position",
    "text_remove_mode",
    "translation_chars_per_second",
    "translation_engine",
    "translation_max_speech_duration_ratio",
    "translation_words_per_second",
    "translation_reuse_cache",
    "tts_cache_segments_only",
    "tts_reuse_cache",
    "tts_speed_max",
    "tts_speed_min",
}


@dataclass(slots=True)
class WorkflowExecutionResult:
    output_path: str
    workflow_root: str
    ffmpeg_log_path: str
    step_timings: dict[str, float]
    artifacts: dict[str, str] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    cache_used: list[str] = field(default_factory=list)
    cache_missed: list[str] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WorkflowExecutor:
    """Runs the existing real auto-translate/render workflow for one attempt."""

    def __init__(self, app_config: AppConfig | None = None):
        self.app_config = app_config or AppConfig.load()
        self.ffmpeg = FfmpegService(self.app_config.ffmpeg_path, self.app_config.ffprobe_path)

    def render_video(
        self,
        *,
        video_path: str | Path,
        video_dir: str | Path,
        attempt: int,
        workflow_payload: dict[str, Any],
        attempt_config: dict[str, Any],
        cancel_event: Event | None = None,
        pause_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> WorkflowExecutionResult:
        del pause_event
        video_path = Path(video_path)
        video_dir = Path(video_dir)
        attempt_dir = video_dir / f"attempt_{attempt}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        log_path = attempt_dir / "ffmpeg.log"
        timings = dict.fromkeys(STEP_KEYS, 0.0)
        logs: list[str] = []
        tracker = _StepTimer(timings)
        cache = VideoCacheManager(video_path, video_dir)
        cache_snapshot = cache.snapshot_before_attempt()

        def _log(message: str) -> None:
            clean = str(message)
            logs.append(clean)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(clean + "\n")
            inferred = _infer_step(clean)
            if inferred:
                tracker.switch(inferred)
            if on_log:
                on_log(clean)

        try:
            _log(
                f"Cache used before attempt {attempt}: {', '.join(cache_snapshot.cache_used) if cache_snapshot.cache_used else 'none'}"
            )
            _log(
                f"Cache missed before attempt {attempt}: {', '.join(cache_snapshot.cache_missed) if cache_snapshot.cache_missed else 'none'}"
            )
            rerun_reasons = _dependency_rerun_reasons(attempt_config or {})
            if rerun_reasons:
                _log(f"Dependency graph rerun reasons: {', '.join(rerun_reasons)}")
            tracker.switch("ffprobe")
            metadata = self.ffmpeg.probe_video(str(video_path))
            cache.write_original_info(metadata.to_dict())
            tracker.switch(None)

            merged_config = auto_translate_config_from_payload(workflow_payload, self.app_config)
            for key in PASSTHROUGH_CONFIG_KEYS:
                if key in workflow_payload:
                    merged_config[key] = workflow_payload[key]
            merged_config.update(attempt_config or {})
            merged_config["max_rounds"] = 1
            write_json(video_dir / "saved_config_used.json", merged_config)
            write_json(attempt_dir / "config_used.json", merged_config)

            workflow_root = video_dir / "rt"
            workflow_root.mkdir(parents=True, exist_ok=True)
            loop = AutoTranslateVideoLoop(
                input_video=str(video_path),
                output_dir=workflow_root,
                max_rounds=1,
                auto_improve=False,
                config=merged_config,
                ffmpeg_path=self.app_config.ffmpeg_path,
                ffprobe_path=self.app_config.ffprobe_path,
                on_log=_log,
            )
            if cancel_event is not None:
                loop.cancel_event = cancel_event
            _log(f"Workflow attempt {attempt}: start real render pipeline")
            tracker.switch("srt_generate")
            result = loop.run()
            tracker.switch(None)

            output_path = attempt_dir / "output.mp4"
            shutil.copy2(result.final_video, output_path)
            copy_if_exists(result.report_json, attempt_dir / "auto_translate_evaluation_best.json")
            copy_if_exists(result.report_txt, attempt_dir / "auto_translate_evaluation_best.txt")
            cache.sync_from_workflow_root(workflow_root)
            artifacts = _collect_artifacts(workflow_root, result.final_video)
            artifacts["attempt_output"] = str(output_path)
            artifacts["auto_translate_report_json"] = result.report_json
            artifacts["auto_translate_report_txt"] = result.report_txt
            write_json(attempt_dir / "workflow_result.json", {"result": asdict(result), "artifacts": artifacts})
            _log(f"Workflow attempt {attempt}: output={output_path}")
            return WorkflowExecutionResult(
                output_path=str(output_path),
                workflow_root=str(workflow_root),
                ffmpeg_log_path=str(log_path),
                step_timings={key: round(float(value), 4) for key, value in timings.items()},
                artifacts=artifacts,
                logs=logs,
                cache_used=cache_snapshot.cache_used,
                cache_missed=cache_snapshot.cache_missed,
                skipped_steps=cache_snapshot.skipped_steps,
            )
        except Exception as exc:
            tracker.switch(None)
            _log(f"Workflow attempt {attempt}: ERROR {exc}")
            return WorkflowExecutionResult(
                output_path=str(attempt_dir / "output.mp4"),
                workflow_root=str(video_dir / "workflow_runtime"),
                ffmpeg_log_path=str(log_path),
                step_timings={key: round(float(value), 4) for key, value in timings.items()},
                logs=logs,
                cache_used=cache_snapshot.cache_used,
                cache_missed=cache_snapshot.cache_missed,
                skipped_steps=cache_snapshot.skipped_steps,
                error=str(exc),
            )


class _StepTimer:
    def __init__(self, timings: dict[str, float]):
        self.timings = timings
        self.current: str | None = None
        self.started = monotonic()

    def switch(self, step: str | None) -> None:
        now = monotonic()
        if self.current:
            self.timings[self.current] = self.timings.get(self.current, 0.0) + max(0.0, now - self.started)
        self.current = step if step in self.timings else None
        self.started = now


def _infer_step(message: str) -> str | None:
    text = message.lower()
    if "ffprobe" in text or "analyze" in text or "phân tích" in text:
        return "ffprobe"
    if "asr" in text or "transcript" in text or "source.srt" in text or "stt" in text:
        return "srt_generate"
    if "dịch" in text or "translate" in text or "translated" in text:
        return "translate"
    if "tts" in text or "voice" in text or "giọng" in text:
        return "tts"
    if "timeline" in text or "sync" in text or "căn" in text:
        return "voice_sync"
    if "ocr" in text or "detect" in text or "text region" in text:
        return "ocr_detect"
    if "blur" in text or "remove" in text or "che chữ" in text or "text_processing" in text:
        return "blur_old_text"
    if "subtitle" in text or ".ass" in text or "burn" in text:
        return "burn_subtitle"
    if "audio" in text or "mix" in text:
        return "audio_mix"
    if "render final" in text or "ffmpeg" in text or "render" in text:
        return "render"
    return None


def _collect_artifacts(workflow_root: Path, final_video: str) -> dict[str, str]:
    round_root = workflow_root / "work" / "round_01"
    candidates = {
        "final_video": Path(final_video),
        "source_srt": round_root / "subtitle" / "source.srt",
        "translated_srt": round_root / "subtitle" / "translated.srt",
        "translated_ass": round_root / "subtitle" / "translated.ass",
        "subtitle_srt": round_root / "subtitle" / "subtitle_target.srt",
        "subtitle_ass": round_root / "subtitle" / "subtitle_target.ass",
        "voice_timeline_json": round_root / "tts" / "voice_timeline.json",
        "full_voice_track": round_root / "tts" / "full_voice_track.wav",
        "final_audio": round_root / "audio" / "final_audio.aac",
        "text_region_timeline_json": round_root / "text_processing" / "text_regions.json",
        "text_region_timeline_json_alt": round_root / "text_processing" / "text_region_timeline.json",
        "ocr_text_detections_json": round_root / "text_processing" / "ocr_text_detections.json",
        "text_removal_report_json": round_root / "text_processing" / "text_removal_report.json",
        "processed_video": round_root / "text_processing" / "text_removed.mp4",
    }
    artifacts: dict[str, str] = {}
    for key, path in candidates.items():
        if path.exists():
            artifacts[key] = str(path)
    for key, path in {
        "source_srt": round_root / "subtitle" / "source.srt",
        "translated_srt": round_root / "subtitle" / "translated.srt",
        "translated_ass": round_root / "subtitle" / "translated.ass",
    }.items():
        artifacts.setdefault(key, str(path))
    return artifacts


def _dependency_rerun_reasons(config: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if (
        str(config.get("render_encoder") or "").lower() == "libx264"
        or config.get("render_preset")
        or config.get("render_crf")
    ):
        reasons.append("render encoder/preset/crf changed -> rerun render")
    if (
        config.get("bbox_padding")
        or config.get("blur_strength")
        or config.get("text_remove_mode")
        or config.get("reuse_ocr_regions")
        or config.get("ocr_fast_visual_detector")
        or config.get("ocr_max_frames")
    ):
        reasons.append("OCR/blur config changed -> reuse stable region cache when possible, rerun mask/render")
    if (
        config.get("tts_speed_min")
        or config.get("tts_speed_max")
        or config.get("translation_max_speech_duration_ratio")
    ):
        reasons.append("voice/subtitle timing changed -> rerun audio sync and render")
    if config.get("audio_mode") or config.get("audio_bitrate"):
        reasons.append("audio mix config changed -> rerun audio mix/render")
    if config.get("subtitle_position") or config.get("subtitle_max_lines") or config.get("subtitle_max_chars_per_line"):
        reasons.append("subtitle visual config changed -> rerun subtitle burn/render")
    return reasons
