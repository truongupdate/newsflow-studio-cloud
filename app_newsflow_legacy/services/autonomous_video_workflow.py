from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from app_newsflow_legacy.services.render_service import RESOLUTION_DRAFT
from app_newsflow_legacy.services.video_pipeline_service import VideoQualityGateState


@dataclass(frozen=True)
class AutonomousVideoWorkflowOptions:
    duration: str = "medium_30"
    template: str = "tiktok_news"
    max_content_concurrent: int = 1
    render_resolution: str = RESOLUTION_DRAFT
    voice_id: str | None = None
    render_overlay_options: dict[str, object] = field(default_factory=dict)
    max_quality_rounds: int = 1
    max_workflow_iterations: int = 1
    selected_angle: dict[str, Any] | None = None


@dataclass(frozen=True)
class QualityGateSummary:
    video_id: int
    score: float | None
    publish_ready: bool
    passed: bool
    issues: tuple[str, ...] = ()
    critical_failures: tuple[str, ...] = ()
    suggested_fixes: dict[str, object] = field(default_factory=dict)
    review_error: str | None = None
    final_video_path: str = ""


@dataclass(frozen=True)
class WorkflowImprovementRecommendation:
    scope: str
    message: str
    video_ids: tuple[int, ...] = ()
    suggested_options: dict[str, object] = field(default_factory=dict)


@dataclass
class AutonomousVideoWorkflowOutcome:
    crawled_article_ids: list[int] = field(default_factory=list)
    content_job_ids: list[int] = field(default_factory=list)
    completed_job_ids: list[int] = field(default_factory=list)
    skipped_job_ids: list[int] = field(default_factory=list)
    failed_job_ids: list[int] = field(default_factory=list)
    draft_video_ids: list[int] = field(default_factory=list)
    rendered_video_ids: list[int] = field(default_factory=list)
    publish_ready_video_ids: list[int] = field(default_factory=list)
    needs_improvement_video_ids: list[int] = field(default_factory=list)
    render_failed_video_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    quality_rounds_by_video: dict[int, int] = field(default_factory=dict)
    quality_gates: dict[int, QualityGateSummary] = field(default_factory=dict)
    improvement_recommendations: list[WorkflowImprovementRecommendation] = field(
        default_factory=list
    )
    workflow_iterations: list[Any] = field(default_factory=list)
    loop_iterations_run: int = 1
    loop_stopped_reason: str = "single_run"


class CrawlerPort(Protocol):
    async def crawl_active_sources(self) -> list[Any]: ...


class ContentJobBatchPort(Protocol):
    async def enqueue(self, article_ids: list[int], **kwargs: Any) -> Any: ...

    async def run_many(self, job_ids: list[int], *, max_concurrent: int | None = None) -> Any: ...

    async def handoff_many_to_video(self, job_ids: list[int]) -> Any: ...


class VideoPipelinePort(Protocol):
    async def run(self, video_id: int, **kwargs: Any) -> Any: ...

    def latest_quality_gate(self, video_id: int) -> VideoQualityGateState | None: ...


def _ints(values: Any) -> list[int]:
    result: list[int] = []
    for value in values or []:
        try:
            result.append(int(value))
        except (TypeError, ValueError):
            continue
    return result


def _unique_positive(values: Any) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for value in values or []:
        try:
            item = int(value)
        except (TypeError, ValueError):
            continue
        if item <= 0 or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _append_unique(values: list[int], value: int) -> None:
    if value not in values:
        values.append(value)


def _quality_summary(gate: VideoQualityGateState) -> QualityGateSummary:
    return QualityGateSummary(
        video_id=int(gate.video_id),
        score=gate.score,
        publish_ready=bool(gate.publish_ready),
        passed=bool(gate.passed),
        issues=tuple(gate.issues),
        critical_failures=tuple(gate.critical_failures),
        suggested_fixes=dict(gate.suggested_fixes),
        review_error=gate.review_error,
        final_video_path=gate.final_video_path,
    )


def _errors_for_video(outcome: AutonomousVideoWorkflowOutcome, video_id: int) -> list[str]:
    prefix = f"Video {video_id}:"
    return [error for error in outcome.errors if str(error).startswith(prefix)]

def _first_gate_feedback(gate: QualityGateSummary) -> str:
    feedback = list(gate.critical_failures or ()) + list(gate.issues or ())
    if gate.review_error:
        feedback.append(gate.review_error)
    return str(feedback[0]) if feedback else "No safe fix was suggested by the quality gate."

