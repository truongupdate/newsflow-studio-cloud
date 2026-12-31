"""Per-round quality gate.

Scores a rendered round against the source media, builds the localization
decision, and returns a :class:`RoundEvaluation`. Kept separate from the stages
so the gate can be unit-tested with fake ffmpeg/artifacts (see
``test_evaluate_round_*``).
"""
from __future__ import annotations

from pathlib import Path

from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.models import AutoTranslateRoundConfig, RoundEvaluation, _format_evaluation_text
from app.core.auto_translate.text_utils import (
    _blurred_region_summary,
    _dedupe,
    _detect_video_text_language_summary,
    _detected_text_samples,
    _json_ok_count,
    _json_segment_count,
    _metadata_has_audio,
    _ratio_score,
    _score_functional_quality,
    _srt_count,
    _subtitle_matches_target_language,
    _subtitle_srt_valid,
    _text_region_count,
    _text_removal_count,
    _valid_audio_file,
    _valid_text_file,
    _voice_counts,
)
from app.core.localization_orchestrator import build_localization_decision
from app.core.ocr_text_detector import OCRTextDetector


class RoundEvaluator:
    def __init__(self, *, ocr_detector_cls=OCRTextDetector):
        self._ocr_detector_cls = ocr_detector_cls

    def evaluate(
        self,
        ctx: PipelineContext,
        round_index: int,
        *,
        output_video: str,
        source_analysis,
        artifacts: dict[str, str],
        round_config: AutoTranslateRoundConfig,
    ) -> RoundEvaluation:
        ctx.log(f"Äánh giá output round {round_index}: {output_video}")
        output_meta = ctx.ffmpeg.probe_video(output_video, require_audio=True)
        duration_match = abs(float(output_meta.duration or 0) - float(source_analysis.duration or 0)) <= 0.3
        resolution_match = int(output_meta.width or 0) == int(source_analysis.width or 0) and int(
            output_meta.height or 0
        ) == int(source_analysis.height or 0)
        fps_match = abs(float(output_meta.fps or 0) - float(source_analysis.fps or 0)) <= 0.05

        transcript_count = _json_segment_count(artifacts["transcript_json"])
        translated_ok = _json_ok_count(artifacts["translated_json"])
        voice_ok, voice_long = _voice_counts(artifacts.get("voice_timeline_json") or "")
        subtitle_count = _srt_count(artifacts.get("subtitle_srt") or "")
        text_score = self.score_original_text_removal(ctx, output_video, artifacts)
        subtitle_score = _ratio_score(subtitle_count, max(1, translated_ok or transcript_count))
        voice_score = (
            _ratio_score(voice_ok, max(1, translated_ok or transcript_count))
            if str(ctx.config["audio_mode"]) != "subtitles_only"
            else 1.0
        )
        voice_sync_score = max(0.0, 1.0 - min(1.0, voice_long / max(1, voice_ok)) * 0.35)
        voice_sync_pass_score = float(ctx.config.get("voice_sync_pass_score") or 0.95)
        audio_score = self.score_audio(ctx, output_video, source_analysis.duration)
        video_score = self.score_video_quality(output_meta, source_analysis)
        target_language = str(ctx.config.get("target_language") or "vi")
        source_language = ctx.transcript_language(Path(artifacts["transcript_json"]))
        audio_extracted = _valid_audio_file(artifacts.get("original_audio") or "")
        source_srt_created = _valid_text_file(artifacts.get("source_srt") or "")
        source_srt_valid = _subtitle_srt_valid(
            artifacts.get("source_srt") or "", duration_seconds=float(source_analysis.duration or 0.0)
        )
        translated_srt_created = _valid_text_file(artifacts.get("translated_srt") or "")
        translated_srt_language_valid = _subtitle_matches_target_language(
            artifacts.get("translated_srt") or "", target_language
        )
        target_voice_created = _valid_audio_file(artifacts.get("full_voice_track") or "")
        target_voice_synced = target_voice_created and voice_sync_score >= voice_sync_pass_score
        detected_video_text_language, detected_text_matches_target_language = _detect_video_text_language_summary(
            artifacts.get("text_region_timeline_json") or "",
            target_language=target_language,
        )
        video_text_detected = (
            bool(artifacts.get("text_region_timeline_json"))
            and _text_region_count(artifacts.get("text_region_timeline_json") or "") > 0
        )
        blurred_region_count = _text_removal_count(artifacts.get("text_removal_report_json") or "")
        detected_video_text_samples = _detected_text_samples(artifacts.get("text_region_timeline_json") or "")
        blurred_regions = _blurred_region_summary(artifacts.get("text_region_timeline_json") or "")
        old_text_blurred = (not video_text_detected) or (blurred_region_count > 0)
        target_subtitle_burned = translated_srt_created and subtitle_score >= 0.98
        output_has_audio = _metadata_has_audio(output_meta)
        target_voice_mixed = _valid_audio_file(artifacts.get("final_audio") or "") and output_has_audio
        output_openable = bool(
            output_meta.duration
            and float(output_meta.duration) > 0.0
            and int(output_meta.width or 0) > 0
            and int(output_meta.height or 0) > 0
        )
        points = _score_functional_quality(
            audio_extracted=audio_extracted,
            source_language_detected=source_language,
            source_srt_created=source_srt_created,
            source_srt_valid=source_srt_valid,
            translated_srt_created=translated_srt_created,
            translated_srt_language_valid=translated_srt_language_valid,
            target_voice_created=target_voice_created,
            target_voice_synced=target_voice_synced,
            video_text_detected=video_text_detected,
            detected_text_matches_target_language=detected_text_matches_target_language,
            old_text_blurred=old_text_blurred,
            target_subtitle_burned=target_subtitle_burned,
            target_voice_mixed=target_voice_mixed,
            duration_match=duration_match,
            resolution_match=resolution_match,
            fps_match=fps_match,
            output_has_audio=output_has_audio,
            output_openable=output_openable,
            original_text_removed_score=text_score,
            overall_score=min(
                1.0, sum([text_score, subtitle_score, voice_score, voice_sync_score, audio_score, video_score]) / 6
            ),
        )
        scores = [text_score, subtitle_score, voice_score, voice_sync_score, audio_score, video_score]
        overall = min(1.0, sum(scores) / len(scores))
        issues = []
        if not duration_match:
            issues.append("final_duration_mismatch")
        if not resolution_match:
            issues.append("resolution_mismatch")
        if not fps_match:
            issues.append("fps_mismatch")
        if text_score < 0.90:
            issues.append("original_text_not_clean")
        if subtitle_score < 0.98:
            issues.append("missing_subtitles")
        if voice_score < 0.98:
            issues.append("missing_voice")
        if voice_sync_score < voice_sync_pass_score:
            issues.append("voice_too_long")
        if audio_score < 0.90:
            issues.append("audio_quality_low")
        if video_score < 0.90:
            issues.append("video_quality_low")
        if video_text_detected and not old_text_blurred:
            issues.append("original_text_not_blurred")
        if not target_subtitle_burned:
            issues.append("target_subtitle_not_burned")
        if target_voice_created and not target_voice_synced:
            issues.append("target_voice_not_synced")
        render_gate_report = {
            "blocking_errors": list(issues),
            "subtitle_original_removed_score": round(float(text_score) * 100.0, 2),
            "target_subtitle_visible_score": round(float(subtitle_score) * 100.0, 2),
            "subtitle_sync_score": 100.0 if target_subtitle_burned else round(float(subtitle_score) * 100.0, 2),
            "audio_sync_score": round(float(voice_sync_score) * 100.0, 2),
            "render_quality_score": round(float(video_score) * 100.0, 2),
            "resolution_match": resolution_match,
            "fps_match": fps_match,
            "audio_exists": output_has_audio,
            "duration_diff_seconds": abs(float(output_meta.duration or 0) - float(source_analysis.duration or 0)),
            "total_score": round(float(overall) * 100.0, 2),
        }
        localization_decision = build_localization_decision(
            transcript_segments_json=artifacts.get("transcript_json") or "",
            translated_segments_json=artifacts.get("translated_json") or "",
            voice_timeline_json=artifacts.get("voice_timeline_json") or "",
            subtitle_ass=artifacts.get("subtitle_ass") or "",
            subtitle_srt=artifacts.get("subtitle_srt") or "",
            text_region_timeline_json=artifacts.get("text_region_timeline_json") or "",
            text_removal_report_json=artifacts.get("text_removal_report_json") or "",
            render_report=render_gate_report,
            require_tts=str(ctx.config["audio_mode"]) != "subtitles_only",
        )
        final_decision = str(localization_decision.get("final_decision") or "reject").strip().lower()
        if final_decision == "reject":
            issues.append("localization_reject")
        issues = _dedupe(issues)
        passed = (
            overall >= float(ctx.config["pass_score"])
            and points["total_quality_points"] >= 90
            and duration_match
            and voice_score >= 0.98
            and subtitle_score >= 0.98
            and text_score >= 0.90
            and voice_sync_score >= voice_sync_pass_score
            and audio_score >= 0.90
            and video_score >= 0.90
            and target_subtitle_burned
            and (not video_text_detected or old_text_blurred)
            and (not target_voice_created or target_voice_synced)
            and final_decision != "reject"
            and not issues
        )
        evaluation = RoundEvaluation(
            round=round_index,
            input_video=ctx.input_video,
            output_video=output_video,
            source_language_detected=source_language,
            target_language=target_language,
            audio_extracted=audio_extracted,
            source_srt_created=source_srt_created,
            source_srt_valid=source_srt_valid,
            translated_srt_created=translated_srt_created,
            translated_srt_language_valid=translated_srt_language_valid,
            target_voice_created=target_voice_created,
            target_voice_synced=target_voice_synced,
            video_text_detected=video_text_detected,
            detected_video_text_language=detected_video_text_language,
            detected_text_matches_target_language=detected_text_matches_target_language,
            old_text_blurred=old_text_blurred,
            blurred_region_count=blurred_region_count,
            detected_video_text_samples=detected_video_text_samples,
            blurred_regions=blurred_regions,
            target_subtitle_burned=target_subtitle_burned,
            target_voice_mixed=target_voice_mixed,
            output_has_audio=output_has_audio,
            output_openable=output_openable,
            points_stt_language_srt=points["points_stt_language_srt"],
            points_translation=points["points_translation"],
            points_voice_sync=points["points_voice_sync"],
            points_text_detection_blur=points["points_text_detection_blur"],
            points_target_subtitle=points["points_target_subtitle"],
            points_output_integrity=points["points_output_integrity"],
            points_no_original_text=points["points_no_original_text"],
            points_overall_watchable=points["points_overall_watchable"],
            total_quality_points=points["total_quality_points"],
            duration_match=duration_match,
            resolution_match=resolution_match,
            fps_match=fps_match,
            original_text_removed_score=text_score,
            subtitle_coverage_score=subtitle_score,
            voice_coverage_score=voice_score,
            voice_sync_score=voice_sync_score,
            audio_quality_score=audio_score,
            video_quality_score=video_score,
            overall_score=overall,
            passed=passed,
            detected_issues=issues,
            auto_fixes_applied_next=self.planned_fixes(issues, round_config),
            localization_decision=localization_decision,
        )
        ctx.log(_format_evaluation_text(evaluation))
        return evaluation

    def score_original_text_removal(self, ctx: PipelineContext, output_video: str, artifacts: dict[str, str]) -> float:
        timeline_count = _text_region_count(artifacts.get("text_region_timeline_json") or "")
        removal_count = _text_removal_count(artifacts.get("text_removal_report_json") or "")
        if timeline_count <= 0:
            return 1.0
        base = 0.92 if removal_count > 0 else 0.45
        if not bool(ctx.config.get("post_render_ocr_eval", False)):
            return max(0.0, min(1.0, base))
        post_dir = Path(output_video).parent / "post_ocr"
        try:
            post = self._ocr_detector_cls(
                ffmpeg_path=ctx.ffmpeg.ffmpeg_path, ffprobe_path=ctx.ffmpeg.ffprobe_path
            ).detect_video_text(
                output_video,
                output_json_path=post_dir / "post_render_ocr.json",
                sample_interval=max(1.0, float(ctx.config["ocr_sample_interval"]) * 4.0),
                padding=int(ctx.config["bbox_padding"]),
                max_frames=20,
                on_log=ctx.log,
            )
            top_regions = [item for item in post.detections if item.region == "top"]
            if top_regions and removal_count > 0:
                base -= 0.04
        except Exception as exc:
            ctx.log(f"OCR hậu kiềm lỗi, dùng điềm theo removal report: {exc}")
        return max(0.0, min(1.0, base))

    def score_audio(self, ctx: PipelineContext, output_video: str, source_duration: float) -> float:
        try:
            details = ctx.ffmpeg.probe_audio_details(output_video, include_volume=True)
        except Exception as exc:
            ctx.log(f"KhÃng đác đÆợc audio output: {exc}")
            return 0.0
        duration = float(details.get("duration") or 0.0)
        max_volume = details.get("max_volume_db")
        if duration <= 0:
            return 0.0
        score = 0.95
        if abs(duration - float(source_duration or 0.0)) > 0.3:
            score -= 0.2
        if max_volume is None:
            score -= 0.05
        elif float(max_volume) < -24.0:
            score -= 0.25
        return max(0.0, min(1.0, score))

    def score_video_quality(self, output_meta, source_analysis) -> float:
        score = 1.0
        if int(output_meta.width or 0) != int(source_analysis.width or 0) or int(output_meta.height or 0) != int(
            source_analysis.height or 0
        ):
            score -= 0.25
        if abs(float(output_meta.fps or 0) - float(source_analysis.fps or 0)) > 0.05:
            score -= 0.15
        source_bitrate = float(source_analysis.container_bitrate or source_analysis.video_bitrate or 0)
        output_bitrate = float(output_meta.bitrate or 0)
        if source_bitrate > 0 and output_bitrate > 0:
            ratio = output_bitrate / source_bitrate
            if ratio < 0.55:
                score -= 0.18
            elif ratio < 0.70:
                score -= 0.08
        return max(0.0, min(1.0, score))

    def planned_fixes(self, issues: list[str], current: AutoTranslateRoundConfig) -> list[str]:
        del current
        fixes = []
        if "original_text_not_clean" in issues:
            fixes.append("TĂng sampling OCR, tĂng padding/blur, cà thề đổi sang box.")
        if "missing_subtitles" in issues:
            fixes.append("Tạo lại subtitle từ translated_segments.")
        if "missing_voice" in issues:
            fixes.append("Tạo lại TTS segment lỗi.")
        if "voice_too_long" in issues:
            fixes.append("TĂng tốc voice và  rút gán cÃu dá‹ch.")
        if "audio_quality_low" in issues:
            fixes.append("Normalize audio, tĂng ducking/voice volume.")
        if "video_quality_low" in issues:
            fixes.append("Giảm CRF đề giữ chất lÆợng video.")
        return fixes
