from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.core.batch_runner import BatchAutoOptions, BatchAutoRunner
from app.core.cache_manager import safe_video_stem


@dataclass
class _FakeExecution:
    output_path: str
    workflow_root: str
    ffmpeg_log_path: str
    step_timings: dict[str, float]
    artifacts: dict[str, str] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    cache_used: list[str] = field(default_factory=list)
    cache_missed: list[str] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _FakeEvaluation:
    input_video: str
    output_video: str
    attempt: int
    duration_input: float = 10.0
    duration_output: float = 10.0
    resolution_input: str = "320x180"
    resolution_output: str = "320x180"
    fps_input: float = 25.0
    fps_output: float = 25.0
    has_video: bool = True
    has_audio: bool = True
    has_subtitle_file: bool = True
    has_voice: bool = True
    subtitle_burned: bool = True
    old_text_blur_score: float = 90.0
    voice_sync_score: float = 90.0
    audio_score: float = 90.0
    visual_score: float = 90.0
    quality_score: int = 90
    passed: bool = True
    problems: list[str] = field(default_factory=list)
    auto_fixes: list[str] = field(default_factory=list)
    manual_check_required: bool = False
    frame_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _FakePerformance:
    input_video: str
    output_video: str
    attempt: int
    duration_video_seconds: float
    total_process_seconds: float
    speed_ratio: float
    speed_score: int = 88
    acceptable: bool = True
    steps: dict[str, float] = field(default_factory=dict)
    slowest_steps: list[dict[str, Any]] = field(default_factory=lambda: [{"step": "render", "seconds": 1.0}])
    bottlenecks: list[str] = field(default_factory=list)
    cache_used: list[str] = field(default_factory=list)
    cache_missed: list[str] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)
    optimization_suggestions: list[str] = field(default_factory=list)
    auto_speed_fixes: list[str] = field(default_factory=list)
    speed_improvement_percent: float = 0.0
    quality_score: int = 90
    overall_score: int = 89

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["cache_skipped_steps"] = list(self.skipped_steps)
        return data


class _FakeExecutor:
    def __init__(self, events: list[str]):
        self.events = events

        class _Probe:
            def probe(self, _path: str):
                raise RuntimeError("not needed")

        self.ffmpeg = _Probe()

    def render_video(self, *, video_path: Path, video_dir: Path, attempt: int, **_kwargs: Any) -> _FakeExecution:
        self.events.append(f"{Path(video_path).name}:render:{attempt}")
        on_log = _kwargs.get("on_log")
        if on_log is not None:
            on_log("[4/12] STT/SRT: tao phu de theo timeline")
        attempt_dir = Path(video_dir) / f"attempt_{attempt}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        output = attempt_dir / "output.mp4"
        output.write_bytes(b"fake-video")
        return _FakeExecution(
            output_path=str(output),
            workflow_root=str(Path(video_dir) / "rt"),
            ffmpeg_log_path=str(attempt_dir / "ffmpeg.log"),
            step_timings={"ffprobe": 0.1, "render": 1.0},
            cache_used=["source_srt"] if attempt > 1 else [],
            cache_missed=[],
        )


class _FakeVideoEvaluator:
    def __init__(self, events: list[str]):
        self.events = events

    def evaluate_video_quality(
        self, *, input_video: Path, output_video: str, attempt: int, **_kwargs: Any
    ) -> _FakeEvaluation:
        self.events.append(f"{Path(input_video).name}:quality:{attempt}")
        if Path(input_video).name == "a.mp4" and attempt == 1:
            return _FakeEvaluation(
                str(input_video),
                str(output_video),
                attempt,
                quality_score=72,
                passed=False,
                problems=["voice lech timestamp"],
            )
        return _FakeEvaluation(str(input_video), str(output_video), attempt)


