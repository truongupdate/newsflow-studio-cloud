from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app.core.media_probe import MediaProbe
from app.core.text_remover import text_regions_to_clean_options
from app.core.video_text_processing_pipeline import VideoTextProcessingOptions, VideoTextProcessingPipeline


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch QA old-text mask detection before full workflow render.")
    parser.add_argument("--output", required=True, help="Output QA directory")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("videos", nargs="+")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_root = Path(args.output)
    output_root.mkdir(parents=True, exist_ok=True)
    probe = MediaProbe(args.ffprobe)
    rows: list[dict] = []
    started_all = time.monotonic()

    for video_arg in args.videos:
        video = Path(video_arg)
        safe_name = _safe_name(video.stem)
        work_dir = output_root / safe_name
        work_dir.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        row = {
            "video": str(video),
            "status": "started",
            "work_dir": str(work_dir),
            "duration": 0.0,
            "resolution": "",
            "detections": 0,
            "timeline": 0,
            "clean_regions": 0,
            "max_region_area_ratio": 0.0,
            "processed_seconds": 0.0,
            "warnings": [],
            "preview_sheet": "",
        }
        try:
            info = probe.probe(str(video))
            width = int(info.width or 0)
            height = int(info.height or 0)
            row["duration"] = round(float(info.duration or 0.0), 3)
            row["resolution"] = f"{width}x{height}" if width and height else ""
            result = VideoTextProcessingPipeline(ffmpeg_path=args.ffmpeg, ffprobe_path=args.ffprobe).process(
                str(video),
                work_dir / "text_processing",
                options=VideoTextProcessingOptions(
                    enabled=True,
                    sample_interval=1.0,
                    min_confidence=49.0,
                    max_frames=48,
                    padding=22,
                    min_duration=0.45,
                    max_gap=1.15,
                    bbox_merge_threshold=0.32,
                    bbox_mode="union",
                    remove_mode="blur",
                    blur_strength=34,
                    crf=23,
                    preset="ultrafast",
                    reuse_cache=False,
                    target_language="vi",
                    remove_watermarks=True,
                    prefer_visual_detector=True,
                    scan_every_frame=False,
                    ocr_parallelism=4,
                    scan_replacement_windows=False,
                    require_replacement=False,
                    uncovered_action="skip",
                    render_removed_video=False,
                    remove_visual_fallback_text=True,
                ),
                on_log=lambda message, name=safe_name: print(f"[{name}] {message}", flush=True),
            )
            row["detections"] = result.detection_count
            row["timeline"] = result.timeline_count
            row["warnings"] = result.warnings[-8:]
            regions = text_regions_to_clean_options(
                result.text_region_timeline_json,
                canvas_width=width,
                canvas_height=height,
                padding=22,
                blur_strength=34,
                max_regions=0,
            )
            row["clean_regions"] = len(regions)
            if regions and width > 0 and height > 0:
                row["max_region_area_ratio"] = round(max((r.width * r.height) / (width * height) for r in regions), 4)
            sheet = work_dir / "mask_preview_sheet.jpg"
            _write_preview_sheet(
                args.ffmpeg,
                str(video),
                sheet,
                duration=float(info.duration or 0.0),
                regions=regions,
                width=width,
                height=height,
            )
            if sheet.exists():
                row["preview_sheet"] = str(sheet)
            row["status"] = "ok"
        except Exception as exc:
            row["status"] = "failed"
            row["error"] = str(exc)
        row["processed_seconds"] = round(time.monotonic() - started, 3)
        rows.append(row)
        (output_root / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_markdown(output_root / "summary.md", rows, elapsed=time.monotonic() - started_all)
        print(f"[{safe_name}] done status={row['status']} regions={row['clean_regions']} seconds={row['processed_seconds']}", flush=True)

    return 0


def _write_preview_sheet(
    ffmpeg: str,
    video: str,
    output: Path,
    *,
    duration: float,
    regions: list,
    width: int,
    height: int,
) -> None:
    if duration <= 0 or width <= 0 or height <= 0:
        return
    stamps = _sample_stamps(duration, 6)
    frames: list[Path] = []
    tmp_dir = output.parent / "preview_frames"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for index, stamp in enumerate(stamps, start=1):
        frame = tmp_dir / f"frame_{index:02d}.jpg"
        draw_filters = []
        for region in regions:
            if float(region.start_time or 0.0) <= stamp <= float(region.end_time or 0.0):
                draw_filters.append(
                    f"drawbox=x={region.x}:y={region.y}:w={region.width}:h={region.height}:color=red@0.55:t=4"
                )
        vf = ",".join(draw_filters) if draw_filters else "null"
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{stamp:.3f}",
            "-i",
            video,
            "-frames:v",
            "1",
            "-vf",
            vf,
            "-q:v",
            "3",
            str(frame),
        ]
        subprocess.run(command, check=False)
        if frame.exists():
            frames.append(frame)
    if not frames:
        return
    list_file = tmp_dir / "frames.txt"
    list_file.write_text("".join(f"file '{frame.as_posix()}'\n" for frame in frames), encoding="utf-8")
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-vf",
            "scale=240:-1,tile=3x2",
            "-frames:v",
            "1",
            str(output),
        ],
        check=False,
    )


def _sample_stamps(duration: float, count: int) -> list[float]:
    total = max(0.1, float(duration or 0.0))
    if count <= 1:
        return [min(total - 0.05, total * 0.5)]
    start = min(total * 0.08, 6.0)
    end = max(start, total - min(total * 0.08, 6.0))
    return [max(0.0, min(total - 0.05, start + (end - start) * i / max(1, count - 1))) for i in range(count)]


def _write_markdown(path: Path, rows: list[dict], *, elapsed: float) -> None:
    lines = ["# Batch Mask QA", "", f"Elapsed: {elapsed:.1f}s", "", "| Video | Status | Duration | Resolution | OCR | Timeline | Clean masks | Max area | Seconds | Preview |", "|---|---:|---:|---|---:|---:|---:|---:|---:|---|"]
    for row in rows:
        preview = row.get("preview_sheet") or ""
        preview_link = f"[sheet]({Path(preview).as_posix()})" if preview else ""
        lines.append(
            f"| {Path(row['video']).name} | {row.get('status','')} | {row.get('duration',0)} | {row.get('resolution','')} | "
            f"{row.get('detections',0)} | {row.get('timeline',0)} | {row.get('clean_regions',0)} | "
            f"{row.get('max_region_area_ratio',0)} | {row.get('processed_seconds',0)} | {preview_link} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _safe_name(value: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in "-_." else "_" for char in str(value or "video"))
    return cleaned.strip("._") or "video"


if __name__ == "__main__":
    raise SystemExit(main())
