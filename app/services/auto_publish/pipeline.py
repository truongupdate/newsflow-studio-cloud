"""Auto publish pipeline orchestrator.

Honors the persisted settings dialog (Source / Script / Video / Schedule)
through ``AutoPublishSettingsStore`` so per-job ``config`` can stay sparse
and fall back to the global defaults the user picked in the dialog.
"""

from __future__ import annotations

import json
import logging
import random
import re
import shutil
import subprocess
import time
import uuid
import inspect
import os
from copy import deepcopy
from collections.abc import Callable
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from threading import Event, RLock, Semaphore, Thread
from typing import Any

from app.core.database import AppDatabase
from app.core.config import OUTPUT_DIR
from app.core.models.errors import OperationCancelledError
from app.core.services.process_control import kill_owned_media_processes
from app.providers.ai_base import AiProviderBase, AiRequest
from app.services.auto_publish.analyzer import ImageAnalyzer
from app.services.auto_publish.affiliate import (
    build_donate_metadata_text,
    build_donate_comment,
    build_affiliate_metadata_text,
    build_affiliate_comment,
    enabled_affiliate_items,
    promo_placement_enabled,
    select_affiliate_comment_items,
)
from app.services.auto_publish.collectors import (
    get_collector,
    normalize_article_title_key,
)
from app.services.auto_publish.content_studio_script import (
    generate_script_with_content_studio,
)
from app.services.auto_publish.event_dedup import compare_article_events
from app.services.auto_publish.models import AutoPublishJob, JobStatus, PublishPlatform
from app.services.auto_publish.publishers import get_publisher
from app.services.auto_publish.proxy_client import ProxyVnClient
from app.services.auto_publish.proxy_resolver import resolve_proxy
from app.services.auto_publish.hook_generator import strengthen_short_hook
from app.services.auto_publish.narration_sanitizer import (
    sanitize_article_text_for_script,
    sanitize_script_payload,
)
from app.services.auto_publish.render_spec_builder import build_render_spec, resolve_video_cfg
from app.services.auto_publish.visual_plan import (
    MIN_ADAPTIVE_VIDEO_SECONDS,
    build_visual_plan,
)
from app.services.auto_publish.visual_resolver import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    resolve_visuals,
)
from app.services.auto_publish.voice_quality import (
    TARGET_VOICE_WPM_MAX,
    build_pause_aware_text,
    compare_voice_transcript,
    evaluate_audio_continuity,
    evaluate_voice_pace,
    is_usable_auto_publish_transcript,
    normalize_audio_file,
    select_voice_speed_percent,
    transcribe_local_audio,
)
from app.services.auto_publish.viral_gate import (
    AutoPublishViralGate,
    FacebookAudienceAssessment,
    ViralGateDecision,
    apply_facebook_ai_review,
    facebook_ai_review_prompt,
    needs_facebook_ai_review,
)
from app.services.auto_publish.web_visual_enricher import WebVisualEnricher
from app.services.auto_publish.renderer import VideoRenderer
from app.services.auto_publish.script_generator import ScriptGenerator
from app.services.auto_publish.script_timing import (
    MAX_NARRATION_SECONDS,
    MIN_NARRATION_SECONDS,
    clamp_narration_seconds,
    narration_word_range,
)
from app.services.auto_publish.seo_metadata import (
    DESCRIPTION_LIMITS as SEO_DESCRIPTION_LIMITS,
    TITLE_LIMITS as SEO_TITLE_LIMITS,
    normalize_platform_metadata,
)
from app.services.auto_publish.settings_store import (
    AutoPublishSettings,
    AutoPublishSettingsStore,
)
from app.services.auto_publish.shared_render_service import (
    get_shared_render_service,
    get_video_studio_output_dir,
)
from app.services.auto_publish.studio_settings_reader import load_studio_settings
from app.services.auto_publish.store import AutoPublishStore
from app_newsflow_legacy.services.vietnormalizer_adapter import (
    normalize_with_vietnormalizer,
)
from app_newsflow_legacy.services.render_service import RenderService
from app_newsflow_legacy.services.account_video_profile import merge_profile_into_overlay
from app_newsflow_legacy.services.vietnamese_normalizer import normalize_vietnamese

logger = logging.getLogger(__name__)
_LOCAL_TTS_PROVIDERS = {"nghitts", "omnivoice", "piper"}
_REPEATED_TTS_WORD_EXCEPTIONS = {
    "tu",
    "từ",
    "dan",
    "dần",
    "lan",
    "lần",
    "mai",
    "mãi",
    "một",
    "hai",
    "ba",
    "bốn",
    "năm",
    "sáu",
    "bảy",
    "tám",
    "chín",
}
DEFAULT_MAX_ACTIVE_PIPELINE_JOBS = 10
DEFAULT_LOCAL_TTS_CONCURRENCY = 4
MAX_LOCAL_TTS_CONCURRENCY = 10
DEFAULT_MAX_WEAK_CANDIDATES = 20
MIN_AUTO_PUBLISH_SCRIPT_SECONDS = MIN_NARRATION_SECONDS
_LOCAL_TTS_GATE_LOCK = RLock()
_LOCAL_TTS_SYNTH_GATE: Semaphore | None = None
_LOCAL_TTS_SYNTH_GATE_LIMIT = 0
_ARTICLE_SCOPED_CONFIG_KEYS = frozenset(
    {
        "article",
        "script",
        "title",
        "caption",
        "hashtags",
        "topic",
        "source",
        "tried_sources",
        "source_name",
        "source_category",
        "render_source_name",
        "checkpoint",
        "local_audio_path",
        "narration_path",
        "media_dir",
        "media_dir_cleaned_at",
        "local_media_deleted",
        "local_media_deleted_at",
        "local_video_deleted",
        "local_video_deleted_at",
        "viral_gate",
        "previous_skip_reason",
    }
)

def _local_tts_concurrency() -> int:
    raw = (
        os.getenv("AUTO_PUBLISH_LOCAL_TTS_CONCURRENCY")
        or os.getenv("NEWSFLOW_LOCAL_TTS_CONCURRENCY")
        or str(DEFAULT_LOCAL_TTS_CONCURRENCY)
    )
    try:
        value = int(str(raw).strip())
    except ValueError:
        value = DEFAULT_LOCAL_TTS_CONCURRENCY
    return max(1, min(value, MAX_LOCAL_TTS_CONCURRENCY))

def _local_tts_gate() -> tuple[Semaphore, int]:
    global _LOCAL_TTS_SYNTH_GATE, _LOCAL_TTS_SYNTH_GATE_LIMIT
    limit = _local_tts_concurrency()
    with _LOCAL_TTS_GATE_LOCK:
        if _LOCAL_TTS_SYNTH_GATE is None or _LOCAL_TTS_SYNTH_GATE_LIMIT != limit:
            _LOCAL_TTS_SYNTH_GATE = Semaphore(limit)
            _LOCAL_TTS_SYNTH_GATE_LIMIT = limit
            logger.info("Auto Publish: local TTS concurrency set to %d", limit)
        return _LOCAL_TTS_SYNTH_GATE, _LOCAL_TTS_SYNTH_GATE_LIMIT


def _max_active_pipeline_jobs() -> int:
    """Hard cap for full Auto Publish jobs running heavy stages at once."""
    raw = (
        os.getenv("AUTO_PUBLISH_MAX_ACTIVE_JOBS")
        or os.getenv("NEWSFLOW_AUTO_PUBLISH_MAX_ACTIVE_JOBS")
        or str(DEFAULT_MAX_ACTIVE_PIPELINE_JOBS)
    )
    try:
        value = int(str(raw).strip())
    except ValueError:
        value = DEFAULT_MAX_ACTIVE_PIPELINE_JOBS
    return max(1, min(value, DEFAULT_MAX_ACTIVE_PIPELINE_JOBS))

def _effective_active_job_limit(requested: Any) -> int:
    try:
        limit = int(requested)
    except (TypeError, ValueError):
        limit = 1
    return max(1, min(limit, _max_active_pipeline_jobs()))

