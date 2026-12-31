from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

from app.core.models.errors import AppError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.segment_tts_pipeline import SegmentTtsOptions, SegmentTtsPipeline, SegmentTtsResult
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.tts_service import TtsService

logger = logging.getLogger(__name__)


class TtsPipeline:
    max_merge_inputs = 40

    def __init__(self, tts: TtsService, ffmpeg: FfmpegService, builder: FfmpegCommandBuilder):
        self.tts = tts
        self.ffmpeg = ffmpeg
        self.builder = builder

    def generate_timeline_dub(
        self,
        track: SubtitleTrack,
        output_dir: str,
        merged_output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        use_translation: bool = True,
        parallelism: int | None = None,
        reuse_cache: bool = True,
        batch_lines: int = 1,
        on_tts_progress: Callable[[int, int, float], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        tts_track = self._group_track_for_tts(track, use_translation=use_translation, batch_lines=batch_lines)
        logger.info(
            "TTS pipeline: source_segments=%s grouped_segments=%s reuse_cache=%s batch_lines=%s",
            len(track.segments),
            len(tts_track.segments),
            reuse_cache,
            batch_lines,
        )
        segment_paths = self.tts.synthesize_track(
            tts_track,
            output_dir,
            voice=voice,
            rate=rate,
            pitch=pitch,
            use_translation=use_translation,
            parallelism=parallelism,
            reuse_cache=reuse_cache,
            on_progress=on_tts_progress,
            should_cancel=should_cancel,
        )
        if should_cancel and should_cancel():
            raise AppError("Đã hủy tạo track lồng tiếng")
        self._log_audio_debug("tts_segment_first", segment_paths[0] if segment_paths else None)
        Path(merged_output_path).parent.mkdir(parents=True, exist_ok=True)
        self._merge_segments(
            segment_paths, [segment.start_ms for segment in tts_track.segments], merged_output_path, on_status
        )
        self._log_audio_debug("tts_merged", merged_output_path)
        return {
            "segments": segment_paths,
            "merged": merged_output_path,
            "tts_units": len(tts_track.segments),
            "source_segments": len(track.segments),
        }

    def generate_from_translated_segments_json(
        self,
        translated_segments_json: str,
        output_dir: str,
        *,
        full_voice_track_path: str | None = None,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        min_speed: float = 1.05,
        max_speed: float = 1.18,
        min_full_track_duration: float = 0.0,
        reuse_cache: bool = True,
        pad_short_audio: bool = True,
        smooth_timeline: bool = False,
        max_early_start_shift: float = 0.0,
        max_same_cluster_pause: float = 0.18,
        max_source_gap_to_smooth: float = 0.55,
        natural_overrun_ratio: float = 1.0,
        natural_overrun_seconds: float = 0.0,
        merge_short_adjacent_segments: bool = False,
        merge_max_gap: float = 0.18,
        merge_max_duration: float = 2.4,
        merge_max_chars: int = 90,
        merge_max_count: int = 3,
        merge_max_single_duration: float = 1.15,
        on_tts_progress: Callable[[int, int, float], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> SegmentTtsResult:
        return SegmentTtsPipeline(self.tts, self.ffmpeg, self.builder).generate_from_translated_json(
            translated_segments_json,
            output_dir,
            full_voice_track_path=full_voice_track_path,
            options=SegmentTtsOptions(
                voice=voice,
                rate=rate,
                pitch=pitch,
                min_speed=min_speed,
                max_speed=max_speed,
                min_full_track_duration=min_full_track_duration,
                reuse_cache=reuse_cache,
                pad_short_audio=pad_short_audio,
                smooth_timeline=smooth_timeline,
                max_early_start_shift=max_early_start_shift,
                max_same_cluster_pause=max_same_cluster_pause,
                max_source_gap_to_smooth=max_source_gap_to_smooth,
                natural_overrun_ratio=natural_overrun_ratio,
                natural_overrun_seconds=natural_overrun_seconds,
                merge_short_adjacent_segments=merge_short_adjacent_segments,
                merge_max_gap=merge_max_gap,
                merge_max_duration=merge_max_duration,
                merge_max_chars=merge_max_chars,
                merge_max_count=merge_max_count,
                merge_max_single_duration=merge_max_single_duration,
            ),
            on_log=on_status,
            on_progress=on_tts_progress,
            cancel_event=_CallableCancelAdapter(should_cancel),
        )

    def _group_track_for_tts(
        self,
        track: SubtitleTrack,
        *,
        use_translation: bool,
        batch_lines: int,
        max_gap_ms: int = 1200,
    ) -> SubtitleTrack:
        if batch_lines <= 1 or len(track.segments) <= 1:
            return track
        grouped: list[SubtitleSegment] = []
        current: list[SubtitleSegment] = []
        for segment in track.sorted_segments():
            if current:
                gap = segment.start_ms - current[-1].end_ms
                if len(current) >= batch_lines or gap > max_gap_ms:
                    grouped.append(self._segments_to_tts_unit(current, use_translation=use_translation))
                    current = []
            current.append(segment)
        if current:
            grouped.append(self._segments_to_tts_unit(current, use_translation=use_translation))
        return SubtitleTrack(language=track.language, name=track.name, segments=grouped, style=dict(track.style))

    def _segments_to_tts_unit(self, segments: list[SubtitleSegment], *, use_translation: bool) -> SubtitleSegment:
        text_parts = [
            segment.translation if use_translation and segment.translation else segment.text for segment in segments
        ]
        return SubtitleSegment(
            start_ms=segments[0].start_ms,
            end_ms=segments[-1].end_ms,
            text=" ".join(part.strip() for part in text_parts if part.strip()),
        )

    def _merge_segments(
        self,
        segment_paths: list[str],
        start_times_ms: list[int],
        merged_output_path: str,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        if len(segment_paths) <= self.max_merge_inputs:
            if on_status:
                on_status("Đang ghép audio lồng tiếng bằng ffmpeg")
            command = self.builder.build_merge_tts_segments(segment_paths, start_times_ms, merged_output_path)
            self.ffmpeg.run_command(command)
            self._validate_merged_duration(segment_paths, start_times_ms, merged_output_path)
            return

        merged_path = Path(merged_output_path)
        chunk_dir = merged_path.parent / "tts_mix_chunks"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        chunk_paths: list[str] = []
        chunk_start_times: list[int] = []

        for chunk_index, offset in enumerate(range(0, len(segment_paths), self.max_merge_inputs), start=1):
            chunk_segment_paths = segment_paths[offset : offset + self.max_merge_inputs]
            chunk_start_times_original = start_times_ms[offset : offset + self.max_merge_inputs]
            chunk_start = min(chunk_start_times_original)
            chunk_start_times_relative = [start_ms - chunk_start for start_ms in chunk_start_times_original]
            chunk_output = chunk_dir / f"tts_mix_{chunk_index:04}.wav"
            if on_status:
                on_status(f"Đang ghép lô audio {chunk_index}/{self._chunk_count(len(segment_paths))}")
            command = self.builder.build_merge_tts_segments(
                chunk_segment_paths,
                chunk_start_times_relative,
                str(chunk_output),
            )
            self.ffmpeg.run_command(command)
            self._log_audio_debug(f"tts_chunk_{chunk_index:04}", str(chunk_output))
            self._validate_merged_duration(chunk_segment_paths, chunk_start_times_relative, str(chunk_output))
            chunk_paths.append(str(chunk_output))
            chunk_start_times.append(chunk_start)

        if on_status:
            on_status("Đang ghép các lô audio thành file lồng tiếng")
        final_command = self.builder.build_merge_tts_segments(chunk_paths, chunk_start_times, merged_output_path)
        self.ffmpeg.run_command(final_command)
        self._validate_merged_duration(chunk_paths, chunk_start_times, merged_output_path)

    def _chunk_count(self, item_count: int) -> int:
        return (item_count + self.max_merge_inputs - 1) // self.max_merge_inputs

    def _log_audio_debug(self, label: str, path: str | None) -> None:
        if not path or not Path(path).exists():
            return
        try:
            details = self.ffmpeg.probe_audio_details(path, include_volume=False)
        except Exception as exc:
            logger.info("Audio debug %s: không đọc được %s (%s)", label, path, exc)
            return
        logger.info(
            "Audio debug %s: path=%s duration=%s sample_rate=%s channels=%s bitrate=%s mean_db=%s max_db=%s codec=%s",
            label,
            path,
            details.get("duration"),
            details.get("sample_rate"),
            details.get("channels"),
            details.get("bitrate"),
            details.get("mean_volume_db"),
            details.get("max_volume_db"),
            details.get("codec"),
        )

    def _validate_merged_duration(
        self,
        segment_paths: list[str],
        start_times_ms: list[int],
        merged_output_path: str,
    ) -> None:
        probe_duration = getattr(self.ffmpeg, "probe_duration", None)
        if not callable(probe_duration) or not segment_paths:
            return
        output_duration = probe_duration(merged_output_path)
        if output_duration is None or output_duration <= 0:
            raise AppError(f"Không đọc được duration dub sau khi ghép: {merged_output_path}")

        max_start_seconds = max(max(0, int(value or 0)) for value in start_times_ms) / 1000
        if output_duration + 0.25 < max_start_seconds:
            raise AppError(
                f"Dub bị ngắn hơn timeline: duration={output_duration:.3f}s "
                f"last_start={max_start_seconds:.3f}s file={merged_output_path}"
            )

        expected_end = 0.0
        known_segment_durations = 0
        for path, start_ms in zip(segment_paths, start_times_ms, strict=False):
            duration = probe_duration(path)
            if duration is None or duration <= 0:
                continue
            known_segment_durations += 1
            expected_end = max(expected_end, max(0, int(start_ms or 0)) / 1000 + float(duration))
        if not known_segment_durations or expected_end <= 0:
            logger.info("Bỏ qua validate duration chi tiết cho dub vì thiếu duration segment.")
            return

        tolerance = max(0.35, expected_end * 0.01)
        if output_duration + tolerance < expected_end:
            raise AppError(
                f"Dub bị lệch/ngắn sau khi ghép: duration={output_duration:.3f}s "
                f"expected={expected_end:.3f}s tolerance={tolerance:.3f}s file={merged_output_path}"
            )
        if output_duration > expected_end + max(2.0, expected_end * 0.10):
            logger.warning(
                "Dub dài hơn timeline đáng kể: duration=%.3fs expected=%.3fs file=%s",
                output_duration,
                expected_end,
                merged_output_path,
            )


class _CallableCancelAdapter:
    def __init__(self, should_cancel: Callable[[], bool] | None):
        self.should_cancel = should_cancel

    def is_set(self) -> bool:
        return bool(self.should_cancel and self.should_cancel())

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        if timeout is not None and timeout <= 0:
            return self.is_set()

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.is_set():
                return True
            if deadline is None:
                time.sleep(0.05)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self.is_set()
            time.sleep(min(0.05, remaining))
