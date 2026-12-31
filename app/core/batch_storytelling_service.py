from __future__ import annotations

import csv
import json
import random
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from threading import Event

from app.core.storytelling_service import (
    StorytellingOptions,
    StorytellingResult,
    render_storytelling_video,
)


@dataclass(slots=True)
class StoryBatchJob:
    index: int
    title: str = ""
    story_text: str = ""
    background_video: str = ""
    image_folder: str = ""
    image_paths: list[str] = field(default_factory=list)
    audio_file: str = ""
    music_file: str = ""
    output_name: str = ""
    status: str = "Chờ xử lý"
    progress: int = 0
    output_path: str = ""
    error: str = ""


@dataclass(slots=True)
class BatchStorytellingResult:
    jobs: list[StoryBatchJob]
    report_path: str
    total: int
    succeeded: int
    failed: int
    started_at: str
    finished_at: str


def parse_batch_story_input(text: str) -> list[str]:
    stories = [part.strip() for part in (text or "").split("---VIDEO---")]
    return [story for story in stories if story]


def import_stories_from_txt(paths: list[str]) -> list[str]:
    stories: list[str] = []
    for path in paths:
        content = Path(path).read_text(encoding="utf-8-sig")
        parsed = parse_batch_story_input(content)
        stories.extend(parsed or [content.strip()])
    return [story for story in stories if story]


def import_stories_from_csv(path: str) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return [{str(key): str(value or "") for key, value in row.items()} for row in csv.DictReader(handle)]


def import_stories_from_excel(path: str) -> list[dict[str, str]]:
    try:
        import pandas as pd
    except ImportError as exc:
        raise RuntimeError("Chưa cài pandas/openpyxl nên chưa import được Excel. Hãy dùng CSV hoặc TXT.") from exc
    frame = pd.read_excel(path)
    return [{str(key): str(value or "") for key, value in row.items()} for row in frame.to_dict(orient="records")]


def build_batch_render_jobs(
    *,
    stories: list[str] | None = None,
    rows: list[dict[str, str]] | None = None,
    count: int = 0,
    prefix: str = "story",
) -> list[StoryBatchJob]:
    jobs: list[StoryBatchJob] = []
    if rows:
        for index, row in enumerate(rows, start=1):
            title = row.get("title", "").strip()
            jobs.append(
                StoryBatchJob(
                    index=index,
                    title=title,
                    story_text=row.get("story_text", "").strip(),
                    background_video=row.get("background_video", "").strip(),
                    image_folder=row.get("image_folder", "").strip(),
                    audio_file=row.get("audio_file", "").strip(),
                    music_file=row.get("music_file", "").strip(),
                    output_name=row.get("output_name", "").strip() or _job_output_name(prefix, index, title),
                )
            )
        return jobs

    selected = stories or []
    if count > 0:
        selected = selected[:count]
    for index, story in enumerate(selected, start=1):
        jobs.append(StoryBatchJob(index=index, story_text=story, output_name=_job_output_name(prefix, index, "")))
    return jobs


def assign_background_assets(
    jobs: list[StoryBatchJob],
    *,
    videos: list[str],
    images: list[str],
    image_folders: list[str],
    mode: str,
) -> list[StoryBatchJob]:
    rng = random.Random()
    for offset, job in enumerate(jobs):
        if job.background_video or job.image_folder or job.image_paths:
            continue
        if mode in {"random", "mixed"}:
            if videos and rng.random() >= 0.5:
                job.background_video = rng.choice(videos)
            elif image_folders:
                job.image_folder = rng.choice(image_folders)
            elif images:
                job.image_paths = [rng.choice(images)]
            elif videos:
                job.background_video = rng.choice(videos)
        elif mode == "images":
            if image_folders:
                job.image_folder = image_folders[offset % len(image_folders)]
            elif images:
                job.image_paths = images
        else:
            if videos:
                job.background_video = videos[offset % len(videos)]
    return jobs


def assign_audio_assets(jobs: list[StoryBatchJob], *, audio_files: list[str], mode: str) -> list[StoryBatchJob]:
    if not audio_files:
        return jobs
    rng = random.Random()
    for offset, job in enumerate(jobs):
        if job.audio_file:
            continue
        job.audio_file = rng.choice(audio_files) if mode == "random" else audio_files[offset % len(audio_files)]
    return jobs


def assign_music_assets(jobs: list[StoryBatchJob], *, music_files: list[str], mode: str) -> list[StoryBatchJob]:
    if not music_files:
        return jobs
    rng = random.Random()
    for offset, job in enumerate(jobs):
        if job.music_file:
            continue
        job.music_file = rng.choice(music_files) if mode == "random" else music_files[offset % len(music_files)]
    return jobs