def _build_recommendations(
    outcome: AutonomousVideoWorkflowOutcome,
) -> list[WorkflowImprovementRecommendation]:
    recommendations: list[WorkflowImprovementRecommendation] = []
    for video_id in outcome.render_failed_video_ids:
        errors = _errors_for_video(outcome, video_id)
        detail = errors[0].removeprefix(f"Video {video_id}:").strip() if errors else "unknown"
        recommendations.append(
            WorkflowImprovementRecommendation(
                scope="render_pipeline",
                message=f"Fix render pipeline failure for video {video_id}: {detail}.",
                video_ids=(video_id,),
            )
        )
    for video_id, gate in outcome.quality_gates.items():
        if gate.publish_ready:
            continue
        if gate.suggested_fixes:
            keys = ", ".join(sorted(gate.suggested_fixes))
            recommendations.append(
                WorkflowImprovementRecommendation(
                    scope="render_settings",
                    message=f"Apply quality-gate fixes for video {video_id}: {keys}.",
                    video_ids=(video_id,),
                    suggested_options=dict(gate.suggested_fixes),
                )
            )
            continue
        scope = "quality_reviewer" if gate.review_error else "code_or_prompt_improvement"
        recommendations.append(
            WorkflowImprovementRecommendation(
                scope=scope,
                message=(
                    f"Improve workflow code or generation prompts for video {video_id}: "
                    f"{_first_gate_feedback(gate)}"
                ),
                video_ids=(video_id,),
            )
        )
    return recommendations

def _safe_recommended_options(outcome: AutonomousVideoWorkflowOutcome) -> dict[str, object]:
    options: dict[str, object] = {}
    for recommendation in outcome.improvement_recommendations:
        if recommendation.scope != "render_settings":
            continue
        options.update(dict(recommendation.suggested_options))
    return options

def _merge_workflow_options(
    options: AutonomousVideoWorkflowOptions,
    updates: dict[str, object],
) -> AutonomousVideoWorkflowOptions:
    if not updates:
        return options
    overlay_options = dict(options.render_overlay_options)
    overlay_options.update(updates)
    return replace(options, render_overlay_options=overlay_options)

def _outcome_publish_ready(outcome: AutonomousVideoWorkflowOutcome) -> bool:
    return bool(outcome.publish_ready_video_ids) and not (
        outcome.needs_improvement_video_ids or outcome.render_failed_video_ids
    )

def _loop_reason(outcome: AutonomousVideoWorkflowOutcome, *, exhausted: bool) -> str:
    if _outcome_publish_ready(outcome):
        return "publish_ready"
    if exhausted:
        return "max_iterations"
    return "needs_improvement"


