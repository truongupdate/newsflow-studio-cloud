from __future__ import annotations

import json
from pathlib import Path

from app.core.optimization_loop import (
    BenchmarkOutcome,
    OptimizationCommandResult,
    OptimizationLoopRunner,
    OptimizationScorecard,
    build_profile_commands,
    compare_scorecards,
)


def test_build_profile_commands_quick_covers_core_and_ui_checks():
    commands = build_profile_commands("quick", python_executable="python")

    names = [item.name for item in commands]

    assert "core_translation_pipeline" in names
    assert "ui_workflow_smoke" in names
    assert all(command.command[0] == "python" for command in commands)


def test_compare_scorecards_requires_rollback_on_accuracy_regression():
    previous = OptimizationScorecard(
        accuracy=96.0,
        speed=70.0,
        stability=94.0,
        scalability=88.0,
        ux=90.0,
        overall=88.7,
    )
    current = OptimizationScorecard(
        accuracy=93.5,
        speed=92.0,
        stability=95.0,
        scalability=88.0,
        ux=91.0,
        overall=90.4,
    )

    comparison = compare_scorecards(current, previous)

    assert comparison.promoted is False
    assert comparison.rollback_required is True
    assert any("accuracy" in issue.lower() for issue in comparison.regressions)


def test_optimization_runner_writes_reports_and_promotes_first_run(tmp_path: Path):
    artifact_root = tmp_path / "artifacts"

    def fake_executor(spec, cwd, env):
        del cwd, env
        return OptimizationCommandResult(
            name=spec.name,
            command=list(spec.command),
            returncode=0,
            duration_seconds=1.25,
            stdout="ok",
            stderr="",
        )

    def fake_translation_benchmark(run_dir: Path) -> BenchmarkOutcome:
        return BenchmarkOutcome(
            name="translation_quality",
            score=95.0,
            passed=True,
            duration_seconds=2.5,
            details={"cases": 6, "engine": "fake"},
            artifact_json=str(run_dir / "translation_quality.json"),
        )

    runner = OptimizationLoopRunner(
        repo_root=tmp_path,
        artifact_root=artifact_root,
        command_executor=fake_executor,
        translation_benchmark_runner=fake_translation_benchmark,
    )

    report = runner.run(profile="quick")

    run_dir = artifact_root / report.run_id
    assert report.promoted is True
    assert (run_dir / "report.json").exists()
    assert (run_dir / "report.md").exists()
    assert (artifact_root / "latest_run.json").exists()
    assert (artifact_root / "latest_promoted.json").exists()
    assert report.scorecard.accuracy >= 90.0
    assert report.scorecard.overall > 0


def test_optimization_runner_keeps_previous_promoted_baseline_on_regression(tmp_path: Path):
    artifact_root = tmp_path / "artifacts"

    def fake_executor(spec, cwd, env):
        del cwd, env
        return OptimizationCommandResult(
            name=spec.name,
            command=list(spec.command),
            returncode=0,
            duration_seconds=1.0,
            stdout="ok",
            stderr="",
        )

    scores = iter([96.0, 90.0])

    def fake_translation_benchmark(run_dir: Path) -> BenchmarkOutcome:
        return BenchmarkOutcome(
            name="translation_quality",
            score=next(scores),
            passed=True,
            duration_seconds=1.0,
            details={"engine": "fake"},
            artifact_json=str(run_dir / "translation_quality.json"),
        )

    runner = OptimizationLoopRunner(
        repo_root=tmp_path,
        artifact_root=artifact_root,
        command_executor=fake_executor,
        translation_benchmark_runner=fake_translation_benchmark,
    )

    first = runner.run(profile="quick")
    second = runner.run(profile="quick")

    promoted_payload = json.loads((artifact_root / "latest_promoted.json").read_text(encoding="utf-8"))

    assert first.promoted is True
    assert second.promoted is False
    assert second.comparison.rollback_required is True
    assert promoted_payload["run_id"] == first.run_id


def test_optimization_runner_records_benchmark_failure_without_aborting(tmp_path: Path):
    artifact_root = tmp_path / "artifacts"

    def fake_executor(spec, cwd, env):
        del cwd, env
        return OptimizationCommandResult(
            name=spec.name,
            command=list(spec.command),
            returncode=0,
            duration_seconds=0.5,
        )

    def broken_benchmark(run_dir: Path) -> BenchmarkOutcome:
        del run_dir
        raise RuntimeError("benchmark backend unavailable")

    runner = OptimizationLoopRunner(
        repo_root=tmp_path,
        artifact_root=artifact_root,
        command_executor=fake_executor,
        translation_benchmark_runner=broken_benchmark,
    )

    report = runner.run(profile="quick")

    assert report.benchmarks[0].passed is False
    assert "benchmark backend unavailable" in json.dumps(report.to_dict(), ensure_ascii=False)
    assert (artifact_root / "latest_run.json").exists()
