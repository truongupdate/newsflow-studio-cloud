from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

from app.core.models.errors import AppError
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.tts_service import TtsService
from app.core.tts_text_utils import build_atempo_filter_chain as _build_atempo_filter_chain


# Fade vao/ra rat ngan (~18ms) o hai dau moi doan speech de chong click/pop khi
# ghep cac doan lien ke tren timeline. Du ngan de tai nguoi nghe khong cam thay
# bi "vuot am", nhung du de loai bo tieng tach o diem noi.
_SEGMENT_DECLICK_FADE = 0.018

# Phien ban chuoi filter xu ly doan speech. Tang gia tri nay moi khi doi cach xu ly
# (vd: bo loudnorm tung doan, them declick fade) de file *_natural.wav cache cu duoc
# tao lai, KHONG dung lai ket qua da bake bang chuoi filter cu. Chi gan vao suffix cua
# file da xu ly (final), KHONG gan vao file raw nen khong buoc synth lai TTS.
_SEGMENT_PROCESS_VERSION = "p4"

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[int, int, float], None]


@dataclass(slots=True)
class SegmentTtsOptions:
    voice: str = ""
    rate: str = "+12%"
    pitch: str = "+4Hz"
    min_speed: float = 1.05
    max_speed: float = 1.18
    duration_tolerance: float = 0.08
    audio_bitrate: str = "192k"
    min_full_track_duration: float = 0.0
    reuse_cache: bool = True
    pad_short_audio: bool = True
    smooth_timeline: bool = False
    max_early_start_shift: float = 0.0
    max_same_cluster_pause: float = 0.18
    max_source_gap_to_smooth: float = 0.55
    natural_overrun_ratio: float = 1.0
    natural_overrun_seconds: float = 0.0
    merge_short_adjacent_segments: bool = False
    merge_max_gap: float = 0.18
    merge_max_duration: float = 2.4
    merge_max_chars: int = 90
    merge_max_count: int = 3
    merge_max_single_duration: float = 1.15

    def normalized(self) -> SegmentTtsOptions:
        min_speed = max(0.9, min(2.0, float(self.min_speed or 1.05)))
        max_speed = max(min_speed, min(2.0, float(self.max_speed or 1.18)))
        return SegmentTtsOptions(
            voice=str(self.voice or ""),
            rate=str(self.rate or "+12%"),
            pitch=str(self.pitch or "+4Hz"),
            min_speed=min_speed,
            max_speed=max_speed,
            duration_tolerance=max(0.0, min(1.0, float(self.duration_tolerance or 0.08))),
            audio_bitrate=str(self.audio_bitrate or "192k"),
            min_full_track_duration=max(0.0, min(24 * 60 * 60.0, float(self.min_full_track_duration or 0.0))),
            reuse_cache=bool(self.reuse_cache),
            pad_short_audio=bool(self.pad_short_audio),
            smooth_timeline=bool(self.smooth_timeline),
            max_early_start_shift=max(0.0, min(3.0, float(self.max_early_start_shift or 0.0))),
            max_same_cluster_pause=max(0.0, min(1.5, float(self.max_same_cluster_pause or 0.18))),
            max_source_gap_to_smooth=max(0.0, min(3.0, float(self.max_source_gap_to_smooth or 0.55))),
            natural_overrun_ratio=max(1.0, min(2.0, float(self.natural_overrun_ratio or 1.0))),
            natural_overrun_seconds=max(0.0, min(3.0, float(self.natural_overrun_seconds or 0.0))),
            merge_short_adjacent_segments=bool(self.merge_short_adjacent_segments),
            merge_max_gap=max(0.0, min(1.5, float(self.merge_max_gap or 0.18))),
            merge_max_duration=max(0.5, min(6.0, float(self.merge_max_duration or 2.4))),
            merge_max_chars=max(12, min(220, int(self.merge_max_chars or 90))),
            merge_max_count=max(2, min(6, int(self.merge_max_count or 3))),
            merge_max_single_duration=max(0.2, min(3.0, float(self.merge_max_single_duration or 1.15))),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


@dataclass(slots=True)
class VoiceSourceSegment:
    id: str
    start_time: float
    end_time: float
    text: str
    duration: float
    status: str = "ok"
    error: str = ""


@dataclass(slots=True)
class VoiceTimelineEntry:
    id: str
    start_time: float
    end_time: float
    duration: float
    text: str
    status: str
    raw_audio_path: str = ""
    audio_path: str = ""
    source_start_time: float = 0.0
    source_end_time: float = 0.0
    raw_duration: float = 0.0
    final_duration: float = 0.0
    speed_factor: float = 1.0
    error: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "start_time": round(float(self.start_time), 3),
            "end_time": round(float(self.end_time), 3),
            "duration": round(float(self.duration), 3),
            "text": self.text,
            "status": self.status,
            "raw_audio_path": self.raw_audio_path,
            "audio_path": self.audio_path,
            "source_start_time": round(float(self.source_start_time or self.start_time), 3),
            "source_end_time": round(float(self.source_end_time or self.end_time), 3),
            "raw_duration": round(float(self.raw_duration), 3),
            "final_duration": round(float(self.final_duration), 3),
            "speed_factor": round(float(self.speed_factor), 4),
        }
        if self.error:
            data["error"] = self.error
        if self.warnings:
            data["warnings"] = list(self.warnings)
        return data


