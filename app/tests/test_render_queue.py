from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.workers.render_queue import RenderJob, RenderQueue


class _DummyPipeline:
    pass


def _make_job(output_path: str = "out.mp4") -> RenderJob:
    render = RenderConfig.final(output_path)
    return RenderJob(
        input_path="input.mp4",
        output_path=output_path,
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )


def test_render_queue_parses_ffmpeg_progress_line():
    queue = RenderQueue(_DummyPipeline())
    render = RenderConfig.final("out.mp4")
    render.expected_output_duration_ms = 120_000
    job = RenderJob(
        input_path="input.mp4",
        output_path="out.mp4",
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    queue.current_job = job
    queue.current_expected_seconds = queue._expected_output_duration_seconds(render)

    progress = queue._parse_progress(
        "frame= 123 fps=30.0 q=24.0 size=1024KiB time=00:01:00.00 bitrate=139.8kbits/s speed=2.00x"
    )

    assert progress is not None
    percent, status = progress
    assert percent == 50
    assert "50%" in status
    assert "01:00 / 02:00" in status
    assert "ETA 00:30" in status


def test_render_queue_expected_duration_prefers_preview_trim():
    queue = RenderQueue(_DummyPipeline())
    render = RenderConfig.preview("preview.mp4")
    render.preview_seconds = 30
    render.expected_output_duration_ms = 120_000

    assert queue._expected_output_duration_seconds(render) == 30


def test_render_queue_pause_prevents_immediate_start():
    queue = RenderQueue(_DummyPipeline())
    states: list[str] = []
    logs: list[str] = []
    queue.queue_state_changed.connect(states.append)
    queue.log.connect(logs.append)

    queue.pause()
    queue.add_job(_make_job("a.mp4"))

    assert queue.paused is True
    assert queue.running is False
    assert any("queued=a.mp4" in line for line in logs)
    assert states[-1] == "paused"


def test_render_queue_resume_starts_pending_jobs(monkeypatch):
    queue = RenderQueue(_DummyPipeline())
    started: list[str] = []

    def fake_start_next():
        started.append("started")

    monkeypatch.setattr(queue, "_start_next", fake_start_next)
    queue.pause()
    queue.resume()

    assert queue.paused is False
    assert started == ["started"]
