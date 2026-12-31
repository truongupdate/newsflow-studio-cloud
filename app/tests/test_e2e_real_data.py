from __future__ import annotations

import time
from pathlib import Path

import pytest

import app.core.http_retry as http_retry
from app.config.settings import AppSettings
from app.core.models.project import Project
from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.render.ffmpeg_builder import FfmpegCommandBuilder
from app.core.render.render_pipeline import RenderPipeline
from app.core.reup.models import ReupJob
from app.core.reup.token_store import TokenVault
from app.core.reup.uploaders import FacebookReelsUploader, TikTokUploader, YouTubeUploader
from app.core.services.auto_pipeline_service import AutoPipelineOptions, AutoPipelineService
from app.core.services.ffmpeg_service import FfmpegService

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


class FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = "", headers: dict[str, str] | None = None):
        self.payload = payload if payload is not None else {}
        self.status_code = status_code
        self.text = text
        self.content = b"{}" if payload is not None else b""
        self.headers = headers or {}

    def json(self):
        return self.payload


class FakeAsrService:
    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        duration_seconds: float | None = None,
        on_progress=None,
        should_cancel=None,
    ) -> SubtitleTrack:
        assert Path(audio_path).exists()
        assert duration_seconds is None or duration_seconds > 0
        if should_cancel and should_cancel():
            raise RuntimeError("cancelled")
        if on_progress:
            on_progress(100)
        return SubtitleTrack(
            language=language or "en",
            name="E2E ASR mock",
            segments=[
                SubtitleSegment(0, 850, "This scene starts quietly."),
                SubtitleSegment(1000, 1800, "Then the story becomes dramatic."),
            ],
        )


def test_e2e_render_generated_video_with_subtitles(generated_media, tmp_path):
    source = generated_media.video("render_source.mp4", duration=2.0)
    subtitle = generated_media.subtitle("render_subtitle.srt")
    output = tmp_path / "rendered_with_subtitles.mp4"
    ffmpeg = FfmpegService("ffmpeg", "ffprobe")
    pipeline = RenderPipeline(ffmpeg, FfmpegCommandBuilder("ffmpeg"))
    render = RenderConfig.final(str(output))
    render.crf = 28
    render.preset = "ultrafast"
    render.burn_subtitles = True
    render.subtitle_path = str(subtitle)

    result = pipeline.render(
        str(source),
        str(output),
        VideoTransformConfig(),
        AudioMixConfig(),
        render,
    )

    assert result.exit_code == 0
    assert output.exists()
    assert pytest.approx(2.0, abs=0.35) == ffmpeg.probe_duration(str(output))


def test_e2e_auto_pipeline_with_real_media_and_mock_ai(generated_media, tmp_path):
    source = generated_media.video("auto_source.mp4", duration=2.0)
    settings = AppSettings(
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        output_dir=str(tmp_path / "out"),
        cache_dir=str(tmp_path / "cache"),
        translation_provider="mock",
        tts_provider="silent",
        asr_model="tiny",
        asr_device="cpu",
    )
    ffmpeg = FfmpegService(settings.ffmpeg_path, settings.ffprobe_path)
    builder = FfmpegCommandBuilder(settings.ffmpeg_path)
    service = AutoPipelineService(
        settings,
        ffmpeg,
        builder,
        RenderPipeline(ffmpeg, builder),
        asr_factory=lambda model_name, device: FakeAsrService(),
    )
    project = Project(name="e2e_auto_pipeline")
    project.source_video = str(source)
    project.render_config.output_path = str(tmp_path / "out" / "auto_final.mp4")
    project.render_config.crf = 30
    project.render_config.preset = "ultrafast"
    project.render_config.burn_subtitles = True
    options = AutoPipelineOptions(
        mode="auto_full",
        run_asr=True,
        run_translation=True,
        run_tts=True,
        process_original_audio=True,
        burn_new_subtitles=True,
        export_video=True,
        source_language="en",
        target_language="vi",
        asr_language="en",
        tts_parallelism=1,
        tts_batch_lines=1,
    )

    result = service.run_full_auto_pipeline(project, options)

    assert Path(result.output_path).exists()
    assert Path(result.subtitle_srt_path).exists()
    assert Path(result.dub_path).exists()
    assert result.steps["prepare"]["status"] == "done"
    assert result.steps["transcribe"]["status"] == "done"
    assert result.steps["translate"]["status"] == "done"
    assert result.steps["tts"]["status"] == "done"
    assert result.steps["export"]["status"] == "done"
    assert len(result.project.subtitles["original"].segments) == 2
    assert len(result.project.subtitles["translated"].segments) == 2
    assert pytest.approx(2.0, abs=0.45) == ffmpeg.probe_duration(result.output_path)