@dataclass(slots=True)
class SegmentTtsResult:
    input_json: str
    voice_segments_dir: str
    voice_timeline_json: str
    full_voice_track: str
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    options: SegmentTtsOptions = field(default_factory=SegmentTtsOptions)
    segment_count: int = 0
    success_count: int = 0
    failed_count: int = 0
    long_count: int = 0
    warnings: list[str] = field(default_factory=list)
    entries: list[VoiceTimelineEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_json": self.input_json,
            "generated_at": self.generated_at,
            "voice_segments_dir": self.voice_segments_dir,
            "voice_timeline_json": self.voice_timeline_json,
            "full_voice_track": self.full_voice_track,
            "options": self.options.to_dict(),
            "summary": {
                "segment_count": self.segment_count,
                "success_count": self.success_count,
                "failed_count": self.failed_count,
                "long_count": self.long_count,
            },
            "warnings": list(self.warnings),
            "segments": [entry.to_dict() for entry in self.entries],
        }


class SegmentTtsPipeline:
    max_merge_inputs = 40

    def __init__(self, tts: TtsService, ffmpeg: FfmpegService, builder: FfmpegCommandBuilder):
        self.tts = tts
        self.ffmpeg = ffmpeg
        self.builder = builder

    def generate_from_translated_json(
        self,
        translated_segments_json: str | Path,
        output_dir: str | Path,
        *,
        full_voice_track_path: str | Path | None = None,
        options: SegmentTtsOptions | None = None,
        on_log: LogCallback | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_event: Event | None = None,
    ) -> SegmentTtsResult:
        opts = (options or SegmentTtsOptions()).normalized()
        source_json = Path(translated_segments_json)
        segments = load_voice_source_segments(source_json)
        original_segment_count = len(segments)
        if opts.merge_short_adjacent_segments:
            segments = _merge_short_adjacent_voice_segments(segments, opts)
            if len(segments) < original_segment_count:
                _log(
                    on_log,
                    f"TTS segment: gop {original_segment_count} -> {len(segments)} doan ngan sat nhau de giam so lan synth/merge.",
                )
        root = Path(output_dir)
        voice_dir = root / "voice_segments"
        voice_dir.mkdir(parents=True, exist_ok=True)
        full_track = Path(full_voice_track_path) if full_voice_track_path else root / "full_voice_track.wav"
        timeline_json = root / "voice_timeline.json"
        started = time.monotonic()
        result = SegmentTtsResult(
            input_json=str(source_json),
            voice_segments_dir=str(voice_dir),
            voice_timeline_json=str(timeline_json),
            full_voice_track=str(full_track),
            options=opts,
            segment_count=len(segments),
        )
        workers = max(1, min(len(segments), int(getattr(self.tts, "provider_parallelism_limit", 1) or 1)))
        if on_progress:
            on_progress(0, len(segments), 0.0)
        _log(on_log, f"TTS segment: tạo {len(segments)} đoạn với {workers} luồng.")

        def _commit_entry(entry: VoiceTimelineEntry) -> None:
            result.entries.append(entry)
            if entry.status == "ok":
                result.success_count += 1
            else:
                result.failed_count += 1
            if any("quá dài" in warning.lower() for warning in entry.warnings):
                result.long_count += 1
            result.warnings.extend(f"{entry.id}: {warning}" for warning in entry.warnings)

        max_process_durations = _segment_max_process_durations(segments, opts)

        if workers == 1:
            for index, segment in enumerate(segments, start=1):
                _check_cancel(cancel_event)
                entry = self._generate_one_segment(
                    segment,
                    voice_dir,
                    opts,
                    max_process_duration=max_process_durations[index - 1],
                    on_log=on_log,
                    cancel_event=cancel_event,
                )
                _commit_entry(entry)
                if on_progress:
                    on_progress(index, len(segments), time.monotonic() - started)
        else:
            ordered_entries: list[VoiceTimelineEntry | None] = [None] * len(segments)
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(
                        self._generate_one_segment,
                        segment,
                        voice_dir,
                        opts,
                        max_process_duration=max_process_durations[index],
                        on_log=on_log,
                        cancel_event=cancel_event,
                    ): index
                    for index, segment in enumerate(segments)
                }
                completed = 0
                for future in as_completed(futures):
                    _check_cancel(cancel_event)
                    index = futures[future]
                    ordered_entries[index] = future.result()
                    completed += 1  # noqa: SIM113 - completion-order counter, not the submit index
                    if on_progress:
                        on_progress(completed, len(segments), time.monotonic() - started)
            for entry in ordered_entries:
                if entry is not None:
                    _commit_entry(entry)

        self._smooth_entries_timeline(result.entries, opts)
        self._merge_full_track(result.entries, full_track, voice_dir, opts, on_log=on_log, cancel_event=cancel_event)
        save_voice_timeline(result, timeline_json)
        _log(
            on_log,
            "TTS segment: "
            f"thành công={result.success_count}, lỗi={result.failed_count}, quá dài={result.long_count}, "
            f"full={full_track}",
        )
        return result

    def _generate_one_segment(
        self,
        segment: VoiceSourceSegment,
        voice_dir: Path,
        options: SegmentTtsOptions,
        *,
        max_process_duration: float,
        on_log: LogCallback | None,
        cancel_event: Event | None,
    ) -> VoiceTimelineEntry:
        safe_id = _safe_file_stem(segment.id)
        entry = VoiceTimelineEntry(
            id=segment.id,
            start_time=segment.start_time,
            end_time=segment.end_time,
            duration=segment.duration,
            text=segment.text,
            status="ok",
            source_start_time=segment.start_time,
            source_end_time=segment.end_time,
        )
        if segment.status != "ok":
            entry.status = "failed"
            entry.error = segment.error or f"Translated segment status={segment.status}"
            _log(on_log, f"TTS segment {segment.id}: bỏ qua vì bản dịch lỗi: {entry.error}")
            return entry
        if not segment.text.strip():
            entry.status = "failed"
            entry.error = "Không có translated_text để tạo voice."
            _log(on_log, f"TTS segment {segment.id}: {entry.error}")
            return entry
        if segment.duration <= 0:
            entry.status = "failed"
            entry.error = "Duration segment không hợp lệ."
            _log(on_log, f"TTS segment {segment.id}: {entry.error}")
            return entry

        cache_suffix = (
            _segment_audio_cache_suffix(segment.text, options)
            if (not options.pad_short_audio or options.smooth_timeline)
            else ""
        )
        raw_path = voice_dir / f"{safe_id}{cache_suffix}_raw.{self.tts.file_extension}"
        final_suffix = (
            f"{cache_suffix}_{_SEGMENT_PROCESS_VERSION}_natural"
            if cache_suffix
            else (f"_{_SEGMENT_PROCESS_VERSION}_natural" if (not options.pad_short_audio or options.smooth_timeline) else "")
        )
        final_path = voice_dir / f"{safe_id}{final_suffix}.wav"
        entry.raw_audio_path = str(raw_path)
        entry.audio_path = str(final_path)
        try:
            if not (options.reuse_cache and _valid_cached_file(final_path)):
                if not (options.reuse_cache and _valid_cached_file(raw_path)):
                    self.tts.synthesize_text(
                        segment.text.replace("\n", " "),
                        str(raw_path),
                        voice=options.voice,
                        rate=options.rate,
                        pitch=options.pitch,
                    )
                raw_duration = self.ffmpeg.probe_duration(str(raw_path)) or 0.0
                entry.raw_duration = raw_duration
                speed = self._speed_for_segment(raw_duration, segment.duration, options, entry.warnings)
                entry.speed_factor = speed
                trim_duration = self._trim_duration_for_segment(
                    raw_duration,
                    segment.duration,
                    speed,
                    options,
                    max_process_duration=max_process_duration,
                )
                command = self._build_process_segment_command(
                    str(raw_path),
                    str(final_path),
                    target_duration=segment.duration,
                    trim_duration=trim_duration,
                    speed_factor=speed,
                    pad_short_audio=options.pad_short_audio,
                    duration_tolerance=options.duration_tolerance,
                    raw_duration=raw_duration,
                )
                self.ffmpeg.run_command(command, cancel_event=cancel_event)
            final_duration = self.ffmpeg.probe_duration(str(final_path)) or segment.duration
            entry.final_duration = final_duration
            allowed_final_duration = max(float(segment.duration or 0.0), float(max_process_duration or 0.0))
            if final_duration > allowed_final_duration + options.duration_tolerance:
                entry.warnings.append(f"Audio sau xử lý vẫn quá dài: {final_duration:.2f}s > {segment.duration:.2f}s.")
            _log(
                on_log,
                f"TTS segment {segment.id}: thành công {segment.start_time:.2f}-{segment.end_time:.2f}s -> {final_path}",
            )
        except Exception as exc:
            entry.status = "failed"
            entry.error = str(exc)
            _log(on_log, f"TTS segment {segment.id}: thất bại: {exc}")
        return entry

    def _speed_for_segment(
        self,
        raw_duration: float,
        target_duration: float,
        options: SegmentTtsOptions,
        warnings: list[str],
    ) -> float:
        if raw_duration <= target_duration + options.duration_tolerance:
            return 1.0
        required = raw_duration / max(target_duration, 0.01)
        # Improvement A: adaptive speed-up — allow up to 1.35x for segments
        # exceeding slot by ≤35%, and up to 1.50x for extreme cases, instead of
        # hard-capping at the configured max_speed (typically 1.18x). This
        # significantly reduces "quá dài" warnings and avoids DRAFT localization
        # gate caused by TTS alignment issues.
        # Only apply adaptive boost when max_speed > 1.0; a max_speed of 1.0
        # means the user explicitly prefers natural overrun/trim over speed-up.
        adaptive_max = options.max_speed
        if options.max_speed > 1.0:
            overshoot_ratio = required / max(options.max_speed, 1.0)
            if overshoot_ratio > 1.0:
                # Segment needs more than configured max_speed. Allow progressive
                # boost: up to +0.17 beyond max_speed for moderate overshoot,
                # up to +0.32 for severe overshoot. Keeps voice natural while
                # fitting the slot.
                if overshoot_ratio <= 1.15:
                    adaptive_max = min(2.0, options.max_speed + 0.17)
                elif overshoot_ratio <= 1.35:
                    adaptive_max = min(2.0, options.max_speed + 0.25)
                else:
                    adaptive_max = min(2.0, options.max_speed + 0.32)
        speed = min(max(required, options.min_speed), adaptive_max)
        if required > adaptive_max:
            warnings.append(
                f"Audio TTS quá dài: {raw_duration:.2f}s/{target_duration:.2f}s, "
                f"chỉ tăng tốc tối đa {adaptive_max:.2f}x (adaptive); sẽ ưu tiên khoảng trống timeline trước khi trim."
            )
        elif speed > options.max_speed:
            warnings.append(
                f"Audio TTS dài hơn duration: {raw_duration:.2f}s/{target_duration:.2f}s, "
                f"tăng tốc adaptive {speed:.2f}x (vượt max_speed cấu hình {options.max_speed:.2f}x)."
            )
        else:
            warnings.append(
                f"Audio TTS dài hơn duration: {raw_duration:.2f}s/{target_duration:.2f}s, đã tăng tốc {speed:.2f}x."
            )
        return round(speed, 6)

    def _build_process_segment_command(
        self,
        input_audio: str,
        output_audio: str,
        *,
        target_duration: float,
        trim_duration: float,
        speed_factor: float,
        pad_short_audio: bool,
        duration_tolerance: float,
        raw_duration: float,
    ) -> list[str]:
        filters = [
            "[0:a]aresample=48000:async=1:first_pts=0",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
            "asetpts=PTS-STARTPTS",
        ]
        if pad_short_audio:
            filters.extend(
                [
                    # Chi cat khoang lang dau + cuoi (de-pad), GIU LAI cac khoang nghi tu nhien
                    # ben trong cau. Natural timing bo buoc nay vi silenceremove co the
                    # cat nham am TTS ngan/nhỏ, lam cau dang noi bi cut.
                    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-45dB",
                    "areverse",
                    "silenceremove=start_periods=1:start_duration=0.12:start_threshold=-45dB",
                    "areverse",
                ]
            )
        if speed_factor > 1.0001:
            filters.append(_build_atempo_filter_chain(speed_factor))
        # Declick: fade vao/ra ~18ms o hai dau moi doan speech de ghep lien ke khong
        # bi click/pop. Fade ngan lam muot diem noi ma tai nguoi nghe khong nhan ra.
        # Fade duoi cuoi speech dung thu thuat areverse de khong can biet truoc do dai.
        filters.append(f"afade=t=in:st=0:d={_SEGMENT_DECLICK_FADE:.3f}")
        filters.append("areverse")
        filters.append(f"afade=t=in:st=0:d={_SEGMENT_DECLICK_FADE:.3f}")
        filters.append("areverse")
        # KHONG loudnorm/limiter o tung doan: loudnorm 1-pass thich nghi theo noi dung
        # tung clip nen am luong nhay giua cac doan (pumping) -> nghe giat cuc. Chuan hoa
        # am luong duoc lam DUY NHAT 1 lan tren full track o build_merge_tts_segments.
        filters.extend(
            [
                "aresample=48000:async=0",
                "aformat=sample_fmts=fltp:channel_layouts=stereo",
            ]
        )
        target = max(target_duration, 0.01)
        should_force_target_duration = pad_short_audio or trim_duration > 0.0
        if should_force_target_duration:
            if pad_short_audio:
                filters.append(f"apad=whole_dur={target:.3f}")
            filters.append(f"atrim=0:{max(trim_duration or target, 0.01):.3f}")
        filters.append("asetpts=PTS-STARTPTS[aout]")
        return [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            input_audio,
            "-filter_complex",
            ",".join(filters),
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s16le",
            output_audio,
        ]

    def _trim_duration_for_segment(
        self,
        raw_duration: float,
        target_duration: float,
        speed_factor: float,
        options: SegmentTtsOptions,
        *,
        max_process_duration: float = 0.0,
    ) -> float:
        if options.pad_short_audio:
            return max(target_duration, 0.01)
        processed_duration = raw_duration / max(0.01, float(speed_factor or 1.0))
        if processed_duration <= target_duration + options.duration_tolerance:
            return 0.0
        timeline_allowed = max(target_duration, float(max_process_duration or 0.0))
        if (
            options.natural_overrun_ratio <= 1.0
            and options.natural_overrun_seconds <= 0.0
            and timeline_allowed <= target_duration
        ):
            return max(target_duration, 0.01)
        allowed = min(
            max(target_duration, target_duration * max(1.0, float(options.natural_overrun_ratio or 1.0))),
            max(target_duration, target_duration + max(0.0, float(options.natural_overrun_seconds or 0.0))),
        )
        allowed = max(target_duration, allowed, timeline_allowed)
        if processed_duration <= allowed + options.duration_tolerance:
            return 0.0
        return max(target_duration, allowed)

    def _smooth_entries_timeline(self, entries: list[VoiceTimelineEntry], options: SegmentTtsOptions) -> None:
        if not options.smooth_timeline:
            return
        previous: VoiceTimelineEntry | None = None
        for entry in entries:
            if entry.status != "ok" or not entry.audio_path or entry.final_duration <= 0:
                continue
            if previous is None:
                previous = entry
                continue
            source_gap = max(
                0.0,
                float(entry.source_start_time or entry.start_time)
                - float(previous.source_end_time or previous.end_time),
            )
            if source_gap > options.max_source_gap_to_smooth:
                previous = entry
                continue
            previous_audio_end = float(previous.start_time) + max(0.0, float(previous.final_duration))
            desired_pause = max(0.0, float(options.max_same_cluster_pause or 0.0))
            current_start = float(entry.start_time)
            desired_start = max(
                previous_audio_end + desired_pause,
                float(entry.source_start_time or current_start) - max(0.0, float(options.max_early_start_shift or 0.0)),
            )
            if desired_start < current_start:
                entry.start_time = round(desired_start, 3)
                entry.warnings.append(
                    f"Timeline smoothing: dich som {current_start - desired_start:.2f}s de giam khoang dung giua hai cau."
                )
            previous = entry

    def _merge_full_track(
        self,
        entries: list[VoiceTimelineEntry],
        full_track: Path,
        voice_dir: Path,
        options: SegmentTtsOptions,
        *,
        on_log: LogCallback | None,
        cancel_event: Event | None,
    ) -> None:
        full_track.parent.mkdir(parents=True, exist_ok=True)
        timeline_end = max((entry.end_time for entry in entries), default=0.0)
        total_duration = max(timeline_end, float(options.min_full_track_duration or 0.0))
        if total_duration > timeline_end + 0.001:
            _log(
                on_log,
                f"TTS segment: keo full voice track toi {total_duration:.2f}s de khop duration video.",
            )
        successful = [entry for entry in entries if entry.status == "ok" and entry.audio_path]
        mix_paths: list[str] = []
        start_times_ms: list[int] = []
        if total_duration > 0:
            silence_path = voice_dir / "_timeline_silence.wav"
            self.ffmpeg.run_command(
                self._build_silence_command(str(silence_path), total_duration),
                cancel_event=cancel_event,
            )
            mix_paths.append(str(silence_path))
            start_times_ms.append(0)
        for entry in successful:
            mix_paths.append(entry.audio_path)
            start_times_ms.append(int(round(entry.start_time * 1000)))
        if not mix_paths:
            raise AppError("Không có voice segment hợp lệ để ghép full_voice_track.")

        merge_target = full_track
        final_convert_target: Path | None = None
        if full_track.suffix.lower() not in {"", ".wav"}:
            merge_target = full_track.with_suffix(".mix.wav")
            final_convert_target = full_track
        self._merge_segments(mix_paths, start_times_ms, str(merge_target), on_log=on_log, cancel_event=cancel_event)
        if final_convert_target is not None:
            self.ffmpeg.run_command(
                [
                    self.ffmpeg.ffmpeg_path,
                    "-y",
                    "-hide_banner",
                    "-i",
                    str(merge_target),
                    "-c:a",
                    "aac",
                    "-b:a",
                    options.audio_bitrate,
                    str(final_convert_target),
                ],
                cancel_event=cancel_event,
            )

    def _merge_segments(
        self,
        segment_paths: list[str],
        start_times_ms: list[int],
        output_path: str,
        *,
        on_log: LogCallback | None,
        cancel_event: Event | None,
    ) -> None:
        if len(segment_paths) <= self.max_merge_inputs:
            _log(on_log, f"TTS segment: ghép {len(segment_paths)} file vào timeline.")
            self.ffmpeg.run_command(
                self.builder.build_merge_tts_segments(segment_paths, start_times_ms, output_path),
                cancel_event=cancel_event,
            )
            return
        output = Path(output_path)
        chunk_dir = output.parent / "voice_mix_chunks"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        chunk_paths: list[str] = []
        chunk_starts: list[int] = []
        for chunk_index, offset in enumerate(range(0, len(segment_paths), self.max_merge_inputs), start=1):
            chunk_segment_paths = segment_paths[offset : offset + self.max_merge_inputs]
            chunk_start_original = start_times_ms[offset : offset + self.max_merge_inputs]
            chunk_start = min(chunk_start_original)
            chunk_output = chunk_dir / f"voice_mix_{chunk_index:04}.wav"
            self.ffmpeg.run_command(
                self.builder.build_merge_tts_segments(
                    chunk_segment_paths,
                    [value - chunk_start for value in chunk_start_original],
                    str(chunk_output),
                ),
                cancel_event=cancel_event,
            )
            chunk_paths.append(str(chunk_output))
            chunk_starts.append(chunk_start)
        self.ffmpeg.run_command(
            self.builder.build_merge_tts_segments(chunk_paths, chunk_starts, output_path),
            cancel_event=cancel_event,
        )

    def _build_silence_command(self, output_audio: str, duration: float) -> list[str]:
        return [
            self.ffmpeg.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{max(duration, 0.01):.3f}",
            "-c:a",
            "pcm_s16le",
            output_audio,
        ]


