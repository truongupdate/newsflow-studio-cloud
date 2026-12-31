
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.auto_translate.defaults import DEFAULT_AUTO_TRANSLATE_CONFIG
from app.core.services.ffmpeg_service import FfmpegService

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
AutoTranslateVideoLoop = None
load_or_create_config = None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the full multilingual auto-translate/dub/subtitle workflow for every video in a folder."
    )
    parser.add_argument("--input-dir", required=True, help="Folder containing input videos")
    parser.add_argument(
        "--output-dir",
        default="",
        help="Root output folder. Defaults to <input-dir>/_auto_translate_outputs",
    )
    parser.add_argument(
        "--target-language",
        default="vi",
        help="Target language code, for example vi/en/ja/ko/zh",
    )
    parser.add_argument("--source-language", default="", help="Optional manual source language override")
    parser.add_argument("--max-rounds", type=int, default=4, help="Max retry/evaluation rounds for each video")
    parser.add_argument(
        "--batch-passes",
        type=int,
        default=1,
        help="Run the whole folder up to N times, carrying shared QA improvements between videos/passes.",
    )
    parser.add_argument("--limit", type=int, default=0, help="Only process the first N videos")
    parser.add_argument("--start-at", default="", help="Skip videos until this filename is reached")
    parser.add_argument(
        "--skip-passed",
        action="store_true",
        help="Skip videos with an existing passed report",
    )
    parser.add_argument(
        "--auto-improve",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Retry and optimize when evaluation fails",
    )
    parser.add_argument("--probe-only", action="store_true", help="Only validate that every input video is readable by ffprobe")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg binary path")
    parser.add_argument("--ffprobe", default="ffprobe", help="FFprobe binary path")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    args = parse_args(argv)
    input_dir = Path(args.input_dir).expanduser()
    if not input_dir.exists() or not input_dir.is_dir():
        print(f"Input folder does not exist: {input_dir}", file=sys.stderr)
        return 2

    output_root = Path(args.output_dir).expanduser() if args.output_dir else input_dir / "_auto_translate_outputs"
    output_root.mkdir(parents=True, exist_ok=True)
    manifest_path = output_root / "batch_report.json"
    markdown_path = output_root / "batch_report.md"
    videos = _video_files(input_dir)
    if args.start_at:
        videos = _slice_starting_at(videos, args.start_at)
    if args.limit and args.limit > 0:
        videos = videos[: args.limit]

    ffmpeg = FfmpegService(args.ffmpeg, args.ffprobe)
    started = time.monotonic()
    max_batch_passes = max(1, min(20, int(args.batch_passes or 1)))
    batch_passes: list[dict[str, Any]] = []
    shared_config: dict[str, Any] = {}
    shared_improvements: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    stopped_reason = "max_passes"
    print(f"Found {len(videos)} video(s). Output root: {output_root}")

    for pass_index in range(1, max_batch_passes + 1):
        if max_batch_passes > 1:
            print(f"Batch pass {pass_index}/{max_batch_passes} shared_overrides={len(shared_config)}")
        rows, pass_improvements = _run_batch_pass(
            videos,
            args=args,
            ffmpeg=ffmpeg,
            output_root=output_root,
            manifest_path=manifest_path,
            markdown_path=markdown_path,
            started=started,
            input_dir=input_dir,
            pass_index=pass_index,
            batch_passes=batch_passes,
            shared_config=shared_config,
            shared_improvements=shared_improvements,
        )
        pass_report = _build_report(rows, started_at=started, input_dir=input_dir, output_root=output_root)
        batch_passes.append(_batch_pass_payload(pass_index, pass_report, pass_improvements))
        summary = pass_report["summary"]
        if not summary["failed"] and not summary["needs_improvement_count"]:
            stopped_reason = "stable"
            break
        if pass_index >= max_batch_passes:
            stopped_reason = "max_passes"
            break
        if not pass_improvements:
            stopped_reason = "no_new_improvements"
            break

    report = _write_manifest(
        manifest_path,
        markdown_path,
        rows,
        started_at=started,
        input_dir=input_dir,
        output_root=output_root,
        batch_passes=batch_passes,
        batch_loop=_batch_loop_payload(
            requested_passes=max_batch_passes,
            passes_run=len(batch_passes),
            stopped_reason=stopped_reason,
            shared_config=shared_config,
            shared_improvements=shared_improvements,
        ),
    )
    summary = report["summary"]
    print(
        "Done. passes={passes_run} reason={reason} OK={passed_or_ok} needs_improvement={needs_improvement_count} failed={failed} report={json_path} md={md_path}".format(
            passes_run=len(batch_passes),
            reason=stopped_reason,
            passed_or_ok=summary["passed_or_ok"],
            needs_improvement_count=summary["needs_improvement_count"],
            failed=summary["failed"],
            json_path=manifest_path,
            md_path=markdown_path,
        )
    )
    return 1 if summary["failed"] or summary["needs_improvement_count"] else 0


