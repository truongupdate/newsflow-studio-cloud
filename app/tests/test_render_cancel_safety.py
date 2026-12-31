from __future__ import annotations

import subprocess
import sys
import threading
import time

from app.core.merger import VideoMerger
from app.core.renderer import FinalVideoRenderer


def test_final_renderer_cancel_is_noop_when_idle():
    # No active process: cancel must not raise.
    renderer = FinalVideoRenderer()
    assert renderer._process is None
    renderer.cancel()  # should be a safe no-op


def test_video_merger_cancel_is_noop_when_idle():
    merger = VideoMerger()
    assert merger._process is None
    merger.cancel()  # should be a safe no-op


def test_final_renderer_cancel_tolerates_concurrent_process_clear():
    # Reproduces the check-then-use race: cancel() reads self._process while a
    # worker thread sets it to None. Must never raise AttributeError.
    renderer = FinalVideoRenderer()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    renderer._process = proc

    stop = threading.Event()
    errors: list[BaseException] = []

    def _spam_cancel() -> None:
        while not stop.is_set():
            try:
                renderer.cancel()
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

    def _clear_process() -> None:
        # Mimic the renderer's finally block racing with cancel().
        for _ in range(200):
            renderer._process = proc
            renderer._process = None
            time.sleep(0)

    cancel_thread = threading.Thread(target=_spam_cancel)
    clear_thread = threading.Thread(target=_clear_process)
    cancel_thread.start()
    clear_thread.start()
    clear_thread.join()
    stop.set()
    cancel_thread.join()

    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()

    assert errors == []


def test_final_renderer_cancel_terminates_running_process():
    renderer = FinalVideoRenderer()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    renderer._process = proc

    renderer.cancel()

    # terminate() should cause the process to exit promptly.
    proc.wait(timeout=5)
    assert proc.poll() is not None
