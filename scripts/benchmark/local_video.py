"""Offline local-video benchmark report command.

This module scores rendered video files with the deterministic
``RuleBasedReferenceStyleBenchmark``. It does not call AI providers, TikTok, or
network services; it only validates local paths and writes JSON/Markdown output.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from dataclasses import asdict, dataclass
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from app.services.video_pipeline_service import DEFAULT_OVERLAY_OPTIONS
from app.services.reference_style_benchmark import (
    RuleBasedReferenceStyleBenchmark,
    StyleBenchmarkInput,
)

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi"}

DEFAULT_RENDER_OPTIONS: dict[str, object] = dict(DEFAULT_OVERLAY_OPTIONS)


@dataclass(slots=True)
class MediaProbe:
    path: str
    probe_ok: bool
    error: str = ""
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_bitrate_kbps: float = 0.0
    audio_bitrate_kbps: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    file_size_bytes: int = 0


async def run_local_video_benchmark(
    inputs: Sequence[str | Path],
    *,
    output_dir: str | Path,
    render_options: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Score local videos and write deterministic JSON/Markdown reports.

    Args:
        inputs: Files and/or directories. Directories contribute immediate child
            files with supported video suffixes; other files in a directory are
            ignored. Explicit unsupported or missing files are reported as failed
            inputs.
        output_dir: Directory where reports are written.
        render_options: Optional render-option snapshot to score against.

    Returns:
        JSON-serializable report dictionary.
    """
    video_paths, failed_inputs = _collect_video_inputs(inputs)
    benchmark = RuleBasedReferenceStyleBenchmark()
    options = dict(DEFAULT_RENDER_OPTIONS)
    options.update(render_options or {})

    videos: list[dict[str, Any]] = []
    for index, video_path in enumerate(video_paths, start=1):
        probe = _probe_video_metadata(video_path)
        media = asdict(probe)
        result = await benchmark.review(
            StyleBenchmarkInput(
                video_id=index,
                video_path=str(video_path),
                duration_sec=0.0,
                visual_count=3,
                attempt=0,
                render_options=options,
                reference_profiles=[],
            )
        )
        score = float(result.score)
        issues = list(result.issues)
        critical_failures = list(result.critical_failures)
        suggested_options = dict(result.suggested_options)
        metrics = dict(result.metrics)
        media_score = _media_quality_adjustments(probe, issues, critical_failures, suggested_options)
        score = round(max(0.0, min(100.0, score - media_score)), 2)
        issues = _dedupe(issues)
        critical_failures = _dedupe(critical_failures)
        metrics.update(
            {
                "actual_duration_sec": round(float(probe.duration_sec), 3),
                "actual_video_bitrate_kbps": round(float(probe.video_bitrate_kbps), 3),
                "actual_audio_bitrate_kbps": round(float(probe.audio_bitrate_kbps), 3),
                "actual_width": float(probe.width),
                "actual_height": float(probe.height),
                "actual_fps": round(float(probe.fps), 3),
            }
        )
        videos.append(
            {
                "video_id": index,
                "video_name": video_path.name,
                "video_path": str(video_path),
                "score": score,
                "publish_ready": bool(score >= 86.0 and not critical_failures),
                "critical_failures": critical_failures,
                "issues": issues,
                "suggested_options": suggested_options,
                "metrics": metrics,
                "media": media,
                "rationale": result.rationale,
            }
        )
    _apply_batch_duplicate_findings(videos)

    report = {
        "summary": {
            "total_inputs": len(video_paths) + len(failed_inputs),
            "scored": len(video_paths),
            "failed_inputs": len(failed_inputs),
            "publish_ready": sum(1 for item in videos if item["publish_ready"]),
            "needs_fix": sum(1 for item in videos if not item["publish_ready"]),
        },
        "videos": videos,
        "failed_inputs": failed_inputs,
    }
    _write_reports(report, Path(output_dir))
    return report


def _collect_video_inputs(
    inputs: Sequence[str | Path],
) -> tuple[list[Path], list[dict[str, str]]]:
    """Return supported video files plus explicit input failures."""
    videos: list[Path] = []
    failed: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            for child in sorted(path.iterdir(), key=lambda item: item.name.lower()):
                if child.is_file() and child.suffix.lower() in VIDEO_SUFFIXES:
                    _append_unique(videos, seen, child)
            continue
        if not path.exists():
            failed.append({"path": str(path), "error": "File or directory not found."})
            continue
        if not path.is_file() or path.suffix.lower() not in VIDEO_SUFFIXES:
            failed.append({"path": str(path), "error": "Unsupported video input."})
            continue
        _append_unique(videos, seen, path)
    return videos, failed


