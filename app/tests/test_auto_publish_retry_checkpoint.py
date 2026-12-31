"""Tests for the per-step retry + checkpoint behavior in AutoPublishPipeline.

We replace the slow IO steps (collect / analyze / script / render / publish)
with in-memory fakes so the test runs in milliseconds and we can drive
deterministic failure scenarios.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from threading import RLock, Semaphore
from unittest.mock import patch

import pytest

from app.services.auto_publish.models import AutoPublishJob, JobStatus, PublishPlatform
from app.services.auto_publish.pipeline import AutoPublishPipeline
from app.services.auto_publish.render_spec_builder import build_render_spec
from app.services.auto_publish.settings_store import (
    AutoPublishSettings,
    AutoPublishSettingsStore,
)
from app_newsflow_legacy.services.render_service import (
    RenderSpec,
    RenderTemplate,
    SubtitleCue,
    build_composition_plan,
)


class _FakeStore:
    """In-memory replacement for AutoPublishStore."""

    def __init__(self) -> None:
        self.jobs: dict[str, AutoPublishJob] = {}

    def create(self, job: AutoPublishJob) -> None:
        self.jobs[job.id] = job

    def get(self, job_id: str) -> AutoPublishJob | None:
        return self.jobs.get(job_id)

    def update(self, job: AutoPublishJob) -> None:
        self.jobs[job.id] = job

    def get_all(self, limit: int = 100):
        return list(self.jobs.values())


class _StubSettingsStore(AutoPublishSettingsStore):
    def __init__(self) -> None:  # noqa: D401 — stub, no super().__init__
        self._settings = AutoPublishSettings()

    def load(self) -> AutoPublishSettings:
        return self._settings


def _make_pipeline() -> AutoPublishPipeline:
    pipe = AutoPublishPipeline.__new__(AutoPublishPipeline)
    pipe.store = _FakeStore()
    pipe._settings_store = _StubSettingsStore()
    pipe._job_cancel_events = {}
    pipe._job_cancel_lock = RLock()
    pipe._concurrency_gate = Semaphore(1)
    return pipe


def _new_job(pipe: AutoPublishPipeline, **config) -> AutoPublishJob:
    job = AutoPublishJob(
        id="job-test",
        config=dict(config),
        platforms=[PublishPlatform.TIKTOK],
    )
    pipe.store.create(job)
    return job


def test_run_step_retries_then_succeeds(monkeypatch):
    """Transient failures inside a step are absorbed by the retry decorator."""
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("network blip")
        return "ok"

    assert pipe._run_step("test", flaky) == "ok"
    assert calls["n"] == 3


def test_run_step_gives_up_after_three_attempts(monkeypatch):
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)

    calls = {"n": 0}

    def always_fails():
        calls["n"] += 1
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        pipe._run_step("test", always_fails)
    assert calls["n"] == 3  # 3 attempts, no infinite retry


def test_failure_records_structured_error(monkeypatch, tmp_path):
    """Job.error_log is `<step>: <reason>` so the UI can show which stage broke."""
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)
    job = _new_job(pipe, source=str(tmp_path))

    # Make _collect_images fail. _run_step will retry 3 times, then raise.
    monkeypatch.setattr(
        pipe,
        "_collect_images",
        lambda _job: (_ for _ in ()).throw(RuntimeError("source down")),
    )

    pipe._run_pipeline(job.id)

    stored = pipe.store.get(job.id)
    assert stored.status is JobStatus.FAILED
    assert stored.error_log is not None
    assert stored.error_log.startswith("collect: ")
    assert "source down" in stored.error_log


def test_checkpoint_resumes_render_when_file_exists(monkeypatch, tmp_path):
    """A job that already rendered shouldn't re-run collect/analyze/script/render."""
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)

    cached_video = tmp_path / "cached.mp4"
    cached_video.write_bytes(b"fake")

    job = _new_job(
        pipe,
        source=str(tmp_path),
        publish_mode="review",  # so we stop at READY without trying to publish
        checkpoint={
            "collect": [str(tmp_path / "img.jpg")],
            "analyze": {"description": "cached"},
            "script": {"title": "cached"},
            "render": str(cached_video),
        },
    )

    seen: list[str] = []

    def boom_collect(_job):
        seen.append("collect")
        raise AssertionError("collect should not run when checkpointed")

    def boom_analyze(_job, _images):
        seen.append("analyze")
        raise AssertionError("analyze should not run when checkpointed")

    def boom_script(_job, _analysis):
        seen.append("script")
        raise AssertionError("script should not run when checkpointed")

    def boom_render(_job, _images, _script):
        seen.append("render")
        raise AssertionError("render should not run when cached file exists")

    monkeypatch.setattr(pipe, "_collect_images", boom_collect)
    monkeypatch.setattr(pipe, "_analyze_images", boom_analyze)
    monkeypatch.setattr(pipe, "_generate_script", boom_script)
    monkeypatch.setattr(pipe, "_render_video", boom_render)

    pipe._run_pipeline(job.id)

    assert seen == []
    stored = pipe.store.get(job.id)
    assert stored.status is JobStatus.READY
    assert stored.output_path == str(cached_video)
    # Successful run drops the checkpoint to keep the row small.
    assert "checkpoint" not in stored.config


