from __future__ import annotations

import html
import json
import os
import shutil
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.cache_manager import write_json


class ReportWriter:
    def write_video_report(
        self,
        *,
        video_dir: str | Path,
        video_path: str | Path,
        final_output: str | Path,
        status: str,
        attempts: list[dict[str, Any]],
        original_info: dict[str, Any],
        saved_config: dict[str, Any],
        batch_index: int,
        total_videos: int,
    ) -> dict[str, Any]:
        video_dir = Path(video_dir)
        final_dir = video_dir / "final"
        final_dir.mkdir(parents=True, exist_ok=True)
        final_output_path = Path(final_output)
        stable_final = final_dir / f"{video_dir.name}_final.mp4"
        if final_output_path.exists() and final_output_path.is_file():
            if final_output_path.resolve() != stable_final.resolve():
                shutil.copy2(final_output_path, stable_final)
        else:
            stable_final = final_output_path
        latest_eval = _latest(attempts, "evaluation")
        latest_perf = _latest(attempts, "performance")
        report = {
            "generated_at": _now(),
            "video_index": batch_index,
            "total_videos": total_videos,
            "status": status,
            "input_video": str(video_path),
            "final_output": str(stable_final),
            "original_info": original_info,
            "output_info": {
                "path": str(stable_final),
                "duration": latest_eval.get("duration_output", 0),
                "resolution": latest_eval.get("resolution_output", ""),
                "fps": latest_eval.get("fps_output", 0),
                "has_audio": latest_eval.get("has_audio", False),
                "has_subtitle": latest_eval.get("subtitle_burned", False),
                "has_voice": latest_eval.get("has_voice", False),
            },
            "attempts": attempts,
            "quality": {
                "quality_score": latest_eval.get("quality_score", 0),
                "voice_synced": latest_eval.get("voice_sync_score", 0) >= 70,
                "subtitle_burned": latest_eval.get("subtitle_burned", False),
                "old_text_blurred": latest_eval.get("old_text_blur_score", 0) >= 70,
                "audio_ok": latest_eval.get("audio_score", 0) >= 60,
                "visual_ok": latest_eval.get("visual_score", 0) >= 45,
                "passed": latest_eval.get("passed", False),
                "problems": latest_eval.get("problems", []),
            },
            "speed": {
                "total_process_seconds": latest_perf.get("total_process_seconds", 0),
                "steps": latest_perf.get("steps", {}),
                "slowest_steps": latest_perf.get("slowest_steps", []),
                "bottlenecks": latest_perf.get("bottlenecks", []),
                "speed_ratio": latest_perf.get("speed_ratio", 0),
                "speed_score": latest_perf.get("speed_score", 0),
                "acceptable": latest_perf.get("acceptable", False),
                "cache_used": latest_perf.get("cache_used", []),
                "speed_improvement_percent": latest_perf.get("speed_improvement_percent", 0),
            },
            "auto_fixes": _collect_fixes(attempts),
            "workflow_notes": _collect_workflow_notes(attempts),
            "frames": latest_eval.get("frame_paths", []),
            "saved_config_used": saved_config,
            "conclusion": status,
        }
        write_json(final_dir / "report.json", report)
        (final_dir / "report.html").write_text(_video_report_html(report), encoding="utf-8")
        return report

    def write_batch_report(
        self,
        *,
        output_dir: str | Path,
        batch_state: dict[str, Any],
        videos: list[dict[str, Any]],
        started_at: float,
    ) -> dict[str, Any]:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        elapsed = max(0.0, time.monotonic() - started_at)
        passed = [item for item in videos if str(item.get("status")) == "PASSED"]
        manual = [
            item
            for item in videos
            if "MANUAL" in str(item.get("status")) or str(item.get("status")) == "NEED_MANUAL_CHECK"
        ]
        failed = [item for item in videos if item not in passed]
        durations = [(str(item.get("file") or ""), float(item.get("total_process_seconds") or 0)) for item in videos]
        slowest_steps = []
        for item in videos:
            slowest = item.get("slowest_step")
            if slowest:
                slowest_steps.append(str(slowest))
        report = {
            "generated_at": _now(),
            "batch_state": batch_state,
            "total_videos": len(videos),
            "passed_videos": len(passed),
            "failed_videos": len(failed),
            "manual_check_videos": len(manual),
            "total_batch_seconds": round(elapsed, 4),
            "average_video_seconds": round(elapsed / max(len(videos), 1), 4),
            "fastest_video": min(durations, key=lambda item: item[1])[0] if durations else "",
            "slowest_video": max(durations, key=lambda item: item[1])[0] if durations else "",
            "common_slowest_step": Counter(slowest_steps).most_common(1)[0][0] if slowest_steps else "",
            "total_retries": sum(max(0, int(item.get("attempts", 1)) - 1) for item in videos),
            "cache_used_count": sum(int(item.get("cache_used_count") or 0) for item in videos),
            "rollback_count": sum(int(item.get("rollback_count") or 0) for item in videos),
            "final_outputs": [item.get("output", "") for item in videos if item.get("output")],
            "quality_scores": {item.get("file", ""): item.get("quality_score", 0) for item in videos},
            "speed_scores": {item.get("file", ""): item.get("speed_score", 0) for item in videos},
            "manual_check_list": [item.get("file", "") for item in manual],
            "common_errors": Counter(error for item in videos for error in item.get("problems", [])).most_common(12),
            "auto_optimized_config": [item.get("auto_fixes", []) for item in videos if item.get("auto_fixes")],
            "long_term_suggestions": _long_term_suggestions(videos),
            "videos": videos,
        }
        write_json(output_dir / "batch_report.json", report)
        (output_dir / "batch_report.html").write_text(_batch_report_html(report), encoding="utf-8")
        write_json(output_dir / "batch_state.json", batch_state)
        return report


