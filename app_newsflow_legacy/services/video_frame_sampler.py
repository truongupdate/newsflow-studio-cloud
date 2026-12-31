"""Sample multiple review frames from a rendered video."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

_MAX_AI_FRAME_EDGE = 720
_AI_FRAME_JPEG_QUALITY = 82


class VideoFrameSampler(Protocol):
    """Port for extracting post-render frames for AI quality review."""

    async def sample(
        self,
        *,
        video_id: int,
        video_path: Path,
        duration_sec: float,
        attempt: int,
        max_frames: int,
    ) -> list[str]:
        """Return local image paths sampled from the video."""
        ...


class RenderBackendFrameSampler:
    """Extract evenly spaced frames using the existing render backend."""

    def __init__(self, *, backend: object, output_dir: Path) -> None:
        self._backend = backend
        self._output_dir = Path(output_dir)

    async def sample(
        self,
        *,
        video_id: int,
        video_path: Path,
        duration_sec: float,
        attempt: int,
        max_frames: int,
    ) -> list[str]:
        frame_count = max(1, min(12, int(max_frames or 1)))
        duration = max(0.1, float(duration_sec or 0.1))
        target_dir = self._output_dir / f"video_{video_id}_attempt_{attempt}"
        target_dir.mkdir(parents=True, exist_ok=True)
        times = _sample_times(duration, frame_count)
        frames: list[str] = []
        grab_frame = self._backend.grab_frame
        for index, time_sec in enumerate(times):
            output_path = target_dir / f"frame_{index:02d}.jpg"
            await grab_frame(Path(video_path), time_sec, output_path)
            _optimize_frame_for_ai(output_path)
            frames.append(str(output_path))
        logger.info(
            "Sampled %d AI review frame(s) from %s.",
            len(frames),
            video_path,
        )
        return frames


def _sample_times(duration_sec: float, frame_count: int) -> list[float]:
    """Return evenly spaced timestamps away from the first/last frame."""
    safe_duration = max(0.1, duration_sec)
    last_safe = max(0.0, safe_duration - 0.1)
    return [
        round(min(last_safe, safe_duration * (index + 1) / (frame_count + 1)), 3)
        for index in range(frame_count)
    ]


def _optimize_frame_for_ai(path: Path) -> None:
    """Downscale/compress a review frame so vision payloads stay small."""
    try:
        from PIL import Image

        with Image.open(path) as image:
            image.load()
            optimized = image.convert("RGB")
            if max(optimized.size) > _MAX_AI_FRAME_EDGE:
                optimized.thumbnail(
                    (_MAX_AI_FRAME_EDGE, _MAX_AI_FRAME_EDGE),
                    Image.Resampling.LANCZOS,
                )
            optimized.save(
                path,
                format="JPEG",
                quality=_AI_FRAME_JPEG_QUALITY,
                optimize=True,
            )
    except Exception as exc:  # best-effort: keep original frame if PIL fails
        logger.warning("Could not optimize AI review frame %s: %s", path, exc)

__all__ = ["RenderBackendFrameSampler", "VideoFrameSampler"]