def test_checkpoint_render_invalidated_if_file_missing(monkeypatch, tmp_path):
    """Stale checkpoint (rendered file deleted) should re-render, not crash."""
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)

    missing_video = tmp_path / "gone.mp4"  # never created
    job = _new_job(
        pipe,
        source=str(tmp_path),
        publish_mode="review",
        checkpoint={
            "collect": [str(tmp_path / "img.jpg")],
            "analyze": {"description": "cached"},
            "script": {"title": "cached"},
            "render": str(missing_video),
        },
    )

    rendered_path = tmp_path / "fresh.mp4"
    rendered_path.write_bytes(b"new")
    render_calls = {"n": 0}

    def fake_render(_job, _images, _script):
        render_calls["n"] += 1
        return rendered_path

    monkeypatch.setattr(pipe, "_render_video", fake_render)

    pipe._run_pipeline(job.id)

    assert render_calls["n"] == 1
    stored = pipe.store.get(job.id)
    assert stored.status is JobStatus.READY
    assert stored.output_path == str(rendered_path)


def test_render_video_fails_instead_of_rendering_silent_when_tts_missing(monkeypatch, tmp_path):
    pipe = _make_pipeline()
    pipe._settings_store._settings.video = {"output_dir": str(tmp_path)}
    pipe._settings_store._settings.script = {"target_seconds": 60}
    pipe._render_service = None
    monkeypatch.setattr(pipe, "_enrich_web_visuals", lambda **_kwargs: [])
    monkeypatch.setattr(pipe, "_synthesize_narration", lambda *_args, **_kwargs: None)

    class SilentRendererGuard:
        def render_slideshow(self, *_args, **_kwargs):
            raise AssertionError("renderer must not run without narration audio")

    pipe.renderer = SilentRendererGuard()
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fake-image")
    job = _new_job(pipe, publish_mode="review")

    with pytest.raises(RuntimeError, match="voice|audio|TTS"):
        pipe._render_video(job, [image], {"script": "Xin chao cac ban."})

def test_render_video_fails_when_rendered_output_has_no_audio(monkeypatch, tmp_path):
    pipe = _make_pipeline()
    pipe._settings_store._settings.video = {"output_dir": str(tmp_path)}
    pipe._settings_store._settings.script = {"target_seconds": 60}
    pipe._render_service = None
    monkeypatch.setattr(pipe, "_enrich_web_visuals", lambda **_kwargs: [])

    audio = tmp_path / "job-test_narration.mp3"
    audio.write_bytes(b"fake-audio" * 200)
    output = tmp_path / "rendered.mp4"
    image = tmp_path / "image.jpg"
    image.write_bytes(b"fake-image")

    monkeypatch.setattr(pipe, "_synthesize_narration", lambda *_args, **_kwargs: audio)
    monkeypatch.setattr(pipe, "_ensure_narration_audio", lambda _path: 8.0, raising=False)
    monkeypatch.setattr(
        AutoPublishPipeline,
        "_media_has_audio_stream",
        staticmethod(lambda _path: False),
        raising=False,
    )

    class NoAudioRenderer:
        def render_slideshow(self, *_args, **kwargs):
            assert kwargs["audio_path"] == audio
            output.write_bytes(b"fake-video")
            return output

    pipe.renderer = NoAudioRenderer()
    job = _new_job(pipe, publish_mode="review")

    with pytest.raises(RuntimeError, match="khong co audio|không có audio|no audio"):
        pipe._render_video(job, [image], {"script": "Xin chao cac ban."})

