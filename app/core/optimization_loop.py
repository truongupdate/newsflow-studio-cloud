from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

CommandExecutor = Callable[["OptimizationCommandSpec", Path, dict[str, str]], "OptimizationCommandResult"]
TranslationBenchmarkRunner = Callable[[Path], "BenchmarkOutcome"]


@dataclass(slots=True)
class OptimizationCommandSpec:
    name: str
    command: list[str]
    category: str
    weight: float = 1.0
    timeout_seconds: int = 180


@dataclass(slots=True)
class OptimizationCommandResult:
    name: str
    command: list[str]
    returncode: int
    duration_seconds: float
    stdout: str = ""
    stderr: str = ""

    @property
    def passed(self) -> bool:
        return int(self.returncode) == 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration_seconds"] = round(float(self.duration_seconds), 4)
        data["passed"] = self.passed
        return data


@dataclass(slots=True)
class BenchmarkOutcome:
    name: str
    score: float
    passed: bool
    duration_seconds: float
    details: dict[str, Any] = field(default_factory=dict)
    artifact_json: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["score"] = round(float(self.score), 4)
        data["duration_seconds"] = round(float(self.duration_seconds), 4)
        return data


@dataclass(slots=True)
class OptimizationScorecard:
    accuracy: float
    speed: float
    stability: float
    scalability: float
    ux: float
    overall: float

    def to_dict(self) -> dict[str, float]:
        return {key: round(float(value), 4) for key, value in asdict(self).items()}


@dataclass(slots=True)
class OptimizationComparison:
    previous_run_id: str = ""
    promoted: bool = False
    rollback_required: bool = False
    regressions: list[str] = field(default_factory=list)
    improvements: list[str] = field(default_factory=list)
    deltas: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "previous_run_id": self.previous_run_id,
            "promoted": self.promoted,
            "rollback_required": self.rollback_required,
            "regressions": list(self.regressions),
            "improvements": list(self.improvements),
            "deltas": {key: round(float(value), 4) for key, value in self.deltas.items()},
        }


@dataclass(slots=True)
class OptimizationReport:
    run_id: str
    profile: str
    started_at: str
    completed_at: str
    duration_seconds: float
    repo_root: str
    run_dir: str
    inventory: dict[str, Any]
    commands: list[OptimizationCommandResult]
    benchmarks: list[BenchmarkOutcome]
    scorecard: OptimizationScorecard
    comparison: OptimizationComparison
    findings: list[str]
    recommendations: list[str]
    promoted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "profile": self.profile,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_seconds": round(float(self.duration_seconds), 4),
            "repo_root": self.repo_root,
            "run_dir": self.run_dir,
            "inventory": self.inventory,
            "commands": [item.to_dict() for item in self.commands],
            "benchmarks": [item.to_dict() for item in self.benchmarks],
            "scorecard": self.scorecard.to_dict(),
            "comparison": self.comparison.to_dict(),
            "findings": list(self.findings),
            "recommendations": list(self.recommendations),
            "promoted": bool(self.promoted),
        }