def _probe_video_metadata(video_path: Path, ffprobe_path: str = "ffprobe") -> MediaProbe:
    command = [
        ffprobe_path,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(video_path),
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=20,
        )
    except Exception as exc:
        return MediaProbe(path=str(video_path), probe_ok=False, error=str(exc))

    if completed.returncode != 0:
        return MediaProbe(
            path=str(video_path),
            probe_ok=False,
            error=(completed.stderr or completed.stdout or "ffprobe failed").strip(),
        )

    try:
        data = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        return MediaProbe(path=str(video_path), probe_ok=False, error=str(exc))

    streams = data.get("streams") or []
    format_data = data.get("format") or {}
    video_stream = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio_stream = next((item for item in streams if item.get("codec_type") == "audio"), {})
    return MediaProbe(
        path=str(video_path),
        probe_ok=True,
        duration_sec=_float(format_data.get("duration")) or _float(video_stream.get("duration")) or _float(audio_stream.get("duration")) or 0.0,
        width=int(_float(video_stream.get("width")) or 0),
        height=int(_float(video_stream.get("height")) or 0),
        fps=_parse_fps(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/0"),
        video_bitrate_kbps=_kbps(video_stream.get("bit_rate") or format_data.get("bit_rate")),
        audio_bitrate_kbps=_kbps(audio_stream.get("bit_rate")),
        has_video=bool(video_stream),
        has_audio=bool(audio_stream),
        file_size_bytes=video_path.stat().st_size if video_path.exists() else 0,
    )


def _apply_batch_duplicate_findings(videos: list[dict[str, Any]]) -> None:
    for left_index, left in enumerate(videos):
        for right in videos[left_index + 1 :]:
            if not _metadata_looks_duplicate(left.get("media") or {}, right.get("media") or {}):
                continue
            _flag_duplicate_like(left, str(right.get("video_name") or "another output"))
            _flag_duplicate_like(right, str(left.get("video_name") or "another output"))


def _metadata_looks_duplicate(left: dict[str, object], right: dict[str, object]) -> bool:
    if not (left.get("probe_ok") and right.get("probe_ok")):
        return False
    if int(_float(left.get("width"))) != int(_float(right.get("width"))):
        return False
    if int(_float(left.get("height"))) != int(_float(right.get("height"))):
        return False
    if abs(_float(left.get("duration_sec")) - _float(right.get("duration_sec"))) > 0.15:
        return False
    if abs(_float(left.get("fps")) - _float(right.get("fps"))) > 0.05:
        return False
    if _relative_delta(left.get("video_bitrate_kbps"), right.get("video_bitrate_kbps")) > 0.03:
        return False
    if _relative_delta(left.get("file_size_bytes"), right.get("file_size_bytes")) > 0.03:
        return False
    return True


def _flag_duplicate_like(item: dict[str, Any], other_name: str) -> None:
    issues = list(item.get("issues") or [])
    issues.append(
        f"Video metadata closely matches {other_name}; inspect for duplicate render/story."
    )
    item["issues"] = _dedupe(issues)
    item["score"] = round(max(0.0, float(item.get("score") or 0.0) - 16.0), 2)
    item["publish_ready"] = False


def _relative_delta(left: object, right: object) -> float:
    left_value = _float(left)
    right_value = _float(right)
    baseline = max(abs(left_value), abs(right_value), 1.0)
    return abs(left_value - right_value) / baseline


def _media_quality_adjustments(
    probe: MediaProbe,
    issues: list[str],
    critical_failures: list[str],
    suggested_options: dict[str, object],
) -> float:
    penalty = 0.0
    if not probe.probe_ok:
        critical_failures.append("Video file could not be probed with ffprobe.")
        penalty += 20.0
        return penalty

    if not probe.has_video:
        critical_failures.append("Video stream is missing.")
        penalty += 20.0
    if not probe.has_audio:
        issues.append("Video has no audio stream.")
        penalty += 8.0
    if probe.duration_sec and probe.duration_sec > 45.0:
        issues.append("Video duration is above the compact short-news target; verify pacing manually.")
    if probe.width and probe.height and (probe.width, probe.height) != (1080, 1920):
        issues.append("Video resolution does not match the 1080x1920 short-form target.")
        penalty += 5.0
    if probe.fps and probe.fps < 24.0:
        issues.append("Video frame rate is below the short-form delivery floor.")
        penalty += 4.0
    if probe.video_bitrate_kbps and probe.video_bitrate_kbps < 1200.0:
        issues.append("Rendered video bitrate is low for a 1080x1920 output.")
        suggested_options.setdefault("render_crf", 18)
        suggested_options.setdefault("render_bitrate", "16M")
        penalty += 6.0
    if probe.audio_bitrate_kbps and probe.audio_bitrate_kbps < 128.0:
        issues.append("Audio bitrate is low for a published short video.")
        penalty += 4.0
    return penalty


def _float(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _kbps(value: object) -> float:
    return round(_float(value) / 1000.0, 3)


def _parse_fps(value: object) -> float:
    text = str(value or "0/0")
    if "/" not in text:
        return _float(text)
    numerator, denominator = text.split("/", 1)
    denom = _float(denominator)
    if denom <= 0:
        return 0.0
    return round(_float(numerator) / denom, 3)


def _dedupe(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _append_unique(videos: list[Path], seen: set[str], path: Path) -> None:
    key = str(path.resolve())
    if key in seen:
        return
    seen.add(key)
    videos.append(path)


def _write_reports(report: dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "local_video_benchmark.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "local_video_benchmark.md").write_text(
        _render_markdown(report),
        encoding="utf-8",
    )
    next_run = _next_run_options(report)
    if next_run:
        (output_dir / "local_video_next_run_options.json").write_text(
            json.dumps(next_run, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _next_run_options(report: dict[str, Any]) -> dict[str, object]:
    options: dict[str, object] = {}
    for item in report.get("videos", []) or []:
        if not isinstance(item, dict):
            continue
        suggested = item.get("suggested_options") or {}
        if isinstance(suggested, dict):
            options.update(suggested)
    if not options:
        return {}
    return {
        "source": "local_video_benchmark",
        "render_overlay_options": options,
    }


def _render_markdown(report: dict[str, Any]) -> str:
    summary = report.get("summary", {})
    lines = [
        "# Local Video Benchmark",
        "",
        f"Total inputs: {summary.get('total_inputs', 0)}",
        f"Scored: {summary.get('scored', 0)}",
        f"Publish ready: {summary.get('publish_ready', 0)}",
        f"Needs fix: {summary.get('needs_fix', 0)}",
        f"Failed inputs: {summary.get('failed_inputs', 0)}",
        "",
        "## Videos",
    ]
    videos = report.get("videos", []) or []
    if not videos:
        lines.append("- None")
    for item in videos:
        status = "PASS" if item.get("publish_ready") else "FAIL"
        lines.extend(
            [
                f"### {item.get('video_name', '')}",
                f"- Path: `{item.get('video_path', '')}`",
                f"- Score: **{float(item.get('score', 0.0)):.1f}/100**",
                f"- Status: **{status}**",
                "- Critical failures: "
                + _inline_list(item.get("critical_failures") or ["None"]),
                "- Issues: " + _inline_list(item.get("issues") or ["None"]),
                "- Suggested options: "
                + _inline_options(item.get("suggested_options") or {}),
                "- Media: " + _inline_media(item.get("media") or {}),
                "",
            ]
        )
    failed = report.get("failed_inputs", []) or []
    lines.append("## Failed Inputs")
    if not failed:
        lines.append("- None")
    for item in failed:
        lines.append(f"- `{item.get('path', '')}`: {item.get('error', '')}")
    lines.append("")
    return "\n".join(lines)


def _inline_list(values: Iterable[object]) -> str:
    return "; ".join(str(value) for value in values)


def _inline_options(values: dict[str, object]) -> str:
    if not values:
        return "None"
    return "; ".join(f"{key}={value}" for key, value in sorted(values.items()))


def _inline_media(values: dict[str, object]) -> str:
    if not values:
        return "Not probed"
    width = int(_float(values.get("width")))
    height = int(_float(values.get("height")))
    return (
        f"duration={_float(values.get('duration_sec')):.2f}s; "
        f"resolution={width}x{height}; "
        f"fps={_float(values.get('fps')):.2f}; "
        f"video={_float(values.get('video_bitrate_kbps')):.0f}kbps; "
        f"audio={_float(values.get('audio_bitrate_kbps')):.0f}kbps"
    )


def build_parser() -> argparse.ArgumentParser:
    """Return the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Score local rendered videos with the offline reference benchmark.",
    )
    parser.add_argument("paths", nargs="+", help="Video files or directories to score.")
    parser.add_argument(
        "--out-dir",
        default="benchmark_reports/local_video",
        help="Directory for JSON and Markdown reports.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``python -m scripts.benchmark.local_video``."""
    args = build_parser().parse_args(argv)
    report = asyncio.run(
        run_local_video_benchmark(args.paths, output_dir=args.out_dir)
    )
    summary = report["summary"]
    print(
        "Scored {scored} video(s), {publish_ready} publish-ready, "
        "{failed_inputs} failed input(s).".format(**summary)
    )
    return 0 if summary["scored"] > 0 else 1


if __name__ == "__main__":  # pragma: no cover - exercised through main tests.
    raise SystemExit(main())