def load_voice_source_segments(path: str | Path) -> list[VoiceSourceSegment]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw_segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(raw_segments, list):
        raise ValueError("translated_segments.json thiếu mảng segments")
    segments: list[VoiceSourceSegment] = []
    for index, item in enumerate(raw_segments, start=1):
        if not isinstance(item, dict):
            continue
        start = _safe_float(item.get("start_time"), 0.0)
        end = _safe_float(item.get("end_time"), start)
        duration = _safe_float(item.get("duration"), max(0.0, end - start))
        if end <= start and duration > 0:
            end = start + duration
        text = _clean_segment_text(
            item.get("spoken_vi") or item.get("translated_text") or item.get("subtitle_vi") or item.get("full_vi") or ""
        )
        segments.append(
            VoiceSourceSegment(
                id=str(item.get("id") or f"seg_{index:04d}"),
                start_time=max(0.0, start),
                end_time=max(start, end),
                text=text,
                duration=max(0.0, duration or (end - start)),
                status=str(item.get("status") or "ok"),
                error=str(item.get("error") or ""),
            )
        )
    return segments


def _merge_short_adjacent_voice_segments(
    segments: list[VoiceSourceSegment], options: SegmentTtsOptions
) -> list[VoiceSourceSegment]:
    if len(segments) <= 1:
        return list(segments)
    opts = options.normalized()
    merged: list[VoiceSourceSegment] = []
    group: list[VoiceSourceSegment] = []

    def flush() -> None:
        nonlocal group
        if group:
            merged.append(_voice_segment_group_to_unit(group))
            group = []

    for segment in sorted(segments, key=lambda item: (item.start_time, item.end_time)):
        if not _voice_segment_can_enter_merge_group(segment, opts):
            flush()
            merged.append(segment)
            continue
        if not group:
            group = [segment]
            continue
        candidate_group = [*group, segment]
        if _voice_segments_can_merge(candidate_group, opts):
            group.append(segment)
            continue
        flush()
        group = [segment]
    flush()
    return merged


