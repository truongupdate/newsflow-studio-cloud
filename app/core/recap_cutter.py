from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event
from typing import Any

from app.core.subtitle import SubtitleDocument, SubtitleLine, ms_to_srt_time, srt_time_to_ms
from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider

logger = logging.getLogger("ai_video_factory.recap_cutter")
RECAP_FFMPEG_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "ffmpeg_recap_cutter.log"


@dataclass(slots=True)
class TranscriptChunk:
    index: int
    start_ms: int
    end_ms: int
    text: str
    line_indexes: list[int]
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RecapSegment:
    start_ms: int
    end_ms: int
    reason: str
    text: str = ""
    importance: int = 50
    enabled: bool = True
    source: str = "ai"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["start_time"] = ms_to_srt_time(self.start_ms)
        payload["end_time"] = ms_to_srt_time(self.end_ms)
        return payload


@dataclass(slots=True)
class RecapAiResult:
    hook: str = ""
    cta: str = ""
    script: str = ""
    chunk_summaries: list[TranscriptChunk] | None = None
    segments: list[RecapSegment] | None = None
    raw_response: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hook": self.hook,
            "cta": self.cta,
            "script": self.script,
            "chunks": [chunk.to_dict() for chunk in self.chunk_summaries or []],
            "segments": [segment.to_dict() for segment in self.segments or []],
            "raw_response": self.raw_response,
        }


