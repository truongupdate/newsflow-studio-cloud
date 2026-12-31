"""Video renderer for auto publish feature."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from threading import Event

from app.core.models.errors import OperationCancelledError
from app.core.services.ffmpeg_service import FfmpegService

logger = logging.getLogger(__name__)

LEGACY_RENDER_FPS = 30
LEGACY_ZOOM_FACTOR = 1.18
LEGACY_X264_PRESET = "ultrafast"


def _legacy_cpu_threads() -> int:
    """Return a conservative x264 thread count for the legacy CPU renderer."""
    cpu = max(1, os.cpu_count() or 1)
    return max(1, min(6, cpu))


def _legacy_zoom_slide_filter(index: int, *, width: int, height: int, frames: int) -> str:
    """Build a visible zoom+slide filter for one still-image scene."""
    frame_count = max(1, int(frames or 1))
    last = max(1, frame_count - 1)
    scaled_width = int(width * 2)
    scaled_height = int(height * 2)
    progress = f"on/{last}"
    zoom_in = f"min(1.0+{LEGACY_ZOOM_FACTOR - 1.0:.3f}*{progress},{LEGACY_ZOOM_FACTOR:.3f})"
    zoom_out = f"max({LEGACY_ZOOM_FACTOR:.3f}-{LEGACY_ZOOM_FACTOR - 1.0:.3f}*{progress},1.0)"
    variant = index % 5
    zoom = zoom_out if variant in {1, 4} else zoom_in
    centered_x = "(iw-iw/zoom)/2"
    centered_y = "(ih-ih/zoom)/2"
    if variant == 0:
        x_expr = f"(iw-iw/zoom)*{progress}"
        y_expr = centered_y
    elif variant == 1:
        x_expr = f"(iw-iw/zoom)*(1-{progress})"
        y_expr = centered_y
    elif variant == 2:
        x_expr = centered_x
        y_expr = f"(ih-ih/zoom)*{progress}"
    elif variant == 3:
        x_expr = centered_x
        y_expr = f"(ih-ih/zoom)*(1-{progress})"
    else:
        x_expr = centered_x
        y_expr = centered_y
    return (
        f"scale={scaled_width}:{scaled_height}:force_original_aspect_ratio=increase,"
        f"crop={scaled_width}:{scaled_height},"
        f"zoompan=z='{zoom}':x='{x_expr}':y='{y_expr}':"
        f"d={frame_count}:s={width}x{height}:fps={LEGACY_RENDER_FPS},"
        "setsar=1"
    )


class VideoRenderer:
    """Render videos from images and scripts."""

    def __init__(self, ffmpeg: FfmpegService | None = None):
        """Initialize with FFmpeg service."""
        self.ffmpeg = ffmpeg or FfmpegService()

    def render_slideshow(
        self,
        image_paths: list[Path],
        script: dict[str, str],
        output_path: Path,
        duration: int = 30,
        aspect_ratio: str = "9:16",
        audio_path: Path | None = None,
        cancel_event: Event | None = None,
    ) -> Path:
        """Render a slideshow video from images with visible zoom+slide motion."""
        del script
        if not image_paths:
            raise ValueError("No images provided for rendering")

        if aspect_ratio == "9:16":
            width, height = 720, 1280
        elif aspect_ratio == "16:9":
            width, height = 1280, 720
        else:
            width, height = 720, 1280

        output_path.parent.mkdir(parents=True, exist_ok=True)
        safe_duration = max(1.0, float(duration or 1))
        scene_duration = safe_duration / max(1, len(image_paths))
        frames_per_scene = max(1, round(scene_duration * LEGACY_RENDER_FPS))
        has_audio = bool(audio_path and Path(audio_path).exists())

        cmd: list[str] = [self.ffmpeg.ffmpeg_path]
        for image_path in image_paths:
            # zoompan creates the scene frames from the first still frame; keeping
            # each input short avoids FFmpeg repeating the whole animation per image frame.
            cmd += ["-loop", "1", "-t", "0.1", "-i", str(image_path.absolute())]
        if has_audio:
            cmd += ["-i", str(audio_path)]

        filters: list[str] = []
        scene_labels: list[str] = []
        for index, _image_path in enumerate(image_paths):
            label = f"v{index}"
            scene_filter = _legacy_zoom_slide_filter(
                index,
                width=width,
                height=height,
                frames=frames_per_scene,
            )
            filters.append(
                f"[{index}:v]"
                f"{scene_filter}"
                f"[{label}]"
            )
            scene_labels.append(f"[{label}]")
        if len(scene_labels) == 1:
            filters.append(f"{scene_labels[0]}format=yuv420p[vout]")
        else:
            filters.append(
                f"{''.join(scene_labels)}concat=n={len(scene_labels)}:v=1:a=0,format=yuv420p[vout]"
            )

        cmd += [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
        ]
        if has_audio:
            cmd += ["-map", f"{len(image_paths)}:a:0", "-c:a", "aac", "-b:a", "192k"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            LEGACY_X264_PRESET,
            "-crf",
            "23",
            "-threads",
            str(_legacy_cpu_threads()),
            "-x264-params",
            "rc-lookahead=10:ref=1:bframes=0",
            "-tune",
            "stillimage",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(LEGACY_RENDER_FPS),
            "-t",
            f"{safe_duration:.3f}",
            "-y",
            str(output_path),
        ]

        logger.info("Rendering video: %s", output_path)
        logger.debug("FFmpeg command: %s", " ".join(cmd))

        try:
            self.ffmpeg.run_command(
                cmd,
                cancel_event=cancel_event,
                timeout=max(30, int(safe_duration * 10)),
            )
        except OperationCancelledError:
            logger.info("Legacy auto-publish render cancelled: %s", output_path)
            raise
        except Exception as e:
            logger.error("Rendering failed: %s", e)
            raise

        if not output_path.exists():
            raise RuntimeError("Video file was not created")

        logger.info("Video rendered successfully: %s", output_path)
        return output_path

    def add_audio_narration(
        self,
        video_path: Path,
        audio_path: Path,
        output_path: Path,
        *,
        cancel_event: Event | None = None,
    ) -> Path:
        """Add audio narration to video."""
        cmd = [
            self.ffmpeg.ffmpeg_path,
            "-i", str(video_path),
            "-i", str(audio_path),
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            "-y",
            str(output_path),
        ]

        logger.info("Adding audio to video: %s", output_path)

        self.ffmpeg.run_command(cmd, cancel_event=cancel_event)

        return output_path
