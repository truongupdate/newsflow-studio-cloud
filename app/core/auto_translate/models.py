"""Shared dataclasses and the translator adapter for the auto-translate pipeline.

These were previously defined inline in ``auto_translate_video``. They carry no
pipeline behaviour beyond simple serialisation, so they live in their own module
and are imported by both the orchestrator and the stages.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.core.auto_translate.text_utils import _looks_bad_translation
from app.core.config import AppConfig
from app.core.translator import TranslationEngineManager
from app.providers.opus_mt_provider import LocalAutoViTranslationProvider


@dataclass(slots=True)
class AutoTranslateRoundConfig:
    round_index: int
    ocr_sample_interval: float
    bbox_padding: int
    blur_strength: int
    text_remove_mode: str
    render_crf: int
    subtitle_position: str
    subtitle_max_chars_per_line: int
    fixes_from_previous_round: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RoundEvaluation:
    round: int
    input_video: str
    output_video: str
    source_language_detected: str
    target_language: str
    audio_extracted: bool
    source_srt_created: bool
    source_srt_valid: bool
    translated_srt_created: bool
    translated_srt_language_valid: bool
    target_voice_created: bool
    target_voice_synced: bool
    video_text_detected: bool
    detected_video_text_language: str
    detected_text_matches_target_language: bool
    old_text_blurred: bool
    blurred_region_count: int
    detected_video_text_samples: list[str]
    blurred_regions: list[dict[str, Any]]
    target_subtitle_burned: bool
    target_voice_mixed: bool
    output_has_audio: bool
    output_openable: bool
    points_stt_language_srt: int
    points_translation: int
    points_voice_sync: int
    points_text_detection_blur: int
    points_target_subtitle: int
    points_output_integrity: int
    points_no_original_text: int
    points_overall_watchable: int
    total_quality_points: int
    duration_match: bool
    resolution_match: bool
    fps_match: bool
    original_text_removed_score: float
    subtitle_coverage_score: float
    voice_coverage_score: float
    voice_sync_score: float
    audio_quality_score: float
    video_quality_score: float
    overall_score: float
    passed: bool
    detected_issues: list[str] = field(default_factory=list)
    auto_fixes_applied_next: list[str] = field(default_factory=list)
    localization_decision: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in (
            "original_text_removed_score",
            "subtitle_coverage_score",
            "voice_coverage_score",
            "voice_sync_score",
            "audio_quality_score",
            "video_quality_score",
            "overall_score",
        ):
            data[key] = round(float(data[key]), 4)
        return data


@dataclass(slots=True)
class AutoTranslateRunResult:
    final_video: str
    best_video: str
    best_score: float
    rounds_run: int
    passed: bool
    fixed_issues: list[str]
    remaining_issues: list[str]
    report_json: str
    report_txt: str


class SegmentTranslatorAdapter:
    def __init__(self, config: AppConfig, on_log):
        self.config = config
        self.on_log = on_log
        self.local = LocalAutoViTranslationProvider()
        self.manager = TranslationEngineManager(config, "auto")

    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str:
        source = source_language or "auto"
        errors: list[str] = []
        for name, provider in (("local_auto_vi", self.local), ("translation_manager", self.manager)):
            try:
                translated = provider.translate_texts([text], source, target_language)
                value = str(translated[0] if translated else "").strip()
                if value and not _looks_bad_translation(value):
                    return value
                errors.append(f"{name}: bản dá‹ch khÃng hợp lể ({value[:40]})")
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        if self.on_log:
            self.on_log("Dá‹ch fallback giữ nguyÃn do lỗi provider: " + " | ".join(errors[-3:]))
        raise RuntimeError("KhÃng dá‹ch đÆợc segment sang tiá¿ng Viểt: " + " | ".join(errors[-3:]))


def _format_evaluation_text(report: RoundEvaluation) -> str:
    return "\n".join(
        [
            f"Round: {report.round}",
            f"Input: {report.input_video}",
            f"Output: {report.output_video}",
            f"Source language: {report.source_language_detected or 'auto'}",
            f"Target language: {report.target_language}",
            f"Audio extracted: {report.audio_extracted}",
            f"Source SRT: created={report.source_srt_created} valid={report.source_srt_valid}",
            f"Translated SRT: created={report.translated_srt_created} target_ok={report.translated_srt_language_valid}",
            f"Target voice: created={report.target_voice_created} synced={report.target_voice_synced} mixed={report.target_voice_mixed}",
            f"Video text: detected={report.video_text_detected} language={report.detected_video_text_language or 'none'} match_target={report.detected_text_matches_target_language} blurred={report.old_text_blurred}",
            f"Detected text samples: {', '.join(report.detected_video_text_samples[:5]) if report.detected_video_text_samples else 'none'}",
            f"Blurred regions: {report.blurred_region_count}",
            f"Target subtitle burned: {report.target_subtitle_burned}",
            f"Output audio/openable: has_audio={report.output_has_audio} openable={report.output_openable}",
            f"Duration match: {report.duration_match}",
            f"Resolution match: {report.resolution_match}",
            f"FPS match: {report.fps_match}",
            f"Original text removed score: {report.original_text_removed_score:.4f}",
            f"Subtitle coverage score: {report.subtitle_coverage_score:.4f}",
            f"Voice coverage score: {report.voice_coverage_score:.4f}",
            f"Voice sync score: {report.voice_sync_score:.4f}",
            f"Audio quality score: {report.audio_quality_score:.4f}",
            f"Video quality score: {report.video_quality_score:.4f}",
            f"Overall score: {report.overall_score:.4f}",
            "Localization gate: "
            f"decision={report.localization_decision.get('final_decision', 'unknown') if report.localization_decision else 'unknown'} "
            f"quality={report.localization_decision.get('quality', 'unknown') if report.localization_decision else 'unknown'} "
            f"status={report.localization_decision.get('status', 'unknown') if report.localization_decision else 'unknown'}",
            "Quality points: "
            f"STT={report.points_stt_language_srt}/10, "
            f"Translate={report.points_translation}/15, "
            f"Voice={report.points_voice_sync}/15, "
            f"TextBlur={report.points_text_detection_blur}/15, "
            f"Subtitle={report.points_target_subtitle}/10, "
            f"Output={report.points_output_integrity}/15, "
            f"NoOldText={report.points_no_original_text}/10, "
            f"Watchable={report.points_overall_watchable}/10, "
            f"Total={report.total_quality_points}/100",
            f"Passed: {report.passed}",
            "Detected issues: " + (", ".join(report.detected_issues) if report.detected_issues else "none"),
            "Auto fixes next: "
            + (", ".join(report.auto_fixes_applied_next) if report.auto_fixes_applied_next else "none"),
        ]
    )