class RecapCutter:
    def __init__(self, provider: AiProviderBase | None = None, ffmpeg_path: str = "ffmpeg"):
        self.provider = provider or LocalMockProvider()
        self.ffmpeg_path = ffmpeg_path

    def document_to_transcript(self, document: SubtitleDocument) -> str:
        rows: list[str] = []
        for line in document.lines:
            text = (line.translation or line.text).replace("\n", " ").strip()
            if text:
                rows.append(f"[{ms_to_srt_time(line.start_ms)} --> {ms_to_srt_time(line.end_ms)}] {text}")
        return "\n".join(rows)

    def chunk_document(
        self,
        document: SubtitleDocument,
        *,
        chunk_minutes: int = 5,
        min_minutes: int = 3,
        max_minutes: int = 10,
    ) -> list[TranscriptChunk]:
        if not document.lines:
            return []
        chunk_ms = max(min_minutes * 60_000, min(max_minutes * 60_000, int(chunk_minutes) * 60_000))
        chunks: list[TranscriptChunk] = []
        current: list[SubtitleLine] = []
        chunk_start = document.lines[0].start_ms
        for line in document.lines:
            if current and line.start_ms - chunk_start >= chunk_ms:
                chunks.append(self._make_chunk(len(chunks) + 1, current))
                current = []
                chunk_start = line.start_ms
            current.append(line)
        if current:
            chunks.append(self._make_chunk(len(chunks) + 1, current))
        return chunks

    def summarize_chunks(
        self,
        chunks: list[TranscriptChunk],
        *,
        mode: str = "Review phim",
        include_cta: bool = True,
        target_minutes: int = 4,
        on_log: Callable[[str], None] | None = None,
    ) -> RecapAiResult:
        if not chunks:
            return RecapAiResult(script="", chunk_summaries=[], segments=[])
        if isinstance(self.provider, LocalMockProvider):
            summaries = [
                TranscriptChunk(
                    index=chunk.index,
                    start_ms=chunk.start_ms,
                    end_ms=chunk.end_ms,
                    text=chunk.text,
                    line_indexes=chunk.line_indexes,
                    summary=_first_sentences(chunk.text, 4),
                )
                for chunk in chunks
            ]
            result = self._heuristic_result(summaries)
            result.chunk_summaries = summaries
            result.raw_response = "local heuristic recap"
            if on_log:
                on_log("Local heuristic: tạo recap thô từ transcript vì chưa dùng AI provider thật.")
            return result
        summaries: list[TranscriptChunk] = []
        for chunk in chunks:
            if on_log:
                on_log(
                    f"Gửi AI chunk {chunk.index}/{len(chunks)} ({ms_to_srt_time(chunk.start_ms)} -> {ms_to_srt_time(chunk.end_ms)})"
                )
            response = self.provider.generate(
                AiRequest(
                    system=_recap_system_prompt(),
                    prompt=_chunk_prompt(chunk, mode),
                    temperature=0.35,
                    max_tokens=1800,
                )
            )
            summary = _extract_summary_text(response.text)
            summaries.append(
                TranscriptChunk(
                    index=chunk.index,
                    start_ms=chunk.start_ms,
                    end_ms=chunk.end_ms,
                    text=chunk.text,
                    line_indexes=chunk.line_indexes,
                    summary=summary,
                )
            )
            if on_log:
                on_log(f"Đã nhận tóm tắt chunk {chunk.index}: {summary[:160]}")

        final_prompt = _final_recap_prompt(summaries, mode, include_cta=include_cta, target_minutes=target_minutes)
        if on_log:
            on_log("Gửi AI tạo hook, script voice-over và danh sách cảnh nên giữ.")
        response = self.provider.generate(
            AiRequest(
                system=_recap_system_prompt(),
                prompt=final_prompt,
                temperature=0.45,
                max_tokens=_final_max_tokens(target_minutes),
            )
        )
        result = self.parse_ai_result(response.text, fallback_chunks=summaries)
        result.chunk_summaries = summaries
        result.raw_response = response.text
        if on_log:
            on_log(f"Đã nhận kết quả AI: {len(result.segments or [])} segment, script {len(result.script)} ký tự.")
        return result

    def parse_ai_result(self, text: str, *, fallback_chunks: list[TranscriptChunk] | None = None) -> RecapAiResult:
        payload = _extract_json(text)
        if not payload:
            return self._heuristic_result(fallback_chunks or [], raw=text)
        chunks = fallback_chunks or []
        segments: list[RecapSegment] = []
        for item in payload.get("segments") or payload.get("keep_segments") or []:
            if not isinstance(item, dict):
                continue
            try:
                start_ms = _time_to_ms(item.get("start_time") or item.get("start") or item.get("start_ms") or 0)
                end_ms = _time_to_ms(item.get("end_time") or item.get("end") or item.get("end_ms") or 0)
            except ValueError:
                continue
            if end_ms <= start_ms:
                continue
            segments.append(
                RecapSegment(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=str(item.get("content") or item.get("scene") or item.get("text") or "").strip(),
                    reason=str(item.get("reason") or item.get("why") or "AI đề xuất giữ cảnh này.").strip(),
                    importance=max(0, min(100, int(float(item.get("importance") or item.get("score") or 70)))),
                    enabled=bool(item.get("enabled", True)),
                    source="ai",
                )
            )
        if not segments and chunks:
            segments = self.propose_segments_from_chunks(chunks)
        script = str(payload.get("script") or payload.get("voice_over") or payload.get("voiceover") or "").strip()
        hook = str(payload.get("hook") or "").strip()
        cta = str(payload.get("cta") or "").strip()
        if not script:
            script = _script_from_payload_or_chunks(payload, chunks)
        return RecapAiResult(
            hook=hook, cta=cta, script=script, chunk_summaries=chunks, segments=segments, raw_response=text
        )

    def propose_segments(
        self,
        document: SubtitleDocument,
        *,
        max_segments: int = 20,
        preset: str = "Giữ đoạn quan trọng",
        duration_seconds: float = 0.0,
    ) -> list[RecapSegment]:
        chunks = self.chunk_document(document, chunk_minutes=5)
        if preset == "Giữ X giây, bỏ Y giây":
            return self.keep_skip_segments(duration_seconds, keep_seconds=12, skip_seconds=24)
        return self.propose_segments_from_chunks(chunks, max_segments=max_segments, preset=preset)

    def propose_segments_from_chunks(
        self,
        chunks: list[TranscriptChunk],
        *,
        max_segments: int = 20,
        preset: str = "Giữ đoạn quan trọng",
    ) -> list[RecapSegment]:
        if not chunks:
            return []
        segments: list[RecapSegment] = []
        for chunk in chunks:
            duration = chunk.end_ms - chunk.start_ms
            segment_len = max(8000, min(45_000, duration // 3 if duration else 15_000))
            start = chunk.start_ms
            if preset == "Giữ cảnh hành động":
                start = min(chunk.end_ms - 1000, chunk.start_ms + max(0, duration // 3))
            elif preset == "Giữ cảnh đẹp":
                start = min(chunk.end_ms - 1000, chunk.start_ms + max(0, duration // 2 - segment_len // 2))
            end = min(chunk.end_ms, start + segment_len)
            segments.append(
                RecapSegment(
                    start_ms=max(0, start),
                    end_ms=max(end, start + 1000),
                    text=_first_sentences(chunk.text, 1),
                    reason=f"{preset}: đại diện cho nội dung đoạn {chunk.index}.",
                    importance=70,
                    source="preset",
                )
            )
            if len(segments) >= max_segments:
                break
        return segments

    def fit_segments_to_target(
        self,
        segments: list[RecapSegment],
        chunks: list[TranscriptChunk],
        *,
        duration_seconds: float = 0.0,
        target_minutes: int = 10,
        mode: str = "Review phim",
        max_segments: int = 45,
    ) -> list[RecapSegment]:
        """Normalize AI/preset segments into a usable recap length while preserving story order."""
        duration_ms = _media_duration_ms(duration_seconds, chunks)
        target_ms = max(60_000, int(target_minutes) * 60_000)
        lower_ms = int(target_ms * 0.72)
        upper_ms = int(target_ms * 1.25)
        max_segments = max(1, int(max_segments or recommended_segment_count(target_minutes, mode)))

        fallback = _balanced_segments_from_chunks(
            chunks,
            target_minutes=target_minutes,
            mode=mode,
            max_segments=max(max_segments, recommended_segment_count(target_minutes, mode)),
        )
        candidates = _dedupe_segments(
            [
                *_sanitize_segments(segments, duration_ms=duration_ms, mode=mode),
                *_sanitize_segments(fallback, duration_ms=duration_ms, mode=mode),
            ]
        )
        if not candidates:
            return []

        selected: list[RecapSegment] = []
        for segment in sorted(candidates, key=lambda item: (item.start_ms, -item.importance)):
            segment_duration = segment.end_ms - segment.start_ms
            if len(selected) >= max_segments:
                break
            if _segments_total_ms(selected) + segment_duration > upper_ms and _segments_total_ms(selected) >= lower_ms:
                continue
            selected.append(segment)
            if _segments_total_ms(selected) >= target_ms and len(selected) >= min(
                max_segments, max(6, recommended_segment_count(target_minutes, mode) // 2)
            ):
                break

        if _segments_total_ms(selected) > upper_ms:
            selected = _trim_segments_by_score(selected, upper_ms, max_segments)

        if _segments_total_ms(selected) < lower_ms:
            existing = selected[:]
            for segment in sorted(candidates, key=lambda item: (-_segment_rank(item), item.start_ms)):
                if len(existing) >= max_segments or _segments_total_ms(existing) >= lower_ms:
                    break
                if _overlaps_any(segment, existing):
                    continue
                existing.append(segment)
            selected = sorted(existing, key=lambda item: item.start_ms)

        return sorted(selected[:max_segments], key=lambda item: item.start_ms)

    def keep_skip_segments(
        self, duration_seconds: float, *, keep_seconds: int = 12, skip_seconds: int = 24
    ) -> list[RecapSegment]:
        duration_ms = int(max(0.0, duration_seconds) * 1000)
        keep_ms = max(1000, keep_seconds * 1000)
        skip_ms = max(0, skip_seconds * 1000)
        segments: list[RecapSegment] = []
        start = 0
        while start < duration_ms:
            end = min(duration_ms, start + keep_ms)
            segments.append(
                RecapSegment(
                    start,
                    end,
                    reason=f"Giữ {keep_seconds}s, bỏ {skip_seconds}s.",
                    text="Đoạn giữ theo nhịp preset.",
                    importance=45,
                    source="keep_skip",
                )
            )
            start = end + skip_ms
        return segments

    def cut_and_merge(
        self,
        input_video: str,
        output_path: str,
        segments: list[RecapSegment],
        *,
        work_dir: str,
        copy_first: bool = True,
        encoder: str = "libx264",
        crf: int = 22,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
        cut_only: bool = False,
    ) -> dict[str, Any]:
        enabled = [segment for segment in segments if segment.enabled and segment.end_ms > segment.start_ms]
        if not enabled:
            raise RuntimeError("Chưa có segment bật để cắt video.")
        source = Path(input_video)
        if not source.exists():
            raise FileNotFoundError(f"Không tìm thấy video đầu vào: {input_video}")
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        if on_log:
            on_log(f"Cắt {len(enabled)} segment từ video thật: {input_video}")

        segment_paths: list[Path] = []
        if copy_first:
            try:
                segment_paths = self._cut_segments(
                    input_video, enabled, work, copy=True, cancel_event=cancel_event, on_log=on_log
                )
                if not cut_only:
                    self._concat_segments(segment_paths, output_path, cancel_event=cancel_event, on_log=on_log)
                return {
                    "output_path": output_path,
                    "segment_paths": [str(path) for path in segment_paths],
                    "mode": "copy",
                }
            except Exception as exc:
                if on_log:
                    on_log(f"Concat/cut copy không thành công, chuyển sang re-encode: {exc}")

        segment_paths = self._cut_segments(
            input_video,
            enabled,
            work,
            copy=False,
            encoder=encoder,
            crf=crf,
            cancel_event=cancel_event,
            on_log=on_log,
        )
        if not cut_only:
            self._concat_segments(segment_paths, output_path, cancel_event=cancel_event, on_log=on_log)
        return {
            "output_path": output_path if not cut_only else "",
            "segment_paths": [str(path) for path in segment_paths],
            "mode": "reencode",
        }

    def _cut_segments(
        self,
        input_video: str,
        segments: list[RecapSegment],
        work_dir: Path,
        *,
        copy: bool,
        encoder: str = "libx264",
        crf: int = 22,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> list[Path]:
        paths: list[Path] = []
        mode = "copy" if copy else "reencode"
        for index, segment in enumerate(segments, start=1):
            out = work_dir / f"segment_{index:04d}_{mode}.mp4"
            duration = max(0.1, (segment.end_ms - segment.start_ms) / 1000.0)
            args = [
                self.ffmpeg_path,
                "-y",
                "-hide_banner",
                "-ss",
                f"{segment.start_ms / 1000.0:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                input_video,
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
            ]
            if copy:
                args.extend(["-c", "copy", "-avoid_negative_ts", "make_zero"])
            else:
                args.extend(
                    [
                        "-c:v",
                        encoder,
                        "-preset",
                        "veryfast",
                        "-crf",
                        str(crf),
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-pix_fmt",
                        "yuv420p",
                    ]
                )
            args.extend(["-reset_timestamps", "1", str(out)])
            if on_log:
                on_log(
                    f"Cắt segment {index}/{len(segments)}: {ms_to_srt_time(segment.start_ms)} -> {ms_to_srt_time(segment.end_ms)}"
                )
            self._run_ffmpeg(args, cancel_event=cancel_event, on_log=on_log)
            if not out.exists() or out.stat().st_size <= 0:
                raise RuntimeError(f"FFmpeg không tạo segment: {out}")
            paths.append(out)
        return paths

    def _concat_segments(
        self,
        segment_paths: list[Path],
        output_path: str,
        *,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        if not segment_paths:
            raise RuntimeError("Không có segment để ghép.")
        concat_list = Path(output_path).with_suffix(".concat.txt")
        concat_lines = []
        for path in segment_paths:
            normalized = str(path.resolve()).replace("\\", "/")
            concat_lines.append(f"file '{normalized}'")
        concat_list.write_text("\n".join(concat_lines), encoding="utf-8")
        args = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            output_path,
        ]
        if on_log:
            on_log(f"Ghép {len(segment_paths)} segment thành MP4 recap.")
        self._run_ffmpeg(args, cancel_event=cancel_event, on_log=on_log)
        target = Path(output_path)
        if not target.exists() or target.stat().st_size <= 0:
            raise RuntimeError(f"FFmpeg không tạo video recap: {output_path}")

    def _make_chunk(self, index: int, lines: list[SubtitleLine]) -> TranscriptChunk:
        text = "\n".join(
            f"[{ms_to_srt_time(line.start_ms)} --> {ms_to_srt_time(line.end_ms)}] {(line.translation or line.text).replace(chr(10), ' ').strip()}"
            for line in lines
        )
        return TranscriptChunk(
            index=index,
            start_ms=lines[0].start_ms,
            end_ms=lines[-1].end_ms,
            text=text,
            line_indexes=[line.index for line in lines],
        )

    def _heuristic_result(self, chunks: list[TranscriptChunk], *, raw: str = "") -> RecapAiResult:
        hook = "Ngay từ đầu, câu chuyện đã đặt nhân vật vào một tình huống khiến mọi lựa chọn phía sau đều trở nên đáng chú ý."
        script_parts = [hook]
        for chunk in chunks:
            script_parts.append(chunk.summary or _first_sentences(chunk.text, 2))
        script = "\n\n".join(part for part in script_parts if part)
        return RecapAiResult(
            hook=hook,
            cta="Nếu muốn xem tiếp phần phân tích, hãy lưu video này lại.",
            script=script,
            chunk_summaries=chunks,
            segments=self.propose_segments_from_chunks(chunks),
            raw_response=raw,
        )

    def _run_ffmpeg(
        self,
        args: list[str],
        *,
        cancel_event: Event | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        logger.info("Run recap FFmpeg: %s", subprocess.list2cmdline(args))
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stderr is not None
        stderr_lines: list[str] = []
        for line in process.stderr:
            if cancel_event and cancel_event.is_set():
                process.terminate()
                raise RuntimeError("Đã hủy cắt recap.")
            clean = line.rstrip()
            stderr_lines.append(clean)
            if on_log and _should_emit_ffmpeg_line(clean):
                on_log(f"FFmpeg: {clean}")
        stdout = process.stdout.read() if process.stdout is not None else ""
        return_code = process.wait()
        _write_recap_ffmpeg_log(args, stdout, "\n".join(stderr_lines), return_code)
        if return_code != 0:
            raise RuntimeError("\n".join(stderr_lines[-30:]) or f"FFmpeg recap lỗi mã {return_code}")


def recommended_recap_minutes(duration_seconds: float, mode: str = "Review phim") -> int:
    source_minutes = max(0.0, float(duration_seconds or 0.0) / 60.0)
    if source_minutes <= 0:
        return 10 if _is_movie_review_mode(mode) else 6

    if _is_no_dialogue_mode(mode):
        if source_minutes >= 90:
            return _clamp_int(round(source_minutes * 0.055), 5, 12)
        if source_minutes >= 30:
            return _clamp_int(round(source_minutes * 0.08), 3, 8)
        return _clamp_int(round(source_minutes * 0.18), 2, 5)

    if _is_movie_review_mode(mode):
        if source_minutes >= 90:
            return _clamp_int(round(source_minutes * 0.10), 10, 20)
        if source_minutes >= 45:
            return _clamp_int(round(source_minutes * 0.13), 8, 14)
        if source_minutes >= 20:
            return _clamp_int(round(source_minutes * 0.18), 5, 10)
        return _clamp_int(round(source_minutes * 0.25), 2, 6)

    if source_minutes >= 90:
        return _clamp_int(round(source_minutes * 0.08), 7, 18)
    if source_minutes >= 30:
        return _clamp_int(round(source_minutes * 0.12), 4, 12)
    return _clamp_int(round(source_minutes * 0.22), 2, 6)


def recommended_segment_count(target_minutes: int, mode: str = "Review phim") -> int:
    minutes = max(1, int(target_minutes or 1))
    if _is_no_dialogue_mode(mode):
        density = 4.5
    elif _is_movie_review_mode(mode):
        density = 4.0
    else:
        density = 3.2
    return _clamp_int(round(minutes * density), 8, 90)


def _recap_system_prompt() -> str:
    return (
        "Bạn là biên tập viên video recap chuyên nghiệp. Luôn tạo nội dung biến đổi, có bình luận và mạch kể rõ. "
        "Không chép nguyên văn transcript, không bịa sự kiện ngoài transcript, không làm lẫn nhân vật. "
        "Trả lời đúng yêu cầu định dạng JSON khi được yêu cầu."
    )


def _chunk_prompt(chunk: TranscriptChunk, mode: str) -> str:
    return (
        f"Tóm tắt đoạn transcript sau cho chế độ '{mode}'.\n"
        f"{_mode_guidance(mode)}\n"
        "Giữ đúng thứ tự sự kiện, ghi rõ nhân vật/hành động/nguyên nhân-kết quả và các twist nếu có.\n"
        'Trả về JSON: {"summary":"...", "key_moments":[{"start_time":"HH:MM:SS,mmm", '
        '"end_time":"HH:MM:SS,mmm", "content":"...", "reason":"...", "importance":0-100}]}.\n'
        f"Chunk {chunk.index}: {ms_to_srt_time(chunk.start_ms)} -> {ms_to_srt_time(chunk.end_ms)}\n"
        f"{chunk.text[:14000]}"
    )


def _final_recap_prompt(chunks: list[TranscriptChunk], mode: str, *, include_cta: bool, target_minutes: int) -> str:
    summaries = "\n".join(
        f"Chunk {chunk.index} [{ms_to_srt_time(chunk.start_ms)} -> {ms_to_srt_time(chunk.end_ms)}]: {chunk.summary or _first_sentences(chunk.text, 2)}"
        for chunk in chunks
    )
    cta_text = "Có CTA cuối video." if include_cta else "Không thêm CTA cuối video."
    target_text = _target_range_text(target_minutes)
    return (
        f"Từ các tóm tắt chunk, hãy tạo recap cho chế độ '{mode}', độ dài voice-over {target_text}. {cta_text}\n"
        f"{_mode_guidance(mode)}\n"
        "Script phải kể lại mạch chính theo thứ tự thời gian, có bình luận/nhận xét riêng, dùng xưng hô ổn định, không bỏ qua nguyên nhân-kết quả quan trọng.\n"
        "Trả về JSON hợp lệ, không markdown, theo schema:\n"
        "{\n"
        '  "hook": "hook mở đầu",\n'
        '  "script": "kịch bản voice-over tiếng Việt, tự nhiên, có bình luận",\n'
        '  "cta": "CTA cuối video hoặc rỗng",\n'
        '  "segments": [\n'
        '    {"start_time":"HH:MM:SS,mmm", "end_time":"HH:MM:SS,mmm", "content":"nội dung cảnh", "reason":"lý do giữ", "importance":0-100}\n'
        "  ]\n"
        "}\n"
        f"{_clip_selection_guidance(mode)}\n"
        f"{summaries[:18000]}"
    )


def _mode_guidance(mode: str) -> str:
    lower = str(mode or "").casefold()
    if _is_movie_review_mode(mode):
        return (
            "Chế độ review phim/anime: ưu tiên cốt truyện chính, động cơ nhân vật, bước ngoặt, cao trào và kết. "
            "Giọng kể là review/tóm tắt có nhận xét, không chỉ dịch phụ đề từng câu."
        )
    if "giáo dục" in lower or "giao duc" in lower:
        return "Chế độ giáo dục: ưu tiên khái niệm, ví dụ, kết luận thực tế và cách giải thích dễ hiểu."
    if "lịch sử" in lower or "lich su" in lower or "chiến tranh" in lower or "chien tranh" in lower:
        return "Chế độ lịch sử/chiến tranh: giữ mốc thời gian, nhân vật, bối cảnh, nguyên nhân và hệ quả."
    if _is_no_dialogue_mode(mode):
        return "Chế độ video không thoại: dựa vào mô tả cảnh/scene, chọn cảnh có chuyển động và hình ảnh rõ, script không được giả vờ có lời thoại."
    return "Chế độ video dài: ưu tiên ý chính, các đoạn có thông tin mới, ví dụ rõ và kết luận đáng giữ."


def _target_range_text(target_minutes: int) -> str:
    minutes = max(1, int(target_minutes or 1))
    low = max(1, round(minutes * 0.8))
    high = max(low, round(minutes * 1.25))
    if high == low:
        return f"khoảng {minutes} phút"
    return f"khoảng {low}-{high} phút, không cần đúng cứng {minutes} phút nếu nội dung cần dài/ngắn hơn"


def _clip_selection_guidance(mode: str) -> str:
    if _is_movie_review_mode(mode):
        return (
            "Danh sách cảnh nên giữ phải phủ đủ mở đầu, thiết lập xung đột, các nút thắt chính, cao trào và kết. "
            "Mỗi cảnh nên dài vừa đủ để người xem hiểu diễn biến, tránh chỉ lấy toàn cảnh ngẫu nhiên."
        )
    return "Danh sách cảnh nên giữ phải ưu tiên đoạn có biến cố, bước ngoặt, giải thích quan trọng, hành động hoặc hình ảnh mạnh."


def _extract_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            raw = raw[start : end + 1]
    try:
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else {}
    except json.JSONDecodeError:
        return {}


def _extract_summary_text(text: str) -> str:
    payload = _extract_json(text)
    if payload:
        summary = str(payload.get("summary") or payload.get("text") or "").strip()
        moments = payload.get("key_moments") or []
        if moments:
            extra = "; ".join(str(item.get("content") or "") for item in moments if isinstance(item, dict))
            summary = f"{summary}\nĐiểm đáng giữ: {extra}".strip()
        if summary:
            return summary
    return _first_sentences(text, 4)


def _script_from_payload_or_chunks(payload: dict[str, Any], chunks: list[TranscriptChunk]) -> str:
    parts: list[str] = []
    if payload.get("hook"):
        parts.append(str(payload["hook"]).strip())
    for item in payload.get("chunks") or []:
        if isinstance(item, dict):
            text = str(item.get("voice_over") or item.get("summary") or "").strip()
            if text:
                parts.append(text)
    if payload.get("cta"):
        parts.append(str(payload["cta"]).strip())
    if not parts:
        parts = [chunk.summary or _first_sentences(chunk.text, 2) for chunk in chunks]
    return "\n\n".join(part for part in parts if part)


def _time_to_ms(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value * 1000 if value < 100000 else value)
    text = str(value or "0").strip()
    if not text:
        return 0
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        number = float(text)
        return int(number * 1000 if number < 100000 else number)
    return srt_time_to_ms(text)


def _first_sentences(text: str, count: int = 2) -> str:
    clean = re.sub(r"\[[^\]]+\]", "", text or "")
    clean = " ".join(clean.split())
    if not clean:
        return ""
    sentences = re.split(r"(?<=[.!?。！？])\s+", clean)
    return " ".join(sentences[:count]).strip() or clean[:500]


def _balanced_segments_from_chunks(
    chunks: list[TranscriptChunk],
    *,
    target_minutes: int,
    mode: str,
    max_segments: int,
) -> list[RecapSegment]:
    if not chunks:
        return []
    selected_chunks = _sample_evenly(chunks, max_segments)
    target_ms = max(60_000, int(target_minutes or 1) * 60_000)
    segment_len = _clamp_int(round(target_ms / max(1, len(selected_chunks))), 10_000, _segment_cap_ms(mode))
    segments: list[RecapSegment] = []
    for chunk in selected_chunks:
        duration = max(1000, chunk.end_ms - chunk.start_ms)
        if _is_no_dialogue_mode(mode):
            start = chunk.start_ms + max(0, duration // 2 - segment_len // 2)
        elif _is_movie_review_mode(mode):
            start = chunk.start_ms + min(30_000, max(0, duration // 8))
        else:
            start = chunk.start_ms + min(20_000, max(0, duration // 6))
        start = max(chunk.start_ms, min(start, max(chunk.start_ms, chunk.end_ms - 1000)))
        end = min(chunk.end_ms, start + segment_len)
        if end - start < min(3000, duration):
            start = max(chunk.start_ms, chunk.end_ms - segment_len)
            end = chunk.end_ms
        segments.append(
            RecapSegment(
                start_ms=max(0, start),
                end_ms=max(start + 1000, end),
                text=_first_sentences(chunk.summary or chunk.text, 1),
                reason=f"Tự bù cảnh để giữ mạch nội dung đoạn {chunk.index}.",
                importance=62,
                source="adaptive",
            )
        )
    return segments


def _sanitize_segments(segments: list[RecapSegment], *, duration_ms: int, mode: str) -> list[RecapSegment]:
    clean: list[RecapSegment] = []
    cap_ms = _segment_cap_ms(mode)
    for segment in segments:
        if not segment.enabled:
            continue
        start_ms = max(0, int(segment.start_ms))
        end_ms = max(start_ms, int(segment.end_ms))
        if duration_ms > 0:
            start_ms = min(start_ms, max(0, duration_ms - 1000))
            end_ms = min(end_ms, duration_ms)
        if end_ms - start_ms < 1000:
            continue
        if end_ms - start_ms > cap_ms:
            end_ms = start_ms + cap_ms
            if duration_ms > 0:
                end_ms = min(end_ms, duration_ms)
        clean.append(
            RecapSegment(
                start_ms=start_ms,
                end_ms=end_ms,
                reason=segment.reason,
                text=segment.text,
                importance=max(0, min(100, int(segment.importance))),
                enabled=True,
                source=segment.source,
            )
        )
    return clean


def _dedupe_segments(segments: list[RecapSegment]) -> list[RecapSegment]:
    chosen: list[RecapSegment] = []
    for segment in sorted(segments, key=lambda item: (-_segment_rank(item), item.start_ms)):
        if _overlaps_any(segment, chosen):
            continue
        chosen.append(segment)
    return sorted(chosen, key=lambda item: item.start_ms)


def _trim_segments_by_score(segments: list[RecapSegment], upper_ms: int, max_segments: int) -> list[RecapSegment]:
    selected: list[RecapSegment] = []
    for segment in sorted(segments, key=lambda item: (-_segment_rank(item), item.start_ms)):
        if len(selected) >= max_segments:
            break
        if _segments_total_ms(selected) + (segment.end_ms - segment.start_ms) <= upper_ms or not selected:
            selected.append(segment)
    return sorted(selected, key=lambda item: item.start_ms)


def _segments_total_ms(segments: list[RecapSegment]) -> int:
    return sum(max(0, segment.end_ms - segment.start_ms) for segment in segments)


def _overlaps_any(segment: RecapSegment, segments: list[RecapSegment]) -> bool:
    return any(_segments_overlap(segment, item) for item in segments)


def _segments_overlap(left: RecapSegment, right: RecapSegment) -> bool:
    overlap = min(left.end_ms, right.end_ms) - max(left.start_ms, right.start_ms)
    if overlap <= 0:
        return False
    shorter = max(1, min(left.end_ms - left.start_ms, right.end_ms - right.start_ms))
    return overlap >= max(1500, int(shorter * 0.45))


def _segment_rank(segment: RecapSegment) -> int:
    source_bonus = {"ai": 14, "adaptive": 6, "preset": 4, "scene": 3, "keep_skip": 0}.get(segment.source, 0)
    return max(0, min(100, int(segment.importance))) + source_bonus


def _sample_evenly(chunks: list[TranscriptChunk], max_count: int) -> list[TranscriptChunk]:
    max_count = max(1, int(max_count or 1))
    if len(chunks) <= max_count:
        return chunks
    step = (len(chunks) - 1) / max(1, max_count - 1)
    indexes = sorted({round(index * step) for index in range(max_count)})
    return [chunks[index] for index in indexes if 0 <= index < len(chunks)]


def _media_duration_ms(duration_seconds: float, chunks: list[TranscriptChunk]) -> int:
    if duration_seconds and duration_seconds > 0:
        return int(duration_seconds * 1000)
    if chunks:
        return max(chunk.end_ms for chunk in chunks)
    return 0


def _segment_cap_ms(mode: str) -> int:
    if _is_no_dialogue_mode(mode):
        return 35_000
    if _is_movie_review_mode(mode):
        return 55_000
    return 45_000


def _final_max_tokens(target_minutes: int) -> int:
    return _clamp_int(int(target_minutes or 1) * 700, 4096, 12000)


def _is_movie_review_mode(mode: str) -> bool:
    lower = str(mode or "").casefold()
    return "review phim" in lower or "review anime" in lower or "phim" in lower or "anime" in lower


def _is_no_dialogue_mode(mode: str) -> bool:
    lower = str(mode or "").casefold()
    return "không thoại" in lower or "khong thoai" in lower or "no dialogue" in lower


def _clamp_int(value: int | float, minimum: int, maximum: int) -> int:
    return int(max(minimum, min(maximum, int(round(value)))))


def _should_emit_ffmpeg_line(line: str) -> bool:
    lower = line.lower()
    return "duration:" in lower or "time=" in lower or "error" in lower or "invalid" in lower or "frame=" in lower


def _write_recap_ffmpeg_log(command: list[str], stdout: str, stderr: str, return_code: int) -> None:
    RECAP_FFMPEG_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with RECAP_FFMPEG_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "=" * 88 + "\n")
        handle.write(f"Command: {subprocess.list2cmdline(command)}\n")
        handle.write(f"Return code: {return_code}\n")
        if stdout.strip():
            handle.write("\n[stdout]\n")
            handle.write(stdout.rstrip() + "\n")
        if stderr.strip():
            handle.write("\n[stderr]\n")
            handle.write(stderr.rstrip() + "\n")