def test_cleanup_post_publish_media_deletes_video_audio_and_cover(tmp_path):
    pipe = _make_pipeline()
    video = tmp_path / "posted.mp4"
    audio = tmp_path / "job-test_narration.mp3"
    cover = tmp_path / "cover.jpg"
    for path in (video, audio, cover):
        path.write_bytes(b"media")

    job = _new_job(
        pipe,
        auto_delete_rendered_video=True,
        local_audio_path=str(audio),
        cover_path=str(cover),
    )

    deleted = pipe._cleanup_post_publish_media(job, video, {})

    assert sorted(Path(path).name for path in deleted) == [
        "cover.jpg",
        "job-test_narration.mp3",
        "posted.mp4",
    ]
    assert not video.exists()
    assert not audio.exists()
    assert not cover.exists()
    assert sorted(Path(path).name for path in job.config["local_media_deleted"]) == [
        "cover.jpg",
        "job-test_narration.mp3",
        "posted.mp4",
    ]
    assert job.config["local_media_deleted_at"]

def test_delete_rendered_videos_deletes_video_audio_and_images(tmp_path):
    video = tmp_path / "rendered.mp4"
    audio = tmp_path / "job-test_narration.mp3"
    cover = tmp_path / "cover.jpg"
    image = tmp_path / "frame.png"
    keep = tmp_path / "notes.txt"
    for path in (video, audio, cover, image, keep):
        path.write_bytes(b"data")

    deleted = AutoPublishPipeline.delete_rendered_videos(tmp_path)

    assert deleted == 4
    assert not video.exists()
    assert not audio.exists()
    assert not cover.exists()
    assert not image.exists()
    assert keep.exists()

def test_cleanup_post_publish_media_keeps_files_when_disabled(tmp_path):
    pipe = _make_pipeline()
    video = tmp_path / "posted.mp4"
    audio = tmp_path / "job-test_narration.mp3"
    for path in (video, audio):
        path.write_bytes(b"media")

    job = _new_job(pipe, local_audio_path=str(audio))

    deleted = pipe._cleanup_post_publish_media(job, video, {"auto_delete_rendered_video": False})

    assert deleted == []
    assert video.exists()
    assert audio.exists()
    assert "local_media_deleted" not in job.config

def test_omnivoice_emotion_segments_are_opt_in_by_default():
    class SegmentEmotionAI:
        async def complete_json(self, _system, _user, schema):
            return schema(
                profile="dramatic",
                voice_id="deepman3909",
                segments=[
                    {"index": 0, "profile": "serious", "rationale": "Lead"},
                    {"index": 1, "profile": "warm", "rationale": "Context"},
                ],
                rationale="Mixed story",
            )

    pipe = _make_pipeline()
    pipe._ai_provider = SegmentEmotionAI()
    job = _new_job(
        pipe,
        article={"title": "Tin nong trong ngay", "category": "Thoi su"},
    )

    profile, segments = pipe._plan_auto_publish_voice_emotion(
        job=job,
        script={"title": "Tin nong trong ngay"},
        studio_settings={"studio.script.voice_emotion_ai": True},
        video_cfg={},
        voice="omnivoice:clone:the-anh-28-nu",
        tts_text="Tin dau tien.\n\nTin thu hai.",
        narration_text="Tin dau tien.\n\nTin thu hai.",
    )

    assert profile == "dramatic"
    assert segments == ()

def test_omnivoice_emotion_segments_can_be_enabled_explicitly():
    class SegmentEmotionAI:
        async def complete_json(self, _system, _user, schema):
            return schema(
                profile="dramatic",
                voice_id="deepman3909",
                segments=[
                    {"index": 0, "profile": "serious", "rationale": "Lead"},
                    {"index": 1, "profile": "warm", "rationale": "Context"},
                ],
                rationale="Mixed story",
            )

    pipe = _make_pipeline()
    pipe._ai_provider = SegmentEmotionAI()
    job = _new_job(pipe, article={"title": "Tin nong trong ngay"})

    profile, segments = pipe._plan_auto_publish_voice_emotion(
        job=job,
        script={"title": "Tin nong trong ngay"},
        studio_settings={
            "studio.script.voice_emotion_ai": True,
            "studio.script.voice_emotion_segments": True,
        },
        video_cfg={},
        voice="omnivoice:clone:the-anh-28-nu",
        tts_text="Tin dau tien.\n\nTin thu hai.",
        narration_text="Tin dau tien.\n\nTin thu hai.",
    )

    assert profile == "dramatic"
    assert segments == (
        {"text": "Tin dau tien.", "emotion": "serious"},
        {"text": "Tin thu hai.", "emotion": "warm"},
    )