def _latest(attempts: list[dict[str, Any]], key: str) -> dict[str, Any]:
    for item in reversed(attempts):
        value = item.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _collect_fixes(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fixes: list[dict[str, Any]] = []
    for item in attempts:
        auto = item.get("auto_fixes")
        if isinstance(auto, dict):
            fixes.append({"attempt": item.get("attempt"), **auto})
    return fixes


def _collect_workflow_notes(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    markers = ("fallback", "encoder", "gpu encoder", "cache", "rollback")
    notes: list[dict[str, Any]] = []
    for item in attempts:
        workflow = item.get("workflow") or {}
        if not isinstance(workflow, dict):
            continue
        selected = []
        for line in workflow.get("logs") or []:
            text = str(line)
            if any(marker in text.lower() for marker in markers):
                selected.append(text)
        if selected:
            notes.append({"attempt": item.get("attempt"), "logs": selected[-20:]})
    return notes


def _video_report_html(report: dict[str, Any]) -> str:
    attempts_rows = []
    for item in report.get("attempts", []):
        evaluation = item.get("evaluation") or {}
        performance = item.get("performance") or {}
        attempts_rows.append(
            "<tr>"
            f"<td>{html.escape(str(item.get('attempt')))}</td>"
            f"<td>{html.escape(str(evaluation.get('quality_score', '')))}</td>"
            f"<td>{html.escape(str(performance.get('speed_score', '')))}</td>"
            f"<td>{html.escape(str(performance.get('speed_ratio', '')))}</td>"
            f"<td>{html.escape(', '.join(map(str, evaluation.get('problems', []))))}</td>"
            "</tr>"
        )
    report_dir = Path(str(report.get("final_output") or "")).parent
    frame_links = "".join(
        f"<li><a href='{html.escape(_relative_link(path, report_dir))}'>{html.escape(Path(path).name)}</a></li>"
        for path in report.get("frames", [])
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Video Report</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;margin:24px;line-height:1.45}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ddd;padding:8px}}th{{background:#f3f4f6;text-align:left}}code{{word-break:break-all}}</style></head>
<body>
<h1>Report: {html.escape(Path(str(report.get("input_video", ""))).name)}</h1>
<p><b>Status:</b> {html.escape(str(report.get("status")))} | <b>Final:</b> <code>{html.escape(str(report.get("final_output")))}</code></p>
<h2>Video gốc</h2><pre>{html.escape(json.dumps(report.get("original_info", {}), ensure_ascii=False, indent=2))}</pre>
<h2>Output cuối</h2><pre>{html.escape(json.dumps(report.get("output_info", {}), ensure_ascii=False, indent=2))}</pre>
<h2>Attempts</h2><table><tr><th>Attempt</th><th>Quality</th><th>Speed</th><th>Speed ratio</th><th>Problems</th></tr>{"".join(attempts_rows)}</table>
<h2>Đánh giá chất lượng</h2><pre>{html.escape(json.dumps(report.get("quality", {}), ensure_ascii=False, indent=2))}</pre>
<h2>Đánh giá tốc độ</h2><pre>{html.escape(json.dumps(report.get("speed", {}), ensure_ascii=False, indent=2))}</pre>
<h2>Auto fix</h2><pre>{html.escape(json.dumps(report.get("auto_fixes", []), ensure_ascii=False, indent=2))}</pre>
<h2>Workflow notes</h2><pre>{html.escape(json.dumps(report.get("workflow_notes", []), ensure_ascii=False, indent=2))}</pre>
<h2>Frame mẫu</h2><ul>{frame_links}</ul>
<h2>Kết luận</h2><p>{html.escape(str(report.get("conclusion")))}</p>
</body></html>"""


def _batch_report_html(report: dict[str, Any]) -> str:
    rows = []
    for item in report.get("videos", []):
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(item.get('index')))}</td>"
            f"<td>{html.escape(str(item.get('file')))}</td>"
            f"<td>{html.escape(str(item.get('status')))}</td>"
            f"<td>{html.escape(str(item.get('quality_score')))}</td>"
            f"<td>{html.escape(str(item.get('speed_score')))}</td>"
            f"<td><code>{html.escape(str(item.get('output')))}</code></td>"
            "</tr>"
        )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Batch Report</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;margin:24px;line-height:1.45}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ddd;padding:8px}}th{{background:#f3f4f6;text-align:left}}code{{word-break:break-all}}</style></head>
<body>
<h1>Batch Report</h1>
<p>Total: {report.get("total_videos")} | Passed: {report.get("passed_videos")} | Failed: {report.get("failed_videos")} | Manual: {report.get("manual_check_videos")}</p>
<p>Total time: {report.get("total_batch_seconds")}s | Avg/video: {report.get("average_video_seconds")}s | Common slow step: {html.escape(str(report.get("common_slowest_step")))}</p>
<table><tr><th>#</th><th>File</th><th>Status</th><th>Quality</th><th>Speed</th><th>Output</th></tr>{"".join(rows)}</table>
<h2>Lỗi thường gặp</h2><pre>{html.escape(json.dumps(report.get("common_errors", []), ensure_ascii=False, indent=2))}</pre>
<h2>Đề xuất tối ưu lâu dài</h2><ul>{"".join(f"<li>{html.escape(str(item))}</li>" for item in report.get("long_term_suggestions", []))}</ul>
</body></html>"""


def _relative_link(path: str, base_dir: Path) -> str:
    try:
        return Path(os.path.relpath(str(path), str(base_dir))).as_posix()
    except Exception:
        return Path(path).as_posix()


def _long_term_suggestions(videos: list[dict[str, Any]]) -> list[str]:
    suggestions: list[str] = []
    if any(item.get("speed_score", 100) < 75 for item in videos):
        suggestions.append("Bật cache OCR/TTS/dịch theo từng video và giữ retry chỉ chạy lại bước phụ thuộc lỗi.")
    if any("chữ gốc" in " ".join(item.get("problems", [])) for item in videos):
        suggestions.append("Lưu vùng subtitle cũ cố định theo kênh để giảm OCR và tăng độ che ổn định.")
    if any("voice" in " ".join(item.get("problems", [])).lower() for item in videos):
        suggestions.append("Giới hạn độ dài câu dịch và cache voice theo segment để voice sync ổn định hơn.")
    return suggestions or ["Cấu hình hiện tại ổn; tiếp tục theo dõi các video có speed_ratio cao."]


def _now() -> str:
    return datetime.now(UTC).isoformat()
