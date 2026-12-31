from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from app.core.frame_extractor import FrameExtractor
from app.core.video_analyzer import VideoAnalyzer, format_video_analysis_summary


class _Completed:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _probe_payload() -> dict:
    return {
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 960,
                "height": 720,
                "avg_frame_rate": "30000/1000",
                "duration": "12.0",
                "bit_rate": "1000000",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "sample_rate": "48000",
                "channels": 2,
                "duration": "12.0",
                "bit_rate": "192000",
            },
        ],
        "format": {"duration": "12.0", "format_name": "mov,mp4", "bit_rate": "1211000"},
    }


def test_video_analyzer_reads_metadata_and_saves_json(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)

    monkeypatch.setattr(VideoAnalyzer, "_binary_exists", lambda self, binary: True)
    monkeypatch.setattr(VideoAnalyzer, "_resolve_tesseract_path", lambda self: "")
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_json",
        lambda self, path, *args, **kwargs: _probe_payload(),
    )
    monkeypatch.setattr(
        FrameExtractor, "extract_frame", lambda self, input_path, output_path, timestamp=0.0: _write_frame(output_path)
    )

    logs: list[str] = []
    analysis = VideoAnalyzer().analyze(str(video), output_dir=tmp_path, sample_count=2, on_log=logs.append)

    assert analysis.duration == 12.0
    assert analysis.width == 960
    assert analysis.height == 720
    assert analysis.fps == 30.0
    assert analysis.video_bitrate == 1_000_000
    assert analysis.audio_bitrate == 192_000
    assert analysis.audio_sample_rate == 48_000
    assert analysis.audio_track_count == 1
    assert analysis.has_audio is True
    assert analysis.hard_text_detection.sampled_frames == 2
    assert analysis.metadata_path.endswith("_video_analysis.json")
    assert (tmp_path / "metadata" / "input_video_analysis.json").exists()
    assert any("Đã lưu metadata video" in line for line in logs)
    assert "960x720" in format_video_analysis_summary(analysis)


def test_video_analyzer_uses_output_dir_for_sample_frames(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    captured_frame_paths: list[str] = []

    def fake_extract_frame(self, input_path, output_path, timestamp=0.0):
        captured_frame_paths.append(output_path)
        return _write_frame(output_path)

    monkeypatch.setattr(VideoAnalyzer, "_binary_exists", lambda self, binary: True)
    monkeypatch.setattr(VideoAnalyzer, "_resolve_tesseract_path", lambda self: "")
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_json",
        lambda self, path, *args, **kwargs: _probe_payload(),
    )
    monkeypatch.setattr(FrameExtractor, "extract_frame", fake_extract_frame)

    VideoAnalyzer().analyze(str(video), output_dir=tmp_path, sample_count=1)

    assert captured_frame_paths
    assert Path(captured_frame_paths[0]).resolve().is_relative_to(tmp_path.resolve())

def test_video_analyzer_output_dir_frame_workspace_does_not_use_tempfile(monkeypatch, tmp_path):
    def fail_temporary_directory(*args, **kwargs):
        raise AssertionError("output_dir frame workspace must not use tempfile.TemporaryDirectory")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", fail_temporary_directory)

    with VideoAnalyzer()._temporary_frame_directory(tmp_path) as frame_dir:
        frame_path = Path(frame_dir)
        assert frame_path.resolve().is_relative_to(tmp_path.resolve())
        assert frame_path.exists()
        (frame_path / "probe.txt").write_text("ok", encoding="utf-8")

    assert not frame_path.exists()

def test_video_analyzer_detects_bottom_text_with_tesseract(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t200\t620\t180\t32\t88\t字幕\n"
    )

    monkeypatch.setattr(VideoAnalyzer, "_binary_exists", lambda self, binary: True)
    monkeypatch.setattr(VideoAnalyzer, "_resolve_tesseract_path", lambda self: "tesseract")
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_json",
        lambda self, path, *args, **kwargs: _probe_payload(),
    )
    monkeypatch.setattr(
        FrameExtractor, "extract_frame", lambda self, input_path, output_path, timestamp=0.0: _write_frame(output_path)
    )
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: _Completed(stdout=tsv))

    analysis = VideoAnalyzer().analyze(str(video), output_dir=tmp_path, sample_count=1)

    assert analysis.hard_text_detection.detection_count == 1
    assert analysis.hard_text_detection.bottom_detection_count == 1
    assert analysis.hard_text_detection.likely_hardcoded_text is True


def _write_frame(path: str) -> str:
    from pathlib import Path

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"frame")
    return str(output)
