from __future__ import annotations

import re
import shutil
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

from app.core.auto_optimizer import (
    AutoFixResult,
    optimize_quality_for_this_video,
    optimize_speed_for_this_video,
    rollback_speed_config,
    write_auto_fix_log,
)
from app.core.cache_manager import (
    VideoCacheManager,
    read_json,
    safe_video_stem,
    scan_videos,
    workflow_payload_from_saved_config,
    write_json,
)
from app.core.config import AppConfig
from app.core.performance_evaluator import PerformanceEvaluator
from app.core.report_writer import ReportWriter
from app.core.video_evaluator import VideoEvaluator
from app.core.workflow_executor import STEP_KEYS, WorkflowExecutor

BatchEventCallback = Callable[[dict[str, Any]], None]
LogCallback = Callable[[str], None]


VIDEO_STATES = {
    "WAITING",
    "STARTED",
    "LOADING_CONFIG",
    "RENDERING_ATTEMPT_1",
    "EVALUATING_QUALITY_ATTEMPT_1",
    "EVALUATING_SPEED_ATTEMPT_1",
    "OPTIMIZING_QUALITY",
    "OPTIMIZING_SPEED",
    "PASSED",
    "FAILED_AFTER_RETRY",
    "FAILED_NEED_MANUAL_CHECK",
    "NEED_MANUAL_CHECK",
    "SKIPPED",
    "ERROR",
}


BATCH_VIDEO_WORKFLOW_STEPS = (
    "[1/12] Input: nhan video goc",
    "[2/12] Audio: trich xuat am thanh",
    "[3/12] Language: tu nhan dien ngon ngu goc",
    "[4/12] STT/SRT: tao phu de theo timeline",
    "[5/12] Translate: dich sang ngon ngu dich",
    "[6/12] TTS: tao voice/long tieng",
    "[7/12] Sync voice: can voice theo timestamp",
    "[8/12] OCR: phat hien chu trong khung hinh",
    "[9/12] Blur: lam mo chu khac ngon ngu dich",
    "[10/12] Subtitle: de phu de moi",
    "[11/12] Merge: ghep video + voice + subtitle + blur",
    "[12/12] Render: xuat video hoan chinh",
)

BATCH_WORKFLOW_STEP_STATES = {
    1: ("WORKFLOW_INPUT", 8),
    2: ("WORKFLOW_AUDIO", 14),
    3: ("WORKFLOW_LANGUAGE", 20),
    4: ("WORKFLOW_STT_SRT", 32),
    5: ("WORKFLOW_TRANSLATE", 42),
    6: ("WORKFLOW_TTS", 52),
    7: ("WORKFLOW_SYNC_VOICE", 60),
    8: ("WORKFLOW_OCR", 68),
    9: ("WORKFLOW_BLUR", 74),
    10: ("WORKFLOW_SUBTITLE", 80),
    11: ("WORKFLOW_MERGE", 86),
    12: ("WORKFLOW_RENDER", 90),
}

QUALITY_REVIEW_LABELS = (
    "Am thanh co khop khong",
    "Phu de co dung timing khong",
    "Dich co sat nghia khong",
    "Chu goc da duoc blur chua",
    "Phu de moi co de doc khong",
    "Video co loi hinh/am/thoi luong khong",
    "Toc do xu ly co cham khong",
)


