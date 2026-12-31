"""Round loop that wires the independent stages together.

The orchestrator owns only sequencing and the auto-improve feedback loop. All
heavy lifting lives in the stages (``probe -> asr -> translate -> tts -> render``)
and the :class:`RoundEvaluator`. It builds a :class:`PipelineContext` from its
own state on demand so that test overrides of ``loop.ffmpeg`` and monkeypatched
module globals keep working.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from shutil import copy2
from threading import Event
from typing import Any

from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.defaults import _merge_config
from app.core.auto_translate.evaluation import RoundEvaluator
from app.core.auto_translate.models import (
    AutoTranslateRoundConfig,
    AutoTranslateRunResult,
    RoundEvaluation,
    _format_evaluation_text,
)
from app.core.auto_translate.stages import AsrStage, ProbeStage, RenderStage, TranslateStage, TtsStage
from app.core.auto_translate.text_utils import _dedupe, _source_output_stem
from app.core.config import AppConfig
from app.core.services.ffmpeg_service import FfmpegService
from app.core.translated_segments import TranslationTimingConfig
from app.core.video_analyzer import VideoAnalyzer


class AutoTranslateVideoLoop:
    def __init__(
        self,
        *,
        input_video: str,
        output_dir: str | Path,
        max_rounds: int | None = None,
        auto_improve: bool = True,
        config: dict[str, Any] | None = None,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        on_log: Callable[[str], None] | None = None,
    ):
        self.input_video = str(Path(input_video))
        self.output_root = Path(output_dir)
        self.config = _merge_config(config)
        if max_rounds is not None:
            self.config["max_rounds"] = int(max_rounds)
        self.auto_improve = bool(auto_improve)
        self.ffmpeg = FfmpegService(ffmpeg_path, ffprobe_path)
        self.cancel_event = Event()
        self.logs_dir = self.output_root / "logs"
        self.report_dir = self.output_root / "report"
        self.work_dir = self.output_root / "work"
        self.final_dir = self.output_root / "final"
        self.log_path = self.logs_dir / "auto_process.log"
        self.logger = logging.getLogger("auto_translate_video")
        self.on_log = on_log
        self.app_config = AppConfig.load()
        self.app_config.ffmpeg_path = ffmpeg_path
        self.app_config.ffprobe_path = ffprobe_path

        # Stages are stateless collaborators; the context carries per-run state.
        self._probe_stage = ProbeStage()
        self._asr_stage = AsrStage()
        self._tts_stage = TtsStage()
        self._render_stage = RenderStage()
        self._evaluator = RoundEvaluator()

    def _make_translate_stage(self) -> TranslateStage:
        # Pull the translation collaborators from the facade module so that tests
        # monkeypatching ``app.core.auto_translate_video.TranslationEngineManager``
        # (and ``SegmentTranslatorAdapter``) take effect at call time.
        import app.core.auto_translate_video as facade

        return TranslateStage(
            manager_cls=facade.TranslationEngineManager,
            segment_adapter_cls=facade.SegmentTranslatorAdapter,
        )

    # -- context ----------------------------------------------------------

    def _context(self) -> PipelineContext:
        return PipelineContext(
            input_video=self.input_video,
            output_root=self.output_root,
            config=self.config,
            app_config=self.app_config,
            ffmpeg=self.ffmpeg,
            cancel_event=self.cancel_event,
            on_log=self._log,
        )

    # -- run loop ---------------------------------------------------------

    def run(self) -> AutoTranslateRunResult:
        self._prepare_output_dirs()
        self._write_config()
        self.ffmpeg.validate()
        if not Path(self.input_video).exists():
            raise FileNotFoundError(f"KhÃng tìm thấy video gốc: {self.input_video}")

        self._log(f"Bắt đầu auto translate loop: input={self.input_video}")
        source_analysis = VideoAnalyzer(
            ffmpeg_path=self.ffmpeg.ffmpeg_path, ffprobe_path=self.ffmpeg.ffprobe_path
        ).analyze(
            self.input_video,
            output_dir=self.output_root,
            sample_count=5,
            on_log=self._log,
        )
        output_stem = _source_output_stem(self.input_video)
        target_final = self.final_dir / f"{output_stem}_vi_final.mp4"
        fixed_issues: list[str] = []
        best: tuple[float, Path, RoundEvaluation] | None = None
        previous_issues: list[str] = []
        current = self._initial_round_config()

        for round_index in range(1, int(self.config["max_rounds"]) + 1):
            current.round_index = round_index
            current.fixes_from_previous_round = self._fixes_for_previous(previous_issues, current)
            fixed_issues.extend(current.fixes_from_previous_round)
            round_dir = self.work_dir / f"round_{round_index:02d}"
            round_dir.mkdir(parents=True, exist_ok=True)
            self._log(f"========== Round {round_index} ==========")
            self._log(f"Config round: {asdict(current)}")
            artifacts = self._process_round(round_dir, current, source_duration=float(source_analysis.duration or 0.0))
            evaluation = self._evaluate_round(
                round_index,
                output_video=artifacts["round_video"],
                source_analysis=source_analysis,
                artifacts=artifacts,
                round_config=current,
            )
            self._write_evaluation(evaluation)
            if best is None or evaluation.overall_score > best[0]:
                best = (evaluation.overall_score, Path(artifacts["round_video"]), evaluation)
                copy2(artifacts["round_video"], target_final)
                self._log(f"Best video hiển tại -> {target_final} score={evaluation.overall_score:.4f}")
            if evaluation.passed:
                self._log(f"Round {round_index} đạt chuẩn production.")
                break
            previous_issues = list(evaluation.detected_issues)
            if not self.auto_improve:
                break
            current = self._next_config(current, evaluation)
        if best is None:
            raise RuntimeError("Pipeline khÃng tạo đÆợc video round nà o.")

        best_score, best_video, best_eval = best
        if not target_final.exists():
            copy2(best_video, target_final)
        final_report_json = best_eval.to_dict()
        final_report_json["best_video"] = str(best_video)
        final_report_json["final_video"] = str(target_final)
        final_report_path = self.report_dir / "evaluation_best.json"
        final_report_path.write_text(json.dumps(final_report_json, ensure_ascii=False, indent=2), encoding="utf-8")
        final_txt_path = self.report_dir / "evaluation_best.txt"
        final_txt_path.write_text(_format_evaluation_text(best_eval), encoding="utf-8")
        return AutoTranslateRunResult(
            final_video=str(target_final),
            best_video=str(best_video),
            best_score=best_score,
            rounds_run=best_eval.round,
            passed=best_eval.passed,
            fixed_issues=_dedupe(fixed_issues),
            remaining_issues=list(best_eval.detected_issues),
            report_json=str(final_report_path),
            report_txt=str(final_txt_path),
        )

    def _process_round(
        self, round_dir: Path, round_config: AutoTranslateRoundConfig, *, source_duration: float
    ) -> dict[str, str]:
        audio_dir = round_dir / "audio"
        tts_dir = round_dir / "tts"
        subtitle_dir = round_dir / "subtitle"
        text_dir = round_dir / "text_processing"
        render_dir = round_dir / "render"
        for directory in (audio_dir, tts_dir, subtitle_dir, text_dir, render_dir):
            directory.mkdir(parents=True, exist_ok=True)

        ctx = self._context()
        probe = self._probe_stage.run(ctx, source_duration=source_duration)
        video_meta = probe.video_meta
        original_audio = probe.original_audio

        asr = self._asr_stage.run(
            ctx,
            round_dir=round_dir,
            audio_dir=audio_dir,
            subtitle_dir=subtitle_dir,
            source_duration=source_duration,
            original_audio=original_audio,
        )

        translated_json = round_dir / "translated_segments.json"
        source_language = asr.source_language
        self._log(f"Dá‹ch: source_language={source_language}, target=vi.")
        translate = self._make_translate_stage().run(
            ctx,
            transcript_json=asr.transcript_json,
            translated_json=translated_json,
            source_language=source_language,
            timing_config=TranslationTimingConfig(
                target_language=str(self.config["target_language"]),
                max_lines=int(self.config["subtitle_max_lines"]),
                max_chars_per_line=int(round_config.subtitle_max_chars_per_line),
                chars_per_second=float(self.config.get("translation_chars_per_second") or 10.0),
                words_per_second=float(self.config.get("translation_words_per_second") or 2.0),
                max_speech_duration_ratio=float(self.config.get("translation_max_speech_duration_ratio") or 0.92),
            ),
            translated_srt=subtitle_dir / "translated.srt",
            translated_ass=subtitle_dir / "translated.ass",
        )

        tts = self._tts_stage.run(
            ctx,
            translated_json=translated_json,
            tts_dir=tts_dir,
            audio_dir=audio_dir,
            original_audio=original_audio,
            source_duration=source_duration,
        )

        render = self._render_stage.run(
            ctx,
            round_config=round_config,
            video_meta=video_meta,
            text_dir=text_dir,
            subtitle_dir=subtitle_dir,
            render_dir=render_dir,
            translated_json=translated_json,
            voice_timeline_json=tts.voice_timeline_json,
            final_audio=tts.final_audio,
            source_duration=source_duration,
        )

        return {
            "original_audio": str(original_audio),
            "transcript_json": str(asr.transcript_json),
            "source_srt": str(asr.source_srt),
            "translated_json": str(translate.translated_json),
            "translated_srt": str(translate.translated_srt),
            "translated_ass": str(translate.translated_ass),
            "voice_timeline_json": tts.voice_timeline_json,
            "full_voice_track": tts.full_voice_track,
            "final_audio": str(tts.final_audio),
            "text_region_timeline_json": render.text_region_timeline_json,
            "text_removal_report_json": render.text_removal_report_json,
            "processed_video": str(render.processed_video),
            "subtitle_ass": render.subtitle_ass,
            "subtitle_srt": render.subtitle_srt,
            "round_video": str(render.round_video),
        }

    # -- evaluation + auto improve ---------------------------------------

    def _evaluate_round(
        self,
        round_index: int,
        *,
        output_video: str,
        source_analysis,
        artifacts: dict[str, str],
        round_config: AutoTranslateRoundConfig,
    ) -> RoundEvaluation:
        return self._evaluator.evaluate(
            self._context(),
            round_index,
            output_video=output_video,
            source_analysis=source_analysis,
            artifacts=artifacts,
            round_config=round_config,
        )

    def _next_config(self, current: AutoTranslateRoundConfig, evaluation: RoundEvaluation) -> AutoTranslateRoundConfig:
        next_config = AutoTranslateRoundConfig(**asdict(current))
        if "original_text_not_clean" in evaluation.detected_issues:
            next_config.ocr_sample_interval = max(0.25, current.ocr_sample_interval * 0.75)
            next_config.bbox_padding = min(20, current.bbox_padding + 2)
            next_config.blur_strength = min(60, current.blur_strength + 8)
            next_config.text_remove_mode = "blur"
        if "voice_too_long" in evaluation.detected_issues:
            self.config["tts_speed_min"] = max(1.05, float(self.config["tts_speed_min"]))
            self.config["tts_speed_max"] = min(1.18, max(float(self.config["tts_speed_max"]), 1.18))
            self.config["asr_voice_min_segment_duration"] = min(
                2.4, max(1.9, float(self.config.get("asr_voice_min_segment_duration") or 1.65) + 0.25)
            )
            self.config["asr_voice_merge_max_duration"] = min(
                5.6, max(4.6, float(self.config.get("asr_voice_merge_max_duration") or 4.2) + 0.45)
            )
            self.config["translation_chars_per_second"] = max(
                9.5, float(self.config.get("translation_chars_per_second") or 11.5) * 0.94
            )
            self.config["translation_words_per_second"] = max(
                1.95, float(self.config.get("translation_words_per_second") or 2.35) * 0.96
            )
            self.config["translation_max_speech_duration_ratio"] = max(
                0.95, float(self.config.get("translation_max_speech_duration_ratio") or 1.05) - 0.02
            )
            next_config.subtitle_max_chars_per_line = max(24, current.subtitle_max_chars_per_line - 4)
        if "audio_quality_low" in evaluation.detected_issues:
            self.config["ducking_db"] = -20
        if "video_quality_low" in evaluation.detected_issues:
            next_config.render_crf = max(16, current.render_crf - 2)
        return next_config

    def _planned_fixes(self, issues: list[str], current: AutoTranslateRoundConfig) -> list[str]:
        return self._evaluator.planned_fixes(issues, current)

    def _fixes_for_previous(self, issues: list[str], current: AutoTranslateRoundConfig) -> list[str]:
        if not issues or current.round_index <= 1:
            return []
        return self._planned_fixes(issues, current)

    # -- backward-compatible delegators (used by tests/tools) ------------

    def _translate_round_subtitles(
        self,
        *,
        transcript_json: Path,
        translated_json: Path,
        source_language: str,
        timing_config: TranslationTimingConfig,
    ) -> None:
        self._make_translate_stage().translate_round_subtitles(
            self._context(),
            transcript_json=transcript_json,
            translated_json=translated_json,
            source_language=source_language,
            timing_config=timing_config,
        )

    def _translation_chunk_size(self) -> int:
        return self._make_translate_stage().translation_chunk_size(self._context())

    def _initial_round_config(self) -> AutoTranslateRoundConfig:
        return AutoTranslateRoundConfig(
            round_index=1,
            ocr_sample_interval=float(self.config["ocr_sample_interval"]),
            bbox_padding=int(self.config["bbox_padding"]),
            blur_strength=int(self.config["blur_strength"]),
            text_remove_mode=str(self.config["text_remove_mode"]),
            render_crf=int(self.config["render_crf"]),
            subtitle_position=str(self.config["subtitle_position"]),
            subtitle_max_chars_per_line=int(self.config["subtitle_max_chars_per_line"]),
        )

    def _transcript_language(self, transcript_json: Path) -> str:
        return self._context().transcript_language(transcript_json)

    # -- bookkeeping ------------------------------------------------------

    def _prepare_output_dirs(self) -> None:
        for directory in (self.output_root, self.logs_dir, self.report_dir, self.work_dir, self.final_dir):
            directory.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)s | %(message)s",
            handlers=[
                logging.StreamHandler(),
                logging.FileHandler(self.log_path, encoding="utf-8"),
            ],
            force=True,
        )

    def _write_config(self) -> None:
        path = self.output_root / "config.json"
        path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_evaluation(self, evaluation: RoundEvaluation) -> None:
        json_path = self.report_dir / f"evaluation_round_{evaluation.round}.json"
        txt_path = self.report_dir / f"evaluation_round_{evaluation.round}.txt"
        json_path.write_text(json.dumps(evaluation.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(_format_evaluation_text(evaluation), encoding="utf-8")
        self._log(f"Äã ghi report round {evaluation.round}: {json_path} | {txt_path}")

    def _log(self, message: str) -> None:
        self.logger.info(message)
        if self.on_log:
            self.on_log(message)