def test_omnivoice_silence_compaction_keeps_loudness_normalization(monkeypatch, tmp_path):
    audio = tmp_path / "voice.mp3"
    audio.write_bytes(b"a" * 4096)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(list(command))
        Path(command[-1]).write_bytes(b"b" * 4096)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        AutoPublishPipeline,
        "_ffmpeg_binary_from_config",
        staticmethod(lambda _cfg: "ffmpeg"),
    )
    monkeypatch.setattr(
        AutoPublishPipeline,
        "_probe_audio_duration",
        staticmethod(lambda _path: 10.0),
    )
    monkeypatch.setattr("app.services.auto_publish.pipeline.subprocess.run", fake_run)

    AutoPublishPipeline._compact_omnivoice_silence(audio, None)

    assert calls
    filter_index = calls[0].index("-af") + 1
    assert "loudnorm=I=-17:LRA=11:TP=-1.5" in calls[0][filter_index]

def test_auto_publish_render_spec_keeps_voice_loud_by_default(tmp_path):
    image = tmp_path / "image.jpg"
    voice = tmp_path / "voice.mp3"
    image.write_bytes(b"image")
    voice.write_bytes(b"voice")

    spec, _resolution, _warnings = build_render_spec(
        video_id=1,
        images=[image],
        script={"script": "Xin chao cac ban."},
        voice_path=voice,
        voice_duration=10.0,
        auto_publish_video={},
        output_dir=tmp_path,
    )

    assert spec.voice_volume_db == 0

    overridden, _resolution, _warnings = build_render_spec(
        video_id=1,
        images=[image],
        script={"script": "Xin chao cac ban."},
        voice_path=voice,
        voice_duration=10.0,
        auto_publish_video={"voice_volume_db": -3},
        output_dir=tmp_path,
    )

    assert overridden.voice_volume_db == -3

def test_auto_publish_render_spec_does_not_lead_subtitles_by_default(tmp_path):
    image = tmp_path / "image.jpg"
    voice = tmp_path / "voice.mp3"
    image.write_bytes(b"image")
    voice.write_bytes(b"voice")

    spec, _resolution, _warnings = build_render_spec(
        video_id=1,
        images=[image],
        script={"script": "Xin chào các bạn. Đây là bản tin mới."},
        voice_path=voice,
        voice_duration=10.0,
        auto_publish_video={},
        output_dir=tmp_path,
    )

    assert spec.subtitle_sync_lead_seconds == 0.0


def test_auto_publish_scales_persisted_subtitle_cues_to_final_voice_duration():
    cues = [
        {"index": 1, "start": 0.0, "end": 4.0, "text": "Một"},
        {"index": 2, "start": 4.0, "end": 8.0, "text": "Hai"},
    ]

    stretched = AutoPublishPipeline._subtitle_cues_for_voice_duration(cues, 12.0)
    assert stretched == [
        {"index": 1, "start": 0.0, "end": 6.0, "text": "Một"},
        {"index": 2, "start": 6.0, "end": 12.0, "text": "Hai"},
    ]

    compressed = AutoPublishPipeline._subtitle_cues_for_voice_duration(cues, 4.0)
    assert compressed == [
        {"index": 1, "start": 0.0, "end": 2.0, "text": "Một"},
        {"index": 2, "start": 2.0, "end": 4.0, "text": "Hai"},
    ]


def test_render_plan_rebuilds_incomplete_subtitle_cues_against_voice_duration(tmp_path):
    image = tmp_path / "image.jpg"
    voice = tmp_path / "voice.mp3"
    image.write_bytes(b"image")
    voice.write_bytes(b"voice")

    spec = RenderSpec(
        video_id=1,
        template=RenderTemplate.MODERN_NEWS,
        visuals=[str(image)],
        voice_path=str(voice),
        narration="Một hai ba bốn năm sáu bảy tám chín mười.",
        subtitle_narration="Một hai ba bốn năm sáu bảy tám chín mười.",
        voice_duration=10.0,
        subtitle_sync_lead_seconds=0.0,
        subtitle_cues=[
            SubtitleCue(index=1, start=0.0, end=2.0, text="Một hai"),
            SubtitleCue(index=2, start=2.0, end=4.0, text="ba bốn"),
        ],
    )

    plan = build_composition_plan(spec, resolution="720x1280")

    assert plan.subtitles
    assert plan.subtitles[0].start == 0.0
    assert plan.subtitles[-1].end == 10.0
    assert "mười" in plan.subtitles[-1].text

