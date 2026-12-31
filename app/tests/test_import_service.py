import pytest

from app.core.models.errors import ValidationError
from app.core.models.media import MediaMetadata, VideoStream
from app.core.providers.import_provider import LocalImportProvider
from app.core.services.ffmpeg_service import FfmpegService
from app.core.services.import_service import ImportProviderService


def test_local_import_smoke(monkeypatch, tmp_path):
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"fake")
    ffmpeg = FfmpegService()

    def fake_probe(path):
        return MediaMetadata(
            path=path,
            duration=1.0,
            width=1280,
            height=720,
            fps=30,
            video_streams=[VideoStream(index=0, codec="h264", width=1280, height=720, fps=30)],
        )

    monkeypatch.setattr(ffmpeg, "probe", fake_probe)
    service = ImportProviderService([LocalImportProvider(ffmpeg)])

    metadata = service.import_source(str(video))

    assert metadata.path == str(video)
    assert metadata.width == 1280


def test_local_import_missing_file_reports_validation_error(tmp_path):
    service = ImportProviderService([LocalImportProvider(FfmpegService())])

    with pytest.raises(ValidationError, match="không tồn tại"):
        service.import_source(str(tmp_path / "missing.mp4"))


def test_local_import_rejects_file_without_video_stream(monkeypatch, tmp_path):
    video = tmp_path / "audio.mp3"
    video.write_bytes(b"fake")
    ffmpeg = FfmpegService()

    def fake_probe(path):
        return MediaMetadata(path=path, duration=1.0, audio_streams=[])

    monkeypatch.setattr(ffmpeg, "probe", fake_probe)
    service = ImportProviderService([LocalImportProvider(ffmpeg)])

    with pytest.raises(ValidationError, match="không có luồng video"):
        service.import_source(str(video))


def test_local_import_rejects_unknown_extension_before_probe(monkeypatch, tmp_path):
    source = tmp_path / "movie.txt"
    source.write_text("not a video", encoding="utf-8")
    ffmpeg = FfmpegService()
    called = False

    def fake_probe(path):
        nonlocal called
        called = True
        return MediaMetadata(path=path, duration=1.0)

    monkeypatch.setattr(ffmpeg, "probe", fake_probe)
    service = ImportProviderService([LocalImportProvider(ffmpeg)])

    with pytest.raises(ValidationError, match="Định dạng file không được hỗ trợ"):
        service.import_source(str(source))
    assert called is False


def test_media_metadata_handles_missing_ffprobe_fields():
    metadata = MediaMetadata.from_ffprobe(
        "movie.mp4",
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "avg_frame_rate": "0/0",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "channels": "N/A",
                },
            ],
            "format": {
                "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                "bit_rate": "N/A",
            },
        },
    )

    assert metadata.duration == 0.0
    assert metadata.bitrate is None
    assert metadata.width is None
    assert metadata.height is None
    assert metadata.fps is None
    assert metadata.video_streams
    assert metadata.audio_streams[0].channels is None