def _run_batch_pass(
    videos: list[Path],
    *,
    args: argparse.Namespace,
    ffmpeg: FfmpegService,
    output_root: Path,
    manifest_path: Path,
    markdown_path: Path,
    started: float,
    input_dir: Path,
    pass_index: int,
    batch_passes: list[dict[str, Any]],
    shared_config: dict[str, Any],
    shared_improvements: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    pass_improvements: list[dict[str, Any]] = []
    for index, video in enumerate(videos, start=1):
        row = _run_one_video(
            index,
            video,
            total=len(videos),
            args=args,
            ffmpeg=ffmpeg,
            output_root=output_root,
            pass_index=pass_index,
            shared_config=shared_config,
        )
        improvements = _apply_shared_improvements(shared_config, _as_string_list(row.get("remaining_issues")))
        if improvements:
            row["batch_improvements_after_video"] = improvements
            for item in improvements:
                record = dict(item)
                record.update({"pass_index": pass_index, "index": index, "input_video": str(video)})
                pass_improvements.append(record)
                shared_improvements.append(record)
        rows.append(row)
        _write_manifest(
            manifest_path,
            markdown_path,
            rows,
            started_at=started,
            input_dir=input_dir,
            output_root=output_root,
            batch_passes=batch_passes,
            batch_loop=_batch_loop_payload(
                requested_passes=max(1, int(args.batch_passes or 1)),
                passes_run=max(pass_index - 1, 0),
                stopped_reason="running",
                shared_config=shared_config,
                shared_improvements=shared_improvements,
            ),
        )
    return rows, pass_improvements


def _run_one_video(
    index: int,
    video: Path,
    *,
    total: int,
    args: argparse.Namespace,
    ffmpeg: FfmpegService,
    output_root: Path,
    pass_index: int,
    shared_config: dict[str, Any],
) -> dict[str, Any]:
    video_output = output_root / _safe_video_dir_name(video)
    report_json = video_output / "report" / "evaluation_best.json"
    if args.skip_passed and _report_passed(report_json):
        print(f"[{index}/{total}] pass={pass_index} SKIP passed: {video.name}")
        return _manifest_row(index, video, video_output, status="skipped_passed", report_json=report_json, pass_index=pass_index)

    print(f"[{index}/{total}] pass={pass_index} {video.name}")
    try:
        metadata = ffmpeg.probe_video(str(video), require_audio=False)
        if not metadata.duration or not metadata.width or not metadata.height:
            raise RuntimeError("ffprobe did not return valid duration/resolution")
        if args.probe_only:
            return _manifest_row(
                index,
                video,
                video_output,
                status="probe_ok",
                pass_index=pass_index,
                duration=float(metadata.duration or 0.0),
                width=int(metadata.width or 0),
                height=int(metadata.height or 0),
                fps=float(metadata.fps or 0.0),
                has_audio=bool(getattr(metadata, "has_audio", False)),
            )

        video_output.mkdir(parents=True, exist_ok=True)
        loop_cls, load_config = _workflow_dependencies()
        config = _merge_config(load_config(video_output))
        config.update(
            {
                "target_language": args.target_language,
                "source_language": args.source_language,
                "reuse_asr_transcript_cache": True,
                "tts_reuse_cache": True,
            }
        )
        config.update(shared_config)
        loop = loop_cls(
            input_video=str(video),
            output_dir=video_output,
            max_rounds=args.max_rounds,
            auto_improve=bool(args.auto_improve),
            config=config,
            ffmpeg_path=args.ffmpeg,
            ffprobe_path=args.ffprobe,
            on_log=lambda message: print(f"    {message}"),
        )
        result = loop.run()
        return _manifest_row(
            index,
            video,
            video_output,
            status="passed" if result.passed else "completed_not_passed",
            pass_index=pass_index,
            final_video=Path(result.final_video),
            report_json=Path(result.report_json),
            report_txt=Path(result.report_txt),
            score=float(result.best_score),
            rounds=int(result.rounds_run),
            passed=bool(result.passed),
            remaining_issues=list(result.remaining_issues),
            fixed_issues=list(result.fixed_issues),
            shared_config_used=dict(shared_config),
        )
    except Exception as exc:
        print(f"    FAILED: {exc}", file=sys.stderr)
        return _manifest_row(index, video, video_output, status="failed", error=str(exc), pass_index=pass_index)


def _apply_shared_improvements(shared_config: dict[str, Any], issues: list[str]) -> list[dict[str, Any]]:
    if not issues:
        return []
    issue_set = set(issues)
    working = _merge_config(shared_config)
    changes: list[dict[str, Any]] = []

    def update_option(key: str, value: Any, *, issue: str, reason: str) -> None:
        previous = working.get(key)
        if previous == value:
            return
        working[key] = value
        shared_config[key] = value
        changes.append(
            {
                "issue": issue,
                "option": key,
                "previous": previous,
                "updated": value,
                "reason": reason,
            }
        )

    text_issue = _first_issue(issue_set, "original_text_not_clean", "original_text_not_blurred")
    if text_issue:
        update_option(
            "ocr_sample_interval",
            round(max(0.25, float(working.get("ocr_sample_interval") or 0.5) * 0.75), 4),
            issue=text_issue,
            reason="sample source text more densely for the next videos",
        )
        update_option(
            "bbox_padding",
            min(24, int(working.get("bbox_padding") or 16) + 2),
            issue=text_issue,
            reason="cover subtitle/logo boxes with a little more margin",
        )
        update_option(
            "blur_strength",
            min(60, int(working.get("blur_strength") or 18) + 6),
            issue=text_issue,
            reason="make old-text removal more robust across varied uploads",
        )
        update_option(
            "post_render_ocr_eval",
            True,
            issue=text_issue,
            reason="verify old text after render when the batch exposes cleanup misses",
        )

    voice_issue = _first_issue(issue_set, "voice_too_long", "target_voice_not_synced")
    if voice_issue:
        update_option(
            "tts_speed_min",
            round(min(1.16, max(float(working.get("tts_speed_min") or 1.05) + 0.03, 1.08)), 4),
            issue=voice_issue,
            reason="nudge synthesized speech faster without making it unnatural",
        )
        update_option(
            "tts_speed_max",
            round(min(1.24, max(float(working.get("tts_speed_max") or 1.18) + 0.04, 1.2)), 4),
            issue=voice_issue,
            reason="allow difficult segments a slightly wider sync budget",
        )
        update_option(
            "translation_chars_per_second",
            round(max(8.8, float(working.get("translation_chars_per_second") or 11.5) * 0.94), 4),
            issue=voice_issue,
            reason="prefer shorter translated lines after voice sync failures",
        )
        update_option(
            "translation_words_per_second",
            round(max(1.85, float(working.get("translation_words_per_second") or 2.35) * 0.96), 4),
            issue=voice_issue,
            reason="compress translated narration timing for the next videos",
        )
        update_option(
            "translation_max_speech_duration_ratio",
            round(max(0.92, float(working.get("translation_max_speech_duration_ratio") or 1.05) - 0.03), 4),
            issue=voice_issue,
            reason="keep translated speech closer to the original segment duration",
        )
        update_option(
            "subtitle_max_chars_per_line",
            max(24, int(working.get("subtitle_max_chars_per_line") or 32) - 4),
            issue=voice_issue,
            reason="shorter subtitle lines usually pair better with shorter narration",
        )

    subtitle_issue = _first_issue(issue_set, "missing_subtitles", "target_subtitle_not_burned")
    if subtitle_issue:
        update_option(
            "subtitle_max_chars_per_line",
            max(24, int(working.get("subtitle_max_chars_per_line") or 32) - 2),
            issue=subtitle_issue,
            reason="make subtitle rendering less likely to overflow or be clipped",
        )

    if "audio_quality_low" in issue_set:
        update_option("ducking_db", -20, issue="audio_quality_low", reason="lower source bed under the dubbed voice")
        update_option("audio_bitrate", "192k", issue="audio_quality_low", reason="keep output audio encode quality stable")

    video_issue = _first_issue(issue_set, "video_quality_low", "resolution_mismatch", "fps_mismatch")
    if video_issue:
        update_option(
            "render_crf",
            max(16, int(working.get("render_crf") or 20) - 2),
            issue=video_issue,
            reason="raise render quality when batch QA flags visual degradation",
        )
        update_option(
            "render_preset",
            "medium",
            issue=video_issue,
            reason="prefer stable encode settings for repeated batch renders",
        )
    return changes


def _workflow_dependencies():
    global AutoTranslateVideoLoop, load_or_create_config
    if AutoTranslateVideoLoop is None or load_or_create_config is None:
        from app.core.auto_translate_video import AutoTranslateVideoLoop as real_loop
        from app.core.auto_translate_video import load_or_create_config as real_load_config

        if AutoTranslateVideoLoop is None:
            AutoTranslateVideoLoop = real_loop
        if load_or_create_config is None:
            load_or_create_config = real_load_config
    return AutoTranslateVideoLoop, load_or_create_config


def _merge_config(config: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_AUTO_TRANSLATE_CONFIG)
    if config:
        merged.update(config)
    return merged


def _first_issue(issue_set: set[str], *candidates: str) -> str:
    for issue in candidates:
        if issue in issue_set:
            return issue
    return ""


def _batch_pass_payload(pass_index: int, report: dict[str, Any], improvements: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "pass_index": pass_index,
        "summary": report.get("summary", {}),
        "improvement_count": len(improvements),
        "improvements": improvements,
    }


def _batch_loop_payload(
    *,
    requested_passes: int,
    passes_run: int,
    stopped_reason: str,
    shared_config: dict[str, Any],
    shared_improvements: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "requested_passes": int(requested_passes),
        "passes_run": int(passes_run),
        "stopped_reason": stopped_reason,
        "shared_overrides": dict(shared_config),
        "shared_improvements": list(shared_improvements),
    }


def _video_files(input_dir: Path) -> list[Path]:
    return sorted(
        [path for path in input_dir.iterdir() if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS],
        key=lambda path: path.name.casefold(),
    )


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _slice_starting_at(videos: list[Path], start_at: str) -> list[Path]:
    needle = start_at.casefold()
    for index, video in enumerate(videos):
        if needle in video.name.casefold():
            return videos[index:]
    return videos


def _safe_video_dir_name(video: Path) -> str:
    stem = "".join(char if char.isalnum() or char in "._-" else "_" for char in video.stem).strip("._")
    digest = _short_hash(str(video.resolve()).lower())
    return f"{(stem or 'video')[:48]}_{digest}"


def _short_hash(value: str) -> str:
    import hashlib

    return hashlib.sha1(value.encode("utf-8", "ignore")).hexdigest()[:10]


def _report_passed(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return bool(data.get("passed"))


def _manifest_row(index: int, video: Path, output_dir: Path, *, status: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "index": index,
        "status": status,
        "input_video": str(video),
        "output_dir": str(output_dir),
    }
    for key, value in extra.items():
        if isinstance(value, Path):
            row[key] = str(value)
        else:
            row[key] = value
    return row


def _build_report(rows: list[dict[str, Any]], *, started_at: float, input_dir: Path, output_root: Path) -> dict[str, Any]:
    elapsed = max(0.0, time.monotonic() - started_at)
    status_counts = Counter(str(item.get("status") or "unknown") for item in rows)
    score_values = [float(item["score"]) for item in rows if isinstance(item.get("score"), (int, float))]
    round_values = [int(item["rounds"]) for item in rows if isinstance(item.get("rounds"), (int, float))]
    remaining_issues = Counter(issue for item in rows for issue in _as_string_list(item.get("remaining_issues")))
    errors = Counter(str(item.get("error") or "") for item in rows if item.get("error"))
    needs_improvement_videos = [
        {
            "index": item.get("index"),
            "input_video": item.get("input_video", ""),
            "status": item.get("status", ""),
            "score": item.get("score"),
            "rounds": item.get("rounds"),
            "remaining_issues": _as_string_list(item.get("remaining_issues")),
            "error": item.get("error", ""),
            "output_dir": item.get("output_dir", ""),
            "final_video": item.get("final_video", ""),
            "report_json": item.get("report_json", ""),
        }
        for item in rows
        if str(item.get("status")) in {"completed_not_passed", "failed"}
    ]
    score_count = len(score_values)
    passed = int(status_counts.get("passed", 0))
    probe_ok = int(status_counts.get("probe_ok", 0))
    skipped_passed = int(status_counts.get("skipped_passed", 0))
    completed_not_passed = int(status_counts.get("completed_not_passed", 0))
    failed = int(status_counts.get("failed", 0))
    needs_improvement_count = completed_not_passed + failed
    summary = {
        "input_dir": str(input_dir),
        "output_root": str(output_root),
        "video_count": len(rows),
        "passed": passed,
        "probe_ok": probe_ok,
        "skipped_passed": skipped_passed,
        "completed_not_passed": completed_not_passed,
        "failed": failed,
        "needs_improvement_count": needs_improvement_count,
        "passed_or_ok": passed + probe_ok + skipped_passed,
        "score_count": score_count,
        "average_score": round(mean(score_values), 2) if score_values else None,
        "best_score": round(max(score_values), 2) if score_values else None,
        "worst_score": round(min(score_values), 2) if score_values else None,
        "average_rounds": round(mean(round_values), 2) if round_values else None,
        "status_counts": dict(status_counts),
        "common_remaining_issues": [
            {"issue": issue, "count": count}
            for issue, count in remaining_issues.most_common(12)
        ],
        "common_errors": [
            {"error": error, "count": count}
            for error, count in errors.most_common(12)
        ],
        "needs_improvement_videos": needs_improvement_videos,
        "elapsed_seconds": round(elapsed, 3),
    }
    return {
        "generated_at": _now(),
        "input_dir": str(input_dir),
        "output_root": str(output_root),
        "elapsed_seconds": round(elapsed, 3),
        "processed": len(rows),
        "passed_or_ok": summary["passed_or_ok"],
        "failed": failed,
        "needs_improvement_count": needs_improvement_count,
        "summary": summary,
        "needs_improvement_videos": needs_improvement_videos,
        "videos": rows,
    }


def _write_manifest(
    json_path: Path,
    markdown_path: Path,
    rows: list[dict[str, Any]],
    *,
    started_at: float,
    input_dir: Path,
    output_root: Path,
    batch_passes: list[dict[str, Any]] | None = None,
    batch_loop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report = _build_report(rows, started_at=started_at, input_dir=input_dir, output_root=output_root)
    if batch_passes is not None:
        report["batch_passes"] = list(batch_passes)
    if batch_loop is not None:
        report["batch_loop"] = dict(batch_loop)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path.write_text(_render_markdown_report(report), encoding="utf-8")
    return report


def _render_markdown_report(report: dict[str, Any]) -> str:
    summary = report.get("summary", {})
    lines = [
        "# Folder Auto-Translate Report",
        "",
        f"Input dir: `{report.get('input_dir', '')}`",
        f"Output root: `{report.get('output_root', '')}`",
        f"Elapsed seconds: {summary.get('elapsed_seconds', 0)}",
        "",
        "## Summary",
        f"- Videos: {summary.get('video_count', 0)}",
        f"- Passed: {summary.get('passed', 0)}",
        f"- Probe ok: {summary.get('probe_ok', 0)}",
        f"- Skipped passed: {summary.get('skipped_passed', 0)}",
        f"- Completed not passed: {summary.get('completed_not_passed', 0)}",
        f"- Failed: {summary.get('failed', 0)}",
        f"- Needs improvement: {summary.get('needs_improvement_count', 0)}",
        f"- Average score: {summary.get('average_score', 'n/a')}",
        f"- Best score: {summary.get('best_score', 'n/a')}",
        f"- Worst score: {summary.get('worst_score', 'n/a')}",
        f"- Average rounds: {summary.get('average_rounds', 'n/a')}",
    ]
    batch_loop = report.get("batch_loop") or {}
    if isinstance(batch_loop, dict) and batch_loop:
        overrides = batch_loop.get("shared_overrides") or {}
        improvements = batch_loop.get("shared_improvements") or []
        lines.extend(
            [
                "",
                "## Batch Loop",
                f"- Passes run: {batch_loop.get('passes_run', 0)} / {batch_loop.get('requested_passes', 1)}",
                f"- Stopped reason: {batch_loop.get('stopped_reason', '')}",
                f"- Shared override count: {len(overrides) if isinstance(overrides, dict) else 0}",
                f"- Shared improvement events: {len(improvements) if isinstance(improvements, list) else 0}",
            ]
        )
    lines.extend(["", "## Common Remaining Issues"])
    common_remaining_issues = summary.get("common_remaining_issues") or []
    if common_remaining_issues:
        for item in common_remaining_issues:
            if not isinstance(item, dict):
                continue
            lines.append(f"- {item.get('issue', '')}: {item.get('count', 0)}")
    else:
        lines.append("- None")
    lines.extend(["", "## Common Errors"])
    common_errors = summary.get("common_errors") or []
    if common_errors:
        for item in common_errors:
            if not isinstance(item, dict):
                continue
            lines.append(f"- {item.get('error', '')}: {item.get('count', 0)}")
    else:
        lines.append("- None")
    lines.extend(["", "## Videos"])
    videos = report.get("videos", []) or []
    if not videos:
        lines.append("- None")
        return "\n".join(lines) + "\n"
    lines.append("")
    lines.append("| # | File | Status | Score | Rounds | Remaining issues | Output |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for item in videos:
        issues = ", ".join(_as_string_list(item.get("remaining_issues"))) or "-"
        output_path = item.get("final_video") or item.get("output_dir") or ""
        score = item.get("score")
        score_text = f"{float(score):.1f}" if isinstance(score, (int, float)) else "-"
        rounds = item.get("rounds") if item.get("rounds") is not None else "-"
        lines.append(
            f"| {item.get('index', '')} | {_escape_md(str(item.get('input_video', '')))} | {item.get('status', '')} | {score_text} | {rounds} | {_escape_md(issues)} | {_escape_md(str(output_path))} |"
        )
    return "\n".join(lines) + "\n"


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _as_string_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item)]
    return []


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


if __name__ == "__main__":
    raise SystemExit(main())
