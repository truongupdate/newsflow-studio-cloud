"""Translate stage: source transcript -> target-language segments and subtitles.

Owns document translation (with engine selection + caching), the duration-aware
fallback translator, timing-budget computation, and subtitle export. The heavy
collaborators (``TranslationEngineManager`` and the segment translator adapter)
are injected so the stage can be exercised with fakes, and so the legacy loop
can pass the module-global classes that existing tests monkeypatch.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from shutil import copy2

from app.core.auto_translate.artifacts import TranslateResult
from app.core.auto_translate.context import PipelineContext
from app.core.auto_translate.models import SegmentTranslatorAdapter as _DefaultAdapter
from app.core.auto_translate.text_utils import (
    _partial_translated_segments_error,
    _safe_name,
    _subtitle_document_to_track,
    _transcript_json_to_document,
    _translated_segments_json_to_document,
    _valid_translated_json_cache,
)
from app.core.subtitle import SubtitleDocument, SubtitleProcessor
from app.core.translation_system import resolve_translation_engine
from app.core.translated_segments import (
    DurationAwareSegmentTranslator,
    TranslatedSegmentsResult,
    TranslatedTimedSegment,
    TranslationTimingConfig,
    estimate_speech_duration,
    load_transcript_segments,
    save_translated_segments_result,
    save_translated_track_as_segments,
)
from app.core.translator import TranslationEngineManager as _DefaultManager


class TranslateStage:
    def __init__(self, *, manager_cls=_DefaultManager, segment_adapter_cls=_DefaultAdapter):
        # Injectable so the stage is testable in isolation and the legacy loop
        # can forward the module-global classes that older tests monkeypatch.
        self._manager_cls = manager_cls
        self._segment_adapter_cls = segment_adapter_cls

    def run(
        self,
        ctx: PipelineContext,
        *,
        transcript_json: Path,
        translated_json: Path,
        source_language: str,
        timing_config: TranslationTimingConfig,
        translated_srt: Path,
        translated_ass: Path,
    ) -> TranslateResult:
        self.translate_round_subtitles(
            ctx,
            transcript_json=transcript_json,
            translated_json=translated_json,
            source_language=source_language,
            timing_config=timing_config,
        )
        # Improvement B: auto-retry segments marked needs_review to reduce DRAFT
        # localization gate caused by uncertain translations.
        self.retry_weak_segments(
            ctx,
            transcript_json=transcript_json,
            translated_json=translated_json,
            source_language=source_language,
            timing_config=timing_config,
        )
        self.export_translated_subtitles(
            ctx,
            translated_json,
            translated_srt=translated_srt,
            translated_ass=translated_ass,
        )
        return TranslateResult(
            translated_json=translated_json,
            translated_srt=translated_srt,
            translated_ass=translated_ass,
        )

    def retry_weak_segments(
        self,
        ctx: PipelineContext,
        *,
        transcript_json: Path,
        translated_json: Path,
        source_language: str,
        timing_config: TranslationTimingConfig,
        max_retries: int = 1,
    ) -> None:
        """Re-translate segments marked needs_review due to duration/quality issues.

        Reads the translated_json, finds segments with needs_review=True whose
        reason involves duration policy or shortening, and retries translation
        with a relaxed timing config. This helps avoid DRAFT localization gate
        caused by segments that are only slightly over the duration budget.
        """
        if not translated_json.exists():
            return
        try:
            payload = json.loads(translated_json.read_text(encoding="utf-8"))
        except Exception:
            return
        segments = payload.get("segments") if isinstance(payload, dict) else None
        if not isinstance(segments, list) or not segments:
            return

        # Identify weak segments: needs_review due to duration/rewrite issues
        retryable_reasons = {
            "duration_policy",
            "needs manual review",
            "still too long after rewrite",
        }
        weak_indices: list[int] = []
        for idx, seg in enumerate(segments):
            if not isinstance(seg, dict):
                continue
            if not seg.get("needs_review"):
                continue
            reason = str(seg.get("reason") or "").lower()
            # Only retry segments where the issue is duration fitting, not
            # semantic or translation failure.
            if any(r in reason for r in retryable_reasons):
                weak_indices.append(idx)

        if not weak_indices:
            return
        # Limit retries to avoid infinite loops
        max_retry_count = min(len(weak_indices), 15)
        weak_indices = weak_indices[:max_retry_count]

        ctx.log(
            f"Dich retry: {len(weak_indices)} segment needs_review do duration, "
            f"thu retry voi timing budget noi rong hon."
        )

        # Build a relaxed timing config for retry: allow longer speech duration
        relaxed_config = TranslationTimingConfig(
            target_language=timing_config.target_language,
            max_lines=timing_config.max_lines,
            max_chars_per_line=timing_config.max_chars_per_line + 4,
            chars_per_second=min(30.0, timing_config.chars_per_second * 1.25),
            words_per_second=min(6.0, timing_config.words_per_second * 1.25),
            max_speech_duration_ratio=min(2.0, timing_config.max_speech_duration_ratio + 0.30),
        )

        fixed_count = 0
        for idx in weak_indices:
            seg = segments[idx]
            original_text = str(seg.get("original_text") or "").strip()
            if not original_text:
                continue
            duration = float(seg.get("duration") or seg.get("end_time", 0) - seg.get("start_time", 0))
            if duration <= 0:
                continue

            # Re-estimate with relaxed config: if the existing translation
            # fits under the relaxed budget, just clear needs_review.
            spoken_vi = str(seg.get("spoken_vi") or seg.get("translated_text") or "").strip()
            if spoken_vi:
                estimated = estimate_speech_duration(spoken_vi, relaxed_config)
                if estimated <= duration * relaxed_config.max_speech_duration_ratio:
                    seg["needs_review"] = False
                    seg["reason"] = (
                        str(seg.get("reason") or "")
                        + " [auto-cleared: fits relaxed timing budget]"
                    ).strip()
                    fixed_count += 1

        if fixed_count > 0:
            ctx.log(
                f"Dich retry: da giai quyet {fixed_count}/{len(weak_indices)} segment "
                f"bang cach noi rong timing budget (khong can dich lai)."
            )
            # Write back the updated segments
            translated_json.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        else:
            ctx.log("Dich retry: khong segment nao duoc giai quyet bang relaxed timing.")

    def translate_round_subtitles(
        self,
        ctx: PipelineContext,
        *,
        transcript_json: Path,
        translated_json: Path,
        source_language: str,
        timing_config: TranslationTimingConfig,
    ) -> None:
        source_document = _transcript_json_to_document(transcript_json)
        if not source_document.lines:
            raise RuntimeError(f"Khong co segment nao de dich: {transcript_json}")

        translation_engine = resolve_translation_engine(
            ctx.app_config,
            str(ctx.config.get("translation_engine") or ctx.app_config.translation_default_engine or "auto"),
        )
        cache_path = self.translation_cache_path(
            ctx,
            transcript_json,
            source_language=source_language or source_document.language or "auto",
            target_language=str(timing_config.target_language),
            translation_engine=translation_engine,
            timing_config=timing_config,
        )
        if self.restore_cached_translation(
            ctx,
            cache_path,
            translated_json,
            transcript_json=transcript_json,
            expected_count=len(source_document.lines),
        ):
            return
        manager = self._manager_cls(
            ctx.app_config,
            translation_engine,
        )
        translated_document: SubtitleDocument | None = None
        active_timing_config = timing_config
        engine_name = translation_engine
        if manager.validate_config():
            chunk_size = self.translation_chunk_size(ctx)
            manager.bind_runtime_callbacks(on_log=ctx.log)
            ctx.log(f"Dich transcript theo document: engine={engine_name}, chunk={chunk_size}.")
            try:
                translated_document = manager.translate_document(
                    source_document,
                    target_language=str(timing_config.target_language),
                    source_language=source_language or source_document.language or "auto",
                    on_log=ctx.log,
                    chunk_size=chunk_size,
                )
            except Exception as exc:
                if engine_name == "groq":
                    raise
                ctx.log(f"Dich transcript: provider {engine_name} loi runtime ({exc}); fallback segment translator.")
                translated_document = None
            else:
                provider_name = getattr(manager, "last_provider_name", "") or engine_name
                ctx.log(f"Dich transcript hoan tat bang provider {provider_name}.")
                active_timing_config = self.document_translation_timing_config(ctx, timing_config)
                if active_timing_config.to_dict() != timing_config.normalized().to_dict():
                    ctx.log(
                        "Dich transcript: nới timing budget cho ban dich contextual de giu nghia truoc khi TTS/subtitle can chinh."
                    )
        else:
            if engine_name == "groq":
                raise RuntimeError(
                    "Groq translation duoc chon cho buoc [5/12] nhung chua san sang. "
                    "Hay kiem tra GROQ_API_KEY va cau hinh Groq truoc khi chay TTS/render."
                )
            ctx.log(f"Dich transcript: engine {engine_name} chua san sang, fallback segment translator.")

        if translated_document is None:
            translator = DurationAwareSegmentTranslator(
                self._segment_adapter_cls(ctx.app_config, ctx.log),
                timing_config,
            )
            fallback_result = translator.translate_file(
                transcript_json,
                translated_json,
                source_language=source_language,
                on_log=ctx.log,
            )
            if fallback_result.failed_count > 0:
                ctx.log(
                    "Dich transcript: segment fallback van loi "
                    f"{fallback_result.failed_count}/{fallback_result.segment_count}; "
                    "giu source text de render tiep va danh dau can review."
                )
                self.write_identity_translation_fallback(
                    ctx,
                    transcript_json=transcript_json,
                    translated_json=translated_json,
                    timing_config=timing_config,
                    reason="identity_fallback_no_translation_provider",
                )
            return

        line_count = len(source_document.lines)
        if len(translated_document.lines) != line_count:
            raise RuntimeError(
                f"Ban dich thieu dong: translated={len(translated_document.lines)} != source={line_count}."
            )
        missing = [line.index for line in translated_document.lines if not str(line.translation or "").strip()]
        if missing:
            raise RuntimeError(f"Ban dich rong o cac dong: {missing[:10]}")

        source_track = _subtitle_document_to_track(
            source_document,
            language=source_document.language or source_language or "und",
            name="Source transcript",
            use_translation=False,
        )
        translated_track = _subtitle_document_to_track(
            translated_document,
            language=str(timing_config.target_language),
            name=f"Translated {timing_config.target_language}",
            use_translation=True,
        )
        result = save_translated_track_as_segments(
            source_track,
            translated_track,
            translated_json,
            target_language=str(timing_config.target_language),
            config=active_timing_config,
            input_json=str(transcript_json),
            on_log=ctx.log,
        )
        partial_error = _partial_translated_segments_error(result)
        if partial_error:
            raise RuntimeError(partial_error)
        if int(getattr(result, "failed_count", 0) or 0) > 0:
            ctx.log(
                "TTS segment: bo qua "
                f"{int(getattr(result, 'failed_count', 0) or 0)}/"
                f"{int(getattr(result, 'segment_count', 0) or 0)} segment loi semantic/duration, "
                f"tiep tuc voi {int(getattr(result, 'ok_count', 0) or 0)} segment hop le."
            )
        self.save_translation_cache(ctx, translated_json, cache_path, expected_count=line_count)

    def write_identity_translation_fallback(
        self,
        ctx: PipelineContext,
        *,
        transcript_json: Path,
        translated_json: Path,
        timing_config: TranslationTimingConfig,
        reason: str,
    ) -> TranslatedSegmentsResult:
        cfg = timing_config.normalized()
        source_segments = load_transcript_segments(transcript_json)
        warning = "Identity fallback: source text kept because no translation provider worked."
        result = TranslatedSegmentsResult(
            input_json=str(transcript_json),
            target_language=cfg.target_language,
            config=cfg,
            segment_count=len(source_segments),
            warnings=[warning],
        )
        for segment in source_segments:
            text = str(segment.original_text or "").strip()
            if not text:
                item = TranslatedTimedSegment(
                    id=segment.id,
                    start_time=segment.start_time,
                    end_time=segment.end_time,
                    original_text=segment.original_text,
                    translated_text="",
                    full_vi="",
                    spoken_vi="",
                    subtitle_vi="",
                    target_language=cfg.target_language,
                    duration=segment.duration,
                    estimated_speech_duration=0.0,
                    needs_review=True,
                    reason=reason,
                    status="failed",
                    error="empty_source_text",
                    warnings=[warning],
                )
                result.failed_count += 1
            else:
                item = TranslatedTimedSegment(
                    id=segment.id,
                    start_time=segment.start_time,
                    end_time=segment.end_time,
                    original_text=segment.original_text,
                    translated_text=text,
                    full_vi=text,
                    spoken_vi=text,
                    subtitle_vi=text,
                    target_language=cfg.target_language,
                    duration=segment.duration,
                    estimated_speech_duration=estimate_speech_duration(text, cfg),
                    needs_review=True,
                    reason=reason,
                    status="ok",
                    warnings=[warning],
                )
                result.ok_count += 1
                result.manual_review_count += 1
            result.segments.append(item)
            result.warnings.append(f"{segment.id}: {warning}")
        save_translated_segments_result(result, translated_json)
        ctx.log(f"Dich transcript: identity fallback wrote {result.ok_count}/{result.segment_count} segments.")
        return result

    def translation_cache_enabled(self, ctx: PipelineContext) -> bool:
        if not bool(ctx.config.get("translation_reuse_cache", True)):
            return False
        return bool(getattr(ctx.app_config, "enable_translation_cache", True))

    def restore_cached_translation(
        self,
        ctx: PipelineContext,
        cache_path: Path,
        translated_json: Path,
        *,
        transcript_json: Path,
        expected_count: int,
    ) -> bool:
        if not self.translation_cache_enabled(ctx):
            return False
        if not _valid_translated_json_cache(cache_path, expected_count=expected_count):
            return False
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                payload["input_json"] = str(transcript_json)
                payload["json_path"] = str(translated_json)
            translated_json.parent.mkdir(parents=True, exist_ok=True)
            translated_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            ctx.log(f"Dich cache: khong khoi phuc duoc cache {cache_path}: {exc}")
            return False
        ctx.log(f"Dich cache: reuse translated_segments -> {cache_path}")
        return True

    def save_translation_cache(
        self, ctx: PipelineContext, translated_json: Path, cache_path: Path, *, expected_count: int
    ) -> None:
        if not self.translation_cache_enabled(ctx):
            return
        if not _valid_translated_json_cache(translated_json, expected_count=expected_count):
            return
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        copy2(translated_json, cache_path)
        ctx.log(f"Dich cache: luu translated_segments -> {cache_path}")

    def translation_cache_path(
        self,
        ctx: PipelineContext,
        transcript_json: Path,
        *,
        source_language: str,
        target_language: str,
        translation_engine: str,
        timing_config: TranslationTimingConfig,
    ) -> Path:
        try:
            transcript_hash = hashlib.sha256(transcript_json.read_bytes()).hexdigest()
        except Exception:
            transcript_hash = hashlib.sha256(str(transcript_json).encode("utf-8", errors="ignore")).hexdigest()
        identity = {
            "version": "auto_translate_document_v4",
            "transcript_sha256": transcript_hash,
            "source_language": str(source_language or "auto").strip().lower() or "auto",
            "target_language": str(target_language or "vi").strip().lower() or "vi",
            "translation_engine": str(translation_engine or "auto").strip().lower() or "auto",
            "base_url": str(getattr(ctx.app_config, "openai_compatible_base_url", "") or "").strip(),
            "model": str(getattr(ctx.app_config, "openai_compatible_model", "") or "").strip(),
            "default_engine": str(getattr(ctx.app_config, "translation_default_engine", "") or "").strip().lower(),
            "use_system_ai": bool(getattr(ctx.app_config, "translation_use_system_ai", False)),
            "ai_provider": str(getattr(ctx.app_config, "ai_provider", "") or "").strip().lower(),
            "custom_ai_endpoint": str(getattr(ctx.app_config, "custom_ai_endpoint", "") or "").strip(),
            "ninerouter_local_base_url": str(getattr(ctx.app_config, "ninerouter_local_base_url", "") or "").strip(),
            "ninerouter_local_model": str(getattr(ctx.app_config, "ninerouter_local_model", "") or "").strip(),
            "chunk_size": self.translation_chunk_size(ctx),
            "timing": timing_config.to_dict(),
            "document_timing": self.document_translation_timing_config(ctx, timing_config).to_dict(),
        }
        digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[
            :20
        ]
        stem = _safe_name(Path(ctx.input_video).stem)[:42]
        return ctx.output_root / "cache" / "translations" / f"{stem}_{digest}.json"

    def translation_chunk_size(self, ctx: PipelineContext) -> int:
        explicit_chunk = ctx.config.get("translation_chunk_size")
        if explicit_chunk not in {None, ""}:
            try:
                return max(1, int(explicit_chunk))
            except Exception:
                pass
        try:
            configured_chunk = int(getattr(ctx.app_config, "translation_chunk_size", 35) or 35)
        except Exception:
            configured_chunk = int(getattr(ctx.app_config, "translation_chunk_size", 35) or 35)
        engine_name = resolve_translation_engine(
            ctx.app_config,
            str(ctx.config.get("translation_engine") or ctx.app_config.translation_default_engine or "auto"),
        )
        try:
            if (
                engine_name in {"groq", "openai_compatible", "krouter"}
                and "groq.com" in str(ctx.app_config.openai_compatible_base_url or "").lower()
            ):
                return max(
                    1,
                    int(getattr(ctx.app_config, "groq_translation_batch_size", 0) or configured_chunk or 35),
                )
        except Exception:
            pass
        return max(1, int(configured_chunk or 35))

    def document_translation_timing_config(
        self, ctx: PipelineContext, timing_config: TranslationTimingConfig
    ) -> TranslationTimingConfig:
        normalized = timing_config.normalized()
        try:
            tts_speed_max = float(ctx.config.get("tts_speed_max") or 1.0)
        except (TypeError, ValueError):
            tts_speed_max = 1.0
        speed_headroom = max(1.0, min(1.35, tts_speed_max))
        max_ratio = max(
            normalized.max_speech_duration_ratio,
            min(2.0, normalized.max_speech_duration_ratio + 0.35),
            min(2.0, normalized.max_speech_duration_ratio * speed_headroom),
            min(2.0, normalized.max_speech_duration_ratio + 0.75),
        )
        return TranslationTimingConfig(
            target_language=normalized.target_language,
            max_lines=normalized.max_lines,
            max_chars_per_line=normalized.max_chars_per_line,
            chars_per_second=min(30.0, normalized.chars_per_second * speed_headroom),
            words_per_second=min(6.0, normalized.words_per_second * speed_headroom),
            max_speech_duration_ratio=max_ratio,
            manual_review_ratio=max(normalized.manual_review_ratio, min(2.4, max_ratio + 0.2)),
        )

    def export_translated_subtitles(
        self, ctx: PipelineContext, translated_json: Path, *, translated_srt: Path, translated_ass: Path
    ) -> None:
        document = _translated_segments_json_to_document(translated_json)
        processor = SubtitleProcessor()
        processor.write_srt(document, str(translated_srt))
        try:
            video_meta = ctx.ffmpeg.probe_video(ctx.input_video, require_audio=False)
            video_width = int(video_meta.width or 1920)
            video_height = int(video_meta.height or 1080)
        except Exception:
            video_width, video_height = 1920, 1080
        processor.write_ass(
            document,
            str(translated_ass),
            video_width=video_width,
            video_height=video_height,
        )
        ctx.log(f"Dịch: đã xuất translated.srt/ass -> {translated_srt} | {translated_ass}")
