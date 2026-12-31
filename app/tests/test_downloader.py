from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.core.downloader import Downloader


def test_downloader_uses_audio_required_selector(monkeypatch: Any, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr("app.core.downloader.shutil.which", lambda name: f"C:/tools/{name}.exe")
    monkeypatch.setattr("app.core.downloader.Downloader._has_audio_stream", lambda self, path: True)
    monkeypatch.setattr(
        "app.core.downloader.Downloader._latest_video_file",
        lambda self, output_dir: tmp_path / "clip.mp4",
    )

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        (tmp_path / "clip.mp4").write_bytes(b"video")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.core.downloader.subprocess.run", fake_run)

    Downloader("yt-dlp").download(
        "https://www.youtube.com/watch?v=abc123",
        str(tmp_path),
        rights_confirmed=True,
    )

    assert calls[0][calls[0].index("-f") + 1] == (
        "bv*[vcodec!=none]+ba[acodec!=none]/best*[vcodec!=none][acodec!=none]"
    )
    assert "--merge-output-format" in calls[0]

def test_downloader_prefers_h264_audio_selector_for_tiktok(
    monkeypatch: Any, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr("app.core.downloader.shutil.which", lambda name: f"C:/tools/{name}.exe")
    monkeypatch.setattr("app.core.downloader.Downloader._has_audio_stream", lambda self, path: True)
    monkeypatch.setattr(
        "app.core.downloader.Downloader._latest_video_file",
        lambda self, output_dir: tmp_path / "clip.mp4",
    )

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        (tmp_path / "clip.mp4").write_bytes(b"video")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.core.downloader.subprocess.run", fake_run)

    Downloader("yt-dlp").download(
        "https://www.tiktok.com/@demo/video/123",
        str(tmp_path),
        rights_confirmed=True,
    )

    selector = calls[0][calls[0].index("-f") + 1]
    assert selector.startswith("best*[vcodec^=h264][acodec!=none]/")


def test_downloader_retries_when_downloaded_video_has_no_audio(
    monkeypatch: Any, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    audio_checks = iter([False, True])

    monkeypatch.setattr("app.core.downloader.shutil.which", lambda name: f"C:/tools/{name}.exe")
    monkeypatch.setattr(
        "app.core.downloader.Downloader._latest_video_file",
        lambda self, output_dir: tmp_path / "clip.mp4",
    )
    monkeypatch.setattr(
        "app.core.downloader.Downloader._has_audio_stream",
        lambda self, path: next(audio_checks),
    )

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        (tmp_path / "clip.mp4").write_bytes(b"video")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.core.downloader.subprocess.run", fake_run)

    Downloader("yt-dlp").download(
        "https://www.tiktok.com/@demo/video/123",
        str(tmp_path),
        rights_confirmed=True,
    )

    assert len(calls) == 2
    assert "--force-overwrites" in calls[1]


def test_downloader_raises_when_retry_still_has_no_audio(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr("app.core.downloader.shutil.which", lambda name: f"C:/tools/{name}.exe")
    monkeypatch.setattr(
        "app.core.downloader.Downloader._latest_video_file",
        lambda self, output_dir: tmp_path / "clip.mp4",
    )
    monkeypatch.setattr("app.core.downloader.Downloader._has_audio_stream", lambda self, path: False)
    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        (tmp_path / "clip.mp4").write_bytes(b"video")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.core.downloader.subprocess.run", fake_run)

    with pytest.raises(RuntimeError, match="khong co audio|không có audio"):
        Downloader("yt-dlp").download(
            "https://www.tiktok.com/@demo/video/123",
            str(tmp_path),
            rights_confirmed=True,
        )