class OptimizationLoopRunner:
    def __init__(
        self,
        *,
        repo_root: str | Path,
        artifact_root: str | Path | None = None,
        command_executor: CommandExecutor | None = None,
        translation_benchmark_runner: TranslationBenchmarkRunner | None = None,
        python_executable: str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.artifact_root = Path(artifact_root or self.repo_root / "artifacts" / "optimization").resolve()
        self.command_executor = command_executor or _run_command
        self.translation_benchmark_runner = translation_benchmark_runner or self._run_translation_benchmark
        self.python_executable = python_executable or sys.executable

    def run(self, *, profile: str = "quick") -> OptimizationReport:
        started = time.perf_counter()
        started_at = _utc_now()
        run_id = _run_id()
        run_dir = self.artifact_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        snapshot_dir = run_dir / "snapshots"
        _snapshot_key_files(self.repo_root, snapshot_dir)

        inventory = analyze_inventory(self.repo_root)
        commands = build_profile_commands(profile, python_executable=self.python_executable)
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("QT_QPA_PLATFORM", "offscreen")

        command_results: list[OptimizationCommandResult] = []
        for spec in commands:
            try:
                result = self.command_executor(spec, self.repo_root, env)
            except Exception as exc:
                result = OptimizationCommandResult(
                    name=spec.name,
                    command=list(spec.command),
                    returncode=1,
                    duration_seconds=0.0,
                    stdout="",
                    stderr=f"{exc.__class__.__name__}: {exc}",
                )
            command_results.append(result)

        benchmarks = [self._safe_benchmark_run(run_dir)]
        scorecard = build_scorecard(command_results, benchmarks)
        previous = load_latest_promoted(self.artifact_root)
        comparison = compare_scorecards(scorecard, previous.scorecard if previous else None)
        if previous:
            comparison.previous_run_id = previous.run_id
        findings = build_findings(command_results, benchmarks, scorecard, comparison)
        recommendations = build_recommendations(command_results, benchmarks, scorecard, comparison)
        promoted = comparison.promoted

        completed_at = _utc_now()
        report = OptimizationReport(
            run_id=run_id,
            profile=profile,
            started_at=started_at,
            completed_at=completed_at,
            duration_seconds=time.perf_counter() - started,
            repo_root=str(self.repo_root),
            run_dir=str(run_dir),
            inventory=inventory,
            commands=command_results,
            benchmarks=benchmarks,
            scorecard=scorecard,
            comparison=comparison,
            findings=findings,
            recommendations=recommendations,
            promoted=promoted,
        )
        _write_report_files(report, self.artifact_root, run_dir)
        if promoted:
            _write_json(self.artifact_root / "latest_promoted.json", report.to_dict())
        return report

    def _run_translation_benchmark(self, run_dir: Path) -> BenchmarkOutcome:
        output_json = run_dir / "translation_quality.json"
        started = time.perf_counter()
        command = [
            self.python_executable,
            "tools/evaluate_translation_quality.py",
            "--engine",
            "opus_to_vi",
            "--output-json",
            str(output_json),
        ]
        proc = subprocess.run(
            command,
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            check=False,
        )
        duration = time.perf_counter() - started
        details: dict[str, Any] = {}
        if output_json.exists():
            details = _read_json(output_json) or {}
        else:
            try:
                details = json.loads(proc.stdout)
            except json.JSONDecodeError:
                details = {"stdout": proc.stdout[-4000:], "stderr": proc.stderr[-4000:]}
        total = max(1.0, float(details.get("total") or 1.0))
        score = float(details.get("score") or 0.0) / total * 100.0
        return BenchmarkOutcome(
            name="translation_quality",
            score=score,
            passed=proc.returncode == 0 and bool(details.get("passed", False)),
            duration_seconds=duration,
            details=details,
            artifact_json=str(output_json),
        )

    def _safe_benchmark_run(self, run_dir: Path) -> BenchmarkOutcome:
        try:
            return self.translation_benchmark_runner(run_dir)
        except Exception as exc:
            return BenchmarkOutcome(
                name="translation_quality",
                score=0.0,
                passed=False,
                duration_seconds=0.0,
                details={"error": f"{exc.__class__.__name__}: {exc}"},
                artifact_json="",
            )


def build_profile_commands(profile: str, *, python_executable: str) -> list[OptimizationCommandSpec]:
    profile_name = str(profile or "quick").strip().lower()
    quick = [
        OptimizationCommandSpec(
            name="core_translation_pipeline",
            category="accuracy",
            command=[
                python_executable,
                "-m",
                "pytest",
                "app/tests/test_translated_segments_semantics.py",
                "app/tests/test_translation_engine_manager.py",
                "app/tests/test_openai_compatible_translation_prompts.py",
                "-q",
            ],
            timeout_seconds=180,
        ),
        OptimizationCommandSpec(
            name="ocr_render_audio_core",
            category="stability",
            command=[
                python_executable,
                "-m",
                "pytest",
                "app/tests/test_text_region_tracker.py",
                "app/tests/test_foreign_text_mask.py",
                "app/tests/test_segment_tts_pipeline.py",
                "app/tests/test_ffmpeg_builder.py",
                "-q",
            ],
            timeout_seconds=180,
        ),
        OptimizationCommandSpec(
            name="ui_workflow_smoke",
            category="ux",
            command=[
                python_executable,
                "-m",
                "pytest",
                "app/tests/test_ai_video_factory_tabs.py::test_auto_segment_tts_bridge_writes_translated_segments_and_uses_core_pipeline",
                "app/tests/test_ai_video_factory_tabs.py::test_subtitle_document_from_translated_segments_result_uses_shortened_tts_text",
                "-q",
            ],
            timeout_seconds=180,
        ),
    ]
    if profile_name == "quick":
        return quick
    standard = [
        *quick,
        OptimizationCommandSpec(
            name="video_text_processing",
            category="accuracy",
            command=[
                python_executable,
                "-m",
                "pytest",
                "app/tests/test_video_text_processing_pipeline.py",
                "app/tests/test_video_evaluator.py",
                "app/tests/test_render_pipeline.py",
                "-q",
            ],
            timeout_seconds=240,
        ),
        OptimizationCommandSpec(
            name="batch_and_reup_core",
            category="scalability",
            command=[
                python_executable,
                "-m",
                "pytest",
                "app/tests/test_batch_queue.py",
                "app/tests/test_batch_auto_runner.py",
                "app/tests/test_reup_upload_queue_manager.py",
                "-q",
            ],
            timeout_seconds=240,
        ),
    ]
    if profile_name == "standard":
        return standard
    return [
        *standard,
        OptimizationCommandSpec(
            name="full_non_e2e_suite",
            category="stability",
            command=[python_executable, "-m", "pytest", "app/tests", "-m", "not e2e", "-q"],
            timeout_seconds=600,
        ),
    ]


def analyze_inventory(repo_root: str | Path) -> dict[str, Any]:
    root = Path(repo_root)
    modules = {
        "stt": _count_matches(root, "app/core", ("stt", "asr", "whisper")),
        "translation": _count_matches(root, "app", ("translation", "translator", "ninerouter", "groq")),
        "tts": _count_matches(root, "app", ("tts", "voice")),
        "ocr_text_mask": _count_matches(root, "app", ("ocr", "text_region", "foreign_text", "mask")),
        "render_ffmpeg": _count_matches(root, "app", ("ffmpeg", "render")),
        "ui_workflow": _count_matches(root, "app/ui", ("window", "tab", "panel")),
        "batch_reup": _count_matches(root, "app", ("batch", "reup", "queue")),
    }
    test_files = sorted(str(path.relative_to(root)) for path in (root / "app" / "tests").glob("test_*.py"))
    return {
        "module_file_counts": modules,
        "test_file_count": len(test_files),
        "test_files": test_files,
        "has_git": (root / ".git").exists(),
        "existing_tools": sorted(str(path.relative_to(root)) for path in (root / "tools").glob("*.py")),
    }


def build_scorecard(
    commands: list[OptimizationCommandResult],
    benchmarks: list[BenchmarkOutcome],
) -> OptimizationScorecard:
    pass_rate = _percent(sum(1 for item in commands if item.passed), len(commands))
    benchmark_score = _average([item.score for item in benchmarks], default=pass_rate)
    accuracy = min(100.0, benchmark_score * 0.65 + _category_pass_score(commands, "accuracy") * 0.35)
    speed = _speed_score(commands, benchmarks)
    stability = pass_rate
    scalability = _category_pass_score(commands, "scalability", fallback=stability)
    ux = _category_pass_score(commands, "ux", fallback=stability)
    overall = accuracy * 0.40 + speed * 0.25 + stability * 0.20 + scalability * 0.10 + ux * 0.05
    return OptimizationScorecard(
        accuracy=accuracy,
        speed=speed,
        stability=stability,
        scalability=scalability,
        ux=ux,
        overall=overall,
    )


def compare_scorecards(
    current: OptimizationScorecard,
    previous: OptimizationScorecard | None,
    *,
    accuracy_regression_threshold: float = 1.0,
    overall_regression_threshold: float = 0.5,
) -> OptimizationComparison:
    if previous is None:
        return OptimizationComparison(promoted=True)
    current_dict = current.to_dict()
    previous_dict = previous.to_dict()
    deltas = {key: current_dict[key] - previous_dict[key] for key in current_dict}
    regressions: list[str] = []
    improvements: list[str] = []
    if deltas["accuracy"] < -abs(accuracy_regression_threshold):
        regressions.append(f"accuracy regression {deltas['accuracy']:.2f}")
    if deltas["overall"] < -abs(overall_regression_threshold):
        regressions.append(f"overall regression {deltas['overall']:.2f}")
    for key, delta in deltas.items():
        if delta > 0.5:
            improvements.append(f"{key} improved +{delta:.2f}")
    rollback = bool(regressions)
    promoted = not rollback and current.overall >= previous.overall - overall_regression_threshold
    return OptimizationComparison(
        promoted=promoted,
        rollback_required=rollback,
        regressions=regressions,
        improvements=improvements,
        deltas=deltas,
    )


def build_findings(
    commands: list[OptimizationCommandResult],
    benchmarks: list[BenchmarkOutcome],
    scorecard: OptimizationScorecard,
    comparison: OptimizationComparison,
) -> list[str]:
    findings: list[str] = []
    failed = [item for item in commands if not item.passed]
    for item in failed:
        findings.append(f"{item.name} failed with exit={item.returncode}")
    for item in benchmarks:
        if not item.passed:
            findings.append(f"{item.name} benchmark failed score={item.score:.1f}")
    if scorecard.speed < 75:
        findings.append(f"speed score low: {scorecard.speed:.1f}")
    if comparison.rollback_required:
        findings.append("rollback required because promoted baseline is better")
    return findings or ["No blocking findings in this run."]


def build_recommendations(
    commands: list[OptimizationCommandResult],
    benchmarks: list[BenchmarkOutcome],
    scorecard: OptimizationScorecard,
    comparison: OptimizationComparison,
) -> list[str]:
    recommendations: list[str] = []
    if any(not item.passed for item in commands):
        recommendations.append("Fix failing regression tests before applying performance refactors.")
    if any(not item.passed for item in benchmarks):
        recommendations.append("Improve translation semantic anchors before optimizing speed.")
    if scorecard.speed < 80:
        recommendations.append("Profile slowest pytest/benchmark command and cache repeated model/media setup.")
    if scorecard.accuracy < 95:
        recommendations.append("Add edge cases for semantic anchors, OCR coverage, and voice duration fit.")
    if comparison.rollback_required:
        recommendations.append("Restore from snapshots or avoid promoting this run.")
    return recommendations or ["Promote current baseline and run the standard profile next."]


def load_latest_promoted(artifact_root: str | Path) -> OptimizationReport | None:
    path = Path(artifact_root) / "latest_promoted.json"
    data = _read_json(path)
    if not isinstance(data, dict):
        return None
    return _report_from_dict(data)


def _run_command(spec: OptimizationCommandSpec, cwd: Path, env: dict[str, str]) -> OptimizationCommandResult:
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            spec.command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=spec.timeout_seconds,
            check=False,
        )
        return OptimizationCommandResult(
            name=spec.name,
            command=list(spec.command),
            returncode=int(proc.returncode),
            duration_seconds=time.perf_counter() - started,
            stdout=proc.stdout[-8000:],
            stderr=proc.stderr[-8000:],
        )
    except subprocess.TimeoutExpired as exc:
        return OptimizationCommandResult(
            name=spec.name,
            command=list(spec.command),
            returncode=124,
            duration_seconds=time.perf_counter() - started,
            stdout=str(exc.stdout or "")[-8000:],
            stderr=f"timeout after {spec.timeout_seconds}s\n{str(exc.stderr or '')}"[-8000:],
        )


