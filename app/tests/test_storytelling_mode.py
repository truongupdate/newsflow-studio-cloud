from __future__ import annotations

import os
import shutil
import subprocess

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from app.core.batch_storytelling_service import build_batch_render_jobs, parse_batch_story_input
from app.core.storytelling_service import (
    StorytellingOptions,
    generate_tts_from_text,
    render_storytelling_video,
)
from app.ui.recap_tab import RecapTab

STORY_MODE = "K\u1ec3 chuy\u1ec7n"
STORY_BATCH_TOP_LEVEL = "K\u1ec3 chuy\u1ec7n h\u00e0ng lo\u1ea1t"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_storytelling_mode_is_single_top_level_option(qapp):
    tab = RecapTab()
    modes = [tab.preset.itemText(index) for index in range(tab.preset.count())]

    assert modes.count(STORY_MODE) == 1
    assert STORY_BATCH_TOP_LEVEL not in modes

    tab.preset.setCurrentText(STORY_MODE)
    qapp.processEvents()

    assert not tab.storytelling_panel.isHidden()
    assert tab.ai_buttons["auto"].isHidden()
    assert tab.story_stack.count() == 2
    assert tab.story_single_radio.text() == "T\u1ea1o 1 video"
    assert tab.story_batch_radio.text() == "T\u1ea1o h\u00e0ng lo\u1ea1t video"


def test_storytelling_single_and_batch_inputs_are_preserved(qapp):
    tab = RecapTab()
    tab.preset.setCurrentText(STORY_MODE)
    tab.story_text.setPlainText("Noi dung video don.")
    tab.story_batch_text.setPlainText("Video mot\n---VIDEO---\nVideo hai")

    tab.story_batch_radio.setChecked(True)
    qapp.processEvents()
    tab.story_single_radio.setChecked(True)
    qapp.processEvents()

    assert tab.story_single_payload()["story_text"] == "Noi dung video don."
    assert parse_batch_story_input(tab.story_batch_payload()["batch_text"]) == ["Video mot", "Video hai"]


def test_build_batch_story_jobs_from_separator():
    stories = parse_batch_story_input("A\n---VIDEO---\nB\n---VIDEO---\nC")
    jobs = build_batch_render_jobs(stories=stories, prefix="story")

    assert [job.output_name for job in jobs] == ["story_001.mp4", "story_002.mp4", "story_003.mp4"]
    assert [job.story_text for job in jobs] == ["A", "B", "C"]


def test_storytelling_tts_reports_chunk_progress(tmp_path, monkeypatch):
    class FakeTtsProvider:
        def __init__(self):
            self.calls = 0

        def synthesize(self, text, output_path, **_kwargs):
            self.calls += 1
            with open(output_path, "wb") as handle:
                handle.write(b"fake-audio")

    def fake_run_command(command, **_kwargs):
        with open(command[-1], "wb") as handle:
            handle.write(b"joined-audio")

    monkeypatch.setattr("app.core.storytelling_service._run_command", fake_run_command)
    progress: list[tuple[int, str]] = []
    provider = FakeTtsProvider()

    result = generate_tts_from_text(
        "Day la mot doan tin tuc dai. " * 220,
        str(tmp_path / "voice.wav"),
        provider,
        voice="test",
        rate="+0%",
        pitch="+0Hz",
        on_progress=lambda value, message: progress.append((value, message)),
    )

    assert result.endswith("voice.wav")
    assert provider.calls > 1
    assert any("đang tạo đoạn 1/" in message.lower() for _value, message in progress)
    assert progress[-1] == (100, "TTS: hoàn tất giọng đọc")

def test_storytelling_service_renders_real_audio_and_video(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/FFprobe khong co san trong moi truong test.")

    video_path = tmp_path / "background.mp4"
    audio_path = tmp_path / "voice.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x120:r=24:d=1.5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video_path),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-ac",
            "2",
            "-ar",
            "48000",
            str(audio_path),
        ],
        check=True,
        capture_output=True,
    )

    result = render_storytelling_video(
        StorytellingOptions(
            story_text="Day la phu de kiem tra.",
            background_videos=[str(video_path)],
            audio_path=str(audio_path),
            output_folder=str(tmp_path / "out"),
            output_name="story_real_file.mp4",
            use_tts=False,
            subtitle_enabled=True,
            subtitle_position="d\u01b0\u1edbi",
            subtitle_font_size=24,
            width=360,
            height=640,
            fps=24,
            quality="fast",
            fit_mode="blur",
            cleanup_temp=True,
        )
    )

    assert os.path.exists(result.output_path)
    assert result.duration == pytest.approx(2.0, abs=0.2)
