from __future__ import annotations

from concurrent.futures import Future
from types import SimpleNamespace

from app_newsflow_legacy.ui.pages.auto_video_publisher import AutoVideoPublisherPage


class _RunningThread:
    def isRunning(self) -> bool:
        return True

class _SignalSpy:
    def __init__(self) -> None:
        self.emitted: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def emit(self, *args: object, **kwargs: object) -> None:
        self.emitted.append((args, kwargs))


def test_refresh_pipeline_view_skips_when_previous_refresh_is_running() -> None:
    started: list[object] = []
    pipeline = object()

    page = SimpleNamespace(
        _jobs_refresh_thread=_RunningThread(),
        _jobs_refresh_show_errors=False,
        _log=lambda _message: None,
        _get_pipeline=lambda: pipeline,
        _start_jobs_refresh_worker=lambda *args, **kwargs: started.append((args, kwargs)),
    )

    AutoVideoPublisherPage._refresh_pipeline_view(page, log=True)

    assert started == []
    assert page._jobs_refresh_show_errors is True


def test_refresh_pipeline_view_starts_background_refresh_when_idle() -> None:
    started: list[object] = []
    pipeline = object()

    page = SimpleNamespace(
        _jobs_refresh_thread=None,
        _jobs_refresh_show_errors=False,
        _log=lambda _message: None,
        _get_pipeline=lambda: pipeline,
        _start_jobs_refresh_worker=lambda *args, **kwargs: started.append((args, kwargs)),
    )

    AutoVideoPublisherPage._refresh_pipeline_view(page, log=False)

    assert len(started) == 1
    args, kwargs = started[0]
    assert args == (pipeline,)
    assert kwargs == {"show_errors": False}


def test_jobs_snapshot_signature_changes_when_progress_changes() -> None:
    job = SimpleNamespace(
        id="job-1",
        status="rendering",
        progress=70,
        output_path=None,
        scheduled_time=None,
        updated_at="2026-06-25T10:00:00",
        error_log=None,
        config={"title": "Tin nong", "article": {"source_name": "VnExpress"}},
    )

    first = AutoVideoPublisherPage._jobs_snapshot_signature([job])
    job.progress = 80
    second = AutoVideoPublisherPage._jobs_snapshot_signature([job])

    assert first != second

def test_jobs_refresh_callback_ignores_late_result_after_cleanup() -> None:
    future: Future[list[object]] = Future()
    future.set_result([object()])
    finished = _SignalSpy()
    failed = _SignalSpy()
    page = SimpleNamespace(
        _jobs_refresh_alive=False,
        _jobs_refresh_finished_signal=finished,
        _jobs_refresh_failed_signal=failed,
    )

    AutoVideoPublisherPage._handle_jobs_refresh_future(page, future, 1)

    assert finished.emitted == []
    assert failed.emitted == []

def test_jobs_refresh_callback_emits_failed_signal_for_backend_error() -> None:
    future: Future[list[object]] = Future()
    future.set_exception(RuntimeError("db busy"))
    finished = _SignalSpy()
    failed = _SignalSpy()
    page = SimpleNamespace(
        _jobs_refresh_alive=True,
        _jobs_refresh_finished_signal=finished,
        _jobs_refresh_failed_signal=failed,
    )

    AutoVideoPublisherPage._handle_jobs_refresh_future(page, future, 7)

    assert finished.emitted == []
    assert failed.emitted == [(("db busy", 7), {})]