class _LocalizationRejectVideoEvaluator(_FakeVideoEvaluator):
    def evaluate_video_quality(
        self, *, input_video: Path, output_video: str, attempt: int, **_kwargs: Any
    ) -> _FakeEvaluation:
        self.events.append(f"{Path(input_video).name}:quality:{attempt}")
        if attempt == 1:
            return _FakeEvaluation(
                str(input_video),
                str(output_video),
                attempt,
                quality_score=96,
                passed=False,
                problems=["localization_reject: translation: Segments failed translation: seg_0003."],
            )
        return _FakeEvaluation(str(input_video), str(output_video), attempt)


class _FakePerformanceEvaluator:
    def __init__(self, events: list[str], seen_steps: list[dict[str, float]]):
        self.events = events
        self.seen_steps = seen_steps

    def evaluate_video_performance(
        self,
        *,
        input_video: Path,
        output_video: str,
        attempt: int,
        step_timings: dict[str, float],
        evaluation_quality_score: int,
        **_kwargs: Any,
    ) -> _FakePerformance:
        self.events.append(f"{Path(input_video).name}:speed:{attempt}")
        self.seen_steps.append(dict(step_timings))
        total = sum(float(value) for value in step_timings.values())
        return _FakePerformance(
            str(input_video),
            str(output_video),
            attempt,
            duration_video_seconds=10.0,
            total_process_seconds=total,
            speed_ratio=total / 10.0,
            steps=dict(step_timings),
            quality_score=evaluation_quality_score,
        )