def _segment_max_process_durations(
    segments: list[VoiceSourceSegment], options: SegmentTtsOptions
) -> list[float]:
    opts = options.normalized()
    if not segments:
        return []
    if opts.pad_short_audio:
        return [max(0.01, float(segment.duration or 0.0)) for segment in segments]
    max_durations: list[float] = []
    ordered = list(segments)
    for index, segment in enumerate(ordered):
        target = max(0.01, float(segment.duration or 0.0))
        timeline_limit = target
        next_start = 0.0
        if index + 1 < len(ordered):
            next_start = max(0.0, float(ordered[index + 1].start_time or 0.0))
        elif opts.min_full_track_duration > float(segment.end_time or 0.0):
            next_start = float(opts.min_full_track_duration)
        if next_start > float(segment.start_time or 0.0):
            safety_pause = 0.04
            available = max(target, next_start - float(segment.start_time or 0.0) - safety_pause)
            timeline_limit = min(available, target + 1.2)
        max_durations.append(max(target, timeline_limit))
    return max_durations


def _voice_segment_can_enter_merge_group(segment: VoiceSourceSegment, options: SegmentTtsOptions) -> bool:
    if segment.status != "ok":
        return False
    if not segment.text.strip():
        return False
    return float(segment.duration or 0.0) <= options.merge_max_single_duration


