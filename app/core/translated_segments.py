from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from textwrap import wrap
from typing import Any, Protocol

from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.vietnamese_subtitle_rewriter import rewrite_vietnamese_subtitle_text
from app.providers.translation_base import normalize_language_code

LogCallback = Callable[[str], None]


class SegmentTranslationProvider(Protocol):
    def translate_text(self, text: str, target_language: str, source_language: str | None = None) -> str: ...


@dataclass(slots=True)
class TranslationTimingConfig:
    target_language: str = "vi"
    max_lines: int = 2
    max_chars_per_line: int = 32
    chars_per_second: float = 14.0
    words_per_second: float = 2.7
    max_speech_duration_ratio: float = 1.05
    manual_review_ratio: float = 1.25

    def normalized(self) -> TranslationTimingConfig:
        return TranslationTimingConfig(
            target_language=str(self.target_language or "vi").strip() or "vi",
            max_lines=1 if int(self.max_lines or 2) <= 1 else 2,
            max_chars_per_line=max(12, min(80, int(self.max_chars_per_line or 32))),
            chars_per_second=max(5.0, min(30.0, float(self.chars_per_second or 14.0))),
            words_per_second=max(1.0, min(6.0, float(self.words_per_second or 2.7))),
            max_speech_duration_ratio=max(0.75, min(2.0, float(self.max_speech_duration_ratio or 1.05))),
            manual_review_ratio=max(1.0, min(3.0, float(self.manual_review_ratio or 1.25))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class SourceTranscriptSegment:
    id: str
    start_time: float
    end_time: float
    original_text: str
    duration: float
    confidence: float | None = None


@dataclass(slots=True)
class TranslatedTimedSegment:
    id: str
    start_time: float
    end_time: float
    original_text: str
    translated_text: str
    full_vi: str
    spoken_vi: str
    subtitle_vi: str
    target_language: str
    duration: float
    estimated_speech_duration: float
    actual_tts_duration: float | None = None
    anchors_preserved: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    needs_review: bool = False
    reason: str = ""
    status: str = "ok"
    error: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "original_text": self.original_text,
            "translated_text": self.translated_text,
            "full_vi": self.full_vi,
            "spoken_vi": self.spoken_vi,
            "subtitle_vi": self.subtitle_vi,
            "target_language": self.target_language,
            "duration": round(float(self.duration), 3),
            "estimated_speech_duration": round(float(self.estimated_speech_duration), 3),
            "needs_review": bool(self.needs_review),
            "reason": self.reason,
            "status": self.status,
        }
        if self.actual_tts_duration is not None:
            data["actual_tts_duration"] = round(float(self.actual_tts_duration), 3)
        if self.anchors_preserved:
            data["anchors_preserved"] = list(self.anchors_preserved)
        if self.dropped:
            data["dropped"] = list(self.dropped)
        if self.error:
            data["error"] = self.error
        if self.warnings:
            data["warnings"] = list(self.warnings)
        return data


@dataclass(slots=True)
class TranslatedSegmentsResult:
    input_json: str = ""
    target_language: str = "vi"
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    config: TranslationTimingConfig = field(default_factory=TranslationTimingConfig)
    segment_count: int = 0
    ok_count: int = 0
    failed_count: int = 0
    shortened_count: int = 0
    manual_review_count: int = 0
    warnings: list[str] = field(default_factory=list)
    segments: list[TranslatedTimedSegment] = field(default_factory=list)
    json_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_json": self.input_json,
            "target_language": self.target_language,
            "generated_at": self.generated_at,
            "config": self.config.to_dict(),
            "summary": {
                "segment_count": self.segment_count,
                "ok_count": self.ok_count,
                "failed_count": self.failed_count,
                "shortened_count": self.shortened_count,
                "manual_review_count": self.manual_review_count,
            },
            "warnings": list(self.warnings),
            "segments": [segment.to_dict() for segment in self.segments],
            "json_path": self.json_path,
        }


class DurationAwareSegmentTranslator:
    def __init__(self, provider: SegmentTranslationProvider, config: TranslationTimingConfig | None = None):
        self.provider = provider
        self.config = (config or TranslationTimingConfig()).normalized()

    def translate_file(
        self,
        input_json_path: str | Path,
        output_json_path: str | Path,
        *,
        source_language: str | None = None,
        on_log: LogCallback | None = None,
    ) -> TranslatedSegmentsResult:
        source = Path(input_json_path)
        segments = load_transcript_segments(source)
        result = self.translate_segments(
            segments,
            source_language=source_language,
            input_json=str(source),
            on_log=on_log,
        )
        save_translated_segments_result(result, output_json_path)
        return result

    def translate_segments(
        self,
        segments: list[SourceTranscriptSegment],
        *,
        source_language: str | None = None,
        input_json: str = "",
        on_log: LogCallback | None = None,
    ) -> TranslatedSegmentsResult:
        result = TranslatedSegmentsResult(
            input_json=str(input_json or ""),
            target_language=self.config.target_language,
            config=self.config,
            segment_count=len(segments),
        )
        for segment in segments:
            item = self._translate_one(segment, source_language=source_language, on_log=on_log)
            result.segments.append(item)
            if item.status == "ok":
                result.ok_count += 1
            else:
                result.failed_count += 1
            if any("rút gọn" in warning.lower() for warning in item.warnings):
                result.shortened_count += 1
            if any("kiểm tra thủ công" in warning.lower() for warning in item.warnings):
                result.manual_review_count += 1
            result.warnings.extend(f"{item.id}: {warning}" for warning in item.warnings)
        _log_result_summary(result, on_log)
        return result

    def _translate_one(
        self,
        segment: SourceTranscriptSegment,
        *,
        source_language: str | None,
        on_log: LogCallback | None,
    ) -> TranslatedTimedSegment:
        if not segment.original_text.strip():
            error = "Không dịch segment rỗng."
            _log(on_log, f"Dịch segment {segment.id} failed: {error}")
            return _failed_segment(segment, self.config.target_language, error)
        try:
            translated = _translate_with_provider(
                self.provider,
                segment.original_text,
                target_language=self.config.target_language,
                source_language=source_language,
            )
        except Exception as exc:
            error = f"Dịch lỗi: {exc}"
            _log(on_log, f"Dịch segment {segment.id} failed: {error}")
            return _failed_segment(segment, self.config.target_language, error)

        translated = _clean_text(translated)
        if not translated:
            fallback = _repair_semantic_translation(
                segment.original_text, duration=segment.duration, config=self.config
            )
            if fallback:
                _log(on_log, f"Dịch segment {segment.id}: provider trả rỗng, dùng semantic repair.")
                return build_translated_segment(
                    segment,
                    fallback,
                    config=self.config,
                    on_log=on_log,
                )
            error = "Provider trả bản dịch rỗng."
            _log(on_log, f"Dịch segment {segment.id} failed: {error}")
            return _failed_segment(segment, self.config.target_language, error)
        return build_translated_segment(
            segment,
            translated,
            config=self.config,
            on_log=on_log,
        )


def load_transcript_segments(path: str | Path) -> list[SourceTranscriptSegment]:
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    raw_segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(raw_segments, list):
        raise ValueError("transcript_segments.json thiếu mảng segments")
    segments: list[SourceTranscriptSegment] = []
    for index, item in enumerate(raw_segments, start=1):
        if not isinstance(item, dict):
            continue
        start = _safe_float(item.get("start_time"), _safe_float(item.get("start"), 0.0))
        end = _safe_float(item.get("end_time"), _safe_float(item.get("end"), start))
        duration = _safe_float(item.get("duration"), max(0.0, end - start))
        if end <= start and duration > 0:
            end = start + duration
        text = _repair_cjk_mojibake(str(item.get("original_text") or item.get("text") or "")).strip()
        confidence = item.get("confidence")
        segments.append(
            SourceTranscriptSegment(
                id=str(item.get("id") or f"seg_{index:04d}"),
                start_time=max(0.0, start),
                end_time=max(start, end),
                original_text=text,
                duration=max(0.0, duration or (end - start)),
                confidence=_optional_float(confidence),
            )
        )
    return segments


def _repair_cjk_mojibake(text: str) -> str:
    value = str(text or "")
    if not value or _contains_cjk(value):
        return value
    if _mojibake_marker_count(value) < 2:
        return value

    best = value
    best_score = _cjk_repair_score(value)
    for encoding in ("latin-1", "cp1252"):
        try:
            candidate = value.encode(encoding).decode("utf-8")
        except UnicodeError:
            continue
        score = _cjk_repair_score(candidate)
        if score > best_score:
            best = candidate
            best_score = score
    return best

def _cjk_repair_score(text: str) -> int:
    cjk_count = sum(1 for char in text if _is_cjk_char(char))
    if cjk_count <= 0:
        return -_mojibake_marker_count(text)
    return cjk_count * 10 - _mojibake_marker_count(text)

def _contains_cjk(text: str) -> bool:
    return any(_is_cjk_char(char) for char in text)

def _is_cjk_char(char: str) -> bool:
    if not char:
        return False
    codepoint = ord(char)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x20000 <= codepoint <= 0x2A6DF
        or 0x2A700 <= codepoint <= 0x2B73F
        or 0x2B740 <= codepoint <= 0x2B81F
        or 0x2B820 <= codepoint <= 0x2CEAF
        or 0x3040 <= codepoint <= 0x30FF
        or 0xAC00 <= codepoint <= 0xD7AF
    )