@dataclass(slots=True)
class BatchAutoOptions:
    input_folder: str
    output_folder: str
    input_videos: list[str] = field(default_factory=list)
    use_saved_workflow_config: bool = True
    evaluate_quality: bool = True
    optimize_quality: bool = True
    evaluate_speed: bool = True
    optimize_speed: bool = True
    max_retry: int = 3
    quality_threshold: int = 85
    speed_ratio_threshold: float = 5.0
    max_parallel_videos: int = 1
    workflow_config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchAutoOptions:
        return cls(
            input_folder=str(data.get("input_folder") or ""),
            output_folder=str(data.get("output_folder") or ""),
            input_videos=[str(item) for item in data.get("input_videos") or [] if str(item or "").strip()],
            use_saved_workflow_config=bool(data.get("use_saved_workflow_config", True)),
            evaluate_quality=bool(data.get("evaluate_quality", True)),
            optimize_quality=bool(data.get("optimize_quality", True)),
            evaluate_speed=bool(data.get("evaluate_speed", True)),
            optimize_speed=bool(data.get("optimize_speed", True)),
            max_retry=max(1, int(data.get("max_retry") or 3)),
            quality_threshold=max(1, min(100, int(data.get("quality_threshold") or 85))),
            speed_ratio_threshold=max(0.1, float(data.get("speed_ratio_threshold") or 5.0)),
            max_parallel_videos=max(1, min(8, int(data.get("max_parallel_videos") or 1))),
            workflow_config=dict(data.get("workflow_config") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BatchAutoRunner:
    def __init__(self, app_config: AppConfig | None = None):
        self.app_config = app_config or AppConfig.load()
        self.pause_event = Event()
        self.stop_event = Event()
        self.executor = WorkflowExecutor(self.app_config)
        self.video_evaluator = VideoEvaluator(self.app_config)
        self.performance_evaluator = PerformanceEvaluator()
        self.report_writer = ReportWriter()
        self.current_state: dict[str, Any] = {}
        self._batch_log_path: Path | None = None
        self._batch_state_path: Path | None = None
        self._current_video_log_path: Path | None = None
        self._worker_label = ""

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    def stop(self) -> None:
        self.stop_event.set()
        self.pause_event.clear()

    def run(
        self,
        options: BatchAutoOptions,
        *,
        on_event: BatchEventCallback | None = None,
        on_log: LogCallback | None = None,
    ) -> dict[str, Any]:
        self.stop_event.clear()
        started_at = monotonic()
        output_dir = Path(options.output_folder)
        output_dir.mkdir(parents=True, exist_ok=True)
        self._batch_log_path = output_dir / "batch_auto.log"
        self._batch_state_path = output_dir / "batch_state.json"
        videos = _input_videos(options)
        batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        resume_state, summaries = self._load_resume_state(output_dir, options, videos, on_log)
        self.current_state = resume_state or {
            "batch_id": batch_id,
            "input_folder": options.input_folder,
            "output_folder": str(output_dir),
            "current_video_index": 0,
            "current_video": "",
            "current_attempt": 0,
            "status": "STARTED",
            "max_parallel_videos": int(options.max_parallel_videos),
            "completed_videos": [],
            "failed_videos": [],
            "pending_videos": [str(path) for path in videos],
            "last_updated": _now(),
        }
        self.current_state["max_parallel_videos"] = int(options.max_parallel_videos)
        batch_id = str(self.current_state.get("batch_id") or batch_id)
        write_json(output_dir / "batch_state.json", self.current_state)
        rows = [_row(index, path) for index, path in enumerate(videos, start=1)]
        self._emit(
            on_event, {"type": "batch_started", "batch_id": batch_id, "videos": rows, "output_folder": str(output_dir)}
        )
        self._log(on_log, f"Batch Auto: quét được {len(videos)} video trong {options.input_folder}")
        if int(options.max_parallel_videos or 1) <= 1:
            self._log(
                on_log,
                "Batch Auto: chay tuan tu 1 video/lane. Video hien tai phai render, QA va auto-optimize xong moi sang video ke tiep.",
            )
        else:
            self._log(
                on_log,
                f"Batch Auto: chay toi da {int(options.max_parallel_videos)} video/lane song song; moi video van tu render, QA va auto-optimize du cac buoc.",
            )
        self._log(on_log, "Batch Auto workflow: " + " -> ".join(BATCH_VIDEO_WORKFLOW_STEPS))
        self._log(on_log, "Batch Auto QA: " + "; ".join(QUALITY_REVIEW_LABELS))
        processed = {str(path) for path in self.current_state.get("completed_videos", [])} | {
            str(path) for path in self.current_state.get("failed_videos", [])
        }
        processed |= {str(item.get("input_video")) for item in summaries if item.get("input_video")}

        pending_items = [(index, video) for index, video in enumerate(videos, start=1) if str(video) not in processed]
        if int(options.max_parallel_videos or 1) <= 1:
            for index, video in pending_items:
                if self.stop_event.is_set():
                    self.current_state["status"] = "STOPPED"
                    break
                self._wait_if_paused(on_event, on_log)
                summary = self._process_video_safely(video, index, len(videos), options, output_dir, on_event, on_log)
                summaries.append(summary)
                self._record_video_summary(summary, videos, index, output_dir, summaries, started_at)
        else:
            self._log(on_log, f"Batch Auto: parallel_videos={int(options.max_parallel_videos)}")
            parallel_summaries = self._run_parallel_videos(
                pending_items=pending_items,
                all_videos=videos,
                options=options,
                output_dir=output_dir,
                started_at=started_at,
                existing_summaries=summaries,
                on_event=on_event,
                on_log=on_log,
            )
            summaries.extend(parallel_summaries)

        self.current_state["status"] = "DONE" if not self.stop_event.is_set() else "STOPPED"
        self.current_state["last_updated"] = _now()
        summaries = sorted(summaries, key=lambda item: int(item.get("index") or 0))
        report = self.report_writer.write_batch_report(
            output_dir=output_dir,
            batch_state=self.current_state,
            videos=summaries,
            started_at=started_at,
        )
        self._emit(on_event, {"type": "batch_finished", "report": report, "output_folder": str(output_dir)})
        self._log(on_log, f"Batch Auto hoàn tất: {output_dir / 'batch_report.html'}")
        self._current_video_log_path = None
        self._batch_log_path = None
        self._batch_state_path = None
        return report

    def _run_parallel_videos(
        self,
        *,
        pending_items: list[tuple[int, Path]],
        all_videos: list[Path],
        options: BatchAutoOptions,
        output_dir: Path,
        started_at: float,
        existing_summaries: list[dict[str, Any]],
        on_event: BatchEventCallback | None,
        on_log: LogCallback | None,
    ) -> list[dict[str, Any]]:
        if not pending_items:
            return []
        max_workers = max(1, min(int(options.max_parallel_videos or 1), len(pending_items)))
        completed: list[dict[str, Any]] = []

        def _worker(index: int, video: Path) -> dict[str, Any]:
            child = BatchAutoRunner(self.app_config)
            child.pause_event = self.pause_event
            child.stop_event = self.stop_event
            child.executor = self.executor
            child.video_evaluator = self.video_evaluator
            child.performance_evaluator = self.performance_evaluator
            child.report_writer = self.report_writer
            child._batch_log_path = self._batch_log_path
            child._worker_label = f"Luong {((index - 1) % max_workers) + 1}"
            child.current_state = {
                **self.current_state,
                "current_video_index": index - 1,
                "current_video": str(video),
                "current_attempt": 1,
                "status": "STARTED",
                "last_updated": _now(),
            }
            if self.stop_event.is_set():
                return child._write_skipped_video_report(
                    video, index, len(all_videos), output_dir, options, on_event, on_log
                )
            return child._process_video_safely(video, index, len(all_videos), options, output_dir, on_event, on_log)

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="batch-video") as pool:
            futures = {pool.submit(_worker, index, video): (index, video) for index, video in pending_items}
            for future in as_completed(futures):
                index, _video = futures[future]
                summary = future.result()
                completed.append(summary)
                self._record_video_summary(
                    summary, all_videos, index, output_dir, [*existing_summaries, *completed], started_at
                )
                if self.stop_event.is_set():
                    break
        return completed

    def _process_video_safely(
        self,
        video: Path,
        index: int,
        total: int,
        options: BatchAutoOptions,
        output_dir: Path,
        on_event: BatchEventCallback | None,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        try:
            return self._process_one_video(
                video=video,
                index=index,
                total=total,
                options=options,
                output_dir=output_dir,
                on_event=on_event,
                on_log=on_log,
            )
        except Exception as exc:
            return self._write_error_video_report(video, index, total, output_dir, options, exc, on_event, on_log)

    def _record_video_summary(
        self,
        summary: dict[str, Any],
        videos: list[Path],
        index: int,
        output_dir: Path,
        summaries: list[dict[str, Any]],
        started_at: float,
    ) -> None:
        input_video = str(summary.get("input_video") or "")
        if (
            input_video
            and input_video not in self.current_state["completed_videos"]
            and summary.get("status") == "PASSED"
        ):
            self.current_state["completed_videos"].append(input_video)
        if input_video and input_video not in self.current_state["failed_videos"] and summary.get("status") != "PASSED":
            self.current_state["failed_videos"].append(input_video)
        finished = set(self.current_state.get("completed_videos", [])) | set(
            self.current_state.get("failed_videos", [])
        )
        self.current_state["pending_videos"] = [str(path) for path in videos if str(path) not in finished]
        self.current_state["current_video_index"] = max(0, min(index - 1, len(videos) - 1)) if videos else 0
        self.current_state["current_video"] = input_video
        self.current_state["status"] = "RUNNING" if self.current_state["pending_videos"] else "DONE"
        self.current_state["last_updated"] = _now()
        write_json(output_dir / "batch_state.json", self.current_state)
        self.report_writer.write_batch_report(
            output_dir=output_dir,
            batch_state=self.current_state,
            videos=summaries,
            started_at=started_at,
        )

    def _process_one_video(
        self,
        *,
        video: Path,
        index: int,
        total: int,
        options: BatchAutoOptions,
        output_dir: Path,
        on_event: BatchEventCallback | None,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        if self.stop_event.is_set():
            return self._write_skipped_video_report(video, index, total, output_dir, options, on_event, on_log)
        video_dir = output_dir / safe_video_stem(video)
        video_dir.mkdir(parents=True, exist_ok=True)
        self._current_video_log_path = video_dir / "video_lifecycle.log"
        cache = VideoCacheManager(video, video_dir)
        self.current_state.update(
            current_video_index=index - 1,
            current_video=str(video),
            current_attempt=1,
            status="STARTED",
            last_updated=_now(),
        )
        write_json(video_dir / "batch_state.json", self.current_state)
        self._state(index, total, video, "STARTED", 1, on_event)
        self._log(on_log, f"[Video {index}/{total}] Bắt đầu: {video.name}")

        self._log(
            on_log,
            f"[Video {index}/{total}] Quy tac: hoan tat render + QA + auto-optimize video nay truoc khi sang video tiep theo.",
        )
        for step in BATCH_VIDEO_WORKFLOW_STEPS:
            self._log(on_log, f"[Video {index}/{total}] {step}")

        self._state(index, total, video, "LOADING_CONFIG", 1, on_event)
        self._log(on_log, f"[Video {index}/{total}] Load cấu hình workflow đã lưu")
        workflow_payload = (
            workflow_payload_from_saved_config(self.app_config) if options.use_saved_workflow_config else {}
        )
        workflow_payload.update(options.workflow_config or {})
        attempt_config: dict[str, Any] = {}
        attempts: list[dict[str, Any]] = []
        best_attempt: dict[str, Any] | None = None
        previous_performance: dict[str, Any] | None = None
        speed_optimized_config: dict[str, Any] | None = None
        rollback_count = 0
        final_output = ""
        final_status = "FAILED_NEED_MANUAL_CHECK"

        for attempt in range(1, options.max_retry + 1):
            self.current_state.update(
                current_attempt=attempt, status=f"RENDERING_ATTEMPT_{attempt}", last_updated=_now()
            )
            write_json(video_dir / "batch_state.json", self.current_state)
            self._state(index, total, video, f"RENDERING_ATTEMPT_{attempt}", attempt, on_event)
            self._log(on_log, f"[Video {index}/{total}] Render attempt {attempt}...")

            def _on_workflow_log(line: str, i: int = index, t: int = total, source_video: Path = video) -> None:
                step_state = _workflow_step_state_from_log(line)
                if step_state is not None:
                    state, progress = step_state
                    self._state(i, t, source_video, state, attempt, on_event, video_progress=progress)
                self._log(on_log, f"[Video {i}/{t}] {line}")

            execution = self.executor.render_video(
                video_path=video,
                video_dir=video_dir,
                attempt=attempt,
                workflow_payload=workflow_payload,
                attempt_config=attempt_config,
                cancel_event=self.stop_event,
                pause_event=self.pause_event,
                on_log=_on_workflow_log,
            )

            attempt_dir = video_dir / f"attempt_{attempt}"
            self._state(index, total, video, f"EVALUATING_QUALITY_ATTEMPT_{attempt}", attempt, on_event)
            self._log(on_log, f"[Video {index}/{total}] Evaluate quality attempt {attempt}...")
            evaluate_started = monotonic()
            evaluation = self.video_evaluator.evaluate_video_quality(
                input_video=video,
                output_video=execution.output_path,
                attempt_dir=attempt_dir,
                attempt=attempt,
                artifacts=execution.artifacts,
                quality_threshold=options.quality_threshold,
                render_error=execution.error,
            )
            measured_timings = dict(execution.step_timings)
            measured_timings["evaluate"] = float(measured_timings.get("evaluate", 0.0) or 0.0) + max(
                0.0, monotonic() - evaluate_started
            )
            execution.step_timings = measured_timings
            self._log(on_log, f"[Video {index}/{total}] Quality score: {evaluation.quality_score}/100")

            self._state(index, total, video, f"EVALUATING_SPEED_ATTEMPT_{attempt}", attempt, on_event)
            self._log(on_log, f"[Video {index}/{total}] Evaluate speed attempt {attempt}...")
            performance = self.performance_evaluator.evaluate_video_performance(
                input_video=video,
                output_video=execution.output_path,
                attempt_dir=attempt_dir,
                attempt=attempt,
                duration_video_seconds=evaluation.duration_input,
                step_timings=measured_timings,
                evaluation_quality_score=evaluation.quality_score,
                speed_ratio_threshold=options.speed_ratio_threshold,
                cache_used=execution.cache_used,
                cache_missed=execution.cache_missed,
                skipped_steps=execution.skipped_steps,
                previous_performance=previous_performance,
            )
            previous_performance = performance.to_dict()
            self._log(on_log, f"[Video {index}/{total}] Speed ratio: {performance.speed_ratio:.2f}x")
            for line in self._quality_review_lines(evaluation, performance):
                self._log(on_log, f"[Video {index}/{total}] QA: {line}")
            if evaluation.problems:
                self._log(on_log, f"[Video {index}/{total}] Lỗi chất lượng: {', '.join(evaluation.problems)}")
            if performance.bottlenecks:
                self._log(on_log, f"[Video {index}/{total}] Lỗi tốc độ: {', '.join(performance.bottlenecks)}")

            if speed_optimized_config and evaluation.quality_score < options.quality_threshold:
                attempt_config, rollback = rollback_speed_config(
                    speed_optimized_config, attempt_config, "quality_score tụt sau speed optimize"
                )
                rollback_count += 1
                performance.auto_speed_fixes.extend(rollback.fixes)
                write_json(attempt_dir / "performance.json", performance.to_dict())
                write_auto_fix_log(attempt_dir / "auto_fixes.json", attempt=attempt, quality=rollback, speed=None)
                self._log(on_log, f"[Video {index}/{total}] Rollback speed config: {rollback.rollback_reason}")

            write_json(attempt_dir / "evaluation.json", evaluation.to_dict())
            write_json(attempt_dir / "performance.json", performance.to_dict())
            attempt_record: dict[str, Any] = {
                "attempt": attempt,
                "output": execution.output_path,
                "evaluation": evaluation.to_dict(),
                "performance": performance.to_dict(),
                "auto_fixes": {"quality": {}, "speed": {}},
                "workflow": execution.to_dict(),
            }
            attempts.append(attempt_record)
            if not (attempt_dir / "auto_fixes.json").exists():
                write_auto_fix_log(attempt_dir / "auto_fixes.json", attempt=attempt, quality=None, speed=None)
            if best_attempt is None or evaluation.quality_score > int(
                (best_attempt.get("evaluation") or {}).get("quality_score", -1)
            ):
                best_attempt = attempt_record

            self._update_row(index, total, video, evaluation, performance, execution.output_path, on_event)
            if evaluation.passed and performance.acceptable:
                final_output = self._save_final_output(video_dir, video, execution.output_path)
                final_status = "PASSED"
                self._state(index, total, video, "PASSED", attempt, on_event)
                self._log(on_log, f"[Video {index}/{total}] PASSED")
                break
            if self.stop_event.is_set():
                self._log(on_log, f"[Video {index}/{total}] Đã nhận lệnh dừng, sẽ xuất report rồi kết thúc batch.")
                break

            if attempt >= options.max_retry:
                break
            self._wait_if_paused(on_event, on_log)
            if self.stop_event.is_set():
                self._log(on_log, f"[Video {index}/{total}] Đã nhận lệnh dừng trước retry tiếp theo.")
                break

            quality_fix: AutoFixResult | None = None
            speed_fix: AutoFixResult | None = None
            self._state(index, total, video, "OPTIMIZING_QUALITY", attempt, on_event)
            if options.optimize_quality and not evaluation.passed:
                attempt_config, quality_fix = optimize_quality_for_this_video(attempt_config, evaluation, attempt)
                evaluation.auto_fixes.extend(quality_fix.fixes)
                self._log(on_log, f"[Video {index}/{total}] Auto quality fix: {', '.join(quality_fix.fixes)}")

            if (
                options.optimize_speed
                and evaluation.quality_score >= options.quality_threshold
                and not performance.acceptable
            ):
                self._state(index, total, video, "OPTIMIZING_SPEED", attempt, on_event)
                speed_optimized_config = dict(attempt_config)
                attempt_config, speed_fix = optimize_speed_for_this_video(
                    attempt_config, performance, evaluation, attempt
                )
                performance.auto_speed_fixes.extend(speed_fix.fixes)
                self._log(on_log, f"[Video {index}/{total}] Auto speed fix: {', '.join(speed_fix.fixes)}")

            write_json(attempt_dir / "evaluation.json", evaluation.to_dict())
            write_json(attempt_dir / "performance.json", performance.to_dict())
            write_auto_fix_log(attempt_dir / "auto_fixes.json", attempt=attempt, quality=quality_fix, speed=speed_fix)
            attempt_record["evaluation"] = evaluation.to_dict()
            attempt_record["performance"] = performance.to_dict()
            attempt_record["auto_fixes"] = {
                "quality": quality_fix.to_dict() if quality_fix else {},
                "speed": speed_fix.to_dict() if speed_fix else {},
            }

        if not final_output:
            final_status = "FAILED_NEED_MANUAL_CHECK"
            if best_attempt and Path(str(best_attempt.get("output") or "")).exists():
                final_output = self._save_final_output(video_dir, video, str(best_attempt.get("output")))
            self._state(
                index, total, video, "NEED_MANUAL_CHECK", int(self.current_state.get("current_attempt") or 1), on_event
            )
            self._log(on_log, f"[Video {index}/{total}] NEED_MANUAL_CHECK")

        original_info = {}
        try:
            original_info = self.executor.ffmpeg.probe(str(video)).to_dict()
            cache.write_original_info(original_info)
        except Exception:
            pass
        report = self.report_writer.write_video_report(
            video_dir=video_dir,
            video_path=video,
            final_output=final_output,
            status=final_status,
            attempts=attempts,
            original_info=original_info,
            saved_config=workflow_payload,
            batch_index=index,
            total_videos=total,
        )
        self._log(on_log, f"[Video {index}/{total}] Đã xuất report riêng")
        latest_eval = (attempts[-1].get("evaluation") if attempts else {}) or {}
        latest_perf = (attempts[-1].get("performance") if attempts else {}) or {}
        slowest = latest_perf.get("slowest_steps") or []
        summary = {
            "index": index,
            "input_video": str(video),
            "file": video.name,
            "status": final_status,
            "attempts": len(attempts),
            "quality_score": latest_eval.get("quality_score", 0),
            "speed_score": latest_perf.get("speed_score", 0),
            "speed_ratio": latest_perf.get("speed_ratio", 0),
            "total_process_seconds": latest_perf.get("total_process_seconds", 0),
            "slowest_step": slowest[0].get("step") if slowest and isinstance(slowest[0], dict) else "",
            "output": final_output,
            "report": str(Path(video_dir) / "final" / "report.html"),
            "log": str(video_dir / "video_lifecycle.log"),
            "problems": latest_eval.get("problems", []),
            "cache_used_count": len(latest_perf.get("cache_used", [])),
            "rollback_count": rollback_count,
            "auto_fixes": report.get("auto_fixes", []),
        }
        self._emit(
            on_event,
            {
                "type": "video_update",
                "index": index,
                "total": total,
                "file": video.name,
                "input_video": str(video),
                "worker": self._worker_label,
                "state": final_status,
                "attempt": len(attempts),
                "quality_score": summary["quality_score"],
                "speed_score": summary["speed_score"],
                "speed_ratio": summary["speed_ratio"],
                "total_process_seconds": summary["total_process_seconds"],
                "slowest_step": summary["slowest_step"],
                "output": final_output,
                "log": str(video_dir / "video_lifecycle.log"),
                "report": str(Path(video_dir) / "final" / "report.html"),
                "batch_progress": int((index / max(total, 1)) * 100),
                "video_progress": 100,
            },
        )
        return summary

    def _write_skipped_video_report(
        self,
        video: Path,
        index: int,
        total: int,
        output_dir: Path,
        options: BatchAutoOptions,
        on_event: BatchEventCallback | None,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        video_dir = output_dir / safe_video_stem(video)
        attempt_dir = video_dir / "attempt_1"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        self._current_video_log_path = video_dir / "video_lifecycle.log"
        self._state(index, total, video, "SKIPPED", 1, on_event)
        self._log(on_log, f"[Video {index}/{total}] SKIPPED: dừng trước khi bắt đầu render")
        evaluation = {
            "input_video": str(video),
            "output_video": "",
            "attempt": 1,
            "duration_input": 0,
            "duration_output": 0,
            "resolution_input": "",
            "resolution_output": "",
            "fps_input": 0,
            "fps_output": 0,
            "has_video": False,
            "has_audio": False,
            "has_subtitle_file": False,
            "has_voice": False,
            "subtitle_burned": False,
            "old_text_blur_score": 0,
            "voice_sync_score": 0,
            "audio_score": 0,
            "visual_score": 0,
            "quality_score": 0,
            "passed": False,
            "problems": ["batch stopped before this video started"],
            "auto_fixes": [],
            "manual_check_required": False,
            "frame_paths": [],
        }
        performance = {
            "input_video": str(video),
            "output_video": "",
            "attempt": 1,
            "duration_video_seconds": 0,
            "total_process_seconds": 0,
            "speed_ratio": 0,
            "speed_score": 0,
            "acceptable": False,
            "steps": dict.fromkeys(STEP_KEYS, 0),
            "slowest_steps": [],
            "bottlenecks": [],
            "cache_used": [],
            "cache_missed": [],
            "skipped_steps": list(STEP_KEYS),
            "optimization_suggestions": [],
            "auto_speed_fixes": [],
            "speed_improvement_percent": 0,
            "quality_score": 0,
            "overall_score": 0,
        }
        write_json(attempt_dir / "evaluation.json", evaluation)
        write_json(attempt_dir / "performance.json", performance)
        write_auto_fix_log(attempt_dir / "auto_fixes.json", attempt=1, quality=None, speed=None)
        attempts = [
            {
                "attempt": 1,
                "output": "",
                "evaluation": evaluation,
                "performance": performance,
                "auto_fixes": {},
                "workflow": {"skipped": True},
            }
        ]
        self.report_writer.write_video_report(
            video_dir=video_dir,
            video_path=video,
            final_output=str(attempt_dir / "output.mp4"),
            status="SKIPPED",
            attempts=attempts,
            original_info={},
            saved_config=options.workflow_config,
            batch_index=index,
            total_videos=total,
        )
        self._log(on_log, f"[Video {index}/{total}] Đã xuất report riêng")
        return {
            "index": index,
            "input_video": str(video),
            "file": video.name,
            "status": "SKIPPED",
            "attempts": 1,
            "quality_score": 0,
            "speed_score": 0,
            "speed_ratio": 0,
            "total_process_seconds": 0,
            "slowest_step": "",
            "output": "",
            "report": str(Path(video_dir) / "final" / "report.html"),
            "log": str(video_dir / "video_lifecycle.log"),
            "problems": ["batch stopped before this video started"],
            "cache_used_count": 0,
            "rollback_count": 0,
            "auto_fixes": [],
        }

    def _save_final_output(self, video_dir: Path, video: Path, output_path: str) -> str:
        final_dir = video_dir / "final"
        final_dir.mkdir(parents=True, exist_ok=True)
        target = final_dir / f"{safe_video_stem(video)}_final.mp4"
        source = Path(output_path)
        if source.exists() and source.is_file():
            shutil.copy2(source, target)
        return str(target)

    def _write_error_video_report(
        self,
        video: Path,
        index: int,
        total: int,
        output_dir: Path,
        options: BatchAutoOptions,
        exc: Exception,
        on_event: BatchEventCallback | None,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        video_dir = output_dir / safe_video_stem(video)
        attempt_dir = video_dir / "attempt_1"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        self._current_video_log_path = video_dir / "video_lifecycle.log"
        self._state(index, total, video, "ERROR", 1, on_event)
        self._log(on_log, f"[Video {index}/{total}] ERROR: {exc}")
        evaluation = {
            "input_video": str(video),
            "output_video": str(attempt_dir / "output.mp4"),
            "attempt": 1,
            "duration_input": 0,
            "duration_output": 0,
            "resolution_input": "",
            "resolution_output": "",
            "fps_input": 0,
            "fps_output": 0,
            "has_video": False,
            "has_audio": False,
            "has_subtitle_file": False,
            "has_voice": False,
            "subtitle_burned": False,
            "old_text_blur_score": 0,
            "voice_sync_score": 0,
            "audio_score": 0,
            "visual_score": 0,
            "quality_score": 0,
            "passed": False,
            "problems": [str(exc)],
            "auto_fixes": [],
            "manual_check_required": True,
            "frame_paths": [],
        }
        performance = {
            "input_video": str(video),
            "output_video": str(attempt_dir / "output.mp4"),
            "attempt": 1,
            "duration_video_seconds": 0,
            "total_process_seconds": 0,
            "speed_ratio": 0,
            "speed_score": 0,
            "acceptable": False,
            "steps": dict.fromkeys(STEP_KEYS, 0),
            "slowest_steps": [],
            "bottlenecks": ["error"],
            "cache_used": [],
            "cache_missed": [],
            "skipped_steps": [],
            "optimization_suggestions": [],
            "auto_speed_fixes": [],
            "speed_improvement_percent": 0,
            "quality_score": 0,
            "overall_score": 0,
        }
        write_json(attempt_dir / "evaluation.json", evaluation)
        write_json(attempt_dir / "performance.json", performance)
        write_auto_fix_log(attempt_dir / "auto_fixes.json", attempt=1, quality=None, speed=None)
        original_info = {}
        try:
            original_info = self.executor.ffmpeg.probe(str(video)).to_dict()
        except Exception:
            pass
        attempts = [
            {
                "attempt": 1,
                "output": str(attempt_dir / "output.mp4"),
                "evaluation": evaluation,
                "performance": performance,
                "auto_fixes": {},
                "workflow": {"error": str(exc)},
            }
        ]
        self.report_writer.write_video_report(
            video_dir=video_dir,
            video_path=video,
            final_output=str(attempt_dir / "output.mp4"),
            status="ERROR",
            attempts=attempts,
            original_info=original_info,
            saved_config=options.workflow_config,
            batch_index=index,
            total_videos=total,
        )
        self._log(on_log, f"[Video {index}/{total}] Da xuat report rieng")
        return {
            "index": index,
            "input_video": str(video),
            "file": video.name,
            "status": "ERROR",
            "attempts": 1,
            "quality_score": 0,
            "speed_score": 0,
            "speed_ratio": 0,
            "total_process_seconds": 0,
            "slowest_step": "",
            "output": str(attempt_dir / "output.mp4"),
            "report": str(Path(video_dir) / "final" / "report.html"),
            "log": str(video_dir / "video_lifecycle.log"),
            "problems": [str(exc)],
            "cache_used_count": 0,
            "rollback_count": 0,
            "auto_fixes": [],
        }

    def _wait_if_paused(self, on_event: BatchEventCallback | None, on_log: LogCallback | None) -> None:
        if not self.pause_event.is_set():
            return
        self.current_state["status"] = "PAUSED"
        self._emit(on_event, {"type": "batch_paused", "state": self.current_state})
        self._log(on_log, "Batch Auto: đã tạm dừng sau attempt hiện tại")
        while self.pause_event.is_set() and not self.stop_event.is_set():
            sleep(0.25)
        if not self.stop_event.is_set():
            self._log(on_log, "Batch Auto: tiếp tục")

    def _state(
        self,
        index: int,
        total: int,
        video: Path,
        state: str,
        attempt: int,
        on_event: BatchEventCallback | None,
        *,
        video_progress: int | None = None,
    ) -> None:
        self.current_state.update(
            current_video_index=index - 1,
            current_video=str(video),
            current_attempt=attempt,
            status=state,
            last_updated=_now(),
        )
        self._write_live_batch_state()
        self._emit(
            on_event,
            {
                "type": "video_state",
                "index": index,
                "total": total,
                "file": video.name,
                "input_video": str(video),
                "worker": self._worker_label,
                "state": state,
                "attempt": attempt,
                "batch_progress": int(((index - 1) / max(total, 1)) * 100),
                "video_progress": _video_progress(state) if video_progress is None else video_progress,
                "state_json": self.current_state,
            },
        )

    def _quality_review_lines(self, evaluation: Any, performance: Any) -> list[str]:
        duration_input = float(getattr(evaluation, "duration_input", 0.0) or 0.0)
        duration_output = float(getattr(evaluation, "duration_output", 0.0) or 0.0)
        duration_delta = abs(duration_output - duration_input) if duration_input and duration_output else 0.0
        speed_ratio = float(getattr(performance, "speed_ratio", 0.0) or 0.0)
        slowest_steps = list(getattr(performance, "slowest_steps", []) or [])
        slowest = (
            str((slowest_steps[0] or {}).get("step") or "")
            if slowest_steps and isinstance(slowest_steps[0], dict)
            else ""
        )
        translated_ok = bool(getattr(evaluation, "has_subtitle_file", False))
        subtitle_ok = bool(getattr(evaluation, "subtitle_burned", False))
        voice_sync = float(getattr(evaluation, "voice_sync_score", 0.0) or 0.0)
        audio_score = float(getattr(evaluation, "audio_score", 0.0) or 0.0)
        blur_score = float(getattr(evaluation, "old_text_blur_score", 0.0) or 0.0)
        visual_score = float(getattr(evaluation, "visual_score", 0.0) or 0.0)
        has_voice = bool(getattr(evaluation, "has_voice", False))
        has_audio = bool(getattr(evaluation, "has_audio", False))
        has_video = bool(getattr(evaluation, "has_video", False))
        return [
            f"Am thanh co khop khong: {_ok_text(has_voice and voice_sync >= 70)} (voice_sync={voice_sync:.1f}/100, audio={audio_score:.1f}/100)",
            f"Phu de co dung timing khong: {_ok_text(subtitle_ok and voice_sync >= 65)} (subtitle_burned={subtitle_ok}, voice_sync={voice_sync:.1f}/100)",
            f"Dich co sat nghia khong: {_ok_text(translated_ok)} (co file phu de dich={translated_ok}; neu STT nghe sai thi retry/ghi problem)",
            f"Chu goc da duoc blur chua: {_ok_text(blur_score >= 70)} (blur_score={blur_score:.1f}/100)",
            f"Phu de moi co de doc khong: {_ok_text(subtitle_ok and visual_score >= 55)} (visual={visual_score:.1f}/100)",
            f"Video co loi hinh/am/thoi luong khong: {_ok_text(has_video and has_audio and duration_delta <= 2.0)} (input={duration_input:.2f}s, output={duration_output:.2f}s, lech={duration_delta:.2f}s)",
            f"Toc do xu ly co cham khong: {_ok_text(bool(getattr(performance, 'acceptable', False)))} (ratio={speed_ratio:.2f}x, slowest={slowest or 'none'})",
        ]

    def _update_row(
        self,
        index: int,
        total: int,
        video: Path,
        evaluation: Any,
        performance: Any,
        output: str,
        on_event: BatchEventCallback | None,
    ) -> None:
        self._emit(
            on_event,
            {
                "type": "video_update",
                "index": index,
                "total": total,
                "file": video.name,
                "input_video": str(video),
                "worker": self._worker_label,
                "state": "EVALUATED",
                "attempt": evaluation.attempt,
                "quality_score": evaluation.quality_score,
                "speed_score": performance.speed_score,
                "speed_ratio": performance.speed_ratio,
                "total_process_seconds": performance.total_process_seconds,
                "slowest_step": performance.slowest_steps[0]["step"] if performance.slowest_steps else "",
                "output": output,
                "log": str(Path(output).parents[1] / "video_lifecycle.log") if output else "",
                "report": str(Path(output).parents[1] / "final" / "report.html") if output else "",
                "batch_progress": int((index / max(total, 1)) * 100),
                "video_progress": 90,
            },
        )

    def _emit(self, on_event: BatchEventCallback | None, event: dict[str, Any]) -> None:
        if on_event:
            on_event(event)

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        self._append_log_file(self._batch_log_path, message)
        self._append_log_file(self._current_video_log_path, message)
        if on_log:
            on_log(message)

    def _write_live_batch_state(self) -> None:
        if self._batch_state_path is None:
            return
        try:
            write_json(self._batch_state_path, self.current_state)
        except Exception:
            pass

    def _append_log_file(self, path: Path | None, message: str) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(str(message).rstrip() + "\n")

    def _load_resume_state(
        self,
        output_dir: Path,
        options: BatchAutoOptions,
        videos: list[Path],
        on_log: LogCallback | None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        state_path = output_dir / "batch_state.json"
        state = read_json(state_path, {})
        if not isinstance(state, dict):
            return None, []
        if str(state.get("input_folder") or "") != str(options.input_folder):
            return None, []
        if str(state.get("output_folder") or "") != str(output_dir):
            return None, []
        if str(state.get("status") or "").upper() in {"DONE"}:
            return None, []
        summaries: list[dict[str, Any]] = []
        for video in videos:
            report_path = output_dir / safe_video_stem(video) / "final" / "report.json"
            report = read_json(report_path, {})
            if not isinstance(report, dict) or not report:
                continue
            summaries.append(
                {
                    "index": len(summaries) + 1,
                    "input_video": str(report.get("input_video") or video),
                    "file": video.name,
                    "status": report.get("status", ""),
                    "attempts": len(report.get("attempts", [])),
                    "quality_score": ((report.get("quality") or {}).get("quality_score", 0)),
                    "speed_score": ((report.get("speed") or {}).get("speed_score", 0)),
                    "speed_ratio": ((report.get("speed") or {}).get("speed_ratio", 0)),
                    "total_process_seconds": ((report.get("speed") or {}).get("total_process_seconds", 0)),
                    "slowest_step": (((report.get("speed") or {}).get("slowest_steps") or [{}])[0] or {}).get(
                        "step", ""
                    ),
                    "output": report.get("final_output", ""),
                    "report": str(report_path.with_suffix(".html")),
                    "log": str(output_dir / safe_video_stem(video) / "video_lifecycle.log"),
                    "problems": ((report.get("quality") or {}).get("problems", [])),
                    "cache_used_count": len((report.get("speed") or {}).get("cache_used") or []),
                    "rollback_count": sum(
                        1
                        for item in report.get("auto_fixes", [])
                        if ((item.get("quality") or {}).get("rollback") or (item.get("speed") or {}).get("rollback"))
                    ),
                    "auto_fixes": report.get("auto_fixes", []),
                }
            )
        if summaries:
            self._log(on_log, f"Batch Auto: resume từ batch_state.json, đã có {len(summaries)} video có report.")
        return state, summaries


def _row(index: int, path: Path) -> dict[str, Any]:
    return {
        "index": index,
        "file": path.name,
        "path": str(path),
        "state": "WAITING",
        "attempt": 0,
        "quality_score": "",
        "speed_score": "",
        "total_process_seconds": "",
        "slowest_step": "",
        "output": "",
    }


def _input_videos(options: BatchAutoOptions) -> list[Path]:
    if options.input_videos:
        videos: list[Path] = []
        seen: set[str] = set()
        for item in options.input_videos:
            path = Path(item)
            key = str(path)
            if key in seen or not path.exists() or not path.is_file():
                continue
            if path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv"}:
                continue
            videos.append(path)
            seen.add(key)
        return videos
    return scan_videos(options.input_folder)


def _workflow_step_state_from_log(message: str) -> tuple[str, int] | None:
    match = re.match(r"\s*\[(\d{1,2})/12\]", str(message or ""))
    if not match:
        return None
    return BATCH_WORKFLOW_STEP_STATES.get(int(match.group(1)))

def _video_progress(state: str) -> int:
    for workflow_state, progress in BATCH_WORKFLOW_STEP_STATES.values():
        if state == workflow_state:
            return progress
    if state.startswith("RENDERING"):
        return 25
    if state.startswith("EVALUATING_QUALITY"):
        return 55
    if state.startswith("EVALUATING_SPEED"):
        return 72
    if state.startswith("OPTIMIZING"):
        return 84
    if state in {"PASSED", "NEED_MANUAL_CHECK", "FAILED_AFTER_RETRY"}:
        return 100
    return 5


def _ok_text(value: bool) -> str:
    return "OK" if value else "CAN_TOI_UU"


def _now() -> str:
    return datetime.now(UTC).isoformat()
