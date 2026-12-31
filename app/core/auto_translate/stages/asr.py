"""ASR stage: produce a clean, voice-friendly source transcript and source SRT.

Responsibilities:
- Transcribe speech with timestamps (with caching + optional language rerun).
- Fall back to in-frame OCR/caption text when speech is absent.
- Stabilise short segments for natural TTS pacing.
- Optionally refine the transcript against hard-subtitle OCR (+ local STT repair).
- Export the validated ``source.srt``.

The ``SpeechToTextService`` and ``OCRTextDetector`` collaborators are injected so
the stage can be unit-tested with light fakes.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from shutil import copy2
from typing import Any

from app.core.asr_segments import save_transcript_segments_result
from app.core.auto_translate.artifacts import AsrResult
from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.text_utils import (
    _auto_stt_rerun_language,
    _auto_stt_rerun_model,
    _build_transcript_segments_from_ocr_entries,
    _clean_ocr_caption_text,
    _infer_text_language,
    _json_segment_count,
    _merge_transcript_group,
    _merge_transcript_segments_with_ocr_entries,
    _ocr_segment_needs_stt_repair,
    _safe_float_value,
    _safe_name,
    _should_prefer_ocr_transcript,
    _stt_repair_is_better,
    _transcript_json_to_document,
    _transcript_segment_dict,
    _trim_stt_repair_context_overlap,
    _valid_transcript_json,
    _very_short_text,
)
from app.core.ocr_text_detector import OCRTextDetector
from app.core.stt import SpeechToTextService
from app.core.stt_presets import DEFAULT_STT_PRESET
from app.core.subtitle import SubtitleProcessor
from app.core.text_region_tracker import TextRegionTracker, TextRegionTrackerConfig


class AsrStage:
    def __init__(self, *, stt_cls=SpeechToTextService, ocr_detector_cls=OCRTextDetector):
        self._stt_cls = stt_cls
        self._ocr_detector_cls = ocr_detector_cls

    def run(
        self,
        ctx: PipelineContext,
        *,
        round_dir: Path,
        audio_dir: Path,
        subtitle_dir: Path,
        source_duration: float,
        original_audio: Path,
    ) -> AsrResult:
        transcript_json = round_dir / "transcript_segments.json"
        try:
            self.transcribe(ctx, audio_dir=audio_dir, transcript_json=transcript_json)
        except Exception as exc:
            if ctx.cancel_event.is_set():
                raise
            ctx.log(f"ASR: STT loi ({exc}); thu fallback OCR/caption trong frame de tao source SRT.")

        if _json_segment_count(str(transcript_json)) <= 0:
            ctx.log("ASR: transcript rỗng, thử fallback OCR/caption trong frame để tạo source SRT.")
            self.restore_transcript_from_video_text(ctx, transcript_json, source_duration=source_duration)
            if _json_segment_count(str(transcript_json)) <= 0:
                raise RuntimeError(
                    "Không tạo được source.srt: STT không phát hiện thoại và OCR/caption không đọc được text trong video."
                )

        self.stabilize_transcript_segments_for_voice(ctx, transcript_json)
        self.refine_transcript_segments_with_source_ocr(
            ctx,
            transcript_json,
            source_duration=source_duration,
            reference_audio=original_audio,
        )
        source_srt = subtitle_dir / "source.srt"
        self.export_source_srt(ctx, transcript_json, source_srt)
        from app.core.auto_translate.text_utils import _subtitle_srt_valid

        if not _subtitle_srt_valid(str(source_srt), duration_seconds=source_duration):
            raise RuntimeError(f"source.srt rỗng hoặc timestamp không hợp lệ: {source_srt}")
        return AsrResult(
            transcript_json=transcript_json,
            source_srt=source_srt,
            source_language=ctx.transcript_language(transcript_json),
        )

    def transcribe(self, ctx: PipelineContext, *, audio_dir: Path, transcript_json: Path) -> None:
        stt = self._stt_cls(
            model_name=str(ctx.config.get("asr_model") or DEFAULT_STT_PRESET),
            device=str(ctx.config.get("asr_device") or "cpu"),
        )
        ctx.log("ASR: bắt đầu nhận diển lái thoại cà timestamp.")
        if self.restore_cached_transcript(ctx, transcript_json):
            return
        stt.transcribe_video(
            ctx.input_video,
            str(audio_dir / "asr_16k.wav"),
            ffmpeg_path=ctx.ffmpeg.ffmpeg_path,
            ffprobe_path=ctx.ffmpeg.ffprobe_path,
            cache_dir=str(ctx.cache_dir / "stt_audio"),
            reuse_audio_cache=True,
            language=str(ctx.config.get("source_language") or "") or None,
            transcript_segments_output_path=transcript_json,
            on_log=ctx.log,
            cancel_event=ctx.cancel_event,
        )
        if stt.last_transcript_segments_result is not None:
            save_transcript_segments_result(stt.last_transcript_segments_result, transcript_json)
        if not transcript_json.exists():
            raise RuntimeError("ASR did not create transcript_segments.json.")
        rerun_language = None
        if bool(ctx.config.get("asr_confirm_detected_language", False)):
            rerun_language = _auto_stt_rerun_language(
                requested_language=str(ctx.config.get("source_language") or ""),
                detected_language=ctx.transcript_language(transcript_json),
            )
        elif not str(ctx.config.get("source_language") or "").strip():
            detected_language = ctx.transcript_language(transcript_json)
            if detected_language:
                ctx.log(
                    "ASR: bo qua rerun theo ngon ngu detect "
                    f"({detected_language}) de tiet kiem thoi gian; bat asr_confirm_detected_language neu can uu tien do chuan."
                )
        if rerun_language is not None:
            rerun_model = _auto_stt_rerun_model(
                str(ctx.config.get("asr_model") or DEFAULT_STT_PRESET),
                rerun_language,
            )
            if rerun_model != stt.model_name or rerun_language:
                ctx.log(
                    "ASR: auto-detect ra zh khi dang auto, "
                    f"rerun bang model={rerun_model} language={rerun_language} de on dinh transcript hon."
                )
                rerun_stt = self._stt_cls(
                    model_name=rerun_model,
                    device=str(ctx.config.get("asr_device") or "cpu"),
                )
                rerun_stt.transcribe_video(
                    ctx.input_video,
                    str(audio_dir / "asr_16k.wav"),
                    ffmpeg_path=ctx.ffmpeg.ffmpeg_path,
                    ffprobe_path=ctx.ffmpeg.ffprobe_path,
                    cache_dir=str(ctx.cache_dir / "stt_audio"),
                    reuse_audio_cache=True,
                    language=rerun_language,
                    transcript_segments_output_path=transcript_json,
                    on_log=ctx.log,
                    cancel_event=ctx.cancel_event,
                )
                if rerun_stt.last_transcript_segments_result is not None:
                    save_transcript_segments_result(rerun_stt.last_transcript_segments_result, transcript_json)
        self.save_transcript_cache(ctx, transcript_json)

    def export_source_srt(self, ctx: PipelineContext, transcript_json: Path, output_srt: Path) -> None:
        document = _transcript_json_to_document(transcript_json)
        SubtitleProcessor().write_srt(document, str(output_srt))
        ctx.log(f"ASR: đã xuất source.srt -> {output_srt}")

    # -- transcript cache --------------------------------------------------

    def restore_cached_transcript(self, ctx: PipelineContext, transcript_json: Path) -> bool:
        if not bool(ctx.config.get("reuse_asr_transcript_cache", True)):
            return False
        if _valid_transcript_json(transcript_json):
            ctx.log(f"ASR cache: reuse transcript hiện có -> {transcript_json}")
            self.save_transcript_cache(ctx, transcript_json, overwrite=False)
            return True
        for candidate in self.transcript_cache_candidates(ctx, transcript_json):
            if not _valid_transcript_json(candidate):
                continue
            transcript_json.parent.mkdir(parents=True, exist_ok=True)
            copy2(candidate, transcript_json)
            ctx.log(f"ASR cache: khôi phục transcript từ {candidate} -> {transcript_json}")
            return True
        return False

    def save_transcript_cache(self, ctx: PipelineContext, transcript_json: Path, *, overwrite: bool = True) -> None:
        if not _valid_transcript_json(transcript_json):
            return
        cache_path = self.transcript_cache_path(ctx)
        if cache_path.exists() and not overwrite:
            return
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        copy2(transcript_json, cache_path)
        ctx.log(f"ASR cache: lưu transcript -> {cache_path}")

    def transcript_cache_candidates(self, ctx: PipelineContext, target: Path) -> list[Path]:
        candidates: list[Path] = [self.transcript_cache_path(ctx)]
        try:
            work_candidates = sorted(
                ctx.work_dir.glob("round_*/transcript_segments.json"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except Exception:
            work_candidates = []
        for item in work_candidates:
            try:
                if item.resolve() == target.resolve():
                    continue
            except Exception:
                pass
            candidates.append(item)
        return candidates

    def transcript_cache_path(self, ctx: PipelineContext) -> Path:
        try:
            identity = str(Path(ctx.input_video).resolve())
        except Exception:
            identity = str(ctx.input_video)
        digest = hashlib.sha1(identity.encode("utf-8", errors="ignore")).hexdigest()[:12]
        return ctx.cache_dir / "asr_segments" / f"{_safe_name(Path(ctx.input_video).stem)[:42]}_{digest}.json"

    # -- transcript shaping ------------------------------------------------

    def stabilize_transcript_segments_for_voice(self, ctx: PipelineContext, transcript_json: Path) -> None:
        try:
            payload = json.loads(transcript_json.read_text(encoding="utf-8"))
        except Exception as exc:
            ctx.log(f"ASR merge: khÃng đác đÆợc transcript đề gứp segment ngắn: {exc}")
            return
        summary = payload.get("summary") if isinstance(payload, dict) else None
        if isinstance(summary, dict) and summary.get("source_ocr_refine_applied"):
            ctx.log("ASR merge: transcript da OCR refine tu lan truoc, bo qua merge lai de tranh cong don segment.")
            return
        raw_segments = payload.get("segments") if isinstance(payload, dict) else None
        if not isinstance(raw_segments, list) or not raw_segments:
            return

        min_duration = max(0.6, float(ctx.config.get("asr_voice_min_segment_duration") or 1.65))
        merge_max_gap = max(0.0, float(ctx.config.get("asr_voice_merge_max_gap") or 0.45))
        max_duration = max(min_duration, float(ctx.config.get("asr_voice_merge_max_duration") or 4.2))
        segments = [_transcript_segment_dict(item) for item in raw_segments if isinstance(item, dict)]
        segments = [item for item in segments if item is not None and item["end_time"] > item["start_time"] and item["original_text"]]
        if len(segments) <= 1:
            return

        merged: list[dict[str, Any]] = []
        index = 0
        merge_events = 0
        while index < len(segments):
            group = [segments[index]]
            index += 1
            while index < len(segments):
                candidate = segments[index]
                gap = max(0.0, candidate["start_time"] - group[-1]["end_time"])
                combined_duration = max(0.0, candidate["end_time"] - group[0]["start_time"])
                group_duration = max(0.0, group[-1]["end_time"] - group[0]["start_time"])
                should_merge = (
                    gap <= merge_max_gap
                    and combined_duration <= max_duration
                    and (
                        group_duration < min_duration
                        or candidate["duration"] < min_duration
                        or _very_short_text(candidate["original_text"])
                    )
                )
                if not should_merge:
                    break
                group.append(candidate)
                index += 1
            if len(group) > 1:
                merge_events += len(group) - 1
            merged.append(_merge_transcript_group(group))

        for new_index, item in enumerate(merged, start=1):
            item["id"] = f"seg_{new_index:04d}"
            item["start_time"] = round(float(item["start_time"]), 3)
            item["end_time"] = round(float(item["end_time"]), 3)
            item["duration"] = round(max(0.0, float(item["end_time"]) - float(item["start_time"])), 3)
        if len(merged) == len(raw_segments):
            return
        payload["segments"] = merged
        summary = payload.setdefault("summary", {})
        if isinstance(summary, dict):
            summary["segment_count_before_voice_merge"] = len(raw_segments)
            summary["segment_count"] = len(merged)
            summary["voice_merge_count"] = merge_events
            summary["total_speech_duration"] = round(sum(float(item["duration"]) for item in merged), 3)
        warnings = payload.setdefault("warnings", [])
        if isinstance(warnings, list):
            warnings.append(
                "Gứp segment ASR ngắn trÆớc dá‹ch/TTS đề voice khớp timeline và  tránh trim mất lái."
            )
        transcript_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.log(
            "ASR merge cho voice: "
            f"{len(raw_segments)} -> {len(merged)} segment, gứp={merge_events}, "
            f"min={min_duration:.2f}s, gap<={merge_max_gap:.2f}s."
        )

    def refine_transcript_segments_with_source_ocr(
        self,
        ctx: PipelineContext,
        transcript_json: Path,
        *,
        source_duration: float,
        reference_audio: Path,
    ) -> None:
        if not bool(ctx.config.get("source_ocr_refine_enabled", True)):
            return
        try:
            payload = json.loads(transcript_json.read_text(encoding="utf-8"))
        except Exception as exc:
            ctx.log(f"ASR OCR refine: khong doc duoc transcript de doi chieu caption: {exc}")
            return
        summary = payload.get("summary") if isinstance(payload, dict) else None
        if isinstance(summary, dict) and summary.get("source_ocr_refine_applied"):
            ctx.log("ASR OCR refine: transcript da OCR refine tu lan truoc, bo qua refine lai de tranh suy giam chat luong.")
            return
        raw_segments = payload.get("segments") if isinstance(payload, dict) else None
        if not isinstance(raw_segments, list) or len(raw_segments) < 3:
            return
        segments = [_transcript_segment_dict(item) for item in raw_segments if isinstance(item, dict)]
        segments = [item for item in segments if item is not None and item["original_text"]]
        if len(segments) < 3:
            return

        scan_windows = [
            {
                "start_time": max(0.0, float(item["start_time"]) - 0.18),
                "end_time": min(max(0.0, float(source_duration or 0.0)), float(item["end_time"]) + 0.18) if source_duration > 0 else float(item["end_time"]) + 0.18,
            }
            for item in segments
        ]
        scan_windows = [item for item in scan_windows if item["end_time"] > item["start_time"]]
        if not scan_windows:
            return

        ocr_dir = transcript_json.parent / "source_caption_ocr"
        ocr_dir.mkdir(parents=True, exist_ok=True)
        ocr_json = ocr_dir / "ocr_text_detections.json"
        timeline_json = ocr_dir / "text_region_timeline.json"

        sample_interval = max(0.35, min(1.0, float(ctx.config.get("source_ocr_refine_sample_interval") or 0.6)))
        max_frames = max(24, min(240, int(ctx.config.get("source_ocr_refine_max_frames") or 180)))
        min_confidence = max(20.0, min(100.0, float(ctx.config.get("source_ocr_refine_min_confidence") or 45.0)))
        padding = max(8, min(36, int(ctx.config.get("bbox_padding") or 12)))

        detector = self._ocr_detector_cls(
            ffmpeg_path=ctx.ffmpeg.ffmpeg_path,
            ffprobe_path=ctx.ffmpeg.ffprobe_path,
        )
        if not detector.adapter.available():
            ctx.log("ASR OCR refine: OCR engine chua san sang, bo qua buoc lam sach transcript bang hard subtitle.")
            return

        ctx.log(
            "ASR OCR refine: quet hard subtitle truoc khi dich "
            f"(windows={len(scan_windows)}, interval={sample_interval:.2f}s, max_frames={max_frames})."
        )
        try:
            ocr = detector.detect_video_text(
                ctx.input_video,
                output_json_path=ocr_json,
                sample_interval=sample_interval,
                min_confidence=min_confidence,
                padding=padding,
                bottom_priority=True,
                max_frames=max_frames,
                scan_every_frame=False,
                ocr_parallelism=4,
                scan_windows=scan_windows,
                on_log=ctx.log,
            )
        except Exception as exc:
            ctx.log(f"ASR OCR refine: quet subtitle cứng that bai, giu transcript STT goc. Loi: {exc}")
            return

        subtitle_detections = [
            item
            for item in ocr.detections
            if str(getattr(item, "text", "") or "").strip()
            and str(getattr(item, "region", "") or "").strip().lower() in {"subtitle", "bottom"}
        ]
        if len(subtitle_detections) < max(3, min(8, len(segments) // 5)):
            ctx.log(
                f"ASR OCR refine: OCR subtitle qua it ({len(subtitle_detections)} detection), giu transcript STT goc."
            )
            return

        try:
            metadata = ctx.ffmpeg.probe_video(ctx.input_video, require_audio=False)
            canvas_width = int(metadata.width or 0)
            canvas_height = int(metadata.height or 0)
        except Exception:
            canvas_width = 0
            canvas_height = 0

        timeline = TextRegionTracker(
            TextRegionTrackerConfig(
                min_duration=0.2,
                max_gap=max(0.55, min(1.2, sample_interval * 1.8)),
                bbox_merge_threshold=0.22,
                padding=padding,
                bbox_mode="union",
            )
        ).build_timeline(
            subtitle_detections,
            sample_interval=ocr.sample_interval,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            input_ocr_json=str(ocr_json),
            output_json_path=timeline_json,
            on_log=ctx.log,
        )
        if not timeline.timeline:
            ctx.log("ASR OCR refine: khong tao duoc timeline subtitle OCR, giu transcript STT goc.")
            return

        ocr_transcript_segments = _build_transcript_segments_from_ocr_entries(
            timeline.timeline,
            source_duration=source_duration,
        )
        if _should_prefer_ocr_transcript(segments, ocr_transcript_segments, source_duration=source_duration):
            repaired_segments, stt_repair_count = self.repair_ocr_segments_with_local_stt(
                ctx,
                ocr_transcript_segments,
                reference_audio=reference_audio,
                source_language=str(payload.get("language") or ""),
                temp_dir=ocr_dir,
            )
            payload["segments"] = repaired_segments
            summary = payload.setdefault("summary", {})
            if isinstance(summary, dict):
                summary["source_ocr_refine_applied"] = True
                summary["source_ocr_refine_mode"] = "ocr_primary"
                summary["source_ocr_refine_replaced_segments"] = len(segments)
                summary["source_ocr_refine_group_count"] = len(repaired_segments)
                summary["source_ocr_refine_timeline_count"] = len(timeline.timeline)
                summary["source_ocr_refine_stt_repair_count"] = stt_repair_count
                summary["segment_count"] = len(repaired_segments)
                summary["total_speech_duration"] = round(sum(float(item["duration"]) for item in repaired_segments), 3)
            warnings = payload.setdefault("warnings", [])
            if isinstance(warnings, list):
                warnings.append(
                    "Dung hard subtitle OCR lam transcript nguon chinh vi do phu cao va chat luong on dinh hon STT."
                )
            transcript_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            self.save_transcript_cache(ctx, transcript_json)
            ctx.log(
                "ASR OCR refine: dung transcript OCR lam nguon chinh "
                f"({len(segments)} STT -> {len(repaired_segments)} OCR segment, STT repair={stt_repair_count})."
            )
            return

        refined_segments, stats = _merge_transcript_segments_with_ocr_entries(
            segments,
            timeline.timeline,
            source_duration=source_duration,
        )
        if stats["replaced_segment_count"] <= 0:
            ctx.log("ASR OCR refine: khong co segment nao duoc OCR cai thien ro rang, giu transcript STT goc.")
            return

        repaired_segments, stt_repair_count = self.repair_ocr_segments_with_local_stt(
            ctx,
            refined_segments,
            reference_audio=reference_audio,
            source_language=str(payload.get("language") or ""),
            temp_dir=ocr_dir,
        )
        payload["segments"] = repaired_segments
        summary = payload.setdefault("summary", {})
        if isinstance(summary, dict):
            summary["source_ocr_refine_applied"] = True
            summary["source_ocr_refine_replaced_segments"] = stats["replaced_segment_count"]
            summary["source_ocr_refine_group_count"] = stats["merged_group_count"]
            summary["source_ocr_refine_timeline_count"] = len(timeline.timeline)
            summary["source_ocr_refine_stt_repair_count"] = stt_repair_count
            summary["segment_count"] = len(repaired_segments)
            summary["total_speech_duration"] = round(sum(float(item["duration"]) for item in repaired_segments), 3)
        warnings = payload.setdefault("warnings", [])
        if isinstance(warnings, list):
            warnings.append(
                "Doi chieu hard subtitle OCR truoc khi dich de sua cac doan STT bi lech nghia/vo cau."
            )
        transcript_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.save_transcript_cache(ctx, transcript_json)
        ctx.log(
            "ASR OCR refine: "
            f"da sua {stats['replaced_segment_count']} segment, gom {stats['merged_group_count']} nhom OCR, "
            f"tong segment moi={len(repaired_segments)}, STT repair={stt_repair_count}."
        )

    def repair_ocr_segments_with_local_stt(
        self,
        ctx: PipelineContext,
        segments: list[dict[str, Any]],
        *,
        reference_audio: Path,
        source_language: str,
        temp_dir: Path,
    ) -> tuple[list[dict[str, Any]], int]:
        if not bool(ctx.config.get("source_ocr_refine_stt_repair_enabled", True)):
            return list(segments), 0
        if not reference_audio.exists():
            return list(segments), 0
        max_segments = max(0, min(12, int(ctx.config.get("source_ocr_refine_stt_repair_max_segments") or 8)))
        if max_segments <= 0:
            return list(segments), 0
        candidate_indexes = [
            index
            for index, item in enumerate(segments)
            if _ocr_segment_needs_stt_repair(str(item.get("original_text") or ""))
        ][:max_segments]
        if not candidate_indexes:
            return list(segments), 0

        padding = max(0.05, min(0.45, float(ctx.config.get("source_ocr_refine_stt_repair_padding") or 0.22)))
        repair_dir = temp_dir / "stt_repair"
        repair_dir.mkdir(parents=True, exist_ok=True)
        repaired_segments = [dict(item) for item in segments]
        stt = self._stt_cls(
            model_name=str(ctx.config.get("asr_model") or DEFAULT_STT_PRESET),
            device=str(ctx.config.get("asr_device") or "cpu"),
        )
        normalized_language = str(source_language or "").strip().lower()
        whisper_language = normalized_language if normalized_language not in {"", "auto", "und"} else None
        repaired_count = 0
        ctx.log(f"ASR OCR refine: STT repair {len(candidate_indexes)} segment OCR nghi loi.")
        for candidate_index in candidate_indexes:
            item = repaired_segments[candidate_index]
            start_time = max(0.0, _safe_float_value(item.get("start_time"), 0.0))
            end_time = max(start_time + 0.4, _safe_float_value(item.get("end_time"), start_time))
            clip_start = max(0.0, start_time - padding)
            clip_end = max(clip_start + 0.8, end_time + padding)
            clip_path = repair_dir / f"seg_{candidate_index + 1:04d}.wav"
            try:
                self.extract_audio_clip(ctx, reference_audio, clip_path, start_time=clip_start, end_time=clip_end)
                document = stt.transcribe(str(clip_path), language=whisper_language)
            except Exception as exc:
                ctx.log(f"ASR OCR refine: STT repair fail seg_{candidate_index + 1:04d}: {exc}")
                continue
            repaired_text = re.sub(
                r"\s+",
                " ",
                " ".join(str(line.text or "").strip() for line in document.lines).strip(),
            ).strip()
            previous_text = str(repaired_segments[candidate_index - 1].get("original_text") or "") if candidate_index > 0 else ""
            repaired_text = _trim_stt_repair_context_overlap(previous_text, repaired_text)
            if not _stt_repair_is_better(str(item.get("original_text") or ""), repaired_text):
                continue
            item["original_text"] = repaired_text
            repaired_count += 1
            ctx.log(f"ASR OCR refine: STT repair seg_{candidate_index + 1:04d} -> {repaired_text}")
        return repaired_segments, repaired_count

    def extract_audio_clip(
        self,
        ctx: PipelineContext,
        source_audio: Path,
        output_audio: Path,
        *,
        start_time: float,
        end_time: float,
    ) -> None:
        output_audio.parent.mkdir(parents=True, exist_ok=True)
        args = [
            ctx.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-ss",
            f"{max(0.0, float(start_time)):.3f}",
            "-to",
            f"{max(float(start_time) + 0.1, float(end_time)):.3f}",
            "-i",
            str(source_audio),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(output_audio),
        ]
        ctx.ffmpeg.run_command(args, cancel_event=ctx.cancel_event)
        if not output_audio.exists() or output_audio.stat().st_size <= 44:
            raise RuntimeError(f"Khong tao duoc audio clip repair: {output_audio}")

    def restore_transcript_from_video_text(
        self, ctx: PipelineContext, transcript_json: Path, *, source_duration: float
    ) -> None:
        try:
            result = self._ocr_detector_cls(
                ffmpeg_path=ctx.ffmpeg.ffmpeg_path,
                ffprobe_path=ctx.ffmpeg.ffprobe_path,
            ).detect_video_text(
                ctx.input_video,
                sample_interval=0.5,
                min_confidence=35.0,
                padding=14,
                bottom_priority=True,
                max_frames=48,
                on_log=ctx.log,
            )
        except Exception as exc:
            ctx.log(f"OCR fallback source SRT lỗi: {exc}")
            return
        candidates = [
            item
            for item in result.detections
            if str(getattr(item, "text", "") or "").strip()
            and str(getattr(item, "region", "") or "").lower() in {"subtitle", "bottom", "title", "body"}
        ]
        if not candidates:
            ctx.log("OCR fallback source SRT: không có text OCR đủ rõ để tạo transcript.")
            return
        candidates.sort(key=lambda item: float(getattr(item, "timestamp", 0.0) or 0.0))
        segments: list[dict[str, Any]] = []
        previous_text = ""
        safe_duration = max(0.1, float(source_duration or 0.0))
        for item in candidates:
            text = _clean_ocr_caption_text(str(getattr(item, "text", "") or ""))
            if not text or text.casefold() == previous_text.casefold():
                continue
            timestamp = max(0.0, min(safe_duration, float(getattr(item, "timestamp", 0.0) or 0.0)))
            start = max(0.0, timestamp - 0.35)
            end = min(safe_duration, max(start + 0.8, timestamp + 1.6))
            segments.append(
                {
                    "id": f"ocr_{len(segments) + 1:04d}",
                    "start_time": round(start, 3),
                    "end_time": round(end, 3),
                    "duration": round(max(0.0, end - start), 3),
                    "original_text": text,
                    "confidence": round(float(getattr(item, "confidence", 0.0) or 0.0), 4),
                }
            )
            previous_text = text
        if not segments:
            ctx.log("OCR fallback source SRT: text OCR bị trùng/rỗng sau lọc.")
            return
        combined = " ".join(item["original_text"] for item in segments[:8])
        payload = {
            "language": _infer_text_language(combined) or "auto",
            "source": "ocr_fallback",
            "segments": segments,
        }
        transcript_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.log(f"OCR fallback source SRT: tạo {len(segments)} segment từ text trong video -> {transcript_json}")
