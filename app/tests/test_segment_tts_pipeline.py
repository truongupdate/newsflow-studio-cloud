from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from app.core.pipelines.tts_pipeline import TtsPipeline
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.segment_tts_pipeline import (
    SegmentTtsOptions,
    SegmentTtsPipeline,
    _build_atempo_filter_chain,
    load_voice_source_segments,
)
from app.core.services.tts_service import TtsService


class FakeTtsService(TtsService):
    file_extension = "wav"

    def __init__(self, durations: list[float], duration_map: dict[str, float]):
        self.durations = list(durations)
        self.duration_map = duration_map
        self.calls: list[tuple[str, str]] = []

    def synthesize_text(
        self, text: str, output_path: str, *, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz"
    ) -> str:
        del voice, rate, pitch
        self.calls.append((text, output_path))
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"RIFF" + b"0" * 256)
        self.duration_map[output_path] = self.durations.pop(0)
        return output_path


class ParallelFakeTtsService(TtsService):
    file_extension = "wav"
    provider_parallelism_limit = 4

    def __init__(self, duration_map: dict[str, float]):
        self.duration_map = duration_map
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0

    def synthesize_text(
        self, text: str, output_path: str, *, voice: str = "", rate: str = "+0%", pitch: str = "+0Hz"
    ) -> str:
        del text, voice, rate, pitch
        with self._lock:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        time.sleep(0.03)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"RIFF" + b"2" * 256)
        self.duration_map[output_path] = 0.35
        with self._lock:
            self._active -= 1
        return output_path


class FakeFfmpegService:
    ffmpeg_path = "ffmpeg-test"

    def __init__(self, durations: dict[str, float]):
        self.durations = durations
        self.commands: list[list[str]] = []

    def probe_duration(self, path: str) -> float | None:
        return self.durations.get(path)

    def run_command(self, args: list[str], **kwargs):
        del kwargs
        self.commands.append(args)
        output = args[-1]
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_bytes(b"RIFF" + b"1" * 256)
        command_text = " ".join(args)
        if "anullsrc" in command_text and "-t" in args:
            self.durations[output] = float(args[args.index("-t") + 1])
        elif "atrim=0:" in command_text:
            match = re.search(r"atrim=0:([0-9.]+)", command_text)
            trim_duration = float(match.group(1)) if match else 1.0
            if "apad=whole_dur" in command_text:
                self.durations[output] = trim_duration
            else:
                input_path = args[args.index("-i") + 1]
                self.durations[output] = min(float(self.durations.get(input_path, trim_duration)), trim_duration)
        elif "amix=inputs=" in command_text:
            input_paths = [args[index + 1] for index, value in enumerate(args) if value == "-i"]
            delays = [int(value) for value in re.findall(r"adelay=(\d+)\|", command_text)]
            self.durations[output] = max(
                (delay / 1000.0) + float(self.durations.get(path, 0.0))
                for path, delay in zip(input_paths, delays, strict=False)
            )
        elif "-filter_complex" in args:
            input_path = args[args.index("-i") + 1]
            self.durations[output] = float(self.durations.get(input_path, 0.0))
        elif "-c:a aac" in command_text:
            input_path = args[args.index("-i") + 1]
            self.durations[output] = self.durations.get(input_path, 0.0)
        return 0


