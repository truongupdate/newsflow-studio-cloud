from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

_SCOPE_GUIDANCE: dict[str, dict[str, list[str]]] = {
    "code_or_prompt_improvement": {
        "recommended_files": [
            "app_newsflow_legacy/services/script_service.py",
            "app_newsflow_legacy/services/content_job_pipeline.py",
            "app_newsflow_legacy/services/video_edit_planner.py",
            "app_newsflow_legacy/services/visual_service.py",
            "app_newsflow_legacy/services/reference_style_benchmark.py",
        ],
        "verify_commands": [
            "python -m pytest tests/unit/test_content_job_pipeline.py "
            "tests/unit/test_video_edit_planner.py tests/unit/test_autonomous_video_workflow.py -q",
        ],
    },
    "quality_reviewer": {
        "recommended_files": [
            "app_newsflow_legacy/services/video_quality_reviewer.py",
            "app_newsflow_legacy/services/reference_style_benchmark.py",
            "app_newsflow_legacy/services/video_pipeline_service.py",
        ],
        "verify_commands": [
            "python -m pytest tests/unit/test_video_quality_reviewer.py "
            "tests/unit/test_reference_style_benchmark.py "
            "tests/unit/test_video_pipeline_service.py -q",
        ],
    },
    "render_pipeline": {
        "recommended_files": [
            "app_newsflow_legacy/services/render_service.py",
            "app_newsflow_legacy/services/render_backend.py",
            "app_newsflow_legacy/services/video_pipeline_service.py",
        ],
        "verify_commands": [
            "python -m pytest tests/unit/test_render_service.py "
            "tests/unit/test_video_pipeline_service.py "
            "tests/unit/test_autonomous_video_workflow.py -q",
        ],
    },
    "workflow": {
        "recommended_files": [
            "app_newsflow_legacy/services/autonomous_video_workflow.py",
            "scripts/run_autonomous_video_workflow.py",
        ],
        "verify_commands": [
            "python -m pytest tests/unit/test_autonomous_video_workflow.py "
            "tests/unit/test_autonomous_workflow_cli.py -q",
        ],
    },
}


def build_improvement_plan(backlog: dict[str, Any]) -> dict[str, object]:
    """Build a deterministic code/prompt improvement plan from workflow backlog JSON."""
    items = _items(backlog)
    tasks = [_task_from_item(index, item) for index, item in enumerate(items, start=1)]
    return {
        "source": backlog.get("source") or "autonomous_workflow_improvement_backlog",
        "status": "needs_code_or_prompt_improvement" if tasks else "no_actionable_items",
        "review_policy": backlog.get("review_policy") or "manual_code_or_prompt_review_required",
        "tasks": tasks,
        "next_workflow_command": (
            "python scripts/run_autonomous_video_workflow.py --loop-iterations 3 "
            "--fail-on-not-ready --report-dir output/auto_workflow_goal"
        ),
    }


def write_improvement_plan(backlog_path: Path | str, output_dir: Path | str) -> dict[str, str]:
    backlog_file = Path(backlog_path)
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    backlog = json.loads(backlog_file.read_text(encoding="utf-8"))
    if not isinstance(backlog, dict):
        raise ValueError("Improvement backlog JSON must contain an object.")
    plan = build_improvement_plan(backlog)
    json_path = destination / "autonomous_workflow_improvement_plan.json"
    markdown_path = destination / "autonomous_workflow_improvement_plan.md"
    json_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path.write_text(render_markdown_plan(plan), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(markdown_path)}


def render_markdown_plan(plan: dict[str, object]) -> str:
    lines = [
        "# Autonomous Improvement Plan",
        "",
        f"Status: {plan.get('status', 'unknown')}",
        f"Review policy: {plan.get('review_policy', 'manual review required')}",
        "",
        "## Tasks",
    ]
    tasks = plan.get("tasks") or []
    if not isinstance(tasks, list) or not tasks:
        lines.append("- No actionable improvement items.")
    else:
        for task in tasks:
            if not isinstance(task, dict):
                continue
            lines.extend(
                [
                    f"### Task {task.get('id', '?')}: {task.get('scope', 'workflow')}",
                    str(task.get("message", "")),
                    "",
                    "Recommended files:",
                ]
            )
            lines.extend(f"- {item}" for item in task.get("recommended_files", []) or [])
            lines.append("")
            lines.append("Verify commands:")
            lines.extend(f"- `{item}`" for item in task.get("verify_commands", []) or [])
            lines.append("")
            prompt = str(task.get("next_agent_prompt", "")).strip()
            if prompt:
                lines.extend(["Next agent prompt:", prompt, ""])
    next_command = str(plan.get("next_workflow_command") or "").strip()
    if next_command:
        lines.extend(["## Next Workflow Command", f"`{next_command}`"])
    return "\n".join(lines).rstrip() + "\n"


def _task_from_item(index: int, item: dict[str, Any]) -> dict[str, object]:
    scope = str(item.get("scope") or "workflow")
    guidance = _SCOPE_GUIDANCE.get(scope, _SCOPE_GUIDANCE["workflow"])
    message = str(item.get("message") or "").strip()
    video_ids = _video_ids(item)
    return {
        "id": index,
        "scope": scope,
        "message": message,
        "video_ids": video_ids,
        "recommended_files": list(guidance["recommended_files"]),
        "verify_commands": list(guidance["verify_commands"]),
        "next_agent_prompt": _agent_prompt(scope=scope, message=message, video_ids=video_ids),
    }


def _items(backlog: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = backlog.get("items") or []
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict) and str(item.get("message") or "").strip():
            items.append(item)
    return items


def _video_ids(item: dict[str, Any]) -> list[int]:
    ids: list[int] = []
    for value in item.get("video_ids") or []:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def _agent_prompt(*, scope: str, message: str, video_ids: list[int]) -> str:
    ids = ", ".join(str(item) for item in video_ids) or "unknown"
    return (
        "Improve the autonomous news-to-video workflow for scope "
        f"'{scope}'. Quality feedback: {message} video_ids: {ids}. "
        "Make the smallest code or prompt change, add/adjust focused tests first, "
        "then rerun the listed verify commands and the autonomous workflow."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Plan code/prompt fixes from autonomous workflow backlog."
    )
    parser.add_argument("backlog_json")
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args(argv)
    backlog_path = Path(args.backlog_json)
    output_dir = Path(args.output_dir) if args.output_dir else backlog_path.parent
    paths = write_improvement_plan(backlog_path, output_dir)
    print(json.dumps(paths, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
