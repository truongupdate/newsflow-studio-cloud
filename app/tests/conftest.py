from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

@pytest.fixture
def tmp_path(request) -> Path:
    """Workspace-local replacement for pytest's temp path on this sandbox.

    Python/pytest create Windows temp dirs with restrictive ``0o700`` ACLs;
    in the managed sandbox those directories can become unreadable to the same
    process. Creating test temp dirs in the workspace with default permissions
    keeps tests deterministic without touching application code.
    """
    root = Path.cwd() / "pytest_tmp_paths"
    root.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.name)[:80]
    path = root / f"{safe_name}_{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _point_app_home_at_temp_dir() -> Path:
    """Set AI_VIDEO_FACTORY_HOME to a throwaway dir before app modules load.

    Defined at import time (module top-level runs before any test collection of
    app modules in this package) so the config/database path constants resolve
    against the isolated directory instead of the real ``~/.ai_video_factory_pro``.
    """
    root = Path.cwd() / "pytest_env_root"
    root.mkdir(parents=True, exist_ok=True)
    home = root / f"aivf_test_home_{uuid.uuid4().hex[:12]}"
    home.mkdir(parents=True, exist_ok=True)
    os.environ["AI_VIDEO_FACTORY_HOME"] = str(home)
    return home


_TEST_APP_HOME = _point_app_home_at_temp_dir()


@pytest.fixture(autouse=True, scope="session")
def _isolate_app_home():
    """Guarantee the app's user-home points at the throwaway test dir.

    The real isolation happens at import time via ``AI_VIDEO_FACTORY_HOME`` (set in
    ``_point_app_home_at_temp_dir``). This fixture re-asserts the module-level path
    constants in case a module was imported before the env var was set, and cleans
    up the temp home at the end of the session.
    """
    import app.core.config as config_module
    import app.core.database as database_module

    home = _TEST_APP_HOME
    data_dir = home / "data"
    for path in (home, data_dir, home / "logs", home / "temp", home / "outputs"):
        path.mkdir(parents=True, exist_ok=True)

    config_module.USER_HOME = home
    config_module.CONFIG_PATH = home / "config.json"
    config_module.DATA_DIR = data_dir
    config_module.LOG_DIR = home / "logs"
    config_module.TEMP_DIR = home / "temp"
    config_module.OUTPUT_DIR = home / "outputs"
    database_module.DATA_DIR = data_dir
    database_module.DB_PATH = data_dir / "ai_video_factory.db"

    yield

    shutil.rmtree(home, ignore_errors=True)


def _require_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("requires ffmpeg and ffprobe")


@pytest.fixture(autouse=True)
def _drain_qt_events():
    """Process pending Qt events and stop stray timers after each test.

    UI tests construct widgets/windows that (a) schedule deferred work via
    ``QTimer.singleShot``/queued signals and (b) start periodic ``QTimer``s
    parented to the persistent QApplication. Without cleanup, those callbacks can
    fire during an unrelated later test against half-torn-down objects or inflate
    query-count assertions, producing flaky failures. After each test we stop any
    still-active timers, then flush queued + deferred-delete events. Runs only
    when a QApplication exists, so non-UI tests pay nothing.
    """
    yield
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
    except Exception:
        return
    app = QApplication.instance()
    if app is None:
        return
    try:
        for timer in app.findChildren(QTimer):
            if timer.isActive():
                timer.stop()
        app.processEvents()
        app.sendPostedEvents(None, 0)  # deferred-delete events
        app.processEvents()
    except Exception:
        pass


def _run_ffmpeg(args: list[str]) -> None:
    _require_ffmpeg()
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
        check=True,
        capture_output=True,
    )


class GeneratedMediaFactory:
    def __init__(self, root: Path):
        self.root = root

    def video(
        self,
        name: str = "source.mp4",
        *,
        duration: float = 2.0,
        width: int = 320,
        height: int = 180,
        rate: int = 25,
        with_audio: bool = True,
    ) -> Path:
        path = self.root / name
        video_filter = f"testsrc2=size={width}x{height}:rate={rate}"
        args = ["-f", "lavfi", "-i", video_filter]
        if with_audio:
            args.extend(["-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100"])
        args.extend(
            [
                "-t",
                str(duration),
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
            ]
        )
        if with_audio:
            args.extend(["-c:a", "aac", "-shortest"])
        else:
            args.append("-an")
        args.append(str(path))
        _run_ffmpeg(args)
        return path

    def audio(self, name: str = "tone.wav", *, duration: float = 1.0, frequency: int = 440) -> Path:
        path = self.root / name
        _run_ffmpeg(
            [
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={frequency}:sample_rate=16000",
                "-t",
                str(duration),
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(path),
            ]
        )
        return path

    def subtitle(self, name: str = "subtitle.srt") -> Path:
        path = self.root / name
        path.write_text(
            "\n".join(
                [
                    "1",
                    "00:00:00,000 --> 00:00:00,900",
                    "Xin chao",
                    "",
                    "2",
                    "00:00:01,000 --> 00:00:01,800",
                    "Day la phu de test",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return path


@pytest.fixture
def generated_media(tmp_path: Path) -> GeneratedMediaFactory:
    _require_ffmpeg()
    return GeneratedMediaFactory(tmp_path)
