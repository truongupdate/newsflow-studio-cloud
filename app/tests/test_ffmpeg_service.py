import os
import subprocess

import pytest

from app.core.models.errors import AppError, ValidationError
from app.core.models.media import AudioStream, MediaMetadata, VideoStream
from app.core.services.ffmpeg_service import FfmpegService


class CompletedProcessStub:
    def __init__(self, returncode=0, stdout=None, stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _metadata_stdout(duration: str = "1.5") -> str:
    return (
        '{"streams": ['
        '{"index": 0, "codec_type": "video", "codec_name": "h264", '
        '"width": 1280, "height": 720, "avg_frame_rate": "30/1"}'
        f'], "format": {{"duration": "{duration}"}}}}'
    )


def test_probe_json_reports_empty_stdout(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")

    def fake_run(*args, **kwargs):
        del args, kwargs
        return CompletedProcessStub(stdout=None, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(AppError, match="ffprobe không trả về JSON metadata"):
        FfmpegService().probe_json(str(video))


def test_probe_json_parses_valid_stdout(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    captured = {}

    def fake_run(*args, **kwargs):
        captured["args"] = args[0]
        del kwargs
        return CompletedProcessStub(stdout='{"streams": [], "format": {"duration": "1.5"}}')

    monkeypatch.setattr(subprocess, "run", fake_run)

    data = FfmpegService().probe_json(str(video))

    assert data["format"]["duration"] == "1.5"
    assert "-show_entries" in captured["args"]
    assert any("format=duration" in arg for arg in captured["args"])


def test_probe_reuses_metadata_cache_for_unchanged_file(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    calls = 0

    def fake_run(*args, **kwargs):
        nonlocal calls
        del args, kwargs
        calls += 1
        return CompletedProcessStub(stdout=_metadata_stdout("1.5"))

    monkeypatch.setattr(subprocess, "run", fake_run)
    service = FfmpegService()

    first = service.probe(str(video))
    second = service.probe(str(video))
    first.duration = 99.0
    third = service.probe(str(video))

    assert calls == 1
    assert second.duration == 1.5
    assert third.duration == 1.5


def test_probe_cache_invalidates_when_file_mtime_changes(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    os.utime(video, (1_700_000_000, 1_700_000_000))
    calls = 0

    def fake_run(*args, **kwargs):
        nonlocal calls
        del args, kwargs
        calls += 1
        return CompletedProcessStub(stdout=_metadata_stdout(str(calls)))

    monkeypatch.setattr(subprocess, "run", fake_run)
    service = FfmpegService()

    first = service.probe(str(video))
    video.write_bytes(b"foke")
    os.utime(video, (1_800_000_000, 1_800_000_000))
    second = service.probe(str(video))

    assert calls == 2
    assert first.duration == 1.0
    assert second.duration == 2.0
    assert len(service._probe_cache) == 1


def test_probe_cache_uses_lru_limit(monkeypatch, tmp_path):
    calls = 0

    def fake_run(*args, **kwargs):
        nonlocal calls
        del args, kwargs
        calls += 1
        return CompletedProcessStub(stdout=_metadata_stdout(str(calls)))

    monkeypatch.setattr(subprocess, "run", fake_run)
    service = FfmpegService(probe_cache_limit=2)
    videos = [tmp_path / f"video_{index}.mp4" for index in range(3)]
    for video in videos:
        video.write_bytes(b"fake")
        service.probe(str(video))

    assert calls == 3
    assert len(service._probe_cache) == 2

    service.probe(str(videos[0]))

    assert calls == 4
    assert len(service._probe_cache) == 2


def test_media_metadata_reports_audio_presence_from_audio_streams():
    with_audio = MediaMetadata(path="video.mp4", audio_streams=[AudioStream(index=1, codec="aac", channels=2)])
    without_audio = MediaMetadata(path="silent.mp4", audio_streams=[])

    assert with_audio.has_audio is True
    assert without_audio.has_audio is False


def test_validate_input_file_rejects_empty_file(tmp_path):
    video = tmp_path / "empty.mp4"
    video.write_bytes(b"")

    with pytest.raises(ValidationError, match="rỗng"):
        FfmpegService().validate_input_file(str(video))


def test_validate_media_metadata_rejects_missing_video_stream():
    metadata = MediaMetadata(path="audio.mp3", duration=10.0, audio_streams=[])

    with pytest.raises(ValidationError, match="luồng video"):
        FfmpegService().validate_media_metadata(metadata, require_video=True)


def test_validate_media_metadata_rejects_missing_audio_when_required():
    metadata = MediaMetadata(
        path="silent.mp4",
        duration=10.0,
        width=1280,
        height=720,
        video_streams=[VideoStream(index=0, codec="h264", width=1280, height=720, fps=30)],
        audio_streams=[],
    )

    with pytest.raises(ValidationError, match="không có luồng audio"):
        FfmpegService().validate_media_metadata(metadata, require_video=True, require_audio=True)


def test_validate_media_metadata_rejects_unknown_video_codec():
    metadata = MediaMetadata(
        path="broken.mp4",
        duration=10.0,
        width=1280,
        height=720,
        video_streams=[VideoStream(index=0, codec="unknown", width=1280, height=720, fps=30)],
        audio_streams=[],
    )

    with pytest.raises(ValidationError, match="codec video"):
        FfmpegService().validate_media_metadata(metadata, require_video=True)