def build_mixed_timeline(*args, **kwargs):
    from app.core.storytelling_service import build_mixed_timeline as _build

    return _build(*args, **kwargs)


def render_single_story_job(
    job: StoryBatchJob,
    template: StorytellingOptions,
    *,
    tts_provider=None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: Event | None = None,
) -> StorytellingResult:
    options = replace(
        template,
        story_text=job.story_text or template.story_text,
        background_videos=[job.background_video] if job.background_video else template.background_videos,
        background_images=job.image_paths or template.background_images,
        image_folders=[job.image_folder] if job.image_folder else template.image_folders,
        audio_path=job.audio_file or template.audio_path,
        music_path=job.music_file or template.music_path,
        output_name=job.output_name or template.output_name,
        title=job.title or template.title,
        use_tts=template.use_tts and not job.audio_file,
    )
    return render_storytelling_video(
        options, tts_provider=tts_provider, on_log=on_log, on_progress=on_progress, cancel_event=cancel_event
    )


def render_batch_story_jobs(
    jobs: list[StoryBatchJob],
    template: StorytellingOptions,
    *,
    tts_provider_factory: Callable[[], object] | None = None,
    on_job_update: Callable[[StoryBatchJob], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    cancel_event: Event | None = None,
) -> BatchStorytellingResult:
    started_at = datetime.now().isoformat(timespec="seconds")
    for job in jobs:
        if cancel_event and cancel_event.is_set():
            job.status = "Đã hủy"
            if on_job_update:
                on_job_update(job)
            continue
        try:
            job.status = "Đang render"
            job.progress = 0
            if on_job_update:
                on_job_update(job)
            provider = (
                tts_provider_factory() if tts_provider_factory and (not job.audio_file and template.use_tts) else None
            )

            def _progress(value: int, message: str, job=job) -> None:
                job.progress = max(0, min(100, int(value)))
                job.status = message or job.status
                if on_job_update:
                    on_job_update(job)

            result = render_single_story_job(
                job,
                template,
                tts_provider=provider,
                on_log=on_log,
                on_progress=_progress,
                cancel_event=cancel_event,
            )
            job.output_path = result.output_path
            job.status = "Hoàn tất"
            job.progress = 100
        except Exception as exc:
            job.status = "Lỗi"
            job.error = str(exc)
            if on_log:
                on_log(f"Batch kể chuyện: job {job.index} lỗi: {exc}")
        if on_job_update:
            on_job_update(job)
    finished_at = datetime.now().isoformat(timespec="seconds")
    report_path = save_batch_report(jobs, template.output_folder, started_at=started_at, finished_at=finished_at)
    succeeded = sum(1 for job in jobs if job.status == "Hoàn tất")
    failed = sum(1 for job in jobs if job.status == "Lỗi")
    return BatchStorytellingResult(jobs, report_path, len(jobs), succeeded, failed, started_at, finished_at)


def retry_failed_jobs(jobs: list[StoryBatchJob]) -> list[StoryBatchJob]:
    for job in jobs:
        if job.status == "Lỗi":
            job.status = "Chờ xử lý"
            job.error = ""
            job.progress = 0
    return jobs


def save_batch_report(jobs: list[StoryBatchJob], output_folder: str, *, started_at: str, finished_at: str) -> str:
    folder = Path(output_folder or "outputs")
    folder.mkdir(parents=True, exist_ok=True)
    report_path = folder / f"batch_story_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    payload = {
        "total": len(jobs),
        "success": sum(1 for job in jobs if job.status == "Hoàn tất"),
        "failed": sum(1 for job in jobs if job.status == "Lỗi"),
        "started_at": started_at,
        "finished_at": finished_at,
        "jobs": [asdict(job) for job in jobs],
    }
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(report_path)


def collect_files(paths: list[str], extensions: set[str]) -> list[str]:
    result: list[str] = []
    for raw in paths:
        path = Path(raw)
        if path.is_file() and path.suffix.lower() in extensions:
            result.append(str(path))
        elif path.is_dir():
            result.extend(str(item) for item in sorted(path.rglob("*")) if item.suffix.lower() in extensions)
    return result


def _job_output_name(prefix: str, index: int, title: str) -> str:
    stem = title.strip() or f"{prefix}_{index:03d}"
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in stem).strip("_")
    return f"{safe or prefix}_{index:03d}.mp4" if title else f"{safe or prefix}.mp4"