class AutonomousVideoWorkflowService:
    def __init__(
        self,
        *,
        content_jobs: ContentJobBatchPort,
        video_pipeline: VideoPipelinePort,
        crawler: CrawlerPort | None = None,
    ) -> None:
        self._crawler = crawler
        self._content_jobs = content_jobs
        self._video_pipeline = video_pipeline

    async def run_from_crawl(
        self, options: AutonomousVideoWorkflowOptions | None = None
    ) -> AutonomousVideoWorkflowOutcome:
        if self._crawler is None:
            raise ValueError("Crawler is required for run_from_crawl().")
        summaries = await self._crawler.crawl_active_sources()
        article_ids = _unique_positive(
            article_id
            for summary in summaries
            for article_id in getattr(summary, "new_article_ids", [])
        )
        return await self.run_from_articles(article_ids, options=options)

    async def run_until_ready_from_crawl(
        self, options: AutonomousVideoWorkflowOptions | None = None
    ) -> AutonomousVideoWorkflowOutcome:
        if self._crawler is None:
            raise ValueError("Crawler is required for run_until_ready_from_crawl().")
        summaries = await self._crawler.crawl_active_sources()
        article_ids = _unique_positive(
            article_id
            for summary in summaries
            for article_id in getattr(summary, "new_article_ids", [])
        )
        return await self.run_until_ready_from_articles(article_ids, options=options)

    async def run_until_ready_from_articles(
        self,
        article_ids: list[int],
        *,
        options: AutonomousVideoWorkflowOptions | None = None,
    ) -> AutonomousVideoWorkflowOutcome:
        opts = options or AutonomousVideoWorkflowOptions()
        max_iterations = max(1, min(10, int(opts.max_workflow_iterations or 1)))
        iterations: list[AutonomousVideoWorkflowOutcome] = []
        outcome = AutonomousVideoWorkflowOutcome()
        current_options = opts
        for index in range(max_iterations):
            outcome = await self.run_from_articles(article_ids, options=current_options)
            iterations.append(replace(outcome))
            if _outcome_publish_ready(outcome):
                break
            if index < max_iterations - 1:
                current_options = _merge_workflow_options(
                    current_options,
                    _safe_recommended_options(outcome),
                )
        outcome.workflow_iterations = iterations
        outcome.loop_iterations_run = len(iterations)
        outcome.loop_stopped_reason = _loop_reason(
            outcome,
            exhausted=len(iterations) >= max_iterations,
        )
        return outcome

    async def run_from_articles(
        self,
        article_ids: list[int],
        *,
        options: AutonomousVideoWorkflowOptions | None = None,
    ) -> AutonomousVideoWorkflowOutcome:
        opts = options or AutonomousVideoWorkflowOptions()
        ids = _unique_positive(article_ids)
        outcome = AutonomousVideoWorkflowOutcome(crawled_article_ids=ids)
        if not ids:
            return outcome

        enqueue = await self._content_jobs.enqueue(
            ids,
            duration=opts.duration,
            template=opts.template,
            auto_start=False,
            selected_angle=opts.selected_angle,
        )
        outcome.content_job_ids.extend(_ints(getattr(enqueue, "created_ids", [])))
        outcome.errors.extend(str(item) for item in getattr(enqueue, "errors", []) or [])
        if not outcome.content_job_ids:
            return outcome

        batch = await self._content_jobs.run_many(
            outcome.content_job_ids,
            max_concurrent=max(1, int(opts.max_content_concurrent or 1)),
        )
        outcome.completed_job_ids.extend(_ints(getattr(batch, "completed_job_ids", [])))
        outcome.skipped_job_ids.extend(_ints(getattr(batch, "skipped_job_ids", [])))
        outcome.failed_job_ids.extend(_ints(getattr(batch, "failed_job_ids", [])))
        outcome.errors.extend(str(item) for item in getattr(batch, "errors", []) or [])
        if not outcome.completed_job_ids:
            return outcome

        handoff = await self._content_jobs.handoff_many_to_video(outcome.completed_job_ids)
        outcome.draft_video_ids.extend(_ints(getattr(handoff, "created_video_ids", [])))
        outcome.skipped_job_ids.extend(_ints(getattr(handoff, "skipped_job_ids", [])))
        outcome.failed_job_ids.extend(_ints(getattr(handoff, "failed_job_ids", [])))
        outcome.errors.extend(str(item) for item in getattr(handoff, "errors", []) or [])
        await self._render_and_collect_quality(outcome, opts)
        outcome.improvement_recommendations = _build_recommendations(outcome)
        return outcome

    async def _render_and_collect_quality(
        self,
        outcome: AutonomousVideoWorkflowOutcome,
        options: AutonomousVideoWorkflowOptions,
    ) -> None:
        max_rounds = max(1, min(5, int(options.max_quality_rounds or 1)))
        for video_id in outcome.draft_video_ids:
            current_options = dict(options.render_overlay_options)
            for round_index in range(1, max_rounds + 1):
                try:
                    await self._video_pipeline.run(
                        video_id,
                        resolution=options.render_resolution,
                        voice_id=options.voice_id,
                        overlay_options=dict(current_options),
                    )
                except Exception as exc:
                    _append_unique(outcome.render_failed_video_ids, video_id)
                    outcome.errors.append(f"Video {video_id}: {exc}")
                    break

                _append_unique(outcome.rendered_video_ids, video_id)
                outcome.quality_rounds_by_video[video_id] = round_index
                gate = self._video_pipeline.latest_quality_gate(video_id)
                if gate is None:
                    _append_unique(outcome.needs_improvement_video_ids, video_id)
                    break
                summary = _quality_summary(gate)
                outcome.quality_gates[video_id] = summary
                if summary.publish_ready:
                    _append_unique(outcome.publish_ready_video_ids, video_id)
                    break
                if not summary.suggested_fixes or round_index >= max_rounds:
                    _append_unique(outcome.needs_improvement_video_ids, video_id)
                    break
                current_options.update(summary.suggested_fixes)