def _write_report_files(report: OptimizationReport, artifact_root: Path, run_dir: Path) -> None:
    payload = report.to_dict()
    _write_json(run_dir / "report.json", payload)
    _write_json(artifact_root / "latest_run.json", payload)
    (run_dir / "report.md").write_text(_report_markdown(report), encoding="utf-8")


def _report_markdown(report: OptimizationReport) -> str:
    score = report.scorecard
    lines = [
        "# Optimization Loop Report",
        "",
        f"- Run ID: `{report.run_id}`",
        f"- Profile: `{report.profile}`",
        f"- Promoted: `{report.promoted}`",
        f"- Rollback required: `{report.comparison.rollback_required}`",
        "",
        "## Scorecard",
        "",
        "| Metric | Score |",
        "|---|---:|",
        f"| Accuracy | {score.accuracy:.2f} |",
        f"| Speed | {score.speed:.2f} |",
        f"| Stability | {score.stability:.2f} |",
        f"| Scalability | {score.scalability:.2f} |",
        f"| UX | {score.ux:.2f} |",
        f"| Overall | {score.overall:.2f} |",
        "",
        "## Commands",
        "",
        "| Name | Pass | Seconds |",
        "|---|---:|---:|",
    ]
    for item in report.commands:
        lines.append(f"| {item.name} | {item.passed} | {item.duration_seconds:.2f} |")
    lines.extend(["", "## Benchmarks", "", "| Name | Pass | Score | Seconds |", "|---|---:|---:|---:|"])
    for item in report.benchmarks:
        lines.append(f"| {item.name} | {item.passed} | {item.score:.2f} | {item.duration_seconds:.2f} |")
    lines.extend(["", "## Findings", ""])
    lines.extend(f"- {item}" for item in report.findings)
    lines.extend(["", "## Recommendations", ""])
    lines.extend(f"- {item}" for item in report.recommendations)
    return "\n".join(lines) + "\n"