class _GenerateJsonCompleter:
    """Adapt the app's sync ``generate`` AI provider to ``complete_json``."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    async def complete_json(self, system: str, user: str, schema: type[Any]) -> Any:
        prompt = (
            f"{user}\n\n"
            "Return valid JSON only. Do not wrap it in Markdown. "
            "The JSON must match the requested schema exactly."
        )
        result = self._provider.generate(
            AiRequest(
                prompt=prompt,
                system=system,
                temperature=0.25,
                max_tokens=900,
            )
        )
        if inspect.isawaitable(result):
            result = await result
        text = str(getattr(result, "text", result) or "").strip()
        return _parse_ai_json_response(text, schema)


def _parse_ai_json_response(text: str, schema: type[Any]) -> Any:
    raw = _extract_json_object(text)
    if hasattr(schema, "model_validate_json"):
        return schema.model_validate_json(raw)
    data = json.loads(raw)
    if hasattr(schema, "model_validate"):
        return schema.model_validate(data)
    if hasattr(schema, "parse_obj"):
        return schema.parse_obj(data)
    return schema(**data)


def _extract_json_object(text: str) -> str:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw).strip()
    if raw.startswith("{") and raw.endswith("}"):
        return raw
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return raw[start : end + 1]
    raise ValueError("AI response did not contain a JSON object.")


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _complete_narration_sentence_count(text: object) -> int:
    """Count complete narration sentences without imposing a duration target."""
    return len(
        [
            sentence
            for sentence in re.split(r"(?<=[.!?])\s+", str(text or "").strip())
            if len(re.findall(r"\w+", sentence, re.UNICODE)) >= 5
        ]
    )

class AutoPublishPipeline:
    _RENDERED_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
        {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".flv", ".wmv"}
    )
    _GENERATED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
        {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
    )
    _COVER_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
        {".jpg", ".jpeg", ".png", ".webp"}
    )
    """Main pipeline orchestrator for auto publish."""

    def __init__(
        self,
        db: AppDatabase,
        ai_provider: AiProviderBase | None = None,
        settings_store: AutoPublishSettingsStore | None = None,
        render_service: RenderService | None = None,
    ):
        """Initialize pipeline with database, AI provider, and settings store.

        ``render_service`` is the shared :class:`RenderService` (same one Video
        Studio uses) that drives the FFmpeg/MoviePy backend. Passing ``None``
        means renders fall back to the legacy ``VideoRenderer`` subprocess
        path — kept for environments where the heavier backend is unavailable.
        """
        self.store = AutoPublishStore(db)
        self.analyzer = ImageAnalyzer(ai_provider)
        self.script_gen = ScriptGenerator(ai_provider)
        self.renderer = VideoRenderer()
        self.web_visual_enricher = WebVisualEnricher(ai_provider=ai_provider)
        self._ai_provider = ai_provider
        self._settings_store = settings_store or AutoPublishSettingsStore()
        self._render_service = render_service
        # Concurrency gate. ``concurrent_jobs`` from the Schedule dialog caps
        # how many jobs may be in their heavy phases (collect → analyze →
        # script → render → publish) at the same time. Extra jobs created by
        # the UI sit on the semaphore until a slot opens, so the user can
        # queue 1 job per account without melting the machine. The gate is
        # rebuilt on every ``_apply_concurrency_limit`` call so dialog edits
        # take effect on the next "Start".
        self._concurrency_limit = 1
        self._concurrency_gate = Semaphore(1)
        self._job_cancel_events: dict[str, Event] = {}
        self._job_cancel_lock = RLock()
        self._comment_history_lock = RLock()
        self._media_process_killer: Callable[[], int] = kill_owned_media_processes
        self._lazy_batch_lock = RLock()
        self._article_selection_lock = RLock()
        self._apply_concurrency_limit_from_settings()
        self._migrate_legacy_weak_skip_jobs()
        # On startup, mark every job that was mid-flight as cancelled so the
        # UI doesn't try to resume them and the next "Start" creates a fresh
        # job with the latest news instead of reviving stale state.
        self._cancel_interrupted_jobs()
        # Background scheduler: wakes every 30s, scans SCHEDULED jobs whose
        # scheduled_time has arrived (and that fall inside the user's allowed
        # window), and publishes them. Started lazily on the first job that
        # actually needs scheduling so test fixtures that never reach Step 5
        # don't spawn a thread for nothing.
        self._scheduler_started = False
        self._scheduler_stop = Event()
        # Boot the scheduler immediately so any SCHEDULED jobs left from a
        # prior run (or queued before render finishes) get published when
        # their window arrives, even if no new job is created this session.
        self._ensure_scheduler_running()

    def _migrate_legacy_weak_skip_jobs(self) -> None:
        """Separate old filter skips from genuine user cancellations."""
        try:
            jobs = self.store.get_all(limit=500)
        except Exception:
            logger.exception("Auto Publish: failed to scan legacy weak-skip jobs")
            return
        migrated = 0
        for job in jobs:
            if not self._is_weak_skip_job(job) or job.status == JobStatus.SKIPPED:
                continue
            job.status = JobStatus.SKIPPED
            try:
                self.store.update(job)
                migrated += 1
            except Exception:
                logger.exception("Auto Publish: failed to migrate weak-skip job %s", job.id)
        if migrated:
            logger.info(
                "Auto Publish: migrated %d weak-news job(s) from CANCELLED to SKIPPED",
                migrated,
            )

    def _cancel_interrupted_jobs(self) -> None:
        """Cancel any non-terminal job left over from a previous app session.

        Jobs in PENDING / SCRAPING / ANALYZING / WRITING_SCRIPT / RENDERING /
        POSTING are unfinished work the previous process abandoned. We mark
        them CANCELLED with a clear note so they don't appear as "running" in
        the UI and the user starts a new job (with fresh crawl) on next click.
        """
        interrupted = {
            JobStatus.PENDING,
            JobStatus.SCRAPING,
            JobStatus.ANALYZING,
            JobStatus.WRITING_SCRIPT,
            JobStatus.RENDERING,
            JobStatus.POSTING,
        }
        try:
            jobs = self.store.get_all(limit=200)
        except Exception:
            logger.exception("Auto Publish: failed to scan jobs at startup")
            return
        cancelled = 0
        for job in jobs:
            if job.status in interrupted:
                job.status = JobStatus.CANCELLED
                job.error_log = "App restarted before this job finished — start a new run."
                job.updated_at = datetime.now()
                # Drop checkpoint so the next manual retry doesn't resume
                # halfway through a stale run.
                job.config.pop("checkpoint", None)
                try:
                    self.store.update(job)
                    cancelled += 1
                except Exception:
                    logger.exception("Auto Publish: failed to cancel stale job %s", job.id)
        if cancelled:
            logger.info(
                "Auto Publish: cancelled %d interrupted job(s) from previous session", cancelled
            )

    def _load_settings(self) -> AutoPublishSettings:
        """Read the latest persisted settings (re-read each job so dialog edits stick)."""
        try:
            return self._settings_store.load()
        except Exception:
            logger.exception("Auto Publish: failed to load settings, using defaults")
            return AutoPublishSettings()

    def _apply_concurrency_limit_from_settings(self) -> None:
        """Resize the concurrency gate to ``schedule.concurrent_jobs``.

        Called at startup and whenever the UI is about to spawn a new batch of
        jobs, so dialog edits to "Số luồng song song" take effect immediately
        on the next "Khởi động Pipeline" without restarting the app. Replacing
        the ``Semaphore`` rather than counting up/down keeps the math simple:
        in-flight jobs still hold a slot on the *old* gate and release it
        there, while new jobs acquire on the new gate. Worst case during a hot
        resize is briefly more than ``limit`` in flight, which converges as
        the old slots drain.
        """
        try:
            schedule_cfg = self._load_settings().schedule or {}
            requested_limit = schedule_cfg.get("concurrent_jobs") or 1
            limit = _effective_active_job_limit(requested_limit)
        except Exception:
            logger.exception("Auto Publish: failed to read concurrent_jobs, defaulting to 1")
            limit = 1
        if limit == self._concurrency_limit:
            return
        self._concurrency_limit = limit
        self._concurrency_gate = Semaphore(limit)
        logger.info(
            "Auto Publish: concurrency limit set to %d (max active jobs=%d)",
            limit,
            _max_active_pipeline_jobs(),
        )

    def apply_concurrency_limit(self, limit: int | None = None) -> int:
        """Public entry point so the UI can refresh the gate before a Start.

        Pass ``None`` to re-read from the persisted settings (the normal path
        from "Khởi động Pipeline"); pass an int to force the cap (used by
        tests). Returns the resolved limit so the caller can log it.
        """
        if limit is None:
            self._apply_concurrency_limit_from_settings()
        else:
            limit = _effective_active_job_limit(limit)
            if limit != self._concurrency_limit:
                self._concurrency_limit = limit
                self._concurrency_gate = Semaphore(limit)
                logger.info(
                    "Auto Publish: concurrency limit forced to %d (max active jobs=%d)",
                    limit,
                    _max_active_pipeline_jobs(),
                )
        return self._concurrency_limit
    
    def create_job(
        self,
        config: dict[str, Any],
        platforms: list[str]
    ) -> AutoPublishJob:
        """Create a new auto publish job.
        
        Args:
            config: Job configuration (source, topic, duration, etc.)
            platforms: List of platform names
            
        Returns:
            Created job
        """
        job_id = str(uuid.uuid4())[:8]
        
        job = AutoPublishJob(
            id=job_id,
            config=config,
            platforms=[PublishPlatform(p) for p in platforms],
            status=JobStatus.PENDING
        )
        
        self.store.create(job)
        logger.info(f"Created job {job_id}")
        
        return job
    
    def start_job(self, job_id: str, background: bool = True) -> None:
        """Start executing a job.

        Args:
            job_id: Job ID to start
            background: Run in background thread if True
        """
        job = self.store.get(job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")

        self._clear_job_cancel_event(job_id)

        if background:
            thread = Thread(target=self._run_pipeline_gated, args=(job_id,), daemon=True)
            thread.start()
            logger.info(f"Started job {job_id} in background")
        else:
            self._run_pipeline_gated(job_id)

    def _run_pipeline_gated(self, job_id: str) -> None:
        """Wrap ``_run_pipeline`` with the concurrency semaphore.

        Jobs sit on the semaphore in PENDING until a slot opens; this is what
        turns "Số luồng song song" into a real cap rather than just a label.
        We re-check ``CANCELLED`` after acquiring so a user who pressed Stop
        while the job was queued doesn't pop off the queue and start anyway.
        """
        with self._concurrency_gate:
            fresh = self.store.get(job_id)
            if fresh is None:
                return
            if fresh.status == JobStatus.CANCELLED or self._job_cancelled(job_id):
                logger.info("Job %s: cancelled while queued, skipping run", job_id)
                return
            try:
                self._run_pipeline(job_id)
            finally:
                self._clear_job_cancel_event(job_id)
    
    def _run_pipeline(self, job_id: str) -> None:
        """Run the full pipeline with per-step retry + checkpoint.

        Each step (collect / analyze / script / render / publish) runs through
        ``_run_step``, which retries with exponential backoff and stores its
        result in ``job.config['checkpoint']`` so a later ``retry_job`` resumes
        from the last successful step instead of re-doing everything.

        On failure, ``job.error_log`` is structured ``"<step>: <reason>"`` so
        the UI can show which stage broke.
        """
        job = self.store.get(job_id)
        if not job:
            logger.error(f"Job not found: {job_id}")
            return

        cancel_event = self._cancel_event_for_job(job_id)

        checkpoint: dict[str, Any] = dict(job.config.get("checkpoint") or {})

        def save_checkpoint(step: str, value: Any) -> None:
            checkpoint[step] = value
            job.config["checkpoint"] = checkpoint
            self.store.update(job)

        def _check_cancelled() -> bool:
            """Re-read the job; if user pressed Stop, abort cleanly between steps."""
            if cancel_event.is_set():
                return True
            fresh = self.store.get(job_id)
            return fresh is not None and fresh.status == JobStatus.CANCELLED

        current_step = ""
        try:
            weak_retry_count = 0
            best_weak_candidate: dict[str, Any] | None = None
            while True:
                # Step 1: collect images
                current_step = "collect"
                if _check_cancelled():
                    logger.info("Job %s: cancelled before collect", job_id)
                    return
                if checkpoint.get(current_step):
                    images = [Path(p) for p in checkpoint[current_step]]
                    logger.info("Job %s: resuming from checkpoint=collect (%d images)", job_id, len(images))
                else:
                    self._update_job(job, JobStatus.SCRAPING, 10)
                    images = self._run_step(
                        current_step,
                        lambda: self._collect_images(job),
                        cancel_event=cancel_event,
                    )
                    if not images:
                        raise ValueError("No images collected from source")
                    save_checkpoint(current_step, [str(p) for p in images])

                current_step = "viral_score"
                if _check_cancelled():
                    logger.info("Job %s: cancelled before viral score", job_id)
                    return
                decision = self._evaluate_article_viral_gate(job)
                if decision.score is not None:
                    candidate = self._snapshot_weak_candidate(job, images, decision)
                    if (
                        best_weak_candidate is None
                        or candidate["score"] > best_weak_candidate["score"]
                    ):
                        best_weak_candidate = candidate
                if not decision.should_skip:
                    break

                weak_retry_count += 1
                weak_retry_limit = self._weak_retry_max_chain()
                if weak_retry_count >= weak_retry_limit:
                    if weak_retry_limit < DEFAULT_MAX_WEAK_CANDIDATES:
                        self._mark_weak_article_skipped(job, decision)
                        return
                    if best_weak_candidate is None:
                        self._mark_weak_article_skipped(job, decision)
                        return
                    images = self._restore_best_weak_candidate(
                        job,
                        best_weak_candidate,
                        attempts=weak_retry_count,
                    )
                    checkpoint.clear()
                    save_checkpoint("collect", [str(path) for path in images])
                    logger.info(
                        "Auto Publish: job %s found no article at threshold after %d candidates; "
                        "using best score %.1f",
                        job.id,
                        weak_retry_count,
                        best_weak_candidate["score"],
                    )
                    break
                if not self._retry_weak_article_in_same_job(
                    job,
                    decision,
                    weak_retry_count=weak_retry_count,
                ):
                    self._mark_weak_article_skipped(job, decision)
                    return
                checkpoint.clear()

            current_step = "visual_plan"
            saved_visual_plan = checkpoint.get(current_step)
            if isinstance(saved_visual_plan, dict) and isinstance(
                saved_visual_plan.get("visuals"), list
            ):
                images = [Path(path) for path in saved_visual_plan["visuals"]]
                job.config["visual_plan"] = dict(saved_visual_plan)
                job.config["planned_duration_seconds"] = int(
                    saved_visual_plan.get("target_duration_seconds")
                    or MIN_ADAPTIVE_VIDEO_SECONDS
                )
                logger.info(
                    "Job %s: resuming from checkpoint=visual_plan (%d images, %ss)",
                    job_id,
                    len(images),
                    job.config["planned_duration_seconds"],
                )
            else:
                images = self._plan_job_visuals(job, images)
                # Older checkpoints may contain a script/render created before
                # adaptive duration planning. Regenerate both against this plan.
                checkpoint.pop("script", None)
                checkpoint.pop("render", None)
                save_checkpoint(current_step, dict(job.config["visual_plan"]))

            # Step 2: analyze images
            current_step = "analyze"
            if _check_cancelled():
                logger.info("Job %s: cancelled before analyze", job_id)
                return
            if checkpoint.get(current_step):
                analysis = checkpoint[current_step]
                logger.info("Job %s: resuming from checkpoint=analyze", job_id)
            else:
                self._update_job(job, JobStatus.ANALYZING, 30)
                analysis = self._run_step(
                    current_step,
                    lambda: self._analyze_images(job, images),
                    cancel_event=cancel_event,
                )
                save_checkpoint(current_step, analysis)

            # Step 3: generate script
            current_step = "script"
            if _check_cancelled():
                logger.info("Job %s: cancelled before script", job_id)
                return
            if checkpoint.get(current_step):
                script = checkpoint[current_step]
                logger.info("Job %s: resuming from checkpoint=script", job_id)
            else:
                self._update_job(job, JobStatus.WRITING_SCRIPT, 50)
                script = self._run_step(
                    current_step,
                    lambda: self._generate_script(job, analysis),
                    cancel_event=cancel_event,
                )
                save_checkpoint(current_step, script)

            # Promote the generated script onto ``job.config`` so the publish
            # step (and the AI-metadata path inside it) sees the AI title /
            # caption / hashtags. Without this, ``_publish_video`` only finds
            # whatever the user pre-filled in the dialog and falls all the way
            # back to ``article.title`` — which is what made every post go out
            # with the raw RSS headline instead of the AI-rewritten one.
            if isinstance(script, dict):
                job.config["script"] = script
                overwrite_generated_metadata = self._should_overwrite_generated_metadata(job.config)
                if script.get("title") and (overwrite_generated_metadata or not job.config.get("title")):
                    job.config["title"] = script["title"]
                if script.get("caption") and (overwrite_generated_metadata or not job.config.get("caption")):
                    job.config["caption"] = script["caption"]
                if script.get("hashtags") and (overwrite_generated_metadata or not job.config.get("hashtags")):
                    job.config["hashtags"] = script["hashtags"]
                self.store.update(job)

            # Step 4: render video — checkpoint only counts if the file still exists
            current_step = "render"
            if _check_cancelled():
                logger.info("Job %s: cancelled before render", job_id)
                return
            cached_render = checkpoint.get(current_step)
            if cached_render and Path(cached_render).exists():
                video_path = Path(cached_render)
                logger.info("Job %s: resuming from checkpoint=render (%s)", job_id, video_path)
            else:
                self._update_job(job, JobStatus.RENDERING, 70)
                video_path = self._run_step(
                    current_step,
                    lambda: self._render_video_for_job(
                        job,
                        images,
                        script,
                        cancel_event=cancel_event,
                    ),
                    cancel_event=cancel_event,
                )
                save_checkpoint(current_step, str(video_path))

            job.output_path = str(video_path)

            # Step 5: publish — honors saved schedule.publish_mode + dry_run
            current_step = "publish"
            schedule_cfg = self._load_settings().schedule
            publish_mode = str(
                job.config.get("publish_mode")
                or schedule_cfg.get("publish_mode")
                or ("auto" if job.config.get("auto_publish") else "review")
            ).lower()
            dry_run = bool(
                job.config.get("dry_run", False)
                or schedule_cfg.get("dry_run", False)
            )

            # Publish gates, evaluated in order:
            # 1. dry_run / review                         -> never publish, sit at READY
            # 2. publish_mode=="schedule"                 -> upload now with native schedule_time
            # 3. publish_mode=="auto"                     -> post now, respecting cooldown
            #
            # "Hẹn giờ" means native platform scheduling: the video is uploaded
            # immediately, but the platform keeps it private/unpublished until
            # scheduled_time. If the planned slot is already in the past, we
            # clear scheduled_time and publish immediately.
            if dry_run:
                self._update_job(job, JobStatus.READY, 100)
                logger.info("Job %s rendered (dry_run on, no publish call)", job_id)
            elif publish_mode == "review":
                self._update_job(job, JobStatus.READY, 100)
                logger.info("Job %s ready for manual review", job_id)
            elif publish_mode == "schedule" or job.scheduled_time:
                planned_slot = self._planned_schedule_time_from_config(job.config)
                if planned_slot is not None and (
                    self._future_schedule_time(planned_slot) is None
                    or self._has_legacy_shuffled_slot_order(job.config, schedule_cfg)
                ):
                    planned_slot = None
                slot = job.scheduled_time or planned_slot or self._planned_batch_publish_slot(job, schedule_cfg)
                slot = self._schedule_slot_respecting_history(job, schedule_cfg, slot)
                if slot is not None and isinstance(job.config, dict) and not job.scheduled_time:
                    job.config["planned_schedule_time"] = slot.isoformat()
                job.scheduled_time = self._future_schedule_time(slot)
                job.updated_at = datetime.now()
                self.store.update(job)
                if job.scheduled_time:
                    logger.info(
                        "Job %s uploading now with native schedule_time=%s",
                        job_id,
                        job.scheduled_time,
                    )
                else:
                    logger.info(
                        "Job %s planned slot is due/past; publishing immediately",
                        job_id,
                    )
                self._update_job(job, JobStatus.POSTING, 90)
                self._run_step(
                    current_step,
                    lambda: self._publish_video(job, video_path),
                    cancel_event=cancel_event,
                )
            else:
                # publish_mode == "auto": post now, but respect per-account
                # interval. If the chosen account just posted < interval ago,
                # defer this job to (last_post + interval) instead of stacking.
                defer_to = self._account_cooldown_deadline(job, schedule_cfg)
                if defer_to and defer_to > datetime.now():
                    job.scheduled_time = defer_to
                    job.status = JobStatus.SCHEDULED
                    job.progress = 100
                    job.updated_at = datetime.now()
                    self.store.update(job)
                    logger.info(
                        "Job %s deferred to %s (per-account cooldown)", job_id, defer_to
                    )
                else:
                    self._update_job(job, JobStatus.POSTING, 90)
                    self._run_step(
                        current_step,
                        lambda: self._publish_video(job, video_path),
                        cancel_event=cancel_event,
                    )
            # Done - the checkpoint isn't useful any more after success/review.
            # Keep it on publish failure so manual retry can resume from the
            # rendered file instead of spending another render cycle.
            if job.status not in {JobStatus.FAILED, JobStatus.CANCELLED}:
                job.config.pop("checkpoint", None)
            job.updated_at = datetime.now()
            self.store.update(job)
        except OperationCancelledError as e:
            logger.info("Job %s cancelled at step=%s: %s", job_id, current_step, e)
            job.status = JobStatus.CANCELLED
            job.error_log = "Pipeline stopped by user"
            job.updated_at = datetime.now()
            self.store.update(job)
        except Exception as e:
            logger.error("Job %s failed at step=%s: %s", job_id, current_step, e, exc_info=True)
            job.status = JobStatus.FAILED
            job.error_log = f"{current_step}: {e}"
            job.updated_at = datetime.now()
            self.store.update(job)
            # Auto-continue on failure: spawn a fresh job to try a different
            # article (or different RSS entry). Capped by failure_chain_count
            # so a dead source doesn't loop forever.
            try:
                self._maybe_enqueue_next_job_on_failure(job, current_step)
            except Exception:
                logger.exception(
                    "Auto Publish: auto-continue (on failure) enqueue failed for job %s",
                    job_id,
                )

    def _run_step(
        self,
        step: str,
        fn: Callable[[], Any],
        *,
        cancel_event: Event | None = None,
    ) -> Any:
        """Run one pipeline step with exponential-backoff retry.

        Defaults: 3 attempts, 2s -> 4s -> 8s. The retry policy is intentionally
        per-step rather than per-call so a network blip during render doesn't
        force the whole pipeline back to scrape.
        """
        max_attempts = 3
        delay = 2.0
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Pipeline stopped by user")
            try:
                result = fn()
                if cancel_event is not None and cancel_event.is_set():
                    raise OperationCancelledError("Pipeline stopped by user")
                return result
            except OperationCancelledError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt == max_attempts:
                    break
                logger.warning(
                    "Step %s failed (attempt %d/%d): %s — retrying in %.1fs",
                    step, attempt, max_attempts, exc, delay,
                )
                if cancel_event is not None and cancel_event.wait(delay):
                    raise OperationCancelledError("Pipeline stopped by user")
                if cancel_event is None:
                    time.sleep(delay)
                delay *= 2
        # Re-raise so _run_pipeline records the structured error
        assert last_exc is not None
        raise last_exc
    
    # Hard-coded fallbacks for when News Feed settings is empty AND VnExpress
    # is unreachable. These are publicly-stable Vietnamese news RSS feeds; the
    # collector walks them one-by-one until one returns at least 1 image.
    _FALLBACK_FEEDS: tuple[str, ...] = (
        "https://thanhnien.vn/rss/home.rss",
        "https://thanhnien.vn/rss/thoi-su.rss",
        "https://tuoitre.vn/rss/tin-moi-nhat.rss",
        "https://dantri.com.vn/rss/home.rss",
        "https://vietnamnet.vn/rss/tin-moi-nhat.rss",
        "https://vnexpress.net/rss/tin-moi-nhat.rss",
    )

    def _collect_images(self, job: AutoPublishJob) -> list[Path]:
        """Collect images, walking through every available source until one works.

        Resolution order:
        1. ``job.config['source']`` — per-job override is tried first.
        2. Every enabled feed from News Feed settings (when
           ``inherit_news_feed_sources=True``) — full list, not just first.
        3. ``_FALLBACK_FEEDS`` — hard-coded set of stable VN news feeds so a
           single dead source (VnExpress timing out, RSS down) doesn't leave
           the pipeline with nothing to render.

        Each candidate is tried in order; the first one that returns at least
        1 image wins. The previous behaviour stopped at the first source and
        failed the whole job — that's why a VnExpress outage cascaded into
        every chained retry also failing.
        """
        # Walk every candidate source until one yields images. We only honour
        # the explicit per-job override + News-Feed list; if both fail we then
        # try the hard-coded fallbacks. Each tried source is recorded on the
        # job so a chained retry skips it.
        metadata_by_source = self._news_feed_metadata_by_url()
        candidates = self._rotate_source_candidates(
            self._build_source_candidates(job),
            job,
            metadata_by_source,
        )
        if not candidates:
            raise ValueError("No source configured")

        try:
            entry_offset = int(job.config.get("entry_offset") or 0)
        except (TypeError, ValueError):
            entry_offset = 0

        with self._article_selection_lock:
            return self._collect_images_from_candidates(
                job,
                candidates=candidates,
                metadata_by_source=metadata_by_source,
                entry_offset=entry_offset,
            )

    def _collect_images_from_candidates(
        self,
        job: AutoPublishJob,
        *,
        candidates: list[str],
        metadata_by_source: dict[str, dict[str, str]],
        entry_offset: int,
    ) -> list[Path]:
        crawl_filters = self._load_settings().crawl or {}
        skip_published_enabled = bool(crawl_filters.get("skip_already_published", True))
        seen_urls = (
            self._recent_article_urls(exclude_job_id=job.id)
            if skip_published_enabled
            else set()
        )
        seen_titles = (
            self._recent_article_titles(exclude_job_id=job.id)
            if skip_published_enabled
            else set()
        )
        dedupe_enabled = bool(crawl_filters.get("dedupe_by_url", True))
        if not dedupe_enabled:
            seen_urls = set()
            seen_titles = set()
        tried_sources: list[str] = list(job.config.get("tried_sources") or [])

        last_exc: Exception | None = None
        for source in candidates:
            if source in tried_sources:
                continue
            tried_sources.append(source)
            try:
                collector = get_collector(
                    source,
                    entry_offset=entry_offset,
                    skip_urls=seen_urls,
                    skip_titles=seen_titles,
                    media_dir=self._job_media_dir(job),
                    filters=crawl_filters,
                )
                images = collector.collect(source)
            except Exception as exc:
                last_exc = exc
                logger.warning("Source %s raised %s; trying next", source, exc)
                continue

            if not images:
                logger.warning("Source %s yielded 0 images; trying next", source)
                continue

            # Success: record the working source, capture article metadata,
            # and return.
            job.config["source"] = source
            job.config["tried_sources"] = tried_sources
            feed_meta = metadata_by_source.get(source, {})
            source_category = str(feed_meta.get("category_label") or "").strip()
            article = getattr(collector, "article", None)
            if article:
                article = dict(article)
                article_title_key = normalize_article_title_key(article.get("title"))
                if dedupe_enabled and article_title_key and article_title_key in seen_titles:
                    logger.info(
                        "Source %s yielded duplicate article title %s; trying next",
                        source,
                        str(article.get("title") or "")[:80],
                    )
                    continue
                duplicate_event = self._recent_duplicate_event(
                    article,
                    exclude_job_id=job.id,
                ) if dedupe_enabled else None
                if duplicate_event is not None:
                    skips = list(job.config.get("duplicate_event_skips") or [])
                    skips.append(
                        {
                            "source_url": str(article.get("source_url") or source),
                            **duplicate_event,
                        }
                    )
                    job.config["duplicate_event_skips"] = skips[-10:]
                    self.store.update(job)
                    logger.info(
                        "Source %s yielded recent duplicate event (job=%s score=%.2f); trying next",
                        source,
                        duplicate_event["job_id"],
                        duplicate_event["score"],
                    )
                    continue
                source_name = self._derive_source_name(article.get("source_url") or source)
                if not source_name and feed_meta.get("source_name"):
                    source_name = str(feed_meta["source_name"]).strip().upper()
                if source_category:
                    article.setdefault("category_label", source_category)
                    article.setdefault("category", feed_meta.get("category") or source_category)
                job.config["article"] = article
                job.config["source_name"] = source_name
                if not job.config.get("topic") and article.get("title"):
                    job.config["topic"] = article["title"]
                if not job.config.get("caption"):
                    job.config["caption"] = (
                        article.get("summary") or article.get("title") or ""
                    )[:1200]
            else:
                source_name = self._derive_source_name(source)
                if not source_name and feed_meta.get("source_name"):
                    source_name = str(feed_meta["source_name"]).strip().upper()
                job.config["source_name"] = source_name
            if source_category:
                job.config["source_category"] = source_category
            else:
                job.config.pop("source_category", None)
            job.config["render_source_name"] = self._compose_render_source_name(
                job.config.get("source_name"), source_category
            )
            self.store.update(job)
            logger.info(
                "Collected %d images from %s (after trying %d source(s))",
                len(images), source, len(tried_sources),
            )
            return images

        # Every source we know about failed — surface a clear error so the
        # chained retry doesn't keep hammering the same dead list.
        job.config["tried_sources"] = tried_sources
        self.store.update(job)
        if last_exc is not None:
            raise ValueError(
                f"All {len(tried_sources)} sources failed (last error: {last_exc})"
            )
        raise ValueError(f"All {len(tried_sources)} sources returned 0 images")

    @staticmethod
    def _job_media_dir(job: AutoPublishJob) -> Path:
        """Return a stable asset directory owned by one Auto Publish job."""
        media_dir = Path(OUTPUT_DIR) / "media_cache" / "auto_publish_jobs" / job.id
        media_dir.mkdir(parents=True, exist_ok=True)
        job.config["media_dir"] = str(media_dir)
        return media_dir

    @staticmethod
    def _cleanup_job_media_dir(job: AutoPublishJob) -> bool:
        """Remove only the completed job's downloaded visual directory."""
        media_dir = Path(OUTPUT_DIR) / "media_cache" / "auto_publish_jobs" / job.id
        if not media_dir.exists():
            return False
        try:
            shutil.rmtree(media_dir)
        except OSError:
            logger.exception("Auto Publish: failed to clean job visual cache %s", media_dir)
            return False
        job.config["media_dir_cleaned_at"] = datetime.now().isoformat(timespec="seconds")
        return True

    def _evaluate_article_viral_gate(self, job: AutoPublishJob) -> ViralGateDecision:
        """Score the collected article before expensive TTS/render work."""
        settings = self._load_settings()
        gate = AutoPublishViralGate.from_settings(settings, job.config)
        article = job.config.get("article")
        decision = gate.evaluate(article if isinstance(article, dict) else None)
        if isinstance(article, dict):
            decision = self._review_borderline_article_for_facebook(
                article,
                decision,
                settings,
            )
        job.config["viral_gate"] = decision.to_dict()
        self.store.update(job)

        score_text = "n/a" if decision.score is None else f"{decision.score:.1f}"
        logger.info(
            "Job %s viral gate: score=%s threshold=%d skip=%s reason=%s",
            job.id,
            score_text,
            decision.threshold,
            decision.should_skip,
            decision.reason,
        )
        return decision

    def _review_borderline_article_for_facebook(
        self,
        article: dict[str, Any],
        decision: ViralGateDecision,
        settings: AutoPublishSettings,
    ) -> ViralGateDecision:
        """Apply TrendRadar-style AI relevance scoring near the rule threshold."""
        if not needs_facebook_ai_review(decision):
            return decision
        enabled = self._coerce_bool(
            (settings.crawl or {}).get("viral_ai_filter_enabled"),
            False,
        )
        if not enabled:
            return decision
        provider = self._facebook_viral_ai_provider()
        if provider is None:
            return decision

        import asyncio

        system, user = facebook_ai_review_prompt(article, decision)
        try:
            completer = (
                provider
                if hasattr(provider, "complete_json")
                else _GenerateJsonCompleter(provider)
            )
            assessment = asyncio.run(
                completer.complete_json(system, user, FacebookAudienceAssessment)
            )
        except Exception as exc:
            logger.warning(
                "Auto Publish: Facebook viral AI review failed; using rules: %s",
                exc,
            )
            return decision
        return apply_facebook_ai_review(decision, assessment)

    def _facebook_viral_ai_provider(self) -> Any | None:
        """Use the live pipeline provider or the provider selected in Studio."""
        provider = self._ai_provider
        provider_name = str(getattr(provider, "name", "") or "").strip().lower()
        if provider is not None and provider_name not in {"local", "mock"}:
            return provider
        try:
            from app.services.auto_publish.content_studio_script import (
                build_content_studio_ai_provider,
            )

            return build_content_studio_ai_provider()
        except Exception as exc:
            logger.warning(
                "Auto Publish: shared Studio AI unavailable for viral review: %s",
                exc,
            )
            return None

    def _skip_weak_article_before_render(self, job: AutoPublishJob) -> bool:
        """Score the collected article and skip weak news before TTS/render."""
        decision = self._evaluate_article_viral_gate(job)
        if not decision.should_skip:
            return False

        self._mark_weak_article_skipped(job, decision)
        try:
            self._maybe_enqueue_next_job_after_weak_skip(job)
        except Exception:
            logger.exception(
                "Auto Publish: auto-continue after weak skip failed for job %s",
                job.id,
            )
        return True

    def _mark_weak_article_skipped(
        self,
        job: AutoPublishJob,
        decision: ViralGateDecision,
    ) -> None:
        score_text = "n/a" if decision.score is None else f"{decision.score:.1f}"
        job.status = JobStatus.SKIPPED
        job.progress = 100
        job.error_log = (
            f"Skipped weak news: viral score {score_text}/{decision.threshold}. "
            f"{decision.reason}"
        )
        job.updated_at = datetime.now()
        self.store.update(job)

    def _retry_weak_article_in_same_job(
        self,
        job: AutoPublishJob,
        decision: ViralGateDecision,
        *,
        weak_retry_count: int,
    ) -> bool:
        """Advance to another article without ending the current job/lane."""
        if not self._weak_retry_allowed(job, weak_retry_count):
            return False

        try:
            next_offset = int(job.config.get("entry_offset") or 0) + 1
        except (TypeError, ValueError):
            next_offset = 1

        next_config = self._config_for_fresh_article(job.config)
        next_config.update(
            {
                "auto_publish": True,
                "entry_offset": next_offset,
                "weak_skip_chain_count": int(job.config.get("weak_skip_chain_count") or 0) + 1,
                "previous_skip_reason": "low_viral_score",
                "last_viral_gate": decision.to_dict(),
            }
        )
        job.config = next_config
        job.status = JobStatus.SCRAPING
        job.progress = 10
        job.error_log = None
        job.updated_at = datetime.now()
        self.store.update(job)
        logger.info(
            "Auto Publish: job %s skipped weak article in-place; retrying entry_offset=%d (attempt=%d/%s)",
            job.id,
            next_offset,
            weak_retry_count,
            self._weak_retry_limit_label(job),
        )
        return True

    @staticmethod
    def _snapshot_weak_candidate(
        job: AutoPublishJob,
        images: list[Path],
        decision: ViralGateDecision,
    ) -> dict[str, Any]:
        config = {
            key: deepcopy(job.config[key])
            for key in _ARTICLE_SCOPED_CONFIG_KEYS
            if key in job.config
        }
        return {
            "score": float(decision.score or 0.0),
            "config": config,
            "images": [str(path) for path in images],
        }

    def _restore_best_weak_candidate(
        self,
        job: AutoPublishJob,
        candidate: dict[str, Any],
        *,
        attempts: int,
    ) -> list[Path]:
        restored = self._config_for_fresh_article(job.config)
        restored.update(deepcopy(candidate.get("config") or {}))
        gate = dict(restored.get("viral_gate") or {})
        gate.update(
            {
                "should_skip": False,
                "fallback_selected": True,
                "fallback_attempts": attempts,
                "fallback_reason": "best_of_candidate_limit",
            }
        )
        restored["viral_gate"] = gate
        job.config = restored
        job.status = JobStatus.SCRAPING
        job.progress = 10
        job.error_log = None
        job.updated_at = datetime.now()
        self.store.update(job)
        return [Path(path) for path in candidate.get("images") or ()]

    def _weak_retry_allowed(self, job: AutoPublishJob, weak_retry_count: int) -> bool:
        # The persisted chain count belongs to earlier jobs in the batch. It
        # must not make a fresh job reject its first article and terminate.
        return weak_retry_count < self._weak_retry_max_chain()

    def _weak_retry_limit_label(self, job: AutoPublishJob) -> str:
        max_chain = self._weak_retry_max_chain()
        return "unlimited" if max_chain <= 0 else str(max_chain)

    def _weak_retry_max_chain(self) -> int:
        schedule_cfg = self._load_settings().schedule or {}
        raw_max_chain = schedule_cfg.get("max_weak_skip_chain")
        try:
            value = (
                DEFAULT_MAX_WEAK_CANDIDATES
                if raw_max_chain in (None, "")
                else int(raw_max_chain)
            )
        except (TypeError, ValueError):
            value = DEFAULT_MAX_WEAK_CANDIDATES
        if value <= 0:
            value = DEFAULT_MAX_WEAK_CANDIDATES
        return min(value, DEFAULT_MAX_WEAK_CANDIDATES)

    def _build_source_candidates(self, job: AutoPublishJob) -> list[str]:
        """Return the ordered list of RSS/article sources to try for this job.

        Order: per-job override → every enabled News Feed → hard-coded
        fallbacks. Duplicates are dropped while preserving order so a feed
        that appears in both News Feed and the fallback list is only tried once.
        """
        ordered: list[str] = []
        seen: set[str] = set()

        def _add(value: str | None) -> None:
            text = (value or "").strip()
            if not text or text in seen:
                return
            seen.add(text)
            ordered.append(text)

        _add(job.config.get("source"))

        settings = self._load_settings()
        crawl_cfg = settings.crawl or {}
        # Always pull in News Feed sources, even if inherit flag is off — when
        # the per-job source dies, the user almost always wants the rest of
        # their configured sources tried before bailing.
        try:
            from app.services.auto_publish.news_feed_reader import (
                load_news_feed_settings,
            )

            news_settings = load_news_feed_settings()
        except Exception:
            logger.exception("Auto Publish: failed to load News Feed settings")
            news_settings = None
        if news_settings is not None:
            for feed in self._interleave_resolved_feeds(news_settings.resolve_feeds()):
                _add(str(getattr(feed, "rss_url", "") or ""))

        # Honour the legacy "inherit" flag for ordering: if it's off and the
        # user pinned a source, we still get fallbacks but only after News Feed.
        if bool(crawl_cfg.get("inherit_news_feed_sources", True)) or not ordered:
            for url in self._FALLBACK_FEEDS:
                _add(url)

        return ordered

    @staticmethod
    def _interleave_resolved_feeds(feeds: list[Any]) -> list[Any]:
        """Round-robin feed categories by outlet so one source cannot monopolize a batch."""
        groups: dict[str, list[Any]] = {}
        order: list[str] = []
        for feed in feeds:
            source_key = str(
                getattr(feed, "source_key", "")
                or getattr(feed, "source_name", "")
                or getattr(feed, "homepage", "")
                or getattr(feed, "rss_url", "")
            ).strip()
            if not source_key:
                source_key = str(len(order))
            if source_key not in groups:
                groups[source_key] = []
                order.append(source_key)
            groups[source_key].append(feed)

        interleaved: list[Any] = []
        index = 0
        while True:
            added = False
            for source_key in order:
                group = groups[source_key]
                if index < len(group):
                    interleaved.append(group[index])
                    added = True
            if not added:
                break
            index += 1
        return interleaved

    @staticmethod
    def _looks_like_rss_url(value: str) -> bool:
        """Return True for HTTP RSS/feed URLs; local folders and article URLs stay pinned."""
        from urllib.parse import urlparse

        parsed = urlparse(value or "")
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        path = parsed.path.lower()
        return "/rss" in path or path.endswith(".rss") or path.endswith(".xml")

    @classmethod
    def _rotate_source_candidates(
        cls,
        candidates: list[str],
        job: AutoPublishJob,
        metadata_by_source: dict[str, dict[str, str]] | None = None,
    ) -> list[str]:
        """Rotate feed candidates by job offset so parallel jobs start on different outlets."""
        if len(candidates) < 2:
            return list(candidates)
        explicit_source = str(job.config.get("source") or "").strip()
        can_rotate = not explicit_source
        if explicit_source:
            can_rotate = cls._looks_like_rss_url(explicit_source) or bool(
                metadata_by_source and explicit_source in metadata_by_source
            )
        if not can_rotate:
            return list(candidates)
        try:
            offset = max(0, int(job.config.get("entry_offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        shift = offset % len(candidates)
        if shift == 0:
            return list(candidates)
        return list(candidates[shift:] + candidates[:shift])

    @staticmethod
    def _compose_render_source_name(source_name: object, source_category: object = "") -> str:
        """Combine outlet + article topic for the opening metadata line."""
        source = " ".join(str(source_name or "").split()).strip()
        category = " ".join(str(source_category or "").split()).strip()
        if category and source and category.lower() not in source.lower():
            return f"{source} / {category}"
        return source or category

    @staticmethod
    def _render_source_name(job: AutoPublishJob) -> str:
        configured = str(job.config.get("render_source_name") or "").strip()
        if configured:
            return configured
        return AutoPublishPipeline._compose_render_source_name(
            job.config.get("source_name"),
            job.config.get("source_category"),
        )

    @staticmethod
    def _news_feed_metadata_by_url() -> dict[str, dict[str, str]]:
        """Map configured RSS URL to outlet/category labels from News Feed settings."""
        try:
            from app.services.auto_publish.news_feed_reader import (
                load_news_feed_settings,
            )

            news_settings = load_news_feed_settings()
        except Exception:
            logger.exception("Auto Publish: failed to load News Feed metadata")
            return {}
        if news_settings is None:
            return {}
        metadata: dict[str, dict[str, str]] = {}
        try:
            feeds = news_settings.resolve_feeds()
        except Exception:
            logger.exception("Auto Publish: failed to resolve News Feed metadata")
            return {}
        for feed in feeds:
            rss_url = str(getattr(feed, "rss_url", "") or "").strip()
            if not rss_url:
                continue
            metadata[rss_url] = {
                "source_name": str(getattr(feed, "source_name", "") or "").strip(),
                "category_label": str(getattr(feed, "category_label", "") or "").strip(),
                "category": str(getattr(feed, "category", "") or "").strip(),
                "category_slug": str(getattr(feed, "category_slug", "") or "").strip(),
            }
        return metadata
    def next_entry_offset_seed(self, *, limit: int = 500) -> int:
        """Return the next RSS offset for a newly-started batch.

        The UI can be closed and opened again between runs, so the seed must
        come from the persisted job DB rather than in-memory counters. Only
        jobs that actually picked an article (or otherwise moved past a feed
        entry) count; empty PENDING/CANCELLED placeholders from an interrupted
        session should not push the next run into stale RSS entries.
        """
        max_offset = -1
        try:
            recent = self.store.get_all(limit=limit)
        except Exception:
            logger.exception("Auto Publish: failed to scan recent jobs for offset seed")
            return 0

        for prior in recent:
            config = prior.config if isinstance(prior.config, dict) else {}
            if not self._job_consumed_article_slot(prior):
                continue
            try:
                offset = int(config.get("entry_offset") or 0)
            except (TypeError, ValueError):
                continue
            max_offset = max(max_offset, offset)
        return max_offset + 1 if max_offset >= 0 else 0

    @classmethod
    def _job_consumed_article_slot(cls, job: AutoPublishJob) -> bool:
        """Return True when a job should advance future article selection."""
        config = job.config if isinstance(job.config, dict) else {}
        if cls._article_urls_from_config(config):
            return True
        if config.get("article") or config.get("viral_gate") or config.get("tried_sources"):
            return True
        if job.status in {
            JobStatus.SCRAPING,
            JobStatus.ANALYZING,
            JobStatus.WRITING_SCRIPT,
            JobStatus.RENDERING,
            JobStatus.READY,
            JobStatus.SCHEDULED,
            JobStatus.POSTING,
            JobStatus.POSTED,
        }:
            return True
        return cls._is_weak_skip_job(job)

    @staticmethod
    def _article_urls_from_config(config: dict[str, Any]) -> set[str]:
        """Extract article URLs from current and legacy job config shapes."""
        urls: set[str] = set()

        def add(value: object) -> None:
            text = str(value or "").strip()
            if text.startswith(("http://", "https://")):
                urls.add(text)

        article = config.get("article")
        if isinstance(article, dict):
            for key in (
                "source_url",
                "url",
                "article_url",
                "canonical_url",
                "link",
            ):
                add(article.get(key))
        for key in (
            "source_url",
            "article_url",
            "canonical_url",
            "url",
            "link",
        ):
            add(config.get(key))
        return urls

    @staticmethod
    def _article_titles_from_config(config: dict[str, Any]) -> set[str]:
        """Extract normalized article titles from current and legacy configs."""
        titles: set[str] = set()

        def add(value: object) -> None:
            key = normalize_article_title_key(value)
            if key:
                titles.add(key)

        article = config.get("article")
        if isinstance(article, dict):
            for key in ("title", "headline", "name"):
                add(article.get(key))
        for key in ("title", "topic", "headline", "news_title"):
            add(config.get(key))
        return titles

    def _recent_article_urls(self, *, exclude_job_id: str, limit: int = 500) -> set[str]:
        """Return URLs of articles already picked by recent jobs (for dedup)."""
        urls: set[str] = set()
        try:
            recent = self.store.get_all(limit=limit)
        except Exception:
            logger.exception("Auto Publish: failed to scan recent jobs for dedup")
            return urls
        for prior in recent:
            if prior.id == exclude_job_id:
                continue
            config = prior.config if isinstance(prior.config, dict) else {}
            if not self._job_consumed_article_slot(prior):
                continue
            urls.update(self._article_urls_from_config(config))
        return urls

    def _recent_article_titles(self, *, exclude_job_id: str, limit: int = 500) -> set[str]:
        """Return normalized titles of articles already picked by recent jobs."""
        titles: set[str] = set()
        try:
            recent = self.store.get_all(limit=limit)
        except Exception:
            logger.exception("Auto Publish: failed to scan recent jobs for title dedup")
            return titles
        for prior in recent:
            if prior.id == exclude_job_id:
                continue
            config = prior.config if isinstance(prior.config, dict) else {}
            if not self._job_consumed_article_slot(prior):
                continue
            titles.update(self._article_titles_from_config(config))
        return titles

    def _recent_duplicate_event(
        self,
        article: dict[str, Any],
        *,
        exclude_job_id: str,
        limit: int = 200,
        window_hours: float = 24.0,
    ) -> dict[str, Any] | None:
        """Return the recent job matching the same event, excluding real updates."""
        try:
            recent = self.store.get_all(limit=limit)
        except Exception:
            logger.exception("Auto Publish: failed to scan recent jobs for event dedup")
            return None
        cutoff = datetime.now() - timedelta(hours=max(1.0, float(window_hours)))
        for prior in recent:
            if prior.id == exclude_job_id or prior.created_at < cutoff:
                continue
            if not self._job_consumed_article_slot(prior):
                continue
            config = prior.config if isinstance(prior.config, dict) else {}
            prior_article = config.get("article")
            if not isinstance(prior_article, dict):
                continue
            comparison = compare_article_events(article, prior_article)
            if not comparison.is_duplicate:
                continue
            return {
                "job_id": prior.id,
                "score": comparison.score,
                "shared_tokens": list(comparison.shared_tokens[:20]),
            }
        return None


    @classmethod
    def delete_rendered_videos(cls, folder: str | Path) -> int:
        """Delete generated render media directly inside ``folder``.

        The Auto Publish UI labels this action as deleting rendered videos, but
        each render may leave a narration file and thumbnail/cover images next
        to the MP4. Keep the cleanup scoped to known media extensions in the
        chosen output folder so notes/config files are left alone.
        """
        root = Path(folder).expanduser()
        if not root.exists():
            return 0
        if not root.is_dir():
            raise ValueError(f"Not a directory: {root}")
        allowed_extensions = (
            cls._RENDERED_VIDEO_EXTENSIONS
            | cls._GENERATED_AUDIO_EXTENSIONS
            | cls._COVER_IMAGE_EXTENSIONS
        )
        deleted = 0
        for item in root.iterdir():
            if not item.is_file() or item.suffix.lower() not in allowed_extensions:
                continue
            try:
                item.unlink()
                deleted += 1
            except OSError:
                logger.exception("Auto Publish: failed to delete rendered media %s", item)
        return deleted

    @classmethod
    def _delete_rendered_video_file(cls, video_path: Path) -> bool:
        """Delete a single local rendered video file when cleanup is enabled."""
        path = Path(video_path)
        if path.suffix.lower() not in cls._RENDERED_VIDEO_EXTENSIONS:
            return False
        if not path.exists() or not path.is_file():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            logger.exception("Auto Publish: failed to delete rendered video %s", path)
            return False

    @classmethod
    def _delete_local_media_file(cls, media_path: Path, allowed_extensions: frozenset[str]) -> bool:
        """Delete one generated local media file if it is an allowed file type."""
        path = Path(media_path)
        if path.suffix.lower() not in allowed_extensions:
            return False
        if not path.exists() or not path.is_file():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            logger.exception("Auto Publish: failed to delete local media %s", path)
            return False

    @staticmethod
    def _should_auto_delete_rendered_video(
        job: AutoPublishJob,
        schedule_cfg: dict[str, Any],
    ) -> bool:
        value = job.config.get(
            "auto_delete_local_media",
            job.config.get(
            "auto_delete_rendered_video",
                schedule_cfg.get(
                    "auto_delete_local_media",
                    schedule_cfg.get("auto_delete_rendered_video", False),
                ),
            ),
        )
        return bool(value)

    def _cleanup_post_publish_media(
        self,
        job: AutoPublishJob,
        video_path: Path,
        schedule_cfg: dict[str, Any],
    ) -> list[str]:
        """Delete generated local video/audio/cover files after a fully successful publish."""
        if not self._should_auto_delete_rendered_video(job, schedule_cfg):
            return []

        candidates: list[tuple[Path, frozenset[str]]] = [
            (Path(video_path), self._RENDERED_VIDEO_EXTENSIONS),
        ]

        audio_keys = (
            "local_audio_path",
            "narration_path",
            "generated_audio_path",
            "voice_path",
        )
        cover_keys = (
            "cover_path",
            "cover_image_path",
            "thumbnail_path",
            "local_cover_path",
            "local_thumbnail_path",
            "generated_cover_path",
        )
        for key in audio_keys:
            value = str(job.config.get(key) or "").strip()
            if value:
                candidates.append((Path(value), self._GENERATED_AUDIO_EXTENSIONS))
        for key in cover_keys:
            value = str(job.config.get(key) or "").strip()
            if value:
                candidates.append((Path(value), self._COVER_IMAGE_EXTENSIONS))
        web_visuals = job.config.get("web_visual_paths")
        if isinstance(web_visuals, list):
            for value in web_visuals:
                text = str(value or "").strip()
                if text:
                    candidates.append((Path(text), self._COVER_IMAGE_EXTENSIONS))

        deleted: list[str] = []
        seen: set[str] = set()
        for path, allowed in candidates:
            resolved_key = str(path.expanduser().resolve(strict=False)).lower()
            if resolved_key in seen:
                continue
            seen.add(resolved_key)
            if self._delete_local_media_file(path, allowed):
                deleted.append(str(path))

        if deleted:
            now = datetime.now().isoformat(timespec="seconds")
            previous = job.config.get("local_media_deleted")
            existing = list(previous) if isinstance(previous, list) else []
            job.config["local_media_deleted"] = existing + deleted
            job.config["local_media_deleted_at"] = now
            # Backward-compatible flags for older UI/tests that only knew about video cleanup.
            if any(Path(path).suffix.lower() in self._RENDERED_VIDEO_EXTENSIONS for path in deleted):
                job.config["local_video_deleted"] = True
                job.config["local_video_deleted_at"] = now
        return deleted

    @staticmethod
    def _derive_source_name(url: str) -> str:
        """Strip URL down to a human-readable source label (e.g. VnExpress)."""
        from urllib.parse import urlparse

        host = urlparse(url or "").netloc.lower()
        if not host:
            return ""
        host = host.removeprefix("www.").removeprefix("m.")
        # Drop TLD chunks for the common .com.vn / .vn / .com forms.
        head = host.split(".")[0]
        return head.upper() if head else ""
    
    @staticmethod
    def _resolve_inherited_news_feed_source() -> str:
        """Pick the first enabled feed URL from News Feed settings.

        Delegates to :meth:`NewsFeedSettings.resolve_feeds` so Auto Publish
        and News Feed agree on what "enabled" means — no re-implementation of
        the resolution logic here.
        """
        try:
            from app.services.auto_publish.news_feed_reader import (
                load_news_feed_settings,
            )

            settings = load_news_feed_settings()
        except Exception:
            logger.exception("Auto Publish: failed to load News Feed settings")
            return ""
        if settings is None:
            return ""
        feeds = settings.resolve_feeds()
        if not feeds:
            return ""
        return feeds[0].rss_url

    def _analyze_images(self, job: AutoPublishJob, images: list[Path]) -> dict[str, str]:
        """Analyze collected images."""
        topic = job.config.get("topic", "")
        analysis = self.analyzer.analyze_images(images, topic)
        
        logger.info(f"Analysis complete: {analysis.get('description', '')[:100]}")
        return analysis

    @staticmethod
    def _effective_script_duration(
        value: object,
        *,
        minimum: int = MIN_AUTO_PUBLISH_SCRIPT_SECONDS,
    ) -> int:
        """Keep Auto Publish narration from falling back to 20-30s scripts."""
        try:
            duration = int(value or minimum)
        except (TypeError, ValueError):
            duration = minimum
        floor = max(MIN_NARRATION_SECONDS, minimum)
        return max(floor, min(MAX_NARRATION_SECONDS, duration))

    def _plan_job_visuals(
        self,
        job: AutoPublishJob,
        images: list[Path],
    ) -> list[Path]:
        """Build and persist the image/duration plan used by later job steps."""
        settings = self._load_settings()
        effective_video_cfg, _inherited = resolve_video_cfg(settings.video)
        configured_duration = (
            job.config.get("duration")
            or settings.script.get("target_seconds")
            or MIN_AUTO_PUBLISH_SCRIPT_SECONDS
        )
        preferred_scene_seconds = (
            effective_video_cfg.get("image_per_segment")
            or effective_video_cfg.get("scene_cut_seconds")
            or 6.0
        )
        plan = build_visual_plan(
            images,
            configured_duration=clamp_narration_seconds(configured_duration),
            preferred_scene_seconds=preferred_scene_seconds,
        )
        job.config["visual_plan"] = plan.to_dict()
        job.config["planned_duration_seconds"] = plan.target_duration_seconds
        logger.info(
            "Job %s: visual plan kept %d/%d distinct image(s) from %d collected, target=%ss",
            job.id,
            len(plan.visuals),
            plan.unique_source_count,
            plan.collected_source_count,
            plan.target_duration_seconds,
        )
        return list(plan.visuals)

    def _replan_final_render_visuals(
        self,
        job: AutoPublishJob,
        visuals: list[Path],
        video_cfg: dict[str, Any],
        *,
        measured_duration: float | None = None,
    ) -> list[Path]:
        """Fit large galleries to voice length without dropping small galleries."""
        clips = [path for path in visuals if path.suffix.lower() in VIDEO_EXTENSIONS]
        images = [path for path in visuals if path.suffix.lower() not in VIDEO_EXTENSIONS]
        effective_cfg, _inherited = resolve_video_cfg(video_cfg)
        preferred_scene_seconds = _safe_float(
            effective_cfg.get("image_per_segment")
            or effective_cfg.get("scene_cut_seconds")
            or 6.0
        ) or 6.0
        minimum_gallery_duration = min(len(images), 3) * preferred_scene_seconds
        plan = build_visual_plan(
            images,
            configured_duration=max(
                float(measured_duration or 0.0),
                minimum_gallery_duration,
            ),
            preferred_scene_seconds=preferred_scene_seconds,
        )
        final_visuals = self._dedupe_render_visuals([*clips, *plan.visuals])
        job.config["final_render_visual_paths"] = [str(path) for path in final_visuals]
        job.config["final_render_visual_count"] = len(final_visuals)
        return final_visuals
    
    def _generate_script(self, job: AutoPublishJob, analysis: dict[str, str]) -> dict[str, str]:
        """Generate video script from analysis using saved script settings.

        When the dialog has ``script.inherit_from_studio_script = True`` we
        overlay the Studio script keys (``studio.script.*``) on top of the AP
        defaults so edits in Studio show up here without re-saving the AP dialog.
        """
        settings = self._load_settings()
        script_cfg = dict(settings.script)

        inherit_from_studio = bool(
            script_cfg.get("inherit_from_studio_script")
            or script_cfg.get("inherit_from_studio")
        )
        if inherit_from_studio:
            try:
                from app.services.auto_publish.studio_settings_reader import (
                    load_studio_settings,
                )

                studio = load_studio_settings()
            except Exception:
                logger.exception("Auto Publish: failed to load Studio script settings")
                studio = {}
            for src_key, dst_key in (
                ("studio.script.tone", "tone"),
                ("studio.script.length", "length"),
                ("studio.script.target_seconds", "target_seconds"),
                ("studio.script.max_words", "max_words"),
                ("studio.script.temperature", "temperature"),
                ("studio.script.language", "language"),
                ("studio.script.audience", "audience"),
                ("studio.script.prompt", "custom_instructions"),
            ):
                if src_key in studio and studio[src_key] not in (None, ""):
                    script_cfg[dst_key] = studio[src_key]

        topic = job.config.get("topic") or "General content"
        # Per-job overrides win; otherwise fall back to dialog defaults.
        planned_duration = job.config.get("planned_duration_seconds")
        duration = self._effective_script_duration(
            planned_duration
            or job.config.get("duration")
            or script_cfg.get("target_seconds")
            or MIN_AUTO_PUBLISH_SCRIPT_SECONDS,
            minimum=(
                MIN_ADAPTIVE_VIDEO_SECONDS
                if planned_duration is not None
                else MIN_AUTO_PUBLISH_SCRIPT_SECONDS
            ),
        )
        tone = job.config.get("tone") or script_cfg.get("tone") or "engaging"

        # Push the saved script knobs into analysis.context so the AI prompt
        # actually uses them — ScriptGenerator's prompt template reads context.
        extras: list[str] = []
        if script_cfg.get("language"):
            extras.append(f"Ngôn ngữ: {script_cfg['language']}.")
        if script_cfg.get("audience"):
            extras.append(f"Đối tượng: {script_cfg['audience']}.")
        if script_cfg.get("max_words"):
            extras.append(f"Tối đa {max(90, int(script_cfg['max_words']))} từ.")
        if script_cfg.get("include_hook"):
            extras.append("Mở đầu bằng hook 2-3 giây.")
        if script_cfg.get("include_cta"):
            extras.append("Kết bằng call-to-action.")
        if script_cfg.get("must_keywords"):
            extras.append(f"Phải nhắc tới: {script_cfg['must_keywords']}.")
        if script_cfg.get("avoid_keywords"):
            extras.append(f"Tránh nhắc tới: {script_cfg['avoid_keywords']}.")
        if script_cfg.get("banned_words"):
            extras.append(f"Cấm tuyệt đối: {script_cfg['banned_words']}.")
        if script_cfg.get("custom_instructions"):
            extras.append(str(script_cfg["custom_instructions"]).strip())

        merged_analysis = dict(analysis)
        existing_context = (merged_analysis.get("context") or "").strip()
        if extras:
            merged_analysis["context"] = (
                f"{existing_context} | " if existing_context else ""
            ) + " ".join(extras)

        # When the source was an RSS/article URL the collector parked the real
        # article on job.config["article"] — fold its text into the description
        # so the AI script is grounded in the actual story, not the topic blurb.
        article = job.config.get("article") or {}
        if isinstance(article, dict) and article:
            article_title = str(article.get("title") or "")
            grounded = sanitize_article_text_for_script(
                title=article_title,
                summary=str(article.get("summary") or ""),
                body=str(article.get("body") or ""),
                content=str(article.get("content") or ""),
                description=str(analysis.get("description") or ""),
            )[:3000]
            if grounded:
                merged_analysis["description"] = grounded
                if article_title and topic == "General content":
                    topic = article_title

        # When inheriting from Content Studio, route through Studio's
        # ScriptService so AP gets the same validated narration / hook /
        # caption / hashtags Studio would produce. The local mock fallback is
        # only used when the bridge fails or inherit is off — that's what was
        # producing the "A concise one-line subtitle" dummy text before.
        if inherit_from_studio and isinstance(article, dict) and article:
            try:
                studio_script = generate_script_with_content_studio(
                    article=article,
                    analysis=merged_analysis,
                    script_cfg=script_cfg,
                    studio_settings=studio if "studio" in locals() else load_studio_settings(),
                    duration=duration,
                )
                studio_script = sanitize_script_payload(
                    studio_script,
                    fallback_title=topic,
                    fallback_body=str(merged_analysis.get("description") or ""),
                )
                logger.info(
                    "Script generated via Content Studio: %s",
                    studio_script.get("title", ""),
                )
                strengthened = self._strengthen_short_hook(job, studio_script)
                return sanitize_script_payload(
                    strengthened,
                    fallback_title=topic,
                    fallback_body=str(merged_analysis.get("description") or ""),
                )
            except Exception:
                logger.exception(
                    "Content Studio script generation failed, falling back to ScriptGenerator"
                )

        script = self.script_gen.generate_script(merged_analysis, topic, duration, tone)
        script = sanitize_script_payload(
            script,
            fallback_title=topic,
            fallback_body=str(merged_analysis.get("description") or ""),
        )
        script = self._strengthen_short_hook(job, script)
        script = sanitize_script_payload(
            script,
            fallback_title=topic,
            fallback_body=str(merged_analysis.get("description") or ""),
        )

        logger.info("Script generated: %s", script.get("title", ""))
        return script

    def _strengthen_short_hook(
        self,
        job: AutoPublishJob,
        script: dict[str, Any],
        *,
        duration: object | None = None,
    ) -> dict[str, Any]:
        """Rewrite title/hook and mark where the first scene should switch."""
        article = job.config.get("article")
        target_duration = duration or job.config.get("planned_duration_seconds") or job.config.get("duration")
        word_budget: dict[str, int] = {}
        if target_duration is not None:
            minimum_words, maximum_words = narration_word_range(target_duration)
            word_budget = {"min_words": minimum_words, "max_words": maximum_words}
        result = strengthen_short_hook(
            article if isinstance(article, dict) else None,
            script if isinstance(script, dict) else {},
            **word_budget,
        )
        updated = dict(script or {})
        updated["title"] = result.title
        updated["hook"] = result.hook
        updated["script"] = result.script
        updated["spoken_headline"] = result.title
        updated["hook_transition_seconds"] = result.transition_seconds
        return updated

    def _render_video(
        self,
        job: AutoPublishJob,
        images: list[Path],
        script: dict[str, str],
        *,
        cancel_event: Event | None = None,
    ) -> Path:
        """Render video using the shared RenderService when available.

        Falls back to the legacy subprocess-FFmpeg ``VideoRenderer`` only when
        no render service was injected (e.g. headless smoke tests where the
        MoviePy backend isn't available). On the shared path we build a
        ``RenderSpec`` from the dialog settings (or Studio settings when
        ``inherit_from_studio`` is on) and hand it to RenderService — same
        backend, same template surface as Video Studio.
        """
        settings = self._load_settings()
        video_cfg = dict(settings.video or {})
        account_profile = job.config.get("account_video_profile")
        if isinstance(account_profile, dict):
            # Keep the profile separate until Studio inheritance has resolved;
            # the render-spec builder applies it to the final effective config.
            video_cfg["_account_video_profile"] = account_profile
        script_cfg = settings.script

        # Use the same output folder Video Studio writes into so AP renders sit
        # alongside Studio MP4s and the user only has one place to look. The
        # "Chọn thư mục lưu" button persists ``video.output_dir``; honour that
        # override when present so the user's pick actually takes effect.
        custom_dir = str(video_cfg.get("output_dir") or "").strip()
        if custom_dir:
            output_dir = Path(custom_dir)
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.warning("Auto Publish: cannot create %s, falling back to Studio dir", custom_dir)
                output_dir = get_video_studio_output_dir()
        else:
            output_dir = get_video_studio_output_dir()

        # Per-job duration > script target_seconds > legacy default.
        planned_duration = job.config.get("planned_duration_seconds")
        duration = self._effective_script_duration(
            planned_duration
            or job.config.get("duration")
            or script_cfg.get("target_seconds")
            or MIN_AUTO_PUBLISH_SCRIPT_SECONDS,
            minimum=(
                MIN_ADAPTIVE_VIDEO_SECONDS
                if planned_duration is not None
                else MIN_AUTO_PUBLISH_SCRIPT_SECONDS
            ),
        )

        # Synthesize narration from the script so the rendered video has voice.
        self._update_job(job, JobStatus.RENDERING, 70)
        logger.info("Job %s: creating voice (70%%)", job.id)
        narration_path = self._synthesize_narration(
            job,
            script,
            output_dir,
            duration,
            cancel_event=cancel_event,
        )
        voice_duration = self._ensure_narration_audio(narration_path)
        if narration_path is not None:
            job.config["local_audio_path"] = str(narration_path)
            job.config["narration_path"] = str(narration_path)
            self.store.update(job)
        self._update_job(job, JobStatus.RENDERING, 80)
        logger.info("Job %s: rendering/encoding video (80%%)", job.id)
        article_data = (
            job.config.get("article") if isinstance(job.config.get("article"), dict) else {}
        )
        render_visuals = resolve_visuals(
            images=images,
            article=article_data,
            video_settings=video_cfg,
        )
        job.config.pop("web_visual_paths", None)
        if render_visuals != images:
            logger.info(
                "Auto Publish: resolved %d render visuals (%d original images)",
                len(render_visuals),
                len(images),
            )

        valid_render_visuals = self._valid_render_visuals(render_visuals)
        if len(valid_render_visuals) != len(render_visuals):
            logger.warning(
                "Auto Publish: %d/%d render visual(s) disappeared or are invalid before encode",
                len(render_visuals) - len(valid_render_visuals),
                len(render_visuals),
            )
        if not valid_render_visuals:
            raise RuntimeError(
                "Auto Publish render aborted: no valid local visuals remain before encode"
            )
        render_visuals = self._replan_final_render_visuals(
            job,
            valid_render_visuals,
            video_cfg,
            measured_duration=voice_duration,
        )
        self.store.update(job)

        modified_script = dict(script)
        if job.config and "normalized_spoken_script" in job.config:
            modified_script["script"] = job.config["normalized_spoken_script"]
        else:
            original_text = str(modified_script.get("script") or modified_script.get("narration") or "")
            modified_script["script"] = self._normalize_narration_for_tts(original_text)

        if self._render_service is not None:
            video_path = self._render_via_service(
                job=job,
                images=render_visuals,
                script=modified_script,
                video_cfg=video_cfg,
                voice_path=narration_path,
                voice_duration=voice_duration,
                output_dir=output_dir,
                cancel_event=cancel_event,
            )
            self._ensure_rendered_video_has_audio(video_path, narration_path)
            return video_path

        # Fallback: legacy VideoRenderer (kept so envs without MoviePy still work).
        logger.info("Auto Publish: no RenderService injected, using legacy VideoRenderer")
        container = str(video_cfg.get("container") or "mp4").lstrip(".")
        output_path = (
            output_dir
            / f"{job.id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{container}"
        )
        width = int(video_cfg.get("width") or 0)
        height = int(video_cfg.get("height") or 0)
        if width and height:
            aspect_ratio = "9:16" if height >= width else "16:9"
        else:
            aspect_ratio = job.config.get("aspect_ratio", "9:16")
        video_path = self.renderer.render_slideshow(
            render_visuals,
            modified_script,
            output_path,
            max(1, int(round(voice_duration))),
            aspect_ratio,
            audio_path=narration_path,
            cancel_event=cancel_event,
        )
        self._ensure_rendered_video_has_audio(video_path, narration_path)
        logger.info("Video rendered (legacy): %s", video_path)
        return video_path

    @staticmethod
    def _valid_render_visuals(paths: list[Path]) -> list[Path]:
        """Keep only existing local image/video files accepted by the renderer."""
        supported = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS
        valid: list[Path] = []
        for value in paths:
            path = Path(value)
            if path.suffix.lower() not in supported:
                continue
            if not path.exists() or not path.is_file():
                continue
            valid.append(path)
        return valid

    def _enrich_web_visuals(
        self,
        *,
        job: AutoPublishJob,
        article: dict[str, Any],
        images: list[Path],
        video_cfg: dict[str, Any],
    ) -> list[Path]:
        """Keep Auto Publish renders strictly limited to article-owned media."""
        del job, article, images, video_cfg
        return []

    @staticmethod
    def _dedupe_render_visuals(paths: list[Path]) -> list[Path]:
        out: list[Path] = []
        seen: set[str] = set()
        for path in paths:
            key = str(Path(path).expanduser().resolve(strict=False)).casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(Path(path))
        return out

    @staticmethod
    def _subtitle_cues_for_voice_duration(
        cues: object,
        voice_duration: float,
    ) -> list[dict[str, Any]] | None:
        """Scale/clamp persisted subtitle cues to the final post-processed voice."""
        if not isinstance(cues, list):
            return None
        duration = max(0.0, float(voice_duration or 0.0))
        if duration <= 0.0:
            return None

        parsed: list[dict[str, Any]] = []
        max_end = 0.0
        for index, cue in enumerate(cues, start=1):
            if isinstance(cue, dict):
                raw_start = cue.get("start")
                raw_end = cue.get("end")
                text = str(cue.get("text") or cue.get("caption") or "").strip()
                cue_index = cue.get("index") or index
            else:
                raw_start = getattr(cue, "start", None)
                raw_end = getattr(cue, "end", None)
                text = str(getattr(cue, "text", "") or "").strip()
                cue_index = getattr(cue, "index", index)
            try:
                start = max(0.0, float(raw_start))
                end = max(0.0, float(raw_end))
            except (TypeError, ValueError):
                continue
            if not text or end <= start:
                continue
            max_end = max(max_end, end)
            parsed.append(
                {
                    "index": int(cue_index),
                    "start": start,
                    "end": end,
                    "text": text,
                }
            )

        if not parsed:
            return None

        scale = duration / max_end if max_end > 0 and abs(max_end - duration) > 0.25 else 1.0
        synced: list[dict[str, Any]] = []
        for cue in parsed:
            start = round(min(duration, cue["start"] * scale), 3)
            end = round(min(duration, cue["end"] * scale), 3)
            if end <= start:
                end = round(min(duration, start + 0.25), 3)
            if end <= start:
                continue
            synced.append(
                {
                    "index": cue["index"],
                    "start": start,
                    "end": end,
                    "text": cue["text"],
                }
            )
        merged: list[dict[str, Any]] = []
        for cue in synced:
            cue_duration = float(cue["end"]) - float(cue["start"])
            if merged and cue_duration < 1.0:
                previous = merged[-1]
                previous["end"] = cue["end"]
                previous["text"] = f"{previous['text']} {cue['text']}".strip()
                continue
            merged.append(dict(cue))
        if len(merged) >= 2 and float(merged[0]["end"]) - float(merged[0]["start"]) < 1.0:
            first = merged.pop(0)
            merged[0]["index"] = first["index"]
            merged[0]["start"] = first["start"]
            merged[0]["text"] = f"{first['text']} {merged[0]['text']}".strip()
        return merged or None

    def _render_via_service(
        self,
        *,
        job: AutoPublishJob,
        images: list[Path],
        script: dict[str, str],
        video_cfg: dict[str, Any],
        voice_path: Path | None,
        voice_duration: float,
        output_dir: Path,
        cancel_event: Event | None = None,
    ) -> Path:
        """Drive the shared RenderService for one Auto Publish job.

        ``RenderService`` writes its own filename based on ``video_id``; we use
        a hash of the job id (string) since RenderSpec wants an int, then
        rename the result to include the job id for traceability.
        """
        import asyncio

        # RenderService keys output by int video_id. Auto Publish jobs use
        # short string ids — fold them into a stable int.
        spec_video_id = abs(hash(job.id)) % (10**9)


        # FORCE: Overwrite the globally initialized RenderService backend encoder 
        # using the explicit UI choice, bypassing the hardcoded MoviePy boot configuration.
        try:
            from app.core.config import AppConfig
            _cfg = AppConfig.load()
            _ap_dict = getattr(_cfg, "ui_tab_settings", {}).get("auto_publish", {})
            _codec = _ap_dict.get("video", {}).get("codec", "h264_nvenc")
            if self._render_service and hasattr(self._render_service, "_backend"):
                self._render_service._backend._encoder = _codec
        except Exception as e:
            logger.warning(f"Failed to inject GPU codec: {e}")

        spec, resolution, warnings = build_render_spec(
            video_id=spec_video_id,
            images=images,
            script=script,
            voice_path=voice_path,
            voice_duration=voice_duration,
            auto_publish_video=video_cfg,
            output_dir=output_dir,
            source_name=self._render_source_name(job),
            subtitle_cues=self._subtitle_cues_for_voice_duration(
                job.config.get("subtitle_cues"),
                voice_duration,
            ),
        )
        for warn in warnings:
            logger.warning("Auto Publish render warning: %s", warn)

        try:
            result = asyncio.run(
                self._render_service.render(
                    spec,
                    resolution=resolution,
                    cancel_event=cancel_event,
                )
            )
        except OperationCancelledError:
            raise
        except Exception:
            logger.exception("Auto Publish: RenderService failed, falling back to legacy renderer")
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Pipeline stopped by user")
            container = str(video_cfg.get("container") or "mp4").lstrip(".")
            output_path = (
                output_dir
                / f"{job.id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{container}"
            )
            width = int(video_cfg.get("width") or 0)
            height = int(video_cfg.get("height") or 0)
            aspect_ratio = "9:16" if (not width or not height or height >= width) else "16:9"
            return self.renderer.render_slideshow(
                images,
                script,
                output_path,
                int(voice_duration),
                aspect_ratio,
                audio_path=voice_path,
                cancel_event=cancel_event,
            )

        # Rename to a job-id-stamped filename so the rest of the pipeline
        # (output_path, publishers) keeps the same traceability it had before.
        original = Path(result.output_path)
        stamped = output_dir / f"{job.id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
        try:
            original.replace(stamped)
        except OSError:
            logger.exception("Auto Publish: rename to %s failed, using %s", stamped, original)
            stamped = original

        logger.info("Video rendered: %s (resolution=%s, %.1fs)", stamped, resolution, result.duration_sec)
        return stamped

    def _render_video_for_job(
        self,
        job: AutoPublishJob,
        images: list[Path],
        script: dict[str, str],
        *,
        cancel_event: Event | None = None,
    ) -> Path:
        """Call ``_render_video`` with cancel support while preserving old test doubles."""
        try:
            signature = inspect.signature(self._render_video)
        except (TypeError, ValueError):
            signature = None
        if signature is not None and "cancel_event" not in signature.parameters:
            return self._render_video(job, images, script)  # type: ignore[misc]
        return self._render_video(job, images, script, cancel_event=cancel_event)

    @staticmethod
    def _probe_audio_duration(audio_path: Path | None) -> float | None:
        """Best-effort audio duration via ffprobe; ``None`` when unavailable."""
        _has_audio, duration = AutoPublishPipeline._probe_audio_stream(audio_path)
        return duration

    @staticmethod
    def _probe_audio_stream(media_path: Path | None) -> tuple[bool, float | None]:
        """Return ``(has_audio_stream, duration)`` using ffprobe JSON output."""
        if media_path is None:
            return False, None
        target = Path(media_path)
        if not target.exists() or not target.is_file():
            return False, None
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_format",
                    "-show_streams",
                    "-of",
                    "json",
                    str(target),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False, None
        if result.returncode != 0 or not (result.stdout or "").strip():
            return False, None
        try:
            data = json.loads(result.stdout or "{}")
        except (TypeError, ValueError):
            return False, None
        streams = data.get("streams") or []
        audio_stream = next(
            (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "audio"),
            None,
        )
        duration = _safe_float(
            (data.get("format") or {}).get("duration")
            if isinstance(data.get("format"), dict)
            else None
        )
        if duration is None and isinstance(audio_stream, dict):
            duration = _safe_float(audio_stream.get("duration"))
        return bool(audio_stream), duration

    @staticmethod
    def _media_has_audio_stream(media_path: Path | str | None) -> bool:
        has_audio, duration = AutoPublishPipeline._probe_audio_stream(
            Path(media_path) if media_path is not None else None
        )
        return bool(has_audio and duration is not None and duration >= 0.2)

    @classmethod
    def _ensure_narration_audio(cls, audio_path: Path | None) -> float:
        """Require a decodable narration file before render starts."""
        if audio_path is None:
            raise RuntimeError("TTS khong tao duoc voice/audio, dung render de tranh video cam.")
        target = Path(audio_path)
        if not target.exists() or not target.is_file():
            raise RuntimeError(f"TTS khong tao duoc file voice: {target}")
        if target.stat().st_size < 1024:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"TTS tao file voice qua nho/loi: {target}")
        has_audio, duration = cls._probe_audio_stream(target)
        if not has_audio or duration is None or duration < 0.3:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"TTS tao file voice khong co audio stream hop le: {target}")
        return duration

    @classmethod
    def _ensure_rendered_video_has_audio(cls, video_path: Path, voice_path: Path | None) -> None:
        """Reject rendered videos that dropped narration audio."""
        if voice_path is None:
            return
        target = Path(video_path)
        if not target.exists() or not target.is_file():
            raise RuntimeError(f"Render khong tao duoc file video: {target}")
        if not cls._media_has_audio_stream(target):
            raise RuntimeError(
                f"Video render xong khong co audio stream, se retry de tranh dang video cam: {target}"
            )

    def _synthesize_narration(
        self,
        job: AutoPublishJob,
        script: dict[str, str],
        output_dir: Path,
        duration: int,
        *,
        cancel_event: Event | None = None,
    ) -> Path:
        """Build and validate a TTS audio file from the script.

        TTS routing matches Studio: when ``tts.nghitts_enabled`` (or the user
        picked NGHI-TTS / Piper in Settings) we synthesise directly with the
        offline Piper engine using one of the auto-detected ``output/voices/
        *.onnx`` models — same models Studio uses, no Melo dependency. The
        voice id comes from ``studio.voice.voice`` (Studio's settings panel),
        falling back to the AP dialog override when set.
        """
        from app.core.config import AppConfig
        from app.providers.tts_factory import (
            normalize_tts_provider_name,
            provider_output_extension,
        )

        prepared_script = self._prepare_narration_script_for_voice(job, script, duration=duration)
        script.clear()
        script.update(prepared_script)
        narration_text = (
            script.get("script")
            or script.get("hook")
            or job.config.get("caption")
            or job.config.get("topic")
            or ""
        ).strip()
        narration_text = self._ensure_spoken_headline(script, narration_text)
        if not narration_text:
            raise RuntimeError("TTS khong co noi dung narration de tao voice.")

        try:
            cfg = AppConfig.load()
        except Exception:
            cfg = None

        # Voice: prefer Studio settings (studio.voice.voice) — same source the
        # Studio settings panel reads from. Fall back to the AP dialog override.
        try:
            from app.services.auto_publish.studio_settings_reader import (
                load_studio_settings,
            )

            studio_settings = load_studio_settings()
        except Exception:
            studio_settings = {}
        studio_voice = str(studio_settings.get("studio.voice.voice") or "").strip()
        studio_provider = normalize_tts_provider_name(
            str(studio_settings.get("studio.voice.provider") or "").strip()
        )

        settings = self._load_settings()
        video_cfg = settings.video or {}
        inherit_video = bool(video_cfg.get("inherit_from_studio"))
        custom_voice = str(video_cfg.get("voice") or "").strip()
        custom_provider = normalize_tts_provider_name(
            str(
                video_cfg.get("voice_provider")
                or video_cfg.get("tts_provider")
                or video_cfg.get("provider")
                or ""
            ).strip()
        )
        voice = (studio_voice if inherit_video else custom_voice).strip()
        if not voice:
            voice = studio_voice.strip()
        provider_hint = (studio_provider if inherit_video else custom_provider).strip()
        if not provider_hint:
            provider_hint = studio_provider
        speed_pct = select_voice_speed_percent(
            voice,
            video_cfg.get("voice_speed"),
        )
        pitch_semi = video_cfg.get("voice_pitch")
        volume = video_cfg.get("voice_volume")

        # Pick the actual TTS engine. A provider-prefixed voice id
        # (``omnivoice:clone:*``, ``nghitts:*``...) is an explicit per-voice
        # route and must override the global Settings provider.
        prefixed_provider = self._provider_from_voice_id(voice)
        provider_code = prefixed_provider or provider_hint or normalize_tts_provider_name(
            getattr(cfg, "tts_provider", None) or ""
        )
        if provider_code == "omnivoice" and not prefixed_provider:
            voice = "omnivoice:auto"
            prefixed_provider = "omnivoice"
        nghitts_on = bool(getattr(cfg, "nghitts_enabled", False)) or bool(
            getattr(getattr(cfg, "tts", None), "nghitts_enabled", False)
        )
        if not prefixed_provider and (nghitts_on or provider_code in {"nghitts", "melo"}):
            # Both NGHI-TTS and Melo route to the offline Piper engine here so
            # the AP pipeline never depends on the unavailable melo.api module.
            provider_code = "piper"
        if not provider_code:
            provider_code = "piper"

        try:
            provider = self._build_tts_provider(provider_code, cfg)
        except Exception as exc:
            logger.exception("TTS provider init failed")
            raise RuntimeError(f"TTS provider init failed: {exc}") from exc
        if provider is None:
            raise RuntimeError(f"TTS provider '{provider_code}' not buildable in this env.")

        # For Piper, ``voice`` must be the absolute path to the .onnx model.
        # Studio writes a stem (e.g. "banmai") into studio.voice.voice, so we
        # resolve it against the same auto-detect roots Studio uses.
        if provider_code == "piper":
            resolved_model = self._resolve_piper_model_path(voice)
            if resolved_model is None:
                raise RuntimeError(
                    f"TTS: no Piper model found for voice='{voice or '(default)'}'."
                )
            voice = str(resolved_model)

        tts_text = self._normalize_narration_for_tts(narration_text)
        emotion_profile = ""
        if provider_code == "omnivoice":
            voice, tts_text, emotion_profile, emotion_segments = self._prepare_omnivoice_narration(
                job=job,
                script=script,
                studio_settings=studio_settings,
                video_cfg=video_cfg,
                voice=voice,
                tts_text=tts_text,
                narration_text=narration_text,
            )
        else:
            emotion_segments = ()
            if provider_code in {"piper", "nghitts", "edge"}:
                tts_text = build_pause_aware_text(tts_text)

        ext = provider_output_extension(provider_code)
        audio_path = output_dir / f"{job.id}_narration.{ext}"
        synth_kwargs: dict[str, Any] = {"output_path": str(audio_path)}
        if voice:
            synth_kwargs["voice"] = voice
        if isinstance(pitch_semi, (int, float)) and pitch_semi:
            sign = "+" if pitch_semi >= 0 else ""
            synth_kwargs["pitch"] = f"{sign}{int(pitch_semi)}Hz"
        if isinstance(volume, (int, float)) and volume:
            synth_kwargs["volume"] = float(volume)
        if provider_code == "omnivoice" and emotion_segments:
            synth_kwargs["emotion_segments"] = emotion_segments
        if provider_code == "omnivoice" and cancel_event is not None:
            synth_kwargs["cancel_event"] = cancel_event
        is_auto_publish = bool(job.config.get("auto_publish"))
        if provider_code == "omnivoice" and is_auto_publish:
            synth_kwargs["normalize_chunk_pace"] = True
        if is_auto_publish:
            require_asr = provider_code == "omnivoice"
        else:
            require_asr = self._coerce_bool(
                video_cfg.get("voice_quality_require_asr"),
                False,
            )
        attempt_limit = 3
        current_speed = int(speed_pct)
        # OmniVoice should honor the requested 1.3x target even when a legacy
        # settings file still contains the old 100% default.
        if provider_code == "omnivoice" and current_speed == 100:
            current_speed = 130
        minimum_word_budget, _maximum_word_budget = narration_word_range(duration)
        attempt_history: list[dict[str, Any]] = []

        for attempt in range(1, attempt_limit + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Pipeline stopped by user")
            audio_path.unlink(missing_ok=True)
            attempt_kwargs = dict(synth_kwargs)
            delta = current_speed - 100
            attempt_kwargs["rate"] = f"{delta:+d}%"
            if provider_code == "omnivoice":
                # Change the audio.cpp seed on each quality retry so a cached
                # bad take cannot be returned verbatim.
                attempt_kwargs["quality_attempt"] = attempt - 1
                if current_speed <= 60:
                    # At the slowest retry speed, per-chunk normalization can
                    # speed already-slow chunks back up and defeat the global
                    # pace correction for expanded Vietnamese text.
                    attempt_kwargs["normalize_chunk_pace"] = False
            logger.info(
                "TTS: provider=%s voice=%s emotion=%s segments=%d rate=%s pitch=%s attempt=%d/%d",
                provider_code,
                voice or "(default)",
                emotion_profile or "(none)",
                len(emotion_segments or ()),
                attempt_kwargs["rate"],
                attempt_kwargs.get("pitch", "+0Hz"),
                attempt,
                attempt_limit,
            )
            try:
                if provider_code in _LOCAL_TTS_PROVIDERS:
                    tts_gate, tts_limit = _local_tts_gate()
                    acquired = tts_gate.acquire(blocking=False)
                    if not acquired:
                        logger.info(
                            "TTS: waiting for local provider slot provider=%s voice=%s max=%d",
                            provider_code,
                            voice or "(default)",
                            tts_limit,
                        )
                        tts_gate.acquire()
                    try:
                        if cancel_event is not None and cancel_event.is_set():
                            raise OperationCancelledError("Pipeline stopped by user")
                        provider.synthesize(tts_text, **attempt_kwargs)
                    finally:
                        tts_gate.release()
                else:
                    provider.synthesize(tts_text, **attempt_kwargs)
            except OperationCancelledError:
                raise
            except Exception as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise OperationCancelledError("Pipeline stopped by user")
                audio_path.unlink(missing_ok=True)
                logger.exception("TTS synthesize failed")
                raise RuntimeError(f"TTS synthesize failed: {exc}") from exc

            if provider_code == "omnivoice" and not attempt_kwargs.get(
                "normalize_chunk_pace"
            ):
                quality_started = time.perf_counter()
                self._compact_omnivoice_silence(audio_path, cfg)
                logger.info(
                    "Auto Publish: OmniVoice silence compaction elapsed=%.2fs output=%s",
                    time.perf_counter() - quality_started,
                    audio_path,
                )
            if not normalize_audio_file(
                audio_path,
                ffmpeg_path=self._ffmpeg_binary_from_config(cfg),
            ):
                logger.warning(
                    "Auto Publish: narration loudness normalization skipped for %s",
                    audio_path,
                )

            voice_duration = self._ensure_narration_audio(audio_path)
            # Pace must reflect expanded abbreviations, dates, and names actually sent to TTS.
            pace = evaluate_voice_pace(tts_text, duration_seconds=voice_duration)
            continuity = (
                evaluate_audio_continuity(
                    audio_path,
                    duration_seconds=voice_duration,
                    ffmpeg_path=self._ffmpeg_binary_from_config(cfg),
                )
                if provider_code == "omnivoice"
                else None
            )
            asr_started = time.perf_counter()
            transcript = transcribe_local_audio(audio_path) if require_asr else None
            if require_asr:
                logger.info(
                    "Auto Publish: narration ASR elapsed=%.2fs available=%s output=%s",
                    time.perf_counter() - asr_started,
                    transcript is not None,
                    audio_path,
                )
            comparison = (
                compare_voice_transcript(
                    tts_text,
                    transcript,
                    critical_text=narration_text,
                )
                if transcript
                else None
            )
            asr_accepted = bool(comparison and comparison.accepted)
            asr_soft_accepted = bool(
                is_auto_publish
                and provider_code == "omnivoice"
                and is_usable_auto_publish_transcript(comparison)
            )
            asr_unavailable_nonblocking = bool(
                is_auto_publish
                and provider_code == "omnivoice"
                and require_asr
                and transcript is None
            )
            asr_ok = (
                (asr_accepted or asr_soft_accepted)
                if require_asr and transcript is not None
                else (not require_asr or asr_unavailable_nonblocking)
            )
            continuity_ok = continuity.accepted if continuity is not None else True
            short_omnivoice_script = bool(
                provider_code == "omnivoice"
                and pace.word_count < minimum_word_budget
            )
            pace_enforced = False # DISABLED BY USER REQUEST (ALWAYS KEEP 1.00x)
            pace_ok = pace.accepted if pace_enforced else True
            accepted = pace_ok and continuity_ok and asr_ok
            reasons: list[str] = []
            warnings: list[str] = []
            if pace_enforced:
                reasons.extend(pace.reasons)
            elif pace.reasons:
                warnings.extend(pace.reasons)
            if continuity is not None:
                reasons.extend(continuity.reasons)
            if require_asr and transcript is None:
                if asr_unavailable_nonblocking:
                    warnings.append("asr_unavailable")
                    logger.warning(
                        "Auto Publish: narration ASR unavailable; continuing with "
                        "OmniVoice pace/continuity diagnostics output=%s",
                        audio_path,
                    )
                else:
                    reasons.append("asr_unavailable")
            elif comparison is not None and not comparison.accepted:
                asr_reason = "asr_repetition" if comparison.repeated_phrases else "asr_mismatch"
                if asr_soft_accepted:
                    warnings.append(asr_reason)
                    logger.warning(
                        "Auto Publish: keeping usable noisy OmniVoice ASR result "
                        "similarity=%.3f warnings=%s output=%s",
                        comparison.similarity,
                        asr_reason,
                        audio_path,
                    )
                else:
                    reasons.append(asr_reason)
            attempt_history.append(
                {
                    "attempt": attempt,
                    "speed_percent": current_speed,
                    "duration_seconds": round(voice_duration, 3),
                    "wpm": pace.wpm,
                    "reasons": reasons,
                    "warnings": warnings,
                    "pace_reasons": list(pace.reasons),
                    "continuity_reasons": list(continuity.reasons) if continuity else [],
                    "asr_similarity": comparison.similarity if comparison else None,
                    "asr_repeated_phrases": (
                        list(comparison.repeated_phrases) if comparison else []
                    ),
                }
            )
            job.config["voice_quality"] = {
                "accepted": accepted,
                "attempts": attempt,
                "duration_seconds": round(pace.duration_seconds, 3),
                "word_count": pace.word_count,
                "wpm": pace.wpm,
                "pace_accepted": pace.accepted,
                "pace_reasons": list(pace.reasons),
                "pace_enforced": pace_enforced,
                "speed_percent": current_speed,
                "loudness_target_lufs": -15,
                "true_peak_target_dbtp": -4,
                "continuity_accepted": continuity.accepted if continuity else None,
                "silence_events": continuity.silence_events if continuity else None,
                "silence_density": continuity.silence_density if continuity else None,
                "opening_silence_events": (
                    continuity.opening_silence_events if continuity else None
                ),
                "max_volume_db": continuity.max_volume_db if continuity else None,
                "continuity_reasons": list(continuity.reasons) if continuity else [],
                "asr_required": require_asr,
                "asr_available": transcript is not None,
                "asr_enforced": bool(require_asr and transcript is not None),
                "asr_accepted": asr_accepted if transcript is not None else None,
                "asr_soft_accepted": asr_soft_accepted if transcript is not None else None,
                "asr_similarity": comparison.similarity if comparison else None,
                "asr_missing_final_sentence": (
                    comparison.missing_final_sentence if comparison else None
                ),
                "asr_critical_mismatches": (
                    list(comparison.critical_mismatches) if comparison else []
                ),
                "asr_repeated_phrases": (
                    list(comparison.repeated_phrases) if comparison else []
                ),
                "asr_transcript": str(transcript or "")[:1200],
                "warnings": warnings,
                "history": attempt_history,
            }
            job.config["original_narration_script"] = narration_text
            job.config["normalized_spoken_script"] = tts_text
            self.store.update(job)
            if accepted:
                logger.info(
                    "Narration accepted: %s (%.1f KB, %.2fs, %.1f WPM, attempt %d)",
                    audio_path,
                    audio_path.stat().st_size / 1024,
                    voice_duration,
                    pace.wpm,
                    attempt,
                )
                return audio_path

            if attempt < attempt_limit:
                logger.warning(
                    "Narration quality retry: job=%s reasons=%s speed=%s%%",
                    job.id,
                    ",".join(reasons) or "unknown",
                    current_speed,
                )

                if False: # DISABLED BY USER REQUEST\n                    pass\n                elif False:
                    new_speed = max(
                        85,
                        min(160, int(round(current_speed * 190.0 / pace.wpm))),
                    )
                    if new_speed == current_speed:
                        logger.info(f"Pace clamp reached ({current_speed}%), bypassing further pace retries.")
                        pace_enforced = False
                    current_speed = new_speed
                elif current_speed < 130 and provider_code == "omnivoice":
                    current_speed = 130

        if (
            audio_path.exists()
            and not require_asr
            and (continuity is None or continuity.accepted)
        ):
            logger.warning(
                "Narration kept after pace retries: job=%s wpm=%s reasons=%s",
                job.id,
                job.config.get("voice_quality", {}).get("wpm"),
                ",".join(job.config.get("voice_quality", {}).get("pace_reasons", [])),
            )
            return audio_path

        audio_path.unlink(missing_ok=True)
        final_reasons = attempt_history[-1]["reasons"] if attempt_history else ["unknown"]
        raise RuntimeError(
            "TTS voice quality gate failed after 3 attempts: " + ", ".join(final_reasons)
        )

    def _prepare_narration_script_for_voice(
        self,
        job: AutoPublishJob,
        script: dict[str, Any],
        *,
        duration: int,
    ) -> dict[str, Any]:
        """Repair incomplete narration from article context before TTS."""
        del duration
        cleaned = sanitize_script_payload(
            script,
            fallback_title=str(script.get("title") or job.config.get("topic") or ""),
            fallback_body=str(job.config.get("caption") or job.config.get("topic") or ""),
        )
        article = job.config.get("article")
        if isinstance(article, dict):
            author_credit = self._article_author_credit(article)
            if author_credit:
                for key in ("hook", "script"):
                    cleaned[key] = re.sub(
                        rf"\s+{re.escape(author_credit)}(?=[.!?,]|$)",
                        "",
                        str(cleaned.get(key) or ""),
                        flags=re.IGNORECASE,
                    )
        narration = str(cleaned.get("script") or "")
        if (
            isinstance(article, dict)
            and article
            and _complete_narration_sentence_count(narration) < 4
        ):
            context = sanitize_article_text_for_script(
                title=str(article.get("title") or ""),
                summary=str(article.get("summary") or ""),
                body=str(article.get("body") or ""),
                content=str(article.get("content") or ""),
            )
            current_parts = [
                part.strip()
                for part in re.split(r"(?<=[.!?])\s+", narration)
                if part.strip()
            ]
            closing = current_parts.pop() if current_parts and current_parts[-1].endswith("?") else ""
            seen = {normalize_article_title_key(part) for part in current_parts}
            for sentence in re.split(r"(?<=[.!?])\s+", context):
                sentence = sentence.strip()
                key = normalize_article_title_key(sentence)
                if not sentence or not key or key in seen:
                    continue
                current_parts.append(sentence)
                seen.add(key)
                candidate = " ".join([*current_parts, closing] if closing else current_parts)
                if _complete_narration_sentence_count(candidate) >= 4:
                    break
            if closing:
                current_parts.append(closing)
            cleaned["script"] = " ".join(current_parts)
        if isinstance(article, dict):
            author_credit = self._article_author_credit(article)
            if author_credit:
                cleaned["script"] = re.sub(
                    rf"\s+{re.escape(author_credit)}(?=[.!?,]|$)",
                    "",
                    str(cleaned.get("script") or ""),
                    flags=re.IGNORECASE,
                )
        return sanitize_script_payload(
            cleaned,
            fallback_title=str(cleaned.get("title") or job.config.get("topic") or ""),
            fallback_body=str(job.config.get("caption") or job.config.get("topic") or ""),
        )

    @staticmethod
    def _article_author_credit(article: dict[str, Any]) -> str:
        """Return a short trailing article byline when one is present."""
        body_lines = [line.strip(" .,:;-") for line in str(article.get("body") or "").splitlines() if line.strip()]
        if not body_lines:
            return ""
        candidate = body_lines[-1]
        words = re.findall(r"[A-Za-zÀ-ỹĐđ]+", candidate, flags=re.UNICODE)
        if not 1 <= len(words) <= 4:
            return ""
        if not all(word[:1].isupper() for word in words):
            return ""
        return candidate

    @staticmethod
    def _ensure_spoken_headline(script: dict[str, Any], narration: str) -> str:
        """Ensure TTS starts with the same headline shown on the opening card."""
        body = str(narration or "").strip()
        headline = str(
            script.get("spoken_headline") or script.get("title") or ""
        ).strip()
        if not headline:
            return body
        headline_key = normalize_article_title_key(headline)
        body_key = normalize_article_title_key(body)
        if body_key == headline_key or body_key.startswith(f"{headline_key} "):
            return body
        spoken_headline = headline if headline[-1:] in ".!?" else f"{headline}."
        return f"{spoken_headline} {body}".strip()

    @staticmethod
    def _normalize_narration_for_tts(text: str) -> str:
        """Expand Vietnamese news text before TTS reads it aloud.

        Auto Publish can receive raw article/script text with dense news
        abbreviations (TPHCM, UBND, AI, API, TikTok...). Video Studio already
        normalizes that text before synthesis; Auto Publish must do the same
        so generated videos do not read abbreviations letter-by-letter or with
        an English voice guess.
        """
        source = str(text or "").strip()
        if not source:
            return ""
        source = AutoPublishPipeline._polish_news_tts_terms(source)
        local_normalized = normalize_vietnamese(source)
        normalized = normalize_with_vietnormalizer(local_normalized)
        normalized = AutoPublishPipeline._polish_news_tts_terms(normalized or local_normalized)
        return AutoPublishPipeline._dedupe_tts_repetition(normalized)

    @staticmethod
    def _polish_news_tts_terms(text: str) -> str:
        """Rewrite common news terms that local TTS often pronounces poorly."""
        cleaned = str(text or "")
        if not cleaned:
            return ""
        cleaned = re.sub(
            r"\b(0?[1-9]|1[0-2])\s*[-/]\s*((?:19|20)\d{2})\b",
            r"tháng \1 năm \2",
            cleaned,
        )
        cleaned = re.sub(r"(?<!\w)SN\s+(?=\d{4}\b)", "sinh năm ", cleaned, flags=re.IGNORECASE)
        cleaned = AutoPublishPipeline._normalize_privacy_initials_for_tts(cleaned)
        cleaned = re.sub(
            r"(?<!\w)M(\d{3})(?!\w)",
            lambda match: "M " + " ".join(
                AutoPublishPipeline._number_to_vietnamese(int(digit)) for digit in match.group(1)
            ),
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = AutoPublishPipeline._expand_measurement_ranges_for_tts(cleaned)
        replacements: tuple[tuple[str, str], ...] = (
            (r"\bWorld\s+Cup\b", "cúp thế giới"),
            (r"\bgoắt\s+cắp\b", "cúp thế giới"),
            (r"\bquát\s+cáp\b", "cúp thế giới"),
            (r"\bgóp\s+cáp\b", "cúp thế giới"),
            (r"\bMorocco\b", "Ma Rốc"),
            (r"\bma[-\s]?rốc\b", "Ma Rốc"),
            (r"\bCape\s+Verde\b", "Cáp Ve"),
            (r"\bkếp\s+véc[-\s]?đê\b", "Cáp Ve"),
            (r"\bĐông\s+Bắc\s+Bộ\b", "khu vực Đông Bắc"),
            (r"\bBắc\s+Bộ\b", "miền Bắc"),
            (r"\bmưa\s+dông\b", "mưa giông"),
            (r"\bcục\s+bộ\b", "một số nơi"),
            (r"\brà\s+soát\b", "kiểm tra, rà soát"),
            (r"\bchính\s+chủ\b", "đúng chủ sở hữu"),
            (r"\btrú\s+tại\b", "cư trú tại"),
            (r"\bsinh\s+năm\b", "sinh vào năm"),
            (r"\bRupiah\b", "ru pi a"),
            (r"\bUNESCO\b", "u nét cô"),
            (r"\bACV\b", "a cê vê"),
        )
        for pattern, replacement in replacements:
            cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"(?<![A-Za-zÀ-ỹ])AI(?![A-Za-zÀ-ỹ])", "ây ai", cleaned)
        cleaned = AutoPublishPipeline._restore_tts_unit_terms(cleaned)
        return re.sub(r"\s{2,}", " ", cleaned).strip()

    @staticmethod
    def _normalize_privacy_initials_for_tts(text: str) -> str:
        """Replace dotted privacy initials with a safe pronounceable reference."""
        pattern = re.compile(
            r"\b(anh|chị|ông|bà)\s+((?:[A-ZĐ]\.){2,}[A-ZĐ]?\.?)",
            re.IGNORECASE,
        )

        def labeled(match: re.Match[str]) -> str:
            letters = re.findall(r"[A-ZĐ]", match.group(2), flags=re.IGNORECASE)
            return f"{match.group(1)} {letters[-1]}" if letters else match.group(1)

        cleaned = pattern.sub(labeled, str(text or ""))
        return re.sub(
            r"(?<!\w)(?:[A-ZĐ]\.){2,}[A-ZĐ]?\.?(?!\w)",
            "nạn nhân",
            cleaned,
            flags=re.IGNORECASE,
        )

    @staticmethod
    def _expand_measurement_ranges_for_tts(text: str) -> str:
        """Read compact ranges like ``20-40 mm`` as clear spoken Vietnamese."""
        unit_names = {
            "mm": "mi-li-mét",
            "cm": "xen-ti-mét",
            "m": "mét",
            "km": "ki-lô-mét",
            "kg": "ki-lô-gam",
            "%": "phần trăm",
        }
        unit_pattern = "|".join(re.escape(unit) for unit in sorted(unit_names, key=len, reverse=True))
        number_pattern = r"\d{1,3}(?:[.,]\d{3})+|\d+"
        pattern = re.compile(
            rf"(?<!\w)({number_pattern})\s*(?:-|–|—|đến)\s*({number_pattern})\s*({unit_pattern})(?!\w)",
            flags=re.IGNORECASE,
        )

        def replace(match: re.Match[str]) -> str:
            start = AutoPublishPipeline._parse_compact_number(match.group(1))
            end = AutoPublishPipeline._parse_compact_number(match.group(2))
            unit = unit_names.get(match.group(3).casefold(), match.group(3))
            if start is None or end is None:
                return match.group(0)
            return (
                f"{AutoPublishPipeline._number_to_vietnamese(start)} đến "
                f"{AutoPublishPipeline._number_to_vietnamese(end)} {unit}"
            )

        return pattern.sub(replace, str(text or ""))

    @staticmethod
    def _restore_tts_unit_terms(text: str) -> str:
        cleaned = str(text or "")
        unit_fixes = (
            (r"\bmi\s+li\s+mét\b", "mi-li-mét"),
            (r"\bxen\s+ti\s+mét\b", "xen-ti-mét"),
            (r"\bki\s+lô\s+mét\b", "ki-lô-mét"),
            (r"\bki\s+lô\s+gam\b", "ki-lô-gam"),
        )
        for pattern, replacement in unit_fixes:
            cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
        return cleaned

    @staticmethod
    def _parse_compact_number(value: str) -> int | None:
        digits = re.sub(r"[.,]", "", str(value or ""))
        if not digits.isdigit():
            return None
        return int(digits)

    @staticmethod
    def _number_to_vietnamese(value: int) -> str:
        if value < 0:
            return "âm " + AutoPublishPipeline._number_to_vietnamese(abs(value))
        if value == 0:
            return "không"
        if value >= 1_000_000:
            millions, rest = divmod(value, 1_000_000)
            spoken = AutoPublishPipeline._number_to_vietnamese(millions) + " triệu"
            return spoken if rest == 0 else spoken + " " + AutoPublishPipeline._number_to_vietnamese(rest)
        if value >= 1000:
            thousands, rest = divmod(value, 1000)
            spoken = AutoPublishPipeline._number_to_vietnamese(thousands) + " nghìn"
            return spoken if rest == 0 else spoken + " " + AutoPublishPipeline._number_to_vietnamese(rest)
        if value >= 100:
            hundreds, rest = divmod(value, 100)
            spoken = AutoPublishPipeline._number_to_vietnamese(hundreds) + " trăm"
            if rest == 0:
                return spoken
            if rest < 10:
                return spoken + " linh " + AutoPublishPipeline._number_to_vietnamese(rest)
            return spoken + " " + AutoPublishPipeline._number_to_vietnamese(rest)
        if value >= 10:
            tens, ones = divmod(value, 10)
            if tens == 1:
                if ones == 0:
                    return "mười"
                if ones == 5:
                    return "mười lăm"
                return "mười " + AutoPublishPipeline._number_to_vietnamese(ones)
            spoken = AutoPublishPipeline._number_to_vietnamese(tens) + " mươi"
            if ones == 0:
                return spoken
            if ones == 1:
                return spoken + " mốt"
            if ones == 5:
                return spoken + " lăm"
            return spoken + " " + AutoPublishPipeline._number_to_vietnamese(ones)
        return (
            "không",
            "một",
            "hai",
            "ba",
            "bốn",
            "năm",
            "sáu",
            "bảy",
            "tám",
            "chín",
        )[value]

    @staticmethod
    def _dedupe_tts_repetition(text: str) -> str:
        """Remove accidental adjacent repeated words/phrases before synthesis."""
        cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
        if not cleaned:
            return ""
        phrase = r"([^\W_]+(?:\s+[^\W_]+){0,3})"
        multi_word_phrase = r"([^\W_]+(?:\s+[^\W_]+){1,3})"
        previous = None
        while previous != cleaned:
            previous = cleaned
            cleaned = re.sub(
                rf"(?<!\w)\b{phrase}\b\s*[,;:]\s*\b\1\b(?!\w)",
                r"\1",
                cleaned,
                flags=re.IGNORECASE | re.UNICODE,
            )
            cleaned = re.sub(
                rf"(?<!\w)\b{multi_word_phrase}\b\s+\b\1\b(?!\w)",
                r"\1",
                cleaned,
                flags=re.IGNORECASE | re.UNICODE,
            )
            cleaned = re.sub(
                r"(?<!\w)\b(\d+(?:\s+\d+){0,2})\b\s+\b\1\b(?!\w)",
                r"\1",
                cleaned,
                flags=re.IGNORECASE | re.UNICODE,
            )
            cleaned = re.sub(
                r"(?<!\w)\b([^\W_]+)\b\s+\b\1\b(?!\w)",
                AutoPublishPipeline._collapse_repeated_tts_word_match,
                cleaned,
                flags=re.IGNORECASE | re.UNICODE,
            )
        return re.sub(r"\s{2,}", " ", cleaned).strip()

    @staticmethod
    def _collapse_repeated_tts_word_match(match: re.Match[str]) -> str:
        word = match.group(1)
        if word.casefold() in _REPEATED_TTS_WORD_EXCEPTIONS:
            return match.group(0)
        return word

    def _prepare_omnivoice_narration(
        self,
        *,
        job: AutoPublishJob,
        script: dict[str, str],
        studio_settings: dict[str, Any],
        video_cfg: dict[str, Any],
        voice: str,
        tts_text: str,
        narration_text: str,
    ) -> tuple[str, str, str, tuple[dict[str, str], ...]]:
        """Apply OmniVoice-specific emotion and pacing without forcing pauses."""
        profile = ""
        segments: tuple[dict[str, str], ...] = ()
        if self._auto_publish_voice_emotion_enabled(studio_settings, video_cfg):
            profile, segments = self._plan_auto_publish_voice_emotion(
                job=job,
                script=script,
                studio_settings=studio_settings,
                video_cfg=video_cfg,
                voice=voice,
                tts_text=tts_text,
                narration_text=narration_text,
            )
            voice = self._voice_with_emotion(voice, profile)
        return voice, self._smooth_omnivoice_narration(tts_text), profile, segments

    def _plan_auto_publish_voice_emotion(
        self,
        *,
        job: AutoPublishJob,
        script: dict[str, str],
        studio_settings: dict[str, Any],
        video_cfg: dict[str, Any],
        voice: str,
        tts_text: str,
        narration_text: str,
    ) -> tuple[str, tuple[dict[str, str], ...]]:
        """Choose an emotion profile for Auto Publish narration."""
        article = job.config.get("article") if isinstance(job.config, dict) else None
        article = article if isinstance(article, dict) else {}
        title = str(
            script.get("title")
            or article.get("title")
            or job.config.get("topic")
            or ""
        )
        category = str(
            article.get("category_label")
            or article.get("category")
            or job.config.get("source_category")
            or job.config.get("category")
            or ""
        )
        requested_profile = str(
            studio_settings.get("studio.script.voice_emotion_profile")
            or video_cfg.get("voice_emotion_profile")
            or "auto"
        )
        try:
            import asyncio

            from app_newsflow_legacy.services.voice_emotion import (
                VoiceEmotionInput,
                VoiceEmotionPlanner,
            )

            inputs = VoiceEmotionInput(
                title=title,
                category=category,
                narration=narration_text,
                tts_text=tts_text,
                requested_voice_id=voice,
                profile=requested_profile,
                enabled=True,
            )
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                ai_provider = self._voice_emotion_ai_provider()
                plan = asyncio.run(VoiceEmotionPlanner(ai_provider).plan(inputs))
                logger.info(
                    "Auto Publish: AI voice emotion profile=%s voice=%s reason=%s",
                    plan.profile,
                    voice,
                    plan.rationale or plan.fallback_reason or "",
                )
                if self._auto_publish_voice_emotion_segments_enabled(studio_settings, video_cfg):
                    return plan.profile, self._voice_emotion_segments_payload(plan)
                return plan.profile, ()
        except Exception as exc:
            logger.warning("Auto Publish: voice emotion planning failed: %s", exc)
        profile = self._fallback_auto_publish_emotion_profile(
            title=title,
            category=category,
            text=narration_text or tts_text,
            requested_profile=requested_profile,
        )
        return profile, ()

    @staticmethod
    def _voice_emotion_segments_payload(plan: Any) -> tuple[dict[str, str], ...]:
        payload: list[dict[str, str]] = []
        for segment in getattr(plan, "segments", ()) or ():
            text = str(getattr(segment, "text", "") or "").strip()
            profile = str(getattr(segment, "profile", "") or "").strip().lower()
            if not text or not profile or profile in {"auto", "neutral"}:
                continue
            payload.append({"text": text, "emotion": profile})
        return tuple(payload)

    def _voice_emotion_ai_provider(self) -> Any | None:
        provider = getattr(self, "_ai_provider", None)
        if provider is None:
            return None
        if hasattr(provider, "complete_json"):
            return provider
        if hasattr(provider, "generate"):
            return _GenerateJsonCompleter(provider)
        return None

    @staticmethod
    def _auto_publish_voice_emotion_enabled(
        studio_settings: dict[str, Any],
        video_cfg: dict[str, Any],
    ) -> bool:
        if "studio.script.voice_emotion_ai" in studio_settings:
            return AutoPublishPipeline._coerce_bool(
                studio_settings.get("studio.script.voice_emotion_ai"),
                False,
            )
        if "voice_emotion_ai" in video_cfg:
            return AutoPublishPipeline._coerce_bool(video_cfg.get("voice_emotion_ai"), False)
        return False

    @staticmethod
    def _auto_publish_voice_emotion_segments_enabled(
        studio_settings: dict[str, Any],
        video_cfg: dict[str, Any],
    ) -> bool:
        """Keep OmniVoice on one continuous take unless segment rendering is explicit."""
        if "studio.script.voice_emotion_segments" in studio_settings:
            return AutoPublishPipeline._coerce_bool(
                studio_settings.get("studio.script.voice_emotion_segments"),
                False,
            )
        if "voice_emotion_segments" in video_cfg:
            return AutoPublishPipeline._coerce_bool(
                video_cfg.get("voice_emotion_segments"),
                False,
            )
        env_value = os.getenv("AUTO_PUBLISH_OMNIVOICE_EMOTION_SEGMENTS", "").strip()
        if env_value:
            return AutoPublishPipeline._coerce_bool(env_value, False)
        return False

    @staticmethod
    def _coerce_bool(value: object, default: bool) -> bool:
        if value is None:
            return default
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off", "hidden"}
        return bool(value)

    @staticmethod
    def _voice_with_emotion(voice: str, profile: str) -> str:
        raw = str(voice or "").strip()
        emotion = str(profile or "").strip().lower()
        if not raw or not emotion or emotion in {"auto", "neutral"} or "|emotion=" in raw:
            return raw
        return f"{raw}|emotion={emotion}"

    @staticmethod
    def _smooth_omnivoice_narration(text: str) -> str:
        """Remove hard pause markup that makes OmniVoice sound interrupted."""
        smooth = str(text or "").strip()
        if not smooth:
            return ""
        smooth = smooth.replace("\u2026", ",")
        smooth = re.sub(r"\.{3,}", ",", smooth)
        smooth = re.sub(r"(?m)^\s*[-*\u2022]\s*", "", smooth)
        smooth = re.sub(r"[\r\n]+", " ", smooth)
        smooth = re.sub(r"\s*;\s*", ", ", smooth)
        smooth = re.sub(r"\s+([,.:!?])", r"\1", smooth)
        smooth = re.sub(r"([,])\s*([,.!?])+", r"\1", smooth)
        smooth = re.sub(r"([.!?]){2,}", r"\1", smooth)
        smooth = re.sub(r",\s*,+", ", ", smooth)
        smooth = re.sub(r"\s{2,}", " ", smooth)
        return smooth.strip(" ,")

    @staticmethod
    def _compact_omnivoice_silence(audio_path: Path, cfg: Any | None) -> None:
        """Shorten long internal pauses produced by OmniVoice."""
        if not audio_path.exists() or audio_path.stat().st_size < 128:
            return
        ffmpeg = AutoPublishPipeline._ffmpeg_binary_from_config(cfg)
        compact_path = audio_path.with_name(
            f"{audio_path.stem}.compact{audio_path.suffix}"
        )
        before_size = audio_path.stat().st_size
        before_duration = AutoPublishPipeline._probe_audio_duration(audio_path)
        filter_chain = (
            "silenceremove="
            "start_periods=1:"
            "start_duration=0.04:"
            "start_threshold=-35dB:"
            "start_silence=0.03:"
            "stop_periods=-1:"
            "stop_duration=0.18:"
            "stop_threshold=-35dB:"
            "stop_silence=0.18,"
            "loudnorm=I=-17:LRA=11:TP=-1.5,"
            "alimiter=limit=0.97"
        )
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(audio_path),
            "-af",
            filter_chain,
            "-c:a",
            "libmp3lame" if audio_path.suffix.lower() == ".mp3" else "aac",
            "-b:a",
            "192k",
            str(compact_path),
        ]
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except Exception as exc:
            logger.warning("Auto Publish: OmniVoice silence compaction skipped: %s", exc)
            return
        if process.returncode != 0 or not compact_path.exists() or compact_path.stat().st_size < 1024:
            logger.warning(
                "Auto Publish: OmniVoice silence compaction failed: %s",
                (process.stderr or process.stdout or "")[-500:],
            )
            if compact_path.exists():
                compact_path.unlink(missing_ok=True)
            return
        compact_size = compact_path.stat().st_size
        compact_duration = AutoPublishPipeline._probe_audio_duration(compact_path)
        if before_duration and before_duration >= 1.0:
            minimum_duration = max(1.0, before_duration * 0.70)
            if compact_duration is None or compact_duration < minimum_duration:
                logger.warning(
                    "Auto Publish: OmniVoice silence compaction skipped because "
                    "duration shrank too much (%.2fs -> %s, min %.2fs)",
                    before_duration,
                    f"{compact_duration:.2f}s" if compact_duration is not None else "unknown",
                    minimum_duration,
                )
                compact_path.unlink(missing_ok=True)
                return
        elif compact_duration is not None and compact_duration < 1.0:
            logger.warning(
                "Auto Publish: OmniVoice silence compaction skipped because output "
                "duration is too short (%.2fs)",
                compact_duration,
            )
            compact_path.unlink(missing_ok=True)
            return
        if compact_size < max(1024, int(before_size * 0.15)):
            logger.warning(
                "Auto Publish: OmniVoice silence compaction skipped because file "
                "size shrank too much (%.1f KB -> %.1f KB)",
                before_size / 1024,
                compact_size / 1024,
            )
            compact_path.unlink(missing_ok=True)
            return
        compact_path.replace(audio_path)
        logger.info(
            "Auto Publish: OmniVoice silence compacted %s (%.1f KB -> %.1f KB, %s -> %s)",
            audio_path,
            before_size / 1024,
            audio_path.stat().st_size / 1024,
            f"{before_duration:.2f}s" if before_duration is not None else "?",
            f"{compact_duration:.2f}s" if compact_duration is not None else "?",
        )

    @staticmethod
    def _ffmpeg_binary_from_config(cfg: Any | None) -> str:
        candidates = [
            getattr(cfg, "ffmpeg_path", None),
            getattr(getattr(cfg, "tts", None), "ffmpeg", None),
            "ffmpeg",
        ]
        for candidate in candidates:
            value = str(candidate or "").strip()
            if not value:
                continue
            if Path(value).exists() or shutil.which(value):
                return value
        return "ffmpeg"

    @staticmethod
    def _fallback_auto_publish_emotion_profile(
        *,
        title: str,
        category: str,
        text: str,
        requested_profile: str,
    ) -> str:
        forced = str(requested_profile or "auto").strip().lower()
        if forced in {"urgent", "warm", "serious", "dramatic", "calm_explainer"}:
            return forced
        raw = f"{title} {category} {text}".casefold()
        normalized = AutoPublishPipeline._strip_vietnamese_accents(raw)
        if any(term in normalized for term in ("khan", "tin nong", "tai nan", "chay", "cap cuu", "cuu ho", "canh bao", "bao so", "lu lut", "lu quet")):
            return "urgent"
        if any(term in normalized for term in ("soc", "bat ngo", "gay sot", "tranh cai", "kich tinh")):
            return "dramatic"
        if any(term in normalized for term in ("chinh tri", "phap luat", "toa", "y te", "kinh te", "quoc hoi")):
            return "serious"
        if any(term in normalized for term in ("doi song", "giao duc", "gia dinh", "tre em", "cong dong", "nhan ai")):
            return "warm"
        return "calm_explainer"

    @staticmethod
    def _strip_vietnamese_accents(text: str) -> str:
        import unicodedata

        decomposed = unicodedata.normalize("NFD", str(text or ""))
        ascii_text = "".join(
            char for char in decomposed if unicodedata.category(char) != "Mn"
        )
        return ascii_text.replace("đ", "d").replace("Đ", "d")

    @staticmethod
    def _build_tts_provider(code: str, cfg: Any | None):
        """Build a TTS provider, with sensible fallbacks for Piper.

        Skips ``make_single_provider`` when the resolved code is ``piper`` so we
        can pass a real model path explicitly (Studio resolves the .onnx file
        from auto-detected dirs; AP must mirror that behaviour).
        """
        from app.providers.tts_factory import make_single_provider

        if code == "piper":
            from app.providers.tts_piper import PiperTtsProvider

            piper_path = str(getattr(cfg, "piper_path", "piper") or "piper")
            return PiperTtsProvider(piper_path, "")
        return make_single_provider(code, config=cfg)

    @staticmethod
    def _provider_from_voice_id(voice: str) -> str:
        """Return an explicit provider prefix embedded in a modern voice id."""
        raw = str(voice or "").strip()
        if ":" not in raw:
            return ""
        prefix = raw.split(":", 1)[0].strip().lower()
        return prefix if prefix in {"edge", "elevenlabs", "fpt", "nghitts", "omnivoice", "piper"} else ""

    @staticmethod
    def _resolve_piper_model_path(voice: str) -> Path | None:
        """Resolve a Piper voice id (or path) to its .onnx file.

        Studio stores ``studio.voice.voice`` as the model stem (``banmai``).
        AP must look in the same directories Studio's bootstrap auto-detects
        so the user's chosen voice resolves to the same file Studio uses.
        """
        candidate = (voice or "").strip()
        if candidate and Path(candidate).is_file():
            return Path(candidate)

        roots = [
            Path("output") / "voices",
            Path("cache") / "voices",
            Path.cwd() / "output" / "voices",
            Path.cwd() / "cache" / "voices",
            Path("models") / "piper",
            Path.home() / ".local" / "share" / "piper",
            Path.home() / "piper",
        ]

        # First pass: stem match (e.g. voice='banmai' -> banmai.onnx).
        if candidate:
            for root in roots:
                if not root.is_dir():
                    continue
                for path in root.rglob("*.onnx"):
                    if path.name.endswith(".onnx.json"):
                        continue
                    if path.stem == candidate and path.with_suffix(".onnx.json").is_file():
                        return path

        # Fallback: any model with a sidecar.
        for root in roots:
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.onnx")):
                if path.name.endswith(".onnx.json"):
                    continue
                if path.with_suffix(".onnx.json").is_file():
                    return path
        return None

    # ------------------------------------------------------------------
    # Schedule helpers
    # ------------------------------------------------------------------

    @classmethod
    def planned_batch_publish_slot_for_config(
        cls,
        config: dict[str, Any],
        schedule_cfg: dict[str, Any],
    ) -> datetime | None:
        """Return a stable planned publish slot for a job config before it exists in DB."""
        if config.get("lazy_batch_id"):
            try:
                if int(config.get("lazy_videos_per_account", 1)) <= 0:
                    return None
            except (TypeError, ValueError):
                pass
        try:
            total = max(
                1,
                int(
                    config.get("lazy_schedule_total")
                    or config.get("lazy_max_jobs")
                    or schedule_cfg.get("lazy_schedule_total")
                    or 1
                ),
            )
        except (TypeError, ValueError):
            total = 1

        try:
            schedule_index = max(
                0,
                int(
                    config.get("lazy_schedule_index")
                    if config.get("lazy_schedule_index") is not None
                    else config.get("entry_offset") or 0
                ),
            )
        except (TypeError, ValueError):
            schedule_index = 0

        is_daily_repeat = bool(config.get("lazy_daily_quota_repeat"))
        if is_daily_repeat:
            day_offset = schedule_index // total
            slot_index = schedule_index % total
            windows = cls._next_publish_windows(schedule_cfg, limit=day_offset + 1)
            if not windows or len(windows) <= day_offset:
                return None
            window_start, window_end = windows[day_offset]
            duration_seconds = max(0.0, (window_end - window_start).total_seconds())
            if total == 1 or duration_seconds <= 0:
                return window_start
            if bool(schedule_cfg.get('shuffle_order', False)):
                fraction = cls._monotonic_random_schedule_fraction(config, total, slot_index)
            else:
                fraction = slot_index / max(total - 1, 1)
            return window_start + timedelta(seconds=duration_seconds * fraction)


        # Keep publish times increasing with the visible job order. Random mode
        # changes the gaps between rows, not the row-to-time ordering.
        slot_index = min(schedule_index, max(total - 1, 0))

        windows = cls._next_publish_windows(schedule_cfg, limit=total)
        if not windows:
            return None

        try:
            interval_seconds = max(
                0,
                int(schedule_cfg.get("publish_interval") or 0) * 60,
            )
        except (TypeError, ValueError):
            interval_seconds = 0

        # Without a minimum interval, preserve the original behavior: spread
        # the complete batch across the next available daily window.
        if interval_seconds <= 0:
            window_start, window_end = windows[0]
            duration_seconds = max(0.0, (window_end - window_start).total_seconds())
            if total == 1 or duration_seconds <= 0:
                return window_start
            if bool(schedule_cfg.get("shuffle_order", False)):
                fraction = cls._monotonic_random_schedule_fraction(config, total, slot_index)
            else:
                fraction = slot_index / max(total - 1, 1)
            return window_start + timedelta(seconds=duration_seconds * fraction)

        # A minimum interval gives each daily window a finite capacity. Fill
        # the remaining part of today first, then continue at start_time on
        # the next allowed day instead of collapsing overflow jobs onto end_time.
        remaining_index = slot_index
        remaining_total = total
        for window_start, window_end in windows:
            duration_seconds = max(0.0, (window_end - window_start).total_seconds())
            capacity = int(duration_seconds // interval_seconds) + 1
            slots_today = min(remaining_total, max(1, capacity))
            if remaining_index < slots_today:
                if slots_today == 1 or duration_seconds <= 0:
                    return window_start
                if bool(schedule_cfg.get("shuffle_order", False)):
                    fraction = cls._monotonic_random_schedule_fraction(
                        config,
                        slots_today,
                        remaining_index,
                    )
                else:
                    fraction = remaining_index / max(slots_today - 1, 1)
                return window_start + timedelta(seconds=duration_seconds * fraction)
            remaining_index -= slots_today
            remaining_total -= slots_today
            if remaining_total <= 0:
                break

        return None

    @staticmethod
    def _has_legacy_shuffled_slot_order(
        config: dict[str, Any] | None,
        schedule_cfg: dict[str, Any],
    ) -> bool:
        """Detect old jobs whose random mode stored a shuffled slot permutation."""
        if not bool(schedule_cfg.get("shuffle_order", False)) or not isinstance(config, dict):
            return False
        slot_order = config.get("lazy_slot_order")
        if not isinstance(slot_order, list):
            return False
        for index, value in enumerate(slot_order):
            try:
                if int(value) != index:
                    return True
            except (TypeError, ValueError):
                return False
        return False
    @staticmethod
    def _monotonic_random_schedule_fraction(
        config: dict[str, Any],
        total: int,
        slot_index: int,
    ) -> float:
        """Return a stable increasing random fraction for one slot in a batch."""
        if total <= 1 or slot_index <= 0:
            return 0.0
        if slot_index >= total - 1:
            return 1.0

        seed = str(
            config.get("lazy_batch_id")
            or config.get("batch_id")
            or config.get("source")
            or "auto-publish"
        )
        rng = random.Random(f"{seed}:{total}:schedule-gaps")
        gaps = [rng.uniform(0.55, 1.45) for _ in range(total - 1)]
        total_gap = sum(gaps)
        if total_gap <= 0:
            return slot_index / max(total - 1, 1)
        return sum(gaps[:slot_index]) / total_gap

    @classmethod
    def _next_publish_window(
        cls,
        schedule_cfg: dict[str, Any],
        now: datetime | None = None,
    ) -> tuple[datetime, datetime] | None:
        """Return the next daily scheduling window that has not fully passed."""
        windows = cls._next_publish_windows(schedule_cfg, now=now, limit=1)
        return windows[0] if windows else None

    @classmethod
    def _next_publish_windows(
        cls,
        schedule_cfg: dict[str, Any],
        now: datetime | None = None,
        *,
        limit: int = 14,
    ) -> list[tuple[datetime, datetime]]:
        """Return upcoming allowed daily windows, clipping today's start to now."""
        current = now or datetime.now()
        start_t = cls._parse_clock(schedule_cfg.get("start_time"), dtime(8, 0))
        end_t = cls._parse_clock(schedule_cfg.get("end_time"), dtime(23, 0))
        raw_weekdays = schedule_cfg.get("weekdays")
        weekdays = cls._parse_weekdays(raw_weekdays)
        if isinstance(raw_weekdays, list) and not weekdays:
            return []
        skip_dates = cls._parse_skip_dates(schedule_cfg.get("skip_dates"))
        start_date = cls._parse_start_date(schedule_cfg.get("start_date"))
        overnight = end_t <= start_t

        windows: list[tuple[datetime, datetime]] = []
        today = max(current.date(), start_date) if start_date else current.date()
        can_include_previous_overnight = (
            overnight
            and today == current.date()
            and (start_date is None or start_date < current.date())
        )
        first_offset = -1 if can_include_previous_overnight else 0
        search_days = max(14, min(3660, max(1, limit) * 7 + 14))
        for offset in range(first_offset, search_days):
            candidate_day = today + timedelta(days=offset)
            if start_date is not None and candidate_day < start_date:
                continue
            if candidate_day.isoformat() in skip_dates:
                continue
            if weekdays and (candidate_day.weekday() + 1) not in weekdays:
                continue

            window_start = datetime.combine(candidate_day, start_t)
            end_day = candidate_day + timedelta(days=1) if overnight else candidate_day
            window_end = datetime.combine(end_day, end_t)

            if window_end <= current:
                continue
            if window_start < current < window_end:
                window_start = current
            windows.append((window_start, window_end))
            if len(windows) >= max(1, limit):
                break

        return windows

    @staticmethod
    def _planned_schedule_time_from_config(config: dict[str, Any]) -> datetime | None:
        raw = config.get("planned_schedule_time") if isinstance(config, dict) else None
        if not raw:
            return None
        if isinstance(raw, datetime):
            return raw
        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            return None
    def _planned_batch_publish_slot(
        self,
        job: AutoPublishJob,
        schedule_cfg: dict[str, Any],
    ) -> datetime | None:
        """Return this job's planned native publish time inside the daily window.

        Large batches are created lazily, so the UI cannot pre-create 380 rows
        just to reserve times. Instead every job carries a stable ``entry_offset``
        plus the batch total. We map that offset to a unique slot in the selected
        start/end window. If shuffle is enabled, ``lazy_slot_order`` decides
        which job gets which slot, keeping spacing even while avoiding a visible
        account pattern.
        """
        config = job.config if isinstance(job.config, dict) else {}
        return self.planned_batch_publish_slot_for_config(config, schedule_cfg)

    def _schedule_slot_respecting_history(
        self,
        job: AutoPublishJob,
        schedule_cfg: dict[str, Any],
        planned_slot: datetime | None,
    ) -> datetime | None:
        """Keep a planned slot unless persisted account history requires a later one."""
        earliest_allowed = self._compute_next_publish_slot(job, schedule_cfg)
        if earliest_allowed is None:
            return planned_slot
        if planned_slot is None or planned_slot < earliest_allowed:
            return earliest_allowed
        return planned_slot

    @staticmethod
    def _future_schedule_time(value: datetime | None) -> datetime | None:
        """Return ``value`` only if it is still in the future.

        Native platform scheduling should never be requested for a past time;
        when a planned slot has already passed, the job uploads publicly now.
        """
        if value is None:
            return None
        now = datetime.now(value.tzinfo) if value.tzinfo else datetime.now()
        if value <= now:
            return None
        return value
    def _compute_next_publish_slot(
        self,
        job: AutoPublishJob,
        schedule_cfg: dict[str, Any],
    ) -> datetime | None:
        """Find the next datetime this job is allowed to publish.

        Honors the dialog's Schedule tab:
        - ``start_time`` / ``end_time`` (HH:mm strings, default 07:00 / 21:00)
          define the daily window.
        - ``weekdays`` (list of 1..7, Monday=1) limits to allowed days.
        - ``skip_dates`` (list of YYYY-MM-DD strings) blacklists holidays.
        - ``publish_interval`` (minutes, per-account) prevents stacking on the
          same account.

        Returns ``None`` if no slot can be found within the next 14 days
        (e.g. user disabled every weekday) — caller should fall back to READY.
        """
        try:
            interval_min = max(0, int(schedule_cfg.get("publish_interval") or 0))
        except (TypeError, ValueError):
            interval_min = 0

        # Earliest moment this job can post: max(now, per-account cooldown).
        earliest = datetime.now()
        cooldown = self._account_cooldown_deadline(job, schedule_cfg)
        if cooldown and cooldown > earliest:
            earliest = cooldown

        # Search upcoming configured windows, including the active tail of an
        # overnight window that started on the previous calendar day.
        for window_start, window_end in self._next_publish_windows(
            schedule_cfg,
            now=earliest,
            limit=14,
        ):
            candidate = window_start
            # Check this candidate doesn't collide with another SCHEDULED job
            # on the same account. If it does, push past that job's
            # scheduled_time + interval.
            while candidate <= window_end:
                collision = self._collision_in_window(job, candidate, interval_min)
                if collision is None:
                    return candidate
                pushed = collision + timedelta(minutes=max(interval_min, 1))
                if pushed > window_end:
                    break
                candidate = pushed

        return None

    def _account_cooldown_deadline(
        self,
        job: AutoPublishJob,
        schedule_cfg: dict[str, Any],
    ) -> datetime | None:
        """Earliest time this job's account is allowed to post next.

        Per-account cooldown means: if the same (platform, account_id) tuple
        posted at T, the next post on THAT account can only happen at
        T + publish_interval. Different accounts on the same platform are
        independent — interval is a per-account throttle, not a global one.
        """
        try:
            interval_min = max(0, int(schedule_cfg.get("publish_interval") or 0))
        except (TypeError, ValueError):
            interval_min = 0
        if interval_min <= 0:
            return None

        targets = self._account_keys(job)
        if not targets:
            return None

        try:
            recent = self.store.get_all(limit=200)
        except Exception:
            logger.exception("cooldown: failed to scan recent jobs")
            return None

        latest: datetime | None = None
        for prior in recent:
            if prior.id == job.id:
                continue
            if prior.status not in {JobStatus.POSTED, JobStatus.SCHEDULED, JobStatus.POSTING}:
                continue
            prior_keys = self._account_keys(prior)
            if not (prior_keys & targets):
                continue
            ts = (
                prior.scheduled_time
                if prior.status == JobStatus.SCHEDULED and prior.scheduled_time
                else prior.updated_at
            )
            if ts is None:
                continue
            if latest is None or ts > latest:
                latest = ts

        if latest is None:
            return None
        return latest + timedelta(minutes=interval_min)

    @staticmethod
    def _account_keys(job: AutoPublishJob) -> set[tuple[str, str]]:
        """Return ``{(platform, account_id)}`` tuples this job will post to.

        When ``target_account`` is pinned on the job (one-job-per-account mode),
        the cooldown window must apply only to *that* account. Otherwise two
        jobs targeting the same channel via the same job config would not see
        each other through the legacy multi-account list. We honor the pinned
        account first; the legacy list is the fallback for older jobs.
        """
        config = job.config if isinstance(job.config, dict) else {}
        platforms = [str(getattr(p, "value", p)).lower() for p in (job.platforms or [])]

        target = config.get("target_account") if isinstance(config.get("target_account"), dict) else None
        if target:
            plat = str(target.get("platform") or "").lower()
            if plat == "facebook-reels":
                plat = "facebook"
            acc = str(target.get("account_id") or target.get("id") or "")
            if plat and acc and (not platforms or plat in platforms):
                return {(plat, acc)}

        accounts = config.get("accounts") if isinstance(config.get("accounts"), list) else []
        keys: set[tuple[str, str]] = set()
        for entry in accounts:
            if not isinstance(entry, dict):
                continue
            plat = str(entry.get("platform") or "").lower()
            if plat == "facebook-reels":
                plat = "facebook"
            if plat and plat not in platforms:
                continue
            acc = str(entry.get("account_id") or entry.get("id") or "")
            if plat and acc:
                keys.add((plat, acc))
        # If no per-account info saved, fall back to platform-only key so a
        # platform without explicit accounts still throttles itself.
        if not keys:
            for plat in platforms:
                keys.add((plat, ""))
        return keys

    def _collision_in_window(
        self,
        job: AutoPublishJob,
        candidate: datetime,
        interval_min: int,
    ) -> datetime | None:
        """Return the scheduled_time of any conflicting job on the same account.

        Two jobs conflict when they target the same (platform, account_id) and
        are scheduled within ``interval_min`` minutes of ``candidate``. The
        returned timestamp is the latest such collision so the caller can push
        past it.
        """
        if interval_min <= 0:
            return None
        targets = self._account_keys(job)
        if not targets:
            return None
        window = timedelta(minutes=interval_min)
        try:
            others = self.store.get_all(limit=200)
        except Exception:
            return None
        latest: datetime | None = None
        for prior in others:
            if prior.id == job.id:
                continue
            if prior.status != JobStatus.SCHEDULED or not prior.scheduled_time:
                continue
            if not (self._account_keys(prior) & targets):
                continue
            if abs((prior.scheduled_time - candidate).total_seconds()) > window.total_seconds():
                continue
            if latest is None or prior.scheduled_time > latest:
                latest = prior.scheduled_time
        return latest

    @staticmethod
    def _parse_clock(value: Any, default: dtime) -> dtime:
        """Parse 'HH:mm' string into a time, falling back to ``default``."""
        if isinstance(value, dtime):
            return value
        text = str(value or "").strip()
        if not text:
            return default
        try:
            hh, mm = text.split(":", 1)
            return dtime(int(hh), int(mm))
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _parse_weekdays(value: Any) -> set[int]:
        """Return allowed ISO weekday numbers (1=Mon..7=Sun).

        The settings dialog stores its T2..CN checkboxes as zero-based indexes
        (0=Mon..6=Sun), while older callers may already pass ISO weekdays.
        Accept both shapes so saved UI settings do not silently drop Sunday.
        """
        if not isinstance(value, list):
            return set()
        raw: list[int] = []
        saw_zero = False
        saw_seven = False
        for item in value:
            try:
                n = int(item)
            except (TypeError, ValueError):
                continue
            raw.append(n)
            saw_zero = saw_zero or n == 0
            saw_seven = saw_seven or n == 7

        out: set[int] = set()
        if saw_zero and not saw_seven:
            for n in raw:
                if 0 <= n <= 6:
                    out.add(n + 1)
            return out

        for n in raw:
            if 1 <= n <= 7:
                out.add(n)
        return out

    @staticmethod
    def _parse_skip_dates(value: Any) -> set[str]:
        """Return ``{'YYYY-MM-DD', ...}`` for blacklisted dates."""
        if not isinstance(value, list):
            return set()
        out: set[str] = set()
        for item in value:
            text = str(item or "").strip()
            if not text:
                continue
            try:
                # Accept either YYYY-MM-DD or any ISO-parseable form.
                d = date.fromisoformat(text[:10])
                out.add(d.isoformat())
            except ValueError:
                continue
        return out

    @staticmethod
    def _parse_start_date(value: Any) -> date | None:
        """Return a valid configured first publishing date, if present."""
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None

    @staticmethod
    def _next_day_start(cursor: datetime, start_t: dtime) -> datetime:
        """Return ``cursor + 1 day`` snapped to ``start_t`` (window start)."""
        next_day = (cursor + timedelta(days=1)).date()
        return datetime.combine(next_day, start_t)

    # ------------------------------------------------------------------
    # Scheduler thread
    # ------------------------------------------------------------------

    def _ensure_scheduler_running(self) -> None:
        """Start the background scheduler thread once per process.

        The scheduler only does one thing: every ~30 seconds, scan for
        SCHEDULED jobs whose ``scheduled_time`` has passed and call
        :meth:`_publish_video` on them. Idempotent — multiple callers can
        invoke it; the thread is created at most once.
        """
        if self._scheduler_started:
            return
        self._scheduler_started = True
        self._scheduler_stop.clear()
        thread = Thread(
            target=self._scheduler_loop, name="auto-publish-scheduler", daemon=True
        )
        thread.start()
        logger.info("Auto Publish: scheduler thread started")

    def _scheduler_loop(self) -> None:
        """Tick every 30s; publish any SCHEDULED job whose time has come."""
        tick = 30.0
        while not self._scheduler_stop.is_set():
            try:
                self._scheduler_tick()
            except Exception:
                logger.exception("Auto Publish: scheduler tick failed")
            self._scheduler_stop.wait(tick)

    def _scheduler_tick(self) -> None:
        """One scan over SCHEDULED jobs, publishing those whose time has come.

        Re-reads each job from the store right before publishing so a user-
        initiated cancel (Dừng Pipeline → ``cancel_all_active_jobs`` flips the
        job to CANCELLED) is honored even when this tick already snapshotted
        the job as SCHEDULED. Without the re-read the scheduler would happily
        keep posting jobs the user just stopped.
        """
        try:
            jobs = self.store.get_all(limit=200)
        except Exception:
            logger.exception("scheduler: store.get_all failed")
            return
        now = datetime.now()
        for job in jobs:
            if job.status != JobStatus.SCHEDULED:
                continue
            if not job.scheduled_time or job.scheduled_time > now:
                continue
            if not job.output_path or not Path(job.output_path).exists():
                logger.warning(
                    "scheduler: job %s ready to publish but output_path missing", job.id
                )
                continue

            # Re-fetch the latest state so a CANCELLED flip between the
            # snapshot above and now is respected.
            try:
                fresh = self.store.get(job.id)
            except Exception:
                logger.exception("scheduler: re-fetch failed for %s", job.id)
                continue
            if fresh is None or fresh.status != JobStatus.SCHEDULED:
                logger.info(
                    "scheduler: skipping %s (status changed to %s)",
                    job.id, getattr(fresh, "status", "missing"),
                )
                continue

            logger.info(
                "scheduler: publishing %s (was scheduled for %s)",
                fresh.id, fresh.scheduled_time,
            )
            try:
                fresh.status = JobStatus.POSTING
                fresh.updated_at = datetime.now()
                self.store.update(fresh)
                self._publish_video(fresh, Path(fresh.output_path))
            except Exception:
                logger.exception("scheduler: publish failed for %s", fresh.id)
                fresh.status = JobStatus.FAILED
                fresh.error_log = "scheduler publish error"
                fresh.updated_at = datetime.now()
                try:
                    self.store.update(fresh)
                except Exception:
                    pass

    def _resolve_publish_proxy(
        self,
        proxy_cfg: dict[str, Any],
        *,
        platform: str,
        account_id: str | None,
    ) -> str | None:
        """Resolve a proxy URL and rotate Proxy VN dynamic proxies if needed."""
        assignment = resolve_proxy(proxy_cfg, platform=platform, account_id=account_id)
        if assignment is not None and assignment.mode != "rotating":
            return assignment.proxy_url

        if not self._proxy_assignment_is_rotating(proxy_cfg, platform=platform, account_id=account_id):
            return None

        rotating = proxy_cfg.get("rotating") if isinstance(proxy_cfg.get("rotating"), dict) else {}
        api_key = self._next_rotating_proxy_api_key(proxy_cfg)
        if not api_key:
            raise RuntimeError(
                f"rotating proxy required for {platform} but no rotating API key is configured"
            )
        try:
            proxy_url = ProxyVnClient(rotating_api_key=api_key).rotate_proxy().proxy_url
            if isinstance(rotating, dict):
                rotating["last_proxy"] = proxy_url
            return proxy_url
        except Exception as exc:
            raise RuntimeError(
                f"rotating proxy request failed for {platform}: {exc}"
            ) from exc

    def _resolve_publish_proxy_for_upload(
        self,
        proxy_cfg: dict[str, Any],
        *,
        platform: str,
        account_id: str | None,
        cache: dict[str, str],
        cache_key: str | None,
    ) -> str | None:
        """Resolve a proxy and skip rotating proxies that cannot open HTTPS."""
        is_rotating = self._proxy_assignment_is_rotating(
            proxy_cfg,
            platform=platform,
            account_id=account_id,
        )
        if not is_rotating:
            return self._resolve_publish_proxy(
                proxy_cfg,
                platform=platform,
                account_id=account_id,
            )

        if cache_key:
            cached_proxy = cache.get(cache_key)
            if cached_proxy and self._proxy_https_probe(cached_proxy, platform=platform):
                return cached_proxy
            if cached_proxy:
                cache.pop(cache_key, None)

        attempts = max(1, len(self._rotating_proxy_api_keys(proxy_cfg)))
        last_error = ""
        for attempt in range(attempts):
            try:
                proxy_url = self._resolve_publish_proxy(
                    proxy_cfg,
                    platform=platform,
                    account_id=account_id,
                )
            except Exception as exc:
                last_error = str(exc)
                logger.warning(
                    "Auto Publish: rotating proxy attempt %d/%d failed for %s: %s",
                    attempt + 1,
                    attempts,
                    platform,
                    exc,
                )
                continue
            if not proxy_url:
                return None
            if self._proxy_https_probe(proxy_url, platform=platform):
                if cache_key:
                    cache[cache_key] = proxy_url
                return proxy_url
            last_error = "proxy HTTPS probe failed"
            logger.warning(
                "Auto Publish: rotating proxy attempt %d/%d failed HTTPS probe for %s",
                attempt + 1,
                attempts,
                platform,
            )

        # Facebook Graph API can publish directly when the optional Proxy VN
        # service is down.  A stale/placeholder proxy key must not prevent the
        # whole job from reaching the actual upload request.  Set
        # ``fallback_direct`` to false to preserve strict proxy enforcement.
        platform_key = str(platform or "").strip().lower()
        fallback_direct = self._coerce_bool(proxy_cfg.get("fallback_direct"), True)
        if platform_key in {"facebook", "facebook-reels", "facebook_reels", "fb"} and fallback_direct:
            logger.warning(
                "Auto Publish: no HTTPS-usable Facebook proxy; falling back to direct upload%s",
                f" ({last_error})" if last_error else "",
            )
            return None
        raise RuntimeError(
            f"rotating proxy required for {platform} but no HTTPS-usable proxy was found"
            + (f": {last_error}" if last_error else "")
        )

    @staticmethod
    def _proxy_https_probe(proxy_url: str, *, platform: str) -> bool:
        """Return True when a proxy can reach the platform over HTTPS."""
        proxy = str(proxy_url or "").strip()
        if not proxy:
            return False
        platform_key = str(platform or "").strip().lower()
        if platform_key in {"youtube", "yt", "youtube-shorts"}:
            url = "https://www.googleapis.com/youtube/v3/videos?part=id&id=dQw4w9WgXcQ"
        elif platform_key in {"facebook", "facebook-reels", "facebook_reels", "fb"}:
            url = "https://graph.facebook.com/v25.0/"
        else:
            url = "https://www.google.com/generate_204"
        try:
            import requests

            response = requests.get(
                url,
                proxies={"http": proxy, "https": proxy},
                timeout=15,
                allow_redirects=False,
            )
        except Exception as exc:
            logger.debug("Auto Publish: proxy HTTPS probe failed for %s: %s", platform, exc)
            return False
        return response.status_code != 407 and response.status_code < 500

    @staticmethod
    def _rotating_proxy_api_keys(proxy_cfg: dict[str, Any]) -> list[str]:
        """Return configured rotating proxy API keys, preserving order."""
        rotating = proxy_cfg.get("rotating") if isinstance(proxy_cfg.get("rotating"), dict) else {}
        raw_values: list[object] = []
        api_keys = rotating.get("api_keys")
        if isinstance(api_keys, list | tuple):
            raw_values.extend(api_keys)
        elif isinstance(api_keys, str):
            raw_values.append(api_keys)
        raw_values.append(rotating.get("api_key"))

        keys: list[str] = []
        seen: set[str] = set()
        for raw in raw_values:
            if not isinstance(raw, str):
                continue
            for part in re.split(r"[,;\r\n]+", raw):
                key = part.strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                keys.append(key)
        return keys

    @classmethod
    def _next_rotating_proxy_api_key(cls, proxy_cfg: dict[str, Any]) -> str:
        """Select the next rotating proxy API key and store the cursor."""
        keys = cls._rotating_proxy_api_keys(proxy_cfg)
        if not keys:
            return ""
        rotating = proxy_cfg.get("rotating") if isinstance(proxy_cfg.get("rotating"), dict) else {}
        try:
            last_index = int(rotating.get("last_key_index", -1))
        except (TypeError, ValueError):
            last_index = -1
        index = (last_index + 1) % len(keys)
        rotating["last_key_index"] = index
        rotating["api_key"] = keys[index]
        rotating["api_keys"] = keys
        return keys[index]

    @staticmethod
    def _proxy_assignment_is_rotating(
        proxy_cfg: dict[str, Any],
        *,
        platform: str,
        account_id: str | None,
    ) -> bool:
        if not isinstance(proxy_cfg, dict) or not bool(proxy_cfg.get("enabled")):
            return False
        platform_key = str(platform or "").strip().lower()
        if platform_key in {"facebook-reels", "facebook_reels", "fb"}:
            platform_key = "facebook"
        if platform_key in {"yt", "youtube-shorts"}:
            platform_key = "youtube"
        account_key = str(account_id or "").strip()
        assignments = proxy_cfg.get("assignments") if isinstance(proxy_cfg.get("assignments"), dict) else {}
        accounts = assignments.get("accounts") if isinstance(assignments.get("accounts"), dict) else {}
        candidates: list[object] = []
        if account_key:
            candidates.extend(
                accounts.get(key)
                for key in (f"{platform_key}:{account_key}", account_key)
            )
        candidates.append(assignments.get(platform_key))
        return any(
            isinstance(item, dict) and str(item.get("mode") or "").strip().lower() == "rotating"
            for item in candidates
        )

    @staticmethod
    def _metadata_platform_key(platform: str) -> str:
        text = str(platform or "").strip().lower()
        if text in {"facebook-reels", "facebook_reels", "fb"}:
            return "facebook"
        if text in {"yt", "youtube-shorts"}:
            return "youtube"
        return text or "youtube"

    @staticmethod
    def _clip_promo_text(value: str, limit: int) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(text) <= limit:
            return text
        if limit <= 0:
            return ""
        snippet = text[:limit].rstrip()
        cut = snippet.rfind(" ")
        if cut >= int(limit * 0.65):
            snippet = snippet[:cut].rstrip()
        return snippet or text[:limit].rstrip()

    @classmethod
    def _append_title_promos(cls, title: str, snippets: list[str], *, limit: int) -> str:
        clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
        promos = [re.sub(r"\s+", " ", item).strip() for item in snippets if str(item or "").strip()]
        if not promos:
            return cls._clip_promo_text(clean_title, limit)
        suffix = " | ".join(promos)
        separator = " | "
        if len(suffix) + len(separator) >= limit:
            return cls._clip_promo_text(suffix, limit)
        base_limit = max(10, limit - len(separator) - len(suffix))
        base = cls._clip_promo_text(clean_title, base_limit)
        return f"{base}{separator}{suffix}"[:limit].rstrip()

    @classmethod
    def _append_description_promos(cls, description: str, snippets: list[str], *, limit: int) -> str:
        clean = str(description or "").strip()
        promos = [str(item or "").strip() for item in snippets if str(item or "").strip()]
        if not promos:
            return clean[:limit].rstrip() if len(clean) > limit else clean
        block = "\n".join(promos)
        combined = f"{clean}\n\n{block}".strip() if clean else block
        if len(combined) <= limit:
            return combined
        return combined[:limit].rstrip()

    def _apply_promotional_metadata(
        self,
        *,
        job: AutoPublishJob,
        settings: AutoPublishSettings,
        platform: str,
        title: str,
        description: str,
    ) -> tuple[str, str]:
        """Append configured Shopee/donate text into platform title/description."""
        platform_key = self._metadata_platform_key(platform)
        title_limit = SEO_TITLE_LIMITS.get(platform_key, 100)
        description_limit = SEO_DESCRIPTION_LIMITS.get(platform_key, 500)
        title_snippets: list[str] = []
        description_snippets: list[str] = []
        log_entries: list[dict[str, Any]] = []

        affiliate_cfg = settings.affiliate if isinstance(settings.affiliate, dict) else {}
        if bool(affiliate_cfg.get("enabled", False)):
            needs_affiliate = any(
                promo_placement_enabled(affiliate_cfg, platform_key, field, default=False)
                for field in ("title", "description")
            )
            if needs_affiliate:
                items = enabled_affiliate_items(affiliate_cfg)
                if items:
                    chosen = random.choice(items)
                    snippet = build_affiliate_metadata_text(
                        chosen,
                        str(affiliate_cfg.get("metadata_template") or ""),
                    )
                    if snippet:
                        for field, target in (
                            ("title", title_snippets),
                            ("description", description_snippets),
                        ):
                            if promo_placement_enabled(affiliate_cfg, platform_key, field, default=False):
                                target.append(snippet)
                                log_entries.append(
                                    {
                                        "platform": platform_key,
                                        "field": field,
                                        "type": "affiliate",
                                        "url": chosen.get("url"),
                                        "name": chosen.get("name"),
                                    }
                                )

        donate_cfg = settings.donate if isinstance(settings.donate, dict) else {}
        if bool(donate_cfg.get("enabled", False)):
            snippet = build_donate_metadata_text(donate_cfg)
            if snippet:
                for field, target in (
                    ("title", title_snippets),
                    ("description", description_snippets),
                ):
                    if promo_placement_enabled(donate_cfg, platform_key, field, default=False):
                        target.append(snippet)
                        log_entries.append(
                            {
                                "platform": platform_key,
                                "field": field,
                                "type": "donate",
                                "url": donate_cfg.get("donate_link") or donate_cfg.get("link"),
                            }
                        )

        updated_title = self._append_title_promos(title, title_snippets, limit=title_limit)
        updated_description = self._append_description_promos(
            description,
            description_snippets,
            limit=description_limit,
        )
        if log_entries:
            existing = job.config.get("promotional_metadata")
            if not isinstance(existing, list):
                existing = []
                job.config["promotional_metadata"] = existing
            now = datetime.now().isoformat(timespec="seconds")
            for entry in log_entries:
                entry["created_at"] = now
                existing.append(entry)
        return updated_title, updated_description

    def _maybe_comment_affiliate(
        self,
        *,
        job: AutoPublishJob,
        platform: str,
        publisher: Any,
        publish_result: Any,
        settings: AutoPublishSettings,
        proxy_url: str,
        schedule_time: datetime | None,
        cancel_event: Event | None = None,
    ) -> None:
        """Post configured random affiliate comments after a successful upload."""
        affiliate_cfg = settings.affiliate if isinstance(settings.affiliate, dict) else {}
        if not bool(affiliate_cfg.get("enabled", False)):
            return
        comment_default = self._metadata_platform_key(platform) in {"youtube", "facebook"}
        if not promo_placement_enabled(
            affiliate_cfg,
            platform,
            "comment",
            default=comment_default,
        ):
            return
        selected_items = select_affiliate_comment_items(affiliate_cfg)
        if not selected_items:
            logger.info("Auto Publish: affiliate enabled but no Shopee links configured")
            return
        comments = job.config.get("affiliate_comments")
        if not isinstance(comments, list):
            comments = []
            job.config["affiliate_comments"] = comments

        if schedule_time is not None:
            for chosen in selected_items:
                comments.append(
                    {
                        "platform": platform,
                        "url": chosen.get("url"),
                        "name": chosen.get("name"),
                        "created_at": datetime.now().isoformat(timespec="seconds"),
                        "status": "pending_scheduled",
                        "message": "Video was scheduled; affiliate comment will need a later published-post check.",
                    }
                )
            logger.info(
                "Auto Publish: %d affiliate comments deferred for scheduled %s upload",
                len(selected_items),
                platform,
            )
            return

        comment_fn = getattr(publisher, "comment_on_post", None)
        if not callable(comment_fn):
            for chosen in selected_items:
                comments.append(
                    {
                        "platform": platform,
                        "url": chosen.get("url"),
                        "name": chosen.get("name"),
                        "created_at": datetime.now().isoformat(timespec="seconds"),
                        "status": "unsupported",
                        "message": f"{platform} publisher does not support comments",
                    }
                )
            return

        def delay_value(key: str, default: float) -> float:
            try:
                return min(max(float(affiliate_cfg.get(key, default)), 0.0), 600.0)
            except (TypeError, ValueError):
                return default

        delay_min = delay_value("comment_delay_min_seconds", 8.0)
        delay_max = delay_value("comment_delay_max_seconds", 15.0)
        if delay_min > delay_max:
            delay_min, delay_max = delay_max, delay_min

        for index, chosen in enumerate(selected_items):
            if cancel_event is not None and cancel_event.is_set():
                return
            comment = build_affiliate_comment(
                chosen,
                str(affiliate_cfg.get("comment_template") or ""),
            )
            if not comment:
                continue
            if index > 0:
                delay_seconds = random.uniform(delay_min, delay_max)
                if delay_seconds > 0:
                    if cancel_event is not None:
                        if cancel_event.wait(delay_seconds):
                            return
                    else:
                        time.sleep(delay_seconds)

            log_entry: dict[str, Any] = {
                "platform": platform,
                "url": chosen.get("url"),
                "name": chosen.get("name"),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            try:
                result = comment_fn(publish_result, comment, proxy=proxy_url)
            except Exception as exc:
                logger.exception("Auto Publish: affiliate comment crashed for %s", platform)
                log_entry.update({"status": "failed", "message": str(exc)})
                comments.append(log_entry)
                continue

            if getattr(result, "success", False):
                log_entry.update(
                    {
                        "status": "posted",
                        "comment_id": getattr(result, "post_id", None),
                        "message": getattr(result, "message", "commented"),
                    }
                )
                logger.info("Auto Publish: affiliate comment posted to %s", platform)
            else:
                log_entry.update(
                    {
                        "status": "failed",
                        "message": getattr(result, "message", "comment failed"),
                        "error": getattr(result, "error", None),
                    }
                )
                logger.warning(
                    "Auto Publish: affiliate comment failed for %s: %s",
                    platform,
                    log_entry["message"],
                )
            comments.append(log_entry)

    @staticmethod
    def _merge_comment_history(
        latest_job: AutoPublishJob,
        worker_job: AutoPublishJob,
        key: str,
    ) -> None:
        """Append worker comment results without replacing newer job data."""
        worker_items = worker_job.config.get(key)
        if not isinstance(worker_items, list):
            return
        latest_items = latest_job.config.get(key)
        if not isinstance(latest_items, list):
            latest_items = []
            latest_job.config[key] = latest_items
        for item in worker_items:
            if item not in latest_items:
                latest_items.append(deepcopy(item))

    def _run_post_publish_comments(
        self,
        *,
        job: AutoPublishJob,
        platform: str,
        publisher: Any,
        publish_result: Any,
        settings: AutoPublishSettings,
        proxy_url: str,
        schedule_time: datetime | None,
        cancel_event: Event,
    ) -> None:
        """Post promotional comments independently from the video pipeline."""
        try:
            try:
                self._maybe_comment_affiliate(
                    job=job,
                    platform=platform,
                    publisher=publisher,
                    publish_result=publish_result,
                    settings=settings,
                    proxy_url=proxy_url,
                    schedule_time=schedule_time,
                    cancel_event=cancel_event,
                )
            except Exception:
                logger.exception(
                    "Auto Publish: affiliate comment worker failed for job %s on %s",
                    job.id,
                    platform,
                )

            if not cancel_event.is_set():
                try:
                    self._maybe_comment_donate(
                        job=job,
                        platform=platform,
                        publisher=publisher,
                        publish_result=publish_result,
                        settings=settings,
                        proxy_url=proxy_url,
                        schedule_time=schedule_time,
                    )
                except Exception:
                    logger.exception(
                        "Auto Publish: donate comment worker failed for job %s on %s",
                        job.id,
                        platform,
                    )
        finally:
            try:
                with self._comment_history_lock:
                    latest_job = self.store.get(job.id)
                    if latest_job is None:
                        return
                    self._merge_comment_history(latest_job, job, "affiliate_comments")
                    self._merge_comment_history(latest_job, job, "donate_comments")
                    latest_job.updated_at = datetime.now()
                    self.store.update(latest_job)
            except Exception:
                logger.exception(
                    "Auto Publish: failed to save promotional comment history for job %s",
                    job.id,
                )

    def _start_post_publish_comment_worker(
        self,
        *,
        job: AutoPublishJob,
        platform: str,
        publisher: Any,
        publish_result: Any,
        settings: AutoPublishSettings,
        proxy_url: str,
        schedule_time: datetime | None,
    ) -> None:
        """Start a daemon worker so comment delays never block the next video."""
        worker_job = deepcopy(job)
        cancel_event = self._cancel_event_for_job(job.id)
        Thread(
            target=self._run_post_publish_comments,
            kwargs={
                "job": worker_job,
                "platform": platform,
                "publisher": publisher,
                "publish_result": publish_result,
                "settings": settings,
                "proxy_url": proxy_url,
                "schedule_time": schedule_time,
                "cancel_event": cancel_event,
            },
            daemon=True,
            name=f"promo-comments-{job.id}-{platform}",
        ).start()

    def _maybe_comment_donate(
        self,
        *,
        job: AutoPublishJob,
        platform: str,
        publisher: Any,
        publish_result: Any,
        settings: AutoPublishSettings,
        proxy_url: str,
        schedule_time: datetime | None,
    ) -> None:
        """Post an optional donation/support comment after a successful upload."""
        donate_cfg = settings.donate if isinstance(settings.donate, dict) else {}
        if not bool(donate_cfg.get("enabled", False)):
            return
        if isinstance(donate_cfg.get("placements"), dict):
            if not promo_placement_enabled(donate_cfg, platform, "comment", default=False):
                return
        else:
            platforms = donate_cfg.get("platforms") if isinstance(donate_cfg.get("platforms"), dict) else {}
            if platforms and not bool(platforms.get(platform, False)):
                return

        try:
            probability = int(donate_cfg.get("probability_percent", 100))
        except (TypeError, ValueError):
            probability = 100
        probability = max(0, min(100, probability))
        if probability <= 0 or random.randint(1, 100) > probability:
            return

        try:
            interval = max(1, int(donate_cfg.get("interval", 1)))
        except (TypeError, ValueError):
            interval = 1
        if interval > 1:
            try:
                posted_count = sum(
                    1 for item in self.store.get_all(limit=500) if item.status == JobStatus.POSTED
                ) + 1
            except Exception:
                logger.exception("Auto Publish: failed to count posted jobs for donate interval")
                posted_count = 1
            if posted_count % interval != 0:
                return

        comment = build_donate_comment(donate_cfg)
        if not comment:
            return

        log_entry: dict[str, Any] = {
            "platform": platform,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        comments = job.config.get("donate_comments")
        if not isinstance(comments, list):
            comments = []
            job.config["donate_comments"] = comments

        if schedule_time is not None:
            log_entry.update(
                {
                    "status": "pending_scheduled",
                    "message": "Video was scheduled; donate comment will need a later published-post check.",
                }
            )
            comments.append(log_entry)
            logger.info("Auto Publish: donate comment deferred for scheduled %s upload", platform)
            return

        comment_fn = getattr(publisher, "comment_on_post", None)
        if not callable(comment_fn):
            log_entry.update(
                {
                    "status": "unsupported",
                    "message": f"{platform} publisher does not support comments",
                }
            )
            comments.append(log_entry)
            return

        image_path = ""
        if platform == "facebook":
            candidate = str(donate_cfg.get("facebook_image_path") or "").strip()
            if candidate and Path(candidate).exists():
                image_path = candidate

        try:
            result = comment_fn(
                publish_result,
                comment,
                proxy=proxy_url,
                image_path=image_path or None,
            )
        except Exception as exc:
            logger.exception("Auto Publish: donate comment crashed for %s", platform)
            log_entry.update({"status": "failed", "message": str(exc)})
            comments.append(log_entry)
            return

        if getattr(result, "success", False):
            log_entry.update(
                {
                    "status": "posted",
                    "comment_id": getattr(result, "post_id", None),
                    "message": getattr(result, "message", "commented"),
                    "image_path": image_path,
                }
            )
            logger.info("Auto Publish: donate comment posted to %s", platform)
        else:
            log_entry.update(
                {
                    "status": "failed",
                    "message": getattr(result, "message", "comment failed"),
                    "error": getattr(result, "error", None),
                    "image_path": image_path,
                }
            )
            logger.warning(
                "Auto Publish: donate comment failed for %s: %s",
                platform,
                log_entry["message"],
            )
        comments.append(log_entry)

    def _publish_video(self, job: AutoPublishJob, video_path: Path) -> None:
        """Publish video to configured platforms.

        Title resolution: per-job override > script title (from AI) > article
        title (from RSS) > topic > sensible default. This is what the user sees
        on YouTube / Facebook so we explicitly avoid the "first line of caption"
        fallback that produced the garbage title before.

        Title and hashtags are capped *per platform* (using ``TITLE_LIMITS`` /
        ``HASHTAG_LIMITS`` from ``ai_metadata``) right before each upload, so
        Facebook gets a 120-char cap (was being truncated to 100 → cut off),
        TikTok stays at 150, YouTube stays at 100, and hashtags shrink to the
        platform's preferred niche-only count (FB/YT/TT max 4). We
        also read the AI-generated ``script.caption`` / ``script.hashtags``
        instead of falling back to the long narration body that was producing
        the wall-of-text descriptions on YouTube.
        """
        from app.core.reup.ai_metadata import HASHTAG_LIMITS, TITLE_LIMITS

        comment_workers: list[dict[str, Any]] = []
        article = job.config.get("article") or {}
        script = job.config.get("script") or {}
        prefer_script_metadata = self._should_overwrite_generated_metadata(job.config)
        # Strip any leftover "TITLE:" prefix the script parser sometimes leaves.
        script_title = re.sub(r"^title\s*[:\-]\s*", "", str(script.get("title") or ""), flags=re.I).strip()
        # Base title — DON'T truncate yet, we cap per-platform below so FB gets
        # 120 instead of the old hard-coded 100.
        if prefer_script_metadata:
            base_title = (
                script_title
                or (article.get("title") if isinstance(article, dict) else "")
                or job.config.get("title")
                or job.config.get("topic")
                or "News update"
            )
        else:
            base_title = (
                job.config.get("title")
                or script_title
                or (article.get("title") if isinstance(article, dict) else "")
                or job.config.get("topic")
                or "News update"
            )
        base_title = re.sub(r"\s+", " ", str(base_title)).strip() or "News update"

        # Caption priority: explicit override > AI-generated short caption from
        # Content Studio (script.caption) > article summary > article body >
        # narration. The narration is a 200-300 word voice script — using it as
        # the caption is what gave YouTube descriptions that wall-of-text feel
        # before. Keep narration as the absolute last resort.
        if prefer_script_metadata:
            caption_source = (
                script.get("caption")
                or (article.get("summary") if isinstance(article, dict) else "")
                or job.config.get("caption")
                or (article.get("body") if isinstance(article, dict) else "")
                or script.get("script", "")
                or base_title
            )
        else:
            caption_source = (
                job.config.get("caption")
                or script.get("caption")
                or (article.get("summary") if isinstance(article, dict) else "")
                or (article.get("body") if isinstance(article, dict) else "")
                or script.get("script", "")
                or base_title
            )
        base_caption = str(caption_source).strip()

        # Hashtags: union of (config override, AI script hashtags, article tags).
        # Script hashtags come back as a space-separated string from
        # generate_script_with_content_studio so we split first.
        hashtag_pool: list[str] = []
        seen_tags: set[str] = set()

        def _add_tag(raw: str) -> None:
            tag = raw.strip().lstrip("#")
            if not tag:
                return
            key = tag.lower()
            if key in seen_tags:
                return
            seen_tags.add(key)
            hashtag_pool.append(tag)

        hashtag_sources = (
            (
                str(script.get("hashtags", "")).split(),
                str(script.get("keywords", "")).replace(",", " ").split(),
                str(job.config.get("hashtags", "")).split(),
                (article.get("tags") if isinstance(article, dict) else None) or [],
            )
            if prefer_script_metadata
            else (
                str(job.config.get("hashtags", "")).split(),
                str(script.get("hashtags", "")).split(),
                str(script.get("keywords", "")).replace(",", " ").split(),
                (article.get("tags") if isinstance(article, dict) else None) or [],
            )
        )
        for source in hashtag_sources:
            for raw in source:
                _add_tag(str(raw))

        # Hashtag fallback: when the AI script came back without tags AND the
        # article has no tags, derive a small pool from the title + a generic
        # bucket so we never publish with zero hashtags. This is what fixed the
        # FB/TikTok posts that were going out with only "#Shorts" appended by
        # the YT publisher.
        if not hashtag_pool:
            for tag in self._fallback_hashtags(base_title):
                _add_tag(tag)

        success_count = 0
        errors = []
        settings = self._load_settings()
        proxy_cfg = settings.proxy
        schedule_cfg = settings.schedule or {}
        publish_proxy_cache: dict[str, str] = {}

        # Resolve a per-platform account id. Two layers, in order:
        #   1. ``job.config["target_account"]`` — the account explicitly pinned
        #      to this job at creation time (one-job-per-account mode). When
        #      present, this wins outright so we never publish a job onto a
        #      different account than the one the UI fanned it out for.
        #   2. ``job.config["accounts"]`` — the legacy multi-account list. We
        #      take the first entry matching the platform as a fallback so
        #      older jobs / external callers keep working.
        accounts_cfg = job.config.get("accounts") or []
        if not isinstance(accounts_cfg, list):
            accounts_cfg = []
        target_account = job.config.get("target_account")
        if not isinstance(target_account, dict):
            target_account = None

        def _account_for(platform_value: str) -> str | None:
            wanted = platform_value.lower()
            # tiktok platform value matches vault key; facebook publisher uses
            # "facebook" but vault stores tokens under "facebook-reels".
            vault_key = "facebook-reels" if wanted == "facebook" else wanted
            if target_account is not None:
                pinned_platform = str(target_account.get("platform") or "").lower()
                if pinned_platform in {wanted, vault_key}:
                    acc = (
                        target_account.get("account_id")
                        or target_account.get("id")
                    )
                    if acc:
                        return str(acc)
            for entry in accounts_cfg:
                if not isinstance(entry, dict):
                    continue
                entry_platform = str(entry.get("platform") or "").lower()
                if entry_platform in {wanted, vault_key}:
                    acc = entry.get("account_id") or entry.get("id")
                    if acc:
                        return str(acc)
            return None

        for platform in job.platforms:
            try:
                account_id = _account_for(platform.value)
                publisher = get_publisher(platform.value, account_id=account_id)
                proxy_cache_key: str | None = None
                if self._proxy_assignment_is_rotating(
                    proxy_cfg,
                    platform=platform.value,
                    account_id=account_id,
                ):
                    rotating_cfg = (
                        proxy_cfg.get("rotating")
                        if isinstance(proxy_cfg.get("rotating"), dict)
                        else {}
                    )
                    rotate_policy = str(rotating_cfg.get("rotate_policy") or "per_job").strip().lower()
                    if rotate_policy == "per_job":
                        proxy_cache_key = "job"
                    elif rotate_policy == "per_account":
                        proxy_cache_key = f"{platform.value}:{account_id or ''}"
                proxy_url = self._resolve_publish_proxy_for_upload(
                    proxy_cfg,
                    platform=platform.value,
                    account_id=account_id,
                    cache=publish_proxy_cache,
                    cache_key=proxy_cache_key,
                )

                if not publisher.is_configured():
                    msg = (
                        f"{platform.value}: Chưa kết nối tài khoản "
                        f"({account_id or 'không có account_id'}). "
                        f"Vào tab Quản lý {platform.value} để đăng nhập."
                    )
                    logger.warning(msg)
                    errors.append(msg)
                    continue

                # Per-platform title cap (YT 100, TT 150, FB 120) so Facebook
                # no longer gets cut at 100 chars and YT no longer overflows.
                plat_key = platform.value.lower()
                title_limit = TITLE_LIMITS.get(plat_key, 100)
                _, tag_max = HASHTAG_LIMITS.get(plat_key, (2, 4))

                # First choice: ask the same AI provider Settings is wired to
                # (Reup tab uses this exact service) to write title /
                # description / hashtags tailored to THIS platform. The prompt
                # in AIMetadataService already encodes per-platform rules
                # (YT front-loaded keyword + 2-3 line desc; TikTok hooky
                # caption + niche tags; FB short emotional hook + 1-3 tags).
                ai_meta = self._generate_platform_metadata(
                    plat_key=plat_key,
                    base_title=base_title,
                    base_caption=base_caption,
                    article=article if isinstance(article, dict) else {},
                    script=script if isinstance(script, dict) else {},
                )

                if ai_meta:
                    raw_title = ai_meta["title"]
                    if len(raw_title) > title_limit:
                        title = raw_title[: title_limit - 1].rstrip() + "…"
                    else:
                        title = raw_title
                    caption = ai_meta["description"]
                    ai_tags = [t for t in ai_meta["hashtags"] if t]
                    hashtags = (ai_tags or hashtag_pool)[:tag_max]
                else:
                    # Deterministic fallback used when AI isn't configured /
                    # errors out: cap title, build short caption per platform,
                    # and reuse the union hashtag pool.
                    if len(base_title) > title_limit:
                        title = base_title[: title_limit - 1].rstrip() + "…"
                    else:
                        title = base_title

                    hashtags = hashtag_pool[:tag_max] if hashtag_pool else []

                    if plat_key == "youtube":
                        caption = self._build_youtube_description(
                            title=base_title,
                            caption=base_caption,
                            article=article,
                            script=script,
                        )
                    else:
                        # FB feed snippet collapses to "See more" at ~140 chars
                        # on mobile, TikTok caption box maxes out near 150 chars
                        # on the visible card. Keep both tight.
                        short_max = 140 if plat_key == "tiktok" else 220
                        caption = self._build_short_caption(
                            base_caption,
                            fallback=base_title,
                            max_chars=short_max,
                        )

                normalized_meta = normalize_platform_metadata(
                    plat_key,
                    title=title,
                    description=caption,
                    hashtags=hashtags,
                    article=article if isinstance(article, dict) else {},
                    script=script if isinstance(script, dict) else {},
                )
                title = normalized_meta.title
                caption = normalized_meta.description
                hashtags = normalized_meta.hashtags
                title, caption = self._apply_promotional_metadata(
                    job=job,
                    settings=settings,
                    platform=plat_key,
                    title=title,
                    description=caption,
                )

                schedule_time = self._future_schedule_time(job.scheduled_time)
                result = publisher.publish(
                    video_path,
                    caption,
                    hashtags,
                    title=title,
                    proxy=proxy_url,
                    schedule_time=schedule_time,
                )

                if result.success:
                    success_count += 1
                    if result.url:
                        # First successful URL wins; later ones logged but not overwritten.
                        if not job.video_url:
                            job.video_url = result.url
                        logger.info("%s published: %s", platform.value, result.url)
                    comment_workers.append(
                        {
                            "platform": platform.value,
                            "publisher": publisher,
                            "publish_result": result,
                            "settings": settings,
                            "proxy_url": proxy_url,
                            "schedule_time": schedule_time,
                        }
                    )
                else:
                    errors.append(f"{platform.value}: {result.message}")

            except Exception as e:
                logger.error(f"Publish to {platform.value} failed: {e}")
                errors.append(f"{platform.value}: {str(e)}")

        if success_count > 0:
            job.status = JobStatus.POSTED
            job.progress = 100
            if errors:
                # Keep partial-failure detail so the UI can show "uploaded to YT, FB failed".
                job.error_log = "; ".join(errors)
        elif errors:
            # Every publisher failed → FAILED so the UI doesn't park the job at
            # "Đã render xong / ready" forever (which made the user think the
            # video was waiting for a manual publish click). READY is reserved
            # for review/dry-run paths where there's no error to show.
            job.status = JobStatus.FAILED
            job.progress = 100
            job.error_log = "; ".join(errors)

        job.updated_at = datetime.now()
        self.store.update(job)

        if isinstance(proxy_cfg, dict) and isinstance(proxy_cfg.get("rotating"), dict):
            try:
                settings.proxy = proxy_cfg
                self._settings_store.save(settings)
            except Exception:
                logger.exception("Auto Publish: failed to persist rotating proxy cursor")

        if success_count > 0 and not errors:
            deleted_media = self._cleanup_post_publish_media(job, video_path, schedule_cfg)
            if deleted_media:
                logger.info(
                    "Auto Publish: deleted %d local media file(s) after publish: %s",
                    len(deleted_media),
                    ", ".join(deleted_media),
                )
            if self._cleanup_job_media_dir(job):
                logger.info("Auto Publish: cleaned visual cache for job %s", job.id)
            self.store.update(job)

        # Start comments only after the final main-thread job write. Each
        # worker persists comment history independently and cannot delay the
        # next video or overwrite the POSTED status with its stale job copy.
        for worker_args in comment_workers:
            try:
                self._start_post_publish_comment_worker(job=job, **worker_args)
            except Exception:
                logger.exception(
                    "Auto Publish: failed to start promotional comment worker for job %s",
                    job.id,
                )

        # Auto-continue: after a successful publish, if the schedule is set to
        # keep producing, queue a fresh job that will crawl a new article from
        # the same News Feed sources. The next pipeline run picks up a new RSS
        # item via NewsFeedSettings.resolve_feeds, so we don't repeat the same
        # story.
        if success_count > 0:
            try:
                if isinstance(job.config, dict) and job.config.get("lazy_batch_id"):
                    self._maybe_enqueue_lazy_batch_next_job(job)
                else:
                    self._maybe_enqueue_next_job(job)
            except Exception:
                logger.exception(
                    "Auto Publish: follow-up enqueue failed for job %s", job.id
                )
        elif errors:
            # Every publisher failed: _publish_video swallowed the per-platform
            # exceptions into ``errors`` and set the job to FAILED above, so
            # the outer ``_run_pipeline`` ``except`` never sees a raise and the
            # failure-chain queue never fires — that's why the pipeline froze
            # after the YouTube upload error. Trigger the same on-failure
            # auto-continue path manually so a YT-only / FB-only / TT-only job
            # that loses its single publisher still moves on to the next
            # article instead of stopping the whole queue.
            try:
                self._maybe_enqueue_next_job_on_failure(job, "publish")
            except Exception:
                logger.exception(
                    "Auto Publish: auto-continue (publish failure) enqueue failed for job %s",
                    job.id,
                )

    @staticmethod
    def _build_short_caption(text: str, *, fallback: str, max_chars: int = 500) -> str:
        """Cap a caption to one short paragraph for TikTok / Facebook.

        Strips repeated whitespace, truncates at the nearest sentence boundary
        when possible, and falls back to the title if the input is empty. Used
        for TikTok and Facebook where the full narration is overkill.
        """
        cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
        if not cleaned:
            cleaned = re.sub(r"\s+", " ", str(fallback or "")).strip()
        if not cleaned:
            return ""
        if len(cleaned) <= max_chars:
            return cleaned
        snippet = cleaned[:max_chars]
        # Prefer cutting at the last sentence end so we don't dangle mid-word.
        for stop in (".", "!", "?", "…"):
            idx = snippet.rfind(stop)
            if idx >= max_chars * 0.6:
                return snippet[: idx + 1].strip()
        return snippet.rstrip() + "…"

    @staticmethod
    def _build_youtube_description(
        *,
        title: str,
        caption: str,
        article: dict | None,
        script: dict | None,
    ) -> str:
        """Compose a focused YouTube description: hook + value + CTA.

        YouTube descriptions used to be the entire 200-word narration which made
        the SERP snippet a wall of text. We now build:
          line 1: hook (from the AI script if available)
          line 2-4: 2-3 sentence value preview (article summary, capped)
          blank line
          standard CTA (subscribe + like + comment)
        Hashtags are appended by the publisher separately (kept off the
        description body so YouTube doesn't pull them into the snippet).
        """
        article = article or {}
        script = script or {}

        hook = re.sub(r"\s+", " ", str(script.get("hook") or "")).strip()
        if not hook:
            # First sentence of the caption is a reasonable hook fallback.
            first_sentence = re.split(r"(?<=[.!?…])\s+", str(caption or "").strip(), maxsplit=1)
            hook = first_sentence[0] if first_sentence else ""
        hook = hook[:160]

        summary_source = (
            article.get("summary")
            or article.get("body")
            or caption
            or title
        )
        summary = re.sub(r"\s+", " ", str(summary_source or "")).strip()
        # 2-sentence preview, capped at ~200 chars so the SERP snippet and the
        # "above the fold" YouTube description stay clean. The narration body
        # used to leak ~600 char walls of text — we now keep the description
        # short, with the hook + 1-2 sentence preview + CTA.
        sentences = re.split(r"(?<=[.!?…])\s+", summary)
        preview_parts: list[str] = []
        running = 0
        for sentence in sentences:
            if not sentence:
                continue
            if running + len(sentence) > 200 and preview_parts:
                break
            preview_parts.append(sentence.strip())
            running += len(sentence) + 1
            if len(preview_parts) >= 2:
                break
        preview = " ".join(preview_parts)

        cta = (
            "👉 Đăng ký kênh để xem thêm tin nóng mỗi ngày!\n"
            "💬 Bạn nghĩ sao? Để lại bình luận bên dưới."
        )

        lines = [line for line in (hook, preview) if line]
        body = "\n\n".join(lines)
        return f"{body}\n\n{cta}".strip()

    @staticmethod
    def _fallback_hashtags(title: str) -> list[str]:
        """Derive 5-8 hashtags from a title when AI/article supplied none.

        Picks Vietnamese-safe word tokens from the title (length >= 3, no
        punctuation), normalizes them to ``#word`` form, and adds a small
        always-on bucket (``#tintuc #news #shorts``) so the post never goes
        out with zero hashtags. Used as the absolute last resort — the
        AIMetadataService path is the preferred source.
        """
        tags: list[str] = []
        seen: set[str] = set()
        # Strip non-letters/digits, split on whitespace; drop short / stop-ish
        # tokens. Keep order so the most-prominent words come first.
        for token in re.findall(r"[\wÀ-ỹ]+", str(title or ""), flags=re.UNICODE):
            slug = token.strip().lower()
            if len(slug) < 3 or slug.isdigit():
                continue
            if slug in seen:
                continue
            seen.add(slug)
            tags.append(slug)
            if len(tags) >= 5:
                break
        for generic in ("tintuc", "news", "shorts"):
            if generic not in seen:
                tags.append(generic)
                seen.add(generic)
        return tags

    def _generate_platform_metadata(
        self,
        *,
        plat_key: str,
        base_title: str,
        base_caption: str,
        article: dict,
        script: dict,
    ) -> dict[str, Any] | None:
        """Ask the configured AI provider to write title/desc/hashtags for one platform.

        Mirrors what the Reup tab does: builds a transcript-style context out of
        the article + AI script we already have, calls
        :class:`AIMetadataService` (same provider Settings → AI provider points
        at), and returns ``{"title", "description", "hashtags"}`` shaped for the
        publisher. Returns ``None`` when AI is not configured or the request
        fails — the caller falls back to the deterministic
        ``_build_*`` helpers, so a flaky AI never blocks publishing.
        """
        try:
            from app.core.config import AppConfig
            from app.core.reup.ai_metadata import AIMetadataService
        except Exception:
            return None

        try:
            service = AIMetadataService(AppConfig.load())
        except Exception:
            logger.exception("Auto Publish: AIMetadataService init failed")
            return None

        if not service.is_configured():
            logger.info(
                "Auto Publish: AIMetadataService not configured — falling back "
                "to deterministic caption/hashtag builders for %s",
                plat_key,
            )
            return None

        # Context the AI sees: prefer the AI script narration (it's already a
        # cleaned, on-topic 200-300 word voice), then article body / summary,
        # then base_caption. We pass that through ``transcript`` so the same
        # prompt path the Reup tab uses (which expects a transcript) works.
        transcript_parts: list[str] = []
        for part in (
            script.get("script") if isinstance(script, dict) else None,
            article.get("body") if isinstance(article, dict) else None,
            article.get("summary") if isinstance(article, dict) else None,
            base_caption,
            base_title,
        ):
            text = re.sub(r"\s+", " ", str(part or "")).strip()
            if text and text not in transcript_parts:
                transcript_parts.append(text)
        transcript = "\n\n".join(transcript_parts)[:12000]

        # AIMetadataService keys off the file name in its prompt; pass the
        # title so the AI gets a meaningful filename hint instead of "video.mp4".
        pseudo_video_name = re.sub(r"[^\w\-]+", "_", base_title)[:80] or "video"
        try:
            result = service.generate_metadata(
                platform=plat_key,
                video_path=f"{pseudo_video_name}.mp4",
                transcript=transcript,
                content_type="Tin tức",
                language="Tiếng Việt",
                style="Tự nhiên",
                extra_prompt=(
                    "Kênh Tin Tức Ngắn: ngắn gọn, thời sự, nhưng phải đủ nghĩa. "
                    "Giữ nguyên chủ thể và từ khóa chính của sự kiện; không cắt cụt làm mất nghĩa. "
                    "Không bắt buộc emoji. Không đặt câu hỏi cuối caption. "
                    "Hashtag gom nhóm: YouTube #tintuc #thoisu #[su_kien], "
                    "TikTok #tintuc #news #[tu_khoa], Facebook #tintuc #[tu_khoa]. "
                    "Description có thể 2-3 câu ngắn nếu cần để giữ đủ ngữ cảnh. "
                    "Không giải thích dài dòng, không sai sự thật."
                ),
            )
        except Exception as exc:
            logger.warning(
                "Auto Publish: AI metadata failed for %s (%s) — falling back",
                plat_key, exc,
            )
            return None

        title = self._select_news_title(result.titles, fallback=base_title, context=transcript)
        description = result.description or ""
        hashtags = list(result.hashtags or [])
        if not title or not description:
            logger.warning(
                "Auto Publish: AI metadata for %s returned empty title/desc — falling back",
                plat_key,
            )
            return None
        return {
            "title": title,
            "description": description,
            "hashtags": hashtags,
        }

    @staticmethod
    def _select_news_title(titles: list[str], *, fallback: str, context: str) -> str:
        """Pick an AI title that stays factual for short news uploads."""
        context_numbers = set(re.findall(r"\b\d{1,4}\b", str(context or "")))
        blocked_fragments = (
            "?",
            "bí mật",
            "bạn có",
            "tại sao",
            "đừng bỏ lỡ",
            "không thể tin",
            "gây sốc",
        )
        for raw in titles or []:
            title = re.sub(r"\s+", " ", str(raw or "")).strip()
            if not title:
                continue
            lowered = title.lower()
            if any(fragment in lowered for fragment in blocked_fragments):
                continue
            title_numbers = set(re.findall(r"\b\d{1,4}\b", title))
            if any(number not in context_numbers for number in title_numbers):
                continue
            return title
        return re.sub(r"\s+", " ", str(fallback or "")).strip()

    def _maybe_enqueue_lazy_batch_next_job(self, finished_job: AutoPublishJob) -> None:
        """Queue the next job for a large scheduled batch only when needed.

        The UI starts a batch with one visible row per selected account. When a
        row finishes rendering and becomes SCHEDULED, this method appends the
        next video for that same account until either videos/account or the
        daily batch cap is reached. That keeps the Jobs table small and growing
        with real progress instead of showing hundreds of pending rows upfront.
        """
        config = finished_job.config if isinstance(finished_job.config, dict) else {}
        batch_id = str(config.get("lazy_batch_id") or "").strip()
        if not batch_id:
            return
        target_account = config.get("target_account")
        if not isinstance(target_account, dict):
            return

        try:
            current_index = int(config.get("account_video_index") or 0)
        except (TypeError, ValueError):
            current_index = 0
        try:
            videos_per_account = int(config.get("lazy_videos_per_account", 1))
        except (TypeError, ValueError):
            videos_per_account = 1
        unlimited_videos = videos_per_account <= 0
        if not unlimited_videos:
            videos_per_account = max(1, videos_per_account)
        next_index = current_index + 1
        is_daily_repeat = bool(config.get("lazy_daily_quota_repeat"))
        if not unlimited_videos and not is_daily_repeat and next_index >= videos_per_account:
            return

        try:
            max_jobs = int(config.get("lazy_max_jobs", videos_per_account))
        except (TypeError, ValueError):
            max_jobs = videos_per_account
        unlimited_jobs = max_jobs <= 0
        if not unlimited_jobs:
            max_jobs = max(1, max_jobs)

        target_key = self._batch_target_key(target_account)
        with self._lazy_batch_lock:
            jobs = self.store.get_all(limit=max(500, max_jobs + 50))
            batch_jobs = [
                job for job in jobs
                if isinstance(job.config, dict) and job.config.get("lazy_batch_id") == batch_id
            ]
            quota_jobs = [job for job in batch_jobs if not self._is_weak_skip_job(job)]
            if not unlimited_jobs and len(quota_jobs) >= max_jobs:
                return

            for job in batch_jobs:
                if self._is_weak_skip_job(job):
                    continue
                job_target = job.config.get("target_account")
                if not isinstance(job_target, dict):
                    continue
                if self._batch_target_key(job_target) != target_key:
                    continue
                try:
                    job_index = int(job.config.get("account_video_index") or 0)
                except (TypeError, ValueError):
                    job_index = 0
                if job_index == next_index:
                    return

            next_entry_offset = 0
            for job in batch_jobs:
                try:
                    next_entry_offset = max(next_entry_offset, int(job.config.get("entry_offset") or 0) + 1)
                except (TypeError, ValueError):
                    continue

            next_config = self._config_for_fresh_article(config)
            next_config["lazy_parent_job"] = finished_job.id
            next_config["account_video_index"] = next_index
            next_config["entry_offset"] = next_entry_offset
            next_config["lazy_schedule_index"] = len(quota_jobs)
            next_config.pop("planned_schedule_time", None)
            planned_slot = self.planned_batch_publish_slot_for_config(
                next_config,
                self._load_settings().schedule or {},
            )
            if planned_slot is not None:
                next_config["planned_schedule_time"] = planned_slot.isoformat()
            next_config["target_account"] = dict(target_account)
            accounts = config.get("accounts")
            if isinstance(accounts, list):
                next_config["accounts"] = [
                    dict(item) if isinstance(item, dict) else item
                    for item in accounts
                ]

            platforms = [p.value for p in finished_job.platforms]
            next_job = self.create_job(next_config, platforms)
            logger.info(
                "Auto Publish: lazy batch queued next job %s after %s (%s %d/%s, batch %s)",
                next_job.id,
                finished_job.id,
                target_key,
                next_index + 1,
                "unlimited" if unlimited_videos else str(videos_per_account),
                batch_id,
            )
            self.start_job(next_job.id, background=True)

    @staticmethod
    def _config_for_fresh_article(config: dict[str, Any]) -> dict[str, Any]:
        """Copy batch settings while dropping metadata from the previous article.

        Lazy batches create a new job after the prior one posts/schedules. Those
        jobs must inherit account/schedule/render settings, but not article
        payload, AI script, title, caption, hashtags, source labels, or temp
        media paths from the completed job. Keeping those values is what makes
        a freshly crawled article publish with another article's metadata.
        """
        next_config = dict(config)
        for key in _ARTICLE_SCOPED_CONFIG_KEYS:
            next_config.pop(key, None)
        return next_config

    @staticmethod
    def _should_overwrite_generated_metadata(config: dict[str, Any]) -> bool:
        """Return True for chained jobs where inherited metadata may be stale."""
        return any(
            config.get(key)
            for key in (
                "lazy_parent_job",
                "auto_continue_parent",
                "previous_failure_step",
            )
        )

    @staticmethod
    def _batch_target_key(target_account: dict[str, Any]) -> tuple[str, str]:
        platform = str(target_account.get("platform") or "").lower()
        if platform == "facebook-reels":
            platform = "facebook"
        account_id = str(
            target_account.get("account_id")
            or target_account.get("public_id")
            or target_account.get("id")
            or ""
        )
        return platform, account_id

    @staticmethod
    def _is_weak_skip_job(job: AutoPublishJob) -> bool:
        """Return True for current or legacy jobs filtered as weak news."""
        if job.status not in {JobStatus.SKIPPED, JobStatus.CANCELLED}:
            return False
        config = job.config if isinstance(job.config, dict) else {}
        viral_gate = config.get("viral_gate")
        if isinstance(viral_gate, dict) and bool(viral_gate.get("should_skip")):
            return True
        return str(job.error_log or "").startswith("Skipped weak news:")

    def _maybe_enqueue_next_job(self, finished_job: AutoPublishJob) -> None:
        """Queue a follow-up job that crawls fresh news after a successful post.

        Honors ``schedule.auto_continue`` (default True): when on, a new job
        is created with the same platforms but no fixed source, so
        ``_collect_images`` will resolve a fresh feed via
        :meth:`NewsFeedSettings.resolve_feeds` (or the dialog source list).
        """
        settings = self._load_settings()
        schedule_cfg = settings.schedule or {}
        if not bool(schedule_cfg.get("auto_continue", True)):
            return
        # Don't loop forever in dry-run / review modes — those imply manual
        # gating, so producing more drafts behind the user's back is wrong.
        if bool(schedule_cfg.get("dry_run")):
            return
        if str(schedule_cfg.get("publish_mode") or "auto").lower() != "auto":
            return

        try:
            next_offset = int(finished_job.config.get("entry_offset") or 0) + 1
        except (TypeError, ValueError):
            next_offset = 1
        next_offset = max(next_offset, self.next_entry_offset_seed())

        platforms = [p.value for p in finished_job.platforms]
        next_config: dict[str, Any] = {
            "auto_continue_parent": finished_job.id,
            "auto_publish": True,
            "entry_offset": next_offset,
            # Inherit the per-job overrides that were not source-specific so
            # the next render uses the same template / duration / aspect.
        }
        for key in ("template", "duration", "aspect_ratio", "tone", "account_video_profile"):
            value = finished_job.config.get(key)
            if value is not None:
                next_config[key] = value
        target_account = finished_job.config.get("target_account")
        if isinstance(target_account, dict):
            next_config["target_account"] = dict(target_account)
        accounts = finished_job.config.get("accounts")
        if isinstance(accounts, list):
            next_config["accounts"] = [
                dict(item) if isinstance(item, dict) else item
                for item in accounts
            ]

        next_job = self.create_job(next_config, platforms)
        logger.info(
            "Auto Publish: chained next job %s after %s (auto_continue)",
            next_job.id,
            finished_job.id,
        )
        self.start_job(next_job.id, background=True)

    def _maybe_enqueue_next_job_on_failure(
        self, failed_job: AutoPublishJob, failed_step: str
    ) -> None:
        """Queue a fresh job after a failure so the pipeline keeps moving.

        Mirrors :meth:`_maybe_enqueue_next_job`. Failures keep advancing to a
        fresh article by default; an explicit positive
        ``schedule.max_failure_chain`` can still cap this when desired.

        Source override is dropped so ``_collect_images`` picks a different RSS
        entry / feed via the inherit-from-news-feed path instead of retrying
        the exact same dead URL.
        """
        settings = self._load_settings()
        schedule_cfg = settings.schedule or {}
        if not bool(schedule_cfg.get("auto_continue_on_failure", True)):
            return
        if bool(schedule_cfg.get("dry_run")):
            return
        if str(schedule_cfg.get("publish_mode") or "auto").lower() != "auto":
            return

        raw_max_chain = schedule_cfg.get("max_failure_chain")
        try:
            max_chain = 0 if raw_max_chain in (None, "") else int(raw_max_chain)
        except (TypeError, ValueError):
            max_chain = 0
        try:
            chain_count = int(failed_job.config.get("failure_chain_count") or 0)
        except (TypeError, ValueError):
            chain_count = 0
        if max_chain > 0 and chain_count >= max_chain:
            logger.warning(
                "Auto Publish: failure chain reached %d (>= max %d); not queueing another job after %s",
                chain_count, max_chain, failed_job.id,
            )
            return

        platforms = [p.value for p in failed_job.platforms]
        next_config: dict[str, Any] = {
            "auto_continue_parent": failed_job.id,
            "auto_publish": True,
            "failure_chain_count": chain_count + 1,
            "previous_failure_step": failed_step,
            "entry_offset": int(failed_job.config.get("entry_offset") or 0) + 1,
        }
        for key in ("template", "duration", "aspect_ratio", "tone", "account_video_profile"):
            value = failed_job.config.get(key)
            if value is not None:
                next_config[key] = value
        target_account = failed_job.config.get("target_account")
        if isinstance(target_account, dict):
            next_config["target_account"] = dict(target_account)
        accounts = failed_job.config.get("accounts")
        if isinstance(accounts, list):
            next_config["accounts"] = [
                dict(item) if isinstance(item, dict) else item
                for item in accounts
            ]

        next_job = self.create_job(next_config, platforms)
        logger.info(
            "Auto Publish: chained next job %s after FAILED %s at step=%s (chain=%d/%s)",
            next_job.id,
            failed_job.id,
            failed_step,
            chain_count + 1,
            "unlimited" if max_chain <= 0 else str(max_chain),
        )
        self.start_job(next_job.id, background=True)

    def _maybe_enqueue_next_job_after_weak_skip(self, skipped_job: AutoPublishJob) -> None:
        """Queue a fresh article after auto-skip rejects a weak story."""
        settings = self._load_settings()
        schedule_cfg = settings.schedule or {}
        if not bool(schedule_cfg.get("auto_continue", True)):
            return
        if bool(schedule_cfg.get("dry_run")):
            return
        publish_mode = str(schedule_cfg.get("publish_mode") or "auto").lower()
        if publish_mode == "review":
            return

        raw_max_chain = schedule_cfg.get("max_weak_skip_chain")
        try:
            max_chain = 0 if raw_max_chain in (None, "") else int(raw_max_chain)
        except (TypeError, ValueError):
            max_chain = 0
        try:
            chain_count = int(skipped_job.config.get("weak_skip_chain_count") or 0)
        except (TypeError, ValueError):
            chain_count = 0
        unlimited = max_chain <= 0
        if not unlimited and chain_count >= max_chain:
            logger.warning(
                "Auto Publish: weak-skip chain reached %d (>= max %d); not queueing after %s",
                chain_count,
                max_chain,
                skipped_job.id,
            )
            return

        try:
            next_offset = int(skipped_job.config.get("entry_offset") or 0) + 1
        except (TypeError, ValueError):
            next_offset = 1

        next_config = self._config_for_fresh_article(skipped_job.config)
        next_config.update(
            {
                "auto_continue_parent": skipped_job.id,
                "auto_publish": True,
                "entry_offset": next_offset,
                "weak_skip_chain_count": chain_count + 1,
                "previous_skip_reason": "low_viral_score",
            }
        )
        for key in ("template", "duration", "aspect_ratio", "tone", "account_video_profile"):
            value = skipped_job.config.get(key)
            if value is not None:
                next_config[key] = value
        target_account = skipped_job.config.get("target_account")
        if isinstance(target_account, dict):
            next_config["target_account"] = dict(target_account)
        accounts = skipped_job.config.get("accounts")
        if isinstance(accounts, list):
            next_config["accounts"] = [
                dict(item) if isinstance(item, dict) else item
                for item in accounts
            ]

        next_job = self.create_job(next_config, [p.value for p in skipped_job.platforms])
        logger.info(
            "Auto Publish: queued job %s after weak-score skip %s (chain=%d/%s)",
            next_job.id,
            skipped_job.id,
            chain_count + 1,
            "unlimited" if unlimited else str(max_chain),
        )
        self.start_job(next_job.id, background=True)

    def _update_job(self, job: AutoPublishJob, status: JobStatus, progress: int) -> None:
        """Update job status and progress."""
        fresh = self.store.get(job.id)
        if fresh is not None and fresh.status == JobStatus.CANCELLED:
            raise OperationCancelledError("Pipeline stopped by user")
        job.status = status
        job.progress = progress
        job.updated_at = datetime.now()
        self.store.update(job)
        logger.info(f"Job {job.id}: {status.value} ({progress}%)")
    
    def get_job(self, job_id: str) -> AutoPublishJob | None:
        """Get job by ID."""
        return self.store.get(job_id)
    
    def list_jobs(self, limit: int = 100) -> list[AutoPublishJob]:
        """List all jobs."""
        return self.store.get_all(limit)
    
    def retry_job(self, job_id: str) -> None:
        """Retry a failed job."""
        job = self.store.get(job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        
        if job.status not in (JobStatus.FAILED, JobStatus.CANCELLED):
            raise ValueError(f"Job is not in failed/cancelled state: {job.status}")
        
        job.status = JobStatus.PENDING
        job.progress = 0
        job.error_log = None
        job.updated_at = datetime.now()
        self.store.update(job)
        
        self.start_job(job_id)
    
    def cancel_job(self, job_id: str) -> None:
        """Cancel a running job."""
        job = self.store.get(job_id)
        if not job:
            raise ValueError(f"Job not found: {job_id}")

        if job.status in (JobStatus.POSTED, JobStatus.SKIPPED, JobStatus.CANCELLED):
            return  # Already done or cancelled

        job.status = JobStatus.CANCELLED
        job.error_log = "Pipeline stopped by user"
        job.updated_at = datetime.now()
        self.store.update(job)
        self._signal_job_cancel(job_id)

    def cancel_all_active_jobs(self) -> int:
        """Cancel every job that is still running or queued.

        ``Dừng Pipeline`` from the UI used to only cancel the single
        ``_active_job_id`` it remembered, so the other parallel jobs (one per
        platform / per concurrent slot) kept running and finished after the
        user thought everything had stopped. This helper marks all non-terminal
        jobs as CANCELLED in one go so the table reflects a clean stop.

        Returns the number of jobs that were transitioned to CANCELLED.
        """
        active = {
            JobStatus.PENDING,
            JobStatus.SCRAPING,
            JobStatus.ANALYZING,
            JobStatus.WRITING_SCRIPT,
            JobStatus.RENDERING,
            JobStatus.READY,
            JobStatus.SCHEDULED,
            JobStatus.POSTING,
        }
        try:
            jobs = self.store.get_all(limit=200)
        except Exception:
            logger.exception("Auto Publish: failed to list jobs for cancel-all")
            return 0
        now = datetime.now()
        cancelled = 0
        for job in jobs:
            if job.status not in active:
                continue
            self._signal_job_cancel(job.id)
            job.status = JobStatus.CANCELLED
            job.error_log = "Pipeline stopped by user"
            job.updated_at = now
            try:
                self.store.update(job)
                cancelled += 1
            except Exception:
                logger.exception("Auto Publish: failed to cancel job %s", job.id)
        try:
            killed = int(self._media_process_killer() or 0)
            if killed:
                logger.info("Auto Publish: stopped %d owned ffmpeg/ffprobe process(es)", killed)
        except Exception:
            logger.exception("Auto Publish: failed to stop owned media processes")
        return cancelled

    def _cancel_event_for_job(self, job_id: str) -> Event:
        with self._job_cancel_lock:
            event = self._job_cancel_events.get(job_id)
            if event is None:
                event = Event()
                self._job_cancel_events[job_id] = event
            return event

    def _signal_job_cancel(self, job_id: str) -> None:
        self._cancel_event_for_job(job_id).set()

    def _clear_job_cancel_event(self, job_id: str) -> None:
        with self._job_cancel_lock:
            self._job_cancel_events.pop(job_id, None)

    def _job_cancelled(self, job_id: str) -> bool:
        with self._job_cancel_lock:
            event = self._job_cancel_events.get(job_id)
        return bool(event and event.is_set())

    def clear_finished_jobs(self) -> int:
        """Delete every terminal (posted / failed / cancelled / ready) job.

        Used by the "Dọn dẹp logs" button so the jobs table only shows fresh
        runs. We keep jobs that are still active so a clear during a running
        pipeline doesn't make in-flight work disappear.
        """
        keep = {
            JobStatus.PENDING,
            JobStatus.SCRAPING,
            JobStatus.ANALYZING,
            JobStatus.WRITING_SCRIPT,
            JobStatus.RENDERING,
            JobStatus.POSTING,
            JobStatus.SCHEDULED,
        }
        try:
            jobs = self.store.get_all(limit=500)
        except Exception:
            logger.exception("Auto Publish: failed to list jobs for cleanup")
            return 0
        removed = 0
        for job in jobs:
            if job.status in keep:
                continue
            try:
                self.store.delete(job.id)
                removed += 1
            except Exception:
                logger.exception("Auto Publish: failed to delete job %s", job.id)
        return removed