def test_e2e_reup_uploaders_with_real_video_and_mock_api(monkeypatch, generated_media, tmp_path):
    monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)
    video = generated_media.video("upload_source.mp4", duration=1.0)
    video_size = video.stat().st_size
    vault = TokenVault(tmp_path / "accounts.json")
    future = time.time() + 3600
    vault.save_account("youtube", "yt", {"access_token": "yt-token", "expires_at": future})
    vault.save_account("tiktok", "tt", {"access_token": "tt-token", "expires_at": future})
    vault.save_account(
        "facebook-reels",
        "fb",
        {"page_access_token": "fb-token", "page_id": "page_1", "expires_at": future},
    )
    calls: list[str] = []

    def fake_request(method, url, *, timeout, **kwargs):
        del timeout
        url = str(url)
        calls.append(f"{method} {url}")
        if url.startswith("https://www.googleapis.com/upload/youtube/v3/videos"):
            assert kwargs["headers"]["X-Upload-Content-Length"] == str(video_size)
            return FakeResponse({}, headers={"Location": "https://upload.youtube.test/session"})
        if url == "https://upload.youtube.test/session":
            assert method == "PUT"
            assert len(kwargs["data"]) == video_size
            return FakeResponse({"id": "yt_video_1"})
        if url.endswith("/post/publish/video/init/"):
            return FakeResponse({"data": {"upload_url": "https://upload.tiktok.test/file", "publish_id": "tt_pub_1"}})
        if url == "https://upload.tiktok.test/file":
            assert method == "PUT"
            assert len(kwargs["data"]) == video_size
            return FakeResponse({})
        if url.endswith("/post/publish/status/fetch/"):
            return FakeResponse({"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}})
        if url.endswith("/page_1/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            return FakeResponse({"video_id": "fb_reel_1", "upload_url": "https://rupload.facebook.test/video"})
        if url.endswith("/page_1/video_reels") and kwargs.get("data", {}).get("upload_phase") == "finish":
            return FakeResponse({"success": True})
        raise AssertionError(f"unexpected request {method} {url}")

    def fake_post(url, *, headers, data, timeout):
        del headers, timeout
        assert str(url) == "https://rupload.facebook.test/video"
        payload = data.read()
        assert len(payload) == video_size
        calls.append(f"POST {url}")
        return FakeResponse({"success": True})

    monkeypatch.setattr("app.core.reup.uploaders.requests.request", fake_request)
    monkeypatch.setattr("app.core.reup.uploaders.requests.post", fake_post)

    youtube_result = YouTubeUploader(vault, account_id="yt", timeout=3).uploadVideo(
        ReupJob(
            platform="youtube",
            account_id="yt",
            video_path=str(video),
            title="YouTube E2E",
            description="description",
            tags=["test"],
            privacy="private",
            options={"rights_confirmed": True},
        )
    )
    tiktok_result = TikTokUploader(vault, account_id="tt", timeout=3).uploadVideo(
        ReupJob(
            platform="tiktok",
            account_id="tt",
            video_path=str(video),
            title="TikTok E2E",
            description="description",
            tags=["test"],
            privacy="SELF_ONLY",
            options={"rights_confirmed": True},
        )
    )
    facebook_result = FacebookReelsUploader(vault, account_id="fb", timeout=3).uploadVideo(
        ReupJob(
            platform="facebook-reels",
            account_id="fb",
            video_path=str(video),
            title="Facebook E2E",
            description="description",
            tags=["test"],
            privacy="private",
            options={"rights_confirmed": True},
        )
    )

    assert youtube_result["remote_id"] == "yt_video_1"
    assert tiktok_result["remote_id"] == "tt_pub_1"
    assert facebook_result["remote_id"] == "fb_reel_1"
    assert any("youtube" in item for item in calls)
    assert any("tiktok" in item for item in calls)
    assert any("facebook" in item for item in calls)
