"""Shared per-run context passed to every pipeline stage.

The context owns the state that used to live as attributes on the monolithic
``AutoTranslateVideoLoop`` (input/output paths, merged config, ffmpeg service,
cancel flag, logging). Stages receive a single ``PipelineContext`` instead of a
back-reference to the loop, which keeps them decoupled and independently
testable.
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any

from app.core.config import AppConfig
from app.core.services.ffmpeg_service import FfmpegService


@dataclass(slots=True)
class PipelineContext:
    """State and collaborators shared across all pipeline stages of one run."""

    input_video: str
    output_root: Path
    config: dict[str, Any]
    app_config: AppConfig
    ffmpeg: FfmpegService
    cancel_event: Event
    on_log: Callable[[str], None]

    @property
    def cache_dir(self) -> Path:
        return self.output_root / "cache"

    @property
    def work_dir(self) -> Path:
        return self.output_root / "work"

    def log(self, message: str) -> None:
        self.on_log(message)

    def run_command(self, command: list[str]) -> None:
        """Run an ffmpeg/ffprobe command, streaming stderr to the log.

        Mirrors the former ``AutoTranslateVideoLoop._run_command`` behaviour:
        honours the cancel event and raises ``RuntimeError`` on non-zero exit.
        """
        started = time.monotonic()
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stderr is not None
        tail: list[str] = []
        for line in process.stderr:
            if self.cancel_event.is_set():
                process.terminate()
                raise RuntimeError("Äã hủy pipeline.")
            clean = line.rstrip()
            tail.append(clean)
            tail = tail[-80:]
            if clean:
                self.log(f"FFmpeg: {clean}")
        code = process.wait()
        if code != 0:
            raise RuntimeError("\n".join(tail[-30:]) or f"Lểnh lỗi mã {code}")
        self.log(f"Lểnh hoà n tất trong {time.monotonic() - started:.2f}s")

    def transcript_language(self, transcript_json: Path) -> str:
        try:
            data = json.loads(Path(transcript_json).read_text(encoding="utf-8"))
            return str(data.get("language") or "auto")
        except Exception:
            return "auto"