def _snapshot_key_files(repo_root: Path, snapshot_dir: Path) -> None:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    candidates = [
        repo_root / "app" / "core",
        repo_root / "app" / "providers",
        repo_root / "tools",
        repo_root / "pytest.ini",
        repo_root / "requirements.txt",
    ]
    manifest: list[dict[str, Any]] = []
    for candidate in candidates:
        if not candidate.exists():
            continue
        if candidate.is_file():
            files = [candidate]
        else:
            files = [path for path in candidate.rglob("*.py") if "__pycache__" not in path.parts]
        for path in files:
            rel = path.relative_to(repo_root)
            target = snapshot_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            manifest.append({"path": str(rel), "size": path.stat().st_size})
    _write_json(snapshot_dir / "manifest.json", {"files": manifest})


def _count_matches(root: Path, relative_dir: str, needles: tuple[str, ...]) -> int:
    base = root / relative_dir
    if not base.exists():
        return 0
    count = 0
    for path in base.rglob("*.py"):
        text = str(path.relative_to(root)).casefold()
        if any(needle in text for needle in needles):
            count += 1
    return count


def _category_pass_score(
    commands: list[OptimizationCommandResult],
    category: str,
    *,
    fallback: float = 100.0,
) -> float:
    relevant = [item for item in commands if category in item.name or category == _category_for_command(item.name)]
    if not relevant:
        return fallback
    return _percent(sum(1 for item in relevant if item.passed), len(relevant))