def test_batch_auto_runner_finishes_one_video_report_before_next_video(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        (input_dir / name).write_bytes(b"source")

    events: list[str] = []
    seen_steps: list[dict[str, float]] = []
    runner = BatchAutoRunner()
    runner.executor = _FakeExecutor(events)  # type: ignore[assignment]
    runner.video_evaluator = _FakeVideoEvaluator(events)  # type: ignore[assignment]
    runner.performance_evaluator = _FakePerformanceEvaluator(events, seen_steps)  # type: ignore[assignment]

    runner.run(
        BatchAutoOptions(
            input_folder=str(input_dir),
            output_folder=str(output_dir),
            max_retry=2,
            quality_threshold=85,
            speed_ratio_threshold=5.0,
            workflow_config={"render_preset": "medium"},
        )
    )

    assert events[:6] == [
        "a.mp4:render:1",
        "a.mp4:quality:1",
        "a.mp4:speed:1",
        "a.mp4:render:2",
        "a.mp4:quality:2",
        "a.mp4:speed:2",
    ]
    assert events[6:9] == ["b.mp4:render:1", "b.mp4:quality:1", "b.mp4:speed:1"]
    assert (output_dir / "batch_report.html").exists()
    for video_dir in output_dir.iterdir():
        if video_dir.is_dir():
            assert (video_dir / "final" / "report.html").exists()
    assert all("evaluate" in steps for steps in seen_steps)


def test_batch_auto_options_reads_parallel_video_count() -> None:
    options = BatchAutoOptions.from_dict(
        {
            "input_folder": "in",
            "output_folder": "out",
            "max_parallel_videos": 3,
        }
    )

    assert options.max_parallel_videos == 3


def test_parallel_batch_runs_full_lifecycle_per_video(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        (input_dir / name).write_bytes(b"source")

    events: list[str] = []
    batch_events: list[dict[str, Any]] = []
    logs: list[str] = []
    seen_steps: list[dict[str, float]] = []
    runner = BatchAutoRunner()
    runner.executor = _FakeExecutor(events)  # type: ignore[assignment]
    runner.video_evaluator = _FakeVideoEvaluator(events)  # type: ignore[assignment]
    runner.performance_evaluator = _FakePerformanceEvaluator(events, seen_steps)  # type: ignore[assignment]

    runner.run(
        BatchAutoOptions(
            input_folder=str(input_dir),
            output_folder=str(output_dir),
            max_retry=2,
            quality_threshold=85,
            speed_ratio_threshold=5.0,
            max_parallel_videos=2,
            workflow_config={"render_preset": "medium"},
        ),
        on_event=batch_events.append,
        on_log=logs.append,
    )

    assert runner.current_state["max_parallel_videos"] == 2
    assert not any("ep max_parallel_videos ve 1" in line for line in logs)
    assert any(event.get("worker") == "Luong 2" for event in batch_events)
    assert _events_for(events, "a.mp4") == [
        "a.mp4:render:1",
        "a.mp4:quality:1",
        "a.mp4:speed:1",
        "a.mp4:render:2",
        "a.mp4:quality:2",
        "a.mp4:speed:2",
    ]
    assert _events_for(events, "b.mp4") == ["b.mp4:render:1", "b.mp4:quality:1", "b.mp4:speed:1"]
    assert _events_for(events, "c.mp4") == ["c.mp4:render:1", "c.mp4:quality:1", "c.mp4:speed:1"]
    for video in ("a.mp4", "b.mp4", "c.mp4"):
        video_dir = output_dir / safe_video_stem(input_dir / video)
        assert (video_dir / "attempt_1" / "evaluation.json").exists()
        assert (video_dir / "attempt_1" / "performance.json").exists()
        assert (video_dir / "final" / "report.html").exists()
    assert (output_dir / "batch_report.html").exists()
    assert all("evaluate" in steps for steps in seen_steps)


def test_batch_runner_emits_inner_workflow_step_updates(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    (input_dir / "a.mp4").write_bytes(b"source")

    render_events: list[str] = []
    batch_events: list[dict[str, Any]] = []
    seen_steps: list[dict[str, float]] = []
    runner = BatchAutoRunner()
    runner.executor = _FakeExecutor(render_events)  # type: ignore[assignment]
    runner.video_evaluator = _FakeVideoEvaluator(render_events)  # type: ignore[assignment]
    runner.performance_evaluator = _FakePerformanceEvaluator(render_events, seen_steps)  # type: ignore[assignment]

    runner.run(
        BatchAutoOptions(
            input_folder=str(input_dir),
            output_folder=str(output_dir),
            max_retry=1,
            workflow_config={"render_preset": "medium"},
        ),
        on_event=batch_events.append,
    )

    assert any(
        event.get("type") == "video_state"
        and event.get("state") == "WORKFLOW_STT_SRT"
        and int(event.get("video_progress") or 0) >= 30
        for event in batch_events
    )


def test_batch_runner_retries_when_localization_rejects(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    (input_dir / "a.mp4").write_bytes(b"source")

    events: list[str] = []
    seen_steps: list[dict[str, float]] = []
    runner = BatchAutoRunner()
    runner.executor = _FakeExecutor(events)  # type: ignore[assignment]
    runner.video_evaluator = _LocalizationRejectVideoEvaluator(events)  # type: ignore[assignment]
    runner.performance_evaluator = _FakePerformanceEvaluator(events, seen_steps)  # type: ignore[assignment]

    runner.run(
        BatchAutoOptions(
            input_folder=str(input_dir),
            output_folder=str(output_dir),
            max_retry=2,
            quality_threshold=85,
            speed_ratio_threshold=5.0,
            workflow_config={"render_preset": "medium"},
        )
    )

    assert _events_for(events, "a.mp4") == [
        "a.mp4:render:1",
        "a.mp4:quality:1",
        "a.mp4:speed:1",
        "a.mp4:render:2",
        "a.mp4:quality:2",
        "a.mp4:speed:2",
    ]


def test_batch_auto_options_clamps_parallel_video_count() -> None:
    options = BatchAutoOptions.from_dict(
        {
            "input_folder": "in",
            "output_folder": "out",
            "max_parallel_videos": 99,
        }
    )

    assert options.max_parallel_videos == 8


def _events_for(events: list[str], file_name: str) -> list[str]:
    return [event for event in events if event.startswith(f"{file_name}:")]