def _write_translated_json(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.0,
                        "duration": 1.0,
                        "translated_text": "đoạn dài",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 1.5,
                        "end_time": 2.5,
                        "duration": 1.0,
                        "translated_text": "đoạn ngắn",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0003",
                        "start_time": 2.7,
                        "end_time": 3.2,
                        "duration": 0.5,
                        "translated_text": "",
                        "status": "failed",
                        "error": "dịch lỗi",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_segment_tts_pipeline_creates_segment_files_timeline_and_full_track(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    _write_translated_json(translated_json)
    durations: dict[str, float] = {}
    tts = FakeTtsService([2.0, 0.45], durations)
    ffmpeg = FakeFfmpegService(durations)
    logs: list[str] = []

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "tts_out",
        options=SegmentTtsOptions(max_speed=1.18, reuse_cache=False),
        on_log=logs.append,
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert result.success_count == 2
    assert result.failed_count == 1
    assert result.long_count == 1
    assert len(tts.calls) == 2
    assert Path(result.full_voice_track).exists()
    assert Path(result.voice_segments_dir, "seg_0001.wav").exists()
    assert timeline["summary"]["success_count"] == 2
    assert timeline["segments"][0]["speed_factor"] == 1.5
    assert timeline["segments"][0]["final_duration"] == 1.0
    assert timeline["segments"][2]["status"] == "failed"
    assert "atempo=1.500000" in command_text
    assert "silenceremove=start_periods=1" in command_text
    assert "apad=whole_dur=1.000" in command_text
    assert "atrim=0:1.000" in command_text
    assert durations[result.full_voice_track] == 3.2
    assert any("quá dài" in warning for warning in result.warnings)
    assert any("thành công" in line for line in logs)


def test_segment_tts_pipeline_natural_timing_does_not_pad_short_audio_and_smooths_nearby_starts(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 2.0,
                        "duration": 2.0,
                        "translated_text": "cau mot",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 2.35,
                        "end_time": 3.35,
                        "duration": 1.0,
                        "translated_text": "cau hai",
                        "status": "ok",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([0.55, 0.45], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "natural_out",
        options=SegmentTtsOptions(
            pad_short_audio=False,
            smooth_timeline=True,
            max_early_start_shift=0.75,
            max_same_cluster_pause=0.18,
            reuse_cache=False,
        ),
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert "apad=whole_dur=2.000" not in command_text
    assert timeline["segments"][0]["final_duration"] == 0.55
    assert timeline["segments"][1]["source_start_time"] == 2.35
    assert timeline["segments"][1]["start_time"] == 1.6
    assert timeline["segments"][1]["start_time"] >= timeline["segments"][1]["source_start_time"] - 0.75


def test_segment_tts_pipeline_natural_timing_allows_small_audio_overrun_instead_of_hard_trim(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.0,
                        "duration": 1.0,
                        "translated_text": "cau hoi day du",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([1.5], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "natural_overrun",
        options=SegmentTtsOptions(
            min_speed=1.0,
            max_speed=1.0,
            pad_short_audio=False,
            natural_overrun_ratio=1.25,
            natural_overrun_seconds=0.4,
            reuse_cache=False,
        ),
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert "atrim=0:1.250" in command_text
    assert timeline["segments"][0]["final_duration"] == 1.25


def test_segment_tts_pipeline_uses_next_gap_before_trimming_long_speech(tmp_path):
    translated_json = tmp_path / "translated_gap_overrun.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 0.6,
                        "duration": 0.6,
                        "translated_text": "cau dai",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 1.5,
                        "end_time": 2.0,
                        "duration": 0.5,
                        "translated_text": "cau sau",
                        "status": "ok",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([1.1, 0.4], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "gap_overrun",
        options=SegmentTtsOptions(
            min_speed=1.0,
            max_speed=1.0,
            pad_short_audio=False,
            natural_overrun_ratio=1.0,
            natural_overrun_seconds=0.0,
            reuse_cache=False,
        ),
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert "atrim=0:0.600" not in command_text
    assert timeline["segments"][0]["final_duration"] == 1.1
    assert "Audio sau" not in " ".join(timeline["segments"][0].get("warnings", []))

def test_segment_tts_pipeline_natural_timing_does_not_silence_trim_short_speech(tmp_path):
    translated_json = tmp_path / "translated_short_speech.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 5.28,
                        "end_time": 5.78,
                        "duration": 0.5,
                        "translated_text": "bat dau",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([0.66], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "natural_short_speech",
        options=SegmentTtsOptions(
            min_speed=1.0,
            max_speed=1.35,
            pad_short_audio=False,
            smooth_timeline=True,
            reuse_cache=False,
        ),
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert "silenceremove=" not in command_text
    assert "p4_natural.wav" in timeline["segments"][0]["audio_path"]


def test_segment_tts_pipeline_keeps_full_track_at_least_video_duration(tmp_path):
    translated_json = tmp_path / "translated_video_duration.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 15.23,
                        "end_time": 17.41,
                        "duration": 2.18,
                        "translated_text": "dong cuoi",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([1.0], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "video_duration_out",
        options=SegmentTtsOptions(
            reuse_cache=False,
            pad_short_audio=False,
            min_full_track_duration=20.103,
        ),
    )
    command_text = "\n".join(" ".join(command) for command in ffmpeg.commands)

    assert "-t 20.103" in command_text
    assert durations[result.full_voice_track] == 20.103


def test_segment_tts_pipeline_wrapper_on_existing_tts_pipeline(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    _write_translated_json(translated_json)
    durations: dict[str, float] = {}
    tts = FakeTtsService([0.8, 0.7], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = TtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_segments_json(
        str(translated_json),
        str(tmp_path / "wrapped"),
        reuse_cache=False,
    )

    assert result.success_count == 2
    assert result.full_voice_track.endswith("full_voice_track.wav")


def test_segment_tts_pipeline_runs_multiple_segments_in_parallel(tmp_path):
    translated_json = tmp_path / "translated_parallel.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": f"seg_{index:04d}",
                        "start_time": float(index),
                        "end_time": float(index) + 0.8,
                        "duration": 0.8,
                        "translated_text": f"line {index}",
                        "status": "ok",
                    }
                    for index in range(4)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = ParallelFakeTtsService(durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "parallel_out",
        options=SegmentTtsOptions(reuse_cache=False),
    )

    assert result.success_count == 4
    assert tts.max_active > 1


def test_segment_tts_pipeline_can_merge_short_adjacent_segments_to_reduce_tts_units(tmp_path):
    translated_json = tmp_path / "translated_merge_short.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 0.45,
                        "duration": 0.45,
                        "translated_text": "mot",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0002",
                        "start_time": 0.52,
                        "end_time": 0.95,
                        "duration": 0.43,
                        "translated_text": "hai",
                        "status": "ok",
                    },
                    {
                        "id": "seg_0003",
                        "start_time": 1.55,
                        "end_time": 2.35,
                        "duration": 0.8,
                        "translated_text": "ba",
                        "status": "ok",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    durations: dict[str, float] = {}
    tts = FakeTtsService([0.7, 0.65], durations)
    ffmpeg = FakeFfmpegService(durations)

    result = SegmentTtsPipeline(tts, ffmpeg, FfmpegCommandBuilder("ffmpeg-test")).generate_from_translated_json(
        translated_json,
        tmp_path / "merged_short_out",
        options=SegmentTtsOptions(
            reuse_cache=False,
            merge_short_adjacent_segments=True,
            merge_max_gap=0.12,
            merge_max_duration=1.2,
            merge_max_chars=32,
        ),
    )
    timeline = json.loads(Path(result.voice_timeline_json).read_text(encoding="utf-8"))

    assert len(tts.calls) == 2
    assert result.segment_count == 2
    assert result.success_count == 2
    assert tts.calls[0][0] == "mot hai"
    assert timeline["segments"][0]["id"] == "seg_0001_seg_0002"
    assert timeline["segments"][0]["source_start_time"] == 0.0
    assert timeline["segments"][0]["source_end_time"] == 0.95


def test_load_voice_source_segments_reads_status_and_error(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    _write_translated_json(translated_json)

    segments = load_voice_source_segments(translated_json)

    assert len(segments) == 3
    assert segments[0].text == "đoạn dài"
    assert segments[2].status == "failed"
    assert segments[2].error == "dịch lỗi"


def test_load_voice_source_segments_prefers_spoken_vi_over_translated_text(tmp_path):
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 1.2,
                        "duration": 1.2,
                        "translated_text": "Cho tôi gặp\nLiz.",
                        "spoken_vi": "Cho tôi gặp Liz.",
                        "subtitle_vi": "Cho tôi gặp\nLiz.",
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    segments = load_voice_source_segments(translated_json)

    assert segments[0].text == "Cho tôi gặp Liz."


def test_build_atempo_filter_chain_splits_large_values():
    assert _build_atempo_filter_chain(2.75) == "atempo=2.000000,atempo=1.375000"
