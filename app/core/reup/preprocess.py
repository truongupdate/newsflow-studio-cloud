from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from threading import Event

from app.core.media_probe import MediaProbe
from app.core.renderer import FinalRenderOptions, FinalVideoRenderer, RenderProgress
from app.core.reup.models import ReupJob

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]


def needs_preprocess(job: ReupJob) -> bool:
    options = job.options or {}
    if not bool(options.get("preprocess_enabled")):
        return False
    return any(
        [
            str(options.get("ratio") or "source") != "source",
            bool(options.get("compress")),
            bool(options.get("normalize_audio")),
            bool(options.get("subtitle_path")),
            bool(options.get("watermark_path")),
            bool(options.get("intro_path")),
            bool(options.get("outro_path")),
        ]
    )


def prepare_video_for_reup(
    job: ReupJob,
    *,
    ffmpeg_path: str = "ffmpeg",
    ffprobe_path: str = "ffprobe",
    output_dir: str | Path,
    cancel_event: Event | None = None,
    on_progress: ProgressCallback | None = None,
    on_log: LogCallback | None = None,
) -> str:
    if not needs_preprocess(job):
        return job.video_path
    source = Path(job.video_path)
    if not source.exists() or not source.is_file():
        raise FileNotFoundError(f"Không tìm thấy video đầu vào: {job.video_path}")
    target_dir = Path(output_dir) / "reup_prepared"
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / f"{source.stem}_reup_{int(time.time())}.mp4"
    options_payload = job.options or {}
    media = MediaProbe(ffprobe_path).probe(str(source))
    options = FinalRenderOptions(
        ratio=str(options_payload.get("ratio") or "source"),
        resolution=str(options_payload.get("resolution") or "source"),
        fps=int(options_payload.get("fps") or 0),
        encoder=str(options_payload.get("encoder") or "libx264"),
        video_bitrate=str(options_payload.get("video_bitrate") or ""),
        audio_bitrate=str(options_payload.get("audio_bitrate") or "192k"),
        ffmpeg_preset=str(options_payload.get("ffmpeg_preset") or "medium"),
        crf=int(options_payload.get("crf") or (24 if options_payload.get("compress") else 20)),
        source_audio_mode="normalize" if options_payload.get("normalize_audio") else "keep",
        burn_subtitle=bool(options_payload.get("subtitle_path")),
        subtitle_path=str(options_payload.get("subtitle_path") or ""),
        watermark_enabled=bool(options_payload.get("watermark_path")),
        watermark_path=str(options_payload.get("watermark_path") or ""),
        watermark_position=str(options_payload.get("watermark_position") or "bottom-right"),
        intro_path=str(options_payload.get("intro_path") or ""),
        outro_path=str(options_payload.get("outro_path") or ""),
        source_width=int(media.width or 0),
        source_height=int(media.height or 0),
        source_duration=float(media.duration or 0.0),
        has_source_audio=bool(media.has_audio),
    )
    if on_log:
        on_log(f"Reup preprocess: render lại nhẹ bằng FFmpeg -> {output_path}")

    def _progress(progress: RenderProgress) -> None:
        if on_progress:
            # Reserve 1-35% for preprocessing; upload progress continues after.
            on_progress(min(35, max(1, int(progress.percent * 0.35))), f"Preprocess: {progress.message}")

    return FinalVideoRenderer(ffmpeg_path).render(
        str(source),
        str(output_path),
        options=options,
        cancel_event=cancel_event,
        on_log=on_log,
        on_progress=_progress,
    )
