from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass, replace
from pathlib import Path
from typing import Any

from app.services.autonomous_video_workflow import AutonomousVideoWorkflowOptions


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run autonomous news-to-video workflow.")
    parser.add_argument("--article-id", action="append", type=int, default=[])
    parser.add_argument("--duration", default="medium_30")
    parser.add_argument("--template", default="tiktok_news")
    parser.add_argument("--resolution", default="1080x1920")
    parser.add_argument("--voice-id", default=None)
    parser.add_argument("--max-content-concurrent", type=int, default=1)
    parser.add_argument("--quality-threshold", type=float, default=86.0)
    parser.add_argument("--rerender-attempts", type=int, default=1)
    parser.add_argument("--max-quality-rounds", type=int, default=1)
    parser.add_argument("--report-dir", default=None)
    parser.add_argument("--overlay-options-json", default=None)
    parser.add_argument("--benchmark-report-dir", default=None)
    parser.add_argument("--loop-iterations", type=int, default=1)
    parser.add_argument(
        "--strict-reference-issues",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Require fixable benchmark issues to be resolved before publish-ready.",
    )
    parser.add_argument(
        "--fail-on-not-ready",
        action="store_true",
        help="Return exit code 2 when the final workflow payload is not publish-ready.",
    )
    return parser


def _load_overlay_options(path: str | None) -> dict[str, object]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Overlay options JSON must contain an object.")
    options = data.get("render_overlay_options", data)
    if not isinstance(options, dict):
        raise ValueError("render_overlay_options must be an object.")
    return dict(options)

def _options(args: argparse.Namespace) -> AutonomousVideoWorkflowOptions:
    overlay_options: dict[str, object] = {
        "ai_review_after_render": True,
        "ai_quality_threshold": float(args.quality_threshold),
        "ai_rerender_attempts": int(args.rerender_attempts),
        "strict_reference_issues": bool(args.strict_reference_issues),
    }
    overlay_options.update(_load_overlay_options(args.overlay_options_json))
    return AutonomousVideoWorkflowOptions(
        duration=args.duration,
        template=args.template,
        max_content_concurrent=args.max_content_concurrent,
        render_resolution=args.resolution,
        voice_id=args.voice_id,
        max_quality_rounds=args.max_quality_rounds,
        render_overlay_options=overlay_options,
    )


def outcome_payload(outcome: object) -> dict[str, Any]:
    if is_dataclass(outcome):
        return asdict(outcome)
    if isinstance(outcome, dict):
        return dict(outcome)
    return {"result": str(outcome)}