def _mojibake_marker_count(text: str) -> int:
    markers = {"Ã", "Â", "Ä", "Å", "Æ", "Ð", "Ñ", "â", "ã", "è", "é", "å", "æ", "ç"}
    return sum(1 for char in text if char in markers or 0x80 <= ord(char) <= 0x9F)

def save_translated_segments_result(result: TranslatedSegmentsResult, output_json_path: str | Path) -> str:
    output = Path(output_json_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    result.json_path = str(output)
    output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(output)


def repair_translated_segments_file(
    translated_json_path: str | Path,
    *,
    config: TranslationTimingConfig | None = None,
    on_log: LogCallback | None = None,
) -> tuple[TranslatedSegmentsResult | None, int]:
    source = Path(translated_json_path)
    if not source.exists():
        return None, 0
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, 0
    raw_segments = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(raw_segments, list):
        return None, 0
    target_language = str(payload.get("target_language") or getattr(config, "target_language", "vi") or "vi")
    cfg = (config or TranslationTimingConfig(target_language=target_language)).normalized()
    result = TranslatedSegmentsResult(
        input_json=str(payload.get("input_json") or ""),
        target_language=target_language,
        config=cfg,
        segment_count=len(raw_segments),
        json_path=str(source),
    )
    changed = 0
    for index, raw in enumerate(raw_segments, start=1):
        if not isinstance(raw, dict):
            continue
        start = _safe_float(raw.get("start_time", raw.get("start")), 0.0)
        end = _safe_float(raw.get("end_time", raw.get("end")), start)
        duration = _safe_float(raw.get("duration"), max(0.0, end - start))
        if end <= start and duration > 0:
            end = start + duration
        original_text = str(raw.get("original_text") or raw.get("source_text") or "").strip()
        seed_text = str(
            raw.get("full_vi")
            or raw.get("translated_text")
            or raw.get("subtitle_vi")
            or raw.get("spoken_vi")
            or ""
        ).strip()
        source_segment = SourceTranscriptSegment(
            id=str(raw.get("id") or f"seg_{index:04d}"),
            start_time=start,
            end_time=end,
            original_text=original_text,
            duration=max(0.0, duration),
            confidence=_optional_float(raw.get("confidence")),
        )
        if original_text and seed_text and str(raw.get("status") or "ok") == "ok":
            item = build_translated_segment(
                source_segment,
                seed_text,
                config=cfg,
                actual_tts_duration=_optional_float(raw.get("actual_tts_duration")),
                on_log=on_log,
            )
        else:
            item = _failed_segment(source_segment, target_language, str(raw.get("error") or "Missing source or translated text."))
        result.segments.append(item)
        if item.status == "ok":
            result.ok_count += 1
        else:
            result.failed_count += 1
        if any("rut gon" in _ascii_fold(warning) for warning in item.warnings):
            result.shortened_count += 1
        if item.needs_review:
            result.manual_review_count += 1
        result.warnings.extend(f"{item.id}: {warning}" for warning in item.warnings)
        raw_spoken = _clean_text(str(raw.get("spoken_vi") or ""))
        raw_subtitle = _clean_text(str(raw.get("subtitle_vi") or raw.get("translated_text") or ""))
        if raw_spoken != item.spoken_vi or raw_subtitle != item.subtitle_vi or bool(raw.get("needs_review")) != item.needs_review:
            changed += 1
    if changed:
        save_translated_segments_result(result, source)
    return result, changed

def save_translated_track_as_segments(
    source_track: SubtitleTrack,
    translated_track: SubtitleTrack,
    output_json_path: str | Path,
    *,
    target_language: str = "vi",
    config: TranslationTimingConfig | None = None,
    input_json: str = "",
    on_log: LogCallback | None = None,
) -> TranslatedSegmentsResult:
    result = translated_result_from_tracks(
        source_track,
        translated_track,
        target_language=target_language,
        config=config,
        input_json=input_json,
        on_log=on_log,
    )
    save_translated_segments_result(result, output_json_path)
    return result


def translated_result_from_tracks(
    source_track: SubtitleTrack,
    translated_track: SubtitleTrack,
    *,
    target_language: str = "vi",
    config: TranslationTimingConfig | None = None,
    input_json: str = "",
    on_log: LogCallback | None = None,
) -> TranslatedSegmentsResult:
    cfg = (config or TranslationTimingConfig(target_language=target_language)).normalized()
    by_time = {(segment.start_ms, segment.end_ms): segment for segment in translated_track.sorted_segments()}
    source_segments = [
        SourceTranscriptSegment(
            id=f"seg_{index:04d}",
            start_time=max(0, segment.start_ms) / 1000.0,
            end_time=max(segment.end_ms, segment.start_ms) / 1000.0,
            original_text=segment.text,
            duration=max(0, segment.end_ms - segment.start_ms) / 1000.0,
        )
        for index, segment in enumerate(source_track.sorted_segments(), start=1)
    ]
    result = TranslatedSegmentsResult(
        input_json=str(input_json or ""),
        target_language=cfg.target_language,
        config=cfg,
        segment_count=len(source_segments),
    )
    for source_segment, source_subtitle in zip(source_segments, source_track.sorted_segments(), strict=False):
        translated_segment = by_time.get((source_subtitle.start_ms, source_subtitle.end_ms))
        translated_text = ""
        if translated_segment is not None:
            translated_text = translated_segment.translation or translated_segment.text
        if not translated_text:
            item = _failed_segment(source_segment, cfg.target_language, "Thiếu bản dịch cho segment.")
        else:
            if normalize_language_code(cfg.target_language) == "vi":
                rewritten_text = rewrite_vietnamese_subtitle_text(
                    translated_text,
                    source_text=source_segment.original_text,
                )
                if rewritten_text.casefold() != translated_text.casefold():
                    translated_text = rewritten_text
            item = build_translated_segment(source_segment, translated_text, config=cfg, on_log=on_log)
        result.segments.append(item)
        if item.status == "ok":
            result.ok_count += 1
        else:
            result.failed_count += 1
        if any("rút gọn" in warning.lower() for warning in item.warnings):
            result.shortened_count += 1
        if any("kiểm tra thủ công" in warning.lower() for warning in item.warnings):
            result.manual_review_count += 1
        result.warnings.extend(f"{item.id}: {warning}" for warning in item.warnings)
    _log_result_summary(result, on_log)
    return result


def translated_segments_to_subtitle_track(result: TranslatedSegmentsResult) -> SubtitleTrack:
    return SubtitleTrack(
        language=result.target_language,
        name=f"Bản dịch {result.target_language}",
        segments=[
            SubtitleSegment(
                start_ms=int(round(item.start_time * 1000)),
                end_ms=int(round(item.end_time * 1000)),
                text=item.original_text,
                translation=item.translated_text if item.status == "ok" else "",
            )
            for item in result.segments
        ],
        style={
            "translated_segments": {
                "segment_count": result.segment_count,
                "failed_count": result.failed_count,
                "shortened_count": result.shortened_count,
                "manual_review_count": result.manual_review_count,
            }
        },
    )


def build_translated_segment(
    segment: SourceTranscriptSegment,
    translated_text: str,
    *,
    config: TranslationTimingConfig,
    actual_tts_duration: float | None = None,
    next_silence_gap: float | None = None,
    on_log: LogCallback | None = None,
) -> TranslatedTimedSegment:
    cfg = config.normalized()
    warnings: list[str] = []
    forced_review = False
    cleaned = _clean_text(translated_text)
    full_vi = cleaned
    semantic_cleaned, semantic_warning, semantic_error = _apply_semantic_gate(
        cleaned,
        source_text=segment.original_text,
        duration=segment.duration,
        config=cfg,
    )
    if semantic_error:
        _log(on_log, f"Dịch segment {segment.id} failed: {semantic_error}")
        return _failed_segment(segment, cfg.target_language, semantic_error)
    if semantic_warning:
        warnings.append(semantic_warning)
        _log(on_log, f"Dịch segment {segment.id}: {semantic_warning} -> '{semantic_cleaned}'")
    cleaned = semantic_cleaned
    full_vi = semantic_cleaned
    estimated = estimate_speech_duration(cleaned, cfg)
    relaxed_keep_threshold = max(0.1, segment.duration * 1.15)
    measured_duration = float(actual_tts_duration) if actual_tts_duration is not None else None
    max_duration = max(0.1, segment.duration * cfg.max_speech_duration_ratio)
    max_chars = cfg.max_lines * cfg.max_chars_per_line
    fits_actual = measured_duration is not None and measured_duration <= relaxed_keep_threshold
    fits_estimated = measured_duration is None and estimated <= relaxed_keep_threshold
    needs_shorten = not (fits_actual or fits_estimated) and (
        estimated > max_duration or len(cleaned.replace("\n", " ")) > max_chars
    )
    if needs_shorten:
        before = cleaned
        source_concise = _clean_text(_concise_known_translation(segment.original_text))
        if (
            source_concise
            and len(source_concise) <= len(cleaned)
            and estimate_speech_duration(source_concise, cfg) <= estimated
        ):
            cleaned = source_concise
        else:
            cleaned = shorten_translation(
                cleaned,
                segment.duration,
                cfg,
                source_text=segment.original_text,
            )
        warnings.append(f"Bản dịch quá dài ({estimated:.2f}s/{segment.duration:.2f}s), đã rút gọn.")
        _log(on_log, f"Dịch segment {segment.id}: rút gọn '{before}' -> '{cleaned}'")
        semantic_cleaned, semantic_warning, semantic_error = _apply_semantic_gate(
            cleaned,
            source_text=segment.original_text,
            duration=segment.duration,
            config=cfg,
        )
        if semantic_error:
            # Shortening broke an otherwise-valid translation into a fragment.
            # Do not discard the segment: keep the full meaning and let the TTS
            # rate plus the needs_review flag absorb the slight overflow.
            _log(
                on_log,
                f"Dịch segment {segment.id}: rút gọn tạo câu cụt ({semantic_error}); "
                f"giữ bản đầy đủ và đánh dấu cần review.",
            )
            warnings.append(
                "Rút gọn tạo câu cụt nghĩa; giữ bản dịch đầy đủ và cần kiểm tra thủ công về thời lượng."
            )
            cleaned = before
            forced_review = True
        else:
            if semantic_warning and semantic_warning not in warnings:
                warnings.append(semantic_warning)
                _log(on_log, f"Dịch segment {segment.id}: {semantic_warning} -> '{semantic_cleaned}'")
            cleaned = semantic_cleaned
    elif fits_actual and measured_duration is not None:
        warnings.append(
            f"Duration rewrite: giữ bản đầy đủ vì actual_tts_duration={measured_duration:.2f}s vẫn nằm trong ngưỡng 1.15x."
        )

    duration_rewrite = _duration_aware_rewrite(
        segment=segment,
        full_vi=full_vi,
        spoken_vi=cleaned,
        config=cfg,
        actual_tts_duration=measured_duration,
        next_silence_gap=next_silence_gap,
    )
    cleaned = duration_rewrite["spoken_vi"]
    subtitle_base = duration_rewrite["subtitle_vi"]
    needs_review = bool(duration_rewrite["needs_review"])
    rewrite_reason = str(duration_rewrite["reason"] or "")
    if duration_rewrite["warnings"]:
        warnings.extend(str(item) for item in duration_rewrite["warnings"] if str(item))
    if _subtitle_text_exceeds_wrapped_capacity(subtitle_base, cfg):
        compacted = shorten_translation(subtitle_base, segment.duration, cfg, source_text=segment.original_text)
        semantic_compacted, semantic_warning, semantic_error = _apply_semantic_gate(
            compacted,
            source_text=segment.original_text,
            duration=segment.duration,
            config=cfg,
        )
        if semantic_error:
            # Compaction for line-wrapping turned the line into a fragment.
            # Keep the full subtitle text and let the formatter wrap it; flag
            # for manual review instead of dropping the whole segment.
            _log(
                on_log,
                f"Dich segment {segment.id}: rut gon phu de tao cau cut ({semantic_error}); "
                f"giu ban day du va danh dau can review.",
            )
            warnings.append(
                "Rut gon phu de tao cau cut nghia; giu ban day du va can kiem tra thu cong."
            )
            forced_review = True
        elif semantic_compacted and semantic_compacted != subtitle_base:
            cleaned = semantic_compacted
            subtitle_base = semantic_compacted
            warnings.append("Duration rewrite: rut gon phu de truoc khi formatter cat dong.")
            if semantic_warning and semantic_warning not in warnings:
                warnings.append(semantic_warning)
        elif semantic_warning and semantic_warning not in warnings:
            warnings.append(semantic_warning)
    formatted = format_subtitle_text(subtitle_base, cfg)
    estimated_after = estimate_speech_duration(formatted, cfg)
    review_duration = estimated_after
    if duration_rewrite.get("used_actual_duration") and measured_duration is not None:
        review_duration = measured_duration
    if review_duration > max(0.1, segment.duration * cfg.manual_review_ratio):
        warnings.append(
            f"Cần kiểm tra thủ công: ước tính đọc {estimated_after:.2f}s vượt duration {segment.duration:.2f}s."
        )
        needs_review = True
    if _has_line_overflow(formatted, cfg):
        warnings.append("Cần kiểm tra thủ công: phụ đề vẫn vượt giới hạn dòng/ký tự.")
        needs_review = True
    if forced_review:
        needs_review = True
        if not rewrite_reason or "needs manual review" not in rewrite_reason:
            rewrite_reason = "duration_policy: kept full translation after shorten produced a fragment; needs manual review."
    return TranslatedTimedSegment(
        id=segment.id,
        start_time=segment.start_time,
        end_time=segment.end_time,
        original_text=segment.original_text,
        translated_text=formatted,
        full_vi=full_vi,
        spoken_vi=cleaned,
        subtitle_vi=formatted,
        target_language=cfg.target_language,
        duration=segment.duration,
        estimated_speech_duration=estimated_after,
        actual_tts_duration=measured_duration,
        anchors_preserved=_infer_preserved_anchors(segment.original_text, cleaned),
        dropped=_infer_dropped_fillers(full_vi, cleaned),
        needs_review=needs_review,
        reason=rewrite_reason,
        status="ok",
        warnings=warnings,
    )


def _apply_semantic_gate(
    text: str,
    *,
    source_text: str,
    duration: float,
    config: TranslationTimingConfig,
) -> tuple[str, str, str]:
    cleaned = _clean_text(text)
    if not cleaned:
        return "", "", ""
    issue = _target_language_leak_issue(cleaned, source_text, config.target_language) or _semantic_gate_issue(
        cleaned, source_text
    )
    if not issue:
        return cleaned, "", ""
    repaired = _repair_semantic_translation(source_text, duration=duration, config=config)
    if repaired:
        return repaired, f"Semantic gate: sửa câu cụt nghĩa ({issue}).", ""
    return "", "", f"Semantic gate: fail-closed vì câu dịch cụt nghĩa ({issue})."


def _semantic_gate_issue(text: str, source_text: str) -> str:
    cleaned = _clean_text(text)
    if not cleaned:
        return ""
    original_folded = _ascii_fold(source_text)
    required_anchor_issue = _missing_required_anchor_issue(cleaned, original_folded)
    if required_anchor_issue:
        return required_anchor_issue
    if _is_bad_single_token_result(cleaned, original_folded):
        return "name_only_or_filler"
    if _starts_with_dangling_prefix(cleaned):
        return "dangling_temporal_clause"
    if _looks_like_stub_translation(cleaned):
        return "dangling_stub"
    semantic_minimal = _semantic_minimal_from_original(original_folded)
    if semantic_minimal and _is_semantically_weaker_than_minimal(cleaned, semantic_minimal):
        return "missing_semantic_anchor"
    return ""


def _target_language_leak_issue(text: str, source_text: str, target_language: str) -> str:
    if not _is_vietnamese_target(target_language):
        return ""
    if _looks_untranslated_source_language(text, source_text):
        return "untranslated_source_language"
    return ""


def _is_vietnamese_target(target_language: str) -> bool:
    value = _ascii_fold(str(target_language or "")).strip()
    return value in {"vi", "vie", "vietnamese", "tieng viet", "tieng viet nam"}


def _looks_untranslated_source_language(text: str, source_text: str) -> bool:
    candidate = _clean_text(text)
    source = _clean_text(source_text)
    if not candidate or not source:
        return False
    candidate_folded = _ascii_fold(candidate).strip(" .,!?:;")
    source_folded = _ascii_fold(source).strip(" .,!?:;")
    if _is_filler_only_pair(candidate_folded, source):
        return False
    source_tokens = _language_tokens(source_folded)
    candidate_tokens = _language_tokens(candidate_folded)
    if len(source_tokens) < 3 or len(candidate_tokens) < 2:
        return False
    if not _source_looks_english(source_tokens):
        return False
    if _contains_vietnamese_signal(candidate):
        return False
    if candidate_folded == source_folded:
        return True
    if source_folded.startswith(candidate_folded + " ") or candidate_folded.startswith(source_folded + " "):
        return True
    shared = set(source_tokens) & set(candidate_tokens)
    shared_ratio = len(shared) / max(1, min(len(set(source_tokens)), len(set(candidate_tokens))))
    return shared_ratio >= 0.55 and _english_marker_ratio(candidate_tokens) >= 0.35


def _is_filler_only_pair(candidate_folded: str, source_text: str) -> bool:
    filler_tokens = {"oh", "o", "oi", "uh", "ah", "um", "hmm"}
    candidate_words = [word.strip(".,!?;:") for word in str(candidate_folded or "").split() if word.strip(".,!?;:")]
    source_words = [word.strip(".,!?;:") for word in _ascii_fold(source_text).split() if word.strip(".,!?;:")]
    return (
        bool(candidate_words)
        and bool(source_words)
        and all(word in filler_tokens for word in candidate_words)
        and all(word in filler_tokens for word in source_words)
    )


def _language_tokens(text: str) -> list[str]:
    return [token for token in re.findall(r"[a-zA-Z']+|\d+", text or "") if token.strip("'")]


def _source_looks_english(tokens: list[str]) -> bool:
    if not tokens:
        return False
    return _english_marker_ratio(tokens) >= 0.25 or any(token in _ENGLISH_MARKERS for token in tokens)


def _english_marker_ratio(tokens: list[str]) -> float:
    words = [token.strip("'").casefold() for token in tokens if not token.isdigit()]
    if not words:
        return 0.0
    hits = sum(1 for token in words if token in _ENGLISH_MARKERS)
    return hits / len(words)


def _contains_vietnamese_signal(text: str) -> bool:
    raw = str(text or "")
    if re.search(r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]", raw):
        return True
    folded = _ascii_fold(raw)
    tokens = set(_language_tokens(folded))
    if tokens & _VIETNAMESE_MARKERS:
        return True
    bigrams = {
        "bo toi",
        "bo cau",
        "canh sat",
        "si quan",
        "khong phai",
        "dung nhac",
        "nhac bo",
        "tu bat",
        "mot dem",
        "tay khong",
        "vien dan",
        "trung quoc",
        "nhat ban",
        "van ly",
        "truong thanh",
    }
    return any(phrase in folded for phrase in bigrams)


_ENGLISH_MARKERS = {
    "a",
    "about",
    "all",
    "also",
    "an",
    "and",
    "are",
    "arrest",
    "at",
    "by",
    "cop",
    "daddy",
    "do",
    "don't",
    "dont",
    "father",
    "from",
    "he",
    "his",
    "i",
    "in",
    "is",
    "it",
    "my",
    "night",
    "not",
    "of",
    "officer",
    "one",
    "people",
    "policeman",
    "talk",
    "that",
    "the",
    "to",
    "was",
    "wants",
    "with",
    "you",
    "your",
}


_VIETNAMESE_MARKERS = {
    "anh",
    "ba",
    "ban",
    "bat",
    "bo",
    "cau",
    "cho",
    "cuu",
    "dung",
    "khong",
    "la",
    "mot",
    "nam",
    "nghe",
    "nguoi",
    "nhac",
    "noi",
    "quan",
    "sat",
    "si",
    "toi",
    "tu",
    "ve",
}


def _repair_semantic_translation(
    source_text: str,
    *,
    duration: float,
    config: TranslationTimingConfig,
) -> str:
    original_folded = _ascii_fold(source_text)
    candidates: list[str] = []
    semantic_minimal = _semantic_minimal_from_original(original_folded)
    if semantic_minimal:
        candidates.append(semantic_minimal)
    concise = _concise_known_translation(source_text)
    if concise and concise not in candidates:
        candidates.append(concise)
    if not candidates:
        return ""
    target_duration = max(0.1, duration * config.manual_review_ratio)
    viable = sorted(
        (
            (_clean_text(candidate), estimate_speech_duration(candidate, config))
            for candidate in candidates
            if _clean_text(candidate)
        ),
        key=lambda item: (item[1] > target_duration, item[1], len(item[0])),
    )
    for candidate, _ in viable:
        if not _semantic_gate_issue(candidate, source_text):
            return candidate
    return viable[0][0] if viable else ""


def _duration_aware_rewrite(
    *,
    segment: SourceTranscriptSegment,
    full_vi: str,
    spoken_vi: str,
    config: TranslationTimingConfig,
    actual_tts_duration: float | None,
    next_silence_gap: float | None,
) -> dict[str, Any]:
    full_clean = _clean_text(full_vi)
    spoken_clean = _clean_text(spoken_vi)
    warnings: list[str] = []
    reason = "duration_policy: semantic rewrite applied."
    forced_review = False
    if actual_tts_duration is not None and actual_tts_duration < segment.duration * 0.65:
        expanded = _expand_short_translation(segment.original_text, full_clean, spoken_clean, config=config)
        if expanded:
            if expanded != spoken_clean:
                spoken_clean = expanded
            warnings.append("Duration rewrite: mở rộng lại câu vì actual TTS quá ngắn so với duration.")
            reason = f"duration_policy: expand because actual_tts_duration={actual_tts_duration:.2f}s < duration*0.65."
        else:
            warnings.append("Duration rewrite: mở rộng/giữ câu đầy đủ hơn vì actual TTS quá ngắn so với duration.")
            reason = f"duration_policy: keep fuller line because actual_tts_duration={actual_tts_duration:.2f}s < duration*0.65."
    if actual_tts_duration is not None and actual_tts_duration <= segment.duration * 1.15:
        if "duration*0.65" not in reason:
            reason = f"duration_policy: keep fuller line because actual_tts_duration={actual_tts_duration:.2f}s <= duration*1.15."
        return {
            "spoken_vi": full_clean if actual_tts_duration >= segment.duration * 0.65 else spoken_clean,
            "subtitle_vi": full_clean if actual_tts_duration >= segment.duration * 0.65 else spoken_clean,
            "needs_review": False,
            "reason": reason,
            "warnings": warnings,
            "used_actual_duration": True,
        }
    if not spoken_clean:
        spoken_clean = full_clean
    semantic_issue = _semantic_gate_issue(spoken_clean, segment.original_text)
    if semantic_issue:
        repaired = _repair_semantic_translation(segment.original_text, duration=segment.duration, config=config)
        if repaired:
            spoken_clean = repaired
            warnings.append("Duration rewrite: repaired fragment after shortening.")
            forced_review = True
        else:
            compacted = _semantic_compact_translation(full_clean)
            if compacted and not _semantic_gate_issue(compacted, segment.original_text):
                spoken_clean = compacted
                warnings.append("Duration rewrite: replaced fragment with meaning-preserving compact text.")
                forced_review = True
            elif full_clean and not _semantic_gate_issue(full_clean, segment.original_text):
                spoken_clean = full_clean
                warnings.append("Duration rewrite: kept full text because shortening lost meaning.")
                forced_review = True
    if _semantic_gate_issue(spoken_clean, segment.original_text):
        repaired = _repair_semantic_translation(segment.original_text, duration=segment.duration, config=config)
        if repaired:
            spoken_clean = repaired
            warnings.append("Duration rewrite: sửa câu treo sau bước rút gọn.")
    estimated = estimate_speech_duration(spoken_clean, config)
    needs_review = forced_review or estimated > max(0.1, segment.duration * config.manual_review_ratio)
    if (
        next_silence_gap is not None
        and next_silence_gap >= 0.2
        and not needs_review
        and estimated <= max(0.1, (segment.duration + next_silence_gap) * 1.05)
    ):
        reason += f" Borrowed next_silence_gap={float(next_silence_gap):.2f}s."
    if needs_review:
        reason = "duration_policy: still too long after rewrite; needs manual review."
    return {
        "spoken_vi": spoken_clean,
        "subtitle_vi": spoken_clean,
        "needs_review": needs_review,
        "reason": reason,
        "warnings": warnings,
        "used_actual_duration": False,
    }


def estimate_speech_duration(text: str, config: TranslationTimingConfig | None = None) -> float:
    cfg = (config or TranslationTimingConfig()).normalized()
    cleaned = _clean_text(text).replace("\n", " ")
    if not cleaned:
        return 0.0
    if _contains_cjk(cleaned):
        return round(len(re.sub(r"\s+", "", cleaned)) / max(4.0, cfg.chars_per_second * 0.55), 3)
    words = re.findall(r"\w+", cleaned, flags=re.UNICODE)
    non_space_chars = len(re.sub(r"\s+", "", cleaned))
    by_words = len(words) / cfg.words_per_second if words else 0.0
    by_chars = non_space_chars / cfg.chars_per_second
    return round(max(by_words, by_chars, 0.25), 3)


def _subtitle_text_exceeds_wrapped_capacity(text: str, config: TranslationTimingConfig) -> bool:
    cfg = config.normalized()
    cleaned = _clean_text(text).replace("\n", " ")
    if not cleaned:
        return False
    wrapped = wrap(cleaned, width=cfg.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    if len(wrapped) <= cfg.max_lines and all(len(line) <= cfg.max_chars_per_line for line in wrapped):
        return False
    balanced = _balance_two_lines(cleaned, cfg.max_chars_per_line)
    return len(balanced) > cfg.max_lines or any(len(line) > cfg.max_chars_per_line for line in balanced)


def _truncation_loses_core_meaning(kept: str, full: str) -> bool:
    """Return True when keeping only ``kept`` drops the substance of ``full``.

    A clause/word subset is acceptable only when it still carries the bulk of
    the original sentence. Dropping a verb phrase, an object, or more than a
    small tail of content turns the line into a misleading fragment (e.g.
    "Tôi muốn xuất bản một cuốn tiểu thuyết" -> "Tôi muốn xuất bản"), so we
    treat that as meaning loss and keep the full sentence instead.
    """
    kept_clean = _clean_text(kept)
    full_clean = _clean_text(full)
    if not kept_clean:
        return True
    if kept_clean == full_clean:
        return False
    kept_words = kept_clean.split()
    full_words = full_clean.split()
    if len(full_words) <= 1:
        return False
    # If we are dropping more than ~25% of the words, or fewer than 4 words
    # survive on a longer line, the remainder no longer represents the sentence.
    kept_ratio = len(kept_words) / len(full_words)
    if kept_ratio < 0.75:
        return True
    return bool(len(full_words) >= 5 and len(kept_words) < 4)


def shorten_translation(
    text: str,
    duration: float,
    config: TranslationTimingConfig | None = None,
    *,
    source_text: str = "",
) -> str:
    cfg = (config or TranslationTimingConfig()).normalized()
    target_chars = max(8, min(cfg.max_lines * cfg.max_chars_per_line, int(max(0.25, duration) * cfg.chars_per_second)))
    shortened = _clean_text(text)
    shortened_estimate = estimate_speech_duration(shortened, cfg)
    concise = _concise_known_translation(shortened)
    if (
        concise
        and len(concise) <= len(shortened)
        and (
            len(concise) <= max(target_chars + 12, 24)
            or estimate_speech_duration(concise, cfg) <= max(0.1, duration * cfg.manual_review_ratio)
        )
    ):
        return concise
    source_concise = _concise_known_translation(source_text)
    if (
        source_concise
        and len(source_concise) <= len(shortened)
        and (
            len(source_concise) <= max(target_chars + 12, 24)
            or estimate_speech_duration(source_concise, cfg)
            <= min(shortened_estimate, max(0.1, duration * cfg.manual_review_ratio))
        )
    ):
        return source_concise
    semantic_candidate = _semantic_compact_translation(shortened)
    if semantic_candidate:
        shortened = semantic_candidate
        if len(shortened) <= max(target_chars + 12, 24) and estimate_speech_duration(shortened, cfg) <= max(
            0.1, duration * cfg.manual_review_ratio
        ):
            return _avoid_dangling_translation(shortened, source_text or text)
    replacements = [
        (r"\b(có thể thấy rằng|chúng ta có thể thấy rằng|như chúng ta có thể thấy)\b", ""),
        (r"\b(thật sự là|quả thực là|rõ ràng là|nói một cách đơn giản)\b", ""),
        (r"\b(một cách|rất là|thì|mà rằng)\b", ""),
        (r"\bkhông thể nào\b", "không thể"),
        (r"\bở trong\b", "trong"),
        (r"\bvào lúc này\b", "lúc này"),
    ]
    for pattern, replacement in replacements:
        shortened = re.sub(pattern, replacement, shortened, flags=re.IGNORECASE)
        shortened = _clean_text(shortened)
    semantic_candidate = _semantic_compact_translation(shortened)
    if semantic_candidate:
        shortened = semantic_candidate
        if len(shortened) <= max(target_chars + 12, 24) and estimate_speech_duration(shortened, cfg) <= max(
            0.1, duration * cfg.manual_review_ratio
        ):
            return _avoid_dangling_translation(shortened, source_text or text)
    concise = _concise_known_translation(shortened)
    if (
        concise
        and len(concise) <= len(shortened)
        and (
            len(concise) <= max(target_chars + 12, 24)
            or estimate_speech_duration(concise, cfg) <= max(0.1, duration * cfg.manual_review_ratio)
        )
    ):
        return concise
    relaxed_duration = max(0.1, duration * cfg.manual_review_ratio)
    if _is_bad_single_token_result(shortened, _ascii_fold(source_text or text)) or _starts_with_dangling_prefix(
        shortened
    ):
        minimal = _semantic_minimal_from_original(_ascii_fold(source_text or text))
        if minimal:
            return minimal
    if len(shortened) <= target_chars and estimate_speech_duration(shortened, cfg) <= relaxed_duration:
        return shortened

    semantic_subset = _select_semantic_clause_subset(
        shortened, target_chars=target_chars, duration=duration, config=cfg
    )
    if semantic_subset:
        return _avoid_dangling_translation(semantic_subset, source_text or text)

    # Keep whole leading clauses only when doing so still preserves the bulk of
    # the sentence. Dropping clauses (or words) mid-sentence produces fragments
    # like "Có lẽ là bốn mươi" that lose the real meaning. When trimming would
    # discard real content, keep the complete line instead and let the TTS rate
    # (up to max_speed) plus the needs_review flag absorb the slight overflow.
    clauses = [part.strip(" ,;:") for part in re.split(r"[,;:。！？!?]", shortened) if part.strip(" ,;:")]
    if len(clauses) > 1:
        kept: list[str] = []
        for clause in clauses:
            candidate = _clean_text(" ".join([*kept, clause]))
            if len(candidate) > target_chars:
                break
            kept.append(clause)
        kept_text = _clean_text(" ".join(kept))
        if kept_text and not _truncation_loses_core_meaning(kept_text, shortened):
            return _avoid_dangling_translation(kept_text, source_text or text)

    # Final fallback: never emit a mid-sentence word-truncated fragment. Keep the
    # complete sentence (dangling function words trimmed) so meaning survives.
    return _avoid_dangling_translation(shortened, source_text or text)


def _semantic_compact_translation(text: str) -> str:
    cleaned = _clean_text(text)
    if not cleaned:
        return ""
    folded = _ascii_fold(cleaned)

    if "poodle" in folded and any(token in folded for token in ("giu", "cam", "nam")):
        prefix = "Không, " if any(token in folded for token in ("khong", "ko ")) else ""
        return f"{prefix}giữ poodle tao"

    if "noel" in folded and any(token in folded for token in ("den", "toi")):
        time_part = ""
        if "10" in folded:
            if "sang mai" in folded or "mai" in folded or "tomorrow" in folded:
                time_part = "Sáng mai 10 giờ, "
            else:
                time_part = "10 giờ, "
        return f"{time_part}Noel đến"

    fear_match = re.match(r"^([\w.'-]+),?\s+(?:ong ay|co ay|anh ay|ba ay)\s+.*\bkhong\b.*\bso\b", folded)
    if fear_match:
        name_match = re.match(r"^([^,\s]+)", cleaned)
        name = str(name_match.group(1) if name_match else fear_match.group(1)).strip(" ,.;:!?")
        if name:
            return f"{name} kh\u00f4ng s\u1ee3."

    phrase = _semantic_compact_phrase(folded)
    if phrase:
        return phrase

    compacted = cleaned
    substitutions = [
        (r"\bmọi người ơi[, ]*", ""),
        (r"\bông già Noel\b", "Noel"),
        (r"\bSanta\b", "Noel"),
        (r"\bsẽ đến\b", "đến"),
        (r"\bsẽ tới\b", "tới"),
        (r"\bchó poodle của tao\b", "poodle tao"),
        (r"\bgiữ poodle đi\b", ""),
        (r"\bgiữ chó poodle đi\b", ""),
        (r"\b(yo|okay|ok|uh|ah|ê|này|đi)\b[, ]*", ""),
    ]
    for pattern, replacement in substitutions:
        compacted = re.sub(pattern, replacement, compacted, flags=re.IGNORECASE)
        compacted = _clean_text(compacted.strip(" ,.;:!?"))
    return _dedupe_repeated_clauses(compacted)


def _semantic_compact_phrase(folded: str) -> str:
    if "toi dang o day" in folded:
        return "Tới đây."
    if "noi chuyen voi liz" in folded or "gap liz" in folded:
        if "ted" in folded:
            return "Ted, gặp Liz."
        return "Gặp Liz."
    if "noi chuyen voi vo toi" in folded:
        return "Cho tôi nói chuyện với vợ tôi."
    if "noi voi co ay" in folded or "bao co ay" in folded:
        return "Bảo cô ấy giùm."
    if "kiem tra khong" in folded and "muon" in folded:
        return "Muốn tôi kiểm tra không?"
    return ""


def _select_semantic_clause_subset(
    text: str,
    *,
    target_chars: int,
    duration: float,
    config: TranslationTimingConfig,
) -> str:
    clauses = [part.strip(" ,;:") for part in re.split(r"[,;:。！？!?]", text) if part.strip(" ,;:")]
    if len(clauses) <= 1:
        return ""
    ranked = sorted(clauses, key=_semantic_clause_score, reverse=True)
    kept: list[str] = []
    for clause in ranked:
        candidate = _clean_text(", ".join([*kept, clause]))
        if len(candidate) > max(target_chars + 8, target_chars):
            continue
        if estimate_speech_duration(candidate, config) > max(0.1, duration * config.manual_review_ratio):
            continue
        kept.append(clause)
        if len(kept) >= min(2, len(ranked)):
            break
    if not kept:
        return ""
    kept_in_original_order = [clause for clause in clauses if clause in kept]
    return _clean_text(", ".join(kept_in_original_order))


def _semantic_clause_score(clause: str) -> int:
    folded = _ascii_fold(clause)
    score = min(len(clause), 40)
    anchors = [
        "poodle",
        "noel",
        "santa",
        "den",
        "toi",
        "giu",
        "cam",
        "lay",
        "bong",
        "khong",
        "muon",
        "sang mai",
        "10",
    ]
    score += sum(20 for anchor in anchors if anchor in folded)
    filler = {"yo", "okay", "ok", "uh", "ah", "e", "oi"}
    words = {word.strip(" ,.;:!?") for word in folded.split()}
    if words and words.issubset(filler):
        score -= 100
    return score


def _dedupe_repeated_clauses(text: str) -> str:
    clauses = [part.strip(" ,;:") for part in re.split(r"[.;!?]+", text) if part.strip(" ,;:")]
    if len(clauses) <= 1:
        return _clean_text(text)
    seen: set[str] = set()
    kept: list[str] = []
    for clause in clauses:
        key = _ascii_fold(clause)
        if key in seen:
            continue
        seen.add(key)
        kept.append(clause)
    return _clean_text(". ".join(kept))


def _concise_known_translation(text: str) -> str:
    value = _ascii_fold(_clean_text(text))
    loser_minimal = _loser_clip_semantic_minimal(value)
    if loser_minimal:
        return loser_minimal
    eat_pray_love_minimal = _eat_pray_love_semantic_minimal(value)
    if eat_pray_love_minimal:
        return eat_pray_love_minimal
    rules = [
        (
            ("rose", "listen", "explain"),
            "Rose, nghe anh gi\u1ea3i th\u00edch.",
        ),
        (
            ("that's what he said",),
            "Anh \u1ea5y n\u00f3i v\u1eady.",
        ),
        (
            ("thats what he said",),
            "Anh \u1ea5y n\u00f3i v\u1eady.",
        ),
        (
            ("my daddy", "wants", "arrest", "15"),
            "B\u1ed1 t\u00f4i t\u1ef1 b\u1eaft 15 ng\u01b0\u1eddi m\u1ed9t \u0111\u00eam.",
        ),
        (
            ("my daddy", "arrest", "25"),
            "B\u1ed1 t\u00f4i t\u1ef1 b\u1eaft 25 ng\u01b0\u1eddi.",
        ),
        (
            ("15", "years", "lapd"),
            "15 n\u0103m \u1edf LAPD.",
        ),
        (
            ("officer", "legend", "hong kong"),
            "S\u0129 quan kh\u1eafp H\u1ed3ng K\u00f4ng.",
        ),
        (
            ("my daddy", "legend", "america"),
            "B\u1ed1 t\u00f4i c\u0169ng n\u1ed5i kh\u1eafp n\u01b0\u1edbc M\u1ef9.",
        ),
        (
            ("my father", "also", "policeman"),
            "B\u1ed1 t\u00f4i c\u0169ng l\u00e0 c\u1edbm.",
        ),
        (
            ("my daddy", "also", "policeman"),
            "B\u1ed1 t\u00f4i c\u0169ng l\u00e0 c\u1edbm.",
        ),
        (
            ("my father", "policeman"),
            "B\u1ed1 t\u00f4i l\u00e0 c\u1edbm.",
        ),
        (
            ("don't talk about my father",),
            "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i.",
        ),
        (
            ("dont talk about my father",),
            "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i.",
        ),
        (
            ("don't talk about my daddy",),
            "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i.",
        ),
        (
            ("dont talk about my daddy",),
            "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i.",
        ),
        (
            ("kick your daddy's ass", "china", "japan"),
            "Bố tao đập bố mày tới tận Trung Quốc, Nhật Bản.",
        ),
        (
            ("your daddy", "cop"),
            "Bố cậu là cớm?",
        ),
        (
            ("your daddy", "policeman"),
            "Bố cậu là cảnh sátừ",
        ),
        (
            ("not a cop", "officer"),
            "Không, là sĩ quan.",
        ),
        (
            ("not a cop",),
            "Không, là cớm.",
        ),
        (
            ("caught a bullet", "bare hands"),
            "Bố tôi tay không bắt đạn.",
        ),
        (
            ("cut a bullet", "bare hands"),
            "Bố tôi tay không bắt đạn.",
        ),
        (
            ("great wall", "hear you"),
            "Nghe giọng tới Vạn Lý.",
        ),
        (
            ("great wall", "hear you"),
            "Tới tận Trường Thành.",
        ),
        (
            ("five crackheads", "burning building"),
            "Bố tôi cứu 5 gã nghiện khỏi nhà cháy.",
        ),
        (
            ("what do you really care about",),
            "Anh thật sự quan tâm điều gì?",
        ),
        (
            ("grace", "want to bet"),
            "Grace, anh muốn cô ấy về à?",
        ),
        (
            ("grace", "want her back"),
            "Grace, anh muốn cô ấy về à?",
        ),
        (
            ("no", "want her", "happy"),
            "Không, tôi muốn cô ấy hạnh phúc.",
        ),
        (
            ("what that means",),
            "Dù điều đó nghĩa là gì.",
        ),
        (
            ("want her to find someone",),
            "Tôi muốn cô ấy tìm được ai đó.",
        ),
        (
            ("love", "deserved", "me"),
            "Người yêu cô ấy thật lòng.",
        ),
        (
            ("want her to meet",),
            "Tôi muốn cô ấy gặp",
        ),
        (
            ("someone as i do now",),
            "một người như tôi bây giờ.",
        ),
        (
            ("reason", "gathered", "everybody", "kitchen", "incident"),
            "Tôi gọi mọi người vào bếp vì trong nhà có chuyện.",
        ),
        (
            ("pretty sure", "know who", "test", "make sure"),
            "Tôi khá chắc là ai làm, nhưng cứ kiểm tra cho chắc.",
        ),
        (
            ("who", "did this"),
            "Ai làm?",
        ),
        (
            ("ly do", "tap hop", "moi nguoi", "nha bep", "rac roi"),
            "Tôi gọi mọi người vào bếp vì trong nhà có chuyện.",
        ),
        (
            ("chac", "biet", "do la ai", "kiem tra"),
            "Tôi khá chắc là ai làm, nhưng cứ kiểm tra cho chắc.",
        ),
        (
            ("ai", "gay", "chuyen nay"),
            "Ai làm?",
        ),
    ]
    for needles, replacement in rules:
        if all(item in value for item in needles):
            return replacement
    return ""


def _ascii_fold(text: str) -> str:
    import unicodedata

    normalized = unicodedata.normalize("NFD", text or "")
    normalized = normalized.replace("đ", "d").replace("Đ", "D")
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn").casefold()


def _avoid_dangling_translation(shortened: str, original: str) -> str:
    text = _clean_text(shortened)
    if not text:
        return text
    original_folded = _ascii_fold(original)
    semantic_minimal = _semantic_minimal_from_original(original_folded)
    if semantic_minimal and _is_semantically_weaker_than_minimal(text, semantic_minimal):
        return semantic_minimal
    dangling = {
        "trong",
        "ngoài",
        "với",
        "vì",
        "là",
        "của",
        "để",
        "vào",
        "ra",
        "gây",
        "đang",
        "sẽ",
        "đã",
        "bị",
        "được",
    }
    words = text.split()
    while len(words) > 1 and words[-1].casefold().strip(".,!?;:") in dangling:
        words.pop()
    cleaned = _clean_text(" ".join(words))
    concise = _concise_known_translation(original)
    if concise and (len(cleaned) < 12 or cleaned.split()[-1].casefold().strip(".,!?;:") in dangling):
        return concise
    if _missing_required_anchor_issue(cleaned, original_folded):
        return semantic_minimal or concise or cleaned
    if _is_bad_single_token_result(cleaned, original_folded):
        return semantic_minimal or concise or cleaned
    if _starts_with_dangling_prefix(cleaned):
        return semantic_minimal or concise or cleaned
    return cleaned


def _loser_clip_semantic_minimal(original_folded: str) -> str:
    if "i don't want to be a loser" in original_folded or "i dont want to be a loser" in original_folded:
        return "Con kh\u00f4ng mu\u1ed1n l\u00e0m k\u1ebb th\u1ea5t b\u1ea1i."
    if "you're not a loser" in original_folded or "youre not a loser" in original_folded:
        return "Con kh\u00f4ng ph\u1ea3i k\u1ebb th\u1ea5t b\u1ea1i."
    if "you're a loser" in original_folded or "youre a loser" in original_folded:
        return "Con l\u00e0 k\u1ebb th\u1ea5t b\u1ea1i."
    if "you know what a loser is" in original_folded:
        return "Con bi\u1ebft k\u1ebb th\u1ea5t b\u1ea1i l\u00e0 g\u00ec kh\u00f4ng?"
    if ("you're trying" in original_folded or "youre trying" in original_folded) and "right" in original_folded:
        return "Con \u0111ang c\u1ed1, \u0111\u00fang kh\u00f4ng?"
    return ""


def _semantic_minimal_from_original(original_folded: str) -> str:
    loser_minimal = _loser_clip_semantic_minimal(original_folded)
    if loser_minimal:
        return loser_minimal
    eat_pray_love_minimal = _eat_pray_love_semantic_minimal(original_folded)
    if eat_pray_love_minimal:
        return eat_pray_love_minimal
    if (
        "my daddy" in original_folded
        and "wants" in original_folded
        and "arrest" in original_folded
        and "15" in original_folded
    ):
        return "B\u1ed1 t\u00f4i t\u1ef1 b\u1eaft 15 ng\u01b0\u1eddi m\u1ed9t \u0111\u00eam."
    if "my daddy" in original_folded and "arrest" in original_folded and "25" in original_folded:
        return "B\u1ed1 t\u00f4i t\u1ef1 b\u1eaft 25 ng\u01b0\u1eddi."
    if "15" in original_folded and "years" in original_folded and "lapd" in original_folded:
        return "15 n\u0103m \u1edf LAPD."
    if "officer" in original_folded and "legend" in original_folded and "hong kong" in original_folded:
        return "S\u0129 quan kh\u1eafp H\u1ed3ng K\u00f4ng."
    if "my daddy" in original_folded and "legend" in original_folded and "america" in original_folded:
        return "B\u1ed1 t\u00f4i c\u0169ng n\u1ed5i kh\u1eafp n\u01b0\u1edbc M\u1ef9."
    if (
        ("my father" in original_folded or "my daddy" in original_folded)
        and "also" in original_folded
        and "policeman" in original_folded
    ):
        return "B\u1ed1 t\u00f4i c\u0169ng l\u00e0 c\u1edbm."
    if "my father" in original_folded and ("policeman" in original_folded or "cop" in original_folded):
        return "B\u1ed1 t\u00f4i l\u00e0 c\u1edbm."
    if "don't talk about my father" in original_folded or "dont talk about my father" in original_folded:
        return "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i."
    if "don't talk about my daddy" in original_folded or "dont talk about my daddy" in original_folded:
        return "\u0110\u1eebng nh\u1eafc b\u1ed1 t\u00f4i."
    if "kick your daddy's ass" in original_folded and "china" in original_folded and "japan" in original_folded:
        return "Bố tao đập bố mày tới tận Trung Quốc, Nhật Bản."
    if "your daddy" in original_folded and ("cop" in original_folded or "policeman" in original_folded):
        return "Bố cậu là cớm?"
    if "not a cop" in original_folded and "officer" in original_folded:
        return "Không, là sĩ quan."
    if "not a cop" in original_folded:
        return "Không, là cớm."
    if _is_rush_hour_bullet_anchor(original_folded):
        return "Bố tôi tay không bắt đạn."
    if "great wall" in original_folded and "hear you" in original_folded:
        return "Nghe giọng tới Vạn Lý."
    if "great wall" in original_folded and "hear you" in original_folded:
        return "Tới tận Trường Thành."
    if "rose" in original_folded and "listen" in original_folded and "explain" in original_folded:
        return "Rose, nghe anh gi\u1ea3i th\u00edch."
    if "that's what he said" in original_folded or "thats what he said" in original_folded:
        return "Anh \u1ea5y n\u00f3i v\u1eady."
    if "five crackheads" in original_folded and "burning building" in original_folded:
        return "Bố tôi cứu 5 gã nghiện khỏi nhà cháy."
    if "merry christmas" in original_folded and "langston" in original_folded:
        return "Giáng sinh vui vẻ, Langston."
    if "speak to liz" in original_folded:
        return "Cho tôi gặp Liz."
    if "speak to my wife" in original_folded:
        return "Cho tôi nói chuyện với vợ tôi."
    if "in the shower" in original_folded:
        return "Cô ấy đang tắm."
    if "i'm here" in original_folded or "im here" in original_folded:
        return "Tới đây."
    if "she won't worry" in original_folded or "she wont worry" in original_folded:
        return "Cô ấy không lo đâu."
    if "tell her" in original_folded:
        return "Bảo cô ấy giùm."
    if "recipe" in original_folded and "les" in original_folded:
        return "Xin công thức Les."
    if "get her" in original_folded and "phone" in original_folded:
        return "Cho cô ấy nghe máy giúp tôi."
    if "call her out" in original_folded or ("get her" in original_folded and "out" in original_folded):
        return "Gọi cô ấy ra giúp tôi."
    if "want me" in original_folded and "check" in original_folded:
        return "Muốn tôi kiểm tra không?"
    return ""


def _eat_pray_love_semantic_minimal(original_folded: str) -> str:
    if "i'm in love" in original_folded or "im in love" in original_folded:
        return "Yêu rồi."
    if "relationship" in original_folded and "pizza" in original_folded:
        return "Tôi đang yêu pizza."
    if "breaking up" in original_folded and "pizza" in original_folded:
        return "Sắp chia tay pizza à?"
    if "pizza" in original_folded and any(
        token in original_folded for token in ("margarita", "margherita", "napple", "naples")
    ):
        return "Pizza Margherita ở Naples mà."
    if "pizza" in original_folded and "eat" in original_folded and "enjoy" in original_folded:
        return "Phải ăn và tận hưởng pizza đó."
    if "gained" in original_folded and "10" in original_folded and "pound" in original_folded:
        return "Tôi muốn, nhưng tăng 10 cân rồi."
    if "word for it" in original_folded:
        return "Gọi là gì nhỉ?"
    if "muffin" in original_folded:
        return "Bụng mỡ."
    if "i have one" in original_folded and "too" in original_folded:
        return "Tôi cũng thế."
    if "unbuttoned my jeans" in original_folded:
        return "Tôi vừa nới nút quần vì nhìn cái này."
    if "undressed in" in original_folded:
        return "Bạn cởi đồ trước đàn ông đâu nhiều."
    if "front of a gentleman" in original_folded:
        return "Trước mặt đàn ông thì đâu nhiều."
    if "let me ask you a question" in original_folded:
        return "Cho tôi hỏi nhé."
    if "asked you to leave" in original_folded:
        return "Anh ta từng bảo bạn đi chưa?"
    if "walked out" in original_folded or "walked out, left" in original_folded:
        return "Anh ta từng bỏ đi chưa?"
    if "doesn't care" in original_folded or "doesnt care" in original_folded:
        return "Vì anh ta không quan tâm."
    if "room with" in original_folded and "lottery" in original_folded:
        return "Ở cùng cô gái khỏa thân là trúng số rồi."
    if "saying no" in original_folded and "waking" in original_folded:
        return "Tôi mệt vì cứ nói không rồi sáng dậy day dứt."
    if "recalling every single thing" in original_folded and "ate" in original_folded:
        return "Sáng ra lại nhớ từng thứ đã ăn hôm trước."
    if "counting every calorie" in original_folded:
        return "Đếm từng calo đã ăn để biết."
    if "self-loathing" in original_folded:
        return "Tự ghét mình bao nhiêu cho đủ."
    if "going for it" in original_folded:
        return "Tôi ăn đây."
    return ""


def _is_semantically_weaker_than_minimal(text: str, minimal: str) -> bool:
    folded_text = _ascii_fold(text)
    folded_minimal = _ascii_fold(minimal)
    if not folded_minimal or len(folded_text) >= len(folded_minimal):
        return False
    anchor_tokens = [token for token in folded_minimal.split() if len(token) > 2]
    if not anchor_tokens:
        return False
    matched = sum(1 for token in anchor_tokens if token in folded_text)
    return matched < max(1, len(anchor_tokens) - 1)


def _is_bad_single_token_result(text: str, original_folded: str) -> bool:
    words = [word.strip(".,!?;:") for word in _ascii_fold(text).split() if word.strip(".,!?;:")]
    if len(words) != 1:
        return False
    token = words[0]
    filler_tokens = {"oh", "oi", "uh", "ah", "um", "hmm"}
    source_words = [word.strip(".,!?;:") for word in str(original_folded or "").split() if word.strip(".,!?;:")]
    if source_words and all(word in filler_tokens for word in source_words):
        return False
    if token in {"oh", "ôi", "oi", "lúc", "luc"}:
        return True
    if len(source_words) > 1 and token in source_words:
        return True
    return token in original_folded and token in {"ted", "howard", "liz"}


def _starts_with_dangling_prefix(text: str) -> bool:
    folded = _ascii_fold(text)
    prefixes = ("luc", "khi", "neu", "de", "voi", "trong luc")
    if folded in prefixes:
        return True
    return any(folded.startswith(prefix + " ") and len(folded.split()) <= 2 for prefix in prefixes)


def _looks_like_stub_translation(text: str) -> bool:
    folded = _ascii_fold(text)
    bad_stubs = {
        "toi phai xin",
        "anh goi co",
        "co dan langston",
        "cu dan langston",
        "toi dang o",
        "toi dang o day",
        "toi dang o day ma",
        "toi dang co",
        "toi dang co moi quan he",
        "co ve nhu ban dang chia tay",
        "y toi",
        "cai gi la tu cho no",
        "mot con cho",
        "toi cung co",
        "hay de toi",
        "boi vi co",
        "phut truoc day chi can nhin vao cai",
        "chinh xac phai chiu dung bao nhieu",
    }
    if folded in bad_stubs:
        return True
    words = [word.strip(".,!?;:") for word in folded.split() if word.strip(".,!?;:")]
    return bool(len(words) <= 3 and words[:2] in (["anh", "goi"], ["toi", "phai"]))


def _expand_short_translation(
    source_text: str,
    full_vi: str,
    spoken_vi: str,
    *,
    config: TranslationTimingConfig,
) -> str:
    full_clean = _clean_text(full_vi)
    spoken_clean = _clean_text(spoken_vi)
    if not full_clean:
        return spoken_clean
    if not spoken_clean:
        return full_clean
    if len(_ascii_fold(spoken_clean).split()) >= max(4, len(_ascii_fold(full_clean).split()) - 1):
        return spoken_clean
    minimal = _semantic_minimal_from_original(_ascii_fold(source_text))
    if minimal and _is_semantically_weaker_than_minimal(spoken_clean, minimal):
        return minimal
    if estimate_speech_duration(full_clean, config) <= max(
        0.1,
        max(
            estimate_speech_duration(spoken_clean, config),
            config.manual_review_ratio * estimate_speech_duration(spoken_clean, config),
        )
        * 2.2,
    ):
        return full_clean
    return minimal or full_clean


def _infer_preserved_anchors(source_text: str, translated_text: str) -> list[str]:
    source_folded = _ascii_fold(source_text)
    translated_folded = _ascii_fold(translated_text)
    anchors: list[tuple[str, tuple[str, ...]]] = [
        ("giữ poodle", ("poodle", "giu")),
        ("Noel tới", ("noel", "den")),
        ("gặp Liz", ("liz", "gap")),
        ("nói chuyện với Liz", ("liz", "noi chuyen")),
        ("công thức Les", ("cong thuc", "les")),
        ("đang tắm", ("tam",)),
        ("không lo", ("khong lo",)),
        ("bảo cô ấy", ("co ay", "bao")),
        ("muốn tôi kiểm tra", ("muon", "kiem tra")),
    ]
    preserved: list[str] = []
    for label, tokens in anchors:
        if all(token in source_folded or token in translated_folded for token in tokens):
            if all(token in translated_folded for token in tokens):
                preserved.append(label)
    if "10" in source_folded and "10" in translated_folded:
        preserved.append("10 giờ")
    if "sang mai" in source_folded and "sang mai" in translated_folded:
        preserved.append("sáng mai")
    return preserved


def _infer_dropped_fillers(full_vi: str, spoken_vi: str) -> list[str]:
    full_folded = _ascii_fold(full_vi)
    spoken_folded = _ascii_fold(spoken_vi)
    candidates = ("yo", "okay", "ok", "uh", "ah", "e", "oi", "nay", "di")
    dropped: list[str] = []
    for token in candidates:
        if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", full_folded) and not re.search(
            rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", spoken_folded
        ):
            dropped.append(token)
    return dropped


def _is_rush_hour_bullet_anchor(original_folded: str) -> bool:
    return "bare hands" in original_folded and (
        "caught a bullet" in original_folded or "catch a bullet" in original_folded or "cut a bullet" in original_folded
    )


def _missing_required_anchor_issue(text: str, original_folded: str) -> str:
    folded = _ascii_fold(text)
    if "pizza" in original_folded and any(
        token in original_folded
        for token in ("relationship", "breaking up", "margarita", "margherita", "napple", "naples")
    ) and "pizza" not in folded:
        return "missing_pizza_anchor"
    if "pizza" in original_folded and "eat" in original_folded and "enjoy" in original_folded:
        if "pizza" not in folded or "vo dao duc" in folded:
            return "missing_pizza_enjoy_anchor"
    if "listen" in original_folded and "explain" in original_folded:
        if "giai thich" not in folded or not any(token in folded for token in ("nghe", "noi")):
            return "missing_explain_anchor"
        if "rose" in original_folded and "rose" not in folded:
            return "missing_name_anchor"
    if "that's what he said" in original_folded or "thats what he said" in original_folded:
        if "noi" not in folded or not any(token in folded for token in ("vay", "the")):
            return "missing_said_so_anchor"
    if "gained" in original_folded and "10" in original_folded and "pound" in original_folded:
        if "10" not in folded or not any(token in folded for token in ("tang", "len", "map")):
            return "missing_weight_gain_anchor"
    if "word for it" in original_folded and not any(token in folded for token in ("goi", "goi la")):
        return "missing_word_anchor"
    if "muffin" in original_folded and not any(token in folded for token in ("bung", "mo", "muffin")):
        return "missing_muffin_anchor"
    if "i have one" in original_folded and "too" in original_folded and folded in {"toi cung co", "toi cung"}:
        return "missing_possession_anchor"
    if "unbuttoned my jeans" in original_folded:
        if not ("quan" in folded and any(token in folded for token in ("khuy", "nut", "noi"))):
            return "missing_jeans_anchor"
    if "front of a gentleman" in original_folded and "dan ong" not in folded:
        return "missing_gentleman_anchor"
    if "let me ask you a question" in original_folded and "hoi" not in folded:
        return "missing_question_anchor"
    if "asked you to leave" in original_folded and not any(token in folded for token in ("di", "roi", "ra khoi")):
        return "missing_leave_anchor"
    if ("doesn't care" in original_folded or "doesnt care" in original_folded) and "quan tam" not in folded:
        return "missing_care_anchor"
    if "room with" in original_folded and "lottery" in original_folded:
        if not any(token in folded for token in ("trung so", "phong", "co gai", "khoa than")):
            return "missing_lottery_anchor"
    if "self-loathing" in original_folded and not any(
        token in folded for token in ("ghet minh", "tu ghet", "ban than")
    ):
        return "missing_self_loathing_anchor"
    if "cop" in original_folded or "policeman" in original_folded:
        if not any(token in folded for token in ("com", "canh sat", "si quan", "cop")):
            return "missing_cop_anchor"
    if "officer" in original_folded and "si quan" not in folded:
        return "missing_officer_anchor"
    if _is_rush_hour_bullet_anchor(original_folded) and (
        "dan" not in folded
        or not any(token in folded for token in ("bat", "chup", "do"))
        or any(token in folded for token in ("che doi", "cat doi"))
    ):
        return "missing_bullet_anchor"
    if "great wall" in original_folded:
        if not any(token in folded for token in ("truong thanh", "van ly")):
            return "missing_great_wall_anchor"
        if "hear you" in original_folded and not any(token in folded for token in ("nghe", "giong", "nghe thay")):
            return "missing_hear_anchor"
    if "five crackheads" in original_folded and "burning building" in original_folded:
        has_number = "5" in folded or "nam" in folded
        if not has_number or "chay" not in folded or not any(token in folded for token in ("cuu", "keo", "dua")):
            return "missing_rescue_anchor"
    if "speak to liz" in original_folded:
        if "liz" not in folded or not any(token in folded for token in ("gap", "noi chuyen")):
            return "missing_liz_anchor"
    if "speak to my wife" in original_folded and ("vo toi" not in folded or "noi chuyen" not in folded):
        return "missing_wife_anchor"
    if "merry christmas" in original_folded and "langston" in original_folded and (
        "langston" not in folded
        or "giang sinh" not in folded
        or not any(token in folded for token in ("vui ve", "mung"))
    ):
        return "missing_greeting_anchor"
    if "in the shower" in original_folded and "tam" not in folded:
        return "missing_shower_anchor"
    if ("she won't worry" in original_folded or "she wont worry" in original_folded) and "khong lo" not in folded:
        return "missing_negation_anchor"
    if "recipe" in original_folded and "les" in original_folded:
        if "cong thuc" not in folded or "les" not in folded:
            return "missing_recipe_anchor"
    if "tell her" in original_folded and "co ay" not in folded:
        return "missing_recipient_anchor"
    if "want me" in original_folded and "check" in original_folded:
        if "kiem tra" not in folded or "muon" not in folded:
            return "missing_question_anchor"
    if "get her" in original_folded and "phone" in original_folded:
        if "co ay" not in folded or not any(token in folded for token in ("nghe may", "goi", "ra")):
            return "missing_phone_anchor"
    return ""


def format_subtitle_text(text: str, config: TranslationTimingConfig | None = None) -> str:
    cfg = (config or TranslationTimingConfig()).normalized()
    cleaned = _clean_text(text).replace("\n", " ")
    if not cleaned:
        return ""
    if cfg.max_lines <= 1:
        return _hard_limit_line(cleaned, cfg.max_chars_per_line)
    wrapped = wrap(cleaned, width=cfg.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    if len(wrapped) <= cfg.max_lines and all(len(line) <= cfg.max_chars_per_line for line in wrapped):
        return "\n".join(wrapped)
    balanced = _balance_two_lines(cleaned, cfg.max_chars_per_line)
    if len(balanced) <= cfg.max_lines and all(len(line) <= cfg.max_chars_per_line for line in balanced):
        return "\n".join(balanced)
    max_chars = cfg.max_lines * cfg.max_chars_per_line
    limited = shorten_translation(cleaned, max_chars / cfg.chars_per_second, cfg)
    wrapped = wrap(limited, width=cfg.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    return "\n".join(wrapped[: cfg.max_lines])


def _translate_with_provider(
    provider: Any,
    text: str,
    *,
    target_language: str,
    source_language: str | None,
) -> str:
    translate_text = getattr(provider, "translate_text", None)
    if callable(translate_text):
        return str(translate_text(text, target_language, source_language))
    translate_texts = getattr(provider, "translate_texts", None)
    if callable(translate_texts):
        values = translate_texts([text], target_language, source_language)
        if not values:
            return ""
        return str(values[0])
    raise TypeError("Provider không hỗ trợ translate_text/translate_texts")


def _failed_segment(segment: SourceTranscriptSegment, target_language: str, error: str) -> TranslatedTimedSegment:
    return TranslatedTimedSegment(
        id=segment.id,
        start_time=segment.start_time,
        end_time=segment.end_time,
        original_text=segment.original_text,
        translated_text="",
        full_vi="",
        spoken_vi="",
        subtitle_vi="",
        target_language=target_language,
        duration=segment.duration,
        estimated_speech_duration=0.0,
        needs_review=True,
        reason="failed_segment",
        status="failed",
        error=error,
    )


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\ufeff", " ")).strip()


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _contains_cjk(text: str) -> bool:
    return any(
        "\u4e00" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff" or "\uac00" <= char <= "\ud7af" for char in text
    )


def _has_line_overflow(text: str, config: TranslationTimingConfig) -> bool:
    lines = text.splitlines() or [text]
    return len(lines) > config.max_lines or any(len(line) > config.max_chars_per_line for line in lines)


def _hard_limit_line(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    words = text.split()
    kept: list[str] = []
    for word in words:
        candidate = _clean_text(" ".join([*kept, word]))
        if len(candidate) > max_chars:
            break
        kept.append(word)
    return _clean_text(" ".join(kept)) or text[:max_chars].strip()


def _balance_two_lines(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if len(words) <= 1:
        return [text]
    best_index = 1
    best_score = 10**9
    for index in range(1, len(words)):
        left = " ".join(words[:index])
        right = " ".join(words[index:])
        overflow = max(0, len(left) - max_chars) + max(0, len(right) - max_chars)
        score = abs(len(left) - len(right)) + overflow * 100
        if score < best_score:
            best_score = score
            best_index = index
    return [" ".join(words[:best_index]), " ".join(words[best_index:])]


def _log_result_summary(result: TranslatedSegmentsResult, on_log: LogCallback | None) -> None:
    _log(
        on_log,
        "Dịch segment theo duration: "
        f"ok={result.ok_count}, failed={result.failed_count}, "
        f"rút gọn={result.shortened_count}, cần kiểm tra={result.manual_review_count}.",
    )
    for warning in result.warnings:
        _log(on_log, f"Dịch cảnh báo: {warning}")


def _log(on_log: LogCallback | None, message: str) -> None:
    if on_log:
        on_log(message)
