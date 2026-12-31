from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.subtitle import SubtitleDocument, SubtitleLine

LogCallback = Callable[[str], None]


@dataclass(slots=True)
class TranscriptSegment:
    id: str
    start_time: float
    end_time: float
    original_text: str
    duration: float
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "original_text": self.original_text,
            "duration": round(float(self.duration), 3),
        }
        if self.confidence is not None:
            data["confidence"] = round(float(self.confidence), 4)
        return data


@dataclass(slots=True)
class AsrSegmentNormalizationConfig:
    min_duration: float = 0.25
    short_duration: float = 0.6
    merge_max_gap: float = 0.35
    max_duration: float = 8.0
    low_confidence_threshold: float = 0.45

    def normalized(self) -> AsrSegmentNormalizationConfig:
        min_duration = max(0.05, float(self.min_duration or 0.25))
        short_duration = max(min_duration, float(self.short_duration or 0.6))
        return AsrSegmentNormalizationConfig(
            min_duration=min_duration,
            short_duration=short_duration,
            merge_max_gap=max(0.0, float(self.merge_max_gap or 0.35)),
            max_duration=max(short_duration, float(self.max_duration or 8.0)),
            low_confidence_threshold=max(0.0, min(1.0, float(self.low_confidence_threshold or 0.45))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class AsrSegmentNormalizationResult:
    language: str = "und"
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    config: AsrSegmentNormalizationConfig = field(default_factory=AsrSegmentNormalizationConfig)
    source_segment_count: int = 0
    segment_count: int = 0
    removed_count: int = 0
    merged_count: int = 0
    split_count: int = 0
    low_confidence_count: int = 0
    total_speech_duration: float = 0.0
    warnings: list[str] = field(default_factory=list)
    segments: list[TranscriptSegment] = field(default_factory=list)
    json_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "generated_at": self.generated_at,
            "config": self.config.to_dict(),
            "summary": {
                "source_segment_count": self.source_segment_count,
                "segment_count": self.segment_count,
                "removed_count": self.removed_count,
                "merged_count": self.merged_count,
                "split_count": self.split_count,
                "low_confidence_count": self.low_confidence_count,
                "total_speech_duration": round(float(self.total_speech_duration), 3),
            },
            "warnings": list(self.warnings),
            "segments": [segment.to_dict() for segment in self.segments],
            "json_path": self.json_path,
        }


class AsrSegmentNormalizer:
    def __init__(self, config: AsrSegmentNormalizationConfig | None = None):
        self.config = (config or AsrSegmentNormalizationConfig()).normalized()

    def normalize(
        self,
        raw_segments: Iterable[Any],
        *,
        language: str = "und",
        output_json_path: str | Path | None = None,
        on_log: LogCallback | None = None,
    ) -> AsrSegmentNormalizationResult:
        raw_items = list(raw_segments)
        source: list[TranscriptSegment] = []
        for item in raw_items:
            source.extend(_candidates_from_raw(item, self.config))
        source = [item for item in source if item is not None]
        source.sort(key=lambda item: (item.start_time, item.end_time))

        result = AsrSegmentNormalizationResult(
            language=str(language or "und"),
            config=self.config,
            source_segment_count=len(raw_items),
        )
        cleaned: list[TranscriptSegment] = []
        for index, item in enumerate(source, start=1):
            text = _clean_asr_text(item.original_text)
            if _is_silence_text(text):
                result.removed_count += 1
                result.warnings.append(
                    f"Loại segment {index}: im lặng/rỗng ({item.start_time:.2f}-{item.end_time:.2f}s)."
                )
                continue
            if item.end_time <= item.start_time:
                result.removed_count += 1
                result.warnings.append(f"Loại segment {index}: timing không hợp lệ.")
                continue
            cleaned.append(
                TranscriptSegment(
                    id=item.id,
                    start_time=max(0.0, item.start_time),
                    end_time=max(item.end_time, item.start_time),
                    original_text=text,
                    duration=max(0.0, item.end_time - item.start_time),
                    confidence=item.confidence,
                )
            )

        merged = self._merge_short_segments(cleaned, result)
        final_segments: list[TranscriptSegment] = []
        for item in merged:
            if item.duration < self.config.min_duration:
                result.removed_count += 1
                result.warnings.append(
                    f"Loại segment quá ngắn {item.id or '?'}: {item.duration:.2f}s "
                    f"({item.start_time:.2f}-{item.end_time:.2f}s)."
                )
                continue
            pieces = self._split_long_segment(item)
            if len(pieces) > 1:
                result.split_count += len(pieces) - 1
                result.warnings.append(
                    f"Tách segment dài {item.id or '?'}: {item.duration:.2f}s thành {len(pieces)} đoạn."
                )
            final_segments.extend(pieces)

        for index, item in enumerate(final_segments, start=1):
            item.id = f"seg_{index:04d}"
            item.duration = max(0.0, item.end_time - item.start_time)
            if item.confidence is not None and item.confidence < self.config.low_confidence_threshold:
                result.low_confidence_count += 1
                result.warnings.append(
                    f"Segment {item.id} confidence thấp: {item.confidence:.2f} "
                    f"({item.start_time:.2f}-{item.end_time:.2f}s)."
                )

        result.segments = final_segments
        result.segment_count = len(final_segments)
        result.total_speech_duration = sum(item.duration for item in final_segments)
        _log_summary(result, on_log)
        if output_json_path:
            save_transcript_segments_result(result, output_json_path)
        return result

    def _merge_short_segments(
        self,
        segments: list[TranscriptSegment],
        result: AsrSegmentNormalizationResult,
    ) -> list[TranscriptSegment]:
        merged: list[TranscriptSegment] = []
        index = 0
        while index < len(segments):
            current = segments[index]
            if current.duration >= self.config.short_duration:
                merged.append(current)
                index += 1
                continue

            group = [current]
            cursor = index + 1
            while cursor < len(segments):
                previous = group[-1]
                candidate = segments[cursor]
                gap = max(0.0, candidate.start_time - previous.end_time)
                if gap > self.config.merge_max_gap:
                    break
                group_duration = max(group[-1].end_time - group[0].start_time, 0.0)
                if candidate.duration < self.config.short_duration or group_duration < self.config.min_duration:
                    group.append(candidate)
                    cursor += 1
                    continue
                break

            if len(group) > 1:
                merged_segment = _merge_group(group)
                result.merged_count += len(group) - 1
                result.warnings.append(
                    f"Gộp {len(group)} segment ngắn tại {merged_segment.start_time:.2f}-{merged_segment.end_time:.2f}s."
                )
                merged.append(merged_segment)
                index = cursor
                continue

            merged.append(current)
            if current.duration < self.config.short_duration:
                result.warnings.append(
                    f"Segment ngắn cần kiểm tra {current.id or '?'}: {current.duration:.2f}s "
                    f"({current.start_time:.2f}-{current.end_time:.2f}s)."
                )
            index += 1
        return merged

    def _split_long_segment(self, segment: TranscriptSegment) -> list[TranscriptSegment]:
        if segment.duration <= self.config.max_duration:
            return [segment]
        piece_count = max(2, int(math.ceil(segment.duration / self.config.max_duration)))
        chunks = _split_text_evenly(segment.original_text, piece_count)
        pieces: list[TranscriptSegment] = []
        for index, text in enumerate(chunks):
            start = segment.start_time + segment.duration * index / piece_count
            end = segment.start_time + segment.duration * (index + 1) / piece_count
            pieces.append(
                TranscriptSegment(
                    id=f"{segment.id}_{index + 1}",
                    start_time=round(start, 3),
                    end_time=round(end, 3),
                    original_text=text,
                    duration=max(0.0, end - start),
                    confidence=segment.confidence,
                )
            )
        return pieces


def save_transcript_segments_result(result: AsrSegmentNormalizationResult, output_json_path: str | Path) -> str:
    output = Path(output_json_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    result.json_path = str(output)
    output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(output)


def save_track_as_transcript_segments(
    track: SubtitleTrack,
    output_json_path: str | Path,
    *,
    source: str = "subtitle_track",
    extra_meta: dict[str, Any] | None = None,
    on_log: LogCallback | None = None,
) -> str:
    payload = transcript_payload_from_track(track, source=source, extra_meta=extra_meta)
    output = Path(output_json_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload["json_path"] = str(output)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if on_log:
        summary = payload.get("summary") or {}
        on_log(
            "ASR chuẩn hóa: lưu transcript_segments.json "
            f"segments={summary.get('segment_count', 0)} "
            f"speech={summary.get('total_speech_duration', 0)}s -> {output}"
        )
    return str(output)


def transcript_payload_from_track(
    track: SubtitleTrack,
    *,
    source: str = "subtitle_track",
    extra_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    segments = [
        TranscriptSegment(
            id=f"seg_{index:04d}",
            start_time=round(max(0, segment.start_ms) / 1000.0, 3),
            end_time=round(max(segment.end_ms, segment.start_ms) / 1000.0, 3),
            original_text=_clean_asr_text(segment.text),
            duration=round(max(0, segment.end_ms - segment.start_ms) / 1000.0, 3),
            confidence=None,
        )
        for index, segment in enumerate(track.sorted_segments(), start=1)
        if _clean_asr_text(segment.text)
    ]
    return {
        "language": track.language or "und",
        "generated_at": datetime.now(UTC).isoformat(),
        "source": source,
        "meta": extra_meta or {},
        "summary": {
            "segment_count": len(segments),
            "total_speech_duration": round(sum(item.duration for item in segments), 3),
        },
        "warnings": [],
        "segments": [item.to_dict() for item in segments],
        "json_path": "",
    }


def transcript_segments_to_subtitle_track(
    result: AsrSegmentNormalizationResult,
    *,
    name: str = "Nhận diện lời nói",
) -> SubtitleTrack:
    return SubtitleTrack(
        language=result.language,
        name=name,
        segments=[
            SubtitleSegment(
                start_ms=int(round(item.start_time * 1000)),
                end_ms=int(round(item.end_time * 1000)),
                text=item.original_text,
            )
            for item in result.segments
        ],
        style={
            "asr_normalization": {
                "source_segment_count": result.source_segment_count,
                "segment_count": result.segment_count,
                "removed_count": result.removed_count,
                "merged_count": result.merged_count,
                "split_count": result.split_count,
                "low_confidence_count": result.low_confidence_count,
                "total_speech_duration": round(result.total_speech_duration, 3),
            }
        },
    )


def transcript_segments_to_subtitle_document(result: AsrSegmentNormalizationResult) -> SubtitleDocument:
    return SubtitleDocument(
        [
            SubtitleLine(
                index=index,
                start_ms=int(round(item.start_time * 1000)),
                end_ms=int(round(item.end_time * 1000)),
                text=item.original_text,
            )
            for index, item in enumerate(result.segments, start=1)
        ],
        language=result.language,
    )


def _candidates_from_raw(raw: Any, config: AsrSegmentNormalizationConfig) -> list[TranscriptSegment]:
    word_segments = _word_timestamp_candidates_from_raw(raw, config)
    if word_segments:
        return word_segments
    candidate = _candidate_from_raw(raw)
    return [candidate] if candidate is not None else []


def _candidate_from_raw(raw: Any) -> TranscriptSegment | None:
    start = _read_float(raw, "start_time", "start", "start_ms")
    end = _read_float(raw, "end_time", "end", "end_ms")
    if _has_key_or_attr(raw, "start_ms"):
        start /= 1000.0
    if _has_key_or_attr(raw, "end_ms"):
        end /= 1000.0
    text = _read_text(raw, "original_text", "text")
    confidence = _read_confidence(raw)
    if end <= start:
        end = start
    return TranscriptSegment(
        id=str(_read_value(raw, "id", "segment_id") or ""),
        start_time=max(0.0, start),
        end_time=max(0.0, end),
        original_text=text,
        duration=max(0.0, end - start),
        confidence=confidence,
    )


@dataclass(slots=True)
class _TimedWord:
    start_time: float
    end_time: float
    text: str
    confidence: float | None = None


def _word_timestamp_candidates_from_raw(raw: Any, config: AsrSegmentNormalizationConfig) -> list[TranscriptSegment]:
    words = _timed_words_from_raw(raw)
    if len(words) < 2:
        return []
    raw_start = _read_float(raw, "start_time", "start", "start_ms")
    raw_end = _read_float(raw, "end_time", "end", "end_ms")
    if _has_key_or_attr(raw, "start_ms"):
        raw_start /= 1000.0
    if _has_key_or_attr(raw, "end_ms"):
        raw_end /= 1000.0
    raw_duration = max(0.0, raw_end - raw_start)
    gap_threshold = max(0.55, min(1.25, float(config.merge_max_gap or 0.35) + 0.45))
    has_large_gap = any(
        max(0.0, current.start_time - previous.end_time) > gap_threshold
        for previous, current in zip(words, words[1:], strict=False)
    )
    if raw_duration <= float(config.max_duration) and not has_large_gap:
        return []

    groups: list[list[_TimedWord]] = []
    current_group: list[_TimedWord] = []
    min_duration = max(0.05, float(config.min_duration or 0.25))
    max_duration = max(min_duration, float(config.max_duration or 8.0))
    for word in words:
        if current_group:
            previous = current_group[-1]
            gap = max(0.0, word.start_time - previous.end_time)
            would_exceed_duration = word.end_time - current_group[0].start_time > max_duration
            current_duration = max(0.0, previous.end_time - current_group[0].start_time)
            if gap > gap_threshold or (would_exceed_duration and current_duration >= min_duration):
                groups.append(current_group)
                current_group = []
        current_group.append(word)
        if _word_ends_sentence(word.text) and word.end_time - current_group[0].start_time >= min_duration:
            groups.append(current_group)
            current_group = []
    if current_group:
        groups.append(current_group)
    groups = [group for group in groups if group]
    if len(groups) <= 1:
        return []

    raw_confidence = _read_confidence(raw)
    segments: list[TranscriptSegment] = []
    for index, group in enumerate(groups, start=1):
        text = _join_timed_word_texts([word.text for word in group])
        if not text:
            continue
        confidence_values = [word.confidence for word in group if word.confidence is not None]
        confidence = sum(confidence_values) / len(confidence_values) if confidence_values else raw_confidence
        start = max(0.0, group[0].start_time)
        end = max(start, group[-1].end_time)
        segments.append(
            TranscriptSegment(
                id=f"{str(_read_value(raw, 'id', 'segment_id') or 'wordseg')}_{index}",
                start_time=start,
                end_time=end,
                original_text=text,
                duration=max(0.0, end - start),
                confidence=confidence,
            )
        )
    return segments


def _timed_words_from_raw(raw: Any) -> list[_TimedWord]:
    raw_words = _read_value(raw, "words") or []
    words: list[_TimedWord] = []
    for item in raw_words:
        text = _read_text(item, "word", "text").strip()
        if not text:
            continue
        start = _read_float(item, "start_time", "start", "start_ms")
        end = _read_float(item, "end_time", "end", "end_ms")
        if _has_key_or_attr(item, "start_ms"):
            start /= 1000.0
        if _has_key_or_attr(item, "end_ms"):
            end /= 1000.0
        if end <= start:
            continue
        confidence = _read_word_confidence(item)
        words.append(_TimedWord(start_time=max(0.0, start), end_time=max(0.0, end), text=text, confidence=confidence))
    words.sort(key=lambda item: (item.start_time, item.end_time))
    return words


def _read_word_confidence(raw: Any) -> float | None:
    value = _read_value(raw, "probability", "confidence")
    return _normalize_confidence(value) if value is not None else None


def _word_ends_sentence(text: str) -> bool:
    return bool(str(text or "").strip().endswith((".", "!", "?", "。", "！", "？", "…")))


def _join_timed_word_texts(words: list[str]) -> str:
    tokens = [str(word or "") for word in words if str(word or "").strip()]
    if not tokens:
        return ""
    if all(
        re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", token) and not re.search(r"[A-Za-z0-9]", token)
        for token in tokens
    ) or any(token[:1].isspace() for token in tokens):
        text = "".join(tokens)
    else:
        text = " ".join(tokens)
    text = re.sub(r"\s+([,.;:!?，。！？、…])", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return _clean_asr_text(text)


def _merge_group(group: list[TranscriptSegment]) -> TranscriptSegment:
    start = min(item.start_time for item in group)
    end = max(item.end_time for item in group)
    confidences = [item.confidence for item in group if item.confidence is not None]
    confidence = sum(confidences) / len(confidences) if confidences else None
    return TranscriptSegment(
        id=group[0].id,
        start_time=start,
        end_time=end,
        original_text=" ".join(item.original_text for item in group if item.original_text).strip(),
        duration=max(0.0, end - start),
        confidence=confidence,
    )


def _split_text_evenly(text: str, piece_count: int) -> list[str]:
    cleaned = _clean_asr_text(text)
    if piece_count <= 1:
        return [cleaned]
    words = cleaned.split()
    if len(words) > 1:
        return [
            " ".join(
                words[round(len(words) * index / piece_count) : round(len(words) * (index + 1) / piece_count)]
            ).strip()
            for index in range(piece_count)
        ]
    if not cleaned:
        return [""] * piece_count
    return [
        cleaned[round(len(cleaned) * index / piece_count) : round(len(cleaned) * (index + 1) / piece_count)].strip()
        for index in range(piece_count)
    ]


def _clean_asr_text(text: str) -> str:
    value = str(text or "").replace("\ufeff", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _is_silence_text(text: str) -> bool:
    cleaned = _clean_asr_text(text)
    if not cleaned:
        return True
    lowered = cleaned.casefold().strip(" .,!?:;，。！？、…-—_()[]{}")
    if not lowered:
        return True
    silence_tokens = {
        "silence",
        "silent",
        "no speech",
        "music",
        "background music",
        "noise",
        "applause",
        "laughter",
        "breath",
        "âm nhạc",
        "im lặng",
    }
    return lowered in silence_tokens


def _read_value(raw: Any, *names: str) -> Any:
    for name in names:
        if isinstance(raw, dict) and name in raw:
            return raw.get(name)
        if hasattr(raw, name):
            return getattr(raw, name)
    return None


def _has_key_or_attr(raw: Any, name: str) -> bool:
    return (isinstance(raw, dict) and name in raw) or hasattr(raw, name)


def _read_float(raw: Any, *names: str) -> float:
    value = _read_value(raw, *names)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _read_text(raw: Any, *names: str) -> str:
    value = _read_value(raw, *names)
    return str(value or "")


def _read_confidence(raw: Any) -> float | None:
    confidence = _read_value(raw, "confidence")
    if confidence is not None:
        return _normalize_confidence(confidence)
    no_speech_prob = _read_value(raw, "no_speech_prob")
    if no_speech_prob is not None:
        try:
            return max(0.0, min(1.0, 1.0 - float(no_speech_prob)))
        except (TypeError, ValueError):
            return None
    avg_logprob = _read_value(raw, "avg_logprob")
    if avg_logprob is not None:
        try:
            return max(0.0, min(1.0, math.exp(float(avg_logprob))))
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def _normalize_confidence(value: Any) -> float | None:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if confidence > 1.0:
        confidence /= 100.0
    return max(0.0, min(1.0, confidence))


def _log_summary(result: AsrSegmentNormalizationResult, on_log: LogCallback | None) -> None:
    if not on_log:
        return
    on_log(
        "ASR chuẩn hóa: "
        f"nguồn={result.source_segment_count}, còn={result.segment_count}, "
        f"thoại={result.total_speech_duration:.2f}s, "
        f"loại={result.removed_count}, gộp={result.merged_count}, "
        f"tách={result.split_count}, confidence thấp={result.low_confidence_count}."
    )
    for warning in result.warnings:
        on_log(f"ASR cảnh báo: {warning}")
