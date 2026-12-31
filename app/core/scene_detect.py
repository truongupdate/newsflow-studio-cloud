from __future__ import annotations

import logging
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("ai_video_factory.scene_detect")


@dataclass(slots=True)
class SceneRange:
    start_ms: int
    end_ms: int
    score: float = 0.0


class SceneDetector:
    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def detect_even_chunks(self, duration_seconds: float, *, chunk_seconds: int = 12) -> list[SceneRange]:
        duration_ms = int(max(duration_seconds, 0.0) * 1000)
        chunk_ms = max(1000, chunk_seconds * 1000)
        scenes = []
        start = 0
        while start < duration_ms:
            end = min(duration_ms, start + chunk_ms)
            scenes.append(SceneRange(start, end, score=0.5))
            start = end
        return scenes

    def detect_scenes(
        self,
        video_path: str,
        *,
        duration_seconds: float = 0.0,
        threshold: float = 0.32,
        min_scene_seconds: float = 2.0,
        on_log: Callable[[str], None] | None = None,
    ) -> list[SceneRange]:
        source = Path(video_path)
        if not source.exists():
            raise FileNotFoundError(f"Không tìm thấy video để scene detection: {video_path}")
        args = [
            self.ffmpeg_path,
            "-hide_banner",
            "-i",
            str(source),
            "-filter:v",
            f"select='gt(scene,{threshold:.3f})',showinfo",
            "-an",
            "-f",
            "null",
            os.devnull,
        ]
        logger.info("Run scene detection: %s", subprocess.list2cmdline(args))
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stderr is not None
        cuts = [0]
        stderr_tail: list[str] = []
        for line in process.stderr:
            clean = line.rstrip()
            stderr_tail.append(clean)
            if on_log and ("pts_time:" in clean or "Duration:" in clean):
                on_log(f"FFmpeg scene: {clean[:240]}")
            match = re.search(r"pts_time:([0-9.]+)", clean)
            if match:
                cut_ms = int(float(match.group(1)) * 1000)
                if cut_ms - cuts[-1] >= int(min_scene_seconds * 1000):
                    cuts.append(cut_ms)
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError("\n".join(stderr_tail[-20:]) or f"Scene detection FFmpeg lỗi mã {return_code}")
        duration_ms = int(max(0.0, duration_seconds) * 1000)
        if duration_ms > 0 and (not cuts or cuts[-1] < duration_ms):
            cuts.append(duration_ms)
        if len(cuts) <= 1:
            return self.detect_even_chunks(duration_seconds, chunk_seconds=12)
        scenes: list[SceneRange] = []
        for index in range(len(cuts) - 1):
            start = cuts[index]
            end = cuts[index + 1]
            if end - start >= int(min_scene_seconds * 1000):
                scenes.append(SceneRange(start, end, score=0.8))
        return scenes or self.detect_even_chunks(duration_seconds, chunk_seconds=12)
