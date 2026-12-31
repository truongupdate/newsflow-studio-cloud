import wave

from app.core.models.errors import AppError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.pipelines.tts_pipeline import TtsPipeline, _CallableCancelAdapter
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.services.tts_service import TtsService


class FakeTtsService(TtsService):
    def synthesize_text(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
    ) -> str:
        del text, voice, rate, pitch
        with wave.open(output_path, "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 1600)
        return output_path


class FakeFfmpegService:
    def __init__(self):
        self.commands = []

    def run_command(self, command, **kwargs):
        del kwargs
        self.commands.append(command)


class FakeFfmpegServiceWithDuration(FakeFfmpegService):
    def __init__(self, durations):
        super().__init__()
        self.durations = durations

    def probe_duration(self, path):
        return self.durations.get(str(path), self.durations.get(path))


def test_tts_pipeline_reports_progress_and_merges_large_tracks_in_chunks():
    track = SubtitleTrack(
        segments=[SubtitleSegment(index * 1000, index * 1000 + 500, f"line {index}") for index in range(85)]
    )
    ffmpeg = FakeFfmpegService()
    pipeline = TtsPipeline(FakeTtsService(), ffmpeg, FfmpegCommandBuilder("ffmpeg"))
    pipeline.max_merge_inputs = 40
    progress = []
    statuses = []

    result = pipeline.generate_timeline_dub(
        track,
        "app/storage/cache/test_tts_pipeline/segments",
        "app/storage/cache/test_tts_pipeline/dub.wav",
        on_tts_progress=lambda completed, total, elapsed: progress.append((completed, total, elapsed)),
        on_status=statuses.append,
    )

    assert len(result["segments"]) == 85
    assert progress[0] == (0, 85, 0.0)
    assert progress[-1][0:2] == (85, 85)
    assert len(ffmpeg.commands) == 4
    assert max(command.count("-i") for command in ffmpeg.commands) <= 40
    assert any("Đang ghép lô audio" in status for status in statuses)
    assert statuses[-1] == "Đang ghép các lô audio thành file lồng tiếng"


def test_tts_pipeline_groups_lines_for_fast_tts():
    track = SubtitleTrack(
        segments=[
            SubtitleSegment(index * 1000, index * 1000 + 500, f"line {index}", translation=f"dong {index}")
            for index in range(10)
        ]
    )
    pipeline = TtsPipeline(FakeTtsService(), FakeFfmpegService(), FfmpegCommandBuilder("ffmpeg"))
    grouped = pipeline._group_track_for_tts(track, use_translation=True, batch_lines=4)

    assert len(grouped.segments) == 3
    assert grouped.segments[0].start_ms == 0
    assert grouped.segments[0].text == "dong 0 dong 1 dong 2 dong 3"
    assert grouped.segments[-1].text == "dong 8 dong 9"


def test_tts_pipeline_rejects_merged_dub_shorter_than_timeline(tmp_path):
    segment_a = tmp_path / "a.wav"
    segment_b = tmp_path / "b.wav"
    merged = tmp_path / "dub.wav"
    durations = {
        str(segment_a): 1.0,
        str(segment_b): 1.0,
        str(merged): 2.0,
    }
    pipeline = TtsPipeline(FakeTtsService(), FakeFfmpegServiceWithDuration(durations), FfmpegCommandBuilder("ffmpeg"))

    try:
        pipeline._validate_merged_duration([str(segment_a), str(segment_b)], [0, 5000], str(merged))
    except AppError as exc:
        assert "Dub bị ngắn" in str(exc)
    else:
        raise AssertionError("Expected short merged dub to be rejected")

def test_callable_cancel_adapter_matches_event_wait_contract():
    cancelled = False
    adapter = _CallableCancelAdapter(lambda: cancelled)

    assert adapter.is_set() is False
    assert adapter.wait(0.01) is False

    cancelled = True

    assert adapter.is_set() is True
    assert adapter.wait(0.5) is True