def test_render_plan_ignores_body_start_that_would_desync_subtitles(tmp_path):
    image = tmp_path / "image.jpg"
    voice = tmp_path / "voice.mp3"
    image.write_bytes(b"image")
    voice.write_bytes(b"voice")

    spec = RenderSpec(
        video_id=1,
        template=RenderTemplate.MODERN_NEWS,
        visuals=[str(image)],
        voice_path=str(voice),
        headline="Một hai ba bốn năm",
        spoken_headline="Một hai ba bốn năm",
        headline_card=True,
        narration="Một hai ba bốn năm. Sáu bảy tám chín mười.",
        subtitle_narration="Một hai ba bốn năm. Sáu bảy tám chín mười.",
        voice_duration=10.0,
        subtitle_sync_lead_seconds=0.0,
        body_start_seconds=1.0,
    )

    plan = build_composition_plan(spec, resolution="720x1280")

    assert plan.opening_overlay_end >= 4.0
    assert plan.subtitles
    assert plan.subtitles[0].start >= plan.opening_overlay_end
    assert "Sáu" in plan.subtitles[0].text

def test_auto_publish_render_spec_strips_visual_storyboard_text(tmp_path):
    image = tmp_path / "image.jpg"
    voice = tmp_path / "voice.mp3"
    image.write_bytes(b"image")
    voice.write_bytes(b"voice")

    spec, _resolution, _warnings = build_render_spec(
        video_id=1,
        images=[image],
        script={
            "title": "Bão Yagi đổ bộ miền Bắc",
            "script": (
                "Scene 01:\n"
                "Duration: 6 seconds\n"
                "Visual: A clear, cinematic shot matching the user's topic.\n"
                "Camera: Slow push-in with stable framing.\n"
                "SCRIPT: Bão Yagi đang tiến vào miền Bắc. "
                "Scene 01: Duration: 6 seconds Visual: A clear, cinematic shot matching the user's topic. "
                "Style: Documentary realism. Người dân cần theo dõi cảnh báo?"
            ),
        },
        voice_path=voice,
        voice_duration=10.0,
        auto_publish_video={},
        output_dir=tmp_path,
        subtitle_cues=[
            {
                "index": 1,
                "start": 0.0,
                "end": 1.5,
                "text": "Scene 01: Duration: 6 seconds",
            },
            {
                "index": 2,
                "start": 1.5,
                "end": 5.0,
                "text": "Bão Yagi đang tiến vào miền Bắc.",
            },
        ],
    )

    combined = " ".join(
        [
            spec.narration,
            spec.subtitle_narration,
            " ".join(cue.text for cue in spec.subtitle_cues),
        ]
    )
    assert "Scene 01" not in combined
    assert "Duration:" not in combined
    assert "Visual:" not in combined
    assert "Camera:" not in combined
    assert "Style:" not in combined
    assert "Bão Yagi đang tiến vào miền Bắc" in spec.narration
    assert "Người dân cần theo dõi cảnh báo?" in spec.narration
    assert [cue.text for cue in spec.subtitle_cues] == ["Bão Yagi đang tiến vào miền Bắc."]

def test_checkpoint_persists_after_step_failure(monkeypatch, tmp_path):
    """Steps that succeed before a failing step must keep their checkpoint
    so retry_job can resume instead of redoing them."""
    pipe = _make_pipeline()
    monkeypatch.setattr("app.services.auto_publish.pipeline.time.sleep", lambda *_a, **_k: None)
    job = _new_job(pipe, source=str(tmp_path), publish_mode="review")

    img = tmp_path / "ok.jpg"
    img.write_bytes(b"x")

    monkeypatch.setattr(pipe, "_collect_images", lambda _j: [img])
    monkeypatch.setattr(pipe, "_analyze_images", lambda _j, _i: {"description": "d"})
    # Script step blows up on every retry.
    monkeypatch.setattr(
        pipe,
        "_generate_script",
        lambda _j, _a: (_ for _ in ()).throw(RuntimeError("ai down")),
    )

    pipe._run_pipeline(job.id)

    stored = pipe.store.get(job.id)
    assert stored.status is JobStatus.FAILED
    assert stored.error_log.startswith("script:")
    cp = stored.config.get("checkpoint") or {}
    assert cp.get("collect") == [str(img)]
    assert cp.get("analyze") == {"description": "d"}
    assert "script" not in cp  # never reached completion