def _count(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    return len(value) if isinstance(value, list) else 0

def _final_video_paths(payload: dict[str, Any]) -> list[str]:
    gates = payload.get("quality_gates") or {}
    if not isinstance(gates, dict):
        return []
    paths: list[str] = []
    for value in gates.values():
        if not isinstance(value, dict):
            continue
        path = str(value.get("final_video_path") or "").strip()
        if path:
            paths.append(path)
    return paths

def _benchmark_report_paths(report_dir: Path) -> dict[str, str]:
    return {
        "json": str(report_dir / "local_video_benchmark.json"),
        "markdown": str(report_dir / "local_video_benchmark.md"),
    }

def _next_run_options_payload(payload: dict[str, Any]) -> dict[str, object]:
    overlay_options: dict[str, object] = {}
    recommendations = payload.get("improvement_recommendations") or []
    if not isinstance(recommendations, list):
        recommendations = []
    for item in recommendations:
        if isinstance(item, dict) and item.get("scope") == "render_settings":
            suggested = item.get("suggested_options") or {}
            if isinstance(suggested, dict):
                overlay_options.update(suggested)
    overlay_options.update(_benchmark_next_run_options(payload))
    if not overlay_options:
        return {}
    return {
        "source": "autonomous_workflow_recommendations",
        "render_overlay_options": overlay_options,
    }

def _benchmark_next_run_options(payload: dict[str, Any]) -> dict[str, object]:
    benchmark = payload.get("local_video_benchmark") or {}
    if not isinstance(benchmark, dict):
        return {}
    videos = benchmark.get("videos") or []
    if not isinstance(videos, list):
        return {}

    from app.services.reference_style_benchmark import sanitize_benchmark_fixes

    options: dict[str, object] = {}
    for item in videos:
        if not isinstance(item, dict):
            continue
        suggested = item.get("suggested_options") or {}
        if isinstance(suggested, dict):
            options.update(sanitize_benchmark_fixes(suggested))
    return options

def _improvement_backlog_payload(payload: dict[str, Any]) -> dict[str, object]:
    recommendations = payload.get("improvement_recommendations") or []
    if not isinstance(recommendations, list):
        return {}
    items: list[dict[str, object]] = []
    for item in recommendations:
        if not isinstance(item, dict) or item.get("scope") == "render_settings":
            continue
        message = str(item.get("message") or "").strip()
        if not message:
            continue
        video_ids = [int(value) for value in item.get("video_ids") or []]
        backlog_item: dict[str, object] = {
            "scope": str(item.get("scope") or "workflow"),
            "message": message,
            "video_ids": video_ids,
        }
        suggested = item.get("suggested_options") or {}
        if isinstance(suggested, dict) and suggested:
            backlog_item["suggested_options"] = dict(suggested)
        items.append(backlog_item)
    if not items:
        return {}
    return {
        "source": "autonomous_workflow_recommendations",
        "review_policy": "manual_code_or_prompt_review_required",
        "items": items,
    }

def _merge_next_run_options(
    options: AutonomousVideoWorkflowOptions,
    payload: dict[str, Any],
) -> AutonomousVideoWorkflowOptions:
    next_run = _next_run_options_payload(payload)
    overlay = next_run.get("render_overlay_options") if isinstance(next_run, dict) else None
    if not isinstance(overlay, dict) or not overlay:
        return options
    merged = dict(options.render_overlay_options)
    merged.update(overlay)
    return replace(options, render_overlay_options=merged)

def _is_publish_ready(payload: dict[str, Any]) -> bool:
    ready = payload.get("publish_ready_video_ids") or []
    needs_improvement = payload.get("needs_improvement_video_ids") or []
    render_failed = payload.get("render_failed_video_ids") or []
    return bool(ready) and not needs_improvement and not render_failed

def _loop_stopped_reason(payload: dict[str, Any], *, exhausted: bool) -> str:
    if _is_publish_ready(payload):
        return "publish_ready"
    if exhausted:
        return "max_iterations"
    return "needs_improvement"

def exit_code_for_payload(payload: dict[str, Any], *, fail_on_not_ready: bool = False) -> int:
    if fail_on_not_ready and not _is_publish_ready(payload):
        return 2
    return 0


def render_markdown_report(payload: dict[str, Any]) -> str:
    lines = [
        "# Autonomous Workflow Report",
        "",
        f"Articles: {_count(payload, 'crawled_article_ids')}",
        f"Content jobs: {_count(payload, 'content_job_ids')}",
        f"Draft videos: {_count(payload, 'draft_video_ids')}",
        f"Rendered videos: {_count(payload, 'rendered_video_ids')}",
        f"Publish-ready videos: {_count(payload, 'publish_ready_video_ids')}",
        f"Needs improvement: {_count(payload, 'needs_improvement_video_ids')}",
        f"Render failures: {_count(payload, 'render_failed_video_ids')}",
        "",
        "## Recommendations",
    ]
    recommendations = payload.get("improvement_recommendations") or []
    if isinstance(recommendations, list) and recommendations:
        for item in recommendations:
            if not isinstance(item, dict):
                continue
            scope = str(item.get("scope", "workflow"))
            message = str(item.get("message", ""))
            lines.append(f"- [{scope}] {message}")
    else:
        lines.append("- No follow-up recommendations.")
    next_run_options = payload.get("next_run_options") or {}
    if isinstance(next_run_options, dict) and next_run_options:
        overlay = next_run_options.get("render_overlay_options") or {}
        count = len(overlay) if isinstance(overlay, dict) else 0
        lines.extend(["", "## Next-run options", f"Safe render option updates: {count}"])
    backlog = payload.get("improvement_backlog") or {}
    if isinstance(backlog, dict):
        items = backlog.get("items") or []
        if isinstance(items, list) and items:
            lines.extend(["", "## Improvement backlog", f"Code/prompt review items: {len(items)}"])
            for item in items:
                if not isinstance(item, dict):
                    continue
                scope = str(item.get("scope", "workflow"))
                message = str(item.get("message", ""))
                lines.append(f"- [{scope}] {message}")
    benchmark = payload.get("local_video_benchmark") or {}
    if isinstance(benchmark, dict):
        summary = benchmark.get("summary") or {}
        if isinstance(summary, dict) and summary:
            lines.extend(
                [
                    "",
                    "## Local Video Benchmark",
                    f"Benchmark scored: {summary.get('scored', 0)}",
                    f"Benchmark publish-ready: {summary.get('publish_ready', 0)}",
                    f"Benchmark needs fix: {summary.get('needs_fix', 0)}",
                    f"Benchmark failed inputs: {summary.get('failed_inputs', 0)}",
                ]
            )
    errors = payload.get("errors") or []
    if isinstance(errors, list) and errors:
        lines.extend(["", "## Errors"])
        lines.extend(f"- {error}" for error in errors)
    return "\n".join(lines) + "\n"

def write_workflow_reports(payload: dict[str, Any], report_dir: Path) -> dict[str, str]:
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / "autonomous_workflow_report.json"
    md_path = report_dir / "autonomous_workflow_report.md"
    paths = {"json": str(json_path), "markdown": str(md_path)}
    next_run_options = _next_run_options_payload(payload)
    if next_run_options:
        next_path = report_dir / "autonomous_workflow_next_run_options.json"
        payload["next_run_options"] = next_run_options
        next_path.write_text(
            json.dumps(next_run_options, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        paths["next_run_options"] = str(next_path)
    improvement_backlog = _improvement_backlog_payload(payload)
    if improvement_backlog:
        from scripts.plan_autonomous_improvements import write_improvement_plan

        backlog_path = report_dir / "autonomous_workflow_improvement_backlog.json"
        payload["improvement_backlog"] = improvement_backlog
        backlog_path.write_text(
            json.dumps(improvement_backlog, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        paths["improvement_backlog"] = str(backlog_path)
        improvement_plan_paths = write_improvement_plan(backlog_path, report_dir)
        payload["improvement_plan_paths"] = improvement_plan_paths
        paths["improvement_plan_json"] = improvement_plan_paths["json"]
        paths["improvement_plan_markdown"] = improvement_plan_paths["markdown"]
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(payload), encoding="utf-8")
    return paths

def _attach_benchmark_if_requested(
    payload: dict[str, Any],
    *,
    args: argparse.Namespace,
    options: AutonomousVideoWorkflowOptions,
) -> None:
    if not args.benchmark_report_dir:
        return
    from scripts.benchmark.local_video import run_local_video_benchmark

    benchmark_dir = Path(args.benchmark_report_dir)
    payload["local_video_benchmark"] = asyncio.run(
        run_local_video_benchmark(
            _final_video_paths(payload),
            output_dir=benchmark_dir,
            render_options=options.render_overlay_options,
        )
    )
    payload["benchmark_report_paths"] = _benchmark_report_paths(benchmark_dir)

def _run_once(
    workflow: object,
    *,
    article_ids: list[int],
    options: AutonomousVideoWorkflowOptions,
) -> dict[str, Any]:
    async def _run() -> object:
        if article_ids:
            return await workflow.run_from_articles(article_ids, options=options)
        return await workflow.run_from_crawl(options)

    return outcome_payload(asyncio.run(_run()))

def run_with_workflow(workflow: object, argv: Sequence[str] | None = None) -> dict[str, Any]:
    args = build_parser().parse_args(list(argv or []))
    options = _options(args)
    article_ids = [int(item) for item in args.article_id if int(item) > 0]
    max_iterations = max(1, min(10, int(args.loop_iterations or 1)))

    iterations: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}
    for index in range(max_iterations):
        payload = _run_once(workflow, article_ids=article_ids, options=options)
        _attach_benchmark_if_requested(payload, args=args, options=options)
        iterations.append(dict(payload))
        if not article_ids:
            article_ids = [int(item) for item in payload.get("crawled_article_ids", []) or []]
        if _is_publish_ready(payload):
            break
        if index < max_iterations - 1:
            options = _merge_next_run_options(options, payload)

    if max_iterations > 1:
        payload["workflow_iterations"] = iterations
        payload["loop_iterations_run"] = len(iterations)
        payload["loop_stopped_reason"] = _loop_stopped_reason(
            payload,
            exhausted=len(iterations) >= max_iterations,
        )
    if args.report_dir:
        payload["report_paths"] = write_workflow_reports(payload, Path(args.report_dir))
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    from app.bootstrap import build_app_context

    args = list(argv or [])
    if any(item in {"-h", "--help"} for item in args):
        build_parser().parse_args(args)
    parsed_args = build_parser().parse_args(args)
    context = build_app_context()
    try:
        workflow = getattr(context, "autonomous_workflow_service", None)
        if workflow is None:
            raise SystemExit("Autonomous workflow service is not available.")
        payload = run_with_workflow(workflow, args)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return exit_code_for_payload(
            payload,
            fail_on_not_ready=bool(parsed_args.fail_on_not_ready),
        )
    finally:
        context.dispose()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