def _category_for_command(name: str) -> str:
    if "translation" in name:
        return "accuracy"
    if "ui" in name:
        return "ux"
    if "batch" in name or "reup" in name:
        return "scalability"
    return "stability"


def _speed_score(commands: list[OptimizationCommandResult], benchmarks: list[BenchmarkOutcome]) -> float:
    durations = [item.duration_seconds for item in commands] + [item.duration_seconds for item in benchmarks]
    total = sum(max(0.0, float(item)) for item in durations)
    if total <= 15:
        return 100.0
    if total <= 45:
        return 90.0
    if total <= 120:
        return 78.0
    if total <= 300:
        return 65.0
    return 45.0


def _percent(value: float, total: float) -> float:
    return 100.0 if total <= 0 else max(0.0, min(100.0, float(value) / float(total) * 100.0))


def _average(values: list[float], *, default: float) -> float:
    clean = [float(value) for value in values]
    return default if not clean else sum(clean) / len(clean)


def _run_id() -> str:
    return datetime.utcnow().strftime("%Y%m%d-%H%M%S-%f")


def _utc_now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _report_from_dict(data: dict[str, Any]) -> OptimizationReport:
    score_data = data.get("scorecard") or {}
    comparison_data = data.get("comparison") or {}
    return OptimizationReport(
        run_id=str(data.get("run_id") or ""),
        profile=str(data.get("profile") or ""),
        started_at=str(data.get("started_at") or ""),
        completed_at=str(data.get("completed_at") or ""),
        duration_seconds=float(data.get("duration_seconds") or 0.0),
        repo_root=str(data.get("repo_root") or ""),
        run_dir=str(data.get("run_dir") or ""),
        inventory=dict(data.get("inventory") or {}),
        commands=[
            OptimizationCommandResult(
                name=str(item.get("name") or ""),
                command=list(item.get("command") or []),
                returncode=int(item.get("returncode") or 0),
                duration_seconds=float(item.get("duration_seconds") or 0.0),
                stdout=str(item.get("stdout") or ""),
                stderr=str(item.get("stderr") or ""),
            )
            for item in data.get("commands") or []
            if isinstance(item, dict)
        ],
        benchmarks=[
            BenchmarkOutcome(
                name=str(item.get("name") or ""),
                score=float(item.get("score") or 0.0),
                passed=bool(item.get("passed", False)),
                duration_seconds=float(item.get("duration_seconds") or 0.0),
                details=dict(item.get("details") or {}),
                artifact_json=str(item.get("artifact_json") or ""),
            )
            for item in data.get("benchmarks") or []
            if isinstance(item, dict)
        ],
        scorecard=OptimizationScorecard(
            accuracy=float(score_data.get("accuracy") or 0.0),
            speed=float(score_data.get("speed") or 0.0),
            stability=float(score_data.get("stability") or 0.0),
            scalability=float(score_data.get("scalability") or 0.0),
            ux=float(score_data.get("ux") or 0.0),
            overall=float(score_data.get("overall") or 0.0),
        ),
        comparison=OptimizationComparison(
            previous_run_id=str(comparison_data.get("previous_run_id") or ""),
            promoted=bool(comparison_data.get("promoted", False)),
            rollback_required=bool(comparison_data.get("rollback_required", False)),
            regressions=list(comparison_data.get("regressions") or []),
            improvements=list(comparison_data.get("improvements") or []),
            deltas=dict(comparison_data.get("deltas") or {}),
        ),
        findings=list(data.get("findings") or []),
        recommendations=list(data.get("recommendations") or []),
        promoted=bool(data.get("promoted", False)),
    )