def _voice_segments_can_merge(group: list[VoiceSourceSegment], options: SegmentTtsOptions) -> bool:
    if len(group) > options.merge_max_count:
        return False
    start = min(item.start_time for item in group)
    end = max(item.end_time for item in group)
    if end - start > options.merge_max_duration:
        return False
    text = " ".join(item.text.strip() for item in group if item.text.strip())
    if len(text) > options.merge_max_chars:
        return False
    ordered = sorted(group, key=lambda item: (item.start_time, item.end_time))
    for left, right in zip(ordered, ordered[1:], strict=False):
        gap = float(right.start_time) - float(left.end_time)
        if gap < -0.05 or gap > options.merge_max_gap:
            return False
    return True


def _voice_segment_group_to_unit(group: list[VoiceSourceSegment]) -> VoiceSourceSegment:
    if len(group) == 1:
        return group[0]
    ordered = sorted(group, key=lambda item: (item.start_time, item.end_time))
    start = min(item.start_time for item in ordered)
    end = max(item.end_time for item in ordered)
    return VoiceSourceSegment(
        id=f"{ordered[0].id}_{ordered[-1].id}",
        start_time=start,
        end_time=end,
        text=" ".join(item.text.strip() for item in ordered if item.text.strip()),
        duration=max(0.0, end - start),
        status="ok",
    )


def save_voice_timeline(result: SegmentTtsResult, path: str | Path) -> str:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(output)


def _valid_cached_file(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 44


def _safe_file_stem(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    return cleaned.strip("._") or "segment"


def _segment_audio_cache_suffix(text: str, options: SegmentTtsOptions) -> str:
    payload = {
        "text": _clean_segment_text(text),
        "voice": str(options.voice or ""),
        "rate": str(options.rate or ""),
        "pitch": str(options.pitch or ""),
        "pad_short_audio": bool(options.pad_short_audio),
    }
    digest = hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:10]
    return f"_{digest}"


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clean_segment_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _check_cancel(cancel_event: Event | None) -> None:
    if cancel_event and cancel_event.is_set():
        raise AppError("Đã hủy tạo voice segment")


def _log(on_log: LogCallback | None, message: str) -> None:
    if on_log:
        on_log(message)
